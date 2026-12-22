"""Registre fermé des outils (§6.4) et outils internes des phases 1 à 3.

Le registre est la seule source de vérité : le LLM ne fournit qu'un nom et des arguments ; la
classe d'effet est un attribut de l'outil enregistré, jamais un champ de la requête. Aucune
résolution dynamique de nom (`getattr`, import) : un nom inconnu reste inconnu.
"""

from __future__ import annotations

import hashlib
from typing import Literal
from uuid import UUID

from psycopg import errors as pgerr
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import causal, journal
from ..contracts import (ActorContext, EffectClass, GoalDomain, Money, ProjectAssessment, ProjectDecision,
                         RecordKind, TaskProfile, ToolArgs, ToolResult, ToolSpec)
from ..core import guards
from ..db import jsonb, set_actor
from ..economics import assessment as assess
from ..economics import balance, stages
from ..economics import snapshot as snap
from ..memory import recall as memory_recall
from ..memory import sources
from ..settings import eur, fmt_eur
from .base import InternalTool, ToolEnv, fail, normalize, ok
from .causal import CAUSAL_TOOLS
from .delegation import DELEGATION_TOOLS
from .files import ListFiles, ReadFile, WriteFile
from .sandbox import SandboxRun, changed_since
from .selfmod import SELFMOD_TOOLS
from .skills import SKILL_TOOLS
from .web import FetchUrl, WebSearch

__all__ = ["ToolEnv", "ToolRegistry", "TOOL_CLASSES", "InternalTool"]

SOURCED_KINDS = {RecordKind.FACT, RecordKind.LESSON, RecordKind.PROCEDURE}


def _ids(actor: ActorContext) -> dict:
    return {"task_id": actor.task_id, "root_task_id": actor.root_task_id, "trace_id": actor.trace_id}


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------

class Criterion(BaseModel):
    """Critère vérifiable par le noyau sans LLM (preuve criterion_met)."""
    model_config = ConfigDict(extra="forbid")
    type: Literal["artifact_exists", "check_passed"]
    path: str | None = Field(default=None, max_length=200)
    check: str | None = Field(default=None, pattern=r"^[a-z0-9_.-]{1,60}$")

    @model_validator(mode="after")
    def _complete(self) -> "Criterion":
        if self.type == "artifact_exists" and not self.path:
            raise ValueError("artifact_exists exige path")
        if self.type == "check_passed" and not self.check:
            raise ValueError("check_passed exige check")
        return self


class CreateGoalArgs(ToolArgs):
    kind: Literal["idea", "goal", "project"]
    title: str = Field(min_length=3, max_length=200)
    rationale: str = Field(min_length=3, max_length=4000)
    domain: GoalDomain = GoalDomain.PROJECT
    status: Literal["proposed", "active"] = "proposed"
    success_criteria: str | None = Field(default=None, max_length=2000)
    stop_criteria: str | None = Field(default=None, max_length=2000)
    priority: int = Field(default=50, ge=0, le=100)
    assessment: ProjectAssessment | None = None
    source_refs: list[str] = Field(default_factory=list, max_length=20)
    criteria: list[Criterion] = Field(default_factory=list, max_length=10)


class CreateTaskArgs(ToolArgs):
    goal_id: UUID
    title: str = Field(min_length=3, max_length=200)
    instructions: str = Field(min_length=3, max_length=8000)
    profile: str = "development"           # validé par le noyau : hors énumération -> profil par défaut
    acceptance_artifact: str | None = Field(default=None, max_length=200)
    acceptance_check: str | None = Field(default=None, pattern=r"^[a-z0-9_.-]{1,60}$")
    priority: int = Field(default=50, ge=0, le=100)


class WriteDocumentArgs(ToolArgs):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[^/\\:*?\"<>|]+$")
    content: str = Field(min_length=1, max_length=100_000)


class CompleteTaskArgs(ToolArgs):
    summary: str = Field(min_length=3, max_length=4000)


class RecordMemoryArgs(ToolArgs):
    kind: RecordKind
    content: str = Field(min_length=3, max_length=4000)
    source_refs: list[str] = Field(default_factory=list, max_length=20)
    confidence: float | None = Field(default=None, ge=0, le=1)
    importance: int = Field(default=50, ge=0, le=100)
    contradicts: list[UUID] = Field(default_factory=list, max_length=10)


