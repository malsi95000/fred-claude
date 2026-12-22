"""Expériences (§8.2) : épisode sourcé construit par le noyau à la fin d'une tâche, sans LLM.

Événements bruts → regroupement par tâche → expérience : prédictions enregistrées avant l'action
(`expected_result`), observations (état réel des exécutions), écart, résultat, références aux événements.
Les leçons sont ensuite rédigées par Fred en revue, avec cette expérience pour source.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from .. import causal, journal
from ..settings import fmt_eur

OUTCOME_FR = {"success": "réussite", "failure": "échec", "partial": "résultat partiel", "unknown": "issue inconnue"}
TERMINAL = ("succeeded", "failed", "cancelled")


def _outcome(task: dict[str, Any], executions: list[dict[str, Any]], evidence: int) -> str:
    if any(x["state"] == "unknown" and not x["resolution"] for x in executions):
        return "unknown"
    if task["state"] == "succeeded":
        return "success"
    if task["state"] == "cancelled" and evidence:
        return "partial"
    return "failure"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 12] + " […tronqué]"


def build(conn: psycopg.Connection, task_id: UUID) -> UUID | None:
    """Construit l'expérience d'une tâche terminée ; idempotent (une expérience par tâche)."""
    task = conn.execute("SELECT id, goal_id, root_id, kind, title, state, last_error FROM tasks WHERE id = %s",
                        (task_id,)).fetchone()
    if not task or task["state"] not in TERMINAL or task["kind"] not in ("step", "first_start"):
        return None
    executions = conn.execute(
        """SELECT tool, state, expected_result, policy_reason, resolution FROM tool_executions
           WHERE task_id = %s ORDER BY created_at LIMIT 100""", (task_id,)).fetchall()
    stats = conn.execute("""SELECT count(*) AS n, coalesce(sum(cost_eur_micros), 0)::bigint AS cost FROM cycles
                            WHERE task_id = %s AND ended_at IS NOT NULL""", (task_id,)).fetchone()
    delegated = conn.execute(                    # coût cumulé : celui des sous-agents compte pour la tâche
        """SELECT coalesce(sum(cost_eur_micros), 0)::bigint AS cost, bool_or(finished_at IS NULL) AS open
           FROM mandates WHERE parent_task_id = %s""", (task_id,)).fetchone()
    if delegated["open"]:                        # bilan écrit une seule fois : il attend le coût du dernier mandat
        return None
    stats["cost"] += delegated["cost"]
    mandates = conn.execute("""SELECT objective, status FROM mandates WHERE parent_task_id = %s
                               ORDER BY created_at LIMIT 20""", (task_id,)).fetchall()
    evidence = conn.execute("SELECT count(*) AS n FROM progress_evidence WHERE task_id = %s",
                            (task_id,)).fetchone()["n"]
    events = [r["id"] for r in conn.execute("SELECT id FROM events WHERE task_id = %s ORDER BY seq LIMIT 200",
                                            (task_id,)).fetchall()]
    outcome = _outcome(task, executions, evidence)
    external = conn.execute(                     # prédictions, sorties et mandats rédigés après une lecture externe
        """WITH t AS (SELECT %(t)s::uuid AS id UNION SELECT task_id FROM mandates WHERE parent_task_id = %(t)s)
           SELECT EXISTS (SELECT 1 FROM cycles WHERE tainted AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM web_reads WHERE status = 'ok' AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM sandbox_runs WHERE untrusted AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM causal_experiments WHERE untrusted AND task_id IN (SELECT id FROM t)) AS e""",
        {"t": task_id}).fetchone()["e"]
    acted = [x for x in executions if x["state"] != "denied"]
    expected = "; ".join(f"{x['tool']} → {x['expected_result']}" for x in acted)[:2000] or "aucune prédiction"
    # la conclusion d'une recherche de cause d'abord : la coupe ne doit pas l'emporter
    observed_parts = [causal.one_line(p) for p in causal.problems(conn, task_id, lead="established")]
    for x in executions:
        detail = x["resolution"] or (x["policy_reason"] if x["state"] in ("denied", "failed") else None)
        observed_parts.append(f"{x['tool']} : {x['state']}" + (f" ({detail[:120]})" if detail else ""))
    observed_parts += [f"mandat « {m['objective'][:80]} » : {m['status']}" for m in mandates]
    runs = conn.execute(
        """SELECT check_name, status, exit_code, stderr FROM sandbox_runs WHERE task_id = %s
           ORDER BY created_at LIMIT 20""", (task_id,)).fetchall()
    if runs:
        steps = []
        for r in runs:
            step = f"{r['status']} (code {r['exit_code']})"
            if r["status"] != "passed":
                lines = [ln.strip() for ln in (r["stderr"] or "").splitlines() if ln.strip()]
                cause = next((ln for ln in reversed(lines) if "Error" in ln or "error" in ln), lines[-1] if lines else "")
                step += f" [{cause[:140]}]" if cause else ""
            steps.append(step)
        check = next((r["check_name"] for r in runs if r["check_name"]), None)
        observed_parts.append(f"sandbox{' ' + check if check else ''} : " + " → ".join(steps))
    if task["last_error"]:
        observed_parts.append(f"erreur de la tâche : {task['last_error'][:200]}")
    observed = _cut("; ".join(observed_parts), 2000) or "aucune action"
    summary = (f"{task['kind']} « {task['title']} » : {OUTCOME_FR[outcome]} en {stats['n']} cycle(s), "
               f"{fmt_eur(stats['cost'])}, {evidence} preuve(s) de progrès")
    row = conn.execute(
        """INSERT INTO experiences (task_id, goal_id, summary, expected, observed, outcome, evidence_event_ids,
                                    cycles, cost_eur_micros, untrusted)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (task_id) DO NOTHING RETURNING id""",
        (task_id, task["goal_id"], summary, expected, observed, outcome, events, stats["n"],
         stats["cost"], external)).fetchone()
    if row:
        journal.emit(conn, "experience_recorded", {"experience_id": row["id"], "outcome": outcome},
                     task_id=task_id, root_task_id=task["root_id"], goal_id=task["goal_id"])
        return row["id"]
    return None


def sweep(conn: psycopg.Connection, limit: int = 10) -> int:
    """Rattrape les tâches terminées sans expérience (crash, annulation en revue, échec après reprises)."""
    rows = conn.execute(
        """SELECT t.id FROM tasks t
           WHERE t.state IN ('succeeded', 'failed', 'cancelled') AND t.kind IN ('step', 'first_start')
             AND NOT EXISTS (SELECT 1 FROM experiences e WHERE e.task_id = t.id)
             AND NOT EXISTS (SELECT 1 FROM mandates m WHERE m.parent_task_id = t.id AND m.finished_at IS NULL)
           ORDER BY t.updated_at LIMIT %s""", (limit,)).fetchall()
    return sum(1 for r in rows if build(conn, r["id"]))


def to_learn(conn: psycopg.Connection, days: int = 7, limit: int = 5) -> list[dict[str, Any]]:
    """Expériences récentes qu'aucun souvenir ne cite encore : matière des leçons de la revue."""
    return conn.execute(
        """SELECT e.id, e.summary, e.outcome, CASE WHEN e.untrusted THEN
                  'détail non montré : écrit après une lecture externe (recall_memory le donne)' ELSE e.observed END
                  AS observed FROM experiences e
           WHERE e.created_at > now() - make_interval(days => %s)
             AND NOT EXISTS (SELECT 1 FROM memory_records m WHERE ('experience:' || e.id) = ANY(m.source_refs))
           ORDER BY e.created_at DESC LIMIT %s""", (days, limit)).fetchall()
