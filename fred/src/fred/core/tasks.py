"""TaskRepository (§5.3) : réclamation, baux, transitions avec jeton de clôture, revue unique."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import errors as pgerr

from .. import journal
from ..contracts import Money
from ..errors import LeaseLost

# Ordre : premier démarrage, revue, puis l'objectif permanent le plus en retard sur la part que Fred lui a
# allouée ce mois-ci (parts égales sans allocation : importance égale des trois objectifs, mémo V2.5.1),
# puis la priorité. Un mandat passe avant les étapes : son budget est déjà réservé et sa tâche parente, qui
# n'est pas réclamée tant qu'un de ses mandats est actif, l'attend. Les tâches d'un objectif bloqué (tranche épuisée), en attente ou différé ne sont pas
# réclamées.
CLAIMABLE = """t.state IN ('ready', 'retry_wait') AND NOT t.needs_review
    AND (g.id IS NULL OR g.status NOT IN ('blocked', 'waiting_owner', 'proposed', 'done', 'abandoned'))
    AND NOT EXISTS (SELECT 1 FROM mandates m WHERE m.parent_task_id = t.id AND m.finished_at IS NULL)"""

CLAIM_SQL = """
WITH spent AS (
  SELECT g.goal_domain AS domain, sum(budget_exposure(r.reservation_id))::float8 AS s
  FROM spend_ledger r JOIN tasks tt ON tt.id = r.task_id JOIN goals g ON g.id = tt.goal_id
  WHERE r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL
    AND r.created_at >= date_trunc('month', now())
  GROUP BY g.goal_domain
), planned AS (
  SELECT DISTINCT ON (goal_domain) goal_domain AS domain, planned_eur_micros::float8 AS p
  FROM objective_allocations WHERE month = date_trunc('month', now())::date
  ORDER BY goal_domain, created_at DESC
), has_plan AS (
  SELECT EXISTS (SELECT 1 FROM planned) AS any
)
UPDATE tasks
SET state = 'running', worker_id = %(worker)s, lease_until = now() + make_interval(secs => %(lease)s),
    attempt = attempt + 1, updated_at = now()
