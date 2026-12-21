"""Résilience (phase 3) : bascule de fournisseur (AT-36), reprise (AT-42), report sans pénalité, factures."""

from __future__ import annotations

from fred import owner
from fred.core.worker import Worker
from fred.errors import LLMUnavailable
from fred.inference.fake import FakeLLM, call, respond

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))


def down(n: int = 1) -> list:
    return [LLMUnavailable("fournisseur principal en panne") for _ in range(n)]


def test_at36_fallback_to_the_authorized_second_model(make_rt, admin, cfg):
    backup = FakeLLM([FINISH], model=cfg.model("fallback"))
    rt = make_rt(down(), fallback={"fallback": backup})
    make_step(rt.conn)
    step(rt)
    calls = admin.execute("SELECT model, provider, status FROM llm_calls ORDER BY created_at").fetchall()
    assert [(c["model"], c["status"]) for c in calls] == [(cfg.model()["model_id"], "error"),
                                                          (cfg.model("fallback")["model_id"], "ok")]
    assert calls[1]["provider"] == cfg.model("fallback")["provider"]
    assert one(admin, "SELECT payload->>'model_key' FROM events WHERE kind = 'provider_failure'") == "main"
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'finish_cycle'") == "succeeded"
    assert len(backup.requests) == 1


def test_at36_never_a_model_outside_the_routing_policy(make_rt, admin, cfg):
    admin.execute("""UPDATE routing_policy SET candidates = '["main"]'::jsonb""")
    backup = FakeLLM([FINISH], model=cfg.model("fallback"))
    rogue = FakeLLM([FINISH], model=cfg.model("fallback"))
    rt = make_rt(down(), fallback={"fallback": backup, "rogue": rogue})
    task = make_step(rt.conn)
    step(rt)
    assert backup.requests == [] and rogue.requests == []                 # adaptateurs chargés, jamais appelés
    assert "error:llm_unavailable" in one(admin, "SELECT summary FROM cycles")
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'task_postponed'") == 1
    row = admin.execute("SELECT state, attempt, stagnant_cycles, run_after > now() + interval '10 minutes' AS later "
                        "FROM tasks WHERE id = %s", (task,)).fetchone()
    assert row["state"] == "ready" and row["later"]                         # reportée…
    assert row["attempt"] == 0 and row["stagnant_cycles"] == 0             # …sans pénalité


def test_fallback_is_per_cycle_main_is_tried_again_next_time(make_rt, admin, cfg):
    backup = FakeLLM([respond(call("finish_cycle", summary="secours"))], model=cfg.model("fallback"))
    rt = make_rt([down()[0], respond(call("finish_cycle", summary="principal"))], fallback={"fallback": backup})
    task = make_step(rt.conn)
    step(rt)
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    models = [r["model"] for r in admin.execute("SELECT model FROM llm_calls ORDER BY created_at")]
    main, backup_id = cfg.model()["model_id"], cfg.model("fallback")["model_id"]
    assert models == [main, backup_id, main]


def test_at42_restart_during_an_outage_then_recovery(make_rt, admin, cfg):
    """Panne des deux fournisseurs, redémarrage du worker, retour des fournisseurs : la tâche reprend."""
    rt = make_rt(down(), fallback={"fallback": FakeLLM(down(), model=cfg.model("fallback"))})
    task = make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'provider_failure'") == 2
    rt.close()                                                               # arrêt brutal du worker
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))   # délai de report écoulé
    rt2 = make_rt([FINISH], fallback={"fallback": FakeLLM([], model=cfg.model("fallback"))})
    Worker(rt2).bootstrap()
    step(rt2)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'finish_cycle'") == "succeeded"
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'task_postponed'") == 1
    assert one(admin, "SELECT count(*) FROM tasks WHERE id = %s AND state = 'ready'", (task,)) == 1


def test_repeated_provider_failures_raise_a_continuity_signal(make_rt, admin, cfg):
    rt = make_rt(down(3), overrides={"continuity": {"service_failure_streak": 3}})
    task = make_step(rt.conn)
    for _ in range(3):
        admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
        step(rt)
    assert one(admin, "SELECT count(*) FROM llm_calls WHERE status = 'error'") == 3
    admin.execute("UPDATE tasks SET run_after = now()")
    step(rt)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'continuity_signal' "
                      "AND payload->>'signal' = 'service_failure'") == 1


# ---------------------------------------------------------------------------
# Factures des fournisseurs (§6.3)
# ---------------------------------------------------------------------------

def _spend(admin, provider: str, micros: int) -> None:
    admin.execute(
        """INSERT INTO llm_calls (provider, model, profile, prompt_version, prefix_hash, status, cost_micros,
                                  cost_currency, latency_ms, input_tokens, output_tokens)
           VALUES (%s, 'm', 'planning', 'v1', 'h', 'ok', %s, 'EUR', 10, 1, 1)""",
        (provider, micros))


def test_invoice_within_tolerance_is_quiet(admin, cfg):
    _spend(admin, "fake", 2_000_000)
    owner.add_invoice(admin, "fake", "2026-01-01", "2099-12-31", 2.10, "EUR", "F-001", "portail")
    rows = owner.reconcile(admin, cfg)
    assert len(rows) == 1 and not rows[0]["flagged"] and rows[0]["gap_micros"] == 100_000
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'continuity_signal'") == 0


def test_invoice_gap_is_a_signal_once(admin, cfg):
    _spend(admin, "fake", 1_000_000)
    owner.add_invoice(admin, "fake", "2026-01-01", "2099-12-31", 9.00, "EUR", "F-002", "PDF reçu par courriel")
    assert owner.reconcile(admin, cfg)[0]["flagged"]
    owner.reconcile(admin, cfg)
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'continuity_signal' "
                      "AND payload->>'signal' = 'invoice_gap'") == 1
    assert one(admin, "SELECT count(*) FROM outbox WHERE body LIKE 'Écart de facture%%'") == 1


def test_invoice_input_is_checked(admin):
    import pytest
    args = ["fake", "2026-01-01", "2026-01-31"]
    for bad in ([-1, "EUR", "F-003", "pdf"], [1, "euro", "F-003", "pdf"], [1, "EUR", "F-003", ""]):
        with pytest.raises(owner.OwnerError):
            owner.add_invoice(admin, *args, *bad)
    with pytest.raises(owner.OwnerError):
        owner.add_invoice(admin, "fake", "2026-02-30", "2026-01-31", 1, "EUR", "F-004", "pdf")
    owner.add_invoice(admin, *args, 1, "EUR", "F-003", "pdf")
    with pytest.raises(owner.OwnerError):
        owner.add_invoice(admin, *args, 1, "EUR", "F-003", "pdf")


def test_worker_cannot_write_invoices_or_owner_urls(worker_conn):
    import psycopg
    import pytest
    for sql in ("INSERT INTO provider_invoices (provider, period_start, period_end, amount_micros, currency, "
                "reference) VALUES ('x', '2026-01-01', '2026-01-02', 1, 'EUR', 'r')",
                "INSERT INTO owner_urls (url) VALUES ('https://exemple.org/')",
                "UPDATE routing_policy SET candidates = '[\"rogue\"]'::jsonb"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_conn.execute(sql)
