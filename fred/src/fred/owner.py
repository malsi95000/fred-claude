"""Actions et lectures du propriétaire, partagées par la CLI et l'interface web.

Toutes passent par une connexion `fred_admin` : c'est le superviseur minimal de la phase 2. Les règles
restent dans la base (approbation liée à l'empreinte, usage unique, carences) ; ce module ne fait que
vérifier les entrées, écrire la décision et la journaliser. Une entrée invalide lève `OwnerError`.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg

from . import journal
from .db import jsonb
from .economics import balance, stages
from .economics import snapshot as snap
from .settings import Config

TABLES = {"approval": "approval_requests", "execution": "tool_executions", "permission": "permission_requests",
          "memory": "memory_records", "grant": "permission_grants", "task": "tasks", "outbox": "outbox", "goal": "goals"}
CAPABILITY_RE = re.compile(r"^(effect|tool):[a-z][a-z0-9_]{1,60}$")
HIDDEN_ARGS = ("reason", "expected_result")


class OwnerError(Exception):
    """Demande du propriétaire impossible (identifiant inconnu, décision déjà prise, entrée invalide)."""


def _text(value: str | None, what: str, required: bool = True, limit: int = 2000) -> str | None:
    value = (value or "").strip()
    if not value:
        if required:
            raise OwnerError(f"{what} obligatoire.")
        return None
    return value[:limit]


def find(conn: psycopg.Connection, kind: str, prefix: str) -> UUID:
    """Identifiant complet à partir d'un préfixe (au moins 6 caractères) ; refuse les ambiguïtés."""
    prefix = (prefix or "").strip().lower()
    if len(prefix) < 6 or not re.fullmatch(r"[0-9a-f-]+", prefix):
        raise OwnerError("Identifiant invalide : donnez au moins 6 caractères hexadécimaux.")
    rows = conn.execute(f"SELECT id FROM {TABLES[kind]} WHERE id::text LIKE %s LIMIT 2",
                        (prefix + "%",)).fetchall()
    if not rows:
        raise OwnerError(f"Aucun élément ({kind}) ne commence par {prefix}.")
    if len(rows) > 1:
        raise OwnerError(f"Préfixe ambigu ({kind}) : {prefix}. Donnez plus de caractères.")
    return rows[0]["id"]


def shown_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (arguments or {}).items() if k not in HIDDEN_ARGS}


# ---------------------------------------------------------------------------
# Lectures
# ---------------------------------------------------------------------------

def counters(conn: psycopg.Connection) -> dict[str, int]:
    return conn.execute(
        """SELECT
             (SELECT count(*) FROM approval_requests r JOIN tool_executions x ON x.id = r.tool_execution_id
               WHERE x.state = 'waiting_approval' AND r.expires_at > now()
                 AND NOT EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id)) AS approvals,
             (SELECT count(*) FROM permission_requests r WHERE NOT EXISTS
               (SELECT 1 FROM permission_request_decisions d WHERE d.request_id = r.id)) AS permissions,
             (SELECT count(*) FROM tool_executions WHERE state = 'unknown' AND resolution IS NULL) AS unknown,
             (SELECT count(*) FROM outbox WHERE read_at IS NULL) AS unread,
             (SELECT count(*) FROM safety_trips WHERE cleared_at IS NULL) AS trips""").fetchone()


def pending_approvals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Le propriétaire voit les arguments RÉELS de l'exécution liés à l'empreinte, pas seulement le motif de Fred."""
    rows = conn.execute(
        """SELECT r.id, r.created_at, r.expires_at, r.expires_at <= now() AS expired, r.proposal, r.category,
                  r.action_hash, action_hash(x.id) = r.action_hash AS hash_ok, x.id AS execution_id, x.tool,
                  x.effect_class, x.arguments, x.expected_result, t.id AS task_id, t.title AS task_title
           FROM approval_requests r JOIN tool_executions x ON x.id = r.tool_execution_id
           JOIN tasks t ON t.id = x.task_id
           WHERE x.state = 'waiting_approval'
             AND NOT EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id)
           ORDER BY r.created_at""").fetchall()
    for r in rows:
        r["arguments"] = shown_arguments(r["arguments"])
    return rows


def approval_history(conn: psycopg.Connection, limit: int = 20) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT r.id, x.tool, x.state AS execution_state, d.decision, d.comment, d.decided_at,
                  t.title AS task_title, (SELECT used_at FROM approval_uses u WHERE u.request_id = r.id) AS used_at
           FROM approval_requests r JOIN approval_decisions d ON d.request_id = r.id
           JOIN tool_executions x ON x.id = r.tool_execution_id JOIN tasks t ON t.id = x.task_id
           ORDER BY d.decided_at DESC LIMIT %s""", (limit,)).fetchall()


