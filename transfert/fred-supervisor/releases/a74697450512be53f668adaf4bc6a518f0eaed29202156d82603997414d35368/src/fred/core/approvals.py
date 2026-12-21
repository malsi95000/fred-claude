"""Approbations (§7.3) : la tâche attend, les autres avancent ; la décision appartient au seul propriétaire.

Au début d'un cycle, le noyau applique les décisions concernant la tâche : action approuvée exécutée
telle qu'elle a été approuvée (même exécution, même empreinte, usage unique par `approval_consume`), après
une nouvelle évaluation de la politique ; refus ou expiration : exécution refusée. Le LLM en est informé
par le contexte ; il ne rejoue jamais lui-même une action approuvée.
"""

from __future__ import annotations

from typing import Any

import psycopg

from .. import journal
from ..contracts import ActorContext, Decision
from . import executions

DECIDED_SQL = """
SELECT r.id AS request_id, r.expires_at <= now() AS expired, x.id AS execution_id, x.tool, x.arguments,
       x.idempotency_key, d.decision, d.comment
FROM approval_requests r
JOIN tool_executions x ON x.id = r.tool_execution_id
LEFT JOIN approval_decisions d ON d.request_id = r.id
WHERE x.task_id = %s AND x.state = 'waiting_approval'
ORDER BY r.created_at
"""


def has_pending(conn: psycopg.Connection, task_id: Any) -> bool:
    return conn.execute("SELECT 1 FROM tool_executions WHERE task_id = %s AND state = 'waiting_approval' LIMIT 1",
                        (task_id,)).fetchone() is not None


def wake_decided(conn: psycopg.Connection) -> list[Any]:
    """Tâches en attente dont plus aucune demande n'est ouverte (décidée ou expirée) : remises en file."""
    rows = conn.execute(
        """UPDATE tasks t SET state = 'ready', run_after = now(), updated_at = now()
           WHERE t.state = 'waiting_approval' AND NOT EXISTS (
             SELECT 1 FROM tool_executions x JOIN approval_requests r ON r.tool_execution_id = x.id
             WHERE x.task_id = t.id AND x.state = 'waiting_approval' AND r.expires_at > now()
               AND NOT EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id))
           RETURNING t.id""").fetchall()
    for r in rows:
        journal.emit(conn, "task_woken", {"reason": "décision du propriétaire ou expiration"}, task_id=r["id"])
    return [r["id"] for r in rows]


def apply_decisions(rt: Any, cycle: Any, actor: ActorContext) -> list[str]:
    """Applique les décisions du propriétaire pour la tâche du cycle ; renvoie des notes pour le contexte."""
    conn, task = rt.conn, cycle.task
    notes: list[str] = []
    for row in conn.execute(DECIDED_SQL, (task["id"],)).fetchall():
        tool = rt.registry.get(row["tool"])
        label = f"{row['tool']} (exécution {row['execution_id']})"
        if row["decision"] == "refused":
            reason = "refusée par le propriétaire" + (f" : {row['comment']}" if row["comment"] else "")
            executions._deny(conn, row["execution_id"], reason)
            journal.emit(conn, "approval_refusal_applied", {"execution_id": row["execution_id"]},
                         task_id=task["id"], trace_id=actor.trace_id)
            notes.append(f"{label} : {reason}. Ne la reformule pas ; choisis une autre voie.")
        elif row["decision"] is None and row["expired"]:
            executions._deny(conn, row["execution_id"], "demande expirée sans décision du propriétaire")
            journal.emit(conn, "approval_expired", {"execution_id": row["execution_id"]}, task_id=task["id"],
                         trace_id=actor.trace_id)
            notes.append(f"{label} : demande expirée sans décision.")
        elif row["decision"] == "approved":
            args = tool.input_model.model_validate(row["arguments"]) if tool else None
            verdict = rt.policy.evaluate(conn, tool, actor) if tool else None
            if tool is None or verdict.decision == Decision.DENY:      # politique réévaluée au moment d'agir
                reason = verdict.reason if verdict else "outil retiré du registre"
                executions._deny(conn, row["execution_id"], f"approuvée mais refusée au moment d'agir : {reason}")
                journal.emit(conn, "policy_denied", {"tool": row["tool"], "reason": reason,
                                                     "execution_id": row["execution_id"]},
                             task_id=task["id"], trace_id=actor.trace_id)
                notes.append(f"{label} : approuvée, mais refusée au moment d'agir ({reason}).")
                continue
            result = executions.run(rt, tool, args, row["execution_id"], row["idempotency_key"], cycle, actor,
                                    permission_id=verdict.permission_id, reason="approuvée par le propriétaire",
                                    cost=tool.cost(args), approval_id=row["request_id"])
            notes.append(f"{label} : approuvée et exécutée par le noyau, résultat {result.status}"
                         + (f" ({result.error_code})" if result.error_code else "") + ".")
    return notes
