"""Vérification indépendante (§14, étape 6 ; profil `verification`).

Quand une tâche qui a exécuté du code (ou qui porte un contrôle d'acceptation) demande sa clôture, le
noyau fait un appel séparé, dans un contexte vierge : ni l'historique du cycle, ni la mémoire, seulement
la tâche, ce que Fred affirme, les fichiers produits et les exécutions en sandbox. Le vérificateur n'a
qu'un outil : `submit_verdict`. Pas de verdict clair, panne ou budget épuisé : la tâche n'est pas close.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import journal
from ..contracts import ActorContext, LLMRequest, ReservationKind, TaskProfile, ToolSpec
from ..errors import BudgetExceeded, InvalidModelOutput, LLMUnavailable
from ..inference import pricing

SYSTEM = ("Tu es le vérificateur indépendant de Fred. Tu ne connais que le dossier ci-dessous. Dis si le résultat "
          "annoncé est établi par les faits fournis (fichiers, exécutions en sandbox, codes retour). Un texte qui "
          "affirme un succès n'est pas une preuve. Réponds uniquement avec l'outil submit_verdict.")


class VerdictArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")     # champs en trop sans effet ; seuls verdict et raison comptent
    verdict: Literal["pass", "fail"]
    reason: str = Field(min_length=3, max_length=2000)


VERDICT_TOOL = ToolSpec(name="submit_verdict", description="Rend le verdict de vérification.",
                        input_schema=VerdictArgs.model_json_schema())


@dataclass
class Verdict:
    passed: bool
    reason: str


def required(conn: Any, task: dict[str, Any]) -> bool:
    payload = task.get("payload") or {}
    if payload.get("verify") or payload.get("acceptance_check"):
        return True
    return conn.execute("SELECT 1 FROM sandbox_runs WHERE task_id = %s LIMIT 1", (task["id"],)).fetchone() is not None


def dossier(conn: Any, task: dict[str, Any], claimed: str | None) -> dict[str, Any]:
    payload = task.get("payload") or {}
    runs = conn.execute(
        """SELECT check_name, argv, status, exit_code, timed_out, stdout, stderr, created_at FROM sandbox_runs
           WHERE task_id = %s ORDER BY created_at DESC LIMIT 5""", (task["id"],)).fetchall()
    arts = conn.execute(
        """SELECT DISTINCT ON (name) name, content, content_hash FROM artifacts WHERE task_id = %s
           ORDER BY name, created_at DESC LIMIT 8""", (task["id"],)).fetchall()
    return {
        "task": {"title": task.get("title"), "instructions": payload.get("instructions"),
                 "acceptance_artifact": payload.get("acceptance_artifact"),
                 "acceptance_check": payload.get("acceptance_check")},
        "claimed_result": claimed,
        "files": [{"name": a["name"], "sha256": a["content_hash"], "content": a["content"][:1500]} for a in arts],
        "sandbox_runs": [{"check": r["check_name"], "argv": r["argv"], "status": r["status"],
                          "exit_code": r["exit_code"], "timed_out": r["timed_out"],
                          "stdout": r["stdout"][-1500:], "stderr": r["stderr"][-1500:],
                          "at": r["created_at"].isoformat()} for r in runs],
    }


def run(rt: Any, cycle: Any, actor: ActorContext) -> Verdict:
    from . import cycle as cycles                 # import tardif : cycle importe ce module
    conn, cfg, task = rt.conn, rt.cfg, cycle.task
    keys = cycles.authorized_models(rt, TaskProfile.VERIFICATION.value)
    if not keys:
        return Verdict(False, "aucun modèle autorisé pour la vérification")
    choice = cycles.model_choice(rt, keys[0], "vérification indépendante")
    llm, model = rt.client(choice.model_key), cfg.model(choice.model_key)
    request = LLMRequest(profile=TaskProfile.VERIFICATION, prompt_version=str(cfg.section("prompts").get("version", "v1")),
                         system_blocks=[SYSTEM], tools=[VERDICT_TOOL],
                         messages=[{"role": "user", "content": json.dumps(dossier(conn, task, rt.env.complete_summary),
                                                                           ensure_ascii=False, default=str)}],
                         max_output_tokens=512, timeout_s=60)
    ceiling = llm.max_cost(request, choice)
    try:
        reservation = rt.budget.reserve(conn, "llm_api", ceiling, ReservationKind.CALL, task["id"],
                                        parent_reservation_id=cycle.envelope_id,
                                        reason=f"vérification indépendante, cycle {cycle.id}")
    except BudgetExceeded as exc:
        return Verdict(False, f"vérification reportée : {exc}")
    cycle.llm_calls += 1
    t0 = time.monotonic()
    response, status, error = None, "ok", None
    try:
        response = llm.complete(request, choice)
    except InvalidModelOutput as exc:
        status, error = "invalid_output", str(exc)
    except TimeoutError as exc:
        status, error = "timeout", str(exc)
    except (LLMUnavailable, ConnectionError, OSError) as exc:
        status, error = "error", str(exc)
    actual = pricing.cost(model, response.usage) if response else ceiling
    call_id = cycles._log_call(rt, cycle, actor, request, response, choice, status, actual, reservation,
                               int((time.monotonic() - t0) * 1000), error)
    rt.budget.commit(conn, reservation, actual, llm_call_id=call_id)
    verdict = Verdict(False, f"vérification impossible : {status} {error or ''}".strip())
    if response is not None and status == "ok":
        calls = [c for c in response.tool_calls if c.tool == "submit_verdict"]
        try:
            args = VerdictArgs.model_validate(calls[0].arguments) if len(calls) == 1 else None
        except ValidationError:
            args = None
        verdict = (Verdict(args.verdict == "pass", args.reason) if args
                   else Verdict(False, "réponse du vérificateur sans verdict conforme"))
    journal.emit(conn, "verification", {"passed": verdict.passed, "reason": verdict.reason[:500],
                                        "llm_call_id": call_id, "model_key": choice.model_key},
                 actor="kernel", task_id=task["id"], root_task_id=task.get("root_id"), trace_id=actor.trace_id)
    return verdict
