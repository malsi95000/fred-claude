"""Fixtures du superviseur.

Une base modèle est construite une fois par session avec le schéma de Fred (ses migrations, via son
bootstrap : le banc d'essai seulement, le superviseur lui-même n'importe jamais Fred) puis le schéma
`supervisor`. Chaque test reçoit une copie neuve de ce modèle et un dossier de superviseur temporaire.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import textwrap
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

FRED_REPO = Path(__file__).resolve().parents[2] / "fred"
sys.path.insert(0, str(FRED_REPO / "src"))

from fred_supervisor import db as sdb  # noqa: E402
from fred_supervisor import releases  # noqa: E402
from fred_supervisor.settings import Settings  # noqa: E402

TEST_DB = os.environ.get("FRED_SUP_TEST_DB", "fred_sup_test")   # une base par processus pour lancer en parallèle
TEMPLATE = TEST_DB + "_template"


@pytest.fixture(scope="session")
def base_settings():
    from fred import bootstrap
    from fred.settings import load_config
    cfg = load_config()
    try:
        bootstrap.ensure_roles(cfg)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL local indisponible : lancer `python -m fred db start` dans le dossier de Fred")
    s = Settings(db_host=cfg.db.host, db_port=cfg.db.port, db_name=TEMPLATE, admin_user=cfg.db.admin_user,
                 superuser=cfg.db.superuser, python=Path(sys.executable), fred_repo=FRED_REPO)
    sdb.drop_database(s, TEMPLATE)
    bootstrap.create_database(cfg, TEMPLATE)
    bootstrap.apply_schema(cfg, TEMPLATE)
    bootstrap.seed(cfg, TEMPLATE)
    sdb.init_schema(s, TEMPLATE)
    yield s
    sdb.drop_database(s, TEST_DB)
    sdb.drop_database(s, TEMPLATE)


@pytest.fixture
def s(base_settings, tmp_path):
    with psycopg.connect(base_settings.dsn("postgres", base_settings.superuser), autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{TEST_DB}" TEMPLATE "{TEMPLATE}" OWNER {base_settings.admin_user}')
        c.execute(f'ALTER DATABASE "{TEST_DB}" SET search_path = public, supervisor')
    yield base_settings.with_(db_name=TEST_DB, home=tmp_path / "supervisor-home", heartbeat_timeout_s=10.0,
                              canary_seconds=1.0, max_restarts=1)


@pytest.fixture
def conn(s):
    c = sdb.connect(s)
    yield c
    c.close()


@pytest.fixture
def worker(s):
    c = psycopg.connect(s.dsn(user="fred_worker"), autocommit=True)
    yield c
    c.close()


def one(conn, sql: str, params: tuple = ()) -> Any:
    row = conn.execute(sql, params).fetchone()
    return None if row is None else next(iter(row.values()))


# ---------------------------------------------------------------------------
# Un « Fred » minuscule : de quoi lancer, suspendre, faire échouer et évaluer sans le vrai agent
# ---------------------------------------------------------------------------

FAKE_MAIN = '''
import os, sys, time
import psycopg

mode = os.environ.get("FAKE_MODE", "good")
if "CRASH" in open(__file__, encoding="utf-8").read().split("#" + "MARK")[-1]:
    sys.exit(3)
out = os.environ.get("FAKE_OUT")
conn = psycopg.connect(f"host=127.0.0.1 port={os.environ.get('FAKE_DB_PORT', '5433')} "
                       f"dbname={os.environ['FRED_DB_NAME']} user=fred_worker", autocommit=True)
while True:
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{time.time()}\\n")
    if mode != "silent":            # une version qui ne bat plus son cœur
        conn.execute("""INSERT INTO worker_heartbeats (worker_id, pid, release, state, ts)
                        VALUES (%s, %s, %s, 'running', now()) ON CONFLICT (worker_id) DO UPDATE
                        SET ts = now(), release = EXCLUDED.release""",
                     (f"fake-{os.getpid()}", os.getpid(), os.environ.get("FRED_RELEASE")))
    time.sleep(0.15)                # aucune vérification de pause : version « rebelle » (SV-01)
#MARK
'''


@pytest.fixture
def fake_repo(tmp_path):
    repo = tmp_path / "fake-fred"
    files = {
        "src/fred/__init__.py": "",
        "src/fred/__main__.py": FAKE_MAIN,
        "src/fred/calc.py": "def add(a, b):\n    return a + b\n",
        "prompts/directive.md": "# directive\n",
        "migrations/001_init.sql": "CREATE TABLE IF NOT EXISTS demo (id int);\n",
        "tests/test_calc.py": "from fred.calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n",
        "pytest.ini": "[pytest]\ntestpaths = tests\n",
        "config/fred.toml": "[database]\nname = 'x'\n",
    }
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text), encoding="utf-8")
    return repo


def submit(conn, s: Settings, base: str, changed: dict[str, str | None], tainted: bool = False,
           task_id: Any = None, lie_candidate: bool = False) -> uuid.UUID:
    """Ce que font les outils de Fred (propose_change, propose_patch, submit) : lignes dans son schéma."""
    files = dict(releases.load(s, base))
    for rel, text in changed.items():
        if text is None:
            files.pop(rel, None)
        else:
            files[rel] = text.encode("utf-8")
    pid = conn.execute(
        """INSERT INTO change_proposals (task_id, component, hypothesis, success_metric, max_cost_eur_micros,
                                         rollback_condition, tainted, status)
           VALUES (%s, 'calc', 'hypothèse de test', 'tests', 100000, 'régression', %s, 'submitted') RETURNING id""",
        (task_id, tainted)).fetchone()["id"]
    dh = hashlib.sha256(json.dumps(changed, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    conn.execute("""INSERT INTO change_artifacts (proposal_id, base_commit, candidate_commit, diff_hash, manifest, files)
                    VALUES (%s, %s, %s, %s, '[]', %s)""",
                 (pid, base, "0" * 64 if lie_candidate else releases.tree_hash_of(files), dh, sdb.jsonb(changed)))
    return pid
