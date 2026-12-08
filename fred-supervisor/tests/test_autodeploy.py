"""Calibration (D19) et déploiement automatique verrouillé par l'isolement (§6.11, phase 4)."""

from __future__ import annotations

import tomllib
import uuid

from fred_supervisor import autodeploy
from fred_supervisor.settings import load, write_default

from conftest import one


def _eval(conn, verdict="passed", baseline='{"passed": 40}', candidate='{"passed": 41}', proposal=None,
          minutes_ago=0):
    return conn.execute(
        """INSERT INTO supervisor.change_evaluations (proposal_id, artifact_hash, suite_version, baseline, candidate,
                                                      verdict, evidence_ref, created_at)
           VALUES (%s, %s, 'ref-1', %s, %s, %s, 'test', now() - make_interval(mins => %s)) RETURNING *""",
        (proposal or uuid.uuid4(), uuid.uuid4().hex * 2, baseline, candidate, verdict, minutes_ago)).fetchone()


def _owner_deployments(conn, n, state="active"):
    for _ in range(n):
        conn.execute("""INSERT INTO supervisor.deployments (artifact_hash, state, decided_by, rollback_target,
                                                            backup_ref) VALUES ('h', %s, 'owner', 't', 'b')""", (state,))


class Starter:
    """Remplace `deploy.start_deployment` : enregistre l'appel et ouvre un canary, sans lancer de processus."""

    def __init__(self):
        self.calls = []

    def __call__(self, conn, s, evaluation_prefix, decided_by="owner"):
        self.calls.append((evaluation_prefix, decided_by))
        ev = conn.execute("SELECT * FROM supervisor.change_evaluations WHERE id::text = %s",
                          (evaluation_prefix,)).fetchone()
        conn.execute("""INSERT INTO supervisor.deployments (artifact_hash, evaluation_id, state, decided_by,
                                                            rollback_target, backup_ref)
                        VALUES (%s, %s, 'canary', %s, 't', 'b')""", (ev["artifact_hash"], ev["id"], decided_by))
        return {"state": "canary"}


def _kinds(conn, kind):
    return one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = %s", (kind,))


def test_calibration_blocks_until_ten_owner_deployments(s, conn):
    _eval(conn)
    starter = Starter()
    _owner_deployments(conn, 9)
    _owner_deployments(conn, 3, state="aborted")              # un déploiement interrompu ne calibre rien
    res = autodeploy.check(conn, s, starter=starter)
    assert res["state"] == "calibration" and res["reviewed"] == 9 and res["required"] == 10
    assert starter.calls == []
    _owner_deployments(conn, 1, state="rolled_back")         # un retour arrière compte : l'évaluateur a été jugé
    assert autodeploy.calibration(conn, s)["done"]


def test_locked_without_isolation_and_logged_once(s, conn):
    """Base locale en « trust » et pas de compte Windows dédié : verrou, consigné une seule fois."""
    _eval(conn)
    _owner_deployments(conn, 10)
    starter = Starter()
    for _ in range(3):
        res = autodeploy.check(conn, s, starter=starter)
        assert res["state"] == "locked" and res["waiting"] == 1
    assert starter.calls == []
    assert any("trust" in p for p in res["problems"])
    assert any("compte Windows" in p for p in res["problems"])
    assert _kinds(conn, "auto_deploy_locked") == 1
    st = conn.execute("SELECT * FROM supervisor.auto_deploy_state").fetchone()
    assert st["isolation"] == "none" and st["lock_logged"] and "trust" in st["isolation_evidence"]


def test_declared_account_alone_does_not_unlock(s, conn):
    """Déclarer un compte ne suffit pas : la règle « trust » de PostgreSQL garde le verrou fermé."""
    problems = autodeploy.isolation_problems(s.with_(extra={"fred_windows_user": "fred-svc"}))
    assert problems and all("compte Windows" not in p for p in problems)
    assert any("trust" in p for p in problems)


def test_am11_only_measured_passed_evaluations(s, conn, monkeypatch):
    """`needs_review`, `rejected`, ou un « passed » sans mesure : jamais de déploiement automatique."""
    monkeypatch.setattr(autodeploy, "isolation_problems", lambda s: [])
    _owner_deployments(conn, 10)
    _eval(conn, verdict="needs_review")
    _eval(conn, verdict="rejected")
    _eval(conn, baseline="{}")
    _eval(conn, candidate="{}")
    prop = uuid.uuid4()
    _eval(conn, proposal=prop, minutes_ago=5)                 # dépassée par une réévaluation plus récente
    _eval(conn, proposal=prop, verdict="needs_review")
    starter = Starter()
    assert autodeploy.pending(conn) == []
    assert autodeploy.check(conn, s, starter=starter)["state"] == "idle"
    assert starter.calls == []


def test_deploys_oldest_when_calibrated_and_isolated(s, conn, monkeypatch):
    monkeypatch.setattr(autodeploy, "isolation_problems", lambda s: [])
    _owner_deployments(conn, 10)
    old = _eval(conn, minutes_ago=10)
    _eval(conn, minutes_ago=1)
    starter = Starter()
    res = autodeploy.check(conn, s, starter=starter)
    assert res["state"] == "deploying" and res["evaluation_id"] == str(old["id"])
    assert starter.calls == [(str(old["id"]), "supervisor_policy")]
    assert _kinds(conn, "auto_deploy_started") == 1 and _kinds(conn, "isolation_verified") == 1
    assert one(conn, "SELECT isolation FROM supervisor.auto_deploy_state") == "verified"
    res = autodeploy.check(conn, s, starter=starter)          # canary ouvert : la suivante attend
    assert res["state"] == "waiting" and res["waiting"] == 1 and len(starter.calls) == 1


def test_pause_holds_auto_deploy(s, conn, monkeypatch):
    monkeypatch.setattr(autodeploy, "isolation_problems", lambda s: [])
    _owner_deployments(conn, 10)
    _eval(conn)
    conn.execute("UPDATE supervisor.runtime_control SET mode = 'paused', reason = 'test'")
    starter = Starter()
    assert autodeploy.check(conn, s, starter=starter)["state"] == "waiting"
    assert starter.calls == []


def test_isolation_setting_loaded_and_appended(s):
    path = write_default(s)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert raw["isolation"]["fred_windows_user"] == "" and raw["deploy"]["calibration_changes"] == 10
    path.write_text(path.read_text(encoding="utf-8").replace("fred_windows_user = ''", "fred_windows_user = 'fred-svc'"),
                    encoding="utf-8")
    assert load(s.home).extra["fred_windows_user"] == "fred-svc"
    # un fichier de phase 4 plus ancien, sans [isolation], reçoit la section une seule fois
    text = path.read_text(encoding="utf-8")
    path.write_text(text[:text.index("\n# Isolement")] + "\n", encoding="utf-8")
    write_default(s)
    write_default(s)
    assert path.read_text(encoding="utf-8").count("[isolation]") == 1