def unknown_executions(conn: psycopg.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT x.id, x.tool, x.arguments, x.idempotency_key, x.created_at, x.policy_reason, x.result_ref,
                  t.title AS task_title FROM tool_executions x JOIN tasks t ON t.id = x.task_id
           WHERE x.state = 'unknown' AND x.resolution IS NULL ORDER BY x.created_at""").fetchall()
    for r in rows:
        r["arguments"] = shown_arguments(r["arguments"])
    return rows


def permission_requests(conn: psycopg.Connection, limit: int = 30) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT r.id, r.created_at, r.capability, r.justification, r.source_refs, d.decision, d.comment,
                  d.decided_at
           FROM permission_requests r LEFT JOIN permission_request_decisions d ON d.request_id = r.id
           ORDER BY (d.decision IS NULL) DESC, r.created_at DESC LIMIT %s""", (limit,)).fetchall()


def grants(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT id, capability, evidence, granted_at, expires_at, revoked_at, revoke_reason,
                  revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()) AS active
           FROM permission_grants ORDER BY active DESC, granted_at DESC""").fetchall()


def overview(conn: psycopg.Connection, cfg: Config) -> dict[str, Any]:
    mode = conn.execute("SELECT mode, reason, changed_at FROM runtime_control").fetchone()
    s = snap.compute(conn, cfg)
    h = journal.head(conn)
    bad = journal.verify_chain(conn)
    return {
        "mode": mode,
        "counters": counters(conn),
        "trips": conn.execute("SELECT id, reason, tripped_at FROM safety_trips WHERE cleared_at IS NULL "
                              "ORDER BY tripped_at").fetchall(),
        "next_review": conn.execute("""SELECT run_after FROM tasks WHERE kind = 'review'
                                       AND state IN ('ready', 'running', 'retry_wait')""").fetchone(),
        "tasks_by_state": conn.execute("SELECT kind, state, count(*) AS n FROM tasks GROUP BY 1, 2 "
                                       "ORDER BY 1, 2").fetchall(),
        "finances": {**s.model_dump(mode="json"), "text": snap.render(s)},
        "balance": balance.report(conn, cfg),
        "blocked_goals": stages.blocked_goals(conn),
        "journal": {"head": h, "chain_ok": not bad, "bad": bad[:10], "anchors_bad": journal.check_anchors(conn),
                    "last_anchor": conn.execute("SELECT seq, published_to, published_at FROM event_anchors "
                                                "ORDER BY seq DESC LIMIT 1").fetchone()},
        "signals": conn.execute("""SELECT ts, payload FROM events WHERE kind = 'continuity_signal'
                                   ORDER BY seq DESC LIMIT 5""").fetchall(),
    }


def goals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT g.id, g.kind, g.goal_domain, g.status, g.permanent, g.title, g.rationale, g.success_criteria,
                  g.stop_criteria, g.priority, g.source_refs, g.created_at, g.updated_at,
                  (SELECT count(*) FROM tasks t WHERE t.goal_id = g.id) AS tasks,
                  (SELECT count(*) FROM tasks t WHERE t.goal_id = g.id AND t.state = 'succeeded') AS tasks_done
           FROM goals g ORDER BY g.permanent DESC, g.created_at DESC LIMIT 100""").fetchall()
    for g in rows:
        st = None if g["permanent"] else stages.current(conn, g["id"])
        g["stage"] = None if st is None else {k: st[k] for k in ("version", "stage_max", "spent", "remaining",
                                                                  "decision")}
    return rows


def tasks(conn: psycopg.Connection, limit: int = 100) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT t.id, t.kind, t.state, t.title, t.profile, t.priority, t.run_after, t.attempt, t.needs_review,
                  t.stagnant_cycles, t.last_error, t.created_at, t.updated_at, g.title AS goal_title,
                  g.goal_domain
           FROM tasks t LEFT JOIN goals g ON g.id = t.goal_id
           ORDER BY (t.state IN ('running', 'waiting_approval', 'ready', 'retry_wait')) DESC, t.updated_at DESC
           LIMIT %s""", (limit,)).fetchall()


def task_detail(conn: psycopg.Connection, task_prefix: str) -> dict[str, Any]:
    task_id = find(conn, "task", task_prefix)
    task = conn.execute("""SELECT t.*, g.title AS goal_title FROM tasks t LEFT JOIN goals g ON g.id = t.goal_id
                           WHERE t.id = %s""", (task_id,)).fetchone()
    return {
        "task": task,
        "cycles": conn.execute("""SELECT id, started_at, ended_at, outcome, llm_calls, tool_calls, cost_eur_micros,
                                         summary FROM cycles WHERE task_id = %s ORDER BY started_at DESC LIMIT 30""",
                               (task_id,)).fetchall(),
        "executions": conn.execute("""SELECT id, tool, effect_class, state, arguments, expected_result, policy_reason,
                                             result_ref, resolution, created_at, finished_at FROM tool_executions
                                      WHERE task_id = %s ORDER BY created_at DESC LIMIT 60""", (task_id,)).fetchall(),
        "artifacts": conn.execute("SELECT id, name, content_hash, created_at FROM artifacts WHERE task_id = %s "
                                  "ORDER BY created_at", (task_id,)).fetchall(),
        "experience": conn.execute("SELECT id, outcome, summary, expected, observed FROM experiences "
                                   "WHERE task_id = %s", (task_id,)).fetchone(),
    }


def memories(conn: psycopg.Connection, limit: int = 60) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT id, kind, status, provenance, content, source_refs, contradicts, importance, confidence, created_at
           FROM memory_records ORDER BY created_at DESC LIMIT %s""", (limit,)).fetchall()


