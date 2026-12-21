"""Connexions PostgreSQL (psycopg 3) et petits utilitaires."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def _default(obj: Any) -> Any:
    if isinstance(obj, (UUID, Decimal)):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    raise TypeError(f"non sérialisable : {type(obj)!r}")


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=_default, ensure_ascii=False, sort_keys=True)


def jsonb(obj: Any) -> Jsonb:
    return Jsonb(obj, dumps=dumps)


def connect(dsn: str, autocommit: bool = True) -> psycopg.Connection:
    """Connexion en autocommit : les unités atomiques utilisent `with conn.transaction()`."""
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=autocommit)


def set_actor(conn: psycopg.Connection, root_task_id: UUID | None, depth: int = 0) -> None:
    """Déclare le contexte d'acteur pour la transaction en cours (RLS de la mémoire, §5.7)."""
    conn.execute("SELECT set_config('fred.root_task_id', %s, true), set_config('fred.depth', %s, true)",
                 (str(root_task_id) if root_task_id else "", str(depth)))


def db_now(conn: psycopg.Connection) -> datetime:
    return conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
