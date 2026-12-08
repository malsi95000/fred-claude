"""Accès à la base : rôle fred_admin (propriétaire du schéma `supervisor`), superutilisateur pour créer et
supprimer les bases de restauration et d'évaluation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .settings import Settings

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def connect(s: Settings, dbname: str | None = None, user: str | None = None) -> psycopg.Connection:
    return psycopg.connect(s.dsn(dbname, user), autocommit=True, row_factory=dict_row)


def jsonb(obj: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(obj, default=str)))


def init_schema(s: Settings, dbname: str | None = None) -> None:
    """Crée le schéma `supervisor`, y déplace les objets du propriétaire, puis ajoute ceux des phases
    suivantes ; chaque fichier est rejouable et appliqué dans sa transaction, dans l'ordre."""
    with connect(s, dbname) as conn:
        for path in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql")):
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))


def has_schema(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT to_regclass('supervisor.registry') IS NOT NULL AS ok").fetchone()["ok"]


def create_database(s: Settings, name: str) -> None:
    with psycopg.connect(s.dsn("postgres", s.superuser), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}" OWNER {s.admin_user}')


def drop_database(s: Settings, name: str) -> None:
    with psycopg.connect(s.dsn("postgres", s.superuser), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
