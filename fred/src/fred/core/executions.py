"""Exécution d'un appel d'outil (§6.4 `execute`, §6.5) : politique, approbation, idempotence, issue inconnue.

- La proposition (outil, arguments, prédiction) est persistée AVANT toute décision ou tout effet.
- Effet externe non idempotent : clé d'idempotence calculée par le noyau sur (tâche, outil, arguments) ;
  la même requête retrouve son exécution au lieu d'en créer une seconde (AT-09), et la clé est transmise
  au canal. Une issue incertaine (délai, coupure, crash) donne `unknown` : jamais de répétition automatique,
  le propriétaire tranche (AT-03).
- Approbation (§7.3) : la demande ne bloque pas la boucle ; la tâche attendra la décision. L'action
  approuvée est exécutée telle quelle, après une nouvelle évaluation de la politique (AT-14).
- Outil payant : réservation vérifiée par la base avant de déranger le propriétaire, puis réservation
  réelle au moment d'agir ; budget insuffisant : refus, aucune dépense (AT-07).
"""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

import psycopg
from psycopg import errors as pgerr
from pydantic import ValidationError

from .. import journal
from ..contracts import ActorContext, Decision, EffectClass, EvidenceKind, ProgressEvidence, ReservationKind, ToolCallRequest, ToolResult
from ..db import dumps, jsonb, storable
from ..errors import BudgetExceeded, LeaseLost
from . import guards, tasks

EXTERNAL = (EffectClass.EXTERNAL_WRITE, EffectClass.FINANCIAL)
UNCERTAIN_ERRORS = (TimeoutError, ConnectionError, OSError)


def _ids(task: dict[str, Any], actor: ActorContext | None = None) -> dict[str, Any]:
    return {"task_id": task["id"], "root_task_id": task.get("root_id"),
            "trace_id": actor.trace_id if actor else None}


def args_hash(arguments: dict[str, Any]) -> str:
    core = {k: v for k, v in arguments.items() if k not in ("reason", "expected_result")}
    return hashlib.sha256(dumps(core).encode("utf-8")).hexdigest()


def _deny(conn: psycopg.Connection, execution: UUID, reason: str) -> None:
    conn.execute("UPDATE tool_executions SET state = 'denied', policy_reason = %s, finished_at = now() "
                 "WHERE id = %s", (reason[:1000], execution))


def _short(result_ref: str | None) -> Any:
    return (result_ref or "")[:500]


def _replay(conn: psycopg.Connection, task: dict[str, Any], actor: ActorContext, previous: dict[str, Any],
            tool: str) -> ToolResult:
    """Même requête externe, même clé : on renvoie l'exécution existante, sans nouvel effet."""
    journal.emit(conn, "tool_idempotent_replay", {"tool": tool, "execution_id": previous["id"],
                                                  "state": previous["state"]}, **_ids(task, actor))
    state = previous["state"]
    base = {"execution_id": str(previous["id"]), "idempotency_key": previous["idempotency_key"]}
    if state == "succeeded":
        return ToolResult(status="succeeded", data={**base, "message": "déjà exécutée : aucun second envoi",
                                                    "result": _short(previous["result_ref"])})
    if state == "unknown":
        msg = previous["resolution"] or "issue inconnue : aucune répétition automatique ; le propriétaire vérifie"
        return ToolResult(status="unknown", error_code="irreversible_unknown", data={**base, "message": msg})
    if state == "waiting_approval":
        return ToolResult(status="failed", error_code="pending_approval",
                          data={**base, "message": "déjà soumise au propriétaire : la tâche attend sa décision"})
    return ToolResult(status="failed", error_code="in_progress", data={**base, "message": f"exécution {state}"})


def _external_key(conn: psycopg.Connection, task: dict[str, Any], tool: Any, ahash: str) -> tuple[str, dict | None]:
    """Clé stable pour un effet externe ; une nouvelle tentative n'est possible qu'après refus ou échec net."""
    base = "ext:" + hashlib.sha256(f"{task['id']}|{tool.name}|{tool.version}|{ahash}".encode()).hexdigest()[:40]
    rows = conn.execute(
        """SELECT id, state, idempotency_key, result_ref, resolution FROM tool_executions
           WHERE idempotency_key LIKE %s ORDER BY created_at DESC""", (base + ":%",)).fetchall()
    if rows and rows[0]["state"] not in ("denied", "failed"):
        return rows[0]["idempotency_key"], rows[0]
    return f"{base}:{len(rows) + 1}", None