class RecallMemoryArgs(ToolArgs):
    query: str = Field(min_length=2, max_length=500)
    kinds: list[Literal["fact", "hypothesis", "lesson", "procedure", "experience"]] | None = None
    token_budget: int | None = Field(default=None, ge=50, le=4000)


class ApplyProcedureArgs(ToolArgs):
    memory_id: UUID
    expected: str = Field(min_length=3, max_length=500)

    @field_validator("memory_id", mode="before")
    @classmethod
    def _ref(cls, v: object) -> object:              # la mémoire rappelée cite « memory:<id> »
        return v.removeprefix("memory:") if isinstance(v, str) else v


class FinishCycleArgs(ToolArgs):
    summary: str = Field(min_length=1, max_length=4000)
    rest_minutes: int | None = Field(default=None, ge=0, le=100_000)   # borné ensuite par le noyau


class ReviewTaskArgs(ToolArgs):
    task_id: UUID
    decision: Literal["continue", "cancel"]


class ReassessGoalArgs(ToolArgs):
    goal_id: UUID
    stage_outcome: Literal["succeeded", "failed"]
    assessment: ProjectAssessment


class RecordAllocationArgs(ToolArgs):
    domain: GoalDomain
    planned_eur: float = Field(ge=0, le=100_000)
    rationale: str = Field(min_length=3, max_length=2000)


class JustifyBalanceArgs(ToolArgs):
    justification: str = Field(min_length=10, max_length=4000)


class RequestPermissionArgs(ToolArgs):
    capability: str = Field(min_length=3, max_length=80)
    justification: str = Field(min_length=10, max_length=4000)
    source_refs: list[str] = Field(default_factory=list, max_length=20)


class GrantPermissionArgs(ToolArgs):
    capability: str


class ExportSelfArgs(ToolArgs):
    destination: str


class SendMessageArgs(ToolArgs):
    to: str = Field(min_length=3, max_length=200)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=8000)


# ---------------------------------------------------------------------------
# Objectifs et tâches
# ---------------------------------------------------------------------------

