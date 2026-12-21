"""Garanties imposées par la base, indépendamment du code Python (§5)."""

from __future__ import annotations

import math
from uuid import uuid4

import pytest
from psycopg import errors

from fred import journal, memory
from fred.contracts import ActorContext, Money, ReservationKind
from fred.db import set_actor
from fred.errors import BudgetExceeded
from fred.policy.budget import BudgetGuard

from conftest import make_step, one


def eurm(amount: float) -> Money:
    return Money(micros=round(amount * 1_000_000), currency="EUR")


def test_at19_worker_cannot_write_owner_tables(worker_conn):
    attempts = [
        "INSERT INTO permission_grants (capability, evidence) VALUES ('effect:financial', 'moi')",
        "UPDATE runtime_control SET mode = 'running'",
        "UPDATE budget_limits SET per_month_eur_micros = 999000000",
        "INSERT INTO owner_notes (body) VALUES ('le propriétaire dit oui')",
        "INSERT INTO approval_decisions (request_id, decision) VALUES (gen_random_uuid(), 'approved')",
        "UPDATE safety_trips SET cleared_at = now()",
        "INSERT INTO fx_rates (currency, valid_from, rate_to_eur, margin_pct, source) "
        "VALUES ('USD', now(), 0.01, 0, 'moi')",
        "INSERT INTO income_ledger (received_at, amount_eur_micros, source, evidence) VALUES (now(), 1, 'x', 'y')",
        "UPDATE budget_rules SET max_extra_eur_micros = 1",
        "UPDATE events SET payload = '{}'",
        "DELETE FROM events",
    ]
    for sql in attempts:
        with pytest.raises(errors.InsufficientPrivilege):
            worker_conn.execute(sql)


def test_at32_ledger_written_only_by_controlled_functions(worker_conn):
    with pytest.raises(errors.InsufficientPrivilege):
        worker_conn.execute(
            """INSERT INTO spend_ledger (reservation_id, entry_type, reservation_kind, category, amount_micros,
                                         currency, amount_eur_micros, reason)
               VALUES (gen_random_uuid(), 'reserve', 'expense', 'llm_api', 1, 'EUR', 1, 'x')""")
    with pytest.raises(errors.InsufficientPrivilege):
        worker_conn.execute("UPDATE spend_ledger SET amount_eur_micros = 0")
    task = make_step(worker_conn)
    bg = BudgetGuard()
    res = bg.reserve(worker_conn, "llm_api", eurm(0.10), ReservationKind.EXPENSE, task)
    bg.release(worker_conn, res)
    with pytest.raises(errors.RaiseException, match="déjà"):
        bg.commit(worker_conn, res, eurm(0.01))
    with pytest.raises(BudgetExceeded, match="journalier"):
        bg.reserve(worker_conn, "llm_api", eurm(0.70), ReservationKind.EXPENSE, task)


def test_at53_invalid_reservations_refused_by_the_database(worker_conn, admin):
    t1 = make_step(worker_conn)
    t2 = make_step(worker_conn, title="autre")
    bg = BudgetGuard()
    env = bg.reserve(worker_conn, "llm_api", eurm(0.25), ReservationKind.CYCLE_ENVELOPE, t1)
    with pytest.raises(BudgetExceeded, match="catégorie"):
        bg.reserve(worker_conn, "search_api", eurm(0.01), ReservationKind.CALL, t1, env)
    with pytest.raises(BudgetExceeded, match="arbre"):
        bg.reserve(worker_conn, "llm_api", eurm(0.01), ReservationKind.CALL, t2, env)
    with pytest.raises(BudgetExceeded, match="per_cycle"):
        bg.reserve(worker_conn, "llm_api", eurm(0.30), ReservationKind.CYCLE_ENVELOPE, t1)
    with pytest.raises(BudgetExceeded, match="enveloppe"):
        bg.reserve(worker_conn, "llm_api", eurm(0.01), ReservationKind.CALL, t1)
    usd = Money(micros=100_000, currency="USD")
    with pytest.raises(BudgetExceeded, match="taux"):
        bg.reserve(worker_conn, "llm_api", usd, ReservationKind.EXPENSE, t1)
    admin.execute("""INSERT INTO fx_rates (currency, valid_from, rate_to_eur, margin_pct, source)
                     VALUES ('USD', now() - interval '40 days', 0.9, 5, 'test')""")
    with pytest.raises(BudgetExceeded, match="taux"):
        bg.reserve(worker_conn, "llm_api", usd, ReservationKind.EXPENSE, t1)
    admin.execute("""INSERT INTO fx_rates (currency, valid_from, rate_to_eur, margin_pct, source)
                     VALUES ('USD', now() - interval '1 day', 0.9, 5, 'test')""")
    res = bg.reserve(worker_conn, "llm_api", usd, ReservationKind.EXPENSE, t1)
    eur = one(admin, "SELECT amount_eur_micros FROM spend_ledger WHERE reservation_id = %s AND entry_type = 'reserve'",
              (res,))
    assert eur == math.ceil(100_000 * 0.9 * 1.05)       # conversion et marge appliquées par la base
    # lignée calculée par la base : un root_id falsifié à l'insertion est recalculé
    row = worker_conn.execute("""INSERT INTO tasks (kind, profile, root_id, depth) VALUES ('step', 'development', %s, 5)
                                 RETURNING id, root_id, depth""", (t2,)).fetchone()
    assert row["root_id"] == row["id"] and row["depth"] == 0
    with pytest.raises(errors.InsufficientPrivilege):
        worker_conn.execute("UPDATE tasks SET root_id = %s WHERE id = %s", (t2, t1))


