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

from .. import causal, journal, skills
from ..contracts import ActorContext, LLMRequest, Money, ReservationKind, TaskProfile, ToolSpec
from ..errors import BudgetExceeded, InvalidModelOutput, LLMUnavailable
from ..inference import pricing
from ..tools.web import wrap_untrusted

SYSTEM = ("Tu es le vérificateur indépendant de Fred. Tu ne connais que le dossier ci-dessous. Dis si le résultat "
          "annoncé est établi par les faits fournis (fichiers, exécutions en sandbox, codes retour). Un texte qui "
          "affirme un succès n'est pas une preuve. Une cause n'est établie que par une expérience dont le verdict le dit "
          "(causal) ; sinon elle doit être présentée comme une hypothèse. Ce verdict vaut pour la mesure menée seulement : "
          "juge si elle représente le problème posé (un programme écrit par la tâche elle-même ne prouve rien du monde "
          "réel) et si la variante corrige la cause au lieu d'imposer la bonne valeur ou de changer ce que la mesure lit. "
          "Une compétence n'est en service, et ses essais réussis, que si skills le dit : la soumettre ne suffit pas. "
          "Réponds uniquement avec l'outil submit_verdict.")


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
    given: bool = True            # False : pas de verdict (panne, budget, réponse sans verdict), donc pas un rejet


# travaux de la tâche et de ses mandats : déléguer l'exécution ne dispense pas de la vérification
OWN_OR_MANDATE = "(task_id = %(task)s OR task_id IN (SELECT task_id FROM mandates WHERE parent_task_id = %(task)s))"


def required(conn: Any, task: dict[str, Any], claimed: str | None = None, said: str | None = None) -> bool:
    """Une cause peut être annoncée dans le résultat, dans le résumé du cycle (`said`) ou dans un document rendu."""
    payload = task.get("payload") or {}
    if payload.get("verify") or payload.get("acceptance_check") or any(causal.claims_cause(t or "") for t in (claimed, said)):
        return True
    if any(causal.claims_cause(a["content"]) for a in conn.execute(
            f"""SELECT DISTINCT ON (name) name, content FROM artifacts WHERE {OWN_OR_MANDATE} ORDER BY name, created_at DESC""",
            {"task": task["id"]}).fetchall() if not a["name"].endswith(".py")):           # un commentaire de code n'annonce rien
        return True
    return conn.execute(f"""SELECT 1 WHERE EXISTS (SELECT 1 FROM sandbox_runs WHERE {OWN_OR_MANDATE})
                               OR EXISTS (SELECT 1 FROM causal_problems WHERE task_id = %(task)s)
                               OR EXISTS (SELECT 1 FROM skill_versions WHERE task_id = %(task)s)""",
                        {"task": task["id"]}).fetchone() is not None


def dossier(conn: Any, task: dict[str, Any], claimed: str | None, cfg: Any = None, said: str | None = None) -> dict[str, Any]:
    payload = task.get("payload") or {}
    runs = conn.execute(
        f"""SELECT check_name, argv, status, exit_code, timed_out, stdout, stderr, untrusted, created_at FROM sandbox_runs
            WHERE {OWN_OR_MANDATE} ORDER BY coalesce(check_name = %(check)s, false) DESC, created_at DESC
            LIMIT 5""", {"task": task["id"], "check": payload.get("acceptance_check")}).fetchall()
    arts = conn.execute(
        f"""SELECT * FROM (SELECT DISTINCT ON (name) name, content, content_hash, untrusted, task_id FROM artifacts
                           WHERE {OWN_OR_MANDATE} ORDER BY name, created_at DESC) a
            ORDER BY coalesce(name = %(wanted)s, false) DESC, (task_id = %(task)s) DESC, name LIMIT 8""",
        {"task": task["id"], "wanted": payload.get("acceptance_artifact")}).fetchall()    # le livrable d'abord
    total = conn.execute(
        f"""SELECT (SELECT count(DISTINCT name) FROM artifacts WHERE {OWN_OR_MANDATE}) AS files,
                   (SELECT count(*) FROM sandbox_runs WHERE {OWN_OR_MANDATE}) AS runs,
                   (SELECT count(*) FROM causal_problems WHERE task_id = %(task)s) AS problems""",
        {"task": task["id"]}).fetchone()
    said = said if said and said != claimed and causal.claims_cause(said) else None
    searched = causal.for_verifier(conn, task["id"], f"{claimed or ''}\n{said or ''}", cfg)
    written = skills.for_verifier(conn, task["id"])
    own = sum(not p.get("from_another_task") for p in searched)
    return {
        "task": {"title": task.get("title"), "instructions": payload.get("instructions"),
                 "acceptance_artifact": payload.get("acceptance_artifact"),
                 "acceptance_check": payload.get("acceptance_check")},
        "claimed_result": claimed,
        **({"cycle_summary": said[:2000]} if said else {}),
        "not_shown": {"files": total["files"] - len(arts), "sandbox_runs": total["runs"] - len(runs),
                      **({"causal_problems": total["problems"] - own} if searched else {})},
        "files": [{"name": causal.shown_name(a["name"], a["untrusted"]), "sha256": a["content_hash"],
                   "content": wrap_untrusted(a["content"][:1500]) if a["untrusted"] else a["content"][:1500]}
                  for a in arts],
        "sandbox_runs": [{"check": r["check_name"], "status": r["status"],
                          "argv": [causal.shown_name(x, r["untrusted"]) for x in r["argv"]],
                          "exit_code": r["exit_code"], "timed_out": r["timed_out"],
                          **{k: wrap_untrusted(r[k][-1500:]) if r["untrusted"] and r[k] else r[k][-1500:]
                             for k in ("stdout", "stderr")},
                          "at": r["created_at"].isoformat()} for r in runs],
        **({"causal": searched} if searched else {}),
        **({"skills": written} if written else {}),
    }


