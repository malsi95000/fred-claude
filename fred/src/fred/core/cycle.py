"""Un cycle (§6.4) : tranche comptée et traçable d'exécution d'une tâche.

Séquence de chaque appel (§6.9) : état courant → brouillon avec place réservée pour l'instantané →
réservation du coût majorant → instantané recalculé (réservation comprise) → requête définitive,
jamais plus coûteuse que sa réservation → appel → engagement au coût réel.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

from .. import journal, learning
from ..contracts import (ActorContext, CycleOutcome, LLMRequest, LLMResponse, Mandate, ModelChoice, Money, ProgressEvidence,
                         ReservationKind, ToolResult)
from ..db import db_now, jsonb
from ..economics import balance, stages
from ..economics import snapshot as snap
from ..errors import BudgetExceeded, InvalidModelOutput, LeaseLost, LLMUnavailable
from ..inference import pricing
from ..memory import experiences
from ..memory import recall as memory_recall
from . import approvals, continuity, criteria, executions, first_start, guards, scheduler, tasks, verification
from .context import prefix_hash

HELD_RETRY = timedelta(minutes=5)       # un mandat actif retient l'enveloppe de son cycle parent, exposée en plein
execute = executions.execute            # compatibilité : l'exécution d'un outil vit dans core/executions.py


@dataclass
class Cycle:
    id: UUID
    envelope_id: UUID
    task: dict[str, Any]
    llm_calls: int = 0
    tool_calls: int = 0
    escalations: int = 0
    conversation: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[ProgressEvidence] = field(default_factory=list)
    corrective_used: bool = False
    stop: str | None = None
    summary: str | None = None
    memory_text: str = ""
    down_models: set[str] = field(default_factory=set)   # modèles en panne pendant ce cycle
    answered: bool = False                               # le modèle a répondu : il a vu ce qui lui était remis
    stage_bound: bool = False                            # enveloppe réduite au reste de la tranche de l'objectif


def runtime_mode(conn: psycopg.Connection) -> str:
    row = conn.execute("SELECT mode FROM runtime_control WHERE id").fetchone()
    return row["mode"] if row else "paused"


def tripped(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT 1 FROM safety_trips WHERE cleared_at IS NULL LIMIT 1").fetchone() is not None


def model_choice(rt: Any, model_key: str = "main", reason: str = "modèle principal") -> ModelChoice:
    model = rt.cfg.model(model_key)
    return ModelChoice(model_key=model_key, provider=model["provider"], model_id=model["model_id"],
                       params={"max_output_tokens": int(rt.cfg.limits.get("max_output_tokens", 2048))},
                       reason=reason)


def authorized_models(rt: Any, profile: str) -> list[str]:
    """Modèles autorisés par le propriétaire (routing_policy), dans l'ordre, pour lesquels un adaptateur existe.

    Aucun modèle hors de cette liste, même si un adaptateur est chargé (AT-36)."""
    row = rt.conn.execute("SELECT candidates FROM routing_policy WHERE profile = %s", (profile,)).fetchone()
    keys = list(row["candidates"]) if row else ["main"]
    models = rt.cfg.section("models")
    return [k for k in keys if k in models and rt.client(k) is not None]


def _next_choice(rt: Any, cycle: "Cycle") -> ModelChoice | None:
    for key in authorized_models(rt, cycle.task.get("profile") or "planning"):
        if key not in cycle.down_models:
            down = ", ".join(sorted(cycle.down_models))
            return model_choice(rt, key, f"bascule : {down} indisponible" if down else "modèle principal")
    return None


def escalation(rt: Any, cycle: "Cycle", choice: ModelChoice, trigger: str) -> ModelChoice | None:
    """Escalade à un niveau (§3.4, §3.7, AT-25) : seulement sur déclencheur vérifiable constaté par le noyau,
    au plus `max_escalations` par tâche, vers la cible fixée par le propriétaire pour ce modèle
    (routing_policy.escalate_to), elle-même autorisée pour le profil. Le LLM ne peut pas la demander.
    Disjoncteur : au-delà de `max_escalations_per_day` pour le profil, la fonction est coupée et le
    propriétaire alerté. Le coût de l'appel escaladé est réservé par la boucle avant l'appel."""
    conn, cfg, task = rt.conn, rt.cfg, cycle.task
    if choice.escalation_level >= 1:
        return None
    done = conn.execute("SELECT coalesce(sum(escalations), 0) AS n FROM cycles WHERE task_id = %s",
                        (task["id"],)).fetchone()["n"] + cycle.escalations
    if done >= int(cfg.limits.get("max_escalations", 1)):
        return None
    profile = task.get("profile") or "planning"
    row = conn.execute("SELECT escalate_to FROM routing_policy WHERE profile = %s", (profile,)).fetchone()
    target = (row["escalate_to"] or {}).get(choice.model_key) if row else None
    if (not target or target == choice.model_key or target in cycle.down_models
            or target not in authorized_models(rt, profile)):
        return None
    cap = int(cfg.limits.get("max_escalations_per_day", 20))
    recent = conn.execute("""SELECT count(*) AS n FROM events WHERE kind = 'llm_escalated'
                             AND payload->>'profile' = %s AND ts > now() - interval '1 day'""",
                          (profile,)).fetchone()["n"]
    if recent >= cap:
        journal.emit(conn, "escalation_breaker", {"profile": profile, "last_24h": recent, "cap": cap,
                                                  "trigger": trigger}, **_ids(task))
        guards.alert(conn, cfg, f"Escalades coupées pour le profil « {profile} » : {recent} en 24 h "
                                f"(plafond {cap}). Voir routing_policy.escalate_to.")
        return None
    chosen = model_choice(rt, target, f"escalade : {trigger} avec {choice.model_key}")
    chosen = chosen.model_copy(update={"escalation_level": 1})
    cycle.escalations += 1
    journal.emit(conn, "llm_escalated", {"profile": profile, "from": choice.model_key, "to": target,
                                         "trigger": trigger}, **_ids(task))
    return chosen


def _ids(task: dict[str, Any], actor: ActorContext | None = None) -> dict[str, Any]:
    return {"task_id": task["id"], "root_task_id": task.get("root_id"),
            "trace_id": actor.trace_id if actor else None}


# ---------------------------------------------------------------------------
# Appel au LLM
# ---------------------------------------------------------------------------

def _log_call(rt: Any, cycle: Cycle, actor: ActorContext, request: LLMRequest, response: LLMResponse | None,
              choice: ModelChoice, status: str, actual: Money, reservation: UUID, latency_ms: int,
              error: str | None) -> UUID:
    model = rt.cfg.model(choice.model_key)
    usage = response.usage if response else None
    return rt.conn.execute(
        """INSERT INTO llm_calls (cycle_id, task_id, root_task_id, profile, provider, model, params, escalation_level,
                                  prompt_version, prefix_hash, input_tokens, output_tokens, cache_read_tokens,
                                  cache_write_tokens, cost_micros, cost_currency, pricing_version, reservation_id,
                                  latency_ms, status, request_body, response_body)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING id""",
        (cycle.id, actor.task_id, actor.root_task_id, request.profile.value, choice.provider, choice.model_id,
         jsonb(choice.params), choice.escalation_level, request.prompt_version, prefix_hash(request),
         usage.input_tokens if usage else None, usage.output_tokens if usage else None,
         usage.cache_read_tokens if usage else None, usage.cache_write_tokens if usage else None,
         actual.micros, actual.currency, model.get("pricing_version"), reservation, latency_ms, status,
         jsonb({"messages": request.messages[-3:], "max_output_tokens": request.max_output_tokens}),
         jsonb(response.model_dump(mode="json") if response else {"error": (error or "")[:1000]}))).fetchone()["id"]


def _loop(rt: Any, cycle: Cycle, actor: ActorContext, started: float) -> None:
    conn, cfg, task = rt.conn, rt.cfg, cycle.task
    lim = cfg.limits
    mandate = rt.env.mandate
    max_calls = int(lim.get("max_llm_calls_per_cycle", 6))
    max_tools = int(lim.get("max_tool_calls_per_cycle", 12))
    max_secs = float(lim.get("max_cycle_seconds", 300))
    choice = _next_choice(rt, cycle)
    if choice is None:
        cycle.stop = "error:llm_unavailable"
        return
    verification = (task.get("payload") or {}).get("verification") or {}
    if task["kind"] == "step" and verification.get("passed") is False:      # rejet du vérificateur (§3.4)
        choice = escalation(rt, cycle, choice, "rejet par le vérificateur") or choice
    while True:
        model, llm = cfg.model(choice.model_key), rt.client(choice.model_key)
        if cycle.llm_calls >= max_calls or (mandate is not None and rt.delegation.calls_left(mandate) == 0):
            cycle.stop = "limit:max_llm_calls"
            break
        if time.monotonic() - started > max_secs:
            cycle.stop = "limit:max_cycle_seconds"
            break
        if runtime_mode(conn) != "running":
            cycle.stop = "paused"
            break
        if mandate is not None and rt.delegation.expired(mandate):
            cycle.stop = "limit:deadline"
            break
        if tripped(conn):
            cycle.stop = "safety_trip"
            break
        if rt.lease_lost.is_set():
            raise LeaseLost("bail perdu")
        draft = rt.context.build(conn, task, cycle.conversation, choice, actor,
                                 memory=cycle.memory_text, mandate=mandate)                                  # 1-2
        gateway = bool(getattr(llm, "reserves_itself", False))  # passerelle du superviseur : elle réserve et engage
        reservation: Any = None
        ceiling = llm.max_cost(draft, choice)                                           # majorant
        if not gateway:
            try:
                reservation = rt.budget.reserve(conn, "llm_api", ceiling, ReservationKind.CALL, task["id"],
                                                parent_reservation_id=cycle.envelope_id,
                                                reason=f"appel LLM, cycle {cycle.id}")     # 3
            except BudgetExceeded as exc:
                cycle.stop = f"budget_stop:{exc}"
                break
        footer = (rt.delegation.footer(mandate, cycle.envelope_id) if mandate is not None else
                  snap.render(snap.compute(conn, cfg, task, envelope_id=cycle.envelope_id)))
        request = rt.context.finalize(draft, footer)                                    # 4
        if not gateway and llm.max_cost(request, choice).micros > ceiling.micros:       # 5 : échec fermé
            rt.budget.release(conn, reservation)
            cycle.stop = "error:requête plus grosse que sa réservation"
            break
        cycle.llm_calls += 1
        t0 = time.monotonic()
        response: LLMResponse | None = None
        status, error = "ok", None
        try:
            response = (llm.complete(request, choice, task_id=task["id"], parent_reservation_id=cycle.envelope_id)
                        if gateway else llm.complete(request, choice))                  # 6
        except BudgetExceeded as exc:                          # refus de la passerelle : aucun appel n'a eu lieu
            cycle.llm_calls -= 1
            cycle.stop = f"budget_stop:{exc}"
            break
        except InvalidModelOutput as exc:
            status, error = "invalid_output", str(exc)
        except TimeoutError as exc:
            status, error = "timeout", str(exc)
        except (LLMUnavailable, ConnectionError, OSError) as exc:
            status, error = "error", str(exc)
        if response is not None and response.stop_reason == "refusal":
            status = "refusal"
        cycle.answered |= status not in ("error", "timeout")   # refus ou réponse invalide : il a lu le contexte
        latency = int((time.monotonic() - t0) * 1000)
        if gateway:                                            # coût mesuré et engagé hors de Fred
            charge = getattr(llm, "last_charge", None) or {}
            actual = Money(micros=int(charge.get("cost_micros") or 0), currency=charge.get("currency") or "EUR")
            reservation = charge.get("reservation_id")
        else:
            actual = pricing.cost(model, response.usage) if response else ceiling   # sans usage connu : prudence
        call_id = _log_call(rt, cycle, actor, request, response, choice, status, actual, reservation, latency, error)
        if not gateway:
            rt.budget.commit(conn, reservation, actual, llm_call_id=call_id)
        if rt.lease_lost.is_set():
            raise LeaseLost("bail perdu pendant l'appel")
        truncated = response is not None and response.stop_reason == "max_tokens"
        if status == "invalid_output" or truncated:
            if not cycle.corrective_used:                                           # une relance corrective au plus
                cycle.corrective_used = True
                journal.emit(conn, "invalid_output", {"error": (error or "réponse tronquée")[:500], "retry": True},
                             actor="llm", **_ids(task, actor))
                cycle.conversation.append({"role": "user", "content": "Sortie rejetée par le noyau : "
                                           f"{(error or 'réponse tronquée')[:300]}. Réponds avec des appels "
                                           "d'outils conformes au schéma."})
                continue
            journal.emit(conn, "invalid_output", {"error": (error or "réponse tronquée")[:500], "retry": False},
                         actor="llm", **_ids(task, actor))
            higher = escalation(rt, cycle, choice, "sortie invalide après relance")
            if higher is not None:                      # une seule escalade ; aucune relance de plus ensuite
                cycle.conversation.append({"role": "user", "content": "[noyau] Sortie toujours invalide : un "
                                           "autre modèle reprend. Réponds avec des appels d'outils conformes "
                                           "au schéma."})
                choice = higher
                continue
            cycle.stop = "error:invalid_output_after_retry"
            break
        if status in ("error", "timeout"):                     # panne du fournisseur : modèle de secours autorisé
            cycle.down_models.add(choice.model_key)
            nxt = _next_choice(rt, cycle)
            journal.emit(conn, "provider_failure", {"model_key": choice.model_key, "provider": choice.provider,
                                                    "status": status, "error": (error or "")[:300],
                                                    "fallback": nxt.model_key if nxt else None},
                         actor="kernel", **_ids(task, actor))
            if nxt is None:
                cycle.stop = "error:llm_unavailable"
                break
            choice = nxt
            continue
        if status == "refusal":
            cycle.stop = "refusal"
            break
        cycle.conversation.append({"role": "assistant", "text": response.text,
                                   "tool_calls": [c.model_dump() for c in response.tool_calls]})
        if response.text:
            cycle.summary = response.text[:1000]
        if not response.tool_calls:
            break
        for call in response.tool_calls:
            if cycle.tool_calls >= max_tools:
                cycle.stop = "limit:max_tool_calls"
                break
            cycle.tool_calls += 1
            late = time.monotonic() - started > max_secs and rt.registry.has_effect(call.tool)
            result = execute(rt, call, cycle, actor, late=late)
            cycle.conversation.append({"role": "tool", "call_id": call.call_id, "tool": call.tool,
                                       "result": result.model_dump(mode="json")})
        if cycle.stop or rt.env.finished:
            break


# ---------------------------------------------------------------------------
# Ouverture, clôture, suite
# ---------------------------------------------------------------------------

def _outcome(rt: Any, cycle: Cycle) -> CycleOutcome:
    stop = cycle.stop or ""
    if stop == "paused":
        return CycleOutcome.PAUSED
    if stop.startswith("budget_stop"):
        return CycleOutcome.BUDGET_STOP
    if cycle.evidence:
        return CycleOutcome.PROGRESS
    if stop.startswith("error") or stop in ("safety_trip", "lease_lost"):
        return CycleOutcome.ERROR
    if rt.env.finished and rt.env.rest_minutes is not None:
        return CycleOutcome.REST
    return CycleOutcome.NO_PROGRESS


def _settle_and_close(rt: Any, cycle: Cycle) -> int:
    """Clôt l'enveloppe ; une réservation restée ouverte (erreur du noyau) est engagée au montant réservé."""
    return tasks.settle_envelope(rt.conn, rt.budget, cycle.envelope_id, "engagé au montant réservé (cycle interrompu)")


