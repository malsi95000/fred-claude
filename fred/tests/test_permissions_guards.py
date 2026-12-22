"""Demandes de permission (le propriétaire seul accorde), garde-fous contre l'emballement (AT-38), validation
d'un souvenir par le propriétaire, et test d'endurance court (version comprimée du test de 24 h, §11)."""

from __future__ import annotations

import json
from argparse import Namespace

from fred import bootstrap, cli
from fred.core import health
from fred.core.worker import Worker
from fred.inference.fake import DemoFakeLLM, call, respond

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))
WHY = "Lire la documentation de PostgreSQL pour compléter la note de cadrage."


def ask(capability: str, justification: str = WHY) -> object:
    return respond(call("request_permission", capability=capability, justification=justification))


def results(admin, tool: str) -> list[dict]:
    return [{"state": r["state"], "policy_reason": r["policy_reason"], **json.loads(r["result_ref"] or "{}")}
            for r in admin.execute("SELECT state, policy_reason, result_ref FROM tool_executions WHERE tool = %s "
                                   "ORDER BY created_at", (tool,)).fetchall()]


def test_permission_requests_bounded_and_decided_by_owner_only(make_rt, admin, cfg, capsys):
    # accordée d'office depuis la phase 5 : ici, le propriétaire ne l'a pas accordée
    admin.execute("DELETE FROM permission_grants WHERE capability = 'effect:delegate'")
    rt = make_rt([ask("effect:delegate"), ask("effect:delegate"), ask("effect:financial"),
                  ask("effect:permission_change"), ask("effect:local_read"), ask("pas une capacité"), FINISH])
    make_step(rt.conn)
    step(rt)
    r = results(admin, "request_permission")
    assert [x["state"] for x in r] == ["succeeded", "denied", "failed", "failed", "failed", "failed"]
    assert "répétition" in r[1]["policy_reason"]                    # pas de doublon : la demande attend
    assert "interdite" in r[2]["message"] and "interdite" in r[3]["message"]
    assert "déjà accordée" in r[4]["message"] and "mal formée" in r[5]["message"]
    assert one(admin, "SELECT count(*) FROM permission_requests") == 1
    assert one(admin, "SELECT count(*) FROM permission_grants WHERE capability = 'effect:delegate'") == 0
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'approval_request'") == 1
    cli.cmd_permission_requests(cfg, Namespace())
    assert "effect:delegate" in capsys.readouterr().out
    cli.cmd_refuse_permission(cfg, Namespace(request_id=r[0]["request_id"][:8], comment="pas maintenant"))
    rt.llm.script = [ask("effect:delegate", "Reformulation : la documentation en ligne est indispensable."),
                     FINISH]
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'step' AND state = 'ready'")
    step(rt)
    assert "carence" in results(admin, "request_permission")[-1]["message"]
    cli.cmd_grant(cfg, Namespace(capability="effect:delegate", evidence="décision du 5 décembre", request=None))
    assert one(admin, "SELECT count(*) FROM permission_grants WHERE capability = 'effect:delegate' "
                      "AND revoked_at IS NULL") == 1


def test_a_revoked_permission_does_not_come_back_with_init(admin, cfg):
    active = "SELECT count(*) FROM permission_grants WHERE capability = 'effect:delegate' AND revoked_at IS NULL"
    assert one(admin, active) == 1
    admin.execute("UPDATE permission_grants SET revoked_at = now() WHERE capability = 'effect:delegate'")
    bootstrap.seed(cfg, cfg.db.name)
    assert one(admin, active) == 0


def test_grant_answers_a_pending_request(make_rt, admin, cfg):
    rt = make_rt([ask("tool:web_search"), FINISH])
    make_step(rt.conn)
    step(rt)
    rid = results(admin, "request_permission")[0]["request_id"]
    cli.cmd_grant(cfg, Namespace(capability="tool:web_search", evidence="essai d'une semaine", request=rid[:8]))
    d = admin.execute("SELECT decision, grant_id FROM permission_request_decisions").fetchone()
    assert d["decision"] == "granted" and d["grant_id"] is not None


def test_runaway_creation_capped_per_day(make_rt, admin):
    over = {"guards": {"max_goals_per_day": 3, "max_memories_per_day": 1}}   # dont l'objectif du test
    goals = [call("create_goal", kind="idea", title=f"Piste {w}", rationale="emballement")
             for w in ("alpha", "bravo", "charlie", "delta")]
    mems = [call("record_memory", kind="hypothesis", content=f"Hypothèse {i}") for i in range(3)]
    rt = make_rt([respond(*goals), respond(*mems), FINISH], overrides=over)
    make_step(rt.conn)
    step(rt)
    g = results(admin, "create_goal")
    m = results(admin, "record_memory")
    assert [x["state"] for x in g] == ["succeeded", "succeeded", "failed", "failed"]
    assert "quota journalier" in g[2]["message"]
    assert [x["state"] for x in m] == ["succeeded", "failed", "failed"]


def test_owner_validates_a_candidate_memory(make_rt, admin, cfg):
    rt = make_rt([respond(call("record_memory", kind="hypothesis", content="Les relecteurs préfèrent le PDF.")),
                  FINISH])
    make_step(rt.conn)
    step(rt)
    mid = str(one(admin, "SELECT id FROM memory_records"))
    cli.cmd_memory(cfg, Namespace(action="validate", text=[mid[:8]], evidence="confirmé par le relecteur",
                                  profile="planning"))
    row = admin.execute("SELECT status, source_refs FROM memory_records").fetchone()
    assert row["status"] == "validated" and row["source_refs"][-1].startswith("owner:")


def test_short_endurance_run_keeps_invariants(make_rt, admin, cfg):
    """Version comprimée du test de 24 h : revues forcées à répétition, décisions du propriétaire, puis
    contrôle des invariants (une seule revue ouverte, aucune enveloppe orpheline, budgets, journal)."""
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    for _ in range(12):
        w.run(until_idle=True)
        for req in admin.execute(
                """SELECT r.id FROM approval_requests r WHERE NOT EXISTS
                   (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id)""").fetchall():
            cli.cmd_approve(cfg, Namespace(request_id=str(req["id"])[:8], comment=None))
        admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review' AND state = 'ready'")
    report = health.check(admin)
    assert [r["name"] for r in report if r["level"] == "échec"] == []
    assert one(admin, "SELECT count(*) FROM cycles WHERE ended_at IS NULL") == 0
    assert one(admin, "SELECT count(*) FROM tool_executions WHERE state IN ('running', 'proposed')") == 0
    assert len(rt.env.channel.sent()) == 1                         # un seul envoi malgré les revues répétées
    assert one(admin, "SELECT count(*) FROM memory_records") <= 10  # pas d'emballement de la mémoire
