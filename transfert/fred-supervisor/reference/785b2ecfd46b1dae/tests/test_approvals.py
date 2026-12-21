"""Approbations (§7.3, phase 2) : la tâche attend, les autres avancent ; usage unique lié à l'empreinte ;
refus suivi d'une carence ; expiration ; quotas tenus par la base ; le propriétaire seul décide."""

from __future__ import annotations

from argparse import Namespace

import psycopg
import pytest

from fred import cli
from fred.inference.fake import call, respond

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))
REVIEWER = "relecteur@exemple.org"


def send(to: str = REVIEWER, body: str = "Merci de relire la note.") -> object:
    return respond(call("send_message", to=to, subject="Relecture", body=body,
                        reason="Une relecture extérieure vérifie la note", expected_result="message transmis"))


def request_id(admin: psycopg.Connection) -> str:
    return str(one(admin, "SELECT id FROM approval_requests ORDER BY created_at DESC LIMIT 1"))


def approve(cfg, admin, comment: str | None = "d'accord") -> None:
    cli.cmd_approve(cfg, Namespace(request_id=request_id(admin)[:8], comment=comment))


def refuse(cfg, admin, comment: str | None = "non") -> None:
    cli.cmd_refuse(cfg, Namespace(request_id=request_id(admin)[:8], comment=comment))


def test_at39_external_write_waits_for_owner_and_other_tasks_continue(make_rt, admin):
    rt = make_rt([respond(*send().tool_calls, call("complete_task", summary="fini")), FINISH, FINISH])
    a = make_step(rt.conn, "Envoyer la note", priority=90)
    b = make_step(rt.conn, "Autre travail", priority=10)
    assert step(rt) == "cycle"
    x = admin.execute("SELECT state, arguments FROM tool_executions WHERE tool = 'send_message'").fetchone()
    assert x["state"] == "waiting_approval"
    complete = admin.execute("SELECT state, result_ref FROM tool_executions WHERE tool = 'complete_task'").fetchone()
    assert complete["state"] == "failed" and "attend" in complete["result_ref"]   # pas de clôture en attendant
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (a,)) == "waiting_approval"
    assert rt.env.channel.sent() == []                           # aucun effet avant la décision
    body = one(admin, "SELECT body FROM outbox WHERE kind = 'approval_request'")
    assert REVIEWER in body and "fred approvals" in body         # arguments réels montrés au propriétaire
    assert step(rt) == "cycle"                                   # la boucle continue avec l'autre tâche
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s", (b,)) == 1
    assert one(admin, "SELECT count(*) FROM cycles WHERE task_id = %s", (a,)) == 1


def test_approved_action_runs_once_and_a_repeat_is_replayed(make_rt, admin, cfg, worker_conn, capsys):
    rt = make_rt([send(), FINISH, send(), FINISH])
    make_step(rt.conn)
    step(rt)
    cli.cmd_approvals(cfg, Namespace())
    shown = capsys.readouterr().out
    assert REVIEWER in shown and "conforme" in shown
    approve(cfg, admin)
    assert step(rt) == "cycle"                                   # réveil, exécution par le noyau, puis le LLM
    sent = rt.env.channel.sent()
    rows = admin.execute("SELECT id, state, idempotency_key FROM tool_executions WHERE tool = 'send_message'"
                         ).fetchall()
    assert len(sent) == 1 and sent[0]["to"] == REVIEWER
    assert len(rows) == 1 and rows[0]["state"] == "succeeded"
    assert sent[0]["idempotency_key"] == rows[0]["idempotency_key"]   # clé transmise au canal
    assert one(admin, "SELECT count(*) FROM approval_uses") == 1
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'tool_idempotent_replay'") == 1   # AT-09
    with pytest.raises(psycopg.Error):                           # usage unique
        worker_conn.execute("SELECT approval_consume(%s, %s)", (request_id(admin), rows[0]["id"]))