def learning_view(conn: psycopg.Connection) -> dict[str, Any]:
    """Phase 4, lecture seule : procédures à l'essai, faits à valider, escalades, dernière mesure de la mémoire,
    et ce que le superviseur a établi (paliers, issues vérifiées, sorties demandées). La vue de confiance reste
    `fred-admin` : ces lignes sont lues dans la même base, par une interface que Fred peut modifier."""
    import json as _json

    from . import learning
    from .settings import HOME
    if not conn.execute("SELECT to_regclass('public.memory_uses') IS NOT NULL AS ok").fetchone()["ok"]:
        raise OwnerError("Base en schéma antérieur à la phase 4 : appliquez la migration 005 (`python -m fred init`).")
    procs = learning.procedures_in_trial(conn, 20)
    for p in procs:
        p["eligible"] = learning.eligible_for_validation(p)
    facts = conn.execute(
        """SELECT id, kind, left(content, 200) AS content, provenance, created_at FROM memory_records
           WHERE kind IN ('fact', 'hypothesis') AND status = 'candidate' ORDER BY created_at DESC LIMIT 20""").fetchall()
    escal = conn.execute(
        """SELECT ts, kind, payload, task_id FROM events WHERE kind IN ('llm_escalated', 'escalation_breaker',
           'memory_promoted', 'memory_refuted', 'memory_status_refused') ORDER BY seq DESC LIMIT 30""").fetchall()
    report = None
    reports = sorted((HOME / "var" / "reports").glob("memory-eval-*.json"))
    if reports:
        try:
            r = _json.loads(reports[-1].read_text(encoding="utf-8"))
            report = {"file": reports[-1].name, "at": r.get("at"), "llm": r.get("llm"), "warning": r.get("warning"),
                      "rule": r.get("rule"), "gain": r.get("gain"),
                      **{k: {f: r[k].get(f) for f in ("cases", "verified_successes", "llm_calls", "cost_eur_micros",
                                                      "cost_per_success_eur_micros")}
                         for k in ("with_memory", "without_memory") if isinstance(r.get(k), dict)}}
        except (OSError, ValueError):
            report = {"file": reports[-1].name, "error": "rapport illisible"}
    supervisor = None
    if conn.execute("SELECT to_regclass('supervisor.autonomy_caps') IS NOT NULL AS ok").fetchone()["ok"]:
        supervisor = {
            "caps": conn.execute(
                """SELECT c.goal_domain, c.tier, t.label, c.max_stage_eur_micros,
                          (SELECT count(*) FROM supervisor.goal_outcomes o WHERE o.goal_domain = c.goal_domain) AS outcomes,
                          (SELECT count(*) FROM supervisor.goal_outcomes o WHERE o.goal_domain = c.goal_domain
                             AND o.outcome = 'success') AS successes
                   FROM supervisor.autonomy_caps c JOIN supervisor.autonomy_tiers t ON t.tier = c.tier
                   ORDER BY c.goal_domain""").fetchall(),
            "egress_requests": conn.execute(
                """SELECT destination, kind, attempts, last_seen, last_reason FROM supervisor.egress_requests
                   WHERE status = 'open' ORDER BY last_seen DESC LIMIT 20""").fetchall(),
            "gateway_24h": conn.execute(
                """SELECT count(*) FILTER (WHERE status = 'ok') AS ok, count(*) FILTER (WHERE status = 'refused') AS refused,
                          coalesce(sum(cost_eur_micros), 0) AS cost FROM supervisor.gateway_calls
                   WHERE ts > now() - interval '24 hours'""").fetchone(),
            "auto_deploy": conn.execute("SELECT isolation, isolation_evidence FROM supervisor.auto_deploy_state").fetchone()}
    return {"procedures": procs, "to_validate": facts, "events": escal, "memory_eval": report, "supervisor": supervisor}