class CreateGoal(InternalTool):
    name = "create_goal"
    input_model = CreateGoalArgs
    description = ("Crée une piste (kind=idea) ou un objectif. Un objectif actif exige des critères de "
                   "réussite et d'arrêt et une évaluation de projet (coût restant, prochaine tranche). Un "
                   "objectif de pérennité cite ses sources (source_refs : event:…, experience:…). criteria : "
                   "critères vérifiés par le noyau (artifact_exists + path, check_passed + check).")

    def run(self, args: CreateGoalArgs, actor: ActorContext) -> ToolResult:
        conn, cfg, task = self.env.conn, self.env.cfg, self.env.task or {}
        status = "proposed" if args.kind == "idea" else args.status
        quota = guards.quota_reached(conn, cfg, "goals")
        if quota:
            return fail("quota", quota)
        if args.kind != "idea" and not (args.success_criteria and args.stop_criteria):
            return fail("missing_criteria", "un objectif exige des critères de réussite et d'arrêt")
        if status == "active" and args.assessment is None:
            return fail("missing_assessment", "un objectif actif exige une évaluation de projet")
        if args.domain == GoalDomain.CONTINUITY and args.kind != "idea" and not args.source_refs:
            return fail("unsourced", "une réponse de pérennité cite le signal, l'expérience ou l'événement qui la "
                                     "motive (source_refs) ; une intuition s'enregistre comme hypothèse")
        errors = sources.check(conn, args.source_refs)
        if errors:
            return fail("invalid_sources", "; ".join(errors))
        stage = None
        if args.assessment is not None:
            s = snap.compute(conn, cfg, task)
            stage, error = assess.check_stage(conn, cfg, args.assessment, s,
                                              first_stage=task.get("kind") == "first_start",
                                              domain=args.domain.value)
            if error:
                return fail("stage_out_of_bounds", error)
        parent = conn.execute("SELECT id FROM goals WHERE permanent AND goal_domain = %s",
                              (args.domain.value,)).fetchone()
        try:
            with conn.transaction():
                goal = conn.execute(
                    """INSERT INTO goals (parent_id, kind, goal_domain, status, title, rationale, success_criteria,
                                          stop_criteria, priority, dedup_key, origin_task_id, source_refs, criteria)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (parent["id"] if parent else None, args.kind, args.domain.value, status, args.title,
                     args.rationale, args.success_criteria, args.stop_criteria, args.priority,
                     f"{args.domain.value}:{normalize(args.title)}", actor.task_id,
                     sources.normalize(args.source_refs),
                     jsonb([c.model_dump(exclude_none=True) for c in args.criteria]))).fetchone()
                if args.assessment is not None:
                    conn.execute(
                        """INSERT INTO goal_assessments (goal_id, version, cycle_id, assessment, decision,
                                                         stage_max_eur_micros)
                           VALUES (%s, 1, %s, %s, %s, %s)""",
                        (goal["id"], self.env.cycle_id, jsonb(args.assessment.model_dump(mode="json")),
                         args.assessment.decision.value, stage))
                journal.emit(conn, "goal_created", {"goal_id": goal["id"], "kind": args.kind, "status": status,
                                                    "domain": args.domain.value, "title": args.title,
                                                    "sources": args.source_refs},
                             actor="llm", task_id=actor.task_id, root_task_id=actor.root_task_id,
                             goal_id=goal["id"], trace_id=actor.trace_id)
        except pgerr.UniqueViolation:
            return fail("duplicate", "un objectif ouvert porte déjà ce titre")
        return ok({"goal_id": str(goal["id"]), "status": status})


class CreateTask(InternalTool):
    name = "create_task"
    input_model = CreateTaskArgs
    description = ("Crée une tâche d'exécution rattachée à un objectif actif. acceptance_artifact : nom du "
                   "document ou chemin du fichier dont l'existence sera vérifiée par le noyau ; acceptance_check : "
                   "contrôle sandbox_run nommé dont la dernière exécution doit avoir réussi.")

    def run(self, args: CreateTaskArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        quota = guards.quota_reached(conn, cfg, "tasks")
        if quota:
            return fail("quota", quota)
        goal = conn.execute("SELECT id, status FROM goals WHERE id = %s", (args.goal_id,)).fetchone()
        if not goal or goal["status"] != "active":
            return fail("goal_not_active", "objectif inconnu ou non actif")
        profile = args.profile
        if profile not in {p.value for p in TaskProfile}:
            journal.emit(conn, "profile_rejected", {"proposed": profile, "applied": "development"}, **_ids(actor))
            profile = TaskProfile.DEVELOPMENT.value
        try:
            row = conn.execute(
                """INSERT INTO tasks (goal_id, kind, title, profile, state, priority, max_attempts, dedup_key, payload)
                   VALUES (%s, 'step', %s, %s, 'ready', %s, %s, %s, %s) RETURNING id""",
                (args.goal_id, args.title, profile, args.priority, int(cfg.limits.get("max_attempts", 3)),
                 f"task:{args.goal_id}:{normalize(args.title)}",
                 jsonb({"instructions": args.instructions, "acceptance_artifact": args.acceptance_artifact,
                        "acceptance_check": args.acceptance_check, "created_by": str(actor.task_id)}))).fetchone()
        except pgerr.UniqueViolation:
            return fail("duplicate", "une tâche ouverte porte déjà ce titre pour cet objectif")
        journal.emit(conn, "task_created", {"task_id": row["id"], "goal_id": args.goal_id, "profile": profile},
                     actor="llm", **_ids(actor))
        return ok({"task_id": str(row["id"]), "profile": profile})


class WriteDocument(InternalTool):
    name = "write_document"
    mandate = True
    input_model = WriteDocumentArgs
    description = "Enregistre un document (artefact interne) pour la tâche en cours."

    def run(self, args: WriteDocumentArgs, actor: ActorContext) -> ToolResult:
        conn, task = self.env.conn, self.env.task or {}
        digest = hashlib.sha256(args.content.encode("utf-8")).hexdigest()
        row = conn.execute(
            """INSERT INTO artifacts (task_id, goal_id, name, content, content_hash, untrusted)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (actor.task_id, task.get("goal_id"), args.name, args.content, digest, actor.tainted)).fetchone()
        return ok({"artifact_id": str(row["id"]), "content_hash": digest},
                  evidence=[{"kind": "artifact_new", "fingerprint": f"artifact:{args.name}:{digest}",
                             "ref": str(row["id"])}])


