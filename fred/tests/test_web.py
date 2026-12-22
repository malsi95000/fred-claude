"""Interface web du propriétaire : sécurité (jeton, hôte, en-têtes), décisions via l'API, worker piloté."""

from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from fred.inference.fake import call, respond
from fred.web.server import make_server

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))


class Client:
    def __init__(self, port: int, token: str):
        self.port, self.token = port, token

    def request(self, method: str, path: str, body: dict | None = None, *, token: str | None = "default",
                host: str | None = None, ctype: str = "application/json") -> tuple[int, dict, object]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if token is not None:
            headers["X-Fred-Token"] = self.token if token == "default" else token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = ctype
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw.decode("utf-8", errors="replace")
        return res.status, {k.lower(): v for k, v in res.getheaders()}, payload

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def post(self, path: str, body: dict | None = None, **kw):
        return self.request("POST", path, body if body is not None else {}, **kw)


@pytest.fixture
def web(cfg):
    server, control, token = make_server(cfg, 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    client = Client(server.server_address[1], token)
    client.control = control
    yield client
    control.stop(wait=60)
    server.shutdown()
    server.server_close()


def test_page_carries_token_and_strict_headers(web):
    status, headers, page = web.get("/", token=None)
    assert status == 200 and web.token in page
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "unsafe-inline" not in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    status, _, js = web.get("/static/app.js", token=None)
    assert status == 200 and "textContent" in js and "innerHTML" not in js     # texte de Fred jamais interprété
    assert web.get("/static/../server.py", token=None)[0] == 404


def test_api_requires_token(web):
    assert web.get("/api/overview", token=None)[0] == 403
    assert web.get("/api/overview", token="faux")[0] == 403
    status, _, data = web.get("/api/overview")
    assert status == 200 and data["mode"]["mode"] == "running" and "counters" in data


def test_foreign_host_refused_against_dns_rebinding(web):
    assert web.get("/", token=None, host=f"attaquant.example:{web.port}")[0] == 421
    assert web.get("/api/overview", host="attaquant.example")[0] == 421


def test_posts_need_token_and_json(web, admin):
    assert web.post("/api/pause", {"reason": "x"}, token=None)[0] == 403
    assert web.post("/api/pause", {"reason": "x"}, ctype="application/x-www-form-urlencoded")[0] == 415
    assert one(admin, "SELECT mode FROM runtime_control") == "running"
    status, _, _ = web.post("/api/pause", {"reason": "essai"})
    assert status == 200 and one(admin, "SELECT mode FROM runtime_control") == "paused"
    assert web.post("/api/resume")[0] == 200
    assert one(admin, "SELECT mode FROM runtime_control") == "running"


def test_approval_decided_through_web_once(web, make_rt, admin):
    rt = make_rt([respond(call("send_message", to="relecteur@exemple.org", subject="Relecture", body="Merci.")),
                  FINISH])
    make_step(rt.conn)
    step(rt)
    status, _, data = web.get("/api/approvals")
    pending = data["pending"]
    assert status == 200 and len(pending) == 1
    assert pending[0]["arguments"] == {"to": "relecteur@exemple.org", "subject": "Relecture", "body": "Merci."}
    assert pending[0]["hash_ok"] is True
    rid = pending[0]["id"]
    assert web.post(f"/api/approvals/{rid}/approve", {"comment": "ok"})[0] == 200
    status, _, err = web.post(f"/api/approvals/{rid}/refuse", {})
    assert status == 400 and "déjà été décidée" in err["error"]
    assert one(admin, "SELECT decision FROM approval_decisions") == "approved"
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'owner_approval_decision'") == 1


def test_invalid_owner_requests_are_explained(web):
    status, _, err = web.post("/api/permissions/grant", {"capability": "tout", "evidence": "x"})
    assert status == 400 and "effect:nom" in err["error"]
    status, _, err = web.post("/api/unknown/abcdef12/resolve", {"outcome": "succeeded", "note": "vu"})
    assert status == 400 and "Aucun élément" in err["error"]
    status, _, err = web.get("/api/files/content?path=../../secret.txt")
    assert status == 400
    assert web.get("/api/inconnu")[0] == 404


def test_grant_and_revoke_from_web(web, admin):
    status, _, data = web.post("/api/permissions/grant", {"capability": "tool:web_search", "evidence": "essai"})
    assert status == 200
    gid = data["grant_id"]
    assert web.post(f"/api/grants/{gid}/revoke", {"reason": ""})[0] == 400          # raison obligatoire
    assert web.post(f"/api/grants/{gid}/revoke", {"reason": "fin de l'essai"})[0] == 200
    assert one(admin, "SELECT revoked_at IS NOT NULL FROM permission_grants WHERE id = %s", (gid,))


def test_worker_runs_until_idle_from_web_and_every_view_answers(web, admin):
    assert web.post("/api/worker/start", {"mode": "until_idle"})[0] == 200
    assert web.post("/api/worker/start", {"mode": "until_idle"})[0] in (200, 400)   # déjà lancé : refusé
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        status = web.get("/api/worker")[2]
        if not status["running"]:
            break
        time.sleep(0.3)
    assert not status["running"] and status["error"] is None and status["cycles"] >= 3
    assert one(admin, "SELECT state FROM tasks WHERE kind = 'first_start'") == "succeeded"
    task = one(admin, "SELECT id FROM tasks WHERE title = 'Rédiger la note de cadrage'")
    for path in ("/api/overview", "/api/approvals", "/api/unknown", "/api/permissions", "/api/goals", "/api/tasks",
                 f"/api/tasks/{task}", "/api/memory", "/api/memory?q=note&profile=reflection", "/api/experiences",
                 "/api/outbox?all=1", "/api/journal?tail=20", "/api/health", "/api/files",
                 "/api/files/content?path=notes/note-de-cadrage.md", "/api/learning", "/api/delegation", "/api/causes", "/api/skills"):
        status, _, data = web.get(path)
        assert status == 200, (path, data)
    assert web.get("/api/overview")[2]["counters"]["approvals"] == 1
    assert "Note de cadrage" in web.get("/api/files/content?path=notes/note-de-cadrage.md")[2]["content"]


def test_learning_page_reads_without_supervisor_schema(web, admin):
    """Phase 4 : lecture seule ; sans schéma du superviseur, la partie « établi par le superviseur » est vide."""
    admin.execute("""INSERT INTO memory_records (kind, status, provenance, content, source_refs, importance, confidence)
                     VALUES ('procedure', 'candidate', 'fred', 'Toujours relire le fichier produit', '{}', 50, 0.5)""")
    status, _, data = web.get("/api/learning")
    assert status == 200 and data["supervisor"] is None
    proc = [p for p in data["procedures"] if p["content"].startswith("Toujours relire")]
    assert proc and proc[0]["successes"] == 0 and proc[0]["eligible"] is False


def test_port_is_exclusive(cfg, web):
    """Un autre programme ne peut pas écouter le même port (SO_REUSEADDR sous Windows)."""
    with pytest.raises(OSError):
        make_server(cfg, web.port)


def test_autonomy_page_reads_and_owner_actions(web, admin, monkeypatch):
    """Phase 3 : objectifs du propriétaire, adresses, factures ; lecture des exécutions, lectures, propositions."""
    from fred.sandbox.runner import DisabledRunner
    monkeypatch.setattr("fred.web.server.sandboxes.from_config", lambda cfg: DisabledRunner("désactivée pour le test"))
    status, _, data = web.get("/api/autonomy")
    assert status == 200, data
    assert data["sandbox"]["available"] is False and data["proposals"] == [] and data["invoices"] == []
    status, _, res = web.post("/api/goals/add", {"title": "Calculatrice testée", "check": "tests-calc",
                                                 "priority": "80"})
    assert status == 200, res
    goal = web.get("/api/autonomy")[2]["goals"][0]
    assert goal["title"] == "Calculatrice testée" and goal["criteria"] == [{"type": "check_passed", "check": "tests-calc"}]
    assert goal["open_tasks"] == 1 and goal["evidence"] == []
    assert web.post("/api/goals/add", {"title": "Calculatrice testée"})[0] == 400                 # doublon
    assert web.post("/api/goals/add", {"title": "Autre", "priority": "beaucoup"})[0] == 400
    assert web.post(f"/api/goals/{goal['id']}/stop", {"reason": ""})[0] == 400                    # raison exigée
    assert web.post(f"/api/goals/{goal['id']}/stop", {"reason": "essai terminé"})[0] == 200
    assert one(admin, "SELECT status FROM goals WHERE id = %s", (goal["id"],)) == "abandoned"
    status, _, res = web.post("/api/urls/add", {"url": "HTTPS://Example.org/doc#partie", "note": "doc"})
    assert status == 200 and res["url"] == "https://example.org/doc"
    assert web.post("/api/urls/add", {"url": "file:///etc/passwd"})[0] == 400
    assert web.post("/api/urls/add", {"url": "https://example.org/sans-note"})[0] == 200          # note facultative
    assert web.post("/api/urls/remove", {"url": "https://example.org/sans-note"})[0] == 200
    assert [u["url"] for u in web.get("/api/autonomy")[2]["web"]["urls"]] == ["https://example.org/doc"]
    assert web.post("/api/urls/remove", {"url": "https://example.org/doc"})[0] == 200
    invoice = {"provider": "simulé", "start": "2026-11-01", "end": "2026-11-30", "amount": "3,50",
               "reference": "F-1", "evidence": "portail du fournisseur"}
    assert web.post("/api/invoices/add", {**invoice, "evidence": ""})[0] == 400                  # justificatif exigé
    assert web.post("/api/invoices/add", {**invoice, "amount": "trois"})[0] == 400
    assert web.post("/api/invoices/add", invoice)[0] == 200
    rows = web.get("/api/autonomy")[2]["invoices"]
    assert len(rows) == 1 and rows[0]["invoiced_micros"] == 3_500_000 and rows[0]["flagged"] is True