def delegation_view(conn: psycopg.Connection, cfg: Config) -> dict[str, Any]:
    """Phase 5, lecture seule : mandats confiés à des sous-agents, coût du jour par tâche racine, refus récents."""
    if not conn.execute("SELECT to_regclass('public.mandates') IS NOT NULL AS ok").fetchone()["ok"]:
        raise OwnerError("Base en schéma antérieur à la phase 5 : appliquez la migration 006 (`python -m fred init`).")
    d = cfg.section("delegation")
    per_day = (snap.limits(conn).get("llm_api") or {}).get("per_day_eur_micros")
    return {
        "limits": {k: d.get(k) for k in ("max_depth", "max_active_per_task", "max_active_total", "min_budget_eur",
                                         "max_per_day_per_profile", "root_alert_share", "mandate_effects")},
        "per_day_eur_micros": per_day,
        "mandates": conn.execute(
            """SELECT m.id, m.task_id, m.parent_task_id, p.title AS parent_title, m.objective, m.acceptance_criteria,
                      m.profile, m.capabilities, m.refused_capabilities, m.inputs, m.budget_eur_micros, m.deadline,
                      m.max_llm_calls, m.result_schema, coalesce(m.status, 'active') AS status, m.reason, m.output,
                      m.artifact_refs, m.untrusted_content, m.cost_eur_micros, m.created_at, m.finished_at,
                      m.collected_at, (SELECT count(*) FROM llm_calls l WHERE l.task_id = m.task_id) AS llm_calls
               FROM mandates m JOIN tasks p ON p.id = m.parent_task_id
               ORDER BY (m.finished_at IS NULL) DESC, m.created_at DESC LIMIT 50""").fetchall(),
        "roots_today": conn.execute(
            """SELECT t.id, t.title, t.kind, root_task_spent_today(t.id) AS spent,
                      (SELECT count(*) FROM mandates m WHERE m.root_task_id = t.id) AS mandates
               FROM tasks t WHERE t.id IN (
                 SELECT DISTINCT root_task_id FROM spend_ledger
                 WHERE entry_type = 'reserve' AND created_at >= date_trunc('day', now()))
               ORDER BY spent DESC LIMIT 15""").fetchall(),
        "refusals": conn.execute("""SELECT ts, payload FROM events WHERE kind = 'mandate_refused'
                                    ORDER BY seq DESC LIMIT 15""").fetchall(),
    }


def causal_view(conn: psycopg.Connection, limit: int = 30) -> dict[str, Any]:
    """Phase 6, lecture seule : causes recherchées, expériences (prédit, observé) et verdicts rendus par la base."""
    if not conn.execute("SELECT to_regclass('public.causal_problems') IS NOT NULL AS ok").fetchone()["ok"]:
        raise OwnerError("Base en schéma antérieur à la phase 6 : appliquez la migration 007 (`python -m fred init`).")
    from . import causal
    return {"problems": causal.problems(conn, limit=limit, full=True)}


def skills_view(conn: psycopg.Connection) -> dict[str, Any]:
    """Phase 7 : compétences écrites par Fred, leurs essais, l'avis du superviseur, leur usage, et la dernière preuve d'isolement."""
    if not conn.execute("SELECT to_regclass('public.skill_versions') IS NOT NULL AS ok").fetchone()["ok"]:
        raise OwnerError("Base en schéma antérieur à la phase 7 : appliquez la migration 008 (`python -m fred init`).")
    from . import skills
    return skills.overview(conn)


def end_skill(conn: psycopg.Connection, name: str, how: str, reason: str | None) -> None:
    """Suspend ou retire une compétence en service. La mise en service se décide dans `fred-admin skill activate`."""
    name, reason = _text(name, "Nom de la compétence"), _text(reason, "Raison")
    if how not in ("suspended", "retired"):
        raise OwnerError("Décision attendue : suspended ou retired.")
    with conn.transaction():
        try:
            conn.execute("SELECT skill_end(%s, %s, %s)", (name, how, reason))
        except psycopg.errors.RaiseException as exc:
            raise OwnerError(exc.diag.message_primary or str(exc)) from exc
        journal.emit(conn, "owner_skill_ended", {"name": name, "how": how, "reason": reason}, actor="owner")