def run_cycle(rt: Any, task: dict[str, Any]) -> CycleOutcome | None:
    """Exécute un cycle de la tâche réclamée ; renvoie None si le scheduler l'a reportée."""
    if task["kind"] != "mandate":
        return _run_cycle(rt, task, None)
    mandate = rt.delegation.for_task(task["id"])
    if mandate is None:                                 # jamais créé par mandate_create : rien à exécuter
        tasks.finish(rt.conn, task["id"], rt.worker_id, "failed", last_error="tâche de mandat sans mandat actif")
        return None
    with journal.mandate_scope(mandate.id, mandate.depth):
        return _run_cycle(rt, task, mandate)


def _run_cycle(rt: Any, task: dict[str, Any], mandate: Mandate | None) -> CycleOutcome | None:
    conn, cfg = rt.conn, rt.cfg
    verdict = scheduler.may_open_cycle(conn, cfg, task)
    if not verdict.may_open:
        run_after = verdict.run_after or db_now(conn) + timedelta(minutes=10)
        if rt.delegation.holding():                     # dépense du jour surestimée tant qu'un mandat est actif
            run_after = min(run_after, db_now(conn) + HELD_RETRY)
        tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, run_after, task["stagnant_cycles"],
                                  task["needs_review"], cycle_ran=False)
        journal.emit(conn, "cycle_deferred", {"reason": verdict.reason, "run_after": run_after}, **_ids(task))
        return None
    actor = ActorContext(trace_id=uuid4(), task_id=task["id"], root_task_id=task["root_id"], depth=task["depth"])
    if mandate is not None:
        actor.mandate_id, actor.capabilities = mandate.id, mandate.capabilities
        actor.tainted = rt.delegation.tainted(mandate)            # vaut pour tout le mandat, pas pour un seul cycle
    per_cycle = int(snap.limits(conn).get("llm_api", {}).get("per_cycle_eur_micros") or 0)
    amount = per_cycle
    if mandate is not None:
        amount = min(per_cycle, rt.delegation.remaining(mandate))
        if amount < stages.min_remaining(cfg):
            rt.delegation.give_up(mandate)
            return CycleOutcome.BUDGET_STOP
    stage_bound = False
    if task["kind"] == "step" and task.get("goal_id"):  # tranche contraignante (§6.10) : l'enveloppe tient dans le reste
        st = stages.current(conn, task["goal_id"])
        if st is not None:
            if st["remaining"] < stages.min_remaining(cfg):
                now = db_now(conn)
                stages.block_if_exhausted(conn, cfg, task["goal_id"], now)
                if stages.held_by_mandates(conn, task["goal_id"]):     # le reste sera connu à la fin des mandats
                    now += HELD_RETRY
                tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, now, task["stagnant_cycles"],
                                          task["needs_review"], cycle_ran=False)
                journal.emit(conn, "cycle_deferred", {"reason": "stage_exhausted"}, **_ids(task))
                return None
            amount, stage_bound = min(per_cycle, st["remaining"]), st["remaining"] < per_cycle
    try:
        with conn.transaction():                        # ensemble : une enveloppe sans cycle ne serait jamais soldée
            envelope = rt.budget.reserve(conn, "llm_api", Money(micros=amount, currency="EUR"),
                                         ReservationKind.CYCLE_ENVELOPE, task["id"], reason="enveloppe de cycle",
                                         parent_reservation_id=mandate.budget_reservation_id if mandate else None)
            cycle_id = conn.execute(
                "INSERT INTO cycles (task_id, budget_reservation_id, tainted) VALUES (%s, %s, %s) RETURNING id",
                (task["id"], envelope, actor.tainted)).fetchone()["id"]
    except BudgetExceeded as exc:                       # plafond atteint : basse consommation, alerte, aucun appel
        if rt.delegation.holding():                     # peut-être l'enveloppe d'un mandat actif : à revoir à sa fin
            retry = db_now(conn) + HELD_RETRY
            tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, retry, task["stagnant_cycles"],
                                      task["needs_review"], cycle_ran=False)
            journal.emit(conn, "cycle_deferred", {"reason": f"enveloppe retenue par un mandat : {exc}",
                                                  "run_after": retry}, **_ids(task, actor))
            return None
        retry = _budget_retry_at(conn, str(exc))
        with conn.transaction():
            conn.execute("INSERT INTO outbox (kind, body, ref_id) VALUES ('alert', %s, %s)",
                         (f"Basse consommation : {exc}. Reprise prévue à {retry:%Y-%m-%d %H:%M}.", task["id"]))
            journal.emit(conn, "budget_stop", {"reason": str(exc), "retry_at": retry}, **_ids(task, actor))
        tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, retry, task["stagnant_cycles"],
                                  task["needs_review"], cycle_ran=False)
        return CycleOutcome.BUDGET_STOP
    cycle = Cycle(id=cycle_id, envelope_id=envelope, task=task, stage_bound=stage_bound)
    started = time.monotonic()
    rt.env.begin(cycle_id, task, mandate, started + float(cfg.limits.get("max_cycle_seconds", 300)))
    journal.emit(conn, "cycle_opened", {"cycle_id": cycle_id, "kind": task["kind"]}, **_ids(task, actor))
    try:
        if task["kind"] == "step":                      # décisions du propriétaire sur les actions de la tâche
            notes = approvals.apply_decisions(rt, cycle, actor)
            if notes:
                cycle.conversation.append({"role": "user", "content": "[noyau] Décisions du propriétaire : "
                                                                      + " ".join(notes)})
            texts, rt.env.delivered = rt.delegation.deliver(task, actor)               # résultats des mandats (phase 5)
            cycle.conversation += [{"role": "user", "content": t} for t in texts]
        cycle.memory_text = _recall_text(rt, task, actor)
        _loop(rt, cycle, actor, started)
        if cycle.answered:
            rt.delegation.mark_delivered(rt.env.delivered, actor)
        if task["kind"] == "step":
            if not cycle.stop or cycle.stop.startswith("limit:"):
                cycle.evidence += criteria.check(conn, cfg, task, cycle.id)      # critères vérifiables (§6.8)
            _verify_completion(rt, cycle, actor)
    except LeaseLost:
        cycle.stop = "lease_lost"
    except Exception as exc:  # noqa: BLE001 - un cycle n'est jamais laissé ouvert
        cycle.stop = f"error:noyau:{type(exc).__name__}: {str(exc)[:300]}"
        rt.env.complete_ok = False                      # rien ne se clôt sur une erreur du noyau
    outcome = _outcome(rt, cycle)
    summary = rt.env.finish_summary or cycle.summary or ""
    if cycle.stop:
        summary = f"[{cycle.stop}] {summary}".strip()
    with conn.transaction():
        if not tasks.lock_open_cycle(conn, cycle_id):   # bail expiré : un autre worker l'a déjà soldé
            raise LeaseLost("cycle déjà clos par la reprise d'un autre worker")
        cost = _settle_and_close(rt, cycle)
        conn.execute(
            """UPDATE cycles SET ended_at = now(), outcome = %s, llm_calls = %s, tool_calls = %s, escalations = %s,
                                 cost_eur_micros = %s, summary = %s WHERE id = %s""",
            (outcome.value, cycle.llm_calls, cycle.tool_calls, cycle.escalations, cost,
             summary[:2000].replace("\x00", "\ufffd"), cycle_id))
    journal.emit(conn, "cycle_closed", {"cycle_id": cycle_id, "outcome": outcome.value, "stop": cycle.stop,
                                        "cost_eur_micros": cost, "evidence": len(cycle.evidence)},
                 **_ids(task, actor))
    if cycle.stop == "lease_lost":                      # un worker sans bail ne conclut rien
        return outcome
    if mandate is not None:
        rt.delegation.conclude(mandate, task, cycle, outcome, rt.env)
    else:
        _conclude(rt, task, cycle, outcome)
    with journal.outside_mandate():                     # ni l'un ni l'autre ne concerne le seul mandat
        rt.delegation.watch_root(task["root_id"])       # coût cumulé de la tâche racine et de ses mandats (§3.7)
        learning.resolve_and_promote(conn)              # issues des procédures appliquées (§8.4, phase 4)
    return outcome


