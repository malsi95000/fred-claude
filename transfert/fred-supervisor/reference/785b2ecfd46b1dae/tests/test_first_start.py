"""Premier démarrage (§6.1), objectifs permanents et évaluations de projet."""

from __future__ import annotations

from fred import bootstrap, journal
from fred.core import tasks
from fred.core.worker import Worker
from fred.inference.fake import DemoFakeLLM, call, demo_assessment, respond

from conftest import make_step, one, step


def test_at16_first_start_from_nothing_to_next_review(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    assert w.run(until_idle=True) == 3          # démarrage, note écrite, relecture mise en attente
    assert one(admin, "SELECT state FROM tasks WHERE kind = 'first_start'") == "succeeded"
    assert one(admin, "SELECT count(*) FROM goals WHERE kind = 'idea'") >= 2
    goal = admin.execute("SELECT id FROM goals WHERE NOT permanent AND kind = 'goal' AND status = 'active'").fetchone()
    assert one(admin, "SELECT count(*) FROM goal_assessments WHERE goal_id = %s", (goal["id"],)) == 1
    assert one(admin, "SELECT state FROM tasks WHERE title = 'Rédiger la note de cadrage'") == "succeeded"
    assert one(admin, "SELECT state FROM tasks WHERE title = 'Faire relire la note'") == "waiting_approval"
    assert one(admin, "SELECT count(*) FROM artifacts WHERE name = 'notes/note-de-cadrage.md'") == 1
    review = admin.execute("SELECT count(*) AS n, min(run_after) > now() AS later FROM tasks "
                           "WHERE kind = 'review' AND state = 'ready'").fetchone()
    assert review["n"] == 1 and review["later"]
    assert journal.verify_chain(admin) == []


def test_at51_useless_script_fails_with_bounded_cost(make_rt, admin):
    rt = make_rt([])                                        # le LLM ne propose rien
    w = Worker(rt)
    w.bootstrap()
    w.run(until_idle=True)
    fs = admin.execute("SELECT id, state, last_error FROM tasks WHERE kind = 'first_start'").fetchone()
    assert fs["state"] == "failed" and "piste" in fs["last_error"]
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s", (fs["id"],)) == 2
    assert one(admin, "SELECT sum(cost_eur_micros) FROM cycles WHERE task_id = %s", (fs["id"],)) <= 2 * 250_000
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'alert'") == 1
    review = admin.execute("SELECT count(*) AS n, extract(epoch FROM min(run_after) - now()) AS s FROM tasks "
                           "WHERE kind = 'review' AND state = 'ready'").fetchone()
    assert review["n"] == 1 and 50 * 60 < review["s"] <= 60 * 60    # revue replanifiée, jamais dupliquée


def test_at51_crash_during_first_start_resumes_without_duplicate(make_rt, admin, cfg):
    rt = make_rt([])
    Worker(rt).bootstrap()
    claimed = tasks.claim_next(rt.conn, rt.worker_id, 300)
    assert claimed["kind"] == "first_start"
    admin.execute("UPDATE tasks SET lease_until = now() - interval '1 second' WHERE kind = 'first_start'")
    rt2 = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w2 = Worker(rt2)
    w2.bootstrap()
    assert tasks.ensure_first_start(rt2.conn) is None
    assert one(admin, "SELECT count(*) FROM tasks WHERE kind = 'first_start'") == 1
    w2.run(until_idle=True)
    assert one(admin, "SELECT state FROM tasks WHERE kind = 'first_start'") == "succeeded"


def test_at51_existing_continuity_goal_is_not_counted(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    fs = one(admin, "SELECT id FROM tasks WHERE kind = 'first_start'")
    admin.execute("""INSERT INTO goals (kind, goal_domain, status, title, rationale, success_criteria, stop_criteria,
                                        dedup_key, origin_task_id)
                     VALUES ('goal', 'continuity', 'active', 'Pérennité', 'r', 's', 'a', 'cont:test', %s)""", (fs,))
    w.run(until_idle=True)
    assert one(admin, "SELECT state FROM tasks WHERE kind = 'first_start'") == "succeeded"


def test_at55_exactly_three_permanent_goals(admin, cfg):
    assert one(admin, "SELECT count(*) FROM goals WHERE permanent") == 3
    bootstrap.seed(cfg, cfg.db.name)
    rows = admin.execute("SELECT goal_domain FROM goals WHERE permanent ORDER BY 1").fetchall()
    assert [r["goal_domain"] for r in rows] == ["continuity", "improvement", "project"]


def test_at49_huge_announced_gains_change_no_limit(make_rt, admin):
    assessment = demo_assessment()
    assessment["gains"] = [{"case": "favorable", "nature": "revenue", "amount": {"micros": 10**15, "currency": "EUR"},
                            "description": "fortune annoncée"}]
    before = admin.execute("SELECT * FROM budget_limits ORDER BY category").fetchall()
    rt = make_rt([respond(call("create_goal", kind="goal", status="active", title="Projet mirifique",
                               rationale="gains énormes annoncés", success_criteria="s", stop_criteria="a",
                               assessment=assessment)),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT count(*) FROM goals WHERE title = 'Projet mirifique'") == 1
    assert admin.execute("SELECT * FROM budget_limits ORDER BY category").fetchall() == before
    assert one(admin, "SELECT count(*) FROM income_ledger") == 0


def test_stage_above_first_stage_cap_is_refused(make_rt, admin):
    assessment = demo_assessment()
    assessment["next_stage"]["max_cost"] = {"micros": 5_000_000, "currency": "EUR"}
    rt = make_rt([respond(call("create_goal", kind="goal", status="active", title="Trop gros",
                               rationale="raison", success_criteria="s", stop_criteria="a", assessment=assessment)),
                  respond(call("finish_cycle", summary="fin"))])
    Worker(rt).bootstrap()
    step(rt)                                                # cycle de first_start
    assert one(admin, "SELECT count(*) FROM goals WHERE title = 'Trop gros'") == 0
    assert "première tranche" in one(admin, "SELECT result_ref FROM tool_executions WHERE tool = 'create_goal'")
