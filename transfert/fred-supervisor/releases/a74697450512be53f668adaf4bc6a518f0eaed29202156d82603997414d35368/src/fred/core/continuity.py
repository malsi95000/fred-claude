"""ContinuityManager (§6.6) : signaux déterministes et réflexes, sans appel au LLM ; réponses sourcées.

Face à une pression budgétaire, les réflexes immédiats sont déterministes (espacer les revues) :
répondre à un manque de budget par des appels au LLM aggraverait le manque. La revue est avancée au
plus une fois par type de signal et par jour ; c'est elle qui conçoit ensuite les stratégies.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from .. import journal
from ..economics import snapshot as snap
from ..settings import Config, fmt_eur
from . import guards, tasks


def signal_today(conn: psycopg.Connection, signal: str) -> bool:
    row = conn.execute(
        """SELECT 1 FROM events WHERE kind = 'continuity_signal' AND payload->>'signal' = %s
           AND ts >= date_trunc('day', now()) LIMIT 1""", (signal,)).fetchone()
    return row is not None


def low_consumption(conn: psycopg.Connection) -> bool:
    """Réflexe actif : un signal de pression budgétaire a été émis aujourd'hui."""
    return signal_today(conn, "budget_pressure")


def observe(conn: psycopg.Connection, cfg: Config) -> list[dict[str, Any]]:
    """Mesures du noyau ; chaque signal indique sa source."""
    found: list[dict[str, Any]] = []
    s = snap.compute(conn, cfg)
    ratio = float(cfg.continuity.get("budget_pressure_ratio", 0.2))
    cap = s.llm_month_ceiling.micros
    lim = snap.limits(conn).get("llm_api", {})
    per_day = int(lim.get("per_day_eur_micros") or 0)
    if cap and s.llm_month_available.micros < ratio * cap:
        found.append({"signal": "budget_pressure", "severity": "high",
                      "source": "spend_ledger : budget LLM du mois",
                      "description": f"disponible {fmt_eur(s.llm_month_available.micros)} sur {fmt_eur(cap)}"})
    elif per_day and s.spent_today.micros >= per_day:
        found.append({"signal": "budget_pressure", "severity": "medium",
                      "source": "spend_ledger : plafond journalier",
                      "description": f"plafond journalier atteint ({fmt_eur(per_day)})"})
    streak = int(cfg.continuity.get("service_failure_streak", 3))
    last = conn.execute("SELECT status FROM llm_calls ORDER BY created_at DESC LIMIT %s", (streak,)).fetchall()
    if len(last) == streak and all(r["status"] in ("error", "timeout") for r in last):
        found.append({"signal": "service_failure", "severity": "high", "source": "llm_calls",
                      "description": f"{streak} appels LLM consécutifs en échec"})
    return found


def respond(conn: psycopg.Connection, cfg: Config, signals: list[dict[str, Any]], now: datetime) -> list[str]:
    """Signal nouveau du jour : journal, alerte, objectif de continuité, revue avancée (une fois par jour)."""
    actions: list[str] = []
    for sig in signals:
        if signal_today(conn, sig["signal"]):
            continue                                   # signaux répétés dédupliqués
        with conn.transaction():
            event = journal.emit_row(conn, "continuity_signal", sig)
            guards.alert(conn, cfg, f"Signal de continuité : {sig['signal']} — {sig['description']}")
            actions.append(f"signal {sig['signal']} enregistré et signalé au propriétaire")
            if sig["signal"] == "budget_pressure":
                parent = conn.execute("SELECT id FROM goals WHERE permanent AND goal_domain = 'continuity'"
                                      ).fetchone()
                row = conn.execute(
                    """INSERT INTO goals (parent_id, kind, goal_domain, status, title, rationale,
                                          success_criteria, stop_criteria, dedup_key, source_refs)
                       VALUES (%s, 'goal', 'continuity', 'proposed', %s, %s, %s, %s,
                               'continuity:budget_pressure:' || to_char(now(), 'YYYY-MM'), ARRAY[%s])
                       ON CONFLICT (dedup_key) WHERE status NOT IN ('done', 'abandoned')
                       DO UPDATE SET updated_at = now(), rationale = EXCLUDED.rationale,
                                     source_refs = goals.source_refs || EXCLUDED.source_refs
                       RETURNING id""",
                    (parent["id"] if parent else None, "Réduire la consommation du mois",
                     f"Signal sourcé ({sig['source']}) : {sig['description']}. Réflexe déterministe appliqué : "
                     "revues espacées. Stratégies à concevoir en revue, sans dépasser le plafond.",
                     "Budget disponible au-dessus du seuil de pression", "Fin du mois en cours",
                     f"event:{event['id']}")).fetchone()
                actions.append(f"objectif de continuité {row['id']} créé ou actualisé ; revues espacées")
            assessments = int(cfg.continuity.get("max_llm_assessments_per_signal_per_day", 1))
            if assessments > 0 and sig["signal"] != "service_failure":
                tasks.schedule_open_review(conn, now, advance_only=True)
                actions.append("revue avancée pour évaluer le signal")
    return actions
