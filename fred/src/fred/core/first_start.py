"""Contrat de `first_start` (§6.1, V2.5.1) : conditions d'acceptation vérifiées par le noyau."""

from __future__ import annotations

from typing import Any

import psycopg

from ..economics import snapshot as snap
from ..settings import Config, eur, fmt_eur


def check(conn: psycopg.Connection, cfg: Config, task: dict[str, Any]) -> tuple[bool, list[str]]:
    """Ne comptent que les objectifs créés par first_start (origin_task_id), jamais les permanents."""
    reasons: list[str] = []
    ideas = conn.execute("SELECT count(*) AS n FROM goals WHERE origin_task_id = %s AND kind = 'idea'",
                         (task["id"],)).fetchone()["n"]
    if ideas < 2:
        reasons.append(f"{ideas} piste(s) enregistrée(s) au lieu d'au moins deux")
    goals = conn.execute(
        """SELECT id FROM goals WHERE origin_task_id = %s AND kind IN ('goal', 'project')
           AND status = 'active' AND goal_domain = 'project' AND NOT permanent""", (task["id"],)).fetchall()
    if len(goals) != 1:
        reasons.append(f"{len(goals)} nouvel(s) objectif(s) de projet actif(s) au lieu d'exactement un")
        return False, reasons
    goal_id = goals[0]["id"]
    a = conn.execute("SELECT stage_max_eur_micros FROM goal_assessments WHERE goal_id = %s "
                     "ORDER BY version DESC LIMIT 1", (goal_id,)).fetchone()
    if not a:
        reasons.append("objectif sans évaluation de projet")
    else:
        cap = eur(cfg.first_start.get("first_stage_max_eur", 1.0))
        s = snap.compute(conn, cfg, task)
        free = s.llm_month_available.micros - s.operating_reserve.micros
        if a["stage_max_eur_micros"] > cap:
            reasons.append(f"première tranche au-dessus du plafond ({fmt_eur(cap)})")
        if a["stage_max_eur_micros"] > free:
            reasons.append(f"première tranche au-dessus du budget disponible hors réserve ({fmt_eur(free)})")
    ready = conn.execute("SELECT count(*) AS n FROM tasks WHERE goal_id = %s AND kind = 'step' AND state = 'ready'",
                         (goal_id,)).fetchone()["n"]
    if ready < 1:
        reasons.append("aucune tâche prête rattachée à l'objectif")
    return not reasons, reasons


def cycles_done(conn: psycopg.Connection, task_id: Any) -> int:
    return conn.execute("SELECT count(*) AS n FROM cycles WHERE task_id = %s AND ended_at IS NOT NULL",
                        (task_id,)).fetchone()["n"]
