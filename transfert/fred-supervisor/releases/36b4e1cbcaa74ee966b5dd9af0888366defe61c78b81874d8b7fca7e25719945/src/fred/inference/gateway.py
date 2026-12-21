"""Clients de la passerelle du superviseur (§2.5, phase 4) : LLM et lecture web.

Avec la passerelle, Fred ne détient aucune clé et n'ouvre aucune connexion vers l'extérieur : il envoie sa
requête au superviseur (127.0.0.1), qui place la directive du propriétaire en tête, réserve le coût maximal
dans le budget avant l'appel, puis engage le coût réel. Le cycle ne réserve donc pas lui-même
(`reserves_itself`) : il enregistre la réservation et le coût que la passerelle lui renvoie.

Ce module est le seul endroit de Fred autorisé à ouvrir une connexion réseau, et seulement vers la
passerelle locale (contrôle statique du superviseur, SV-02).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from ..contracts import LLMRequest, LLMResponse, ModelChoice, Money
from ..errors import BudgetExceeded, InvalidModelOutput, LLMUnavailable


def _local(url: str) -> str:
    host = urlsplit(url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"la passerelle doit être locale (127.0.0.1), pas {host!r}")
    return url.rstrip("/")


def _post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:          # noqa: S310 - URL locale vérifiée
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read() or b"{}")
        except ValueError:
            body = {"error": str(exc)}
        return exc.code, body
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise LLMUnavailable(f"passerelle injoignable : {exc}") from exc


class GatewayLLM:
    """Adaptateur LLM qui passe par la passerelle du superviseur."""

    reserves_itself = True

    def __init__(self, url: str, model: dict[str, Any] | None = None, provider: str = "gateway"):
        self.url = _local(url)
        self.model = model or {}
        self.provider = provider
        self.last_charge: dict[str, Any] | None = None

    def max_cost(self, request: LLMRequest, choice: ModelChoice) -> Money:   # majorant calculé par la passerelle
        return Money(micros=0, currency=str(self.model.get("currency", "EUR")))

    def complete(self, request: LLMRequest, choice: ModelChoice, *, task_id: Any = None,
                 parent_reservation_id: Any = None) -> LLMResponse:
        self.last_charge = None
        status, body = _post(f"{self.url}/v1/llm", {
            "model_key": choice.model_key, "task_id": task_id, "parent_reservation_id": parent_reservation_id,
            "request": request.model_dump(mode="json")}, timeout=request.timeout_s + 30)
        if status == 402:
            raise BudgetExceeded(body.get("error") or "budget refusé par la passerelle")
        if status != 200:
            raise LLMUnavailable(f"passerelle {status} : {body.get('error') or body}")
        self.last_charge = {"reservation_id": body.get("reservation_id"), "cost_micros": int(body["cost_micros"]),
                            "currency": body.get("currency", "EUR"), "directive_sha": body.get("directive_sha")}
        try:
            return LLMResponse.model_validate(body["response"])
        except (KeyError, ValidationError) as exc:
            raise InvalidModelOutput(str(exc)) from exc


class GatewayWeb:
    """Lecture web par la passerelle de sortie : refus par défaut, règles et volumes du propriétaire."""

    name = "gateway"

    def __init__(self, url: str):
        self.url = _local(url)

    def search(self, query: str, limit: int) -> list[dict[str, str]]:
        raise ConnectionError("aucun moteur de recherche branché sur la passerelle")

    def fetch(self, url: str, max_bytes: int) -> dict[str, Any]:
        try:
            status, body = _post(f"{self.url}/v1/egress", {"kind": "http_read", "url": url, "reason": "lecture"},
                                 timeout=60)
        except LLMUnavailable as exc:
            raise ConnectionError(str(exc)) from exc
        if status != 200:
            raise ConnectionError(f"sortie refusée par la passerelle ({status}) : {body.get('error')}")
        content = str(body.get("content") or "")
        return {"status": int(body.get("status") or 200), "title": body.get("title"),
                "content": content.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")}


def clients(cfg: Any) -> tuple[GatewayLLM, dict[str, GatewayLLM]]:
    """Un adaptateur par clé de [models.*], tous vers la passerelle ([inference] gateway_url)."""
    url = cfg.section("inference").get("gateway_url")
    models = cfg.section("models")
    main = GatewayLLM(url, models.get("main"))
    return main, {k: GatewayLLM(url, m) for k, m in models.items() if k != "main"}
