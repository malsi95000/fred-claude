"""Sandbox (phase 3, §7.5) : outil sandbox_run avec un exécuteur simulé, puis la vraie sandbox podman.

Les tests marqués `real_sandbox` lancent des conteneurs dans la distribution WSL Fred-Lab ; ils sont
ignorés si elle n'est pas joignable ou si l'image épinglée manque.
"""

from __future__ import annotations

import pytest

from fred.inference.fake import call, respond
from fred.sandbox.runner import PodmanWslRunner, SandboxResult, ScriptedRunner

from conftest import make_step, one, step


def run_call(argv, check=None, cwd=".", timeout=None):
    args = {"argv": argv, "cwd": cwd, "reason": "test", "expected_result": "code 0"}
    if check:
        args["check"] = check
    if timeout:
        args["timeout_seconds"] = timeout
    return call("sandbox_run", **args)


def test_run_is_recorded_with_output_and_files(make_rt, admin, cfg):
    def handler(argv, ws, cwd):
        (ws / "produit.txt").write_text("x", encoding="utf-8")
        return SandboxResult(0, False, 12, stdout="bonjour\n", stderr="")

    runner = ScriptedRunner(handler)
    rt = make_rt([respond(run_call(["python", "-c", "print('bonjour')"], check="smoke")),
                  respond(call("finish_cycle", summary="fin"))], sandbox=runner)
    make_step(rt.conn)
    step(rt)
    run = admin.execute("SELECT * FROM sandbox_runs").fetchone()
    assert run["status"] == "passed" and run["exit_code"] == 0 and run["stdout"] == "bonjour\n"
    assert run["argv"] == ["python", "-c", "print('bonjour')"] and run["image"] == runner.image
    assert run["files"] == [{"path": "produit.txt", "change": "created", "bytes": 1,
                             "sha256": run["files"][0]["sha256"]}]
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'sandbox_run'") == 1
    assert runner.calls == [["python", "-c", "print('bonjour')"]]


def test_failed_then_passed_check_is_progress_evidence(make_rt, admin):
    outcomes = iter([SandboxResult(1, False, 5, stderr="AssertionError"), SandboxResult(0, False, 5, stdout="OK")])
    runner = ScriptedRunner(lambda argv, ws, cwd: next(outcomes))
    rt = make_rt([respond(run_call(["python", "-m", "unittest"], check="tests")),
                  respond(call("write_file", path="correctif.py", content="x = 1\n")),
                  respond(run_call(["python", "-m", "unittest"], check="tests")),
                  respond(call("finish_cycle", summary="fin"))], sandbox=runner)
    make_step(rt.conn)
    step(rt)
    assert [r["status"] for r in admin.execute("SELECT status FROM sandbox_runs ORDER BY created_at")] == \
        ["failed", "passed"]
    assert one(admin, "SELECT count(*) FROM progress_evidence WHERE kind = 'check_passed'") == 1


