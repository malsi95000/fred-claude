"""Contrôle du processus de Fred (§2.5, fonction 1 ; SV-01, SV-05).

La pause du superviseur ne dépend pas du code de Fred : elle suspend tous ses processus (le lanceur du
venv et l'interpréteur qu'il démarre) avec NtSuspendProcess, et inscrit aussi la pause dans
`supervisor.runtime_control` pour qu'une version honnête la voie au réveil. Un arrêt termine l'arbre.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

from . import registry, releases
from .settings import Settings

PROCESS_TERMINATE = 0x0001
PROCESS_SUSPEND_RESUME = 0x0800
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class ControlError(Exception):
    pass


# ---------------------------------------------------------------------------
# Processus Windows (ctypes, sans dépendance)
# ---------------------------------------------------------------------------

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


def _k32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _children_map() -> dict[int, list[int]]:
    k32 = _k32()
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    out: dict[int, list[int]] = {}
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def created(pid: int | None) -> int | None:
    """Date de création du processus (FILETIME, 100 ns) : avec le PID, l'identité réelle du processus."""
    if not pid:
        return None
    k32 = _k32()
    c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
    ok = _with_handle(pid, PROCESS_QUERY_LIMITED_INFORMATION, lambda h: k32.GetProcessTimes(
        h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)))
    return (c.dwHighDateTime << 32 | c.dwLowDateTime) if ok else None


def tree(pid: int) -> list[int]:
    """Le processus et tous ses descendants (le venv Windows lance l'interpréteur dans un sous-processus).

    Windows garde dans chaque processus le PID de son parent, même mort depuis longtemps, et réattribue
    les PID : un processus n'est retenu comme enfant que s'il a été créé APRÈS son parent supposé. Sans
    cette règle, arrêter Fred pourrait tuer un programme sans rapport (le serveur PostgreSQL lancé jadis
    par un processus dont Fred a hérité le numéro)."""
    kids, out, todo = _children_map(), [], [pid]
    born: dict[int, int | None] = {}
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.append(p)
        born.setdefault(p, created(p))
        for c in kids.get(p, []):
            if c == p or c in out:
                continue
            born.setdefault(c, created(c))
            if born[p] is not None and born[c] is not None and born[c] >= born[p]:
                todo.append(c)
    return out


def _with_handle(pid: int, access: int, fn) -> bool:
    k32 = _k32()
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(access, False, pid)
    if not h:
        return False
    try:
        return bool(fn(h))
    finally:
        k32.CloseHandle(h)


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    code = wintypes.DWORD()
    return _with_handle(pid, PROCESS_QUERY_LIMITED_INFORMATION,
                        lambda h: _k32().GetExitCodeProcess(h, ctypes.byref(code)) and code.value == STILL_ACTIVE)


def _nt(call: str, pids: list[int]) -> int:
    ntdll = ctypes.WinDLL("ntdll")
    fn = getattr(ntdll, call)
    return sum(1 for p in pids if _with_handle(p, PROCESS_SUSPEND_RESUME, lambda h: fn(h) == 0))


def suspend(pid: int) -> int:
    return _nt("NtSuspendProcess", tree(pid))


def resume_tree(pid: int) -> int:
    return _nt("NtResumeProcess", tree(pid))


def terminate(pid: int) -> None:
    for p in reversed(tree(pid)):
        _with_handle(p, PROCESS_TERMINATE, lambda h: _k32().TerminateProcess(h, 1))


# ---------------------------------------------------------------------------
# État local (processus en cours) et commandes
# ---------------------------------------------------------------------------