def dry_run_budget(rt: Any, task: dict[str, Any], category: str, amount: Any) -> str | None:
    """Vérifie par la base qu'une dépense serait acceptée, sans rien inscrire (transaction annulée)."""
    conn = rt.conn
    try:
        with conn.transaction():
            rt.budget.reserve(conn, category, amount, ReservationKind.EXPENSE, task["id"], reason="vérification")
            raise psycopg.Rollback()
    except BudgetExceeded as exc:
        return str(exc)
    return None


def contaminate(conn: psycopg.Connection, actor: ActorContext) -> None:
    """Du contenu externe est entré dans le contexte : le cycle est contaminé, un sous-agent l'est jusqu'à sa fin."""
    if not actor.tainted:
        actor.tainted = True
        conn.execute("UPDATE cycles SET tainted = true WHERE task_id = %s AND ended_at IS NULL", (actor.task_id,))
        if actor.mandate_id is not None:
            conn.execute("SELECT mandate_taint(%s)", (actor.mandate_id,))


def execute(rt: Any, call: ToolCallRequest, cycle: Any, actor: ActorContext, late: bool = False) -> ToolResult:
    """`late` : le temps du cycle est écoulé, l'action est inscrite mais refusée ; le cycle suivant la verra."""
    conn, task = rt.conn, cycle.task
    tool = rt.registry.get(call.tool)
    if tool is None:                                    # registre fermé : erreur structurée, pas d'exception
        journal.emit(conn, "tool_unknown", {"tool": call.tool[:200]}, actor="llm", **_ids(task, actor))
        return ToolResult(status="failed", error_code="unknown_tool",
                          data={"message": f"outil inconnu : {call.tool[:200]}"})
    if storable(call.arguments) != dumps(call.arguments):       # octet nul ou demi-caractère : rien à en faire
        journal.emit(conn, "tool_invalid_arguments", {"tool": tool.name, "errors": ["caractère illisible"]},
                     actor="llm", **_ids(task, actor))
        return ToolResult(status="failed", error_code="invalid_arguments",
                          data={"message": "arguments refusés : octet nul ou caractère incomplet"})
    try:
        args = tool.input_model.model_validate(call.arguments)
    except ValidationError as exc:
        errors = [f"{e['type']}:{'.'.join(map(str, e['loc']))}" for e in exc.errors()]
        journal.emit(conn, "tool_invalid_arguments", {"tool": tool.name, "errors": errors}, actor="llm",
                     **_ids(task, actor))
        return ToolResult(status="failed", error_code="invalid_arguments",
                          data={"message": "arguments rejetés par le schéma", "errors": errors})
    ahash = args_hash(call.arguments)
    external = tool.effect in EXTERNAL and not tool.idempotent
    if external:
        key, previous = _external_key(conn, task, tool, ahash)
        if previous is not None:
            return _replay(conn, task, actor, previous, tool.name)
    else:
        key = f"{cycle.id}:{cycle.llm_calls}:{call.call_id}"
    execution = conn.execute(
        """INSERT INTO tool_executions (cycle_id, task_id, tool, tool_version, effect_class, arguments, args_hash,
                                        idempotency_key, expected_result, state)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'proposed') RETURNING id""",
        (cycle.id, task["id"], tool.name, tool.version, tool.effect.value, jsonb(call.arguments), ahash,
         key, args.expected_result)).fetchone()["id"]

    def denied(reason: str, code: str = "denied", event: str = "policy_denied") -> ToolResult:
        _deny(conn, execution, reason)
        journal.emit(conn, event, {"tool": tool.name, "effect": tool.effect.value, "reason": reason,
                                   "execution_id": execution}, **_ids(task, actor))
        return ToolResult(status="failed", error_code=code, data={"message": reason})

    if late:
        rt.env.postponed = True
        return denied("temps du cycle écoulé : action non lancée, à reprendre au cycle suivant", code="cycle_time",
                      event="tool_postponed")
    # pour un sous-agent, c'est la politique qui répond (capacités du mandat), avec un motif explicite
    if tool.kinds is not None and task["kind"] not in tool.kinds and task["kind"] != "mandate":
        return denied(f"outil réservé aux tâches de type {', '.join(tool.kinds)}", code="not_applicable",
                      event="tool_not_applicable")
    verdict = rt.policy.evaluate(conn, tool, actor)     # refus par défaut ; vérifié au moment d'agir
    if verdict.decision == Decision.DENY:
        return denied(verdict.reason)
    if not external:
        repeated = conn.execute(
            """SELECT 1 FROM tool_executions WHERE task_id = %s AND tool = %s AND args_hash = %s
               AND state = 'succeeded' AND id <> %s LIMIT 1""", (task["id"], tool.name, ahash, execution)).fetchone()
        if repeated and not tool.idempotent:
            return denied("répétition : action déjà réalisée", code="repetition", event="tool_repetition_denied")
    cost = tool.cost(args)
    if cost is not None:
        problem = dry_run_budget(rt, task, cost[0], cost[1])
        if problem:
            return denied(f"budget insuffisant pour cette action : {problem}", code="budget", event="budget_denied")
    if verdict.decision == Decision.NEEDS_APPROVAL:
        return _request_approval(rt, task, actor, tool, execution, call, denied)
    return run(rt, tool, args, execution, key, cycle, actor, permission_id=verdict.permission_id,
               reason=verdict.reason, cost=cost)


