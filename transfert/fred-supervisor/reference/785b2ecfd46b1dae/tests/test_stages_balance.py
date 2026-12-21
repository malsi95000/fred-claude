"""Tranches contraignantes (§6.10), pas de quitte ou double, équilibre des trois objectifs (mémo V2.5.1 :
AT-40/AT-44 adaptés), réponses de pérennité sourcées (AT-38), espace de fichiers et contrôle de santé."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from fred import cli, journal
from fred.core import health, tasks
from fred.core.worker import Worker
from fred.db import jsonb
from fred.inference.fake import DemoFakeLLM, _eur, call, demo_assessment, respond

from conftest import make_goal, make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))


def assessment(max_eur: float, decision: str = "explore") -> dict:
    a = demo_assessment()
    a["next_stage"]["max_cost"] = _eur(max_eur)
    a["decision"] = decision
    return a


def blocked_goal(rt, admin, stage_micros: int = 10_000):
    """Objectif actif dont la tranche (0,01 €) est sous le minimum utile (0,02 €) : bloqué au premier cycle."""
    goal = make_goal(rt.conn)
    admin.execute("""INSERT INTO goal_assessments (goal_id, version, assessment, decision, stage_max_eur_micros)
                     VALUES (%s, 1, %s, 'explore', %s)""", (goal, jsonb(demo_assessment()), stage_micros))
    task = make_step(rt.conn, goal_id=goal)
    assert step(rt) == "deferred"
    return goal, task


def reassess(goal, outcome: str, max_eur: float, decision: str = "explore") -> object:
    return respond(call("reassess_goal", goal_id=str(goal), stage_outcome=outcome,
                        assessment=assessment(max_eur, decision)))


def results(admin, tool: str) -> list[dict]:
    return [{"state": r["state"], **json.loads(r["result_ref"] or "{}")} for r in admin.execute(
        "SELECT state, result_ref FROM tool_executions WHERE tool = %s ORDER BY created_at", (tool,)).fetchall()]


def test_exhausted_stage_blocks_goal_before_any_llm_call(make_rt, admin):
    rt = make_rt([FINISH])
    goal, task = blocked_goal(rt, admin)
    assert one(admin, "SELECT status FROM goals WHERE id = %s", (goal,)) == "blocked"
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'stage_exhausted'") == 1
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s", (task,)) == 0
    assert rt.llm.requests == []                                   # aucun appel payant
    assert one(admin, "SELECT run_after <= now() FROM tasks WHERE kind = 'review' AND state = 'ready'")
    assert tasks.claim_next(admin, "autre", 60)["kind"] == "review"   # la tâche de l'objectif n'est plus servie


def test_reassessment_rules_then_unblock(make_rt, admin):
    rt = make_rt([FINISH])
    goal, task = blocked_goal(rt, admin)
    rt.llm.script = [reassess(goal, "failed", 0.50), reassess(goal, "succeeded", 0.50), FINISH]
    assert step(rt) == "cycle"                                     # la revue avancée
    r = results(admin, "reassess_goal")
    assert [x["state"] for x in r] == ["failed", "failed"]
    assert "quitte ou double" in r[0]["message"]
    assert "sans preuve" in r[1]["message"]
    assert one(admin, "SELECT status FROM goals WHERE id = %s", (goal,)) == "blocked"
    cyc = admin.execute("INSERT INTO cycles (task_id, ended_at, outcome) VALUES (%s, now(), 'progress') "
                        "RETURNING id", (task,)).fetchone()["id"]
    admin.execute("""INSERT INTO progress_evidence (task_id, cycle_id, kind, fingerprint, ref)
                     VALUES (%s, %s, 'check_passed', 'test:ok', 'contrôle')""", (task, cyc))
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review' AND state = 'ready'")
    rt.llm.script = [reassess(goal, "succeeded", 0.50), FINISH, FINISH]
    assert step(rt) == "cycle"
    v2 = admin.execute("SELECT version, stage_outcome, stage_cost_eur_micros, stage_max_eur_micros "
                       "FROM goal_assessments WHERE goal_id = %s ORDER BY version DESC LIMIT 1", (goal,)).fetchone()
    assert v2["version"] == 2 and v2["stage_outcome"] == "succeeded" and v2["stage_max_eur_micros"] == 500_000
    assert v2["stage_cost_eur_micros"] == 0
    assert one(admin, "SELECT status FROM goals WHERE id = %s", (goal,)) == "active"
    assert step(rt) == "cycle"                                     # la tâche repart sur la nouvelle tranche
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s AND budget_reservation_id IS NOT NULL",
               (task,)) == 1


def test_stop_decision_abandons_goal_and_cancels_tasks(make_rt, admin):
    rt = make_rt([FINISH])
    goal, task = blocked_goal(rt, admin)
    rt.llm.script = [reassess(goal, "failed", 0.01, decision="stop"), FINISH]
    step(rt)
    assert one(admin, "SELECT status FROM goals WHERE id = %s", (goal,)) == "abandoned"
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "cancelled"


def test_at38_continuity_response_must_cite_its_signal(make_rt, admin):
    ev = journal.emit_row(admin, "continuity_signal", {"signal": "budget_pressure"})["id"]
    base = dict(kind="goal", domain="continuity", rationale="Réduire le coût des revues",
                success_criteria="coût des revues divisé par deux", stop_criteria="aucun gain après un mois")
    rt = make_rt([respond(call("create_goal", title="Alléger les revues", **base)),
                  respond(call("create_goal", title="Alléger les revues", source_refs=[f"event:{ev}"], **base)),
                  FINISH])
    make_step(rt.conn)
    step(rt)
    r = results(admin, "create_goal")
    assert [x["state"] for x in r] == ["failed", "succeeded"]
    assert "source" in r[0]["message"]
    assert one(admin, "SELECT source_refs FROM goals WHERE title = 'Alléger les revues'") == [f"event:{ev}"]


def test_at44_balance_flagged_then_justification_required_in_review(make_rt, admin):
    over = {"balance": {"min_total_eur": 0.0}}
    rt = make_rt([FINISH, FINISH], overrides=over)
    make_step(rt.conn)                                             # dépense entièrement sur « projet »
    step(rt)
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review' AND state = 'ready'")
    step(rt)                                                       # revue sans justification
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'balance_unjustified'") == 1
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'alert' AND body LIKE '%%épartition%%'") == 1
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review' AND state = 'ready'")
    rt.llm.script = [respond(call("justify_balance", justification="Le projet en cours concentre l'effort ce "
                                                                    "mois ; amélioration et pérennité ensuite.")),
                     FINISH]
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'balance_justified'") == 1
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'balance_unjustified'") == 1


def test_fair_share_claim_follows_freds_allocations(make_rt, admin):
    rt = make_rt([FINISH])
    make_step(rt.conn, "Projet déjà servi")
    step(rt)                                                       # le projet a déjà dépensé ce mois
    for domain, planned in (("project", 1_000), ("improvement", 1_000_000)):
        admin.execute("""INSERT INTO objective_allocations (month, goal_domain, planned_eur_micros, rationale)
                         VALUES (date_trunc('month', now())::date, %s, %s, 'test')""", (domain, planned))
    make_step(rt.conn, "Projet prioritaire", priority=95)
    make_step(rt.conn, "Amélioration", priority=5, goal_id=make_goal(rt.conn, domain="improvement"))
    claimed = tasks.claim_next(admin, "w-test", 60)
    assert claimed["title"] == "Amélioration"                      # sous-servi par rapport à son allocation


def test_workspace_confinement_and_size(make_rt, admin, cfg, tmp_path):
    bad = ["../evil.txt", "C:/Windows/evil.txt", "/etc/evil", "a/../../evil.txt", "CON", "notes/x:y.md"]
    rt = make_rt([respond(*[call("write_file", path=p, content="x") for p in bad]),
                  respond(call("write_file", path="notes/ok.md", content="# OK\n"),
                          call("write_file", path="gros.txt", content="y" * 300)),
                  respond(call("read_file", path="notes/ok.md"), call("list_files", path="notes")),
                  FINISH], overrides={"workspace": {"max_file_bytes": 200}})
    make_step(rt.conn)
    step(rt)
    w = results(admin, "write_file")
    assert all(x["state"] == "failed" for x in w[:len(bad)])
    assert w[len(bad)]["state"] == "succeeded" and w[len(bad)]["path"] == "notes/ok.md"
    assert w[len(bad) + 1]["state"] == "failed" and "octets" in w[len(bad) + 1]["message"]
    assert not (tmp_path / "evil.txt").exists() and not (Path(cfg.section("workspace")["dir"]).parent
                                                          / "evil.txt").exists()
    assert "# OK" in admin.execute("SELECT result_ref FROM tool_executions WHERE tool = 'read_file'"
                                   ).fetchone()["result_ref"]
    assert "ok.md" in admin.execute("SELECT result_ref FROM tool_executions WHERE tool = 'list_files'"
                                    ).fetchone()["result_ref"]


def test_demo_end_to_end_and_health(make_rt, admin, cfg, capsys):
    """Scénario complet : démarrage, note écrite, relecture approuvée puis envoyée, revue qui tire une leçon
    sourcée ; le contrôle de santé est conforme, puis détecte une violation fabriquée."""
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    w.run(until_idle=True)
    req = one(admin, "SELECT id FROM approval_requests")
    cli.cmd_approve(cfg, Namespace(request_id=str(req)[:8], comment="ok"))
    w.run(until_idle=True)
    assert one(admin, "SELECT state FROM tasks WHERE title = 'Faire relire la note'") == "succeeded"
    assert len(rt.env.channel.sent()) == 1
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review' AND state = 'ready'")
    w.run(until_idle=True)
    lessons = admin.execute("SELECT source_refs FROM memory_records WHERE kind = 'lesson'").fetchall()
    assert lessons and all(r["source_refs"][0].startswith("experience:") for r in lessons)
    assert one(admin, "SELECT count(*) FROM experiences") >= 3       # démarrage + deux tâches
    report = health.check(admin)
    assert [r["name"] for r in report if r["level"] == "échec"] == []
    cli.cmd_health(cfg, Namespace())
    assert "conforme" in capsys.readouterr().out
    admin.execute("SELECT budget_reserve('llm_api', 1000, 'EUR', 'cycle_envelope', NULL, NULL, 'orpheline')")
    assert "aucune enveloppe orpheline" in [r["name"] for r in health.check(admin) if r["level"] == "échec"]
