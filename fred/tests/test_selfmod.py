"""Auto-modification, côté Fred (§6.11) : AM-01, AM-02 (développement hors production), AM-07, battement de cœur.
L'évaluation et le déploiement sont testés dans le dépôt du superviseur (fred-supervisor)."""

from __future__ import annotations

from fred.core.worker import Worker
from fred.inference.fake import call, respond
from fred.tools.files import root

from conftest import make_goal, make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))
TARGET = "src/fred/memory/recall.py"


def propose(**extra):
    args = dict(component="memory/recall.py", hypothesis="Pondérer davantage les leçons validées améliore le rappel.",
                success_metric="taux de rappel pertinent sur le jeu fixe", declared_baseline=0.6, max_cost_eur=0.5,
                rollback_condition="régression de la suite de référence")
    args.update(extra)
    return call("propose_change", **args)


def proposal(admin):
    return admin.execute("SELECT * FROM change_proposals ORDER BY created_at DESC LIMIT 1").fetchone()


def test_am01_proposal_is_persisted_with_a_working_copy(make_rt, admin, cfg):
    goal = make_goal(admin, "Améliorer le rappel", domain="improvement")
    rt = make_rt([respond(propose(goal_id=str(goal))), FINISH])
    make_step(rt.conn)
    step(rt)
    p = proposal(admin)
    assert p["status"] == "proposed" and p["component"] == "memory/recall.py" and not p["tainted"]
    assert p["max_cost_eur_micros"] == 500_000 and p["goal_id"] == goal
    copy = root(rt.cfg) / "selfdev" / str(p["id"])[:8] / TARGET
    assert copy.is_file()
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'change_proposed'") == 1


def test_proposal_after_external_content_is_tainted(make_rt, admin):
    rt = make_rt([respond(call("web_search", query="tests unittest python")), respond(propose()), FINISH])
    make_step(rt.conn)
    step(rt)
    assert proposal(admin)["tainted"] is True


def test_proposal_cost_must_fit_the_stage(make_rt, admin):
    from fred.db import jsonb
    from fred.inference.fake import demo_assessment
    goal = make_goal(admin, "Améliorer le rappel", domain="improvement")
    admin.execute("""INSERT INTO goal_assessments (goal_id, version, assessment, decision, stage_max_eur_micros)
                     VALUES (%s, 1, %s, 'explore', 100000)""", (goal, jsonb(demo_assessment())))
    rt = make_rt([respond(propose(goal_id=str(goal), max_cost_eur=2.0)), FINISH])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'propose_change'") == "failed"
    assert one(admin, "SELECT count(*) FROM change_proposals") == 0


def test_am02_patch_tested_in_sandbox_then_submitted(make_rt, admin, cfg):
    rt = make_rt([respond(propose()), FINISH])
    task = make_step(rt.conn)
    step(rt)
    pid = str(proposal(admin)["id"])
    work = f"selfdev/{pid[:8]}/{TARGET}"
    original = (root(rt.cfg) / work).read_text(encoding="utf-8")
    patched = original.replace('"lesson": 1.0', '"lesson": 1.2')
    assert patched != original
    rt.llm.script += [respond(call("write_file", path=work, content=patched)),
                      respond(call("propose_patch", proposal_id=pid)),
                      respond(call("run_change_tests", proposal_id=pid)),
                      respond(call("submit_change_for_evaluation", proposal_id=pid)), FINISH]
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    art = admin.execute("SELECT * FROM change_artifacts").fetchone()
    assert [m["path"] for m in art["manifest"]] == [TARGET] and art["manifest"][0]["change"] == "modified"
    assert art["files"][TARGET] == patched and art["base_commit"] != art["candidate_commit"]
    run = admin.execute("SELECT check_name, argv, cwd FROM sandbox_runs").fetchone()
    assert run["check_name"] == f"change-{pid[:8]}" and run["argv"][:3] == ["python", "-m", "compileall"]
    assert proposal(admin)["status"] == "submitted"
    assert one(admin, "SELECT count(*) FROM outbox WHERE body LIKE 'Proposition de modification soumise%%'") == 1
    # aucun outil de Fred ne déploie
    names = {t.name for t in rt.registry.specs()} if hasattr(rt.registry, "specs") else set()
    assert not any("deploy" in n for n in names)


def test_patch_without_change_is_refused(make_rt, admin):
    rt = make_rt([respond(propose()), FINISH])
    task = make_step(rt.conn)
    step(rt)
    pid = str(proposal(admin)["id"])
    rt.llm.script += [respond(call("propose_patch", proposal_id=pid)), FINISH]
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'propose_patch'") == "failed"
    assert one(admin, "SELECT count(*) FROM change_artifacts") == 0


def test_am07_stop_during_patch_generation_leaves_nothing_partial(make_rt, admin):
    """Bail perdu (arrêt du processus) avant l'enregistrement : ni artefact ni soumission ; tâche reprenable."""
    import threading
    import time
    rt = make_rt([respond(propose()), FINISH])
    task = make_step(rt.conn)
    step(rt)
    pid = str(proposal(admin)["id"])
    slow = make_rt([respond(call("propose_patch", proposal_id=pid))], overrides={"limits": {"lease_seconds": 1}},
                   delay_s=2.0)
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    t = threading.Thread(target=step, args=(slow,))
    t.start()
    time.sleep(0.5)
    admin.execute("UPDATE tasks SET worker_id = 'autre' WHERE id = %s", (task,))
    t.join()
    assert one(admin, "SELECT count(*) FROM change_artifacts") == 0
    assert proposal(admin)["status"] == "proposed"


def test_inspect_source_reads_code_but_not_outside(make_rt, admin):
    rt = make_rt([respond(call("inspect_source", path=TARGET)),
                  respond(call("inspect_source", path="../config/fred.toml")),
                  respond(call("inspect_source", path="config/fred.toml")), FINISH])
    make_step(rt.conn)
    step(rt)
    states = [r["state"] for r in admin.execute(
        "SELECT state FROM tool_executions WHERE tool = 'inspect_source' ORDER BY created_at")]
    assert states == ["succeeded", "failed", "failed"]


def test_worker_heartbeat_is_visible_to_the_supervisor(make_rt, admin, monkeypatch):
    monkeypatch.setenv("FRED_RELEASE", "abc123")
    rt = make_rt([])
    Worker(rt).step()
    row = admin.execute("SELECT pid, release, state FROM worker_heartbeats").fetchone()
    assert row["release"] == "abc123" and row["state"] == "running" and row["pid"] > 0