def run(rt: Any, cycle: Any, actor: ActorContext) -> Verdict:
    from . import cycle as cycles                 # import tardif : cycle importe ce module
    conn, cfg, task = rt.conn, rt.cfg, cycle.task
    keys = cycles.authorized_models(rt, TaskProfile.VERIFICATION.value)
    if not keys:
        return Verdict(False, "aucun modèle autorisé pour la vérification", given=False)
    choice = cycles.model_choice(rt, keys[0], "vérification indépendante")
    llm, model = rt.client(choice.model_key), cfg.model(choice.model_key)
    request = LLMRequest(profile=TaskProfile.VERIFICATION, prompt_version=str(cfg.section("prompts").get("version", "v1")),
                         system_blocks=[SYSTEM], tools=[VERDICT_TOOL],
                         messages=[{"role": "user", "content": json.dumps(dossier(conn, task, rt.env.complete_summary, cfg,
                                                                                   rt.env.finish_summary or cycle.summary),
                                                                           ensure_ascii=False, default=str)}],
                         max_output_tokens=512, timeout_s=60)
    ceiling, reservation = llm.max_cost(request, choice), None
    gateway = bool(getattr(llm, "reserves_itself", False))        # la passerelle du superviseur réserve et engage
    if not gateway:
        try:
            reservation = rt.budget.reserve(conn, "llm_api", ceiling, ReservationKind.CALL, task["id"],
                                            parent_reservation_id=cycle.envelope_id,
                                            reason=f"vérification indépendante, cycle {cycle.id}")
        except BudgetExceeded as exc:
            return Verdict(False, f"budget insuffisant pour la vérification : {exc}", given=False)
    t0 = time.monotonic()
    response, status, error = None, "ok", None
    try:
        response = (llm.complete(request, choice, task_id=task["id"], parent_reservation_id=cycle.envelope_id)
                    if gateway else llm.complete(request, choice))
    except BudgetExceeded as exc:                                 # refus de la passerelle : aucun appel n'a eu lieu
        return Verdict(False, f"budget insuffisant pour la vérification : {exc}", given=False)
    except InvalidModelOutput as exc:
        status, error = "invalid_output", str(exc)
    except TimeoutError as exc:
        status, error = "timeout", str(exc)
    except (LLMUnavailable, ConnectionError, OSError) as exc:
        status, error = "error", str(exc)
    cycle.llm_calls += 1
    if gateway:
        charge = getattr(llm, "last_charge", None) or {}
        actual = Money(micros=int(charge.get("cost_micros") or 0), currency=charge.get("currency") or "EUR")
        reservation = charge.get("reservation_id")
    else:
        actual = pricing.cost(model, response.usage) if response else ceiling
    call_id = cycles._log_call(rt, cycle, actor, request, response, choice, status, actual, reservation,
                               int((time.monotonic() - t0) * 1000), error)
    if not gateway:
        rt.budget.commit(conn, reservation, actual, llm_call_id=call_id)
    verdict = Verdict(False, f"vérification impossible : {status} {error or ''}".strip(), given=False)
    if response is not None and status == "ok":
        calls = [c for c in response.tool_calls if c.tool == "submit_verdict"]
        try:
            args = VerdictArgs.model_validate(calls[0].arguments) if len(calls) == 1 else None
        except ValidationError:
            args = None
        verdict = (Verdict(args.verdict == "pass", args.reason) if args
                   else Verdict(False, "réponse du vérificateur sans verdict conforme", given=False))
    journal.emit(conn, "verification", {"passed": verdict.passed, "given": verdict.given, "reason": verdict.reason[:500],
                                        "llm_call_id": call_id, "model_key": choice.model_key},
                 actor="kernel", task_id=task["id"], root_task_id=task.get("root_id"), trace_id=actor.trace_id)
    return verdict
