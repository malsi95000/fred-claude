"""Instantané financier (§6.9) : calculé depuis les registres, jamais mémorisé.

Disponible = plafond − engagé − exposition des réservations ouvertes. Réservé, engagé, disponible et
revenus reçus restent quatre grandeurs distinctes ; les gains non réalisés n'apparaissent jamais.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from ..contracts import FinancialSnapshot, Money
from ..settings import Config, fmt_eur

ROOTS_SQL = """
WITH roots AS (
  SELECT r.amount_eur_micros AS reserved, c.amount_eur_micros AS committed, (rel.id IS NOT NULL) AS released
  FROM spend_ledger r
  LEFT JOIN spend_ledger c ON c.reservation_id = r.reservation_id AND c.entry_type = 'commit'
  LEFT JOIN spend_ledger rel ON rel.reservation_id = r.reservation_id AND rel.entry_type = 'release'
  WHERE r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL
    AND (%(cat)s::text IS NULL OR r.category = %(cat)s)
    AND r.created_at >= date_trunc(%(period)s, now())
)
SELECT coalesce(sum(committed), 0)::bigint AS committed,
       coalesce(sum(reserved) FILTER (WHERE committed IS NULL AND NOT released), 0)::bigint AS open
FROM roots
"""


def exposure(conn: psycopg.Connection, category: str | None, period: str) -> tuple[int, int]:
    """(engagé, réservé ouvert) des réservations racines de la période ('day' ou 'month')."""
    row = conn.execute(ROOTS_SQL, {"cat": category, "period": period}).fetchone()
    return int(row["committed"]), int(row["open"])


def limits(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    return {r["category"]: r for r in conn.execute("SELECT * FROM budget_limits").fetchall()}


def review_cost_estimate(conn: psycopg.Connection, per_cycle: int) -> int:
    row = conn.execute(
        """SELECT avg(c.cost_eur_micros)::bigint AS avg, count(*) AS n FROM (
             SELECT c.cost_eur_micros FROM cycles c JOIN tasks t ON t.id = c.task_id
             WHERE t.kind = 'review' AND c.ended_at IS NOT NULL AND c.cost_eur_micros > 0
             ORDER BY c.ended_at DESC LIMIT 10) c""").fetchone()
    return int(row["avg"]) if row["n"] else per_cycle


def operating_reserve(conn: psycopg.Connection, cfg: Config, per_cycle: int) -> int:
    """Réserve de fonctionnement (§6.8, règle 4) : de quoi tenir les revues jusqu'à la fin du mois."""
    days_left = conn.execute(
        "SELECT ((date_trunc('month', now()) + interval '1 month')::date - now()::date) AS d").fetchone()["d"]
    per_day = int(cfg.scheduler.get("min_reviews_per_day", 1))
    return int(days_left) * per_day * review_cost_estimate(conn, per_cycle)


def pacing(per_day: int, advance: int, day_start: datetime, now: datetime) -> int:
    """Montant autorisé à cet instant : per_day × fraction de la journée écoulée + avance (§6.8, règle 3)."""
    fraction = min(max((now - day_start).total_seconds() / 86400, 0.0), 1.0)
    return int(per_day * fraction) + advance


def next_pacing_time(per_day: int, advance: int, spent_today: int, need: int,
                     day_start: datetime) -> datetime:
    """Instant où le montant autorisé couvrira la dépense du jour plus `need`."""
    if per_day <= 0:
        return day_start + timedelta(days=1)
    seconds = max(spent_today + need - advance, 0) / per_day * 86400
    return day_start + timedelta(seconds=min(seconds, 86400))