def test_passing_from_the_start_is_not_evidence(make_rt, admin):
    """Un contrôle qui réussit d'emblée ne prouve rien (il pourrait ne rien tester)."""
    rt = make_rt([respond(run_call(["python", "-m", "unittest"], check="tests")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT count(*) FROM progress_evidence WHERE kind = 'check_passed'") == 0


def test_sandbox_down_alerts_and_fails_cleanly(make_rt, admin):
    rt = make_rt([respond(run_call(["python", "-V"])), respond(call("finish_cycle", summary="fin"))],
                 sandbox=ScriptedRunner(up=False))
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'sandbox_run'") == "failed"
    assert one(admin, "SELECT count(*) FROM sandbox_runs") == 0
    assert one(admin, "SELECT count(*) FROM outbox WHERE body LIKE 'Sandbox indisponible%%'") == 1
    assert one(admin, "SELECT payload->>'source' FROM events WHERE kind = 'continuity_signal'") == "sandbox"


def test_cwd_outside_workspace_is_refused(make_rt, admin):
    runner = ScriptedRunner()
    rt = make_rt([respond(run_call(["python", "-V"], cwd="../..")), respond(call("finish_cycle", summary="fin"))],
                 sandbox=runner)
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'sandbox_run'") == "failed"
    assert runner.calls == []


def test_daily_quota(make_rt, admin):
    rt = make_rt([respond(run_call(["python", "-V"])), respond(run_call(["python", "-V"])),
                  respond(call("finish_cycle", summary="fin"))], overrides={"sandbox": {"per_day": 1}})
    make_step(rt.conn)
    step(rt)
    assert [r["state"] for r in admin.execute(
        "SELECT state FROM tool_executions WHERE tool = 'sandbox_run' ORDER BY created_at")] == ["succeeded", "failed"]


def test_sandbox_exec_needs_its_effect_grant(make_rt, admin):
    rt = make_rt([respond(run_call(["python", "-V"])), respond(call("finish_cycle", summary="fin"))])
    admin.execute("UPDATE permission_grants SET revoked_at = now(), revoke_reason = 'test' "
                  "WHERE capability = 'effect:sandbox_exec'")
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'sandbox_run'") == "denied"


def test_complete_task_needs_the_acceptance_check_to_pass(make_rt, admin):
    from fred.db import jsonb
    outcomes = iter([SandboxResult(1, False, 5, stderr="FAILED")])
    rt = make_rt([respond(run_call(["python", "-m", "unittest"], check="tests")),
                  respond(call("complete_task", summary="Tout passe !")),
                  respond(call("finish_cycle", summary="fin"))],
                 sandbox=ScriptedRunner(lambda argv, ws, cwd: next(outcomes)))
    task = make_step(rt.conn)
    admin.execute("UPDATE tasks SET payload = payload || %s WHERE id = %s",
                  (jsonb({"acceptance_check": "tests"}), task))
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'complete_task'") == "failed"
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"


# ---------------------------------------------------------------------------
# Vraie sandbox (podman sans root dans WSL)
# ---------------------------------------------------------------------------

@pytest.fixture
def real(cfg, tmp_path):
    runner = PodmanWslRunner(cfg)
    up, why = runner.available()
    if not up:
        pytest.skip(f"sandbox réelle indisponible : {why}")
    ws = tmp_path / "ws"
    ws.mkdir()
    return runner, ws


def py(runner_ws, code, timeout=30, cwd="."):
    runner, ws = runner_ws
    return runner.run(["python", "-c", code], ws, cwd, timeout)


@pytest.mark.real_sandbox
def test_real_argv_is_literal_and_network_is_cut(real):
    tricky = "'; rm -rf / $(echo pwned) `id` && echo"
    res = real[0].run(["python", "-c", "import sys; print(sys.argv[1])", tricky], real[1], ".", 30)
    assert res.exit_code == 0 and res.stdout.strip() == tricky
    net = py(real, "import socket\ntry:\n socket.create_connection(('1.1.1.1', 53), timeout=3)\n print('RESEAU')\n"
                   "except OSError as e:\n print('coupe', e)")
    assert "coupe" in net.stdout and "RESEAU" not in net.stdout


@pytest.mark.real_sandbox
def test_real_filesystem_is_read_only_outside_work(real):
    res = py(real, "open('/work/sortie.txt', 'w').write('ok')\n"
                   "try:\n open('/etc/fred', 'w')\n print('ECRIT')\nexcept OSError:\n print('lecture seule')")
    assert res.exit_code == 0 and "lecture seule" in res.stdout and "ECRIT" not in res.stdout
    assert (real[1] / "sortie.txt").read_text() == "ok"
    who = py(real, "import os; print(os.getuid())")
    assert who.stdout.strip() != "0"


@pytest.mark.real_sandbox
def test_real_memory_and_time_are_bounded(real):
    mem = py(real, "x = bytearray(2 * 1024 ** 3)\nprint('ALLOUE')")
    assert mem.exit_code != 0 and "ALLOUE" not in mem.stdout
    slow = py(real, "import time; time.sleep(60)", timeout=3)
    assert slow.timed_out and slow.duration_ms < 30_000


@pytest.mark.real_sandbox
def test_real_environment_is_clean(real, monkeypatch):
    monkeypatch.setenv("FRED_SECRET_TEST", "ne-doit-pas-passer")
    res = py(real, "import os; print(sorted(os.environ))")
    assert "FRED_SECRET_TEST" not in res.stdout and "PG" not in res.stdout