WHERE id = (
  SELECT t.id FROM tasks t
  LEFT JOIN goals g ON g.id = t.goal_id
  LEFT JOIN spent s ON s.domain = g.goal_domain
  LEFT JOIN planned p ON p.domain = g.goal_domain
  CROSS JOIN has_plan h
  WHERE """ + CLAIMABLE + """ AND t.run_after <= now()
  ORDER BY (t.kind = 'first_start') DESC, (t.kind = 'review') DESC, (t.kind = 'mandate') DESC,
           (coalesce(s.s, 0) + 1) / greatest(coalesce(p.p, CASE WHEN h.any THEN 0 ELSE 1 END), 1),
           t.priority DESC, t.run_after
  LIMIT 1
  FOR UPDATE OF t SKIP LOCKED
)
RETURNING *
"""


def claim_next(conn: psycopg.Connection, worker_id: str, lease_s: float) -> dict[str, Any] | None:
    return conn.execute(CLAIM_SQL, {"worker": worker_id, "lease": lease_s}).fetchone()


def seconds_until_next(conn: psycopg.Connection) -> float | None:
    """Délai avant la prochaine tâche réclamable, selon les mêmes conditions que claim_next."""
    s = conn.execute("SELECT extract(epoch FROM (min(t.run_after) - now())) AS s FROM tasks t "
                     "LEFT JOIN goals g ON g.id = t.goal_id WHERE " + CLAIMABLE).fetchone()["s"]
    return None if s is None else float(s)


def heartbeat(conn: psycopg.Connection, task_id: UUID, worker_id: str, lease_s: float) -> bool:
    """Renouvelle le bail ; False : bail perdu ou repris."""
    row = conn.execute(
        """UPDATE tasks SET lease_until = now() + make_interval(secs => %s)
           WHERE id = %s AND worker_id = %s AND state = 'running' AND lease_until > now()
           RETURNING id""", (lease_s, task_id, worker_id)).fetchone()
    return row is not None


def lease_held(conn: psycopg.Connection, task_id: UUID, worker_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM tasks WHERE id = %s AND worker_id = %s AND state = 'running' "
                       "AND lease_until > now()", (task_id, worker_id)).fetchone()
    return row is not None


def get(conn: psycopg.Connection, task_id: UUID) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()


def finish(conn: psycopg.Connection, task_id: UUID, worker_id: str, new_state: str,
           last_error: str | None = None) -> bool:
    """Transition finale depuis running, avec jeton de clôture (worker et bail encore valide)."""
    row = conn.execute(
        """UPDATE tasks SET state = %s, last_error = coalesce(%s, last_error), worker_id = NULL,
                            lease_until = NULL, updated_at = now()
           WHERE id = %s AND state = 'running' AND worker_id = %s AND lease_until > now()
           RETURNING id""", (new_state, last_error, task_id, worker_id)).fetchone()
    return row is not None


def requeue_after_cycle(conn: psycopg.Connection, task_id: UUID, worker_id: str, run_after: datetime,
                        stagnant_cycles: int, needs_review: bool, *, cycle_ran: bool) -> bool:
    row = conn.execute(
        """UPDATE tasks
           SET state = 'ready', run_after = %s, stagnant_cycles = %s, needs_review = %s,
               cycles_since_review = cycles_since_review + %s, attempt = 0,
               worker_id = NULL, lease_until = NULL, updated_at = now()
           WHERE id = %s AND state = 'running' AND worker_id = %s AND lease_until > now()
           RETURNING id""",
        (run_after, stagnant_cycles, needs_review, 1 if cycle_ran else 0, task_id, worker_id)).fetchone()
    return row is not None


def park_waiting_approval(conn: psycopg.Connection, task_id: UUID, worker_id: str) -> bool:
    """running → waiting_approval (jeton de clôture) : la tâche attend la décision, les autres avancent."""
    row = conn.execute(
        """UPDATE tasks SET state = 'waiting_approval', cycles_since_review = cycles_since_review + 1,
                            attempt = 0, worker_id = NULL, lease_until = NULL, updated_at = now()
           WHERE id = %s AND state = 'running' AND worker_id = %s AND lease_until > now()
           RETURNING id""", (task_id, worker_id)).fetchone()
    return row is not None


def close_review_and_schedule_next(conn: psycopg.Connection, review_id: UUID, worker_id: str,
                                   delay_s: float) -> UUID | None:
    """Clôture de la revue et planification de la suivante, dans UNE transaction (§5.3)."""
    with conn.transaction():
        done = conn.execute(
            """UPDATE tasks SET state = 'succeeded', worker_id = NULL, lease_until = NULL, updated_at = now()
               WHERE id = %s AND state = 'running' AND worker_id = %s AND lease_until > now()
               RETURNING id""", (review_id, worker_id)).fetchone()
        if not done:
            raise LeaseLost("bail perdu : revue non clôturée")
        conn.execute("""UPDATE tasks SET cycles_since_review = 0, updated_at = now()
                        WHERE state IN ('created', 'ready', 'retry_wait') AND kind <> 'review'""")
        row = conn.execute(
            """INSERT INTO tasks (kind, title, profile, run_after, priority)
               VALUES ('review', 'Revue autonome', 'planning', now() + make_interval(secs => %s), 40)
               RETURNING id""", (delay_s,)).fetchone()
    return row["id"]


SCHEDULE_REVIEW_SQL = """
INSERT INTO tasks (kind, title, profile, run_after, priority)
VALUES ('review', 'Revue autonome', 'planning', %(run_after)s, 40)
ON CONFLICT (kind) WHERE kind = 'review' AND state IN ('created', 'ready', 'running', 'retry_wait')
DO UPDATE SET run_after = CASE WHEN %(advance)s THEN least(tasks.run_after, EXCLUDED.run_after)
                               ELSE EXCLUDED.run_after END,
              updated_at = now()
   WHERE tasks.state <> 'running'