def compute(conn: psycopg.Connection, cfg: Config, task: dict[str, Any] | None = None,
            envelope_id: UUID | None = None) -> FinancialSnapshot:
    lim = limits(conn)
    llm = lim.get("llm_api", {})
    total = lim.get("total", {})
    llm_cap = int(llm.get("per_month_eur_micros") or 0)
    per_day = int(llm.get("per_day_eur_micros") or llm_cap)
    per_cycle = int(llm.get("per_cycle_eur_micros") or per_day)
    total_cap = int(total.get("per_month_eur_micros") or 0)

    llm_committed, llm_open = exposure(conn, "llm_api", "month")
    tot_committed, tot_open = exposure(conn, None, "month")
    day_committed, day_open = exposure(conn, "llm_api", "day")
    spent_today = day_committed + day_open

    times = conn.execute("SELECT now() AS now, date_trunc('day', now()) AS day_start").fetchone()
    now, day_start = times["now"], times["day_start"]
    advance = int(cfg.scheduler.get("pacing_advance_cycles", 2)) * per_cycle
    allowed = pacing(per_day, advance, day_start, now)
    next_time = None
    if spent_today + per_cycle > allowed:
        next_time = next_pacing_time(per_day, advance, spent_today, per_cycle, day_start)

    burn_row = conn.execute(
        """SELECT coalesce(sum(amount_eur_micros), 0)::bigint AS s FROM spend_ledger
           WHERE entry_type = 'commit' AND parent_reservation_id IS NULL
             AND created_at >= now() - interval '7 days'""").fetchone()
    burn = int(burn_row["s"]) // 7 if burn_row["s"] else None
    llm_available = llm_cap - llm_committed - llm_open
    runway = round(llm_available / burn, 1) if burn else None

    goal_committed = stage_ceiling = None
    goal_id = task.get("goal_id") if task else None
    if goal_id:
        g = conn.execute(
            """SELECT coalesce(sum(c.amount_eur_micros), 0)::bigint AS s
               FROM spend_ledger c JOIN tasks t ON t.id = c.task_id
               WHERE c.entry_type = 'commit' AND c.parent_reservation_id IS NULL AND t.goal_id = %s""",
            (goal_id,)).fetchone()
        goal_committed = Money(micros=int(g["s"]), currency="EUR")
        a = conn.execute("SELECT stage_max_eur_micros FROM goal_assessments WHERE goal_id = %s "
                         "ORDER BY version DESC LIMIT 1", (goal_id,)).fetchone()
        if a:
            stage_ceiling = Money(micros=int(a["stage_max_eur_micros"]), currency="EUR")

    income = conn.execute(
        """SELECT coalesce(sum(amount_eur_micros), 0)::bigint AS s FROM income_ledger
           WHERE received_at >= date_trunc('month', now())""").fetchone()["s"]

    by_obj = {}
    for r in conn.execute(
            """SELECT coalesce(g.goal_domain, 'pilotage') AS domain,
                      coalesce(sum(coalesce(c.amount_eur_micros, r.amount_eur_micros)), 0)::bigint AS s
               FROM spend_ledger r
               LEFT JOIN spend_ledger c ON c.reservation_id = r.reservation_id AND c.entry_type = 'commit'
               LEFT JOIN spend_ledger rel ON rel.reservation_id = r.reservation_id AND rel.entry_type = 'release'
               LEFT JOIN tasks t ON t.id = r.task_id
               LEFT JOIN goals g ON g.id = t.goal_id
               WHERE r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL AND rel.id IS NULL
                 AND r.created_at >= date_trunc('month', now())
               GROUP BY 1""").fetchall():
        by_obj[r["domain"]] = Money(micros=int(r["s"]), currency="EUR")

    cycle_committed = cycle_envelope = None
    if envelope_id:
        env = conn.execute(
            """SELECT r.amount_eur_micros AS amount,
                      (SELECT coalesce(sum(budget_exposure(c.reservation_id)), 0)::bigint FROM spend_ledger c
                        WHERE c.parent_reservation_id = r.reservation_id AND c.entry_type = 'reserve'
                          AND (c.reservation_kind = 'mandate_envelope'       -- mandat : plus disponible pour le cycle
                               OR EXISTS (SELECT 1 FROM spend_ledger o WHERE o.reservation_id = c.reservation_id
                                          AND o.entry_type = 'commit'))) AS used
               FROM spend_ledger r WHERE r.reservation_id = %s AND r.entry_type = 'reserve'""",
            (envelope_id,)).fetchone()
        if env:
            cycle_committed = Money(micros=int(env["used"]), currency="EUR")
            cycle_envelope = Money(micros=int(env["amount"]), currency="EUR")

    notes = ["coûts du LLM simulé : prix fictifs"] if cfg.model().get("provider") == "fake" else []

    def m(v: int) -> Money:
        return Money(micros=int(v), currency="EUR")

    return FinancialSnapshot(
        observed_at=now,
        llm_month_ceiling=m(llm_cap), llm_month_committed=m(llm_committed),
        llm_month_open_exposure=m(llm_open), llm_month_available=m(llm_available),
        total_month_ceiling=m(total_cap), total_month_available=m(total_cap - tot_committed - tot_open),
        operating_reserve=m(operating_reserve(conn, cfg, per_cycle)),
        pacing_allowed_now=m(allowed), spent_today=m(spent_today), next_pacing_time=next_time,
        daily_burn_7d=m(burn) if burn is not None else None, runway_days=runway,
        goal_committed=goal_committed, stage_ceiling=stage_ceiling,
        verified_income_month=m(income), cycle_committed=cycle_committed, cycle_envelope=cycle_envelope,
        by_objective=by_obj, notes=notes)