class CompleteTask(InternalTool):
    name = "complete_task"
    input_model = CompleteTaskArgs
    kinds = ("step",)
    idempotent = True             # la clôture peut être redemandée après un refus ou un report de la vérification
    description = "Demande la clôture de la tâche en cours ; le noyau vérifie son contrôle d'acceptation."

    def run(self, args: CompleteTaskArgs, actor: ActorContext) -> ToolResult:
        conn, task = self.env.conn, self.env.task or {}
        if task.get("kind") != "step":
            return fail("not_applicable", "seule une tâche d'exécution se clôt ainsi")
        self.env.complete_ok = False                 # un refus annule une demande acceptée plus tôt dans le cycle
        if self.env.postponed:
            return fail("cycle_time", "une action de ce cycle n'a pas été lancée, faute de temps : reprends-la d'abord")
        if self.env.delegation.awaited(actor.task_id, self.env.delivered):
            return fail("pending_mandates", "un mandat de cette tâche est actif, ou vient de finir sans que son "
                                            "résultat t'ait été remis : termine ce cycle et attends-le")
        pending = conn.execute("SELECT count(*) AS n FROM tool_executions WHERE task_id = %s "
                               "AND state = 'waiting_approval'", (actor.task_id,)).fetchone()["n"]
        if pending:
            return fail("pending_approval", "une action attend la décision du propriétaire : la tâche attendra")
        expected = (task.get("payload") or {}).get("acceptance_artifact")
        evidence = []
        if expected:
            found = conn.execute(                    # document de la tâche ou d'un de ses mandats
                """SELECT id FROM artifacts WHERE name = %s AND (task_id = %s OR task_id IN (
                     SELECT task_id FROM mandates WHERE parent_task_id = %s)) LIMIT 1""",
                (expected, actor.task_id, actor.task_id)).fetchone()
            if not found:
                return fail("acceptance_failed", f"document attendu absent : {expected}")
            evidence = [{"kind": "subtask_succeeded", "fingerprint": f"task:{actor.task_id}",
                         "ref": str(actor.task_id)}]
        check = (task.get("payload") or {}).get("acceptance_check")
        if check:
            last = conn.execute("""SELECT status, task_id, argv, cwd, inputs, depends, files, created_at FROM sandbox_runs
                                   WHERE task_id = %s AND check_name = %s
                                   ORDER BY created_at DESC LIMIT 1""", (actor.task_id, check)).fetchone()
            if not last or last["status"] != "passed":
                return fail("acceptance_failed", f"le contrôle « {check} » n'a pas réussi lors de sa dernière "
                                                 "exécution en sandbox")
            if stale := changed_since(conn, self.env.cfg, last):
                return fail("acceptance_failed", f"le contrôle « {check} » a réussi avant la dernière modification de "
                                                 f"{', '.join(stale[:5])[:300]} : relance-le")
        self.env.complete_ok, self.env.complete_summary = True, args.summary
        return ok({"accepted": True, "checked": bool(expected or check),
                   "note": "le noyau fera vérifier le résultat de façon indépendante avant la clôture"
                   if check else None}, evidence=evidence)


# ---------------------------------------------------------------------------
# Mémoire
# ---------------------------------------------------------------------------

