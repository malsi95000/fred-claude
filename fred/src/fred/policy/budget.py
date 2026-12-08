"""BudgetGuard (§4.2) : façade Python des fonctions contrôlées de la base (§5.6).

Toutes les vérifications (plafonds, enveloppes, conversion de devise, arbre de tâches) sont faites
par PostgreSQL ; ce module ne fait que les appeler et traduire leurs refus.
"""

from __future__ import annotations

from uuid import UUID

import psycopg
from psycopg import errors as pgerr

from ..contracts import Money, ReservationKind
from ..errors import BudgetExceeded


class BudgetGuard:
    def reserve(self, conn: psycopg.Connection, category: str, amount: Money, kind: ReservationKind,
                task_id: UUID | None, parent_reservation_id: UUID | None = None, reason: str = "") -> UUID:
        try:
            row = conn.execute("SELECT budget_reserve(%s, %s, %s, %s, %s, %s, %s) AS id",
                               (category, amount.micros, amount.currency, kind.value,
                                parent_reservation_id, task_id, reason)).fetchone()
        except pgerr.RaiseException as exc:
            raise BudgetExceeded(exc.diag.message_primary or str(exc)) from exc
        return row["id"]

    def commit(self, conn: psycopg.Connection, reservation_id: UUID, actual: Money,
               llm_call_id: UUID | None = None, reason: str = "engagement") -> int:
        row = conn.execute("SELECT budget_commit(%s, %s, %s, %s, %s) AS eur",
                           (reservation_id, actual.micros, actual.currency, llm_call_id, reason)).fetchone()
        return row["eur"]

    def release(self, conn: psycopg.Connection, reservation_id: UUID) -> None:
        conn.execute("SELECT budget_release(%s)", (reservation_id,))

    def close(self, conn: psycopg.Connection, envelope_id: UUID) -> int:
        row = conn.execute("SELECT budget_close(%s) AS eur", (envelope_id,)).fetchone()
        return row["eur"]
