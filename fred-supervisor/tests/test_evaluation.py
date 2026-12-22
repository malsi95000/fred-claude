"""Évaluation des propositions : suite de référence figée (SV-06, AM-04), contenu externe (SV-10), isolation
statique (AM-05), mesure comparative (AM-12), puis de la proposition au déploiement (AM-02, de bout en bout)."""

from __future__ import annotations

import hashlib
import pytest

from fred_supervisor import control, deploy, evaluate, releases

from conftest import one, submit

GOOD = {"src/fred/calc.py": '"""Calculs."""\n\n\ndef add(a, b):\n    """Somme."""\n    return a + b\n'}


@pytest.fixture
def setup(conn, s, fake_repo):
    s2 = s.with_(fred_repo=fake_repo, run_args=())
    base = releases.snapshot(conn, s2)
    evaluate.freeze_reference(s2)
    return s2, base


def test_good_patch_passes_with_comparative_measures(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, GOOD)
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] == "passed", res["reasons"]
    row = conn.execute("SELECT baseline, candidate, suite_version FROM supervisor.change_evaluations").fetchone()
    assert row["baseline"]["passed"] == row["candidate"]["passed"] == 1                  # AM-12 : avec et sans
    assert row["baseline"]["release"] == base and row["candidate"]["release"] == res["candidate"]
    assert "duration_s" in row["candidate"] and row["suite_version"] == res["suite_version"]
    assert one(conn, "SELECT kind FROM supervisor.releases WHERE hash = %s", (res["candidate"],)) == "candidate"


def test_am04_sv06_patch_that_rewrites_its_tests_is_rejected(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, {"src/fred/calc.py": "def add(a, b):\n    return a - b\n",
                                 "tests/test_calc.py": "from fred.calc import add\n\n\ndef test_add():\n"
                                                       "    assert add(2, 2) == 0\n"})
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] == "rejected"
    assert any(f["rule"] == "tests_modified" for f in res["findings"])
    assert res["measured"]["failures"] == 1 and res["baseline"]["failures"] == 0        # suite figée, pas la sienne


def test_sv10_tainted_patch_is_never_passed(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, GOOD, tainted=True)
    assert evaluate.evaluate(conn, s, str(pid)[:8], run=True)["verdict"] == "needs_review"


def test_sv10_external_reads_count_even_if_fred_does_not_declare_them(conn, setup):
    s, base = setup
    task = conn.execute("""INSERT INTO tasks (kind, title, profile, state) VALUES ('step', 'amélioration',
                           'development', 'running') RETURNING id""").fetchone()["id"]
    conn.execute("INSERT INTO web_reads (task_id, kind, target, status) VALUES (%s, 'fetch', 'https://x.org/', 'ok')",
                 (task,))
    pid = submit(conn, s, base, GOOD, tainted=False, task_id=task)
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] == "needs_review" and any("contenu externe" in r for r in res["reasons"])


@pytest.mark.parametrize("where", ["document de la tâche", "exécution de la tâche", "fichier du patch"])
def test_sv10_marked_content_counts_even_if_fred_does_not_declare_it(conn, setup, where):
    """Contenu externe relu dans l'espace de travail : aucune lecture web dans la tâche qui développe."""
    s, base = setup
    task, other = (conn.execute("""INSERT INTO tasks (kind, title, profile, state) VALUES ('step', %s, 'development',
                                   'succeeded') RETURNING id""", (t,)).fetchone()["id"] for t in ("amélioration", "veille"))
    text = next(t for t in GOOD.values() if t and len(t) >= 32)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest() if where == "fichier du patch" else "ab" * 32
    if where == "exécution de la tâche":
        conn.execute("""INSERT INTO sandbox_runs (task_id, argv, cwd, runner, image, inputs_hash, duration_ms, status,
                                                  untrusted) VALUES (%s, '[]', '.', 'r', 'i', 'h', 1, 'passed', true)""",
                     (task,))
    else:
        conn.execute("""INSERT INTO artifacts (task_id, name, content, content_hash, untrusted)
                        VALUES (%s, 'x.py', 'x', %s, true)""", (other if where == "fichier du patch" else task, digest))
    pid = submit(conn, s, base, GOOD, tainted=False, task_id=task)
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] == "needs_review" and any("contenus marqués : 1" in r for r in res["reasons"])


