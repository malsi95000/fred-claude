"""Équilibre des trois objectifs permanents (mémo V2.5.1 ; seuil : décision D24 ouverte).

Le propriétaire a fixé trois objectifs d'importance égale et laisse Fred choisir la part de chacun.
Le noyau ne plafonne donc pas la pérennité : il mesure la répartition sur une période glissante et,
au-delà d'un seuil (ou pour un objectif délaissé), demande une justification en revue. Sans
justification, le propriétaire est averti. Les allocations de Fred guident l'ordre de réclamation des
tâches (core/tasks.py) : aucun objectif doté d'une allocation n'est affamé.
"""

from __future__ import annotations

from typing import Any

import psycopg

from ..settings import Config, eur, fmt_eur

DOMAINS = ("project", "improvement", "continuity")


def report(conn: psycopg.Connection, cfg: Config) -> dict[str, Any]:
    bal = cfg.section("balance")
    days = int(bal.get("window_days", 30))
    max_share = float(bal.get("max_share", 0.70))
    min_total = eur(float(bal.get("min_total_eur", 0.50)))
    spend = {d: 0 for d in DOMAINS}
    for r in conn.execute(
            """SELECT g.goal_domain AS domain, coalesce(sum(budget_exposure(r.reservation_id)), 0)::bigint AS s
               FROM spend_ledger r JOIN tasks t ON t.id = r.task_id JOIN goals g ON g.id = t.goal_id
               WHERE r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL
                 AND r.created_at > now() - make_interval(days => %s)
               GROUP BY 1""", (days,)).fetchall():
        spend[r["domain"]] = int(r["s"])
    total = sum(spend.values())
    shares = {d: (spend[d] / total if total else 0.0) for d in DOMAINS}
    flags: list[str] = []
    if total >= min_total:
        for d in DOMAINS:
            if shares[d] > max_share:
                flags.append(f"{d} : {shares[d]:.0%} de la dépense des {days} derniers jours (seuil {max_share:.0%})")
            elif spend[d] == 0:
                flags.append(f"{d} : aucune dépense depuis {days} jours")
    allocations = {r["goal_domain"]: fmt_eur(r["planned_eur_micros"]) for r in conn.execute(
        """SELECT DISTINCT ON (goal_domain) goal_domain, planned_eur_micros FROM objective_allocations
           WHERE month = date_trunc('month', now())::date ORDER BY goal_domain, created_at DESC""").fetchall()}
    return {"window_days": days, "spend": {d: fmt_eur(v) for d, v in spend.items()},
            "shares": {d: round(s, 2) for d, s in shares.items()}, "allocations": allocations,
            "flags": flags, "justification_required": bool(flags)}
