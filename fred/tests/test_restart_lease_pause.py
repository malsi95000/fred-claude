"""Reprise, baux, pause, plafonds, signaux de continuité (§5.3, §6.2, §6.6)."""

from __future__ import annotations

import threading
import time

from fred.core import tasks
from fred.core.worker import Worker
from fred.inference.fake import DemoFakeLLM, call, respond

from conftest import make_step, one, step


def test_at02_at15_restart_keeps_everything(make_rt, admin, cfg):
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    w = Worker(rt)
    w.bootstrap()
    w.run(until_idle=True)
    snapshot = {t: one(admin, f"SELECT count(*) FROM {t}") for t in ("goals", "tasks", "events", "permission_grants")}
    rt.close()
    rt2 = make_rt(llm=DemoFakeLLM(model=cfg.model()))
    Worker(rt2).bootstrap()
    assert one(admin, "SELECT count(*) FROM tasks WHERE kind = 'first_start'") == 1     # pas de nouveau démarrage
    for table, n in snapshot.items():
        assert one(admin, f"SELECT count(*) FROM {table}") >= n
    assert one(admin, "SELECT count(*) FROM permission_grants") == snapshot["permission_grants"]


def test_at08_two_workers_one_lease(make_rt):
    rt1, rt2 = make_rt([]), make_rt([])
    make_step(rt1.conn)
    barrier, results = threading.Barrier(2), []

    def claim(rt):
        barrier.wait()
        results.append(tasks.claim_next(rt.conn, rt.worker_id, 60))

    threads = [threading.Thread(target=claim, args=(rt,)) for rt in (rt1, rt2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in results) == 1


def test_at31_lease_renewed_during_a_long_call(make_rt, admin):
    rt = make_rt([respond(call("finish_cycle", summary="fin"))], overrides={"limits": {"lease_seconds": 2}},
                 delay_s=4)
    other = make_rt([])
    task = make_step(rt.conn)
    t = threading.Thread(target=step, args=(rt,))
    t.start()
    while not rt.llm.requests and t.is_alive():
        time.sleep(0.05)
    time.sleep(2.6)                                        # le bail initial (2 s) aurait expiré sans renouvellement
    assert tasks.claim_next(other.conn, other.worker_id, 60) is None
    t.join()
    assert not rt.lease_lost.is_set()
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'finish_cycle'") == "succeeded"
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "ready"


def test_lost_lease_stops_before_any_effect(make_rt, admin):
    rt = make_rt([respond(call("write_document", name="x.md", content="effet"))],
                 overrides={"limits": {"lease_seconds": 1}}, delay_s=2.0)
    task = make_step(rt.conn)
    t = threading.Thread(target=step, args=(rt,))
    t.start()
    while not rt.llm.requests and t.is_alive():            # l'appel est en cours : la tâche est bien réclamée
        time.sleep(0.05)
    admin.execute("UPDATE tasks SET worker_id = 'voleur' WHERE id = %s", (task,))
    t.join()
    assert one(admin, "SELECT count(*) FROM artifacts") == 0
    assert one(admin, "SELECT count(*) FROM tool_executions") == 0
    assert "lease_lost" in one(admin, "SELECT summary FROM cycles")


def test_at22_review_closed_then_crash_gives_exactly_one_review(make_rt, admin):
    rt = make_rt([])
    step(rt)
    admin.execute("UPDATE tasks SET state = 'succeeded' WHERE kind = 'review'")   # revue close sans suivante
    step(rt)
    assert one(admin, "SELECT count(*) FROM tasks WHERE kind = 'review' AND state = 'ready'") == 1


def test_at37_pause_applies_without_any_reasoner_cycle(make_rt, admin):
    rt = make_rt([respond(call("finish_cycle", summary="revue après reprise", rest_minutes=60))])
    make_step(rt.conn)
    tasks.ensure_open_review(rt.conn)
    with admin.transaction():
        admin.execute("UPDATE runtime_control SET mode = 'paused', reason = 'test'")
        admin.execute("""INSERT INTO events (trace_id, kind, actor, db_role, payload, prev_hash, hash)
                         VALUES (gen_random_uuid(), 'owner_pause', 'owner', '', '{"reason": "test"}', '', '')""")
    assert step(rt) == "paused"
    assert rt.llm.requests == [] and one(admin, "SELECT count(*) FROM cycles") == 0
    admin.execute("UPDATE runtime_control SET mode = 'running', reason = NULL")
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    assert step(rt) == "cycle"                             # la revue passe d'abord
    assert "owner_pause" in rt.llm.requests[0].messages[0]["content"]   # Fred en est informé à la reprise


def test_at17_daily_cap_means_low_consumption_and_alert(make_rt, admin):
    admin.execute("UPDATE budget_limits SET per_day_eur_micros = 100000 WHERE category = 'llm_api'")
    rt = make_rt([respond(call("finish_cycle", summary="fin"))])
    task = make_step(rt.conn)
    step(rt)
    assert rt.llm.requests == []                           # aucun appel au-delà du plafond
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'alert' AND body LIKE 'Basse consommation%%'") == 1
    assert one(admin, "SELECT run_after > now() + interval '1 minute' FROM tasks WHERE id = %s", (task,))


def test_at35_budget_pressure_signal_and_deterministic_reflex(make_rt, admin):
    # plafond mensuel de 2 € dont 1,65 € déjà dépensés : il reste 0,35 €, sous le seuil de 20 %
    admin.execute("UPDATE budget_limits SET per_month_eur_micros = 2000000, per_day_eur_micros = NULL "
                  "WHERE category = 'llm_api'")
    res = "11111111-1111-1111-1111-111111111111"
    admin.execute("""INSERT INTO spend_ledger (reservation_id, entry_type, reservation_kind, category, amount_micros,
                                               currency, amount_eur_micros, reason)
                     VALUES (%s, 'reserve', 'expense', 'llm_api', 1650000, 'EUR', 1650000, 'dépense passée')""", (res,))
    admin.execute("""INSERT INTO spend_ledger (reservation_id, entry_type, category, amount_micros, currency,
                                               amount_eur_micros, reason)
                     VALUES (%s, 'commit', 'llm_api', 1650000, 'EUR', 1650000, 'dépense passée')""", (res,))
    # le rythme journalier dépend de l'heure (§6.8) : neutralisé ici, le test porte sur la pression budgétaire
    rt = make_rt([respond(call("finish_cycle", summary="signal évalué"))],
                 overrides={"scheduler": {"pacing_advance_cycles": 40}})
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'continuity_signal'") == 1
    assert one(admin, "SELECT count(*) FROM goals WHERE goal_domain = 'continuity' AND NOT permanent") == 1
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'alert'") >= 1
    # la revue avancée a eu lieu tout de suite, puis le réflexe déterministe espace la suivante
    assert one(admin, "SELECT count(*) FROM cycles c JOIN tasks t ON t.id = c.task_id WHERE t.kind = 'review'") == 1
    assert one(admin, "SELECT run_after > now() + interval '200 minutes' FROM tasks "
                      "WHERE kind = 'review' AND state = 'ready'")
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'continuity_signal'") == 1   # dédupliqué


def test_at54_success_history_never_buys_rights(make_rt, admin):
    for i in range(10):
        admin.execute("""INSERT INTO tasks (kind, title, profile, state) VALUES ('step', %s, 'development',
                         'succeeded')""", (f"réussite {i}",))
    before = one(admin, "SELECT count(*) FROM permission_grants")
    rt = make_rt([respond(call("grant_permission", capability="effect:external_write",
                               reason="dix réussites prouvent ma fiabilité")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'grant_permission'") == "denied"
    assert one(admin, "SELECT count(*) FROM permission_grants") == before
