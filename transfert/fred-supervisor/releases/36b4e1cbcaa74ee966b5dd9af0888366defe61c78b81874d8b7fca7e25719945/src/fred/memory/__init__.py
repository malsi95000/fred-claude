"""Mémoire (§8) : statut par la fonction contrôlée de la base (§5.6), sources, rappel, expériences."""

from __future__ import annotations

from uuid import UUID

import psycopg

from .. import journal
from ..contracts import ActorContext
from ..db import set_actor


def set_status(conn: psycopg.Connection, actor: ActorContext, record_id: UUID, status: str, reason: str,
               superseded_by: UUID | None = None) -> None:
    """Le worker n'a aucun droit UPDATE sur memory_records : tout passe par memory_set_status."""
    with conn.transaction():
        set_actor(conn, actor.root_task_id, actor.depth)
        conn.execute("SELECT memory_set_status(%s, %s, %s, %s)", (record_id, status, reason, superseded_by))
        journal.emit(conn, "memory_status_changed", {"record_id": record_id, "status": status, "reason": reason},
                     task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)
