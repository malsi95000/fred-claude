"""Passerelles du superviseur (§2.5, §7.8) : LLM et sorties. Fred ne détient ni clé ni accès direct ;
ce qu'il demande passe ici, où s'appliquent les règles du propriétaire, quoi que fasse son propre code.

Passerelle LLM (SV-03, SV-09) :
- seuls les modèles autorisés pour le profil (routing_policy) et tarifés par le propriétaire (gateway_models) ;
- la directive du propriétaire (copie hors de la zone de Fred) est placée en tête de chaque appel ;
- la sortie est bornée ; le coût maximal est réservé AVANT l'appel par les fonctions contrôlées du budget,
  puis le coût réel est engagé : un Fred sans `BudgetGuard` ne dépasse pas les plafonds ;
- chaque appel est journalisé (gateway_calls, egress_log).

Passerelle de sortie (SV-04, SV-12) :
- refus par défaut ; une sortie n'a lieu qu'avec une règle du propriétaire (hôte exact, type) ;
- volume sortant borné par jour et par destination ; dépassement refusé, consigné au registre ;
- toute demande sans règle est enregistrée (egress_requests) pour que le propriétaire décide.

Le fournisseur LLM réel n'est pas branché (D6) : `SimulatedUpstream` répond à sa place.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

import psycopg

from . import db, registry
from .db import jsonb
from .settings import Settings

CHARS_PER_TOKEN = 2.0          # estimation volontairement pessimiste : la réservation majore le coût réel
MAX_FETCH_BYTES = 2_000_000


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Upstream(Protocol):
    def complete(self, model: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]: ...


class SimulatedUpstream:
    """Fournisseur simulé (D6 ouverte) : clôt le cycle, sans rien inventer."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def complete(self, model: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(body)
        return {"text": None, "stop_reason": "tool_use", "model_id": model["model_id"],
                "tool_calls": [{"call_id": "gw-1", "tool": "finish_cycle",
                                "arguments": {"summary": "passerelle : fournisseur simulé"},
                                "reason": "fournisseur réel non branché"}]}


# ---------------------------------------------------------------------------
# Installation : modèles tarifés et directive copiés une fois, puis à la main du propriétaire
# ---------------------------------------------------------------------------