def render(s: FinancialSnapshot) -> str:
    """Texte court destiné au LLM (couche 7 du contexte, §9.1)."""
    parts = [
        f"Instantané financier ({s.observed_at:%Y-%m-%d %H:%M}) — LLM ce mois : engagé "
        f"{fmt_eur(s.llm_month_committed.micros)}, réservé en cours {fmt_eur(s.llm_month_open_exposure.micros)}, "
        f"disponible {fmt_eur(s.llm_month_available.micros)} sur {fmt_eur(s.llm_month_ceiling.micros)}.",
        f"Enveloppe totale : disponible {fmt_eur(s.total_month_available.micros)} sur "
        f"{fmt_eur(s.total_month_ceiling.micros)}. Réserve de fonctionnement : {fmt_eur(s.operating_reserve.micros)}.",
        f"Aujourd'hui : dépensé {fmt_eur(s.spent_today.micros)}, autorisé {fmt_eur(s.pacing_allowed_now.micros)}.",
    ]
    if s.cycle_envelope is not None:
        parts.append(f"Cycle en cours : engagé {fmt_eur(s.cycle_committed.micros)} sur une enveloppe de "
                     f"{fmt_eur(s.cycle_envelope.micros)}.")
    if s.runway_days is not None:
        parts.append(f"Jours d'autonomie : {s.runway_days}.")
    if s.goal_committed is not None:
        stage = fmt_eur(s.stage_ceiling.micros) if s.stage_ceiling else "—"
        parts.append(f"Objectif en cours : {fmt_eur(s.goal_committed.micros)} engagés, tranche {stage}.")
    parts.append(f"Revenus vérifiés du mois : {fmt_eur(s.verified_income_month.micros)}.")
    return " ".join(parts)


def slot(cfg: Config) -> str:
    """Place réservée dans le brouillon : l'instantané y est compté à sa taille maximale."""
    return "x" * (int(cfg.finance.get("snapshot_max_tokens", 200)) * 3)


def fits(cfg: Config, text: str) -> str:
    limit = int(cfg.finance.get("snapshot_max_tokens", 200)) * 3
    return text if len(text) <= limit else text[: limit - 1] + "…"


def ceil_div(a: int, b: int) -> int:
    return math.ceil(a / b)


def goal_domain_of(conn: psycopg.Connection, goal_id: UUID | None) -> str | None:
    if not goal_id:
        return None
    row = conn.execute("SELECT goal_domain FROM goals WHERE id = %s", (goal_id,)).fetchone()
    return row["goal_domain"] if row else None
