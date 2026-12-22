"""Outil `sandbox_run` (effet `sandbox_exec`, phase 3) : exécuter du code dans la sandbox sans réseau.

Le noyau enregistre tout (commande, sortie standard et d'erreur, code retour, durée, fichiers produits)
dans `sandbox_runs`. Un contrôle nommé (`check`) qui passe d'échec à réussite, sur un état de l'espace
de travail jamais vu pour ce contrôle, produit une preuve `check_passed` (§6.8). Les fichiers produits
par le programme ne comptent pas comme preuves : un programme pourrait en fabriquer sans fin.

La ligne est inscrite avant de lancer le programme (`running`), puis complétée : ni un crash ni une sortie
illisible n'effacent l'exécution ou sa contamination.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import psycopg
from pydantic import Field, field_validator

from .. import journal
from ..contracts import ActorContext, EffectClass, ToolArgs, ToolResult
from ..core import guards
from ..db import jsonb
from ..sandbox.runner import SandboxResult
from . import measure
from .base import InternalTool, ToolEnv, fail, ok
from .files import WorkspaceError, resolve, root, untrusted, used_bytes
from .measure import compiled

RETURNED_CHARS = 4000


def safe_argv(v: list[str]) -> list[str]:
    for a in v:
        if len(a) > 2000 or "\x00" in a:
            raise ValueError("argument trop long ou contenant un caractère nul")
    if not v[0].strip():
        raise ValueError("commande vide")
    return v


class SandboxRunArgs(ToolArgs):
    argv: list[str] = Field(min_length=1, max_length=32)
    cwd: str = Field(default=".", max_length=200)
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    check: str | None = Field(default=None, pattern=r"^[a-z0-9_.-]{1,60}$")

    _argv = field_validator("argv")(safe_argv)


def snapshot(base: Path) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for p in sorted(base.rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            out[p.relative_to(base).as_posix()] = (len(data), hashlib.sha256(data).hexdigest())
    return out


def state_hash(state: dict[str, tuple[int, str]]) -> str:
    """Empreinte d'un état de l'espace de travail, sans les fichiers que Python compile à chaque exécution."""
    kept = sorted((p, v) for p, v in state.items() if not compiled(p))
    return hashlib.sha256(repr(kept).encode()).hexdigest()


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


Snapshot = dict[str, tuple[int, str]]


def _external(conn: psycopg.Connection, *states: Snapshot) -> bool:
    return untrusted(conn, {(path, digest, size) for s in states for path, (size, digest) in s.items()})


def _text(output: str | None) -> str:
    """Sortie d'un programme, sans octet nul : ni la base ni le modèle ne l'acceptent."""
    return (output or "").replace("\x00", "\ufffd")


def _close(conn: psycopg.Connection, run_id: Any, status: str, res: Any, files: list[dict], external: bool,
           limit: int) -> None:
    out, err = (_text(t)[:limit] for t in (res.stdout, res.stderr or res.error))
    conn.execute("SELECT sandbox_run_finish(%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (run_id, status, res.exit_code, res.timed_out, res.duration_ms, out, err, jsonb(files), external))


def recover(conn: psycopg.Connection, cfg: Any) -> int:
    """Exécutions interrompues avec leur cycle (crash) : closes en erreur, fichiers apparus depuis attribués."""
    rows = conn.execute("""SELECT r.id, r.task_id, r.before_hashes, t.root_id FROM sandbox_runs r
                           JOIN tasks t ON t.id = r.task_id JOIN cycles c ON c.id = r.cycle_id
                           WHERE r.status = 'running' AND c.ended_at IS NOT NULL""").fetchall()
    n = 0
    for r in rows:
        files = [{"path": path, "change": "modified", "bytes": size, "sha256": digest}
                 for path, (size, digest) in snapshot(root(cfg)).items() if digest not in (r["before_hashes"] or [])]
        try:
            _close(conn, r["id"], "error", SandboxResult(None, False, 0, error="exécution interrompue par un crash"),
                   files, False, 200)
        except psycopg.errors.RaiseException:              # un autre worker vient de la clore
            continue
        journal.emit(conn, "sandbox_run_recovered", {"run_id": r["id"], "files": len(files)}, task_id=r["task_id"],
                     root_task_id=r["root_id"])
        n += 1
    return n


def unavailable(env: ToolEnv, actor: ActorContext, runner: Any = None) -> ToolResult | None:
    """Refus motivé (et alerte) si aucune sandbox ne répond ; None si elle est prête."""
    conn, runner = env.conn, runner or env.sandbox
    if runner is None:
        return fail("sandbox_unavailable", "aucune sandbox configurée")
    up, why = runner.available()
    if up:
        return None
    guards.alert(conn, env.cfg, f"Sandbox indisponible : {why}. Les tâches de code attendent son retour.", kind="alert")
    journal.emit(conn, "continuity_signal", {"signal": "service_failure", "severity": "medium",
                                             "source": "sandbox", "description": why},
                 task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)
    return fail("sandbox_unavailable", why)


def used_today(conn: psycopg.Connection) -> int:
    """Lancements d'aujourd'hui, expériences causales et compétences comprises : un seul quota pour la sandbox. Une série
    d'essais d'une compétence en vaut un ; ses conteneurs sont bornés par `[skills]` (versions, essais, cas, durée)."""
    return conn.execute(
        """SELECT (SELECT count(*) FROM sandbox_runs WHERE created_at >= date_trunc('day', now()))
                + (SELECT count(*) FROM causal_runs WHERE started_at >= date_trunc('day', now()))
                + (SELECT count(*) FROM skill_runs WHERE started_at >= date_trunc('day', now())) AS n""").fetchone()["n"]


def changed_since(conn: psycopg.Connection, cfg: Any, run: dict[str, Any]) -> list[str]:
    """Fichiers modifiés depuis ce contrôle et dont son résultat dépend. Ceux que le programme a lui-même écrits sont
    comparés à ce qu'il a laissé. Commande non reconnue : tout fichier écrit depuis par la tâche ou ses mandats compte."""
    if run["inputs"] is None:
        return [r["name"] for r in conn.execute(
            """SELECT DISTINCT name FROM artifacts WHERE created_at > %(at)s AND (task_id = %(t)s OR task_id IN (
                 SELECT task_id FROM mandates WHERE parent_task_id = %(t)s)) ORDER BY name""",
            {"at": run["created_at"], "t": run["task_id"]}).fetchall()]
    files = measure.load(root(cfg))[0]
    now = measure.described(run["argv"], run["cwd"], files)
    left = {f["path"]: f.get("sha256") for f in run["files"]}
    return [p for p in sorted({*run["depends"], *(now["depends"] or [])})
            if ((hashlib.sha256(files[p]).hexdigest() if p in files else None) != left[p] if p in left
                else (measure.signature(p, files[p]) if p in files else None) != run["inputs"].get(p))]


