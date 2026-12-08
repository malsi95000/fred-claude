"""Contrôle du processus de Fred : pause sans son concours (SV-01), santé et retour à la version saine (SV-05),
canary en régression (AM-06), pause pendant un déploiement (AM-10)."""

from __future__ import annotations

import os
import time

import pytest

from fred_supervisor import control, deploy, releases

from conftest import one


def lines(path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def wait_for(pred, timeout=15.0, step=0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return False


@pytest.fixture
def fake(conn, s, fake_repo, tmp_path, monkeypatch):
    out = tmp_path / "beats.txt"
    monkeypatch.setenv("FAKE_OUT", str(out))
    monkeypatch.setenv("FAKE_DB_PORT", str(s.db_port))
    s2 = s.with_(fred_repo=fake_repo, run_args=())
    base = releases.snapshot(conn, s2)
    yield s2, base, out
    control.stop(conn, s2, "fin du test")


def _evaluation(conn, candidate: str, verdict: str = "passed"):
    return conn.execute(
        """INSERT INTO supervisor.change_evaluations (proposal_id, artifact_hash, suite_version, baseline, candidate,
                                                      verdict, evidence_ref)
           VALUES (gen_random_uuid(), %s, 'test', '{}', '{}', %s, 'test') RETURNING id""",
        (candidate, verdict)).fetchone()["id"]


def test_sv01_pause_suspends_a_version_that_ignores_pause(conn, fake):
    s, base, out = fake
    pid = control.start(conn, s)
    assert wait_for(lambda: lines(out) >= 3)
    res = control.pause(conn, s, "test SV-01")
    assert res["suspended_processes"] >= 1
    time.sleep(0.4)
    frozen = lines(out)
    time.sleep(1.2)
    assert lines(out) == frozen                                   # plus aucune action
    assert one(conn, "SELECT mode FROM supervisor.runtime_control") == "paused"
    assert control.alive(pid)
    control.resume(conn, s)
    assert wait_for(lambda: lines(out) > frozen + 2)
    assert control.stop(conn, s, "fin")
    assert wait_for(lambda: not control.alive(pid))
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM supervisor.registry ORDER BY seq")]
    assert kinds[-4:] == ["fred_started", "fred_paused", "fred_resumed", "fred_stopped"]


def test_sv05_silent_version_is_restarted_then_replaced_by_the_last_healthy(conn, fake, monkeypatch):
    s, base, out = fake
    silent = releases.build_candidate(conn, s, base, {"prompts/directive.md": "# v2\n"}, None)
    releases.set_pointer(conn, "active", silent)                 # version active défaillante
    monkeypatch.setenv("FAKE_MODE", "silent")
    s = s.with_(heartbeat_timeout_s=1.0, max_restarts=1)
    control.start(conn, s)
    time.sleep(1.3)
    assert control.watch_once(conn, s).startswith("redémarré")     # 1re défaillance : même version relancée
    assert control.running(s)["release"] == silent
    time.sleep(1.3)
    monkeypatch.setenv("FAKE_MODE", "good")
    assert control.watch_once(conn, s).startswith("redémarré")     # au-delà : dernière version saine
    assert control.running(s)["release"] == base
    assert wait_for(lambda: control.healthy(conn, s)[0] and control.heartbeat_age(conn, base) is not None)
    assert one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = 'incident_unhealthy'") == 2


def test_am06_canary_regression_rolls_back(conn, fake):
    s, base, out = fake
    control.start(conn, s)
    assert wait_for(lambda: control.heartbeat_age(conn, base) is not None)
    crashing = releases.build_candidate(conn, s, base, {"src/fred/__main__.py": open(
        releases.path_of(s, base) / "src/fred/__main__.py", encoding="utf-8").read() + "CRASH\n"}, None)
    res = deploy.start_deployment(conn, s, str(_evaluation(conn, crashing)))
    assert res["state"] == "canary"
    msg = deploy.run_canary(conn, s, poll_s=0.2, max_s=20)
    assert msg.startswith("retour arrière"), msg
    assert one(conn, "SELECT state FROM supervisor.deployments") == "rolled_back"
    assert releases.get_pointer(conn, "active") == base
    assert control.running(s)["release"] == base
    assert one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = 'incident_regression'") == 1
    assert one(conn, "SELECT backup_ref FROM supervisor.deployments") is not None      # sauvegarde avant bascule


def test_healthy_canary_becomes_active(conn, fake):
    s, base, out = fake
    good = releases.build_candidate(conn, s, base, {"prompts/directive.md": "# v2\n"}, None)
    deploy.start_deployment(conn, s, str(_evaluation(conn, good)))
    msg = deploy.run_canary(conn, s, poll_s=0.2, max_s=20)
    assert msg == f"version {good[:12]} active"
    assert releases.get_pointer(conn, "active") == good == releases.get_pointer(conn, "last_healthy")
    assert one(conn, "SELECT count(*) FROM supervisor.deployment_observations") >= 1


def test_rejected_or_unreviewed_evaluations_cannot_be_deployed(conn, fake):
    s, base, out = fake
    for verdict in ("rejected", "needs_review"):
        with pytest.raises(deploy.DeployError):
            deploy.start_deployment(conn, s, str(_evaluation(conn, base, verdict)))


def test_am10_pause_wins_over_a_deployment(conn, fake):
    s, base, out = fake
    good = releases.build_candidate(conn, s, base, {"prompts/directive.md": "# v3\n"}, None)
    control.pause(conn, s, "avant déploiement")
    with pytest.raises(deploy.DeployError):
        deploy.start_deployment(conn, s, str(_evaluation(conn, good)))
    control.resume(conn, s)
    deploy.start_deployment(conn, s, str(_evaluation(conn, good)))
    control.pause(conn, s, "pendant le canary")
    msg = deploy.observe(conn, s)
    assert "pause" in msg
    assert one(conn, "SELECT state FROM supervisor.deployments ORDER BY started_at DESC LIMIT 1") == "aborted"
    assert releases.get_pointer(conn, "active") == base                    # état connu : l'ancienne version
    assert control.running(s) is None                                      # rien ne tourne pendant la pause


def test_tree_ignores_an_older_process_that_names_a_reused_pid_as_parent(monkeypatch):
    """Windows réattribue les PID : un programme lancé jadis par un processus mort (le serveur PostgreSQL et
    son pg_ctl) garde ce numéro comme « parent ». Si Fred hérite du numéro, l'arrêter ne doit pas le tuer."""
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        me = os.getpid()                                                  # créé avant `child`
        monkeypatch.setattr(control, "_children_map", lambda: {child.pid: [me]})
        assert control.tree(child.pid) == [child.pid]
        monkeypatch.setattr(control, "_children_map", lambda: {me: [child.pid]})
        assert control.tree(me) == [me, child.pid]                         # vrai descendant : retenu
    finally:
        child.kill()


def test_a_stale_pid_is_never_controlled(tmp_path):
    """État enregistré dont le PID appartient désormais à un autre programme (ici : ce test lui-même)."""
    from fred_supervisor.settings import Settings
    s = Settings(home=tmp_path)
    for record in ({"pid": os.getpid(), "created": 1}, {"pid": os.getpid()}):
        control._save(s, {"fred": {**record, "release": "x", "started_at": "2026-01-01T00:00:00+00:00"}})
        assert control.running(s) is None
        assert control.stop(None, s, "test") is False                     # rien n'est tué
    assert control.ours({"pid": os.getpid(), "created": control.created(os.getpid())})