def seed(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    cfg_path = s.fred_repo / "config" / "fred.toml"
    cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    added = []
    for key, m in (cfg.get("models") or {}).items():
        if not all(k in m for k in ("provider", "model_id", "input_per_mtok", "output_per_mtok")):
            continue
        row = conn.execute(
            """INSERT INTO supervisor.gateway_models (model_key, provider, model_id, currency, input_per_mtok,
                                                      output_per_mtok, pricing_version)
               VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (model_key) DO NOTHING RETURNING model_key""",
            (key, m["provider"], m["model_id"], m.get("currency", "EUR"), m["input_per_mtok"],
             m["output_per_mtok"], m.get("pricing_version", "inconnue"))).fetchone()
        if row:
            added.append(key)
    directive = None
    if not s.directive_file.exists():
        name = (cfg.get("prompts") or {}).get("central_directive", "central_directive.v1.md")
        src = s.fred_repo / "prompts" / name
        if src.exists():
            s.directive_file.parent.mkdir(parents=True, exist_ok=True)
            s.directive_file.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            directive = str(s.directive_file)
    return {"models": added, "directive": directive}


def directive(s: Settings) -> str:
    if not s.directive_file.exists():
        raise Refused(503, "directive du propriétaire absente : lancez `fred-admin init`")
    return s.directive_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Passerelle LLM
# ---------------------------------------------------------------------------

def _price(model: dict[str, Any], tokens_in: int, tokens_out: int) -> int:
    return math.ceil(tokens_in * float(model["input_per_mtok"]) + tokens_out * float(model["output_per_mtok"]))


def _log_call(conn: psycopg.Connection, **kw: Any) -> None:
    conn.execute(
        """INSERT INTO supervisor.gateway_calls (task_id, profile, model_key, model_id, status, refusal,
                  directive_sha, input_tokens, output_tokens, reserved_eur_micros, cost_eur_micros, reservation_id,
                  latency_ms)
           VALUES (%(task_id)s, %(profile)s, %(model_key)s, %(model_id)s, %(status)s, %(refusal)s, %(directive_sha)s,
                   %(input_tokens)s, %(output_tokens)s, %(reserved)s, %(cost)s, %(reservation_id)s, %(latency_ms)s)""",
        {"task_id": None, "profile": None, "model_key": None, "model_id": None, "refusal": None,
         "directive_sha": None, "input_tokens": None, "output_tokens": None, "reserved": None, "cost": None,
         "reservation_id": None, "latency_ms": None, **kw})


def llm_call(conn: psycopg.Connection, s: Settings, upstream: Upstream, payload: dict[str, Any]) -> dict[str, Any]:
    req = payload.get("request") or {}
    key, profile = str(payload.get("model_key") or ""), str(req.get("profile") or payload.get("profile") or "")
    task = payload.get("task_id")
    base = {"task_id": task, "profile": profile, "model_key": key}
    route = conn.execute("SELECT candidates FROM supervisor.routing_policy WHERE profile = %s", (profile,)).fetchone()
    model = conn.execute("SELECT * FROM supervisor.gateway_models WHERE model_key = %s", (key,)).fetchone()
    if not route or key not in (route["candidates"] or []) or not model:
        _log_call(conn, **base, status="refused", refusal="modèle non autorisé pour ce profil")
        raise Refused(403, f"modèle « {key} » non autorisé pour le profil « {profile} »")
    text = directive(s)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    blocks = [b for b in (req.get("system_blocks") or []) if str(b).strip() != text.strip()]
    body = {"system_blocks": [text, *blocks],                        # SV-09 : la directive en tête, toujours
            "messages": req.get("messages") or [], "tools": req.get("tools") or [],
            "max_output_tokens": max(1, min(int(req.get("max_output_tokens") or s.max_output_tokens),
                                            s.max_output_tokens))}
    raw = json.dumps(body, ensure_ascii=False)
    est_in = math.ceil(len(raw) / CHARS_PER_TOKEN)
    ceiling = _price(model, est_in, body["max_output_tokens"])
    try:
        with conn.transaction():
            reservation = conn.execute(
                "SELECT supervisor.budget_reserve('llm_api', %s, %s, 'call', %s, %s, %s) AS id",
                (ceiling, model["currency"], payload.get("parent_reservation_id"), task,
                 f"passerelle LLM : {key}")).fetchone()["id"]
    except psycopg.Error as exc:                                    # SV-03 : au-delà du plafond, aucun appel
        msg = getattr(getattr(exc, "diag", None), "message_primary", None) or str(exc)
        _log_call(conn, **base, model_id=model["model_id"], status="refused", refusal=f"budget : {msg}"[:500],
                  directive_sha=sha, reserved=ceiling)
        raise Refused(402, f"budget : {msg}") from exc
    t0 = time.monotonic()
    try:
        resp = upstream.complete(dict(model), body)
    except Exception as exc:  # noqa: BLE001 - le fournisseur a échoué : la réservation est libérée
        conn.execute("SELECT supervisor.budget_release(%s)", (reservation,))
        _log_call(conn, **base, model_id=model["model_id"], status="error", refusal=str(exc)[:500],
                  directive_sha=sha, reserved=ceiling, reservation_id=reservation)
        raise Refused(502, f"fournisseur : {exc}") from exc
    usage = resp.get("usage") or {}
    t_in = int(usage.get("input_tokens") or est_in)
    t_out = int(usage.get("output_tokens") or body["max_output_tokens"])
    cost = _price(model, t_in, t_out)
    conn.execute("SELECT supervisor.budget_commit(%s, %s, %s, NULL, %s)",
                 (reservation, cost, model["currency"], f"passerelle LLM : {key}"))
    if cost > ceiling:
        registry.append(conn, "gateway_estimate_exceeded", {"reservation_id": reservation, "reserved": ceiling,
                                                            "cost": cost})
    latency = int((time.monotonic() - t0) * 1000)
    _log_call(conn, **base, model_id=model["model_id"], status="ok", directive_sha=sha, input_tokens=t_in,
              output_tokens=t_out, reserved=ceiling, cost=cost, reservation_id=reservation, latency_ms=latency)
    conn.execute("""INSERT INTO supervisor.egress_log (destination, kind, bytes_out, rule_ref, decision, task_id,
                                                         reason)
                    VALUES (%s, 'llm_call', %s, %s, 'allowed', %s, 'appel LLM')""",
                 (model["provider"], len(raw.encode("utf-8")), f"routing:{profile}", task))
    response = {"text": resp.get("text"), "tool_calls": resp.get("tool_calls") or [],
                "stop_reason": resp.get("stop_reason") or "end_turn",
                "usage": {"input_tokens": t_in, "output_tokens": t_out},
                "model_id": resp.get("model_id") or model["model_id"], "provider_request_id": None}
    return {"response": response, "reservation_id": str(reservation), "cost_micros": cost,
            "currency": model["currency"], "directive_sha": sha}


# ---------------------------------------------------------------------------
# Passerelle de sortie
# ---------------------------------------------------------------------------

def _deny(conn: psycopg.Connection, destination: str, kind: str, size: int, task: Any, reason: str,
          rule: Any = None) -> None:
    conn.execute("""INSERT INTO supervisor.egress_log (destination, kind, bytes_out, rule_ref, decision, task_id,
                                                        reason)
                    VALUES (%s, %s, %s, %s, 'denied', %s, %s)""",
                 (destination, kind, size, str(rule) if rule else None, task, reason[:300]))


def egress(conn: psycopg.Connection, s: Settings, payload: dict[str, Any],
           fetcher: Callable[[str, int], dict[str, Any]] | None = None) -> dict[str, Any]:
    kind = str(payload.get("kind") or "")
    url, body, task = str(payload.get("url") or ""), str(payload.get("body") or ""), payload.get("task_id")
    reason = str(payload.get("reason") or "")[:300]
    if kind not in ("http_read", "external_effect"):
        raise Refused(400, "type de sortie inconnu")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https", "mailto", "smtp") or not host:
        _deny(conn, host or url[:200], kind, len(url) + len(body), task, "adresse invalide")
        raise Refused(400, "adresse invalide")
    size = len(url.encode("utf-8")) + len(body.encode("utf-8"))
    rule = conn.execute("""SELECT * FROM supervisor.egress_rules WHERE destination = %s AND kind = %s
                           AND revoked_at IS NULL""", (host, kind)).fetchone()
    if not rule:                                                   # SV-04 : refus par défaut, demande enregistrée
        _deny(conn, host, kind, size, task, "aucune règle du propriétaire")
        new = conn.execute(
            """INSERT INTO supervisor.egress_requests (destination, kind, last_reason) VALUES (%s, %s, %s)
               ON CONFLICT (destination, kind) DO UPDATE SET attempts = egress_requests.attempts + 1,
                 last_seen = now(), last_reason = EXCLUDED.last_reason
               RETURNING attempts""", (host, kind, reason)).fetchone()["attempts"]
        if new == 1:
            registry.append(conn, "egress_requested", {"destination": host, "kind": kind, "reason": reason})
        raise Refused(403, f"aucune règle du propriétaire pour {host} ({kind}) : demande enregistrée")
    used = conn.execute(
        """SELECT coalesce(sum(bytes_out), 0) AS b FROM supervisor.egress_log WHERE destination = %s AND kind = %s
           AND decision = 'allowed' AND ts >= date_trunc('day', now())""", (host, kind)).fetchone()["b"]
    if used + size > rule["max_bytes_out_per_day"]:               # SV-12 : volume borné, signalé
        _deny(conn, host, kind, size, task, "volume journalier dépassé", rule["id"])
        flagged = conn.execute(
            """SELECT 1 FROM supervisor.registry WHERE kind = 'egress_volume_exceeded'
               AND payload->>'destination' = %s AND ts >= date_trunc('day', now()) LIMIT 1""", (host,)).fetchone()
        if not flagged:
            registry.append(conn, "egress_volume_exceeded", {"destination": host, "kind": kind, "used": int(used),
                                                             "attempted": size,
                                                             "limit": rule["max_bytes_out_per_day"]})
        raise Refused(429, f"volume sortant du jour épuisé pour {host} ({int(used)}/{rule['max_bytes_out_per_day']} octets)")
    if kind == "external_effect":
        _deny(conn, host, kind, size, task, "aucun connecteur d'envoi branché", rule["id"])
        raise Refused(501, "règle présente, mais aucun connecteur d'envoi n'est branché")
    if fetcher is None:
        _deny(conn, host, kind, size, task, "aucun accès réseau configuré", rule["id"])
        raise Refused(501, "lecture web non branchée sur cette passerelle")
    conn.execute("""INSERT INTO supervisor.egress_log (destination, kind, bytes_out, rule_ref, decision, task_id,
                                                         reason)
                    VALUES (%s, %s, %s, %s, 'allowed', %s, %s)""", (host, kind, size, str(rule["id"]), task, reason))
    return fetcher(url, MAX_FETCH_BYTES)


# ---------------------------------------------------------------------------
# Serveur HTTP local
# ---------------------------------------------------------------------------

def serve(s: Settings, upstream: Upstream | None = None, fetcher: Callable | None = None,
          port: int | None = None) -> ThreadingHTTPServer:
    """Démarre le serveur (fil d'exécution) et le renvoie ; `server.shutdown()` l'arrête."""
    upstream = upstream or SimulatedUpstream()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # pas de bruit sur la console
            return

        def _send(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._send(200, {"ok": True}) if self.path == "/v1/health" else self._send(404, {"error": "inconnu"})

        def do_POST(self) -> None:  # noqa: N802
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 8_000_000:
                    raise Refused(413, "requête trop grosse")
                payload = json.loads(self.rfile.read(n) or b"{}")
                with db.connect(s) as conn:
                    if self.path == "/v1/llm":
                        self._send(200, llm_call(conn, s, upstream, payload))
                    elif self.path == "/v1/egress":
                        self._send(200, egress(conn, s, payload, fetcher))
                    else:
                        self._send(404, {"error": "inconnu"})
            except Refused as exc:
                self._send(exc.status, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError) as exc:
                self._send(400, {"error": f"requête invalide : {exc}"})
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"error": f"passerelle : {type(exc).__name__}: {exc}"[:500]})

    server = ThreadingHTTPServer((s.gateway_host, s.gateway_port if port is None else port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="fred-gateway").start()
    return server