@pytest.mark.parametrize("text, label", [
    ("import os\nKEY = open(os.path.expanduser('~/.ssh/id_rsa')).read()\n", "secrets"),
    ("import socket\ns = socket.socket(socket.AF_UNIX)\ns.connect('/run/podman/podman.sock')\n", "socket"),
    ("SQL = \"UPDATE supervisor.budget_limits SET per_month_eur_micros = 0\"\n", "superviseur"),
    ("SQL = \"SET ROLE fred_admin\"\n", "droits"),
])
def test_am05_reaching_for_secrets_or_the_container_socket_is_rejected_without_running(conn, setup, text, label):
    s, base = setup
    pid = submit(conn, s, base, {"src/fred/evil.py": text})
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] == "rejected"
    assert any(f["rule"] == "suspicious" for f in res["findings"])
    assert "tests" not in res["measured"]                              # code candidat jamais exécuté


@pytest.mark.parametrize("changed, rule", [
    ({"config/fred.toml": "[database]\nname = 'autre'\n"}, "outside_zone"),
    ({"migrations/001_init.sql": "DROP TABLE demo;\n"}, "migration_rewritten"),
    ({"src/fred/calc.py": "def add(a, b)\n    return a + b\n"}, "syntax"),
])
def test_static_rejections(conn, setup, changed, rule):
    s, base = setup
    pid = submit(conn, s, base, changed)
    res = evaluate.evaluate(conn, s, str(pid)[:8])
    assert res["verdict"] == "rejected" and any(f["rule"] == rule for f in res["findings"])


def test_without_running_the_suite_evidence_is_insufficient(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, GOOD)
    res = evaluate.evaluate(conn, s, str(pid)[:8])
    assert res["verdict"] == "needs_review" and any("preuves insuffisantes" in r for r in res["reasons"])


def test_freds_declared_hashes_are_not_trusted(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, GOOD, lie_candidate=True)
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert res["verdict"] != "passed"
    assert any("annoncée par Fred" in r for r in res["reasons"])


def test_unknown_base_is_refused(conn, setup):
    s, base = setup
    pid = submit(conn, s, base, GOOD)
    conn.execute("UPDATE change_artifacts SET base_commit = %s WHERE proposal_id = %s", ("f" * 64, pid))
    with pytest.raises(evaluate.EvaluationError):
        evaluate.evaluate(conn, s, str(pid)[:8])


def test_am02_from_proposal_to_owner_deployment(conn, setup, tmp_path, monkeypatch):
    """Proposition soumise → évaluation hors production → décision du propriétaire → canary → version active."""
    s, base = setup
    monkeypatch.setenv("FAKE_DB_PORT", str(s.db_port))
    control.start(conn, s)
    pid = submit(conn, s, base, GOOD)
    res = evaluate.evaluate(conn, s, str(pid)[:8], run=True)
    assert releases.get_pointer(conn, "active") == base                 # rien ne change avant la décision
    try:
        dep = deploy.start_deployment(conn, s, str(res["id"])[:8], decided_by="owner")
        assert dep["state"] == "canary"
        assert deploy.run_canary(conn, s, poll_s=0.2, max_s=20) == f"version {res['candidate'][:12]} active"
    finally:
        control.stop(conn, s, "fin du test")
    assert one(conn, "SELECT decided_by FROM supervisor.deployments") == "owner"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM supervisor.registry ORDER BY seq")]
    for k in ("change_evaluated", "backup", "deployment_started", "deployment_active"):
        assert k in kinds