def _request_approval(rt: Any, task: dict[str, Any], actor: ActorContext, tool: Any, execution: UUID,
                      call: ToolCallRequest, denied: Any) -> ToolResult:
    conn, cfg = rt.conn, rt.cfg
    conn.execute("UPDATE tool_executions SET state = 'waiting_approval', policy_reason = %s WHERE id = %s",
                 ("approbation du propriétaire requise", execution))
    proposal = str(call.arguments.get("reason", ""))[:1000]
    try:
        request = conn.execute("SELECT approval_request_create(%s, %s) AS id",
                               (execution, proposal)).fetchone()["id"]
    except pgerr.RaiseException as exc:
        reason = exc.diag.message_primary or str(exc)
        if reason.startswith("carence"):
            guards.alert(conn, cfg, f"Demande reformulée bloquée ({tool.name}) : {reason}", ref_id=execution)
        return denied(reason, code="approval_refused", event="approval_request_refused")
    shown = {k: v for k, v in call.arguments.items() if k not in ("reason", "expected_result")}
    guards.alert(conn, cfg, f"Approbation demandée pour {tool.name} : {dumps(shown)[:600]} — motif de Fred : "
                            f"{proposal[:300]} (voir : fred approvals)", ref_id=request, kind="approval_request")
    journal.emit(conn, "approval_requested", {"request_id": request, "execution_id": execution, "tool": tool.name},
                 **_ids(task, actor))
    return ToolResult(status="failed", error_code="pending_approval",
                      data={"message": "approbation demandée au propriétaire : la tâche attendra sa décision, "
                                       "les autres continuent", "approval_id": str(request)})


