"""Interface web locale du propriétaire (`fred web`) : bibliothèque standard seulement, aucun paquet à installer.

Sécurité (l'interface peut approuver des actions et accorder des permissions) :
- écoute sur 127.0.0.1 uniquement ; en-tête Host vérifié (pas de « DNS rebinding ») ;
- jeton aléatoire tiré au démarrage, glissé dans la page et exigé sur chaque appel /api (en-tête
  X-Fred-Token) : une autre page ouverte dans le navigateur ne peut ni lire l'API ni déclencher une action ;
- page non intégrable dans un cadre, aucun script en ligne (CSP stricte) ; tout texte venant de Fred est
  affiché comme texte, jamais interprété comme HTML (côté page).
Les règles elles-mêmes restent dans la base et dans `fred.owner`, communs avec la CLI.
"""

from __future__ import annotations

import json
import re
import secrets
import socket
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import psycopg

from .. import owner
from ..core import health
from ..db import connect, dumps
from ..memory import recall as memory_recall
from ..sandbox import runner as sandboxes
from ..settings import Config
from ..tools import channel as channels
from ..tools import files as workspace

STATIC = Path(__file__).with_name("static")
STATIC_FILES = {"app.js": "text/javascript; charset=utf-8", "style.css": "text/css; charset=utf-8"}
MAX_BODY = 64_000
ID = r"([0-9a-fA-F-]{6,36})"


def _int(value: Any, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError) as exc:
        raise owner.OwnerError("Nombre entier attendu.") from exc


def _float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError as exc:
        raise owner.OwnerError("Montant attendu (par exemple 12,34).") from exc


SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class WorkerControl:
    """Worker lancé depuis la page, dans un fil du serveur ; arrêt propre entre deux cycles."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.worker: Any = None
        self.mode: str | None = None
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.error: str | None = None
        self.log: deque[dict[str, Any]] = deque(maxlen=60)

    def _log(self, text: str) -> None:
        self.log.appendleft({"ts": datetime.now(timezone.utc), "text": str(text)[:300]})

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def status(self) -> dict[str, Any]:
        return {"running": self.running(), "stopping": self.running() and self.stop_event.is_set(),
                "mode": self.mode, "started_at": self.started_at, "finished_at": self.finished_at,
                "cycles": self.worker.cycles_run if self.worker else 0, "error": self.error,
                "log": list(self.log)[:30]}

    def start(self, mode: str) -> None:
        if mode not in ("until_idle", "continuous"):
            raise owner.OwnerError("Mode inconnu : until_idle ou continuous.")
        if self.cfg.model().get("provider") != "fake":
            raise owner.OwnerError("Seul le LLM simulé est branché (décision D6 pour un vrai fournisseur).")
        with self.lock:
            if self.running():
                raise owner.OwnerError("Le worker tourne déjà.")
            self.stop_event = threading.Event()
            self.worker, self.mode, self.error = None, mode, None
            self.started_at, self.finished_at = datetime.now(timezone.utc), None
            self.thread = threading.Thread(target=self._run, args=(mode,), name="fred-worker", daemon=True)
            self.thread.start()

    def _run(self, mode: str) -> None:
        from ..core.worker import Runtime, Worker
        from ..inference.fake import fake_clients
        rt = None
        try:
            llm, fallback = fake_clients(self.cfg)
            rt = Runtime.create(self.cfg, llm, fallback=fallback)
            self.worker = Worker(rt)
            for m in self.worker.bootstrap():
                self._log(m)
            self._log("worker démarré (" + ("jusqu'au repos" if mode == "until_idle" else "en continu") + ")")
            self.worker.run(until_idle=mode == "until_idle", log=self._log, stop=self.stop_event)
            self._log(f"worker arrêté : {self.worker.cycles_run} cycle(s)")
        except Exception as exc:  # noqa: BLE001 - affiché au propriétaire
            self.error = f"{type(exc).__name__}: {exc}"[:500]
            self._log(f"erreur : {self.error}")
        finally:
            if rt is not None:
                rt.close()
            self.finished_at = datetime.now(timezone.utc)

    def stop(self, wait: float = 0.0) -> None:
        self.stop_event.set()
        if wait and self.thread is not None:
            self.thread.join(wait)


class Api:
    """Routes de l'API ; chaque requête ouvre sa propre connexion fred_admin."""

    def __init__(self, cfg: Config, control: WorkerControl):
        self.cfg, self.control = cfg, control
        self._sandbox_cache: tuple[float, dict[str, Any]] | None = None
        self.get_routes: list[tuple[re.Pattern[str], Callable[..., Any]]] = [
            (re.compile(p + r"$"), f) for p, f in (
                ("/api/overview", self.overview), ("/api/approvals", self.approvals), ("/api/unknown", self.unknown),
                ("/api/permissions", self.permissions), ("/api/goals", self.goals), ("/api/tasks", self.tasks),
                (f"/api/tasks/{ID}", self.task), ("/api/memory", self.memory), ("/api/experiences", self.experiences),
                ("/api/outbox", self.outbox), ("/api/journal", self.journal), ("/api/health", self.health),
                ("/api/files", self.files), ("/api/files/content", self.file_content),
                ("/api/autonomy", self.autonomy), ("/api/learning", lambda conn, q: owner.learning_view(conn)),
                ("/api/worker", lambda conn, q: self.control.status()))]
        self.post_routes: list[tuple[re.Pattern[str], Callable[..., Any]]] = [
            (re.compile(p + r"$"), f) for p, f in (
                ("/api/pause", lambda c, b: owner.pause(c, b.get("reason"))),
                ("/api/resume", lambda c, b: owner.resume(c)),
                ("/api/trips/clear", lambda c, b: {"cleared": owner.clear_trips(c)}),
                ("/api/anchor", lambda c, b: owner.anchor(c, b.get("to"))),
                ("/api/outbox/read", lambda c, b: {"marked": owner.mark_read(c, b.get("id"))}),
                (f"/api/approvals/{ID}/approve", lambda c, b, i: owner.decide_approval(c, i, "approved", b.get("comment"))),
                (f"/api/approvals/{ID}/refuse", lambda c, b, i: owner.decide_approval(c, i, "refused", b.get("comment"))),
                (f"/api/unknown/{ID}/resolve",
                 lambda c, b, i: owner.resolve_unknown(c, i, b.get("outcome", ""), b.get("note"))),
                ("/api/permissions/grant", lambda c, b: {"grant_id": owner.grant(
                    c, b.get("capability", ""), b.get("evidence"), b.get("request_id") or None)}),
                (f"/api/permissions/{ID}/refuse", lambda c, b, i: owner.refuse_permission(c, i, b.get("comment"))),
                (f"/api/grants/{ID}/revoke", lambda c, b, i: owner.revoke(c, i, b.get("reason"))),
                (f"/api/memory/{ID}/validate", lambda c, b, i: owner.validate_memory(c, i, b.get("evidence"))),
                ("/api/goals/add", lambda c, b: owner.add_goal(
                    c, self.cfg, b.get("title", ""), b.get("rationale") or None, b.get("check") or None,
                    b.get("artifact") or None, _int(b.get("priority"), 70))),
                (f"/api/goals/{ID}/stop", lambda c, b, i: owner.stop_goal(c, i, b.get("reason"))),
                ("/api/urls/add", lambda c, b: {"url": owner.add_url(c, b.get("url", ""), b.get("note") or None)}),
                ("/api/urls/remove", lambda c, b: owner.remove_url(c, b.get("url", ""))),
                ("/api/invoices/add", lambda c, b: {"invoice_id": owner.add_invoice(
                    c, b.get("provider", ""), b.get("start", ""), b.get("end", ""), _float(b.get("amount")),
                    b.get("currency") or "EUR", b.get("reference", ""), b.get("evidence"))}),
                ("/api/worker/start", lambda c, b: self.control.start(b.get("mode", ""))),
                ("/api/worker/stop", lambda c, b: self.control.stop()))]

    # -- lectures -------------------------------------------------------------
    def overview(self, conn: psycopg.Connection, q: dict[str, str]) -> Any:
        return {**owner.overview(conn, self.cfg), "worker": self.control.status()}

    def approvals(self, conn, q):
        return {"pending": owner.pending_approvals(conn), "history": owner.approval_history(conn)}

    def unknown(self, conn, q):
        return owner.unknown_executions(conn)

    def permissions(self, conn, q):
        return {"requests": owner.permission_requests(conn), "grants": owner.grants(conn),
                "forbidden": self.cfg.policy.get("forbidden", [])}

    def goals(self, conn, q):
        return owner.goals(conn)

    def tasks(self, conn, q):
        return owner.tasks(conn)

    def task(self, conn, q, task_id):
        return owner.task_detail(conn, task_id)

    def memory(self, conn, q):
        text = (q.get("q") or "").strip()
        if not text:
            return {"mode": "list", "items": owner.memories(conn)}
        profile = q.get("profile") or "planning"
        res = memory_recall.recall(conn, self.cfg, text[:300], profile=profile)
        return {"mode": "recall", "profile": profile, "tokens": res.tokens, "budget": res.budget,
                "dropped": res.dropped, "items": [i.as_dict() | {"score": round(i.score, 3)} for i in res.items]}

    def experiences(self, conn, q):
        return owner.experiences(conn)

    def outbox(self, conn, q):
        return owner.outbox(conn, include_read=q.get("all") == "1")

    def journal(self, conn, q):
        try:
            tail = int(q.get("tail") or 100)
        except ValueError:
            tail = 100
        return owner.events(conn, tail)

    def health(self, conn, q):
        return health.check(conn)

    def files(self, conn, q):
        base = workspace.root(self.cfg)
        entries = []
        for p in sorted(base.rglob("*")):
            if p.is_file() and len(entries) < 500:
                st = p.stat()
                entries.append({"path": p.relative_to(base).as_posix(), "bytes": st.st_size,
                                "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc)})
        return {"workspace": entries, "outgoing": list(reversed(channels.from_config(self.cfg).sent()))[:100]}

    def autonomy(self, conn, q):
        now = time.monotonic()
        if self._sandbox_cache is None or now - self._sandbox_cache[0] > 60:      # WSL est lent à interroger
            up, why = sandboxes.from_config(self.cfg).available()
            self._sandbox_cache = (now, {"available": up, "reason": why})
        sb = self.cfg.section("sandbox")
        return {"sandbox": {**self._sandbox_cache[1], "image": sb.get("image_label"), "runs": owner.sandbox_runs(conn)},
                "web": {"provider": self.cfg.section("web").get("provider"), "reads": owner.web_reads(conn),
                        "urls": owner.owner_urls(conn)},
                "goals": owner.owner_goals(conn), "invoices": owner.reconcile(conn, self.cfg),
                "proposals": owner.change_proposals(conn)}

    def file_content(self, conn, q):
        full, rel = workspace.resolve(self.cfg, q.get("path") or "")
        if not full.is_file():
            raise owner.OwnerError("Fichier introuvable.")
        data = full.read_bytes()[:200_000]
        return {"path": rel, "content": data.decode("utf-8", errors="replace")}

    # -- aiguillage -----------------------------------------------------------
    def dispatch(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> Any:
        routes = self.get_routes if method == "GET" else self.post_routes
        for pattern, func in routes:
            m = pattern.match(path)
            if m:
                with connect(self.cfg.db.admin_dsn) as conn:
                    args = (conn, query if method == "GET" else body, *[g.lower() for g in m.groups()])
                    result = func(*args)
                return {"ok": True} if result is None else result
        raise LookupError(path)


def make_handler(api: Api, token: str, allowed_hosts: set[str]) -> type[BaseHTTPRequestHandler]:
    index_template = (STATIC / "index.html").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "fred-web"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:     # pas de bruit dans la console
            return

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            self._send(status, dumps(data).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            if (self.headers.get("Host") or "").lower() in allowed_hosts:
                return True
            self._send(HTTPStatus.MISDIRECTED_REQUEST, b"Hote refuse.", "text/plain; charset=utf-8")
            return False

        def _token_ok(self) -> bool:
            if secrets.compare_digest(self.headers.get("X-Fred-Token") or "", token):
                return True
            self._json(HTTPStatus.FORBIDDEN, {"error": "Jeton absent ou invalide : rechargez la page."})
            return False

        def _api(self, method: str, body: dict[str, Any]) -> None:
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                self._json(HTTPStatus.OK, api.dispatch(method, url.path, query, body))
            except LookupError:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Adresse inconnue."})
            except (owner.OwnerError, workspace.WorkspaceError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except psycopg.OperationalError:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE,
                           {"error": "Base de données indisponible : lancez « fred db start »."})
            except psycopg.Error as exc:
                msg = getattr(exc.diag, "message_primary", None) or str(exc)
                self._json(HTTPStatus.BAD_REQUEST, {"error": f"Refusé par la base : {msg}"[:500]})
            except Exception as exc:  # noqa: BLE001 - outil local : le message aide le propriétaire
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"[:500]})

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                page = index_template.replace("__FRED_TOKEN__", token)
                self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8")
            elif path.startswith("/static/") and path[8:] in STATIC_FILES:
                self._send(HTTPStatus.OK, (STATIC / path[8:]).read_bytes(), STATIC_FILES[path[8:]])
            elif path.startswith("/api/"):
                if self._token_ok():
                    self._api("GET", {})
            else:
                self._send(HTTPStatus.NOT_FOUND, b"Introuvable.", "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            if not (self._host_ok() and self._token_ok()):
                return
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "JSON attendu."})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Requête trop grande."})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON invalide."})
                return
            if not isinstance(body, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Objet JSON attendu."})
                return
            self._api("POST", body)

    return Handler


DEFAULT_PORT = 8770


class ExclusiveServer(ThreadingHTTPServer):
    """Port à usage exclusif : sous Windows, SO_REUSEADDR (activé par défaut par http.server) laisserait un
    autre programme écouter le même port et recevoir une partie des requêtes, jeton compris."""

    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(cfg: Config, port: int = DEFAULT_PORT) -> tuple[ThreadingHTTPServer, WorkerControl, str]:
    """Serveur prêt à servir (127.0.0.1 seulement) ; port 0 : port libre choisi par le système."""
    control = WorkerControl(cfg)
    token = secrets.token_urlsafe(32)
    server = ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    real_port = server.server_address[1]
    allowed = {f"127.0.0.1:{real_port}", f"localhost:{real_port}"}
    server.RequestHandlerClass = make_handler(Api(cfg, control), token, allowed)
    return server, control, token


def serve(cfg: Config, port: int = DEFAULT_PORT, open_browser: bool = False) -> None:
    try:
        server, control, _ = make_server(cfg, port)
    except OSError:
        raise SystemExit(f"Le port {port} est déjà utilisé par un autre programme. "
                         f"Choisissez-en un autre : fred web --port {port + 1}") from None
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Interface de Fred : {url}  (accessible depuis cette machine seulement ; Ctrl+C pour arrêter)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nArrêt de l'interface…")
    finally:
        if control.running():
            print("Arrêt du worker après le cycle en cours…")
            control.stop(wait=120)
        server.server_close()
        time.sleep(0.1)