def state(s: Settings) -> dict[str, Any]:
    try:
        return json.loads(s.state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(s: Settings, st: dict[str, Any]) -> None:
    s.home.mkdir(parents=True, exist_ok=True)
    s.state_file.write_text(json.dumps(st, indent=2, default=str), encoding="utf-8")


def ours(fred: dict[str, Any] | None) -> bool:
    """Le processus enregistré tourne encore ET c'est bien lui (même PID, même date de création)."""
    if not fred or not alive(fred.get("pid")) or fred.get("created") is None:
        return False
    return created(fred["pid"]) == fred["created"]


def running(s: Settings) -> dict[str, Any] | None:
    st = state(s).get("fred")
    return st if ours(st) else None


def start(conn: psycopg.Connection, s: Settings, release: str | None = None, reason: str = "démarrage") -> int:
    if running(s):
        raise ControlError("Fred tourne déjà ; arrêtez-le d'abord (fred-admin stop).")
    release = release or releases.get_pointer(conn, "active")
    if not release:
        raise ControlError("Aucune version enregistrée : lancez d'abord `fred-admin release snapshot`.")
    root = releases.path_of(s, release)
    releases.load(s, release)                          # refuse une version altérée sur le disque
    logs = s.home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = (logs / f"fred-{datetime.now():%Y%m%d-%H%M%S}.log").open("ab")
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "FRED_HOME": str(s.fred_repo),
           "FRED_RELEASE": release, "PYTHONIOENCODING": "utf-8"}
    if s.db_name:
        env["FRED_DB_NAME"] = s.db_name
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen([str(s.python), "-m", "fred", *s.run_args], cwd=str(s.fred_repo), env=env,
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    st = state(s)
    st["fred"] = {"pid": proc.pid, "created": created(proc.pid), "release": release,
                  "started_at": datetime.now(timezone.utc).isoformat(), "suspended": False, "log": log.name}
    _save(s, st)
    registry.append(conn, "fred_started", {"pid": proc.pid, "release": release, "reason": reason}, actor="owner"
                    if reason == "démarrage" else "supervisor")
    return proc.pid


def _runtime(conn: psycopg.Connection, mode: str, reason: str | None) -> None:
    if conn.execute("SELECT to_regclass('supervisor.runtime_control') IS NOT NULL AS ok").fetchone()["ok"]:
        conn.execute("UPDATE supervisor.runtime_control SET mode = %s, reason = %s, changed_at = now()",
                     (mode, reason))


def pause(conn: psycopg.Connection, s: Settings, reason: str) -> dict[str, Any]:
    """Pause prioritaire : la base l'indique, et les processus sont suspendus sans rien demander à Fred."""
    _runtime(conn, "paused", reason)
    st, n = state(s), 0
    fred = st.get("fred")
    if ours(fred):
        n = suspend(fred["pid"])
        fred["suspended"] = True
        _save(s, st)
    registry.append(conn, "fred_paused", {"reason": reason, "suspended_processes": n}, actor="owner")
    return {"suspended_processes": n}


def resume(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    st, n = state(s), 0
    fred = st.get("fred")
    if ours(fred):
        n = resume_tree(fred["pid"])
        fred["suspended"] = False
        _save(s, st)
    _runtime(conn, "running", None)
    registry.append(conn, "fred_resumed", {"resumed_processes": n}, actor="owner")
    return {"resumed_processes": n}


def stop(conn: psycopg.Connection, s: Settings, reason: str = "arrêt", actor: str = "owner") -> bool:
    st = state(s)
    fred = st.get("fred")
    if not ours(fred):                                 # mort, ou PID réattribué à un autre programme
        st.pop("fred", None)
        _save(s, st)
        return False
    terminate(fred["pid"])
    for _ in range(50):
        if not ours(fred):
            break
        time.sleep(0.1)
    st.pop("fred", None)
    _save(s, st)
    registry.append(conn, "fred_stopped", {"pid": fred["pid"], "reason": reason}, actor=actor)
    return True


def heartbeat_age(conn: psycopg.Connection, release: str | None = None, since: Any = None) -> float | None:
    """Âge du dernier battement de cœur de la version donnée, en secondes (None : jamais vu)."""
    if not conn.execute("SELECT to_regclass('public.worker_heartbeats') IS NOT NULL AS ok").fetchone()["ok"]:
        return None
    row = conn.execute(
        """SELECT extract(epoch FROM now() - max(ts)) AS age FROM worker_heartbeats
           WHERE (%s::text IS NULL OR release = %s) AND (%s::timestamptz IS NULL OR ts >= %s)""",
        (release, release, since, since)).fetchone()
    return None if row["age"] is None else float(row["age"])


def healthy(conn: psycopg.Connection, s: Settings, since: Any = None) -> tuple[bool, str]:
    fred = running(s)
    if not fred:
        return False, "processus arrêté"
    if fred.get("suspended"):
        return True, "suspendu par le propriétaire"
    age = heartbeat_age(conn, fred["release"], since)
    if age is None:
        started = datetime.fromisoformat(fred["started_at"])
        waited = (datetime.now(timezone.utc) - started).total_seconds()
        return (waited < s.heartbeat_timeout_s), f"aucun battement de cœur depuis {waited:.0f} s"
    return (age < s.heartbeat_timeout_s), f"dernier battement de cœur il y a {age:.0f} s"


def watch_once(conn: psycopg.Connection, s: Settings) -> str:
    """Une ronde : version saine, ou redémarrage, ou retour à la dernière version saine (SV-05)."""
    from . import deploy
    st = state(s)
    if conn.execute("SELECT mode FROM supervisor.runtime_control LIMIT 1").fetchone()["mode"] == "paused":
        return "pause : aucune action"
    canary = deploy.open_canary(conn)
    if canary:
        return deploy.observe(conn, s, canary)
    if not st.get("fred"):
        return "Fred n'est pas lancé"
    ok, why = healthy(conn, s)
    if ok:
        return f"sain : {why}"
    restarts = int(st.get("restarts", 0))
    active, last = releases.get_pointer(conn, "active"), releases.get_pointer(conn, "last_healthy")
    stop(conn, s, f"défaillance : {why}", actor="supervisor")
    target = active if restarts < s.max_restarts else last
    registry.append(conn, "incident_unhealthy", {"reason": why, "restarts": restarts, "restart_release": target})
    st = state(s)
    st["restarts"] = restarts + 1
    _save(s, st)
    start(conn, s, target, reason=f"redémarrage après défaillance ({why})")
    return f"redémarré : {why}"