RETURNING id
"""


def schedule_open_review(conn: psycopg.Connection, run_after: datetime, *, advance_only: bool) -> UUID | None:
    """Replanifie la revue ouverte ; n'en crée une qu'en son absence (jamais deux, §6.2)."""
    row = conn.execute(SCHEDULE_REVIEW_SQL, {"run_after": run_after, "advance": advance_only}).fetchone()
    return row["id"] if row else None


def ensure_open_review(conn: psycopg.Connection) -> UUID | None:
    """Au moins une revue ouverte : la crée si elle manque, sans toucher à celle qui existe."""
    row = conn.execute(
        """INSERT INTO tasks (kind, title, profile, run_after, priority)
           VALUES ('review', 'Revue autonome', 'planning', now() + interval '10 minutes', 40)
           ON CONFLICT (kind) WHERE kind = 'review' AND state IN ('created', 'ready', 'running', 'retry_wait')
           DO NOTHING RETURNING id""").fetchone()
    if row:
        journal.emit(conn, "review_created", {"review_id": row["id"], "reason": "aucune revue ouverte"})
    return row["id"] if row else None


def ensure_first_start(conn: psycopg.Connection) -> UUID | None:
    row = conn.execute(
        """INSERT INTO tasks (kind, title, profile, priority, max_attempts)
           VALUES ('first_start', 'Premier démarrage', 'planning', 90, 3)
           ON CONFLICT (kind) WHERE kind = 'first_start' DO NOTHING RETURNING id""").fetchone()
    if row:
        journal.emit(conn, "first_start_created", {"task_id": row["id"]}, task_id=row["id"],
                     root_task_id=row["id"])
    return row["id"] if row else None


def recover_expired_leases(conn: psycopg.Connection, budget: Any) -> list[dict[str, Any]]:
    """Reprise après crash (§6.3, §5.6) : baux expirés remis en file, réservations des cycles morts engagées."""
    recovered = []
    with conn.transaction():
        rows = conn.execute(
            """UPDATE tasks
               SET state = CASE WHEN attempt >= max_attempts THEN 'failed' ELSE 'ready' END,
                   last_error = CASE WHEN attempt >= max_attempts THEN 'trop de reprises après crash'
                                     ELSE last_error END,
                   worker_id = NULL, lease_until = NULL, updated_at = now()
               WHERE state = 'running' AND lease_until < now()
               RETURNING id, root_id, depth, state, kind,
                         (SELECT m.id FROM mandates m WHERE m.task_id = tasks.id) AS mandate_id""").fetchall()
        for r in rows:
            with journal.scope_of(r):
                journal.emit(conn, "lease_recovered", {"task_id": r["id"], "new_state": r["state"]}, task_id=r["id"],
                             root_task_id=r["root_id"])
            recovered.append(r)
    for cyc in conn.execute(
            """SELECT c.id, c.budget_reservation_id FROM cycles c JOIN tasks t ON t.id = c.task_id
               WHERE c.ended_at IS NULL AND t.state <> 'running'""").fetchall():
        try:
            close_dead_cycle(conn, budget, cyc["id"], cyc["budget_reservation_id"])
        except (pgerr.RaiseException, pgerr.DeadlockDetected) as exc:     # le worker dépossédé dépense encore
            journal.emit(conn, "cycle_recovery_deferred", {"cycle_id": cyc["id"], "reason": exc.diag.message_primary})
    return recovered


def lock_open_cycle(conn: psycopg.Connection, cycle_id: UUID, *, wait: bool = True) -> bool:
    """Un seul worker solde un cycle : verrou, puis relecture. NO KEY : un appel en cours référence ce cycle."""
    return conn.execute("SELECT 1 FROM cycles WHERE id = %s AND ended_at IS NULL FOR NO KEY UPDATE"
                        + ("" if wait else " SKIP LOCKED"), (cycle_id,)).fetchone() is not None


OPEN_CHILDREN_SQL = """
SELECT r.reservation_id, r.reservation_kind, r.amount_micros, r.currency FROM spend_ledger r
WHERE r.parent_reservation_id = %s AND r.entry_type = 'reserve'
  AND NOT EXISTS (SELECT 1 FROM spend_ledger o WHERE o.reservation_id = r.reservation_id
                  AND o.entry_type IN ('commit', 'release'))
