"""Règle de reprise, rythme budgétaire, réserve et stagnation (§6.8)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fred.contracts import Money, ReservationKind
from fred.core import tasks
from fred.economics import snapshot as snap
from fred.errors import BudgetExceeded
from fred.inference.fake import call, respond
from fred.policy.budget import BudgetGuard

from conftest import make_step, one, step


def test_pacing_spreads_spending_over_the_day():
    day = datetime(2026, 12, 5, tzinfo=timezone.utc)
    per_day, advance = 660_000, 500_000
    assert snap.pacing(per_day, advance, day, day) == advance
    assert snap.pacing(per_day, advance, day, day + timedelta(hours=12)) == 330_000 + advance
    t = snap.next_pacing_time(per_day, advance, spent_today=600_000, need=250_000, day_start=day)
    assert snap.pacing(per_day, advance, day, t) >= 600_000 + 250_000 - 1


def test_at48_many_fast_cycles_never_exceed_caps(worker_conn, admin):
    bg, task = BudgetGuard(), make_step(worker_conn)
    opened = 0
    for _ in range(100):
        try:
            env = bg.reserve(worker_conn, "llm_api", Money(micros=250_000, currency="EUR"),
                             ReservationKind.CYCLE_ENVELOPE, task)
        except BudgetExceeded:
            continue
        child = bg.reserve(worker_conn, "llm_api", Money(micros=200_000, currency="EUR"), ReservationKind.CALL,
                           task, env)
        bg.commit(worker_conn, child, Money(micros=200_000, currency="EUR"))
        bg.close(worker_conn, env)
        opened += 1
    committed, open_ = snap.exposure(admin, "llm_api", "day")
    assert committed + open_ <= 660_000                  # plafond journalier jamais dépassé
    assert opened == 3


def test_at45_progress_requeues_at_once_but_a_due_review_goes_first(make_rt, admin):
    script = [respond(call("write_document", name=f"doc{i}.md", content=f"contenu {i}")) for i in range(10)]
    rt = make_rt(script)
    task = make_step(rt.conn)
    step(rt)
    row = admin.execute("SELECT state, run_after <= now() AS now_ok, cycles_since_review FROM tasks WHERE id = %s",
                        (task,)).fetchone()
    assert row["state"] == "ready" and row["now_ok"] and row["cycles_since_review"] == 1
    assert one(admin, "SELECT outcome FROM cycles") == "progress"
    admin.execute("UPDATE tasks SET run_after = now() - interval '1 second' WHERE kind = 'review'")
    claimed = tasks.claim_next(rt.conn, rt.worker_id, 60)
    assert claimed["kind"] == "review"                    # pas de famine de la revue
    assert one(admin, "SELECT count(*) FROM tasks WHERE kind = 'review'") == 1


def test_at52_stagnation_backs_off_then_asks_the_review(make_rt, admin):
    script = []
    for i in range(3):
        script += [respond(call("record_memory", kind="fact", content=f"rien de neuf {i}")),
                   respond(call("finish_cycle", summary="pas d'avancée"))]
    rt = make_rt(script)
    task = make_step(rt.conn)
    delays = []
    for _ in range(3):
        step(rt)
        row = admin.execute("SELECT stagnant_cycles, needs_review, extract(epoch FROM run_after - now()) AS s "
                            "FROM tasks WHERE id = %s", (task,)).fetchone()
        delays.append((row["stagnant_cycles"], row["needs_review"], row["s"]))
        admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    assert delays[0][0] == 1 and 9 * 60 < delays[0][2] <= 10 * 60
    assert delays[1][0] == 2 and 19 * 60 < delays[1][2] <= 20 * 60
    assert delays[2][1] is True                           # au troisième : needs_review
    assert one(admin, "SELECT run_after <= now() FROM tasks WHERE kind = 'review'")   # revue avancée
    assert one(admin, "SELECT count(*) FROM tasks WHERE kind = 'review'") == 1          # jamais deux
    claimed = tasks.claim_next(rt.conn, rt.worker_id, 60)
    assert claimed["kind"] == "review"                    # la tâche marquée n'est plus réclamable


def test_at12_idle_means_no_llm_call(make_rt):
    rt = make_rt([])
    assert step(rt) == "idle"
    assert rt.llm.requests == []


def test_operating_reserve_defers_production_not_reviews(make_rt, admin):
    rt = make_rt([respond(call("finish_cycle", summary="fin"))])
    task = make_step(rt.conn)
    reserve = snap.operating_reserve(admin, rt.cfg, 250_000)
    admin.execute("UPDATE budget_limits SET per_month_eur_micros = %s WHERE category = 'llm_api'",
                  (reserve + 100_000,))
    assert step(rt) == "deferred"
    assert one(admin, "SELECT payload->>'reason' FROM events WHERE kind = 'cycle_deferred'") == "operating_reserve"
    assert rt.llm.requests == []
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    assert step(rt) == "cycle"                            # la revue, elle, puise dans la réserve
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "ready"
