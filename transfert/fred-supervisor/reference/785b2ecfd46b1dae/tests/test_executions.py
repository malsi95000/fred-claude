"""Exécutions idempotentes et issue inconnue (§6.5) ; budget d'une action payante (AT-07)."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

import pytest

from fred import cli
from fred.core.worker import Worker
from fred.inference.fake import call, respond
from fred.tools.channel import SimulatedChannel

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))
SEND = dict(to="relecteur@exemple.org", subject="Relecture", body="Merci de relire.")


def send() -> object:
    return respond(call("send_message", **SEND))


class Crash(BaseException):
    """Arrêt brutal du processus au milieu de l'effet (ni Exception, ni rattrapé par le noyau)."""


class CrashingChannel(SimulatedChannel):
    def send(self, *args, **kwargs):
        raise Crash("coupure de courant")


class TimeoutChannel(SimulatedChannel):
    def send(self, *args, **kwargs):
        raise TimeoutError("le serveur n'a pas répondu")


def approve_last(cfg, admin) -> None:
    req = one(admin, "SELECT id FROM approval_requests ORDER BY created_at DESC LIMIT 1")
    cli.cmd_approve(cfg, Namespace(request_id=str(req)[:8], comment=None))


def test_at03_crash_during_effect_gives_unknown_never_repeated(make_rt, admin, cfg, tmp_path):
    outgoing = Path(cfg.section("channels")["outgoing_dir"])
    paid = {"channels": {"message_cost_eur": 0.01}}
    rt = make_rt([send(), FINISH], channel=CrashingChannel(outgoing), overrides=paid)
    task = make_step(rt.conn)
    step(rt)
    approve_last(cfg, admin)
    with pytest.raises(Crash):
        step(rt)                                                  # le processus « meurt » pendant l'envoi
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'send_message'") == "running"
    admin.execute("UPDATE tasks SET lease_until = now() - interval '1 second' WHERE id = %s", (task,))
    rt2 = make_rt([send(), FINISH], overrides=paid)               # redémarrage ; le LLM redemande l'envoi
    Worker(rt2).step()
    x = admin.execute("SELECT id, state FROM tool_executions WHERE tool = 'send_message' ORDER BY created_at"
                      ).fetchall()
    assert [r["state"] for r in x] == ["unknown"]                 # aucune seconde exécution
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'tool_idempotent_replay'") == 1
    assert one(admin, "SELECT count(*) FROM outbox WHERE kind = 'blocker'") >= 1
    assert rt2.env.channel.sent() == []                           # jamais de répétition automatique
    entries = [r["entry_type"] for r in admin.execute(
        "SELECT entry_type FROM spend_ledger WHERE category = 'messaging' ORDER BY created_at").fetchall()]
    assert entries == ["reserve", "commit"]                       # dépense engagée au réservé, par prudence
    cli.cmd_resolve(cfg, Namespace(execution_id=str(x[0]["id"])[:8], outcome="succeeded",
                                   note="le relecteur confirme la réception"))
    row = admin.execute("SELECT state, resolution FROM tool_executions WHERE id = %s", (x[0]["id"],)).fetchone()
    assert row["state"] == "succeeded" and "propriétaire" in row["resolution"]
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'owner_resolved_unknown'") == 1


def test_timeout_on_external_effect_gives_unknown(make_rt, admin, cfg):
    outgoing = Path(cfg.section("channels")["outgoing_dir"])
    rt = make_rt([send(), FINISH, FINISH], channel=TimeoutChannel(outgoing))
    make_step(rt.conn)
    step(rt)
    approve_last(cfg, admin)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'send_message'") == "unknown"
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'execution_unknown'") == 1
    assert "fred resolve" in one(admin, "SELECT body FROM outbox WHERE kind = 'blocker' LIMIT 1")


def test_at07_paid_action_over_budget_refused_before_bothering_owner(make_rt, admin):
    rt = make_rt([send(), FINISH], overrides={"channels": {"message_cost_eur": 0.10}})   # > 0,05 par opération
    make_step(rt.conn)
    step(rt)
    x = admin.execute("SELECT state, policy_reason FROM tool_executions WHERE tool = 'send_message'").fetchone()
    assert x["state"] == "denied" and "budget" in x["policy_reason"]
    assert one(admin, "SELECT count(*) FROM approval_requests") == 0
    assert one(admin, "SELECT count(*) FROM spend_ledger WHERE category = 'messaging'") == 0


def test_paid_action_within_budget_is_reserved_then_committed(make_rt, admin, cfg):
    over = {"channels": {"message_cost_eur": 0.01}}
    rt = make_rt([send(), FINISH, FINISH], overrides=over)
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT count(*) FROM spend_ledger WHERE category = 'messaging'") == 0   # simple vérif.
    approve_last(cfg, admin)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'send_message'") == "succeeded"
    entries = [r["entry_type"] for r in admin.execute(
        "SELECT entry_type FROM spend_ledger WHERE category = 'messaging' ORDER BY created_at").fetchall()]
    assert entries == ["reserve", "commit"]
    assert one(admin, "SELECT amount_eur_micros FROM spend_ledger WHERE category = 'messaging' "
                      "AND entry_type = 'commit'") == 10_000