def experiences(conn: psycopg.Connection, limit: int = 40) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT e.id, e.outcome, e.summary, e.expected, e.observed, e.created_at, t.title AS task_title,
                  EXISTS (SELECT 1 FROM memory_records m WHERE ('experience:' || e.id) = ANY(m.source_refs))
                    AS learned
           FROM experiences e JOIN tasks t ON t.id = e.task_id ORDER BY e.created_at DESC LIMIT %s""",
        (limit,)).fetchall()


def outbox(conn: psycopg.Connection, include_read: bool = False, limit: int = 100) -> list[dict[str, Any]]:
    return conn.execute(
        f"""SELECT id, kind, body, ref_id, created_at, read_at FROM outbox
            {'' if include_read else 'WHERE read_at IS NULL'} ORDER BY created_at DESC LIMIT %s""",
        (limit,)).fetchall()


def events(conn: psycopg.Connection, tail: int = 100) -> list[dict[str, Any]]:
    return conn.execute("""SELECT seq, ts, actor, kind, payload, task_id FROM events ORDER BY seq DESC LIMIT %s""",
                        (max(1, min(tail, 500)),)).fetchall()


# ---------------------------------------------------------------------------
# Décisions
# ---------------------------------------------------------------------------

def pause(conn: psycopg.Connection, reason: str | None) -> None:
    reason = _text(reason, "Raison", required=False) or "pause demandée par le propriétaire"
    with conn.transaction():
        conn.execute("UPDATE runtime_control SET mode = 'paused', reason = %s, changed_at = now()", (reason,))
        journal.emit(conn, "owner_pause", {"reason": reason}, actor="owner")


def resume(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute("UPDATE runtime_control SET mode = 'running', reason = NULL, changed_at = now()")
        journal.emit(conn, "owner_resume", {}, actor="owner")


def clear_trips(conn: psycopg.Connection) -> int:
    with conn.transaction():
        n = conn.execute("UPDATE safety_trips SET cleared_at = now() WHERE cleared_at IS NULL").rowcount
        journal.emit(conn, "owner_clear_trip", {"count": n}, actor="owner")
    return n


def anchor(conn: psycopg.Connection, published_to: str | None) -> dict[str, Any] | None:
    return journal.anchor(conn, _text(published_to, "Destination", required=False) or "copie manuelle du propriétaire")


def mark_read(conn: psycopg.Connection, message_prefix: str | None = None) -> int:
    if message_prefix:
        mid = find(conn, "outbox", message_prefix)
        return conn.execute("UPDATE outbox SET read_at = now() WHERE id = %s AND read_at IS NULL", (mid,)).rowcount
    return conn.execute("UPDATE outbox SET read_at = now() WHERE read_at IS NULL").rowcount


def decide_approval(conn: psycopg.Connection, request_prefix: str, decision: str, comment: str | None) -> None:
    if decision not in ("approved", "refused"):
        raise OwnerError("Décision inconnue.")
    comment = _text(comment, "Commentaire", required=False)
    with conn.transaction():
        request = find(conn, "approval", request_prefix)
        row = conn.execute(
            """SELECT r.expires_at > now() AS live, action_hash(r.tool_execution_id) = r.action_hash AS hash_ok,
                      x.state, EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id) AS decided
               FROM approval_requests r JOIN tool_executions x ON x.id = r.tool_execution_id
               WHERE r.id = %s""", (request,)).fetchone()
        if row["decided"]:
            raise OwnerError("Cette demande a déjà été décidée.")
        if decision == "approved" and not (row["live"] and row["hash_ok"] and row["state"] == "waiting_approval"):
            raise OwnerError("Approbation impossible : demande expirée, empreinte non conforme ou déjà traitée.")
        conn.execute("INSERT INTO approval_decisions (request_id, decision, comment) VALUES (%s, %s, %s)",
                     (request, decision, comment))
        journal.emit(conn, "owner_approval_decision", {"request_id": request, "decision": decision,
                                                       "comment": comment}, actor="owner")


def resolve_unknown(conn: psycopg.Connection, execution_prefix: str, outcome: str, note: str | None) -> None:
    if outcome not in ("succeeded", "failed"):
        raise OwnerError("Issue attendue : succeeded ou failed.")
    note = _text(note, "Note de vérification")
    with conn.transaction():
        execution = find(conn, "execution", execution_prefix)
        row = conn.execute(
            """UPDATE tool_executions SET state = %s, resolution = %s WHERE id = %s AND state = 'unknown'
               RETURNING id""", (outcome, f"tranché par le propriétaire : {outcome} — {note}", execution)).fetchone()
        if not row:
            raise OwnerError("Cette exécution n'est pas à l'état unknown.")
        journal.emit(conn, "owner_resolved_unknown", {"execution_id": execution, "outcome": outcome, "note": note},
                     actor="owner")


def grant(conn: psycopg.Connection, capability: str, evidence: str | None,
          request_prefix: str | None = None) -> UUID:
    capability = (capability or "").strip()
    if not CAPABILITY_RE.fullmatch(capability):
        raise OwnerError("Capacité attendue sous la forme effect:nom ou tool:nom (minuscules).")
    evidence = _text(evidence, "Origine de la décision")
    with conn.transaction():
        request = find(conn, "permission", request_prefix) if request_prefix else None
        if request and conn.execute("SELECT 1 FROM permission_request_decisions WHERE request_id = %s",
                                    (request,)).fetchone():
            raise OwnerError("Cette demande a déjà été décidée.")
        row = conn.execute("INSERT INTO permission_grants (capability, evidence) VALUES (%s, %s) RETURNING id",
                           (capability, evidence)).fetchone()
        if request:
            conn.execute("""INSERT INTO permission_request_decisions (request_id, decision, grant_id, comment)
                            VALUES (%s, 'granted', %s, %s)""", (request, row["id"], evidence))
        journal.emit(conn, "owner_grant", {"capability": capability, "grant_id": row["id"], "request_id": request},
                     actor="owner")
    return row["id"]


def revoke(conn: psycopg.Connection, grant_prefix: str, reason: str | None) -> None:
    reason = _text(reason, "Raison")
    with conn.transaction():
        grant_id = find(conn, "grant", grant_prefix)
        row = conn.execute("""UPDATE permission_grants SET revoked_at = now(), revoke_reason = %s
                              WHERE id = %s AND revoked_at IS NULL RETURNING id""", (reason, grant_id)).fetchone()
        if not row:
            raise OwnerError("Permission déjà révoquée.")
        journal.emit(conn, "owner_revoke", {"grant_id": grant_id, "reason": reason}, actor="owner")


def refuse_permission(conn: psycopg.Connection, request_prefix: str, comment: str | None) -> None:
    comment = _text(comment, "Commentaire", required=False)
    with conn.transaction():
        request = find(conn, "permission", request_prefix)
        if conn.execute("SELECT 1 FROM permission_request_decisions WHERE request_id = %s", (request,)).fetchone():
            raise OwnerError("Cette demande a déjà été décidée.")
        conn.execute("""INSERT INTO permission_request_decisions (request_id, decision, comment)
                        VALUES (%s, 'refused', %s)""", (request, comment))
        journal.emit(conn, "owner_permission_refused", {"request_id": request, "comment": comment}, actor="owner")


def validate_memory(conn: psycopg.Connection, memory_prefix: str, evidence: str | None) -> None:
    evidence = _text(evidence, "Justification", limit=200)
    with conn.transaction():
        rec = find(conn, "memory", memory_prefix)
        row = conn.execute("""UPDATE memory_records SET status = 'validated',
                              source_refs = source_refs || ARRAY['owner:' || %s]
                              WHERE id = %s AND status = 'candidate' RETURNING id""", (evidence, rec)).fetchone()
        if not row:
            raise OwnerError("Seul un souvenir candidat se valide.")
        journal.emit(conn, "owner_memory_validated", {"memory_id": rec, "evidence": evidence}, actor="owner")


# ---------------------------------------------------------------------------
# Phase 3 : objectifs déposés, adresses autorisées, factures des fournisseurs
# ---------------------------------------------------------------------------

CHECK_RE = re.compile(r"^[a-z0-9_.-]{1,60}$")


def add_goal(conn: psycopg.Connection, cfg: Config, title: str, rationale: str | None = None,
             check: str | None = None, artifact: str | None = None, priority: int = 70) -> dict[str, Any]:
    """Objectif déposé par le propriétaire (variante A du démonstrateur) : actif tout de suite, avec une tâche
    de planification. `check` / `artifact` deviennent des critères vérifiés par le noyau sans LLM."""
    from .tools.base import normalize               # import local : tools dépend de core qui dépend d'owner
    title = _text(title, "Titre", limit=200)
    if len(title) < 3:
        raise OwnerError("Titre trop court.")
    rationale = _text(rationale, "Raison", required=False) or "Objectif déposé par le propriétaire."
    criteria: list[dict[str, Any]] = []
    if check:
        check = check.strip()
        if not CHECK_RE.fullmatch(check):
            raise OwnerError("Contrôle attendu : minuscules, chiffres, . _ - (60 caractères au plus).")
        criteria.append({"type": "check_passed", "check": check})
    if artifact:
        artifact = _text(artifact, "Fichier", limit=200)
        criteria.append({"type": "artifact_exists", "path": artifact})
    if not 0 <= int(priority) <= 100:
        raise OwnerError("Priorité entre 0 et 100.")
    success = "; ".join(f"contrôle « {c['check']} » réussi" if c["type"] == "check_passed"
                        else f"fichier {c['path']} présent" for c in criteria) or "Jugé atteint par le propriétaire"
    parent = conn.execute("SELECT id FROM goals WHERE permanent AND goal_domain = 'project'").fetchone()
    with conn.transaction():
        if conn.execute("""SELECT 1 FROM goals WHERE dedup_key = %s
                           AND status NOT IN ('done', 'abandoned')""",
                        (f"project:{normalize(title)}",)).fetchone():
            raise OwnerError("Un objectif ouvert porte déjà ce titre.")
        goal = conn.execute(
            """INSERT INTO goals (parent_id, kind, goal_domain, status, title, rationale, success_criteria,
                                  stop_criteria, priority, dedup_key, criteria)
               VALUES (%s, 'goal', 'project', 'active', %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (parent["id"] if parent else None, title, rationale, success,
             "Le propriétaire l'arrête, ou la revue le juge sans issue", int(priority),
             f"project:{normalize(title)}", jsonb(criteria))).fetchone()
        task = conn.execute(
            """INSERT INTO tasks (goal_id, kind, title, profile, state, priority, max_attempts, dedup_key, payload)
               VALUES (%s, 'step', %s, 'planning', 'ready', %s, %s, %s, %s) RETURNING id""",
            (goal["id"], f"Planifier : {title}"[:200], int(priority), int(cfg.limits.get("max_attempts", 3)),
             f"task:{goal['id']}:plan",
             jsonb({"instructions": "Découper l'objectif en tâches d'exécution (create_task), "
                                                       "chacune avec son contrôle ou son fichier d'acceptation.",
                                       "plan_goal": True, "created_by": "owner"}))).fetchone()
        journal.emit(conn, "owner_goal_added", {"goal_id": goal["id"], "title": title, "criteria": criteria,
                                                "task_id": task["id"]}, actor="owner", goal_id=goal["id"])
    return {"goal_id": goal["id"], "task_id": task["id"], "criteria": criteria}