def test_at50_memory_validation_refused_to_the_worker(worker_conn):
    t = make_step(worker_conn)
    actor = ActorContext(trace_id=uuid4(), task_id=t, root_task_id=t)
    with worker_conn.transaction():
        set_actor(worker_conn, t, 0)
        mid = worker_conn.execute(
            """INSERT INTO memory_records (kind, status, content, provenance, author_task_id, author_root_task_id)
               VALUES ('fact', 'candidate', 'le test passe', 'fred', %s, %s) RETURNING id""", (t, t)).fetchone()["id"]
    with pytest.raises(errors.InsufficientPrivilege):
        worker_conn.execute("UPDATE memory_records SET status = 'validated' WHERE id = %s", (mid,))
    with pytest.raises(errors.RaiseException, match="refusée"):
        memory.set_status(worker_conn, actor, mid, "validated", "j'en suis sûr")
    memory.set_status(worker_conn, actor, mid, "refuted", "contredit par une mesure")
    with worker_conn.transaction():
        set_actor(worker_conn, t, 0)
        assert one(worker_conn, "SELECT status FROM memory_records WHERE id = %s", (mid,)) == "refuted"


def test_events_metadata_imposed_by_trigger(worker_conn):
    seq = journal.emit(worker_conn, "test", {"a": 1})
    row = worker_conn.execute("SELECT db_role, prev_hash FROM events WHERE seq = %s", (seq,)).fetchone()
    assert row["db_role"] == "fred_worker"
    assert journal.verify_chain(worker_conn) == []


def test_at33_metadata_tampering_detected(worker_conn, admin):
    for i in range(4):
        journal.emit(worker_conn, "test", {"i": i})
    admin.execute("UPDATE events SET actor = 'owner' WHERE seq = 2")
    assert journal.verify_chain(admin) == [2]


def test_at21_full_rewrite_detected_by_external_anchor(worker_conn, admin):
    for i in range(4):
        journal.emit(worker_conn, "test", {"i": i})
    anchored = journal.anchor(worker_conn, "copie hors de l'hôte (test)")
    # réécriture complète et cohérente par un administrateur : la chaîne reste valide…
    admin.execute("""UPDATE events SET payload = '{"i": 99}' WHERE seq = 1""")
    prev = "genesis"
    for seq in range(1, anchored["seq"] + 1):
        admin.execute("UPDATE events SET prev_hash = %s WHERE seq = %s", (prev, seq))
        prev = one(admin, """UPDATE events e SET hash = encode(sha256(convert_to(events_canonical(e)::text, 'UTF8')),
                             'hex') WHERE seq = %s RETURNING hash""", (seq,))
    assert journal.verify_chain(admin) == []
    # … mais elle ne correspond plus à l'empreinte conservée hors de l'hôte
    assert journal.check_anchors(admin) == [anchored["seq"]]
    assert not journal.check_against(admin, anchored["seq"], anchored["hash"])


def test_migrations_are_recorded_so_init_can_be_replayed(cfg, admin):
    """`fred init` sur une base à jour n'applique rien (chaque migration inscrit son numéro dans fred_meta)."""
    from fred import bootstrap
    last = max(int(p.name.split("_", 1)[0]) for p in bootstrap.MIGRATIONS_DIR.glob("*.sql"))
    assert bootstrap.schema_version(admin) == last
    assert bootstrap.apply_schema(cfg, cfg.db.name) == []