def run(rt: Any, tool: Any, args: Any, execution: UUID, key: str, cycle: Any, actor: ActorContext, *,
        permission_id: UUID | None, reason: str, cost: tuple[str, Any] | None,
        approval_id: UUID | None = None) -> ToolResult:
    """Effet proprement dit : bail, dépense, approbation consommée, état écrit avant l'effet."""
    conn, task = rt.conn, cycle.task
    if rt.lease_lost.is_set() or not tasks.lease_held(conn, task["id"], rt.worker_id):
        _deny(conn, execution, "bail perdu")
        raise LeaseLost("bail perdu avant l'effet")
    reservation = None
    if cost is not None:
        try:
            reservation = rt.budget.reserve(conn, cost[0], cost[1], ReservationKind.EXPENSE, task["id"],
                                            reason=f"{tool.name}, exécution {execution}")
        except BudgetExceeded as exc:
            _deny(conn, execution, f"budget insuffisant : {exc}")
            journal.emit(conn, "budget_denied", {"tool": tool.name, "reason": str(exc)}, **_ids(task, actor))
            return ToolResult(status="failed", error_code="budget", data={"message": f"budget insuffisant : {exc}"})
    if approval_id is not None:
        try:
            conn.execute("SELECT approval_consume(%s, %s)", (approval_id, execution))
        except pgerr.RaiseException as exc:
            if reservation:
                rt.budget.release(conn, reservation)
            msg = exc.diag.message_primary or str(exc)
            _deny(conn, execution, msg)
            journal.emit(conn, "approval_invalid", {"execution_id": execution, "reason": msg}, **_ids(task, actor))
            return ToolResult(status="failed", error_code="approval_invalid", data={"message": msg})
    conn.execute("UPDATE tool_executions SET state = 'running', started_at = now(), permission_id = %s, "
                 "policy_reason = %s WHERE id = %s", (permission_id, reason, execution))
    rt.env.current_execution = {"id": execution, "idempotency_key": key}
    uncertain = tool.effect in EXTERNAL and not tool.idempotent
    try:
        result = tool.run(args, actor)
    except psycopg.Error as exc:
        result = ToolResult(status="failed", error_code="db_refused",
                            data={"message": (getattr(exc.diag, "message_primary", None) or str(exc))[:500]})
    except UNCERTAIN_ERRORS as exc:
        if uncertain:                                   # ne jamais supposer que rien ne s'est passé
            result = ToolResult(status="unknown", error_code="irreversible_unknown",
                                data={"message": f"issue inconnue ({type(exc).__name__}) : aucune répétition "
                                                 "automatique ; le propriétaire vérifie"})
        else:
            result = ToolResult(status="failed", error_code="retryable", data={"message": str(exc)[:500]})
    except Exception as exc:  # noqa: BLE001 - un outil ne fait jamais tomber la boucle
        if uncertain:
            result = ToolResult(status="unknown", error_code="irreversible_unknown",
                                data={"message": f"issue inconnue ({type(exc).__name__}: {str(exc)[:200]})"})
        else:
            result = ToolResult(status="failed", error_code="tool_error", data={"message": str(exc)[:500]})
    finally:
        rt.env.current_execution = None
    if reservation is not None:
        if result.status == "failed":
            rt.budget.release(conn, reservation)
        else:                                           # unknown : engagé au réservé, par prudence
            rt.budget.commit(conn, reservation, result.cost or cost[1], reason=f"{tool.name} : {result.status}")
    conn.execute("UPDATE tool_executions SET state = %s, result_ref = %s, finished_at = now() WHERE id = %s",
                 (result.status, dumps(result.data)[:2000] if result.data else None, execution))
    if result.status == "unknown":
        guards.alert(conn, rt.cfg, f"Issue inconnue pour {tool.name} (exécution {execution}) : vérifiez l'effet "
                                   "puis tranchez avec fred resolve.", ref_id=execution, kind="blocker")
        journal.emit(conn, "execution_unknown", {"tool": tool.name, "execution_id": execution},
                     **_ids(task, actor))
    for ev in (result.data or {}).get("evidence", []):
        row = conn.execute(
            """INSERT INTO progress_evidence (task_id, cycle_id, kind, fingerprint, ref)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT (task_id, fingerprint) DO NOTHING RETURNING id""",
            (task["id"], cycle.id, ev["kind"], ev["fingerprint"], ev["ref"])).fetchone()
        if row:                                         # une preuve déjà vue ne compte pas deux fois
            cycle.evidence.append(ProgressEvidence(kind=EvidenceKind(ev["kind"]), fingerprint=ev["fingerprint"],
                                                   ref=ev["ref"]))
    journal.emit(conn, "tool_executed", {"tool": tool.name, "status": result.status, "error_code": result.error_code,
                                         "execution_id": execution}, actor="tool", **_ids(task, actor))
    if result.untrusted_content:
        contaminate(conn, actor)
    return result
