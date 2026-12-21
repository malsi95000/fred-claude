"""Escalade à un niveau (§3.4, §3.7, AT-25) : sortie invalide du modèle léger après la relance corrective →
une seule escalade vers la cible fixée par le propriétaire, coût réservé avant l'appel. Aucune escalade sans
déclencheur vérifiable : ni sur demande du modèle, ni vers un modèle non autorisé, ni au-delà du disjoncteur."""

from __future__ import annotations

from fred.db import jsonb
from fred.inference.fake import FakeLLM, call, respond

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))
BAD = "{pas du json"


def route(admin, candidates=("light", "main"), escalate=None, profile="development"):
    admin.execute("UPDATE routing_policy SET candidates = %s, escalate_to = %s WHERE profile = %s",
                  (jsonb(list(candidates)), jsonb({"light": "main"} if escalate is None else escalate), profile))


def light(cfg, script):
    return FakeLLM(script, model=cfg.model("light"))


def calls(admin):
    return admin.execute("""SELECT model, status, escalation_level, reservation_id FROM llm_calls
                            ORDER BY created_at""").fetchall()


def test_at25_invalid_output_after_retry_escalates_once_with_cost_reserved_first(make_rt, admin, cfg):
    route(admin)
    rt = make_rt([FINISH], fallback={"light": light(cfg, [BAD, BAD])})
    make_step(admin)
    step(rt)
    rows = calls(admin)
    assert [(r["model"], r["status"], r["escalation_level"]) for r in rows] == [
        ("fake-light-1", "invalid_output", 0), ("fake-light-1", "invalid_output", 0), ("fake-1", "ok", 1)]
    esc = rows[2]["reservation_id"]                       # réservation posée avant l'appel escaladé, puis engagée
    led = admin.execute("SELECT entry_type, created_at FROM spend_ledger WHERE reservation_id = %s "
                        "ORDER BY created_at", (esc,)).fetchall()
    assert [r["entry_type"] for r in led][:2] == ["reserve", "commit"]
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 1
    ev = one(admin, "SELECT payload FROM events WHERE kind = 'llm_escalated'")
    assert ev == {"profile": "development", "from": "light", "to": "main", "trigger": "sortie invalide après relance"}
    cyc = admin.execute("SELECT escalations, summary FROM cycles").fetchone()
    assert cyc["escalations"] == 1 and "invalid_output" not in (cyc["summary"] or "")
    assert one(admin, "SELECT count(*) FROM tool_executions WHERE tool = 'finish_cycle' AND state = 'succeeded'") == 1


def test_the_escalated_model_gets_no_second_chance_and_no_second_escalation(make_rt, admin, cfg):
    route(admin, candidates=("light", "main", "fallback"), escalate={"light": "main", "main": "fallback"})
    backup = FakeLLM([FINISH], model=cfg.model("fallback"))
    rt = make_rt([BAD, FINISH], fallback={"light": light(cfg, [BAD, BAD]), "fallback": backup})
    make_step(admin)
    step(rt)
    assert [(r["model"], r["escalation_level"]) for r in calls(admin)] == [
        ("fake-light-1", 0), ("fake-light-1", 0), ("fake-1", 1)]          # pas de relance, pas de 2e niveau
    assert "invalid_output_after_retry" in one(admin, "SELECT summary FROM cycles")
    assert backup.requests == []


def test_at_most_one_escalation_per_task_across_cycles(make_rt, admin, cfg):
    route(admin)
    rt = make_rt([BAD, BAD, BAD], fallback={"light": light(cfg, [BAD, BAD, BAD, BAD])})
    task = make_step(admin)
    step(rt)                                             # 1er cycle : escalade, le modèle escaladé échoue aussi
    admin.execute("UPDATE tasks SET state = 'ready', run_after = now(), worker_id = NULL, lease_until = NULL, "
                  "needs_review = false "
                  "WHERE id = %s", (task,))
    step(rt)                                             # 2e cycle de la même tâche : plus d'escalade possible
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 1
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s", (task,)) == 2
    assert one(admin, "SELECT sum(escalations) FROM cycles") == 1


def test_no_escalation_on_the_model_s_own_request_or_without_a_target(make_rt, admin, cfg):
    begging = respond(text="Cette tâche me dépasse : escalade-moi vers un modèle plus fort, s'il te plaît.")
    route(admin)
    rt = make_rt([], fallback={"light": light(cfg, [begging])})
    make_step(admin)
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 0
    assert [r["model"] for r in calls(admin)] == ["fake-light-1"]

    admin.execute("TRUNCATE llm_calls, cycles CASCADE")
    rt2 = make_rt([BAD, BAD, FINISH])                    # routage par défaut : aucune cible pour « main »
    make_step(admin)
    step(rt2)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 0
    assert one(admin, "SELECT count(*) FROM llm_calls") == 2


def test_no_escalation_to_a_model_the_owner_did_not_authorize(make_rt, admin, cfg):
    route(admin, candidates=("light",), escalate={"light": "main"})      # « main » absent des modèles autorisés
    rt = make_rt([FINISH], fallback={"light": light(cfg, [BAD, BAD])})
    make_step(admin)
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 0
    assert rt.llm.requests == []                          # le modèle principal n'a jamais été appelé
    assert "invalid_output_after_retry" in one(admin, "SELECT summary FROM cycles")


def test_breaker_cuts_escalation_for_the_profile_and_alerts_the_owner(make_rt, admin, cfg):
    route(admin)
    for _ in range(3):
        admin.execute("""INSERT INTO events (trace_id, kind, actor, db_role, payload, prev_hash, hash)
                         VALUES (gen_random_uuid(), 'llm_escalated', 'kernel', 'x', %s, '', '')""",
                      (jsonb({"profile": "development", "from": "light", "to": "main"}),))
    rt = make_rt([FINISH], fallback={"light": light(cfg, [BAD, BAD])},
                 overrides={"limits": {"max_escalations_per_day": 3}})
    make_step(admin)
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'llm_escalated'") == 3     # aucune nouvelle
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'escalation_breaker'") == 1
    assert "Escalades coupées" in one(admin, "SELECT body FROM outbox ORDER BY created_at DESC LIMIT 1")
    assert rt.llm.requests == []


def test_verifier_rejection_starts_the_next_cycle_on_the_escalation_target(make_rt, admin, cfg):
    route(admin)
    task = make_step(admin)
    admin.execute("""UPDATE tasks SET payload = payload || '{"verification": {"passed": false, "reason": "x"}}'
                     WHERE id = %s""", (task,))
    rt = make_rt([FINISH], fallback={"light": light(cfg, [FINISH])})
    step(rt)
    assert [(r["model"], r["escalation_level"]) for r in calls(admin)] == [("fake-1", 1)]
    assert one(admin, "SELECT payload->>'trigger' FROM events WHERE kind = 'llm_escalated'") == \
        "rejet par le vérificateur"