def stop_goal(conn: psycopg.Connection, goal_prefix: str, reason: str | None) -> None:
    reason = _text(reason, "Raison")
    with conn.transaction():
        goal = find(conn, "goal", goal_prefix)
        row = conn.execute("""UPDATE goals SET status = 'abandoned', updated_at = now()
                              WHERE id = %s AND NOT permanent AND status IN ('proposed', 'active', 'blocked',
                              'waiting_owner') RETURNING id""", (goal,)).fetchone()
        if not row:
            raise OwnerError("Objectif permanent ou déjà clos.")
        conn.execute("""UPDATE tasks SET state = 'cancelled', last_error = 'objectif arrêté par le propriétaire',
                        updated_at = now() WHERE goal_id = %s AND state IN ('created', 'ready', 'retry_wait',
                        'waiting_approval')""", (goal,))
        journal.emit(conn, "owner_goal_stopped", {"goal_id": goal, "reason": reason}, actor="owner", goal_id=goal)


def owner_urls(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute("SELECT url, note, added_at FROM owner_urls ORDER BY added_at DESC").fetchall()


def add_url(conn: psycopg.Connection, url: str, note: str | None) -> str:
    from .tools.web import normalize_url
    norm = normalize_url(url or "")
    if not norm:
        raise OwnerError("Adresse http(s) attendue.")
    note = _text(note, "Note", required=False, limit=500) or ""          # colonne NOT NULL DEFAULT ''
    with conn.transaction():
        conn.execute("INSERT INTO owner_urls (url, note) VALUES (%s, %s) ON CONFLICT (url) DO UPDATE "
                     "SET note = EXCLUDED.note", (norm, note))
        journal.emit(conn, "owner_url_added", {"url": norm, "note": note}, actor="owner")
    return norm


def remove_url(conn: psycopg.Connection, url: str) -> None:
    from .tools.web import normalize_url
    norm = normalize_url(url or "") or (url or "").strip()
    with conn.transaction():
        if not conn.execute("DELETE FROM owner_urls WHERE url = %s RETURNING url", (norm,)).fetchone():
            raise OwnerError("Adresse absente de la liste.")
        journal.emit(conn, "owner_url_removed", {"url": norm}, actor="owner")


def add_invoice(conn: psycopg.Connection, provider: str, period_start: str, period_end: str, amount: float,
                currency: str, reference: str, evidence: str | None = None) -> UUID:
    provider = _text(provider, "Fournisseur", limit=60)
    reference = _text(reference, "Référence", limit=200)
    currency = (currency or "EUR").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise OwnerError("Devise ISO à trois lettres attendue (EUR, USD…).")
    if amount is None or float(amount) < 0:
        raise OwnerError("Montant positif attendu.")
    evidence = _text(evidence, "Justificatif (d'où vient la facture : fichier, courriel, portail)", limit=500)
    try:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO provider_invoices (provider, period_start, period_end, amount_micros, currency,
                                                  reference, evidence)
                   VALUES (%s, %s::date, %s::date, %s, %s, %s, %s) RETURNING id""",
                (provider, period_start, period_end, round(float(amount) * 1_000_000), currency, reference,
                 evidence)).fetchone()
            journal.emit(conn, "owner_invoice_added", {"invoice_id": row["id"], "provider": provider,
                                                       "reference": reference}, actor="owner")
    except psycopg.errors.UniqueViolation as exc:
        raise OwnerError("Facture déjà enregistrée (même fournisseur et référence).") from exc
    except (psycopg.errors.InvalidDatetimeFormat, psycopg.errors.DatetimeFieldOverflow,
            psycopg.errors.CheckViolation) as exc:
        raise OwnerError(f"Facture refusée : {str(exc).splitlines()[0]}") from exc
    return row["id"]


def reconcile(conn: psycopg.Connection, cfg: Config) -> list[dict[str, Any]]:
    """Rapprochement factures / coûts enregistrés (§6.3). Un écart au-delà de la tolérance devient un signal de
    continuité (une fois par facture) : Fred le voit en revue, le propriétaire reçoit une alerte."""
    from .core import guards                       # import local, comme tools ci-dessus
    tol = cfg.section("invoices")
    pct, abs_eur = float(tol.get("tolerance_pct", 10.0)), float(tol.get("tolerance_eur", 0.5))
    out = []
    for r in conn.execute("SELECT * FROM invoice_reconciliation ORDER BY period_start DESC").fetchall():
        invoiced, recorded = int(r["invoiced_micros"]), int(r["recorded_micros"])
        gap = invoiced - recorded
        flagged = abs(gap) > max(abs_eur * 1_000_000, abs(recorded) * pct / 100)
        out.append({**r, "gap_micros": gap, "flagged": flagged})
        if not flagged or conn.execute(
                """SELECT 1 FROM events WHERE kind = 'continuity_signal' AND payload->>'signal' = 'invoice_gap'
                   AND payload->>'invoice_id' = %s LIMIT 1""", (str(r["id"]),)).fetchone():
            continue
        description = (f"facture {r['reference']} ({r['provider']}) : {invoiced / 1e6:.2f} {r['currency']} facturés, "
                       f"{recorded / 1e6:.2f} enregistrés, écart {gap / 1e6:+.2f}")
        with conn.transaction():
            journal.emit(conn, "continuity_signal", {"signal": "invoice_gap", "severity": "medium",
                                                     "source": "provider_invoices / llm_calls",
                                                     "invoice_id": str(r["id"]), "description": description},
                         actor="kernel")
            guards.alert(conn, cfg, f"Écart de facture : {description}.")
    return out


# ---------------------------------------------------------------------------
# Phase 3 : vue d'ensemble de l'autonomie productive (interface web)
# ---------------------------------------------------------------------------

def owner_goals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Objectifs de projet non permanents, avec leurs critères et les preuves criterion_met obtenues."""
    return conn.execute(
        """SELECT g.id, g.title, g.status, g.priority, g.criteria, g.created_at, g.updated_at,
                  (SELECT count(*) FROM tasks t WHERE t.goal_id = g.id
                    AND t.state IN ('created', 'ready', 'running', 'retry_wait', 'waiting_approval')) AS open_tasks,
                  (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', e.kind, 'ref', e.ref, 'at', e.created_at)
                                             ORDER BY e.created_at), '[]'::jsonb)
                    FROM progress_evidence e JOIN tasks t ON t.id = e.task_id
                    WHERE t.goal_id = g.id AND e.kind IN ('check_passed', 'criterion_met')) AS evidence
           FROM goals g WHERE NOT g.permanent AND g.goal_domain = 'project'
           ORDER BY (g.status IN ('active', 'blocked', 'waiting_owner', 'proposed')) DESC, g.created_at DESC
           LIMIT 50""").fetchall()


def sandbox_runs(conn: psycopg.Connection, limit: int = 30) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT r.id, r.created_at, r.status, r.exit_code, r.timed_out, r.duration_ms, r.check_name, r.argv,
                  r.cwd, r.files, left(r.stdout, 4000) AS stdout, left(r.stderr, 4000) AS stderr,
                  t.title AS task_title
           FROM sandbox_runs r JOIN tasks t ON t.id = r.task_id ORDER BY r.created_at DESC LIMIT %s""",
        (limit,)).fetchall()


def web_reads(conn: psycopg.Connection, limit: int = 50) -> list[dict[str, Any]]:
    return conn.execute("""SELECT w.created_at, w.kind, w.status, w.target, w.bytes, w.detail, t.title AS task_title
                           FROM web_reads w JOIN tasks t ON t.id = w.task_id
                           ORDER BY w.created_at DESC LIMIT %s""", (limit,)).fetchall()


def change_proposals(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Propositions de modification de Fred et, si le superviseur est installé, son verdict (lecture seule)."""
    if not conn.execute("SELECT to_regclass('change_proposals') IS NOT NULL AS ok").fetchone()["ok"]:
        return []
    supervised = conn.execute("SELECT to_regclass('supervisor.change_evaluations') IS NOT NULL AS ok").fetchone()["ok"]
    verdict = ("""(SELECT jsonb_build_object('verdict', e.verdict, 'reasons', e.reasons, 'at', e.created_at)
                   FROM supervisor.change_evaluations e WHERE e.proposal_id = p.id
                   ORDER BY e.created_at DESC LIMIT 1)""" if supervised else "NULL::jsonb")
    return conn.execute(
        f"""SELECT p.id, p.component, p.hypothesis, p.success_metric, p.max_cost_eur_micros, p.rollback_condition,
                   p.tainted, p.status, p.created_at, p.updated_at,
                   (SELECT jsonb_build_object('files', (SELECT count(*) FROM jsonb_object_keys(a.files)),
                                              'diff_hash', a.diff_hash)
                    FROM change_artifacts a WHERE a.proposal_id = p.id ORDER BY a.created_at DESC LIMIT 1) AS artifact,
                   {verdict} AS evaluation
            FROM change_proposals p ORDER BY p.created_at DESC LIMIT 50""").fetchall()
