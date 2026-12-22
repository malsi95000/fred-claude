"""Tranche contraignante (§6.10, phase 2).

Quand le coût engagé depuis la dernière évaluation atteint le plafond de la tranche, l'objectif passe en
`blocked` et la revue est avancée : elle doit produire une nouvelle version de l'évaluation pour continuer.
La base calcule le coût de la tranche (`goal_stage_spent`) et refuse, par trigger, une tranche plus grosse
après une tranche ratée (pas de « quitte ou double ») ou une tranche déclarée réussie sans preuve du noyau.
Pendant la tranche, l'enveloppe de chaque cycle est réduite au reste de la tranche : le plafond tient.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from .. import journal
from ..settings import Config, eur, fmt_eur


def current(conn: psycopg.Connection, goal_id: UUID | None) -> dict[str, Any] | None:
    if not goal_id:
        return None
    a = conn.execute(
        """SELECT version, stage_max_eur_micros, decision, created_at FROM goal_assessments
           WHERE goal_id = %s ORDER BY version DESC LIMIT 1""", (goal_id,)).fetchone()
    if not a:
        return None
    spent = conn.execute("SELECT goal_stage_spent(%s) AS s", (goal_id,)).fetchone()["s"]
    return {"version": a["version"], "stage_max": int(a["stage_max_eur_micros"]), "spent": int(spent),
            "remaining": int(a["stage_max_eur_micros"]) - int(spent), "decision": a["decision"],
            "since": a["created_at"]}


def min_remaining(cfg: Config) -> int:
    return eur(float(cfg.section("stages").get("min_remaining_eur", 0.02)))


def held_by_mandates(conn: psycopg.Connection, goal_id: UUID | None) -> bool:
    """Un mandat actif garde ouverte l'enveloppe de son cycle parent : la tranche paraît plus consommée qu'elle ne l'est."""
    return goal_id is not None and conn.execute(
        """SELECT 1 FROM mandates m JOIN tasks t ON t.id = m.parent_task_id
           WHERE t.goal_id = %s AND m.finished_at IS NULL LIMIT 1""", (goal_id,)).fetchone() is not None


def block_if_exhausted(conn: psycopg.Connection, cfg: Config, goal_id: UUID | None, now: datetime, *,
                       unusable: bool = False) -> bool:
    """Bloque l'objectif si sa tranche est épuisée ; renvoie True si l'objectif est (déjà ou désormais) bloqué.
    unusable : le reste, même au-dessus du seuil, vient de ne pas suffire à un seul appel."""
    from ..core import tasks                     # import local : core dépend déjà d'economics
    if held_by_mandates(conn, goal_id):          # enveloppe exposée en plein : le coût réel n'est pas encore connu
        return False
    st = current(conn, goal_id)
    if st is None or (st["remaining"] >= min_remaining(cfg) and not unusable):
        return False
    with conn.transaction():
        row = conn.execute("""UPDATE goals SET status = 'blocked', updated_at = now()
                              WHERE id = %s AND status = 'active' RETURNING id""", (goal_id,)).fetchone()
        if row:
            journal.emit(conn, "stage_exhausted",
                         {"goal_id": goal_id, "version": st["version"], "stage_max": fmt_eur(st["stage_max"]),
                          "spent": fmt_eur(st["spent"])}, goal_id=goal_id)
            tasks.schedule_open_review(conn, now, advance_only=True)
    return True


def blocked_goals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    out = []
    for g in conn.execute("""SELECT id, title, goal_domain FROM goals WHERE status = 'blocked' AND NOT permanent
                             ORDER BY updated_at LIMIT 10""").fetchall():
        st = current(conn, g["id"])
        out.append({"goal_id": g["id"], "title": g["title"], "domain": g["goal_domain"],
                    "stage": None if st is None else {"version": st["version"],
                                                      "stage_max": fmt_eur(st["stage_max"]),
                                                      "spent": fmt_eur(st["spent"])}})
    return out
