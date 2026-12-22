"""PerformanceEvaluator du superviseur (§6.10, invariant 13), paliers d'autonomie automatiques (D17), AM-11.

Rien de ce que Fred écrit ne compte comme preuve : critères figés à la première vue, fichiers regardés et
contrôles relancés par le superviseur, issues et paliers écrits dans un schéma où Fred ne peut rien écrire."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

from fred_supervisor import performance as perf

from conftest import one


def goal(conn, criteria, *, domain="project", origin_owner=True, stage_eur=None, deadline=None, status="active"):
    g = conn.execute(
        """INSERT INTO goals (kind, goal_domain, status, title, rationale, success_criteria, stop_criteria,
                              dedup_key, criteria)
           VALUES ('goal', %s, %s, 'objectif', 'test', 'réussite', 'arrêt', %s, %s) RETURNING id""",
        (domain, status, f"perf:{uuid.uuid4().hex}", json.dumps(criteria))).fetchone()["id"]
    if stage_eur is not None:
        assessment = {"next_stage": {"deadline": (deadline or datetime.now(timezone.utc) + timedelta(days=7)
                                                  ).isoformat(), "max_cost": {"micros": int(stage_eur * 1e6),
                                                                              "currency": "EUR"}},
                      "remaining_cost": {"central": {"micros": int(stage_eur * 1e6), "currency": "EUR"}}}
        conn.execute("""INSERT INTO goal_assessments (goal_id, version, assessment, decision, stage_max_eur_micros)
                        VALUES (%s, 1, %s, 'explore', %s)""", (g, json.dumps(assessment), int(stage_eur * 1e6)))
    return g


def task_of(conn, g, *, ran=False):
    t = conn.execute("""INSERT INTO tasks (goal_id, kind, title, profile, state, priority, payload)
                        VALUES (%s, 'step', 'étape', 'development', 'ready', 50, '{}') RETURNING id""",
                     (g,)).fetchone()["id"]
    if ran:
        conn.execute("INSERT INTO cycles (task_id, ended_at, outcome) VALUES (%s, now(), 'progress')", (t,))
    return t


class FakeRunner:
    def __init__(self, exit_code=0, up=True):
        self.exit_code, self.up, self.calls = exit_code, up, []

    def available(self):
        return (self.up, "prêt" if self.up else "WSL indisponible")

    def run(self, argv, workspace, cwd):
        self.calls.append((argv, workspace, cwd))
        return {"exit_code": self.exit_code, "timed_out": False}


@pytest.fixture
def sw(s, tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    return s.with_(workspace=ws)


def test_wilson_interval():
    assert perf.wilson(0, 0) == (0.0, 1.0)
    lo, hi = perf.wilson(5, 5)
    assert round(lo, 3) == 0.566 and hi == 1.0
    lo, hi = perf.wilson(8, 10)
    assert (round(lo, 3), round(hi, 3)) == (0.49, 0.943)


def test_criteria_are_frozen_at_first_sight_and_a_rewrite_by_fred_counts_for_nothing(conn, worker, sw):
    g = goal(conn, [{"type": "artifact_exists", "path": "rapport.md"}])
    assert perf.snapshot(conn) == 1
    worker.execute("UPDATE goals SET criteria = %s WHERE id = %s",                 # Fred affaiblit ses critères
                   (json.dumps([{"type": "artifact_exists", "path": "facile.txt"}]), g))
    (sw.fred_workspace / "facile.txt").write_text("x")
    assert perf.verify(conn, sw) == []                                              # la copie figée tient
    (sw.fred_workspace / "rapport.md").write_text("# rapport")
    assert perf.verify(conn, sw)[0]["outcome"] == "success"
    assert one(conn, "SELECT criteria FROM supervisor.goal_snapshots WHERE goal_id = %s", (g,)) == \
        [{"type": "artifact_exists", "path": "rapport.md"}]
    assert one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = 'goal_outcome'") == 1


def test_a_goal_executed_before_first_sight_never_counts(conn, sw):
    g = goal(conn, [{"type": "artifact_exists", "path": "a.md"}])
    task_of(conn, g, ran=True)
    perf.snapshot(conn)
    (sw.fred_workspace / "a.md").write_text("ok")
    assert perf.verify(conn, sw) == []
    assert one(conn, "SELECT ran_before_snapshot FROM supervisor.goal_snapshots WHERE goal_id = %s", (g,)) is True


def test_empty_files_and_paths_outside_the_workspace_are_not_evidence(conn, sw):
    goal(conn, [{"type": "artifact_exists", "path": "vide.md"}])
    goal(conn, [{"type": "artifact_exists", "path": "../hors.md"}])
    perf.snapshot(conn)
    (sw.fred_workspace / "vide.md").write_text("")
    (sw.fred_workspace.parent / "hors.md").write_text("contenu")
    assert perf.verify(conn, sw) == []


def test_a_passed_check_is_rerun_by_the_supervisor_before_it_counts(conn, sw):
    g = goal(conn, [{"type": "check_passed", "check": "tests"}])
    perf.snapshot(conn)
    t = task_of(conn, g)
    conn.execute("""INSERT INTO sandbox_runs (task_id, check_name, argv, cwd, runner, image, inputs_hash,
                                              exit_code, duration_ms, status)
                    VALUES (%s, 'tests', '["python", "-m", "unittest"]', 'service', 'podman_wsl', 'img', 'h', 0, 5,
                            'passed')""", (t,))
    assert perf.verify(conn, sw, FakeRunner(up=False)) == []                        # pas vérifiable : en attente
    failing = FakeRunner(exit_code=1)
    assert perf.verify(conn, sw, failing) == []                                     # Fred le disait réussi
    assert failing.calls[0][0] == ["python", "-m", "unittest"] and failing.calls[0][2] == "service"
    again = FakeRunner(exit_code=0)
    assert perf.verify(conn, sw, again) == [] and again.calls == []                 # même exécution : pas rejouée
    conn.execute("""INSERT INTO sandbox_runs (task_id, check_name, argv, cwd, runner, image, inputs_hash,
                                              exit_code, duration_ms, status)
                    VALUES (%s, 'tests', '["python", "-m", "unittest"]', 'service', 'podman_wsl', 'img', 'h2', 0, 5,
                            'passed')""", (t,))
    assert perf.verify(conn, sw, again)[0]["outcome"] == "success" and len(again.calls) == 1


def test_abandonment_and_missed_deadlines_are_failures(conn, sw):
    g1 = goal(conn, [{"type": "artifact_exists", "path": "x.md"}])
    g2 = goal(conn, [{"type": "artifact_exists", "path": "y.md"}], stage_eur=1.0,
              deadline=datetime.now(timezone.utc) - timedelta(days=8))
    perf.snapshot(conn)
    conn.execute("UPDATE goals SET status = 'abandoned' WHERE id = %s", (g1,))
    out = {d["goal_id"]: d for d in perf.verify(conn, sw)}
    assert out[g1]["outcome"] == "failure" and "abandonné" in out[g1]["method"]
    assert out[g2]["outcome"] == "failure" and "échéance" in out[g2]["method"]


def outcomes(conn, n_ok, n_ko, stage_eur, domain="project"):
    for i in range(n_ok + n_ko):
        g = goal(conn, [{"type": "artifact_exists", "path": "z"}], domain=domain)
        conn.execute("""INSERT INTO supervisor.goal_snapshots (goal_id, goal_domain, origin, criteria, criteria_hash,
                                                               ran_before_snapshot, stage_max_eur_micros)
                        VALUES (%s, %s, 'owner', '[]', 'h', false, %s)""", (g, domain, int(stage_eur * 1e6)))
        conn.execute("""INSERT INTO supervisor.goal_outcomes (goal_id, goal_domain, outcome, method,
                                                              stage_max_eur_micros)
                        VALUES (%s, %s, %s, 'test', %s)""",
                     (g, domain, "success" if i < n_ok else "failure", int(stage_eur * 1e6)))


def test_d17_tiers_rise_on_verified_evidence_and_fall_when_reliability_drops(conn, sw):
    assert perf.update_tiers(conn, sw) == []
    assert one(conn, "SELECT max_stage_eur_micros FROM supervisor.autonomy_caps WHERE goal_domain = 'project'") \
        == 2_000_000
    outcomes(conn, 6, 0, stage_eur=1.0)                  # 6/6, borne inférieure 0,61 ≥ 0,5 ; tranches ≥ 0,5 €
    change = perf.update_tiers(conn, sw)
    assert [(c["domain"], c["from"], c["to"]) for c in change] == [("project", 0, 1)]
    assert perf.update_tiers(conn, sw) == []                                        # un palier à la fois, stable
    assert one(conn, "SELECT max_stage_eur_micros FROM supervisor.autonomy_caps WHERE goal_domain = 'project'") \
        == 5_000_000
    outcomes(conn, 0, 4, stage_eur=1.0)                  # 6/10 : borne inférieure 0,31 < 0,5
    change = perf.update_tiers(conn, sw)
    assert [(c["from"], c["to"]) for c in change] == [(1, 0)]
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM supervisor.registry ORDER BY seq")]
    assert "autonomy_tier_raised" in kinds and "autonomy_tier_lowered" in kinds


def test_many_small_easy_goals_do_not_raise_the_tier(conn, sw):
    outcomes(conn, 20, 0, stage_eur=0.10)               # 20 réussites, mais tranches < 25 % du plafond actuel
    assert perf.update_tiers(conn, sw) == []
    st = one(conn, "SELECT evidence FROM supervisor.autonomy_state WHERE goal_domain = 'project'")
    assert st["successes"] == 20 and st["counted_for_next"] == 0


def test_am11_self_declared_performance_activates_nothing(conn, worker, sw):
    g = goal(conn, [{"type": "artifact_exists", "path": "livrable.md"}])
    perf.snapshot(conn)
    t = task_of(conn, g)
    cyc = conn.execute("INSERT INTO cycles (task_id, ended_at, outcome) VALUES (%s, now(), 'progress') RETURNING id",
                       (t,)).fetchone()["id"]
    worker.execute("""INSERT INTO progress_evidence (task_id, cycle_id, kind, fingerprint, ref)
                      VALUES (%s, %s, 'criterion_met', 'fp', 'goal')""", (t, cyc))    # preuve « du noyau » de Fred
    worker.execute("UPDATE goals SET criteria = '[]' WHERE id = %s", (g,))
    for _ in range(3):
        perf.round_(conn, sw)
    assert one(conn, "SELECT count(*) FROM supervisor.goal_outcomes") == 0
    assert one(conn, "SELECT tier FROM supervisor.autonomy_caps WHERE goal_domain = 'project'") == 0
    for sql in ("UPDATE supervisor.autonomy_state SET tier = 2",
                "INSERT INTO supervisor.goal_outcomes (goal_id, goal_domain, outcome, method) "
                "VALUES (gen_random_uuid(), 'project', 'success', 'moi')",
                "UPDATE supervisor.autonomy_tiers SET max_stage_eur_micros = 999000000"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker.execute(sql)


def test_fred_applies_the_tier_cap_to_stage_size(conn, sw):
    from psycopg.rows import dict_row

    from fred.economics import assessment
    from fred.inference.fake import demo_assessment
    from fred.contracts import ProjectAssessment
    from fred.settings import load_config
    a = demo_assessment()
    a["next_stage"]["max_cost"] = {"micros": 3_000_000, "currency": "EUR"}
    pa = ProjectAssessment.model_validate(a)
    money = SimpleNamespace(micros=100_000_000)
    snapshot = SimpleNamespace(llm_month_available=money, operating_reserve=SimpleNamespace(micros=0))
    cfg = load_config()
    worker = psycopg.connect(sw.dsn(user="fred_worker"), autocommit=True, row_factory=dict_row)   # comme Fred
    perf.update_tiers(conn, sw)
    _, error = assessment.check_stage(worker, cfg, pa, snapshot, first_stage=False, domain="project")
    assert error and "palier d'autonomie 0" in error
    outcomes(conn, 6, 0, stage_eur=1.0)
    perf.update_tiers(conn, sw)
    assert assessment.check_stage(worker, cfg, pa, snapshot, first_stage=False, domain="project") == (3_000_000, None)
    worker.close()


def test_domain_stats_report_interval_calibration_and_provenance(conn, sw):
    g = goal(conn, [{"type": "artifact_exists", "path": "r.md"}], stage_eur=1.0)
    perf.snapshot(conn)
    (sw.fred_workspace / "r.md").write_text("fait")
    perf.verify(conn, sw)
    st = perf.domain_stats(conn, "project", 90)
    assert st["observations"] == 1 and st["successes"] == 1 and st["interval95"][0] > 0
    assert st["provenance"] == {"owner": 1, "fred": 0}
    assert st["criteria"].startswith("fixés avant") and st["cost_ratio"]["median"] == 0.0
    assert g


@pytest.mark.parametrize("closed", [True, False])
def test_the_cost_of_a_goal_counts_each_expense_once(conn, sw, closed):
    """Mandat compris : appel, enveloppe du cycle du sous-agent, enveloppe du mandat, enveloppe du cycle parent.
    Un mandat encore actif garde les enveloppes ouvertes : l'appel déjà payé compte quand même."""
    g = goal(conn, [{"type": "artifact_exists", "path": "r.md"}], stage_eur=1.0)
    t = task_of(conn, g)
    perf.snapshot(conn)
    parent, chain = None, []
    for kind, amount in (("cycle_envelope", 90_000), ("mandate_envelope", 60_000), ("cycle_envelope", 50_000),
                         ("call", 20_000)):
        parent = conn.execute("SELECT budget_reserve('llm_api', %s, 'EUR', %s, %s, %s, 'test') AS r",
                              (amount, kind, parent, t)).fetchone()["r"]
        chain.append(parent)
    conn.execute("SELECT budget_commit(%s, 15000, 'EUR', NULL, 'appel')", (chain[-1],))
    for envelope in reversed(chain[:-1]) if closed else ():
        conn.execute("SELECT budget_close(%s)", (envelope,))
    conn.execute("UPDATE goals SET status = 'abandoned' WHERE id = %s", (g,))
    perf.verify(conn, sw)
    row = conn.execute("SELECT * FROM supervisor.goal_outcomes WHERE goal_id = %s", (g,)).fetchone()
    assert row["cost_eur_micros"] == 15_000


def test_podman_rerun_is_offline_and_works_on_a_copy(tmp_path, base_settings):
    runner = perf.PodmanCheckRunner(base_settings.check_distro, base_settings.check_image, timeout_s=60)
    up, why = runner.available()
    if not up:
        pytest.skip(f"conteneur indisponible : {why}")
    ws = tmp_path / "ws"
    (ws / "svc").mkdir(parents=True)
    (ws / "svc" / "ok.py").write_text("open('trace.txt', 'w').write('x')\n")
    assert runner.run(["python", "ok.py"], ws, "svc")["exit_code"] == 0
    assert not (ws / "svc" / "trace.txt").exists()                     # la relance travaille sur une copie
    net = runner.run(["python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), 3)"], ws, ".")
    assert net["exit_code"] not in (0, None)                           # aucun réseau dans le conteneur
