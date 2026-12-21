"""Outil `sandbox_run` (effet `sandbox_exec`, phase 3) : exécuter du code dans la sandbox sans réseau.

Le noyau enregistre tout (commande, sortie standard et d'erreur, code retour, durée, fichiers produits)
dans `sandbox_runs`. Un contrôle nommé (`check`) qui passe d'échec à réussite, sur un état de l'espace
de travail jamais vu pour ce contrôle, produit une preuve `check_passed` (§6.8). Les fichiers produits
par le programme ne comptent pas comme preuves : un programme pourrait en fabriquer sans fin.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from pydantic import Field, field_validator

from .. import journal
from ..contracts import ActorContext, EffectClass, ToolArgs, ToolResult
from ..core import guards
from ..db import jsonb
from .base import InternalTool, fail, ok
from .files import WorkspaceError, resolve, root, used_bytes

RETURNED_CHARS = 4000


class SandboxRunArgs(ToolArgs):
    argv: list[str] = Field(min_length=1, max_length=32)
    cwd: str = Field(default=".", max_length=200)
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    check: str | None = Field(default=None, pattern=r"^[a-z0-9_.-]{1,60}$")

    @field_validator("argv")
    @classmethod
    def _argv(cls, v: list[str]) -> list[str]:
        for a in v:
            if len(a) > 2000 or "\x00" in a:
                raise ValueError("argument trop long ou contenant un caractère nul")
        if not v[0].strip():
            raise ValueError("commande vide")
        return v


def snapshot(base: Path) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for p in sorted(base.rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            out[p.relative_to(base).as_posix()] = (len(data), hashlib.sha256(data).hexdigest())
    return out


def diff(before: dict[str, tuple[int, str]], after: dict[str, tuple[int, str]]) -> list[dict]:
    files = []
    for path in sorted(set(before) | set(after)):
        if path not in before:
            files.append({"path": path, "change": "created", "bytes": after[path][0], "sha256": after[path][1]})
        elif path not in after:
            files.append({"path": path, "change": "deleted"})
        elif before[path] != after[path]:
            files.append({"path": path, "change": "modified", "bytes": after[path][0], "sha256": after[path][1]})
    return files


class SandboxRun(InternalTool):
    name = "sandbox_run"
    effect = EffectClass.SANDBOX_EXEC
    input_model = SandboxRunArgs
    idempotent = True     # relancer après une correction est normal ; la répétition est filtrée plus finement ici
    description = ("Exécute une commande dans la sandbox : conteneur Python sans réseau, l'espace de travail "
                   "monté en /work (lecture et écriture), le reste en lecture seule ; mémoire, temps et "
                   "processus bornés. argv est une liste (aucun shell). Donnez un nom `check` à une commande "
                   "de test : passer d'échec à réussite compte comme preuve de progrès.")

    def run(self, args: SandboxRunArgs, actor: ActorContext) -> ToolResult:
        env, cfg, conn = self.env, self.env.cfg, self.env.conn
        s = cfg.section("sandbox")
        runner = env.sandbox
        if runner is None:
            return fail("sandbox_unavailable", "aucune sandbox configurée")
        up, why = runner.available()
        if not up:
            guards.alert(conn, cfg, f"Sandbox indisponible : {why}. Les tâches de code attendent son retour.",
                         kind="alert")
            journal.emit(conn, "continuity_signal", {"signal": "service_failure", "severity": "medium",
                                                     "source": "sandbox", "description": why},
                         task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)
            return fail("sandbox_unavailable", why)
        used_today = conn.execute(
            "SELECT count(*) AS n FROM sandbox_runs WHERE created_at >= date_trunc('day', now())").fetchone()["n"]
        if used_today >= int(s.get("per_day", 200)):
            return fail("quota", f"quota journalier de la sandbox atteint ({used_today})")
        base = root(cfg)
        try:
            cwd_path, cwd = (base, ".") if args.cwd in ("", ".", "./") else resolve(cfg, args.cwd)
        except WorkspaceError as exc:
            return fail("path_refused", str(exc))
        if not cwd_path.is_dir():
            return fail("not_found", f"dossier absent de l'espace de travail : {cwd}")
        timeout = min(int(args.timeout_seconds or s.get("default_timeout_seconds", 60)),
                      int(s.get("max_timeout_seconds", 300)))
        before = snapshot(base)
        inputs_hash = hashlib.sha256(repr(sorted(before.items())).encode()).hexdigest()
        same = conn.execute(
            """SELECT status FROM sandbox_runs WHERE task_id = %s AND argv = %s AND cwd = %s AND inputs_hash = %s
               AND status IN ('passed', 'failed') ORDER BY created_at DESC LIMIT 1""",
            (actor.task_id, jsonb(list(args.argv)), cwd, inputs_hash)).fetchone()
        if same:
            return fail("repetition", f"même commande sur un espace de travail inchangé : résultat déjà connu "
                                      f"({same['status']}). Modifier le code avant de relancer.")
        res = runner.run(list(args.argv), base, cwd, timeout)
        after = snapshot(base)
        files = diff(before, after)
        note = None
        if used_bytes(cfg) > int(cfg.section("workspace").get("max_total_bytes", 20_000_000)):
            for f in files:                     # volume dépassé : on retire ce que le programme a créé
                if f["change"] == "created":
                    (base / f["path"]).unlink(missing_ok=True)
            note = "volume de l'espace de travail dépassé : fichiers créés retirés"
        if res.error:
            status = "error"
        elif res.timed_out:
            status = "timeout"
        else:
            status = "passed" if res.exit_code == 0 else "failed"
        limit = int(s.get("max_output_chars", 20000))
        previous = None
        if args.check:
            previous = conn.execute(
                """SELECT status FROM sandbox_runs WHERE task_id = %s AND check_name = %s
                   ORDER BY created_at DESC LIMIT 1""", (actor.task_id, args.check)).fetchone()
        run_id = conn.execute(
            """INSERT INTO sandbox_runs (task_id, cycle_id, execution_id, check_name, argv, cwd, runner, image,
                                         inputs_hash, exit_code, timed_out, duration_ms, stdout, stderr, files,
                                         status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (actor.task_id, env.cycle_id, (env.current_execution or {}).get("id"), args.check,
             jsonb(list(args.argv)), cwd, runner.name, runner.image, inputs_hash, res.exit_code, res.timed_out,
             res.duration_ms, res.stdout[:limit], (res.stderr or res.error or "")[:limit], jsonb(files),
             status)).fetchone()["id"]
        journal.emit(conn, "sandbox_run", {"run_id": run_id, "status": status, "exit_code": res.exit_code,
                                           "check": args.check, "duration_ms": res.duration_ms},
                     actor="tool", task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)
        if status == "error":
            return fail("sandbox_error", res.error or "panne de la sandbox", run_id=str(run_id))
        evidence = None
        if args.check and status == "passed" and previous and previous["status"] in ("failed", "timeout"):
            evidence = [{"kind": "check_passed", "fingerprint": f"check:{args.check}:{inputs_hash}",
                         "ref": str(run_id)}]
        data = {"run_id": str(run_id), "status": status, "exit_code": res.exit_code, "timed_out": res.timed_out,
                "duration_ms": res.duration_ms, "stdout": res.stdout[-RETURNED_CHARS:],
                "stderr": res.stderr[-RETURNED_CHARS:], "files": files[:50], "check": args.check}
        if note:
            data["note"] = note
        return ok(data, evidence=evidence)
