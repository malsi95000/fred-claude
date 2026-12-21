"""Évaluations de projet (§6.10) : conversion et bornes de la tranche, vérifiées par le noyau."""

from __future__ import annotations

import math

import psycopg

from ..contracts import FinancialSnapshot, Money, ProjectAssessment
from ..settings import Config, eur, fmt_eur


def to_eur_micros(conn: psycopg.Connection, money: Money) -> int:
    if money.currency == "EUR":
        return money.micros
    fx = conn.execute(
        """SELECT rate_to_eur, margin_pct FROM fx_rates
           WHERE currency = %s AND valid_from <= now() AND valid_from >= now() - max_age
           ORDER BY valid_from DESC LIMIT 1""", (money.currency,)).fetchone()
    if not fx:
        raise ValueError(f"aucun taux de change valide pour {money.currency}")
    return math.ceil(money.micros * float(fx["rate_to_eur"]) * (1 + float(fx["margin_pct"]) / 100))


def autonomy_cap(conn: psycopg.Connection, domain: str | None) -> dict | None:
    """Plafond de tranche du palier d'autonomie (§6.10), écrit par le superviseur seul ; None sans superviseur."""
    if not domain or not conn.execute("SELECT to_regclass('supervisor.autonomy_caps') IS NOT NULL AS ok"
                                      ).fetchone()["ok"]:
        return None
    return conn.execute("SELECT tier, max_stage_eur_micros FROM supervisor.autonomy_caps WHERE goal_domain = %s",
                        (domain,)).fetchone()


def check_stage(conn: psycopg.Connection, cfg: Config, assessment: ProjectAssessment,
                snapshot: FinancialSnapshot, first_stage: bool, domain: str | None = None) -> tuple[int, str | None]:
    """Renvoie (plafond de tranche en micro-euros, erreur éventuelle)."""
    try:
        stage = to_eur_micros(conn, assessment.next_stage.max_cost)
    except ValueError as exc:
        return 0, str(exc)
    if stage <= 0:
        return stage, "le coût maximal de la tranche doit être positif"
    if first_stage:
        cap = eur(cfg.first_start.get("first_stage_max_eur", 1.0))
        if stage > cap:
            return stage, f"première tranche {fmt_eur(stage)} > plafond de première tranche {fmt_eur(cap)}"
    cap = autonomy_cap(conn, domain)
    if cap and stage > cap["max_stage_eur_micros"]:
        return stage, (f"tranche {fmt_eur(stage)} > plafond du palier d'autonomie {cap['tier']} "
                       f"({fmt_eur(cap['max_stage_eur_micros'])}), fixé par le superviseur sur preuves vérifiées")
    free = snapshot.llm_month_available.micros - snapshot.operating_reserve.micros
    if stage > free:
        return stage, f"tranche {fmt_eur(stage)} > budget disponible hors réserve {fmt_eur(free)}"
    return stage, None