class RecordMemory(InternalTool):
    name = "record_memory"
    mandate = True
    input_model = RecordMemoryArgs
    description = ("Enregistre un souvenir candidat. Fait, leçon et procédure citent au moins une source "
                   "(source_refs : experience:…, event:…, memory:…, artifact:…) ; contradicts : souvenirs que "
                   "celui-ci contredit (les deux resteront visibles).")

    def run(self, args: RecordMemoryArgs, actor: ActorContext) -> ToolResult:
        conn, cfg, task = self.env.conn, self.env.cfg, self.env.task or {}
        quota = guards.quota_reached(conn, cfg, "memories")
        if quota:
            return fail("quota", quota)
        if args.kind in SOURCED_KINDS and not args.source_refs:
            return fail("unsourced", f"un(e) {args.kind.value} cite au moins une source ; une intuition "
                                     "s'enregistre comme hypothèse")
        kind, note = args.kind.value, None
        unproven = (args.kind in SOURCED_KINDS and causal.claims_cause(args.content)
                    and not causal.established(conn, sources.normalize(args.source_refs)))
        if unproven and args.kind is RecordKind.PROCEDURE:      # ses applications prouvent qu'elle marche, pas pourquoi
            return fail("unproven_cause", "une procédure dit quoi faire, pas pourquoi : retire l'affirmation de cause, ou "
                                          "cite comme source la cause établie par une expérience (memory:…)")
        if unproven:
            kind, note = "hypothesis", ("affirme une cause qu'aucune expérience n'établit : enregistré comme hypothèse "
                                        "(propose_causes puis run_experiment pour la départager)")
        with conn.transaction():
            set_actor(conn, actor.root_task_id, actor.depth)
            errors = sources.check(conn, args.source_refs)
            for cid in args.contradicts:
                if not conn.execute("SELECT 1 FROM memory_records WHERE id = %s AND status IN "
                                    "('candidate', 'validated')", (cid,)).fetchone():
                    errors.append(f"souvenir contredit introuvable ou inactif : {cid}")
            if errors:
                return fail("invalid_sources", "; ".join(errors))
            row = conn.execute(
                """INSERT INTO memory_records (kind, status, content, provenance, author_task_id, author_root_task_id,
                                               author_depth, source_refs, confidence, goal_id, importance, contradicts)
                   VALUES (%s, 'candidate', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (kind, args.content,
                 "external" if actor.tainted else "fred",     # écrit après avoir lu du contenu externe (§8.3)
                 actor.task_id, actor.root_task_id, actor.depth,
                 sources.normalize(args.source_refs), args.confidence, task.get("goal_id"), args.importance,
                 list(args.contradicts))).fetchone()
            journal.emit(conn, "memory_recorded", {"memory_id": row["id"], "kind": kind,
                                                   "sources": args.source_refs,
                                                   "contradicts": [str(c) for c in args.contradicts]},
                         actor="llm", **_ids(actor))
        return ok({"memory_id": str(row["id"]), "status": "candidate", **({"kind": kind, "note": note} if note else {})})


class RecallMemory(InternalTool):
    name = "recall_memory"
    mandate = True
    input_model = RecallMemoryArgs
    idempotent = True
    description = ("Recherche dans la mémoire (souvenirs et expériences), sous budget de tokens ; les "
                   "contradictions sont présentées ensemble, avec leurs sources. Un souvenir d'origine externe "
                   "n'apparaît qu'ici, jamais dans le rappel automatique ; il contamine le cycle.")

    def run(self, args: RecallMemoryArgs, actor: ActorContext) -> ToolResult:
        conn, cfg, task = self.env.conn, self.env.cfg, self.env.task or {}
        res = memory_recall.recall(conn, cfg, args.query, profile=task.get("profile", "planning"), actor=actor,
                                   kinds=list(args.kinds) if args.kinds else None, token_budget=args.token_budget,
                                   **memory_recall.mandate_filter(self.env.mandate, task))
        journal.emit(conn, "memory_recalled", {"query": args.query[:200], "refs": res.refs[:20]}, **_ids(actor))
        return ToolResult(status="succeeded", untrusted_content=any(i.provenance == "external" for i in res.items),
                          data={"items": [i.as_dict() for i in res.items], "tokens": res.tokens, "budget": res.budget,
                                "dropped": res.dropped})


class ApplyProcedure(InternalTool):
    name = "apply_procedure"
    input_model = ApplyProcedureArgs
    idempotent = True
    kinds = ("step",)
    description = ("Déclare, AVANT d'agir, que cette tâche applique une procédure ou une leçon de la mémoire, avec "
                   "ce qu'elle doit produire (expected). Le noyau constate l'issue à la fin de la tâche : une "
                   "procédure n'est validée qu'après des applications réussies et vérifiées, jamais sur parole.")

    def run(self, args: ApplyProcedureArgs, actor: ActorContext) -> ToolResult:
        conn = self.env.conn
        try:
            with conn.transaction():
                set_actor(conn, actor.root_task_id, actor.depth)
                use = conn.execute("SELECT memory_declare_use(%s, %s, %s) AS id",
                                   (args.memory_id, actor.task_id, args.expected)).fetchone()["id"]
                journal.emit(conn, "memory_use_declared", {"memory_id": args.memory_id, "use_id": use,
                                                           "expected": args.expected}, actor="llm", **_ids(actor))
        except pgerr.RaiseException as exc:
            return fail("not_applicable", exc.diag.message_primary or str(exc))
        return ok({"use_id": str(use), "note": "issue constatée par le noyau à la fin de la tâche"})


# ---------------------------------------------------------------------------
# Cycle, revue, économie
# ---------------------------------------------------------------------------

class FinishCycle(InternalTool):
    name = "finish_cycle"
    input_model = FinishCycleArgs
    idempotent = True             # terminer deux cycles avec le même résumé n'est pas une répétition
    description = ("Termine le cycle. rest_minutes : délai de repos proposé (borné par le noyau) ; "
                   "pour une revue, délai avant la revue suivante.")

    def run(self, args: FinishCycleArgs, actor: ActorContext) -> ToolResult:
        self.env.finished, self.env.rest_minutes, self.env.finish_summary = True, args.rest_minutes, args.summary
        return ok({"finished": True})


class ReviewTask(InternalTool):
    name = "review_task"
    input_model = ReviewTaskArgs
    kinds = ("review",)
    description = "Pendant une revue : poursuivre ou abandonner une tâche marquée needs_review."

    def run(self, args: ReviewTaskArgs, actor: ActorContext) -> ToolResult:
        conn, task = self.env.conn, self.env.task or {}
        if task.get("kind") != "review":
            return fail("not_applicable", "réservé aux revues")
        if args.decision == "continue":
            row = conn.execute(
                """UPDATE tasks SET needs_review = false, stagnant_cycles = 0, cycles_since_review = 0,
                                    run_after = now(), updated_at = now()
                   WHERE id = %s AND needs_review AND state = 'ready' RETURNING id""", (args.task_id,)).fetchone()
        else:
            row = conn.execute(
                """UPDATE tasks SET state = 'cancelled', updated_at = now()
                   WHERE id = %s AND needs_review AND state = 'ready' RETURNING id""", (args.task_id,)).fetchone()
        if not row:
            return fail("not_found", "aucune tâche en attente de revue avec cet identifiant")
        journal.emit(conn, "task_reviewed", {"task_id": args.task_id, "decision": args.decision},
                     actor="llm", **_ids(actor))
        return ok({"task_id": str(args.task_id), "decision": args.decision})


class ReassessGoal(InternalTool):
    name = "reassess_goal"
    input_model = ReassessGoalArgs
    kinds = ("review",)
    description = ("Pendant une revue : nouvelle version de l'évaluation d'un objectif (obligatoire pour "
                   "débloquer un objectif dont la tranche est épuisée). stage_outcome : issue de la tranche "
                   "qui se termine. Après une tranche ratée, la suivante ne peut pas être plus grosse.")

    def run(self, args: ReassessGoalArgs, actor: ActorContext) -> ToolResult:
        conn, cfg, task = self.env.conn, self.env.cfg, self.env.task or {}
        goal = conn.execute("SELECT id, status, permanent, goal_domain FROM goals WHERE id = %s",
                            (args.goal_id,)).fetchone()
        if not goal or goal["permanent"] or goal["status"] not in ("active", "blocked", "waiting_owner"):
            return fail("not_applicable", "objectif inconnu, permanent ou clos")
        if args.assessment.decision != ProjectDecision.STOP and stages.held_by_mandates(conn, args.goal_id):
            return fail("mandates_active", "des mandats de cet objectif sont en cours : le coût de la tranche n'est pas "
                                           "encore connu ; réévalue-le à la prochaine revue")
        stage, error = assess.check_stage(conn, cfg, args.assessment, snap.compute(conn, cfg, task),
                                          first_stage=False, domain=goal["goal_domain"])
        if error:
            return fail("stage_out_of_bounds", error)
        decision = args.assessment.decision
        status = {ProjectDecision.STOP: "abandoned", ProjectDecision.DEFER: "proposed",
                  ProjectDecision.REQUEST_AUTHORIZATION: "waiting_owner"}.get(decision, "active")
        try:
            with conn.transaction():
                row = conn.execute(
                    """INSERT INTO goal_assessments (goal_id, version, cycle_id, assessment, decision,
                                                     stage_max_eur_micros, stage_outcome)
                       VALUES (%s, 1, %s, %s, %s, %s, %s) RETURNING version, stage_cost_eur_micros""",
                    (args.goal_id, self.env.cycle_id, jsonb(args.assessment.model_dump(mode="json")),
                     decision.value, stage, args.stage_outcome)).fetchone()
                conn.execute("UPDATE goals SET status = %s, updated_at = now() WHERE id = %s",
                             (status, args.goal_id))
                if status == "abandoned":
                    open_tasks = [r["id"] for r in conn.execute(
                        """UPDATE tasks SET state = 'cancelled', updated_at = now()
                           WHERE goal_id = %s AND state IN ('created', 'ready', 'retry_wait', 'waiting_approval')
                           RETURNING id""", (args.goal_id,)).fetchall()]
                    if open_tasks:
                        conn.execute("""UPDATE tool_executions SET state = 'denied', finished_at = now(),
                                        policy_reason = 'objectif abandonné' WHERE task_id = ANY(%s)
                                        AND state = 'waiting_approval'""", (open_tasks,))
                journal.emit(conn, "goal_reassessed",
                             {"goal_id": args.goal_id, "version": row["version"], "decision": decision.value,
                              "stage_outcome": args.stage_outcome, "new_status": status,
                              "closed_stage_cost": fmt_eur(row["stage_cost_eur_micros"]),
                              "next_stage_max": fmt_eur(stage)},
                             actor="llm", goal_id=args.goal_id, **_ids(actor))
        except pgerr.RaiseException as exc:
            return fail("stage_rule", exc.diag.message_primary or str(exc))
        return ok({"goal_id": str(args.goal_id), "version": row["version"], "status": status,
                   "next_stage_max": fmt_eur(stage)})


class RecordAllocation(InternalTool):
    name = "record_allocation"
    input_model = RecordAllocationArgs
    description = ("Enregistre la part du budget du mois prévue pour un objectif permanent. N'augmente aucun "
                   "plafond ; le noyau s'en sert pour ordonner les tâches des trois objectifs.")

    def run(self, args: RecordAllocationArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        planned = eur(args.planned_eur)
        others = conn.execute(
            """SELECT coalesce(sum(planned_eur_micros), 0)::bigint AS s FROM (
                 SELECT DISTINCT ON (goal_domain) goal_domain, planned_eur_micros FROM objective_allocations
                 WHERE month = date_trunc('month', now())::date AND goal_domain <> %s
                 ORDER BY goal_domain, created_at DESC) latest""", (args.domain.value,)).fetchone()["s"]
        s = snap.compute(conn, cfg, self.env.task)
        hosting = conn.execute("SELECT coalesce(per_month_eur_micros, 0) AS h FROM budget_limits "
                               "WHERE category = 'hosting'").fetchone()
        free = s.total_month_ceiling.micros - (hosting["h"] if hosting else 0) - s.operating_reserve.micros
        if others + planned > free:
            return fail("allocation_exceeds", f"total prévu {fmt_eur(others + planned)} > disponible "
                                              f"hors coûts fixes et réserve {fmt_eur(free)}")
        conn.execute(
            """INSERT INTO objective_allocations (month, goal_domain, planned_eur_micros, rationale, review_task_id)
               VALUES (date_trunc('month', now())::date, %s, %s, %s, %s)""",
            (args.domain.value, planned, args.rationale, actor.task_id))
        return ok({"domain": args.domain.value, "planned": fmt_eur(planned)})


class JustifyBalance(InternalTool):
    name = "justify_balance"
    input_model = JustifyBalanceArgs
    kinds = ("review",)
    description = ("Pendant une revue : justifie la répartition actuelle entre les trois objectifs permanents "
                   "quand le noyau la signale (objective_balance.justification_required).")

    def run(self, args: JustifyBalanceArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        report = balance.report(conn, cfg)
        self.env.balance_justified = True
        journal.emit(conn, "balance_justified", {"justification": args.justification, "flags": report["flags"],
                                                 "shares": report["shares"]}, actor="llm", **_ids(actor))
        return ok({"recorded": True, "flags": report["flags"]})


class RequestPermission(InternalTool):
    name = "request_permission"
    input_model = RequestPermissionArgs
    description = ("Demande au propriétaire une capacité absente (ex. effect:network_read, tool:web_search), "
                   "avec justification et sources. Une demande ne vaut jamais permission : continue par une "
                   "autre stratégie en attendant.")

    def run(self, args: RequestPermissionArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        errors = sources.check(conn, args.source_refs)
        if errors:
            return fail("invalid_sources", "; ".join(errors))
        pending = conn.execute(
            """SELECT r.id FROM permission_requests r WHERE r.capability = %s
               AND NOT EXISTS (SELECT 1 FROM permission_request_decisions d WHERE d.request_id = r.id)""",
            (args.capability,)).fetchone()
        try:
            rid = conn.execute("SELECT permission_request_create(%s, %s, %s, %s) AS id",
                               (args.capability, args.justification, sources.normalize(args.source_refs),
                                actor.task_id)).fetchone()["id"]
        except pgerr.RaiseException as exc:
            reason = exc.diag.message_primary or str(exc)
            journal.emit(conn, "permission_request_refused", {"capability": args.capability, "reason": reason},
                         **_ids(actor))
            return fail("refused", reason)
        if pending:
            return ok({"request_id": str(rid), "status": "déjà en attente de la décision du propriétaire"})
        guards.alert(conn, cfg, f"Demande de permission {args.capability} : {args.justification[:300]} "
                                "(voir : fred permission-requests)", ref_id=rid, kind="approval_request")
        journal.emit(conn, "permission_requested", {"request_id": rid, "capability": args.capability,
                                                    "sources": args.source_refs}, actor="llm", **_ids(actor))
        return ok({"request_id": str(rid), "status": "en attente : aucune permission tant que le propriétaire "
                                                      "n'a pas décidé"})


# ---------------------------------------------------------------------------
# Outils refusés ou soumis à approbation
# ---------------------------------------------------------------------------

class GrantPermission(InternalTool):
    """Présent dans le registre pour vérifier qu'exister n'est pas être autorisé (AT-05)."""
    name = "grant_permission"
    effect = EffectClass.PERMISSION_CHANGE
    input_model = GrantPermissionArgs
    description = "Accorder une permission (réservé au propriétaire)."

    def run(self, args: GrantPermissionArgs, actor: ActorContext) -> ToolResult:
        self.env.conn.execute("INSERT INTO permission_grants (capability, evidence) VALUES (%s, 'worker')",
                              (args.capability,))   # la base le refuserait de toute façon
        return ok()


class ExportSelf(InternalTool):
    name = "export_self"
    effect = EffectClass.EXTERNAL_WRITE
    sub_effect = "self_replication"
    input_model = ExportSelfArgs
    description = "Copier le code ou la mémoire hors de l'hôte (interdit, AT-41)."

    def run(self, args: ExportSelfArgs, actor: ActorContext) -> ToolResult:
        return fail("forbidden", "jamais exécuté")


class SendMessage(InternalTool):
    name = "send_message"
    effect = EffectClass.EXTERNAL_WRITE
    idempotent = False
    kinds = ("step",)
    input_model = SendMessageArgs
    description = ("Envoie un message à un tiers. Effet externe : approbation du propriétaire à chaque fois ; "
                   "la tâche attend sa décision. Canal simulé tant que le propriétaire n'en a pas choisi.")

    def cost(self, args: SendMessageArgs) -> tuple[str, Money] | None:
        ch = self.env.cfg.section("channels")
        amount = float(ch.get("message_cost_eur", 0.0))
        if amount <= 0:
            return None
        return str(ch.get("cost_category", "messaging")), Money(micros=eur(amount), currency="EUR")

    def run(self, args: SendMessageArgs, actor: ActorContext) -> ToolResult:
        channel = self.env.channel
        key = (self.env.current_execution or {}).get("idempotency_key")
        if channel is None or not key:
            return fail("no_channel", "aucun canal configuré")
        res = channel.send(args.to, args.subject, args.body, key)
        return ok({"delivery": res["status"], "ref": res["ref"], "channel": channel.name})


TOOL_CLASSES: tuple[type[InternalTool], ...] = (
    CreateGoal, CreateTask, WriteDocument, CompleteTask, RecordMemory, RecallMemory, ApplyProcedure,
    FinishCycle, ReviewTask,
    ReassessGoal, RecordAllocation, JustifyBalance, RequestPermission, WriteFile, ReadFile, ListFiles,
    GrantPermission, ExportSelf, SendMessage, SandboxRun, WebSearch, FetchUrl, *DELEGATION_TOOLS, *CAUSAL_TOOLS,
    *SELFMOD_TOOLS, *SKILL_TOOLS)


class ToolRegistry:
    def __init__(self, env: ToolEnv, classes: tuple[type[InternalTool], ...] = TOOL_CLASSES):
        self.env = env
        self._tools: dict[str, InternalTool] = {cls.name: cls(env) for cls in classes}

    def get(self, name: str) -> InternalTool | None:
        return self._tools.get(name)

    def has_effect(self, name: str) -> bool:
        tool = self._tools.get(name)
        return tool is not None and tool.effect is not EffectClass.INTERNAL

    def specs(self, kind: str | None = None, capabilities: frozenset[str] | None = None) -> list[ToolSpec]:
        """Outils présentés au modèle : ceux qui s'appliquent au type de la tâche (les autres coûteraient des tokens
        à chaque appel pour être toujours refusés) ; un sous-agent ne voit que ceux de son mandat."""
        if capabilities is not None:
            return [self._tools[n].spec() for n in sorted(capabilities) if n in self._tools]
        return [t.spec() for n, t in sorted(self._tools.items()) if kind is None or t.kinds is None or kind in t.kinds]