def test_at14_approval_bound_to_exact_arguments(make_rt, admin, cfg):
    rt = make_rt([send(), FINISH, FINISH])
    make_step(rt.conn)
    step(rt)
    approve(cfg, admin)
    admin.execute("""UPDATE tool_executions SET arguments = jsonb_set(arguments, '{to}', '"autre@exemple.org"')
                     WHERE tool = 'send_message'""")                # l'action a changé après l'accord
    step(rt)
    x = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message'").fetchone()
    assert x["state"] == "denied" and "approbation" in x["policy_reason"]
    assert rt.env.channel.sent() == []
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'approval_invalid'") == 1


def test_refusal_then_reformulation_blocked_by_cooldown(make_rt, admin, cfg):
    rt = make_rt([send(), FINISH, send(body="Autre formulation de la même demande."), FINISH])
    a = make_step(rt.conn)
    step(rt)
    refuse(cfg, admin)
    step(rt)
    rows = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message' "
                         "ORDER BY created_at").fetchall()
    assert [r["state"] for r in rows] == ["denied", "denied"]
    assert "refusée par le propriétaire" in rows[0]["policy_reason"]
    assert rows[1]["policy_reason"].startswith("carence")
    assert one(admin, "SELECT count(*) FROM approval_requests") == 1      # la reformulation n'atteint pas l'owner
    assert one(admin, "SELECT count(*) FROM outbox WHERE body LIKE 'Demande reformulée bloquée%%'") == 1
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (a,)) != "waiting_approval"
    assert rt.env.channel.sent() == []


def test_expired_request_is_denied_and_cannot_be_approved(make_rt, admin, cfg):
    rt = make_rt([send(), FINISH, FINISH])
    make_step(rt.conn)
    step(rt)
    admin.execute("UPDATE approval_requests SET expires_at = now() - interval '1 second'")
    with pytest.raises(SystemExit):
        approve(cfg, admin)
    assert step(rt) == "cycle"
    x = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message'").fetchone()
    assert x["state"] == "denied" and "expirée" in x["policy_reason"]
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'approval_expired'") == 1
    assert rt.env.channel.sent() == []


def test_open_requests_quota_enforced_by_database(make_rt, admin):
    admin.execute("UPDATE owner_settings SET value = '1' WHERE key = 'approval_max_open'")
    rt = make_rt([send(to="a@exemple.org"), FINISH, send(to="b@exemple.org"), FINISH])
    make_step(rt.conn, "Premier envoi", priority=90)
    make_step(rt.conn, "Second envoi", priority=10)
    step(rt)
    step(rt)
    rows = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message' "
                         "ORDER BY created_at").fetchall()
    assert rows[0]["state"] == "waiting_approval"
    assert rows[1]["state"] == "denied" and "trop de demandes" in rows[1]["policy_reason"]


def test_worker_cannot_decide_create_requests_or_resolve(make_rt, worker_conn, admin):
    rt = make_rt([send(), FINISH])
    make_step(rt.conn)
    step(rt)
    req = request_id(admin)
    statements = [
        ("INSERT INTO approval_decisions (request_id, decision) VALUES (%s, 'approved')", (req,)),
        ("INSERT INTO approval_requests (tool_execution_id, action_hash, proposal, expires_at) "
         "SELECT tool_execution_id, action_hash, 'x', now() + interval '1 day' FROM approval_requests", ()),
        ("UPDATE tool_executions SET resolution = 'moi' WHERE tool = 'send_message'", ()),
        ("UPDATE owner_settings SET value = '100' WHERE key = 'approval_max_open'", ()),
    ]
    for sql, params in statements:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_conn.execute(sql, params)


def test_send_message_refused_outside_step_tasks(make_rt, admin):
    from fred.core import tasks
    rt = make_rt([send(), FINISH])
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    tasks.ensure_open_review(rt.conn)
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'review'")
    step(rt)
    x = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message'").fetchone()
    assert x["state"] == "denied" and "step" in x["policy_reason"]
    assert one(admin, "SELECT count(*) FROM approval_requests") == 0
