"""Journal chaîné (§5.2, §5.4) : émission, vérification de la chaîne, ancrage externe."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, ContextManager, Iterator
from uuid import UUID, uuid4

import psycopg

from .db import jsonb

_MANDATE: ContextVar[dict[str, Any] | None] = ContextVar("fred_mandate", default=None)


@contextmanager
def mandate_scope(mandate_id: UUID, depth: int) -> Iterator[None]:
    """Pendant un cycle de sous-agent, chaque événement porte le mandat et la profondeur (§3.6)."""
    token = _MANDATE.set({"mandate_id": mandate_id, "depth": depth})
    try:
        yield
    finally:
        _MANDATE.reset(token)


@contextmanager
def outside_mandate() -> Iterator[None]:
    """Travaux du noyau faits pendant le cycle d'un sous-agent, mais qui concernent d'autres tâches."""
    token = _MANDATE.set(None)
    try:
        yield
    finally:
        _MANDATE.reset(token)


def scope_of(row: dict[str, Any]) -> ContextManager[None]:
    """Portée du mandat d'une ligne {mandate_id, depth}, hors d'un cycle ; sans effet pour une tâche ordinaire."""
    return mandate_scope(row["mandate_id"], row["depth"]) if row.get("mandate_id") else nullcontext()


def emit_row(conn: psycopg.Connection, kind: str, payload: dict[str, Any] | None = None, *,
             actor: str = "kernel", trace_id: UUID | None = None, task_id: UUID | None = None,
             root_task_id: UUID | None = None, goal_id: UUID | None = None) -> dict[str, Any]:
    """Ajoute un événement et renvoie {seq, id} ; seq, ts, db_role et empreintes imposés par le trigger."""
    scope = _MANDATE.get()
    if scope is not None:
        payload = {**scope, **(payload or {})}
        actor = "subagent" if actor == "llm" else actor
    return conn.execute(
        """INSERT INTO events (trace_id, root_task_id, task_id, goal_id, kind, actor, db_role,
                               payload, prev_hash, hash)
           VALUES (%s, %s, %s, %s, %s, %s, '', %s, '', '') RETURNING seq, id""",
        (trace_id or uuid4(), root_task_id, task_id, goal_id, kind, actor, jsonb(payload or {}))).fetchone()


def emit(conn: psycopg.Connection, kind: str, payload: dict[str, Any] | None = None, *,
         actor: str = "kernel", trace_id: UUID | None = None, task_id: UUID | None = None,
         root_task_id: UUID | None = None, goal_id: UUID | None = None) -> int:
    """Ajoute un événement ; renvoie son numéro d'ordre."""
    return emit_row(conn, kind, payload, actor=actor, trace_id=trace_id, task_id=task_id,
                    root_task_id=root_task_id, goal_id=goal_id)["seq"]


VERIFY_SQL = """
SELECT seq FROM (
  SELECT seq, hash, prev_hash,
         encode(sha256(convert_to(events_canonical(e)::text, 'UTF8')), 'hex') AS recomputed,
         lag(hash) OVER (ORDER BY seq) AS previous_hash
  FROM events e
) AS chain
WHERE recomputed <> hash OR prev_hash <> coalesce(previous_hash, 'genesis')
ORDER BY seq
"""


def verify_chain(conn: psycopg.Connection) -> list[int]:
    """Numéros des événements dont l'empreinte ou le chaînage est incohérent (liste vide : chaîne saine)."""
    return [r["seq"] for r in conn.execute(VERIFY_SQL).fetchall()]


def head(conn: psycopg.Connection) -> dict[str, Any] | None:
    return conn.execute("SELECT seq, hash, ts FROM events ORDER BY seq DESC LIMIT 1").fetchone()


def anchor(conn: psycopg.Connection, published_to: str) -> dict[str, Any] | None:
    """Enregistre l'empreinte de tête ; à copier hors de l'hôte (sauvegarde, dépôt distant…)."""
    h = head(conn)
    if not h:
        return None
    conn.execute("INSERT INTO event_anchors (seq, head_hash, published_to) VALUES (%s, %s, %s) "
                 "ON CONFLICT (seq) DO NOTHING", (h["seq"], h["hash"], published_to))
    return h


def check_anchors(conn: psycopg.Connection) -> list[int]:
    """Ancres dont l'empreinte ne correspond plus au journal : réécriture complète détectée."""
    rows = conn.execute(
        """SELECT a.seq FROM event_anchors a LEFT JOIN events e ON e.seq = a.seq
           WHERE e.seq IS NULL OR e.hash <> a.head_hash ORDER BY a.seq""").fetchall()
    return [r["seq"] for r in rows]


def check_against(conn: psycopg.Connection, seq: int, expected_hash: str) -> bool:
    """Compare le journal à une empreinte conservée hors de l'hôte (copie du propriétaire)."""
    row = conn.execute("SELECT hash FROM events WHERE seq = %s", (seq,)).fetchone()
    return bool(row) and row["hash"] == expected_hash