"""


def settle_envelope(conn: psycopg.Connection, budget: Any, envelope_id: UUID, reason: str) -> int:
    """Fin d'un cycle : engage au montant réservé les appels restés ouverts, puis clôt l'enveloppe.

    Un mandat encore actif garde l'enveloppe ouverte, exposée en plein (§3.7) ; elle sera close avec le dernier
    d'entre eux. Renvoie le coût propre du cycle, mandats non compris (ils ont leurs propres cycles)."""
    held = False
    for leaf in conn.execute(OPEN_CHILDREN_SQL, (envelope_id,)).fetchall():
        if leaf["reservation_kind"] == "mandate_envelope":
            held = True
            continue
        budget.commit(conn, leaf["reservation_id"], Money(micros=leaf["amount_micros"], currency=leaf["currency"]),
                      reason=reason)
    is_open = conn.execute("""SELECT NOT EXISTS (SELECT 1 FROM spend_ledger WHERE reservation_id = %s
                              AND entry_type IN ('commit', 'release')) AS o""", (envelope_id,)).fetchone()["o"]
    if is_open and not held:
        budget.close(conn, envelope_id)
    return int(conn.execute(
        """SELECT coalesce(sum(budget_exposure(reservation_id)), 0)::bigint AS s FROM spend_ledger
           WHERE parent_reservation_id = %s AND entry_type = 'reserve'
             AND reservation_kind <> 'mandate_envelope'""", (envelope_id,)).fetchone()["s"])


def close_dead_cycle(conn: psycopg.Connection, budget: Any, cycle_id: UUID, envelope_id: UUID | None) -> None:
    """Engage au montant réservé (hypothèse prudente) les réservations restées ouvertes, puis clôt l'enveloppe."""
    owner = conn.execute("""SELECT t.id AS task_id, t.root_id AS root_task_id, t.depth, m.id AS mandate_id
                            FROM cycles c JOIN tasks t ON t.id = c.task_id LEFT JOIN mandates m ON m.task_id = t.id
                            WHERE c.id = %s""", (cycle_id,)).fetchone()
    ids = {k: owner[k] for k in ("task_id", "root_task_id")}
    with journal.scope_of(owner), conn.transaction():
        if not lock_open_cycle(conn, cycle_id, wait=False):        # un autre worker s'en charge, ou l'a fait
            return
        # Effets interrompus : externe non idempotent → issue inconnue (jamais rejoué) ; interne → échec.
        # Toute exécution `running` de la tâche appartient au cycle mort (une tâche n'a qu'un cycle à la fois),
        # y compris une action approuvée proposée lors d'un cycle précédent.
        for x in conn.execute(
                """UPDATE tool_executions
                   SET state = CASE WHEN effect_class IN ('external_write', 'financial') THEN 'unknown'
                                    ELSE 'failed' END,
                       finished_at = now(), policy_reason = coalesce(policy_reason, '') || ' ; interrompue par un crash'
                   WHERE state = 'running'
                     AND (cycle_id = %s OR task_id = (SELECT task_id FROM cycles WHERE id = %s))
                   RETURNING id, tool, state""", (cycle_id, cycle_id)).fetchall():
            journal.emit(conn, "execution_interrupted", {"execution_id": x["id"], "tool": x["tool"],
                                                         "state": x["state"]}, **ids)
            for res in conn.execute(                    # dépense de l'action : engagée au réservé, par prudence
                    """SELECT r.reservation_id, r.amount_micros, r.currency FROM spend_ledger r
                       WHERE r.entry_type = 'reserve' AND r.reservation_kind = 'expense'
                         AND r.reason LIKE %s
                         AND NOT EXISTS (SELECT 1 FROM spend_ledger o WHERE o.reservation_id = r.reservation_id
                                         AND o.entry_type IN ('commit', 'release'))""",
                    (f"%exécution {x['id']}%",)).fetchall():
                budget.commit(conn, res["reservation_id"], Money(micros=res["amount_micros"],
                                                                  currency=res["currency"]),
                              reason="action interrompue par un crash : engagée au montant réservé")
            if x["state"] == "unknown":
                conn.execute("INSERT INTO outbox (kind, body, ref_id) VALUES ('blocker', %s, %s)",
                             (f"Crash pendant {x['tool']} (exécution {x['id']}) : issue inconnue, aucune répétition "
                              "automatique. Vérifiez l'effet puis tranchez avec fred resolve.", x["id"]))
        cost = settle_envelope(conn, budget, envelope_id, "engagé au montant réservé après crash") if envelope_id else 0
        conn.execute("""UPDATE cycles SET ended_at = now(), outcome = 'error', cost_eur_micros = %s,
                        summary = 'clos après crash' WHERE id = %s""", (cost, cycle_id))
        journal.emit(conn, "cycle_recovered", {"cycle_id": cycle_id, "cost_eur_micros": cost}, **ids)
