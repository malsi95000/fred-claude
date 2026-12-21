"""Learning (§8.4, phase 4) : procédures et leçons éprouvées par leurs applications, sans LLM.

Une tâche en cours DÉCLARE qu'elle applique une procédure ou une leçon, avec ce qu'elle doit produire
(`apply_procedure`, avant d'agir). Quand la tâche est terminée, la base constate l'issue à partir de faits
du noyau : réussite seulement si une preuve vérifiée (contrôle passé d'un échec à une réussite, critère
d'objectif constaté) a été enregistrée après la déclaration. Le noyau promeut ensuite, par
`memory_set_status`, les souvenirs dont les preuves suffisent ; la base refuse toute promotion sans elles.
"""

from __future__ import annotations

from typing import Any

import psycopg

from .. import journal
from ..db import set_actor


def stats(conn: psycopg.Connection, memory_id: Any) -> dict[str, int]:
    return dict(conn.execute("SELECT * FROM memory_use_stats(%s)", (memory_id,)).fetchone())


def eligible_for_validation(s: dict[str, int]) -> bool:
    """Même règle que la base (fonction memory_set_status) ; la base reste l'arbitre."""
    return s["successes"] >= 2 and s["success_roots"] >= 2 and s["successes"] >= 2 * s["failures"]


def resolve_and_promote(conn: psycopg.Connection) -> dict[str, list[str]]:
    """Issues des usages terminés, puis promotions et réfutations justifiées par ces issues."""
    report: dict[str, list[str]] = {"validated": [], "refuted": []}
    with conn.transaction():                     # now() est fixe dans la transaction : on retrouve ce qu'on a tranché
        resolved = conn.execute("SELECT memory_resolve_uses() AS n").fetchone()["n"]
        touched = conn.execute(
            """SELECT DISTINCT m.id, m.kind, m.status, m.author_root_task_id
               FROM memory_uses u JOIN memory_records m ON m.id = u.memory_id
               WHERE u.resolved_at = now() AND m.status IN ('candidate', 'validated')""").fetchall() if resolved else []
    for m in touched:
        s = stats(conn, m["id"])
        if m["status"] == "candidate" and m["kind"] in ("procedure", "lesson") and eligible_for_validation(s):
            target, reason = "validated", (f"preuves vérifiées par le noyau : {s['successes']} application(s) "
                                           f"réussie(s) dans {s['success_roots']} tâche(s) racine(s), "
                                           f"{s['failures']} échec(s)")
        elif m["status"] == "validated" and s["recent_failures"] >= 2:
            target, reason = "refuted", f"{s['recent_failures']} échecs parmi les 3 dernières applications"
        else:
            continue
        try:
            with conn.transaction():
                set_actor(conn, m["author_root_task_id"], 0)    # même visibilité que l'auteur du souvenir
                conn.execute("SELECT memory_set_status(%s, %s, %s, NULL)", (m["id"], target, reason))
                journal.emit(conn, "memory_promoted" if target == "validated" else "memory_refuted",
                             {"memory_id": m["id"], "kind": m["kind"], "stats": s, "reason": reason}, actor="kernel")
        except psycopg.errors.RaiseException as exc:      # la base reste l'arbitre : refus consigné, rien d'autre
            journal.emit(conn, "memory_status_refused", {"memory_id": m["id"], "target": target,
                                                         "reason": exc.diag.message_primary}, actor="kernel")
            continue
        report[target].append(str(m["id"]))
    return report


def procedures_in_trial(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Procédures et leçons candidates avec leur bilan d'applications (contexte de revue, CLI)."""
    rows = conn.execute(
        """SELECT m.id, m.kind, left(m.content, 160) AS content, s.*
           FROM memory_records m CROSS JOIN LATERAL memory_use_stats(m.id) s
           WHERE m.kind IN ('procedure', 'lesson') AND m.status = 'candidate'
           ORDER BY s.successes DESC, m.created_at DESC LIMIT %s""", (limit,)).fetchall()
    return [dict(r) for r in rows]