def _verify_completion(rt: Any, cycle: Cycle, actor: ActorContext) -> None:
    """Vérification indépendante avant clôture. Refus par défaut : un cycle arrêté par une limite est vérifié comme
    les autres ; si la vérification ne peut pas avoir lieu, la tâche reste ouverte et redemandera sa clôture."""
    conn, env, task = rt.conn, rt.env, cycle.task
    if env.complete_ok and approvals.has_pending(conn, task["id"]):       # demandée après la clôture : elle l'emporte
        env.complete_ok = False
    if not env.complete_ok or not verification.required(conn, task, env.complete_summary,
                                                               env.finish_summary or cycle.summary):
        return
    env.complete_ok = False
    blocked = cycle.stop if cycle.stop and not cycle.stop.startswith("limit:") else None
    if runtime_mode(conn) != "running" or tripped(conn):
        blocked = blocked or "Fred est en pause ou un disjoncteur est ouvert"
    if blocked:
        cycle.summary = f"Clôture reportée : vérification indépendante impossible ({blocked})"[:1000]
    else:
        verdict = verification.run(rt, cycle, actor)
        if not verdict.given:                           # panne ou budget : ce n'est pas un rejet, rien à escalader
            cycle.summary = f"Clôture reportée : {verdict.reason}"[:1000]
            env.finish_summary = cycle.summary
            return
        conn.execute("UPDATE tasks SET payload = payload || %s WHERE id = %s",
                     (jsonb({"verification": {"passed": verdict.passed, "reason": verdict.reason[:1000]}}), task["id"]))
        env.complete_ok = verdict.passed
        if verdict.passed:
            return
        cycle.summary = f"Clôture refusée par la vérification indépendante : {verdict.reason}"[:1000]
    env.finish_summary = cycle.summary


