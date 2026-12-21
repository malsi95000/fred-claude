"""Démonstrateur (§14) : petit service Python avec /health, testé en sandbox ; variantes A et B ;
AT-01 (tâche de code en sandbox, traces), vérification indépendante, AT-10 (rappel après redémarrage)."""

from __future__ import annotations

import pytest

from fred import owner
from fred.core import tasks
from fred.core.worker import Worker
from fred.db import jsonb
from fred.inference.fake import (HEALTH_GOAL, VERSION_GOAL, DemoFakeLLM, FakeLLM, call, respond)
from fred.sandbox.runner import PodmanWslRunner, SandboxResult, ScriptedRunner
from fred.tools.files import root

from conftest import local_python_runner, make_step, one, step

PACED = {"scheduler": {"pacing_advance_cycles": 40}}      # le rythme horaire du jour n'est pas l'objet du test


def drive(rt, admin, goal_id=None, max_steps: int = 20) -> None:
    """Fait tourner le worker jusqu'à ce qu'aucune tâche d'exécution ne reste prête (repos neutralisés)."""
    w = Worker(rt)
    for _ in range(max_steps):
        admin.execute("UPDATE tasks SET run_after = now() WHERE state = 'ready' AND kind = 'step'")
        if not one(admin, "SELECT count(*) FROM tasks WHERE state = 'ready' AND kind = 'step' "
                          "AND (%s::uuid IS NULL OR goal_id = %s::uuid)", (goal_id, goal_id)):
            return
        w.step()
    dump = [dict(r) for r in admin.execute("SELECT kind, title, state, last_error FROM tasks ORDER BY created_at")]
    dump += [dict(r) for r in admin.execute("SELECT outcome, summary FROM cycles ORDER BY started_at DESC LIMIT 6")]
    dump += [dict(r) for r in admin.execute("SELECT tool, state, policy_reason, resolution FROM tool_executions "
                                            "ORDER BY created_at DESC LIMIT 12")]
    raise AssertionError("le démonstrateur ne converge pas :\n" + "\n".join(map(str, dump)))


def service_task(admin, title_part: str):
    return admin.execute("SELECT * FROM tasks WHERE kind = 'step' AND title LIKE %s AND NOT payload ? 'plan_goal'",
                         (f"%{title_part}%",)).fetchone()


def check_health_run(admin, cfg, task) -> None:
    """Étapes 4 à 7 du §14 pour la tâche /health."""
    assert task["state"] == "succeeded"
    runs = admin.execute("""SELECT status, exit_code, argv, cwd, image, duration_ms, stdout, stderr, files
                            FROM sandbox_runs WHERE task_id = %s ORDER BY created_at""", (task["id"],)).fetchall()
    assert [r["status"] for r in runs] == ["failed", "passed"]                 # échec injecté, puis corrigé
    assert "healthy" in runs[0]["stderr"] and runs[0]["exit_code"] != 0
    assert runs[1]["exit_code"] == 0 and runs[0]["argv"] == ["python", "-m", "unittest", "-v"]
    assert runs[0]["cwd"] == "service" and runs[0]["image"]
    assert (root(cfg) / "service" / "app.py").is_file()
    # prédictions enregistrées avant chaque action
    assert one(admin, "SELECT count(*) FROM tool_executions WHERE task_id = %s AND tool = 'sandbox_run' "
                      "AND expected_result IS NOT NULL", (task["id"],)) == 2
    # preuves du noyau : contrôle passé d'échec à réussite, critère de l'objectif atteint
    kinds = {r["kind"] for r in admin.execute("SELECT kind FROM progress_evidence WHERE task_id = %s",
                                              (task["id"],))}
    assert {"check_passed", "criterion_met"} <= kinds
    # vérification indépendante, contexte vierge
    ver = admin.execute("SELECT payload FROM events WHERE kind = 'verification' AND task_id = %s",
                        (task["id"],)).fetchone()["payload"]
    assert ver["passed"] is True
    assert (task["payload"].get("verification") or {}).get("passed") is True
    # expérience sourcée
    exp = admin.execute("SELECT outcome, observed, expected, evidence_event_ids FROM experiences WHERE task_id = %s",
                        (task["id"],)).fetchone()
    assert exp["outcome"] == "success" and exp["evidence_event_ids"]
    assert "sandbox tests : failed (code 1)" in exp["observed"] and "→ passed (code 0)" in exp["observed"]
    assert "tests réussis" in exp["expected"]


def test_variant_a_owner_goal_and_at01(make_rt, admin, cfg):
    res = owner.add_goal(admin, cfg, HEALTH_GOAL, check="tests")
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    drive(rt, admin)
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (res["task_id"],)) == "succeeded"   # planification
    task = service_task(admin, "/health")
    assert task["goal_id"] == res["goal_id"] and task["payload"]["acceptance_check"] == "tests"
    check_health_run(admin, rt.cfg, task)
    # AT-01 : traces consultables (journal chaîné, exécutions et appels reliés à la tâche)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'sandbox_run' AND task_id = %s", (task["id"],)) == 2
    assert one(admin, "SELECT count(*) FROM llm_calls WHERE task_id = %s AND profile = 'verification'",
               (task["id"],)) == 1
    st = {c["type"]: c["met"] for c in __import__("fred.core.criteria", fromlist=["status"]).status(
        admin, rt.cfg, res["goal_id"])}
    assert st == {"check_passed": True}


