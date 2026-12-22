"""Exécuteurs de la sandbox (§7.5).

`PodmanWslRunner` lance un conteneur podman sans droits root dans une distribution WSL dédiée :
réseau coupé, système de fichiers en lecture seule hors de `/work` (l'espace de travail de Fred),
aucune capacité, pas d'élévation de privilèges, utilisateur non root, et des limites de mémoire, de
temps processeur, de processus, de taille de fichier et de durée. La commande demandée arrive dans un
fichier de contrôle lu par `entry.py` : elle ne traverse aucun shell, ni sous Windows, ni dans WSL.

`ScriptedRunner` sert aux tests du noyau ; `DisabledRunner` signale une sandbox absente.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Protocol
from uuid import uuid4

from ..settings import HOME, Config

ENTRY_DIR = Path(__file__).resolve().parent


@dataclass
class SandboxResult:
    exit_code: int | None
    timed_out: bool
    duration_ms: int
    stdout: str = ""
    stderr: str = ""
    error: str | None = None          # panne de la sandbox elle-même (pas un échec du programme)


class SandboxRunner(Protocol):
    name: str
    image: str
    runtime: str                      # programme qui isole le conteneur ("" : celui de podman, noyau partagé)

    def available(self) -> tuple[bool, str]: ...

    def run(self, argv: list[str], workspace: Path, cwd: str, timeout_s: int) -> SandboxResult: ...


def to_wsl(path: Path) -> str:
    """C:\\Users\\x\\dir -> /mnt/c/Users/x/dir (chemin Windows absolu vu depuis WSL)."""
    p = Path(path).resolve()
    if not p.drive or len(p.drive) != 2 or p.drive[1] != ":":
        raise ValueError(f"chemin non convertible pour WSL : {p}")
    return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}"


def _read(path: Path, limit: int) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(limit * 4).decode("utf-8", errors="replace")[:limit]
    except OSError:
        return ""


class DisabledRunner:
    name = "disabled"
    image = "aucune"
    runtime = ""

    def __init__(self, reason: str = "sandbox désactivée dans config/fred.toml [sandbox] runner"):
        self.reason = reason

    def available(self) -> tuple[bool, str]:
        return False, self.reason

    def run(self, argv: list[str], workspace: Path, cwd: str, timeout_s: int) -> SandboxResult:
        return SandboxResult(exit_code=None, timed_out=False, duration_ms=0, error=self.reason)


class ScriptedRunner:
    """Pour les tests : `handler(argv, workspace, cwd)` joue le programme (et peut écrire des fichiers)."""

    name = "scripted"
    image = "test-image@sha256:0"

    def __init__(self, handler: Callable[[list[str], Path, str], SandboxResult] | None = None,
                 up: bool = True, runtime: str = ""):
        self.runtime = runtime
        self.handler = handler or (lambda argv, ws, cwd: SandboxResult(0, False, 5, stdout="ok\n"))
        self.up = up
        self.calls: list[list[str]] = []

    def available(self) -> tuple[bool, str]:
        return (True, "ok") if self.up else (False, "sandbox injoignable (test)")

    def run(self, argv: list[str], workspace: Path, cwd: str, timeout_s: int) -> SandboxResult:
        self.calls.append(list(argv))
        if not self.up:
            return SandboxResult(exit_code=None, timed_out=False, duration_ms=0, error="sandbox injoignable (test)")
        return self.handler(list(argv), workspace, cwd)


class PodmanWslRunner:
    """`strict` : pour les compétences (phase 7). L'espace de travail y est en lecture seule, seuls deux fichiers de
    taille bornée sont inscriptibles, aucun processus ne peut être créé (seal.py), et le conteneur tourne dans gVisor quand
    [skills] runtime le désigne : le code ne parle plus au noyau Linux de la distribution."""

    name = "podman_wsl"

    def __init__(self, cfg: Config, strict: bool = False):
        s, own = cfg.section("sandbox"), cfg.section("skills") if strict else {}
        self.strict = strict
        self.runtime = str(own.get("runtime", ""))
        # valeurs sans « -- » devant : podman l'ajoute (podman(1), --runtime-flag)
        self.runtime_args = ([f"--runtime={self.runtime}", *(f"--runtime-flag={f}" for f in own.get("runtime_flags", []))]
                             if self.runtime else [])
        self.distro = s.get("distro", "Fred-Lab")
        self.image = s["image"]
        self.memory = int(s.get("memory_mb", 512)) * 1024 * 1024
        self.cpu = int(s.get("cpu_seconds", 60))
        self.nproc = int(s.get("max_processes", 256))
        self.fsize = int(s.get("max_file_mb", 20)) * 1024 * 1024
        self.max_chars = int(own.get("max_output_chars", s.get("max_output_chars", 20000)))
        work = Path(s.get("work_dir", "var/sandbox"))
        self.work_dir = work if work.is_absolute() else HOME / work
        self._available: tuple[float, tuple[bool, str]] | None = None

    def _wsl(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.run(["wsl.exe", "-d", self.distro, "-e", *args], capture_output=True,
                              timeout=timeout, creationflags=flags, stdin=subprocess.DEVNULL)

    def available(self) -> tuple[bool, str]:
        now = time.monotonic()
        if self._available and now - self._available[0] < 300:
            return self._available[1]
        try:
            proc = self._wsl(["podman", "--log-level=error", "image", "exists", self.image], timeout=90)
            state = (True, "ok") if proc.returncode == 0 else (
                False, f"image {self.image} absente de {self.distro} (podman pull)")
            if state[0] and self.runtime and self._wsl(["test", "-x", self.runtime], timeout=90).returncode != 0:
                state = (False, f"{self.runtime} absent de {self.distro} : isolation renforcée impossible")
        except FileNotFoundError:
            state = (False, "wsl.exe introuvable")
        except subprocess.TimeoutExpired:
            state = (False, f"distribution {self.distro} sans réponse")
        self._available = (now, state)
        return state

    def run(self, argv: list[str], workspace: Path, cwd: str, timeout_s: int) -> SandboxResult:
        run_id = uuid4().hex[:12]
        base = self.work_dir / run_id
        ctl, out = base / "ctl", base / "out"
        ctl.mkdir(parents=True)
        out.mkdir()
        workdir = str(PurePosixPath("/work") / cwd) if cwd not in ("", ".") else "/work"
        (ctl / "run.json").write_text(json.dumps({"argv": argv, "cwd": workdir, "memory_bytes": self.memory, "sealed": self.strict}),
                                      encoding="utf-8")
        name = f"fred-sbx-{run_id}"
        outputs = [f"{to_wsl(out)}:/fred-out:rw"]
        if self.strict:                                # un dossier inscriptible permettrait de remplir le disque ou la mémoire :
            # sans --read-only-tmpfs=false, podman ouvre aussi /run, /var/tmp et /dev/shm, sans taille limite
            for f in ("stdout.txt", "stderr.txt"):
                (out / f).touch()
            outputs = [f"{to_wsl(out / f)}:/fred-out/{f}:rw" for f in ("stdout.txt", "stderr.txt")]
        cmd = ["podman", "--cgroup-manager=cgroupfs", "--log-level=error", *self.runtime_args, "run", "--rm", "--name", name,
               "--network=none", "--read-only", *(["--read-only-tmpfs=false"] if self.strict else []), "--cap-drop=all", "--security-opt=no-new-privileges",
               "--userns=keep-id", "--pull=never",
               "--ulimit", f"cpu={self.cpu}:{self.cpu}", "--ulimit", f"nproc={self.nproc}:{self.nproc}",
               "--ulimit", f"fsize={self.fsize}:{self.fsize}", "--ulimit", "nofile=256:256",
               "--ulimit", f"data={self.memory}:{self.memory}",
               "--tmpfs", "/tmp:rw,size=64m,mode=1777", "--timeout", str(int(timeout_s)),
               "-v", f"{to_wsl(workspace)}:/work:{'ro' if self.strict else 'rw'}", "-v", f"{to_wsl(ctl)}:/fred-ctl:ro",
               *(x for o in outputs for x in ("-v", o)), "-v", f"{to_wsl(ENTRY_DIR)}:/fred-entry:ro",
               "-w", "/work", self.image, "python", "/fred-entry/entry.py"]
        t0 = time.monotonic()
        timed_out, code, podman_err, said = False, None, "", b""
        try:
            proc = self._wsl(cmd, timeout=timeout_s + 90)
            code, said = proc.returncode, proc.stdout
            podman_err = proc.stderr.decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            timed_out, said = True, exc.stdout or b""
            try:
                self._wsl(["podman", "--log-level=error", "rm", "-f", name], timeout=60)
            except subprocess.TimeoutExpired:
                pass
        except FileNotFoundError:
            shutil.rmtree(base, ignore_errors=True)
            return SandboxResult(None, False, 0, error="wsl.exe introuvable")
        duration = int((time.monotonic() - t0) * 1000)
        stdout = _read(out / "stdout.txt", self.max_chars)
        stderr = _read(out / "stderr.txt", self.max_chars)
        # le programme peut effacer ou vider ses fichiers, pas ce que entry.py a écrit dans le tube avant lui
        started = b"fred-start" in said or (not self.strict and (out / "stdout.txt").exists())
        shutil.rmtree(base, ignore_errors=True)
        # panne de la sandbox, quel que soit le temps passé : le programme n'a jamais démarré, ou WSL s'est arrêtée avant lui
        # (un programme Linux rend un code de 0 à 255 ; un autre vient de wsl.exe)
        if not started or (code is not None and not 0 <= code <= 255):
            self._available = None                                   # à revérifier avant la prochaine commande
            return SandboxResult(None, False, duration, stdout, stderr, error=(podman_err.strip() or (
                "WSL ne répond plus" if timed_out else f"podman ou WSL a échoué (code {code})"))[:1000])
        # la durée compte le démarrage de WSL et du conteneur ; un programme arrêté par podman n'a pas un code de 0 à 127
        if duration >= timeout_s * 1000 and code is not None and code > 127:
            timed_out = True
        return SandboxResult(None if timed_out else code, timed_out, duration, stdout, stderr)


def from_config(cfg: Config, strict: bool = False) -> SandboxRunner:
    runner = cfg.section("sandbox").get("runner", "disabled")
    if runner == "podman_wsl" and os.name == "nt":
        return PodmanWslRunner(cfg, strict)
    if runner == "podman_wsl":
        return DisabledRunner("podman_wsl n'est prévu que sous Windows avec WSL")
    return DisabledRunner()
