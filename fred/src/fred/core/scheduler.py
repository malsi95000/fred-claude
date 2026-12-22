"""CycleScheduler (§6.8) : quand un cycle peut s'ouvrir, et ce qui suit sa clôture.

Ces règles ne choisissent jamais quoi faire : elles décident seulement quand un cycle peut s'ouvrir
et quand une tâche doit être réexaminée par la revue. Le noyau définit les mécanismes ; Fred, ses stratégies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from ..contracts import CycleOutcome, SchedulingVerdict
from ..economics import snapshot as snap
from ..settings import Config


def may_open_cycle(conn: psycopg.Connection, cfg: Config, task: dict[str, Any]) -> SchedulingVerdict:
    """Règles 3 (rythme budgétaire) et 4 (réserve de fonctionnement)."""
    if task["kind"] == "mandate":        # déjà payé : pris sur l'enveloppe du parent, comptée en plein
        return SchedulingVerdict(may_open=True)
    if task.get("needs_review"):
        return SchedulingVerdict(may_open=False, reason="needs_review")
    s = snap.compute(conn, cfg, task)
    lim = snap.limits(conn).get("llm_api", {})
    per_cycle = int(lim.get("per_cycle_eur_micros") or 0)
    if s.spent_today.micros + per_cycle > s.pacing_allowed_now.micros:
        return SchedulingVerdict(may_open=False, run_after=s.next_pacing_time, reason="pacing")
    if task["kind"] not in ("review", "first_start"):
        if s.llm_month_available.micros - per_cycle < s.operating_reserve.micros:
            month_start = conn.execute(
                "SELECT date_trunc('month', now()) + interval '1 month' AS t").fetchone()["t"]
            return SchedulingVerdict(may_open=False, run_after=month_start, reason="operating_reserve")
    return SchedulingVerdict(may_open=True)


@dataclass
class NextStep:
    run_after: datetime
    stagnant_cycles: int
    needs_review: bool
    reason: str


def clamp_minutes(cfg: Config, minutes: int | None, default: int) -> int:
    lo = int(cfg.scheduler.get("rest_min_minutes", 10))
    hi = int(cfg.scheduler.get("rest_max_minutes", 1440))
    return max(lo, min(hi, minutes if minutes is not None else default))


def next_after_cycle(cfg: Config, task: dict[str, Any], outcome: CycleOutcome, rest_minutes: int | None,
                     now: datetime, budget_retry_at: datetime | None = None) -> NextStep:
    """Règle 2 : échéance de la tâche selon le résultat mesuré du cycle."""
    sched = cfg.scheduler
    stagnant = int(task.get("stagnant_cycles") or 0)
    needs = False
    reason = outcome.value
    if outcome == CycleOutcome.PROGRESS:
        stagnant, run_after = 0, now
    elif outcome == CycleOutcome.REST:
        run_after = now + timedelta(minutes=clamp_minutes(cfg, rest_minutes, int(sched.get("rest_min_minutes", 10))))
    elif outcome in (CycleOutcome.NO_PROGRESS, CycleOutcome.ERROR):
        stagnant += 1
        base = int(sched.get("backoff_base_minutes", 10))
        delay = min(24 * 60, base * 2 ** (stagnant - 1))
        run_after = now + timedelta(minutes=delay)
        if stagnant >= int(sched.get("stagnation_cycles", 3)):
            needs, reason = True, "stagnation"
    elif outcome == CycleOutcome.BUDGET_STOP:
        run_after = budget_retry_at or (now + timedelta(hours=1))
    else:                                   # PAUSED : la pause bloque déjà toute réclamation
        run_after = now
    if int(task.get("cycles_since_review") or 0) + 1 >= int(sched.get("max_cycles_between_reviews", 10)):
        needs, reason = True, "checkpoint"
    return NextStep(run_after=run_after, stagnant_cycles=stagnant, needs_review=needs, reason=reason)


def review_delay_minutes(cfg: Config, proposed: int | None, low_consumption: bool) -> int:
    minutes = clamp_minutes(cfg, proposed, int(cfg.scheduler.get("review_default_minutes", 60)))
    if low_consumption:
        minutes = max(minutes, int(cfg.continuity.get("low_consumption_review_minutes", 240)))
    return minutes
