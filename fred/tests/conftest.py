"""Fixtures : une base neuve par test, clonée d'un modèle installé une fois par session.

Prérequis : le serveur local tourne (`python -m fred db start`)."""

from __future__ import annotations

import os
import uuid
from typing import Any

import psycopg
import pytest

from fred import bootstrap
from fred.core.worker import Runtime, Worker
from fred.db import connect
from fred.inference.fake import FakeLLM
from fred.sandbox.runner import ScriptedRunner
from fred.settings import load_config
from fred.tools.web import SimulatedWeb

TEST_DB = os.environ.get("FRED_TEST_DB", "fred_test")   # le superviseur évalue dans sa propre base


@pytest.fixture(scope="session")
def base_cfg():
    cfg = load_config()
    try:
        bootstrap.ensure_roles(cfg)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL local indisponible : lancer `python -m fred db start`")
    bootstrap.drop_database(cfg, TEST_DB)
    bootstrap.create_database(cfg, TEST_DB)
    bootstrap.apply_schema(cfg, TEST_DB)
    cfg = cfg.with_overrides({"database": {"name": TEST_DB}})
    with connect(cfg.db.admin_dsn) as conn:
        tables = [r["tablename"] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'fred_meta'").fetchall()]
    yield cfg, tables
    bootstrap.drop_database(cfg, TEST_DB)


@pytest.fixture
def cfg(base_cfg, tmp_path):
    """Base vidée puis réinitialisée avant chaque test (bien plus rapide qu'une base par test) ;
    espace de travail et canal simulé dans un dossier temporaire propre au test."""
    cfg, tables = base_cfg
    with connect(cfg.db.admin_dsn) as conn:
        conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE")
    bootstrap.seed(cfg, TEST_DB)
    yield cfg.with_overrides({"workspace": {"dir": str(tmp_path / "workspace")},
                              "skills": {"parallel": 6},
                              "channels": {"outgoing_dir": str(tmp_path / "outgoing")},
                              "sandbox": {"work_dir": str(tmp_path / "sandbox")}})


@pytest.fixture
def admin(cfg):
    conn = connect(cfg.db.admin_dsn)
    yield conn
    conn.close()


@pytest.fixture
def worker_conn(cfg):
    conn = connect(cfg.db.worker_dsn)
    yield conn
    conn.close()


@pytest.fixture
def make_rt(cfg):
    """Fabrique de Runtime (rôle fred_worker) avec un LLM simulé ; options de configuration par test."""
    created: list[Runtime] = []

    def factory(script: list | None = None, overrides: dict[str, Any] | None = None, llm: Any = None,
                delay_s: float = 0.0, worker_id: str | None = None, channel: Any = None,
                sandbox: Any = None, web: Any = None, fallback: dict[str, Any] | None = None) -> Runtime:
        c = cfg.with_overrides(overrides) if overrides else cfg
        llm = llm or FakeLLM(script, model=c.model(), delay_s=delay_s)
        rt = Runtime.create(c, llm, worker_id=worker_id, channel=channel,
                            sandbox=sandbox if sandbox is not None else ScriptedRunner(),
                            web=web if web is not None else SimulatedWeb(), fallback=fallback)
        created.append(rt)
        return rt

    yield factory
    for rt in created:
        rt.close()


# ---------------------------------------------------------------------------
# Aides
# ---------------------------------------------------------------------------

def make_goal(conn: psycopg.Connection, title: str = "Objectif de test", domain: str = "project") -> uuid.UUID:
    return conn.execute(
        """INSERT INTO goals (kind, goal_domain, status, title, rationale, success_criteria, stop_criteria, dedup_key)
           VALUES ('goal', %s, 'active', %s, 'test', 'réussite', 'arrêt', %s) RETURNING id""",
        (domain, title, f"test:{uuid.uuid4().hex}")).fetchone()["id"]


def make_step(conn: psycopg.Connection, title: str = "Tâche de test", priority: int = 80,
              acceptance: str | None = None, goal_id: uuid.UUID | None = None) -> uuid.UUID:
    goal_id = goal_id or make_goal(conn)
    from fred.db import jsonb
    return conn.execute(
        """INSERT INTO tasks (goal_id, kind, title, profile, state, priority, payload)
           VALUES (%s, 'step', %s, 'development', 'ready', %s, %s) RETURNING id""",
        (goal_id, title, priority, jsonb({"instructions": "test", "acceptance_artifact": acceptance}))
    ).fetchone()["id"]


def one(conn: psycopg.Connection, sql: str, params: tuple = ()) -> Any:
    row = conn.execute(sql, params).fetchone()
    return None if row is None else next(iter(row.values()))


def step(rt: Runtime) -> str:
    return Worker(rt).step()


def local_python_runner() -> Any:
    """Exécuteur de test qui lance vraiment Python (celui du venv) dans l'espace de travail, hors conteneur :
    le démonstrateur exécute ses propres tests sur 127.0.0.1, sans podman. Les garanties d'isolement sont
    vérifiées à part, avec la vraie sandbox (test_sandbox.py)."""
    import subprocess
    import sys
    import time

    from fred.sandbox.runner import SandboxResult, ScriptedRunner

    def handler(argv: list[str], workspace: Any, cwd: str) -> SandboxResult:
        if argv and argv[0] in ("python", "python3"):
            argv = [sys.executable, *argv[1:]]
        t0 = time.monotonic()
        try:
            p = subprocess.run(argv, cwd=str(workspace / cwd), capture_output=True, text=True, timeout=60,
                               env={"PATH": "", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
                                    "PYTHONDONTWRITEBYTECODE": "1"})     # comme la vraie sandbox (entry.py)
        except subprocess.TimeoutExpired:
            return SandboxResult(None, True, int((time.monotonic() - t0) * 1000))
        return SandboxResult(p.returncode, False, int((time.monotonic() - t0) * 1000), p.stdout, p.stderr)

    runner = ScriptedRunner(handler)
    runner.name = "local-test"
    return runner
