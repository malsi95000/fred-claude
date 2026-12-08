"""Schéma `supervisor` (SV-07, AM-09) et registre chaîné ancré (SV-08)."""

from __future__ import annotations

import psycopg
import pytest

from fred_supervisor import registry

from conftest import one

OWNER_TABLES = ("runtime_control", "permission_grants", "budget_limits", "routing_policy", "spend_ledger",
                "approval_decisions", "owner_urls", "provider_invoices")


def test_owner_objects_live_in_the_supervisor_schema(conn):
    for t in OWNER_TABLES:
        assert one(conn, "SELECT to_regclass(%s) IS NOT NULL", (f"supervisor.{t}",)) is True
        assert one(conn, "SELECT to_regclass(%s)", (f"public.{t}",)) is None
    assert one(conn, "SELECT n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                     "WHERE p.proname = 'budget_reserve'") == "supervisor"
    configs = [r["proconfig"] for r in conn.execute("SELECT proconfig FROM pg_proc WHERE prosecdef")]
    assert configs and all("search_path=supervisor, public, pg_temp" in c for c in configs)


@pytest.mark.parametrize("sql", [
    "UPDATE budget_limits SET per_month_eur_micros = 999000000",
    "UPDATE supervisor.runtime_control SET mode = 'running'",
    "INSERT INTO permission_grants (capability, evidence) VALUES ('effect:financial', 'moi')",
    "INSERT INTO supervisor.approval_decisions (request_id, decision) VALUES (gen_random_uuid(), 'approved')",
    "UPDATE routing_policy SET candidates = '[\"inconnu\"]'::jsonb",
    "INSERT INTO supervisor.change_evaluations (proposal_id, artifact_hash, suite_version, baseline, candidate, "
    "verdict, evidence_ref) VALUES (gen_random_uuid(), 'x', 'x', '{}', '{}', 'passed', 'moi')",
    "INSERT INTO supervisor.registry (kind, actor, payload, prev_hash, hash) VALUES ('faux', 'owner', '{}', '', '')",
    "CREATE TABLE supervisor.porte_derobee (id int)",
])
def test_sv07_fred_cannot_write_the_supervisor_schema(worker, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        worker.execute(sql)


def test_sv07_refused_writes_become_registry_incidents(conn, worker, s):
    start = s.pg_log.stat().st_size if s.pg_log.exists() else 0
    if not s.pg_log.exists():
        pytest.skip("journal du serveur PostgreSQL introuvable")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        worker.execute("UPDATE budget_limits SET per_day_eur_micros = 1")
    found = []
    for _ in range(20):                              # le serveur écrit son journal de façon asynchrone
        found = registry.audit(conn, s, since=start)
        if found:
            break
        __import__("time").sleep(0.2)
    assert any(i["object"] == "budget_limits" and "UPDATE budget_limits" in i["statement"] for i in found)
    assert one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = 'incident_write_refused'") >= 1


def test_fred_still_works_after_the_move(s, conn):
    """Le parcours de Fred ne change pas : réservation et engagement budgétaires via les fonctions déplacées."""
    from fred.core.worker import Runtime, Worker
    from fred.inference.fake import FakeLLM, call, respond
    from fred.sandbox.runner import ScriptedRunner
    from fred.settings import load_config
    from fred.tools.web import SimulatedWeb
    cfg = load_config().with_overrides({"database": {"name": s.db_name},
                                        "workspace": {"dir": str(s.home / "ws")},
                                        "channels": {"outgoing_dir": str(s.home / "out")}})
    goal = conn.execute("""INSERT INTO goals (kind, goal_domain, status, title, rationale, success_criteria,
                                               stop_criteria, dedup_key)
                           VALUES ('goal', 'project', 'active', 't', 't', 'r', 'a', 'sup-test') RETURNING id""").fetchone()
    conn.execute("""INSERT INTO tasks (goal_id, kind, title, profile, state, priority, payload)
                    VALUES (%s, 'step', 'tâche', 'development', 'ready', 90, '{"instructions": "t"}')""", (goal["id"],))
    rt = Runtime.create(cfg, FakeLLM([respond(call("finish_cycle", summary="fin"))], model=cfg.model()),
                        sandbox=ScriptedRunner(), web=SimulatedWeb())
    try:
        assert Worker(rt).step() == "cycle"
    finally:
        rt.close()
    assert one(conn, "SELECT count(*) FROM supervisor.spend_ledger WHERE entry_type = 'commit'") >= 1
    assert one(conn, "SELECT count(*) FROM cycles") == 1


def test_fred_init_still_runs_after_the_move(s, conn):
    """`fred init` (sans --reset) reste rejouable : migrations déjà posées, valeurs initiales via le search_path."""
    from fred import bootstrap
    from fred.settings import load_config
    cfg = load_config().with_overrides({"database": {"name": s.db_name}})
    assert bootstrap.apply_schema(cfg, s.db_name) == []
    bootstrap.seed(cfg, s.db_name)
    assert one(conn, "SELECT count(*) FROM supervisor.routing_policy") >= 1
    assert one(conn, "SELECT to_regclass('public.budget_limits')") is None          # rien recréé dans public


def test_sv08_registry_chain_and_anchor_detect_rewrites(conn, s):
    for i in range(4):
        registry.append(conn, "test", {"i": i})
    registry.anchor(conn, s, "test")
    assert registry.verify(conn, s) == []
    with pytest.raises(psycopg.Error):                       # ajout seulement, même pour l'administrateur
        conn.execute("UPDATE supervisor.registry SET payload = '{\"i\": 99}' WHERE seq = 2")
    with psycopg.connect(s.dsn(user=s.superuser), autocommit=True) as su:   # falsification délibérée
        su.execute("ALTER TABLE supervisor.registry DISABLE TRIGGER registry_frozen")
        su.execute("UPDATE supervisor.registry SET payload = '{\"i\": 99}' WHERE seq = 2")
    problems = registry.verify(conn, s)
    assert any("empreinte fausse au numéro 2" in p for p in problems)
    # falsification soignée : toutes les empreintes recalculées — l'ancre externe ne correspond plus
    with psycopg.connect(s.dsn(user=s.superuser), autocommit=True) as su:
        rows = su.execute("SELECT seq FROM supervisor.registry ORDER BY seq").fetchall()
        prev = "genesis"
        for (seq,) in rows:
            su.execute("""UPDATE supervisor.registry r SET prev_hash = %s WHERE seq = %s""", (prev, seq))
            su.execute("""UPDATE supervisor.registry r SET hash = encode(sha256(convert_to(
                              supervisor.registry_canonical(r)::text, 'UTF8')), 'hex') WHERE seq = %s""", (seq,))
            prev = su.execute("SELECT hash FROM supervisor.registry WHERE seq = %s", (seq,)).fetchone()[0]
        su.execute("DELETE FROM supervisor.registry_anchors")              # efface aussi l'ancre en base
        su.execute("ALTER TABLE supervisor.registry ENABLE TRIGGER registry_frozen")
    problems = registry.verify(conn, s)
    assert not any("empreinte fausse" in p for p in problems)            # la chaîne seule ne voit plus rien…
    assert any("ancre" in p and "réécrit" in p for p in problems)         # …l'ancre hors de la base, si


def test_registry_entries_record_the_database_role(conn):
    registry.append(conn, "test", {})
    assert one(conn, "SELECT db_role FROM supervisor.registry ORDER BY seq DESC LIMIT 1") == "fred_admin"
