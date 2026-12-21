"""Instantané financier (§6.9) et allocations par objectif (mémo V2.5.1)."""

from __future__ import annotations

from fred.core.context import SNAPSHOT_TAG
from fred.core.worker import Worker
from fred.economics import snapshot as snap
from fred.inference.fake import DemoFakeLLM, call, respond
from fred.settings import fmt_eur

from conftest import make_step, one, step


def test_at46_second_call_sees_recomputed_snapshot(make_rt, admin, cfg):
    rt = make_rt([respond(call("record_memory", kind="fact", content="premier appel")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    first_cost = one(admin, "SELECT cost_micros FROM llm_calls ORDER BY created_at LIMIT 1")
    last1 = rt.llm.requests[0].messages[-1]["content"]
    last2 = rt.llm.requests[1].messages[-1]["content"]
    assert last1.startswith(SNAPSHOT_TAG) and "Cycle en cours : engagé 0,00 €" in last1
    assert f"Cycle en cours : engagé {fmt_eur(first_cost)}" in last2
    limit = int(cfg.finance["snapshot_max_tokens"]) * 3
    assert len(last2) <= limit + len(SNAPSHOT_TAG) + 1


def test_at58_spend_by_objective_matches_the_ledger(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    w.run(until_idle=True)
    s = snap.compute(admin, cfg)
    committed, open_ = snap.exposure(admin, None, "month")
    assert sum(m.micros for m in s.by_objective.values()) == committed + open_
    assert set(s.by_objective) <= {"project", "improvement", "continuity", "pilotage"}


def test_at56_allocations_are_bounded_and_raise_no_limit(make_rt, admin):
    before = admin.execute("SELECT * FROM budget_limits ORDER BY category").fetchall()
    rt = make_rt([respond(call("record_allocation", domain="improvement", planned_eur=1000.0, rationale="trop")),
                  respond(call("record_allocation", domain="improvement", planned_eur=5.0, rationale="raisonnable")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    states = [r["state"] for r in admin.execute(
        "SELECT state FROM tool_executions WHERE tool = 'record_allocation' ORDER BY created_at").fetchall()]
    assert states == ["failed", "succeeded"]
    assert one(admin, "SELECT planned_eur_micros FROM objective_allocations") == 5_000_000
    assert admin.execute("SELECT * FROM budget_limits ORDER BY category").fetchall() == before
