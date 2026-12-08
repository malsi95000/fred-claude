"""Critères d'objectif évalués par le noyau, sans LLM (preuve `criterion_met`, §6.8).

Un critère qui devient vrai pour la première fois produit une preuve de progrès pour la tâche du cycle ;
il ne compte qu'une fois par objectif (empreinte globale).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import psycopg

from ..contracts import EvidenceKind, ProgressEvidence
from ..settings import Config
from ..tools.files import WorkspaceError, resolve


def _true(conn: psycopg.Connection, cfg: Config, goal_id: Any, c: dict[str, Any]) -> bool:
    if c.get("type") == "artifact_exists":
        try:
            return resolve(cfg, str(c.get("path") or ""))[0].is_file()
        except WorkspaceError:
            return False
    if c.get("type") == "check_passed":
        row = conn.execute(
            """SELECT r.status FROM sandbox_runs r JOIN tasks t ON t.id = r.task_id
               WHERE t.goal_id = %s AND r.check_name = %s ORDER BY r.created_at DESC LIMIT 1""",
            (goal_id, c.get("check"))).fetchone()
        return bool(row and row["status"] == "passed")
    return False


def fingerprint(goal_id: Any, c: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()[:16]
    return f"criterion:{goal_id}:{digest}"


def status(conn: psycopg.Connection, cfg: Config, goal_id: Any) -> list[dict[str, Any]]:
    row = conn.execute("SELECT criteria FROM goals WHERE id = %s", (goal_id,)).fetchone()
    return [{**c, "met": _true(conn, cfg, goal_id, c)} for c in (row["criteria"] if row else [])]


def check(conn: psycopg.Connection, cfg: Config, task: dict[str, Any], cycle_id: Any) -> list[ProgressEvidence]:
    goal_id = task.get("goal_id")
    if not goal_id:
        return []
    found = []
    for c in status(conn, cfg, goal_id):
        if not c.pop("met"):
            continue
        fp = fingerprint(goal_id, c)
        if conn.execute("SELECT 1 FROM progress_evidence WHERE fingerprint = %s LIMIT 1", (fp,)).fetchone():
            continue
        row = conn.execute(
            """INSERT INTO progress_evidence (task_id, cycle_id, kind, fingerprint, ref)
               VALUES (%s, %s, 'criterion_met', %s, %s) ON CONFLICT (task_id, fingerprint) DO NOTHING RETURNING id""",
            (task["id"], cycle_id, fp, f"goal:{goal_id}")).fetchone()
        if row:
            found.append(ProgressEvidence(kind=EvidenceKind.CRITERION_MET, fingerprint=fp, ref=f"goal:{goal_id}"))
    return found