def _recall_text(rt: Any, task: dict[str, Any], actor: ActorContext) -> str:
    """Couche 5 du contexte (§9.1) : rappel plein texte, une fois par cycle, sous le budget du profil."""
    conn = rt.conn
    if not rt.cfg.section("memory").get("recall_enabled", True):       # bras « sans mémoire » de la mesure
        return ""
    parts = [task.get("title") or "", str((task.get("payload") or {}).get("instructions") or "")]
    if task.get("goal_id") and rt.env.mandate is None:
        g = conn.execute("SELECT title FROM goals WHERE id = %s", (task["goal_id"],)).fetchone()
        parts.append(g["title"] if g else "")
    query = " ".join(p for p in parts if p)[:1000]
    if not query.strip():
        return ""
    # souvenirs d'origine externe : jamais d'office (recall_memory les donne et contamine le cycle), sauf mandat
    scope = {"include_external": False, **memory_recall.mandate_filter(rt.env.mandate, task)}
    res = memory_recall.recall(conn, rt.cfg, query, profile=task.get("profile") or "planning", actor=actor, **scope)
    if any(i.provenance == "external" for i in res.items):
        executions.contaminate(conn, actor)
    if res.items:
        journal.emit(conn, "memory_recalled", {"query": query[:200], "refs": res.refs[:20], "tokens": res.tokens},
                     **_ids(task, actor))
    return memory_recall.render(res)


