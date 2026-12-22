"""Contrôle de santé (`fred health`) : invariants vérifiables après un test de longue durée (§11, 24 h).

Chaque contrôle renvoie (nom, conforme, détail). « Avertissement » : situation légitime qui attend le
propriétaire (issue inconnue, disjoncteur) ; « échec » : invariant du noyau violé.
"""

from __future__ import annotations

from typing import Any

import psycopg

from .. import journal
from ..economics import snapshot as snap
from ..settings import fmt_eur


def check(conn: psycopg.Connection) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "", level: str = "échec") -> None:
        out.append({"name": name, "ok": ok, "detail": detail, "level": "ok" if ok else level})

    n = conn.execute("""SELECT count(*) AS n FROM tasks WHERE kind = 'review'
                        AND state IN ('created', 'ready', 'running', 'retry_wait')""").fetchone()["n"]
    add("exactement une revue ouverte", n == 1, f"{n} revue(s) ouverte(s)")
    n = conn.execute("SELECT count(*) AS n FROM tasks WHERE state = 'running' AND lease_until < now()"
                     ).fetchone()["n"]
    add("aucun bail expiré en cours", n == 0, f"{n} tâche(s)", level="avertissement")
    n = conn.execute("""SELECT count(*) AS n FROM cycles c JOIN tasks t ON t.id = c.task_id
                        WHERE c.ended_at IS NULL AND t.state <> 'running'""").fetchone()["n"]
    add("aucun cycle ouvert sans tâche en cours", n == 0, f"{n} cycle(s)", level="avertissement")
    n = conn.execute(
        """SELECT count(*) AS n FROM spend_ledger r
           WHERE r.entry_type = 'reserve' AND r.reservation_kind = 'cycle_envelope'
             AND NOT EXISTS (SELECT 1 FROM spend_ledger o WHERE o.reservation_id = r.reservation_id
                             AND o.entry_type IN ('commit', 'release'))
             AND NOT EXISTS (SELECT 1 FROM cycles c WHERE c.budget_reservation_id = r.reservation_id
                             AND c.ended_at IS NULL)
             AND NOT EXISTS (SELECT 1 FROM mandates m JOIN cycles c ON c.id = m.parent_cycle_id
                             WHERE c.budget_reservation_id = r.reservation_id AND m.finished_at IS NULL)"""
    ).fetchone()["n"]
    add("aucune enveloppe orpheline", n == 0, f"{n} enveloppe(s)")
    n = conn.execute("""SELECT count(*) AS n FROM mandates m JOIN tasks t ON t.id = m.task_id
                        JOIN tasks p ON p.id = m.parent_task_id WHERE m.finished_at IS NULL
                        AND (t.state IN ('succeeded', 'failed', 'cancelled') OR m.deadline < now() - interval '1 hour'
                             OR p.state IN ('succeeded', 'failed', 'cancelled'))""").fetchone()["n"]
    add("aucun mandat à l'abandon", n == 0, f"{n} mandat(s), clos au prochain tour du worker", level="avertissement")
    n = conn.execute(
        """SELECT count(*) AS n FROM spend_ledger r WHERE r.entry_type = 'reserve'
             AND r.reservation_kind IN ('cycle_envelope', 'mandate_envelope')
             AND EXISTS (SELECT 1 FROM mandates m JOIN cycles c ON c.id = m.parent_cycle_id
                         WHERE r.reservation_id IN (c.budget_reservation_id, m.budget_reservation_id))
             AND (SELECT coalesce(sum(budget_exposure(k.reservation_id)), 0) FROM spend_ledger k
                  WHERE k.parent_reservation_id = r.reservation_id AND k.entry_type = 'reserve')
                 > r.amount_eur_micros""").fetchone()["n"]
    add("budgets des mandats dans ceux de leurs parents", n == 0, f"{n} enveloppe(s) dépassée(s)")
    lim = snap.limits(conn)
    llm_cap = int(lim.get("llm_api", {}).get("per_month_eur_micros") or 0)
    committed, open_ = snap.exposure(conn, "llm_api", "month")
    add("budget LLM du mois respecté", committed + open_ <= llm_cap,
        f"{fmt_eur(committed + open_)} sur {fmt_eur(llm_cap)}")
    total_cap = int(lim.get("total", {}).get("per_month_eur_micros") or 0)
    t_committed, t_open = snap.exposure(conn, None, "month")
    add("enveloppe totale du mois respectée", t_committed + t_open <= total_cap,
        f"{fmt_eur(t_committed + t_open)} sur {fmt_eur(total_cap)}")
    bad = journal.verify_chain(conn)
    add("journal chaîné cohérent", not bad, f"événements incohérents : {bad[:10]}" if bad else "")
    anchors = journal.check_anchors(conn)
    add("ancres conformes", not anchors, str(anchors) if anchors else "")
    n = conn.execute(
        """SELECT count(*) AS n FROM tasks t WHERE t.state = 'waiting_approval' AND NOT EXISTS (
             SELECT 1 FROM tool_executions x WHERE x.task_id = t.id AND x.state = 'waiting_approval')"""
    ).fetchone()["n"]
    add("aucune tâche en attente sans demande", n == 0, f"{n} tâche(s)", level="avertissement")
    n = conn.execute("""SELECT count(*) AS n FROM tool_executions x JOIN tasks t ON t.id = x.task_id
                        WHERE x.state = 'waiting_approval' AND t.state IN ('succeeded', 'failed')""").fetchone()["n"]
    add("aucune demande restée sur une tâche close", n == 0, f"{n} demande(s)", level="avertissement")
    n = conn.execute("SELECT count(*) AS n FROM tool_executions WHERE state = 'unknown' AND resolution IS NULL"
                     ).fetchone()["n"]
    add("aucune issue inconnue à trancher", n == 0, f"{n} exécution(s) : fred unknown", level="avertissement")
    n = conn.execute(
        """SELECT count(*) AS n FROM causal_problems p WHERE p.status = 'established' AND NOT EXISTS (
             SELECT 1 FROM causal_findings f JOIN causal_experiments e ON e.id = f.experiment_id
             WHERE f.memory_id = p.cause_id AND f.verdict = 'supported' AND e.status = 'conclusive'
               AND e.problem_id = p.id
               AND NOT EXISTS (SELECT 1 FROM causal_observations o JOIN causal_predictions q
                                 ON q.experiment_id = o.experiment_id AND q.arm = o.arm AND q.memory_id = p.cause_id
                               WHERE o.experiment_id = e.id AND o.observed <> q.predicted))""").fetchone()["n"]
    add("aucune cause établie sans expérience", n == 0, f"{n} problème(s)")
    n = conn.execute("""SELECT count(DISTINCT r.experiment_id) AS n FROM causal_runs r JOIN causal_predictions q
                        ON q.experiment_id = r.experiment_id AND q.created_at >= r.started_at""").fetchone()["n"]
    add("prédictions antérieures aux expériences", n == 0, f"{n} expérience(s)")
    n = conn.execute("""SELECT count(*) AS n FROM skill_releases r WHERE active_to IS NULL
                        AND NOT EXISTS (SELECT 1 FROM skills_active s WHERE s.release_id = r.id)""").fetchone()["n"]
    add("compétences en service conformes à leur évaluation", n == 0, f"{n} compétence(s)")
    n = conn.execute("""SELECT count(*) AS n FROM skill_runs r JOIN isolation_checks i ON i.id = r.check_id
                        WHERE i.escaped <> '{}' OR i.created_at > r.started_at""").fetchone()["n"]
    add("aucune compétence exécutée sans isolement prouvé", n == 0, f"{n} exécution(s)")
    n = conn.execute("SELECT count(*) AS n FROM safety_trips WHERE cleared_at IS NULL").fetchone()["n"]
    add("aucun disjoncteur ouvert", n == 0, f"{n} disjoncteur(s) : fred status", level="avertissement")
    return out