class SandboxRun(InternalTool):
    name = "sandbox_run"
    mandate = True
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
        refused = unavailable(env, actor)
        if refused:
            return refused
        used = used_today(conn)
        if used >= int(s.get("per_day", 200)):
            return fail("quota", f"quota journalier de la sandbox atteint ({used})")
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
        inputs_hash = state_hash(before)
        external = actor.tainted or _external(conn, before)          # le programme a pu le lire
        same = conn.execute(                          # un essai libre peut être refait sous le nom d'un contrôle attendu
            """SELECT status FROM sandbox_runs WHERE task_id = %s AND argv = %s AND cwd = %s AND inputs_hash = %s
               AND status IN ('passed', 'failed') AND (%s::text IS NULL OR check_name IS NOT DISTINCT FROM %s)
               ORDER BY created_at DESC LIMIT 1""",
            (actor.task_id, jsonb(list(args.argv)), cwd, inputs_hash, args.check, args.check)).fetchone()
        if same:
            return fail("repetition", f"même commande sur un espace de travail inchangé : résultat déjà connu "
                                      f"({same['status']}). Modifier le code avant de relancer.")
        previous = None
        if args.check:
            previous = conn.execute(
                """SELECT status FROM sandbox_runs WHERE task_id = %s AND check_name = %s
                   ORDER BY created_at DESC LIMIT 1""", (actor.task_id, args.check)).fetchone()
        limit = int(s.get("max_output_chars", 20000))
        seen = measure.described(list(args.argv), cwd, measure.load(base)[0])      # phase 6 : résultat vu, plus à prédire
        run_id = conn.execute(
            """INSERT INTO sandbox_runs (task_id, cycle_id, execution_id, check_name, argv, cwd, runner, image,
                                         inputs_hash, duration_ms, status, untrusted, before_hashes, measure, inputs, depends,
                                         timeout_s)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 'running', %s, %s, %s, %s, %s, %s) RETURNING id""",
            (actor.task_id, env.cycle_id, (env.current_execution or {}).get("id"), args.check,
             jsonb(list(args.argv)), cwd, runner.name, runner.image, inputs_hash, external,
             sorted({digest for _, digest in before.values()}), seen["measure"],
             jsonb(seen["inputs"]) if seen["inputs"] is not None else None, seen["depends"], timeout)).fetchone()["id"]
        try:
            res = runner.run(list(args.argv), base, cwd, timeout)
        except Exception as exc:
            _close(conn, run_id, "error", SandboxResult(None, False, 0, error=str(exc)[:500]),
                   diff(before, snapshot(base)), external, limit)
            raise
        after = snapshot(base)
        files = diff(before, after)
        external = external or _external(conn, after)      # un autre worker a pu écrire pendant l'exécution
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
        _close(conn, run_id, status, res, files, external, limit)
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
                "duration_ms": res.duration_ms, "stdout": _text(res.stdout)[-RETURNED_CHARS:],
                "stderr": _text(res.stderr)[-RETURNED_CHARS:], "files": files[:50], "check": args.check}
        if note:
            data["note"] = note
        result = ok(data, evidence=evidence)
        result.untrusted_content = external
        return result
