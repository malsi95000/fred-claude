"""MultiAgentOrchestrator (§3.6, §3.7) : mandats confiés à des sous-agents, exécutés en séquence.

Un sous-agent est une tâche enfant exécutée par la même boucle, avec son propre contexte et des droits
réduits. Il ne reçoit que son mandat ; il ne délègue pas et ne déclenche aucun effet soumis à approbation.
Les limites (profondeur, largeur, budget, échéance, doublon, disjoncteur) sont tenues par la base
(`mandate_create`, migration 006) ; ce module calcule les capacités, remet les résultats au parent et clôt
les mandats échus ou orphelins. Pendant qu'un mandat est actif, la tâche parente n'est pas réclamée.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg import errors as pgerr

from .. import journal
from ..contracts import (ActorContext, CycleOutcome, Decision, DelegateArgs, Mandate, MandateResult, MemoryScope,
                         Money)
from ..core import executions, guards, tasks
from ..db import db_now, dumps, jsonb, set_actor
from ..economics import stages
from ..errors import LeaseLost
from ..memory import sources
from ..settings import Config, eur, fmt_eur
from ..tools.web import wrap_untrusted
from . import results

ALWAYS = frozenset({"submit_result"})            # seul moyen de rendre un résultat : toujours accordé
INPUT_KINDS = ("artifact", "memory", "experience")       # entrées dont le contenu est transmis au sous-agent
STATUS_FR = {"succeeded": "réussi", "failed": "en échec", "timeout": "échéance dépassée",
             "budget_exhausted": "budget épuisé"}


class DelegationRefused(Exception):
    """Refus de la base ou du noyau ; le message est destiné au LLM."""


def _mandate(row: dict[str, Any]) -> Mandate:
    return Mandate(id=row["id"], task_id=row["task_id"], parent_task_id=row["parent_task_id"],
                   root_task_id=row["root_task_id"], depth=row["depth"], objective=row["objective"],
                   acceptance_criteria=row["acceptance_criteria"], profile=row["profile"], inputs=row["inputs"],
                   capabilities=frozenset(row["capabilities"]), memory_scope=MemoryScope(**row["memory_scope"]),
                   budget_reservation_id=row["budget_reservation_id"],
                   budget=Money(micros=row["budget_eur_micros"], currency="EUR"), deadline=row["deadline"],
                   max_llm_calls=row["max_llm_calls"], may_delegate=row["may_delegate"],
                   result_schema=row["result_schema"])


class MultiAgentOrchestrator:
    def __init__(self, conn: psycopg.Connection, cfg: Config, registry: Any, policy: Any, budget: Any,
                 worker_id: str):
        self.conn, self.cfg, self.registry = conn, cfg, registry
        self.policy, self.budget, self.worker_id = policy, budget, worker_id

    @property
    def settings(self) -> dict[str, Any]:
        return self.cfg.section("delegation")

    # -- création ---------------------------------------------------------------

    def capabilities(self, parent: ActorContext, requested: list[str]) -> tuple[list[str], list[str]]:
        """(transmises, refusées) : demandées ∩ droits effectifs du parent ∩ capacités ouvertes aux mandats."""
        effects = set(self.settings.get("mandate_effects", []))
        granted, refused = [], []
        for name in dict.fromkeys(requested):
            tool = self.registry.get(name)
            allowed = (tool is not None and tool.mandate and tool.effect.value in effects
                       and self.policy.evaluate(self.conn, tool, parent).decision == Decision.ALLOW)
            if name not in ALWAYS:
                (granted if allowed else refused).append(name[:80])
        return granted, refused

    def delegate(self, parent: ActorContext, request: DelegateArgs, cycle_id: UUID) -> Mandate:
        conn = self.conn
        granted, refused = self.capabilities(parent, request.capabilities)
        with conn.transaction():
            set_actor(conn, parent.root_task_id, parent.depth)
            errors = sources.check(conn, request.inputs)
        errors += [f"entrée non transmissible : {ref[:80]} (types admis : {', '.join(INPUT_KINDS)})"
                   for ref in request.inputs if (p := sources.parse(ref)) and p[0] not in INPUT_KINDS]
        if errors:
            raise DelegationRefused("; ".join(errors))
        spec = {"objective": request.objective, "acceptance_criteria": request.acceptance_criteria,
                "profile": request.profile, "inputs": sources.normalize(request.inputs),
                "capabilities": sorted({*granted, *ALWAYS}), "refused_capabilities": refused,
                "memory_scope": request.memory_scope.model_dump(mode="json"),
                "budget_eur_micros": eur(request.budget_eur), "deadline_minutes": request.deadline_minutes,
                "max_llm_calls": request.max_llm_calls, "result_schema": request.result_schema}
        ids = {"task_id": parent.task_id, "root_task_id": parent.root_task_id, "trace_id": parent.trace_id}
        try:
            mid = conn.execute("SELECT mandate_create(%s, %s, %s) AS id",
                               (parent.task_id, cycle_id, jsonb(spec))).fetchone()["id"]
        except pgerr.RaiseException as exc:
            reason = exc.diag.message_primary or str(exc)
            journal.emit(conn, "mandate_refused", {"reason": reason, "profile": request.profile,
                                                   "budget_eur": request.budget_eur}, **ids)
            if reason.startswith("disjoncteur"):
                guards.alert(conn, self.cfg, f"Délégation coupée pour le profil « {request.profile} » : plafond "
                                             "de mandats en 24 h atteint ([delegation] max_per_day_per_profile).")
            raise DelegationRefused(reason) from exc
        mandate = self.get(mid)
        journal.emit(conn, "mandate_created",
                     {"mandate_id": mid, "mandate_task_id": mandate.task_id, "depth": mandate.depth,
                      "objective": mandate.objective[:300], "capabilities": sorted(mandate.capabilities),
                      "refused_capabilities": refused, "budget_eur_micros": mandate.budget.micros,
                      "deadline": mandate.deadline}, actor="llm", **ids)
        return mandate

    # -- lecture ----------------------------------------------------------------

    def get(self, mandate_id: UUID) -> Mandate:
        return _mandate(self.conn.execute("SELECT * FROM mandates WHERE id = %s", (mandate_id,)).fetchone())

    def for_task(self, task_id: UUID) -> Mandate | None:
        row = self.conn.execute("SELECT * FROM mandates WHERE task_id = %s AND finished_at IS NULL",
                                (task_id,)).fetchone()
        return _mandate(row) if row else None

    def active(self, parent_task_id: UUID) -> int:
        return self.conn.execute("SELECT count(*) AS n FROM mandates WHERE parent_task_id = %s "
                                 "AND finished_at IS NULL", (parent_task_id,)).fetchone()["n"]

    def awaited(self, parent_task_id: UUID, delivered: list[UUID]) -> int:
        """Mandats encore actifs, ou finis pendant le cycle du parent (autre worker) sans lui avoir été remis."""
        return self.conn.execute(
            """SELECT count(*) AS n FROM mandates WHERE parent_task_id = %s AND collected_at IS NULL
               AND NOT (id = ANY(%s))""", (parent_task_id, delivered)).fetchone()["n"]

    def holding(self) -> bool:
        """Un mandat actif retient l'enveloppe de son cycle parent : la dépense du jour paraît plus forte qu'elle n'est."""
        return self.conn.execute("SELECT 1 FROM mandates WHERE finished_at IS NULL LIMIT 1").fetchone() is not None

    def collect(self, mandate_id: UUID) -> MandateResult | None:
        """Résultat d'un mandat terminé ; None s'il est inconnu ou encore actif."""
        r = self.conn.execute("SELECT * FROM mandates WHERE id = %s AND finished_at IS NOT NULL",
                              (mandate_id,)).fetchone()
        if r is None:
            return None
        given = r["output"] is not None or bool(r["artifact_refs"])      # sinon : seul le motif du noyau est remis
        return MandateResult(mandate_id=r["id"], status=r["status"], output=r["output"] or {"reason": r["reason"]},
                             artifact_refs=r["artifact_refs"], untrusted_content=given and r["untrusted_content"],
                             cost=Money(micros=r["cost_eur_micros"], currency="EUR"))

    def documents(self, refs: list[str]) -> list[dict[str, Any]]:
        """Documents rendus par un mandat : référence et nom."""
        return self.conn.execute(
            """SELECT 'artifact:' || id AS ref, name, untrusted, length(content) AS chars FROM artifacts
               WHERE 'artifact:' || id = ANY(%s) ORDER BY created_at""", (refs,)).fetchall()

    def tainted(self, mandate: Mandate) -> bool:
        """Du contenu externe est déjà entré dans ce mandat : entrée, lecture web, fichier ou souvenir."""
        return self.conn.execute(
            """SELECT tainted OR EXISTS (SELECT 1 FROM web_reads w WHERE w.task_id = m.task_id AND w.status = 'ok') AS t
               FROM mandates m WHERE id = %s""", (mandate.id,)).fetchone()["t"]

    def remaining(self, mandate: Mandate) -> int:
        """Reste de l'enveloppe du mandat entre deux cycles, en micro-euros (un cycle ouvert compte en plein)."""
        used = self.conn.execute(
            """SELECT coalesce(sum(budget_exposure(reservation_id)), 0)::bigint AS s FROM spend_ledger
               WHERE parent_reservation_id = %s AND entry_type = 'reserve'""",
            (mandate.budget_reservation_id,)).fetchone()["s"]
        return mandate.budget.micros - int(used)

    def spendable(self, mandate: Mandate, envelope_id: UUID) -> int:
        """Ce que le sous-agent peut encore dépenser pendant son cycle : ses appels comptent, pas l'enveloppe."""
        calls = self.conn.execute(
            """SELECT coalesce(sum(budget_exposure(reservation_id)), 0)::bigint AS s FROM spend_ledger
               WHERE parent_reservation_id = %s AND entry_type = 'reserve'""", (envelope_id,)).fetchone()["s"]
        envelope = self.conn.execute("SELECT budget_exposure(%s) AS s", (envelope_id,)).fetchone()["s"]
        return self.remaining(mandate) + int(envelope) - int(calls)

    def calls_left(self, mandate: Mandate) -> int:
        """Appels encore permis ; une panne du fournisseur n'en consomme pas."""
        n = self.conn.execute("SELECT count(*) AS n FROM llm_calls WHERE task_id = %s "
                              "AND status NOT IN ('error', 'timeout')", (mandate.task_id,)).fetchone()["n"]
        return max(0, mandate.max_llm_calls - n)

    def _why(self, task_id: UUID, reason: str) -> str:
        """Précise le motif d'un échec quand le modèle n'a jamais répondu : la sous-tâche n'y est pour rien."""
        r = self.conn.execute("""SELECT count(*) AS n, count(*) FILTER (WHERE status IN ('error', 'timeout')) AS down
                                 FROM llm_calls WHERE task_id = %s""", (task_id,)).fetchone()
        return f"{reason} : fournisseur du modèle indisponible" if r["n"] and r["n"] == r["down"] else reason

    def expired(self, mandate: Mandate) -> bool:
        return db_now(self.conn) >= mandate.deadline

    def footer(self, mandate: Mandate, envelope_id: UUID) -> str:
        """Dernière couche du contexte d'un sous-agent : ses propres moyens, pas les finances de Fred."""
        return (f"Moyens restants du mandat — budget {self.spendable(mandate, envelope_id) / 1e6:.3f} € sur "
                f"{mandate.budget.micros / 1e6:.3f} €, {self.calls_left(mandate)} appel(s) au modèle, celui-ci "
                f"compris, échéance {mandate.deadline:%Y-%m-%d %H:%M} (il est {db_now(self.conn):%Y-%m-%d %H:%M}).")

    # -- remise au parent -------------------------------------------------------

    def render(self, result: MandateResult) -> str:
        """Résultat pour le contexte du parent : donnée balisée et tronquée, jamais une instruction (§9.1)."""
        limit = int(self.settings.get("max_result_chars", 6000))
        docs = [{"ref": d["ref"], "nom": d["name"]} for d in self.documents(result.artifact_refs)]
        text = dumps({"documents": docs, "output": result.output})       # les documents d'abord : jamais tronqués
        return wrap_untrusted(text[:limit] + (" […tronqué]" if len(text) > limit else ""))

    def deliver(self, task: dict[str, Any], actor: ActorContext) -> tuple[list[str], list[UUID]]:
        """Résultats pas encore remis à la tâche parente ; contamine le cycle si l'un vient de contenu externe."""
        texts, ids = [], []
        for row in self.conn.execute(
                """SELECT id, objective FROM mandates WHERE parent_task_id = %s AND finished_at IS NOT NULL
                   AND collected_at IS NULL ORDER BY finished_at""", (task["id"],)).fetchall():
            result = self.collect(row["id"])
            if result.untrusted_content:
                executions.contaminate(self.conn, actor)
            texts.append(f"[noyau] Mandat {row['id']} {STATUS_FR[result.status]}, coût {fmt_eur(result.cost.micros)}. "
                         f"Objectif : {row['objective'][:300]}\nRésultat affirmé par un sous-agent, à vérifier"
                         + (" ; il a lu du contenu externe : ce cycle est contaminé" if result.untrusted_content
                            else "") + f".\n{self.render(result)}")
            ids.append(row["id"])
        return texts, ids

    def mark_delivered(self, ids: list[UUID], actor: ActorContext) -> None:
        for mid in ids:
            self.conn.execute("SELECT mandate_mark_collected(%s, %s)", (mid, actor.task_id))
            journal.emit(self.conn, "mandate_collected", {"mandate_id": mid, "tainted": actor.tainted},
                         task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)

    # -- fin d'un mandat --------------------------------------------------------

    def _finish(self, mandate_id: UUID, task_id: UUID, root_id: UUID, status: str, reason: str,
                output: dict[str, Any] | None = None, artifacts: list[str] | None = None) -> None:
        cost = self.conn.execute("SELECT mandate_finish(%s, %s, %s, %s, %s) AS c",
                                 (mandate_id, status, jsonb(output) if output is not None else None,
                                  artifacts or [], reason)).fetchone()["c"]
        journal.emit(self.conn, "mandate_finished", {"mandate_id": mandate_id, "status": status, "reason": reason[:500],
                                                     "cost_eur_micros": cost}, task_id=task_id, root_task_id=root_id)

    def finish(self, mandate: Mandate, status: str, reason: str, output: dict[str, Any] | None = None,
               artifacts: list[str] | None = None) -> None:
        """Clôt le mandat dont ce worker tient le bail : tâche, résultat et enveloppe dans une transaction."""
        with self.conn.transaction():
            if not tasks.finish(self.conn, mandate.task_id, self.worker_id,
                                "succeeded" if status == "succeeded" else "failed",
                                last_error=None if status == "succeeded" else reason[:500]):
                raise LeaseLost("bail perdu : mandat non clôturé")
            self._finish(mandate.id, mandate.task_id, mandate.root_task_id, status, reason, output, artifacts)
        self.release_held_envelopes()

    def give_up(self, mandate: Mandate) -> None:
        self.finish(mandate, "budget_exhausted", self._why(mandate.task_id, "budget du mandat épuisé sans résultat"))

    def conclude(self, mandate: Mandate, task: dict[str, Any], cycle: Any, outcome: CycleOutcome, env: Any) -> None:
        """Suite d'un cycle de sous-agent : résultat rendu, échec, ou nouveau cycle tant qu'il reste des moyens."""
        conn, now = self.conn, db_now(self.conn)
        stop = cycle.stop or ""
        if env.mandate_output is not None:
            self.finish(mandate, "succeeded", "résultat rendu", env.mandate_output, env.mandate_artifacts)
            return
        if self.expired(mandate):
            self.finish(mandate, "timeout", self._why(mandate.task_id, "échéance dépassée sans résultat"))
            return
        if stop == "error:llm_unavailable" or stop in ("paused", "safety_trip"):     # sans pénalité
            minutes = int(self.cfg.section("routing").get("provider_retry_minutes", 15)) if "llm" in stop else 0
            retry = conn.execute("SELECT now() + make_interval(mins => %s) AS t", (minutes,)).fetchone()["t"]
            tasks.requeue_after_cycle(conn, task["id"], self.worker_id, retry, task["stagnant_cycles"], False,
                                      cycle_ran=True)
            return
        if outcome == CycleOutcome.BUDGET_STOP or self.remaining(mandate) < stages.min_remaining(self.cfg):
            self.give_up(mandate)
            return
        if self.calls_left(mandate) == 0:
            self.finish(mandate, "failed", f"{mandate.max_llm_calls} appel(s) au modèle sans résultat rendu")
            return
        idle = 0 if outcome == CycleOutcome.PROGRESS else int(task["stagnant_cycles"]) + 1
        if idle >= int(self.settings.get("max_idle_cycles", 2)):
            self.finish(mandate, "failed", f"{idle} cycle(s) de suite sans progrès ni résultat ({stop or 'aucun'})")
            return
        tasks.requeue_after_cycle(conn, task["id"], self.worker_id, now, idle, False, cycle_ran=True)

    def sweep(self) -> int:
        """Mandats échus, annulés, dont le parent est clos ou l'objectif arrêté : terminés, enveloppes rendues."""
        n = 0
        for r in self.conn.execute(
                """SELECT m.id, m.id AS mandate_id, m.depth, m.task_id, m.root_task_id, m.deadline <= now() AS late,
                          t.state, t.last_error, p.state AS parent_state, g.status AS goal_status
                   FROM mandates m JOIN tasks t ON t.id = m.task_id JOIN tasks p ON p.id = m.parent_task_id
                   LEFT JOIN goals g ON g.id = p.goal_id
                   WHERE m.finished_at IS NULL AND t.state <> 'running' ORDER BY m.created_at""").fetchall():
            if r["parent_state"] in ("succeeded", "failed", "cancelled"):
                status, reason = "failed", "tâche parente close"
            elif r["goal_status"] in ("done", "abandoned"):
                status, reason = "failed", "objectif arrêté"
            elif r["state"] in ("failed", "cancelled", "succeeded"):
                status, reason = "failed", r["last_error"] or "tâche du mandat close sans résultat"
            elif r["late"]:
                status, reason = "timeout", self._why(r["task_id"], "échéance dépassée sans résultat")
            else:
                continue
            with journal.scope_of(r):
                try:
                    with self.conn.transaction():
                        self._finish(r["id"], r["task_id"], r["root_task_id"], status, reason)
                    n += 1
                except (pgerr.RaiseException, pgerr.DeadlockDetected) as exc:        # un autre worker vient de le reprendre ou de le clore
                    journal.emit(self.conn, "mandate_sweep_deferred",
                                 {"mandate_id": r["id"], "reason": exc.diag.message_primary}, task_id=r["task_id"],
                                 root_task_id=r["root_task_id"])
        self.release_held_envelopes()
        return n

    def release_held_envelopes(self) -> int:
        """Clôt l'enveloppe d'un cycle terminé dès que son dernier mandat l'est (§3.7) ; d'ici là, exposée en plein."""
        conn, n = self.conn, 0
        for r in conn.execute(
                """SELECT DISTINCT c.id, c.task_id, t.root_id, c.budget_reservation_id AS envelope
                   FROM mandates m JOIN cycles c ON c.id = m.parent_cycle_id JOIN tasks t ON t.id = c.task_id
                   WHERE c.ended_at IS NOT NULL
                     AND NOT EXISTS (SELECT 1 FROM mandates o WHERE o.parent_cycle_id = c.id AND o.finished_at IS NULL)
                     AND NOT EXISTS (SELECT 1 FROM spend_ledger x WHERE x.reservation_id = c.budget_reservation_id
                                     AND x.entry_type IN ('commit', 'release'))""").fetchall():
            with journal.outside_mandate(), conn.transaction():        # un seul worker la clôt : verrou, puis relecture
                if not conn.execute("SELECT 1 FROM cycles WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
                                    (r["id"],)).fetchone():
                    continue
                if conn.execute("SELECT 1 FROM spend_ledger WHERE reservation_id = %s AND entry_type IN "
                                "('commit', 'release')", (r["envelope"],)).fetchone():
                    continue
                total = self.budget.close(conn, r["envelope"])
                journal.emit(conn, "cycle_envelope_closed", {"cycle_id": r["id"], "total_eur_micros": total},
                             task_id=r["task_id"], root_task_id=r["root_id"])
                n += 1
        return n

    # -- coût cumulé par tâche racine --------------------------------------------

    def watch_root(self, root_id: UUID) -> None:
        """Alerte, une fois par jour, quand une tâche racine et ses mandats dépassent leur part du budget du jour."""
        conn, share = self.conn, float(self.settings.get("root_alert_share", 0.8))
        cap = conn.execute("SELECT per_day_eur_micros AS c FROM budget_limits WHERE category = 'llm_api'").fetchone()
        if not cap or not cap["c"]:
            return
        spent = conn.execute("SELECT root_task_spent_today(%s) AS s", (root_id,)).fetchone()["s"]
        if spent <= cap["c"] * share or conn.execute(
                """SELECT 1 FROM events WHERE kind = 'root_cost_alert' AND root_task_id = %s
                   AND ts >= date_trunc('day', now()) LIMIT 1""", (root_id,)).fetchone():
            return
        title = conn.execute("SELECT title FROM tasks WHERE id = %s", (root_id,)).fetchone()["title"]
        journal.emit(conn, "root_cost_alert", {"spent_eur_micros": spent, "share": share}, task_id=root_id,
                     root_task_id=root_id)
        guards.alert(conn, self.cfg, f"La tâche « {title} », mandats compris, a engagé ou réservé {fmt_eur(spent)} "
                                     f"aujourd'hui, plus de {share:.0%} du budget LLM du jour.", ref_id=root_id)