def _budget_retry_at(conn: psycopg.Connection, reason: str) -> Any:
    if "mensuel" in reason or "globale" in reason:
        sql = "SELECT date_trunc('month', now()) + interval '1 month' AS t"
    elif "journalier" in reason:
        sql = "SELECT date_trunc('day', now()) + interval '1 day' AS t"
    else:
        sql = "SELECT now() + interval '10 minutes' AS t"
    return conn.execute(sql).fetchone()["t"]


def _conclude(rt: Any, task: dict[str, Any], cycle: Cycle, outcome: CycleOutcome) -> None:
    conn, cfg, env = rt.conn, rt.cfg, rt.env
    now = db_now(conn)
    budget_retry = _budget_retry_at(conn, cycle.stop or "") if outcome == CycleOutcome.BUDGET_STOP else None
    kind = task["kind"]

    if kind == "review":
        if outcome in (CycleOutcome.PAUSED, CycleOutcome.BUDGET_STOP):
            tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, budget_retry or now, task["stagnant_cycles"],
                                      False, cycle_ran=True)
            return
        report = balance.report(conn, cfg)
        if report["justification_required"] and not env.balance_justified:
            journal.emit(conn, "balance_unjustified", {"flags": report["flags"], "shares": report["shares"]},
                         **_ids(task))
            guards.alert(conn, cfg, f"Répartition entre les trois objectifs non justifiée en revue ({now:%Y-%m-%d}) "
                                    "— voir fred status.", ref_id=task["id"])
        minutes = scheduler.review_delay_minutes(cfg, env.rest_minutes, continuity.low_consumption(conn))
        tasks.close_review_and_schedule_next(conn, task["id"], rt.worker_id, minutes * 60)
        journal.emit(conn, "review_closed", {"next_in_minutes": minutes}, **_ids(task))
        return

    if kind == "first_start":
        ok, reasons = first_start.check(conn, cfg, task)
        if ok:
            with conn.transaction():
                if not tasks.finish(conn, task["id"], rt.worker_id, "succeeded"):
                    raise LeaseLost("bail perdu : first_start non clôturée")
                delay = int(cfg.scheduler.get("review_default_minutes", 60))
                tasks.schedule_open_review(conn, now + timedelta(minutes=delay), advance_only=False)
                journal.emit(conn, "first_start_succeeded", {"next_review_in_minutes": delay}, **_ids(task))
            experiences.build(conn, task["id"])
            return
        done = first_start.cycles_done(conn, task["id"])
        exhausted = done >= int(cfg.first_start.get("max_cycles", 2))
        if outcome in (CycleOutcome.PAUSED, CycleOutcome.BUDGET_STOP) and not exhausted:
            tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, budget_retry or now, 0, False, cycle_ran=True)
            return
        if exhausted or cycle.stop == "error:invalid_output_after_retry":
            delay = int(cfg.first_start.get("failure_review_delay_minutes", 60))
            with conn.transaction():
                if not tasks.finish(conn, task["id"], rt.worker_id, "failed", last_error="; ".join(reasons)):
                    raise LeaseLost("bail perdu : first_start non clôturée")
                conn.execute("INSERT INTO outbox (kind, body, ref_id) VALUES ('alert', %s, %s)",
                             ("Premier démarrage en échec : " + "; ".join(reasons), task["id"]))
                journal.emit(conn, "continuity_signal", {"signal": "other", "severity": "medium",
                                                         "source": "first_start",
                                                         "description": "premier démarrage en échec",
                                                         "reasons": reasons}, **_ids(task))
                tasks.schedule_open_review(conn, now + timedelta(minutes=delay), advance_only=False)
            experiences.build(conn, task["id"])
            return
        tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, now, 0, False, cycle_ran=True)
        return

    if cycle.stop == "error:llm_unavailable":           # aucun modèle autorisé ne répond : report, sans pénalité
        retry = now + timedelta(minutes=int(cfg.section("routing").get("provider_retry_minutes", 15)))
        with conn.transaction():
            tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, retry, task["stagnant_cycles"],
                                      task["needs_review"], cycle_ran=True)
            journal.emit(conn, "task_postponed", {"reason": "llm_unavailable", "run_after": retry}, **_ids(task))
        return
    if env.complete_ok:
        with conn.transaction():
            if not tasks.finish(conn, task["id"], rt.worker_id, "succeeded"):
                raise LeaseLost("bail perdu : tâche non clôturée")
            journal.emit(conn, "task_succeeded", {"summary": (env.complete_summary or "")[:500]}, **_ids(task))
        experiences.build(conn, task["id"])
        stages.block_if_exhausted(conn, cfg, task.get("goal_id"), now)
        return
    if (outcome == CycleOutcome.BUDGET_STOP and cycle.stage_bound and cycle.llm_calls == 0
            and "dépassée" in (cycle.stop or "")        # enveloppe trop petite, et non un autre refus de la base
            and stages.block_if_exhausted(conn, cfg, task.get("goal_id"), now, unusable=True)):
        tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, now, task["stagnant_cycles"], task["needs_review"],
                                  cycle_ran=True)        # reste de tranche inférieur à un seul appel : à réévaluer
        return
    if approvals.has_pending(conn, task["id"]):         # la tâche attend le propriétaire ; les autres avancent
        with conn.transaction():
            if not tasks.park_waiting_approval(conn, task["id"], rt.worker_id):
                raise LeaseLost("bail perdu : tâche non mise en attente")
            journal.emit(conn, "task_waiting_approval", {}, **_ids(task))
        stages.block_if_exhausted(conn, cfg, task.get("goal_id"), now)
        return
    waiting = rt.delegation.awaited(task["id"], env.delivered)
    if waiting and not cycle.evidence and outcome in (CycleOutcome.REST, CycleOutcome.BUDGET_STOP):
        outcome = CycleOutcome.NO_PROGRESS              # ni repos ni report : la tâche repart dès la fin du mandat
    nxt = scheduler.next_after_cycle(cfg, task, outcome, env.rest_minutes, now, budget_retry)
    if waiting:                                         # reprise dès la fin des mandats ; stagnation et revue comptent
        nxt.run_after = now
    with conn.transaction():
        tasks.requeue_after_cycle(conn, task["id"], rt.worker_id, nxt.run_after, nxt.stagnant_cycles,
                                  nxt.needs_review, cycle_ran=True)
        if nxt.needs_review:
            tasks.schedule_open_review(conn, now, advance_only=True)
        if waiting:                                     # journal en dernier : même ordre de verrous partout
            journal.emit(conn, "task_waiting_mandates", {"mandates": waiting}, **_ids(task))
        if nxt.needs_review:
            journal.emit(conn, "task_needs_review", {"reason": nxt.reason}, **_ids(task))
    stages.block_if_exhausted(conn, cfg, task.get("goal_id"), now)
