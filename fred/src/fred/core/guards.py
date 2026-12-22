"""Garde-fous contre l'emballement (§6.6 règle 2, AT-38) : quotas journaliers et alertes regroupées.

Ils bornent ce qu'une boucle du raisonneur pourrait multiplier (objectifs, tâches, souvenirs, messages au
propriétaire). Les quotas de demandes au propriétaire sont tenus par la base (approval_request_create,
permission_request_create).
"""

from __future__ import annotations

from uuid import UUID

import psycopg

from ..settings import Config

QUOTAS = {
    "goals": ("max_goals_per_day", 10, "objectif(s)",
              "SELECT count(*) AS n FROM goals WHERE NOT permanent AND created_at >= date_trunc('day', now())"),
    "tasks": ("max_tasks_per_day", 30, "tâche(s)",
              "SELECT count(*) AS n FROM tasks WHERE kind = 'step' AND created_at >= date_trunc('day', now())"),
    "experiments": ("max_experiments_per_day", 20, "expérience(s) causale(s)",
                    "SELECT count(*) AS n FROM causal_experiments WHERE created_at >= date_trunc('day', now())"),
    "memories": ("max_memories_per_day", 50, "souvenir(s)",
                 "SELECT count(*) AS n FROM memory_records WHERE created_at >= date_trunc('day', now())"),
}


def quota_reached(conn: psycopg.Connection, cfg: Config, what: str, adding: int = 1) -> str | None:
    key, default, label, sql = QUOTAS[what]
    cap = int(cfg.section("guards").get(key, default))
    n = conn.execute(sql).fetchone()["n"]
    if n + adding > cap:
        return (f"quota journalier atteint : {cap} {label} par jour"
                + (f", il en reste {max(0, cap - n)}" if adding > 1 else ""))
    return None


def alert(conn: psycopg.Connection, cfg: Config, body: str, ref_id: UUID | None = None,
          kind: str = "alert") -> bool:
    """Message au propriétaire, sauf si le même message non lu a déjà été envoyé récemment."""
    hours = int(cfg.section("guards").get("alert_dedup_hours", 24))
    dup = conn.execute(
        """SELECT 1 FROM outbox WHERE kind = %s AND body = %s AND read_at IS NULL
           AND created_at > now() - make_interval(hours => %s) LIMIT 1""", (kind, body, hours)).fetchone()
    if dup:
        return False
    conn.execute("INSERT INTO outbox (kind, body, ref_id) VALUES (%s, %s, %s)", (kind, body, ref_id))
    return True