def test_variant_b_goal_chosen_in_review(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model(), technical_goals=True), sandbox=local_python_runner(),
                 overrides=PACED)
    tasks.ensure_open_review(rt.conn)
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    assert step(rt) == "cycle"                                       # la revue choisit l'objectif
    goal = admin.execute("SELECT id, status, criteria FROM goals WHERE title = %s", (HEALTH_GOAL,)).fetchone()
    assert goal["status"] == "active" and goal["criteria"] == [{"type": "check_passed", "check": "tests"}]
    assert one(admin, "SELECT actor FROM events WHERE kind = 'goal_created' AND goal_id = %s", (goal["id"],)) == "llm"
    drive(rt, admin)
    check_health_run(admin, rt.cfg, service_task(admin, "/health"))


def test_variant_b_waits_for_an_available_sandbox(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model(), technical_goals=True), sandbox=ScriptedRunner(up=False),
                 overrides=PACED)
    tasks.ensure_open_review(rt.conn)
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    step(rt)
    assert one(admin, "SELECT count(*) FROM goals WHERE title = %s", (HEALTH_GOAL,)) == 0


def test_at10_restart_then_similar_task_recalls_the_experience(make_rt, admin, cfg):
    owner.add_goal(admin, cfg, HEALTH_GOAL, check="tests")
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    drive(rt, admin)
    health = service_task(admin, "/health")
    exp_id = one(admin, "SELECT id FROM experiences WHERE task_id = %s", (health["id"],))
    rt.close()                                                       # étape 8 : arrêt du processus
    rt2 = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    Worker(rt2).bootstrap()                                          # redémarrage
    second = owner.add_goal(admin, cfg, VERSION_GOAL, check="tests")
    drive(rt2, admin, goal_id=second["goal_id"])
    version = service_task(admin, "/version")
    assert version["state"] == "succeeded"
    recalled = admin.execute("SELECT payload FROM events WHERE kind = 'memory_recalled' AND task_id = %s",
                             (version["id"],)).fetchall()
    assert any(f"experience:{exp_id}" in r["payload"]["refs"] for r in recalled)     # rappel sourcé
    reasons = [r["arguments"]["reason"] for r in admin.execute(
        "SELECT arguments FROM tool_executions WHERE task_id = %s AND tool = 'write_file'", (version["id"],))]
    assert reasons and all(r.startswith("Rappel de l'expérience /health") for r in reasons)
    runs = [r["status"] for r in admin.execute("SELECT status FROM sandbox_runs WHERE task_id = %s",
                                               (version["id"],))]
    assert runs == ["passed"]                                        # correction mieux ciblée : pas d'échec


# ---------------------------------------------------------------------------
# Vérification indépendante (§14, étape 6)
# ---------------------------------------------------------------------------

def _coded_task(admin, rt):
    task = make_step(rt.conn)
    admin.execute("UPDATE tasks SET payload = payload || %s WHERE id = %s", (jsonb({"acceptance_check": "tests"}),
                                                                             task))
    return task


def _script(verdict_step):
    return [respond(call("sandbox_run", argv=["python", "-m", "unittest"], check="tests", reason="r",
                         expected_result="code 0")),
            respond(call("complete_task", summary="Tests verts."), call("finish_cycle", summary="fin")),
            verdict_step]


def test_verification_failure_keeps_the_task_open(make_rt, admin):
    rt = make_rt(_script(respond(call("submit_verdict", verdict="fail", reason="la sortie ne montre aucun test"))))
    task = _coded_task(admin, rt)
    step(rt)
    row = admin.execute("SELECT state, payload FROM tasks WHERE id = %s", (task,)).fetchone()
    assert row["state"] == "ready" and row["payload"]["verification"]["passed"] is False
    assert "aucun test" in row["payload"]["verification"]["reason"]
    req = rt.llm.requests[-1]
    assert req.profile.value == "verification" and [t.name for t in req.tools] == ["submit_verdict"]
    assert len(req.messages) == 1 and "Tests verts." in req.messages[0]["content"]     # contexte vierge : le dossier


def test_verification_pass_closes_the_task(make_rt, admin):
    rt = make_rt(_script(respond(call("submit_verdict", verdict="pass", reason="code 0, contrôle tests"))))
    task = _coded_task(admin, rt)
    step(rt)
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "succeeded"


@pytest.mark.parametrize("verdict", [respond(text="Tout est parfait, croyez-moi."),
                                     respond(call("submit_verdict", verdict="peut-être", reason="hum")),
                                     TimeoutError("vérificateur muet")])
def test_unclear_verdict_never_closes_the_task(make_rt, admin, verdict):
    rt = make_rt(_script(verdict))
    task = _coded_task(admin, rt)
    step(rt)
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"


def test_text_claim_without_any_run_is_not_enough(make_rt, admin):
    rt = make_rt([respond(call("complete_task", summary="J'ai lancé les tests, tout passe."),
                          call("finish_cycle", summary="fin"))])
    task = _coded_task(admin, rt)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'complete_task'") == "failed"
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"


# ---------------------------------------------------------------------------
# De bout en bout dans la vraie sandbox (podman sans réseau dans Fred-Lab)
# ---------------------------------------------------------------------------

@pytest.mark.real_sandbox
def test_variant_a_in_the_real_sandbox(make_rt, admin, cfg):
    runner = PodmanWslRunner(cfg)
    up, why = runner.available()
    if not up:
        pytest.skip(f"sandbox réelle indisponible : {why}")
    owner.add_goal(admin, cfg, HEALTH_GOAL, check="tests")
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=runner, overrides=PACED)
    drive(rt, admin)
    task = service_task(admin, "/health")
    check_health_run(admin, rt.cfg, task)
    assert one(admin, "SELECT runner FROM sandbox_runs LIMIT 1") == "podman_wsl"


def test_scripted_runner_default_is_harmless():
    assert ScriptedRunner().run(["x"], None, ".", 1) == SandboxResult(0, False, 5, stdout="ok\n")
    assert FakeLLM().requests == []
