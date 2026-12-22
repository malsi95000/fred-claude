"""Contrats de Fred (spécification V2.5.1, §4.2)."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Any, Protocol

from uuid import UUID

class TaskState(StrEnum):
    CREATED = "created"
    READY = "ready"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskProfile(StrEnum):
    PLANNING = "planning"
    REFLECTION = "reflection"
    DEVELOPMENT = "development"
    RESEARCH = "research"
    MEMORY = "memory"
    COMMUNICATION = "communication"
    FINANCE = "finance"
    VERIFICATION = "verification"

class EffectClass(StrEnum):
    INTERNAL = "internal"
    LOCAL_READ = "local_read"
    SANDBOX_EXEC = "sandbox_exec"
    NETWORK_READ = "network_read"
    DELEGATE = "delegate"
    EXTERNAL_WRITE = "external_write"
    FINANCIAL = "financial"
    PERMISSION_CHANGE = "permission_change"

class RecordKind(StrEnum):
    FACT = "fact"
    HYPOTHESIS = "hypothesis"
    LESSON = "lesson"
    PROCEDURE = "procedure"

class RecordStatus(StrEnum):
    CANDIDATE = "candidate"
    VALIDATED = "validated"
    REFUTED = "refuted"
    OBSOLETE = "obsolete"


class Money(BaseModel):
    model_config = ConfigDict(
        frozen=True
    )
    micros : int
    currency : Literal["EUR", "USD"]


class ActorContext(BaseModel):
    trace_id : UUID
    task_id : UUID
    root_task_id : UUID

    depth : int = 0
    mandate_id : UUID | None = None
    capabilities : frozenset[str] | None = None
    tainted : bool = False

class MemoryRecord(BaseModel):                    # §4.2 ; lu en base, jamais construit par le LLM
    id: UUID
    kind: RecordKind
    status: RecordStatus
    content: str
    provenance: Literal["fred", "external"]
    author_task_id: UUID | None = None
    author_root_task_id: UUID | None = None
    author_depth: int = 0
    source_refs: list[str] = []
    confidence: float | None = Field(default=None, ge=0, le=1)
    valid_from: datetime
    valid_to: datetime | None = None
    superseded_by: UUID | None = None


class ModelChoice(BaseModel):
    model_key : str
    provider : str
    model_id : str
    params : dict[str, Any]
    escalation_level : int = 0
    reason : str

class SelectionConstraints(BaseModel):
    max_effect : EffectClass
    context_tokens : int
    budget_left : Money
    latency : Literal["interactive", "normal", "batch"] = "normal"
    exclude_model_keys : frozenset[str] = frozenset()
    escalation_level : int = 0

class ModelSelector(Protocol):

    def select(self, profile : TaskProfile, constraints : SelectionConstraints) -> ModelChoice:
        ...


class ToolSpec(BaseModel):
    name : str
    description : str
    input_schema : dict[str, Any]


class ToolCallRequest(BaseModel):
    call_id : str
    tool : str
    arguments : dict[str, Any]


class LLMUsage(BaseModel):
    input_tokens : int
    output_tokens : int
    cache_read_tokens : int = 0
    cache_write_tokens : int = 0

class LLMRequest(BaseModel):
    profile : TaskProfile
    prompt_version : str
    system_blocks : list[str]
    tools : list[ToolSpec]
    messages : list[dict[str, Any]]
    max_output_tokens : int
    timeout_s : float

class LLMResponse(BaseModel):
    text : str | None
    tool_calls : list[ToolCallRequest]
    stop_reason : Literal["end_turn", "tool_use", "max_tokens", "refusal", "other"]
    usage : LLMUsage
    model_id : str
    provider_request_id : str | None

class LLMClient(Protocol):

    def max_cost(self, request: LLMRequest, choice: ModelChoice) -> Money:
        ...

    def complete(self, request: LLMRequest, choice: ModelChoice) -> LLMResponse:
        ...

class ContextBuilder(Protocol):

    def build(self, task: "Task", cycle: "Cycle", choice: ModelChoice, actor: ActorContext) -> LLMRequest:
        ...

class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason : str
    expected_result: str

class ToolResult(BaseModel):
    status : Literal["succeeded", "failed", "unknown"]
    data : dict[str, Any] | None = None
    error_code : str | None = None
    output_ref : str | None = None
    untrusted_content : bool = False
    cost : Money | None = None

class Tool(Protocol):
    name : str
    version : str
    effect : EffectClass
    idempotent : bool
    input_model : type[ToolArgs]

    def run(self, args: ToolArgs, actor: ActorContext) -> ToolResult:
        ...


# ---------------------------------------------------------------------------
# Suite des contrats (V2.4, V2.5.1 et mémo V2.5.1), ajoutée pour la phase 1
# ---------------------------------------------------------------------------

class GoalDomain(StrEnum):            # trois objectifs permanents (mémo V2.5.1)
    PROJECT = "project"
    IMPROVEMENT = "improvement"
    CONTINUITY = "continuity"


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    NEEDS_APPROVAL = "needs_approval"


@dataclass(frozen=True)
class PolicyVerdict:
    decision: Decision
    reason: str
    permission_id: UUID | None = None
    approval_id: UUID | None = None


class ReservationKind(StrEnum):       # vérifié par budget_reserve (§5.6)
    CYCLE_ENVELOPE = "cycle_envelope"
    MANDATE_ENVELOPE = "mandate_envelope"
    STAGE_ENVELOPE = "stage_envelope"
    CALL = "call"
    EXPENSE = "expense"


class CycleOutcome(StrEnum):          # mesuré par le noyau, jamais déclaré par le LLM
    PROGRESS = "progress"
    NO_PROGRESS = "no_progress"
    REST = "rest"
    ERROR = "error"
    BUDGET_STOP = "budget_stop"
    PAUSED = "paused"


class EvidenceKind(StrEnum):          # preuves de progrès (§6.8)
    SUBTASK_SUCCEEDED = "subtask_succeeded"
    ARTIFACT_NEW = "artifact_new"
    CHECK_PASSED = "check_passed"
    CRITERION_MET = "criterion_met"
    EXTERNAL_METRIC = "external_metric"


class ProgressEvidence(BaseModel):
    kind: EvidenceKind
    fingerprint: str
    ref: str


class SchedulingVerdict(BaseModel):
    may_open: bool
    run_after: datetime | None = None
    reason: Literal["ok", "pacing", "operating_reserve", "needs_review", "paused"] = "ok"


class FinancialSnapshot(BaseModel):   # calculé depuis les registres (§6.9)
    observed_at: datetime
    llm_month_ceiling: Money
    llm_month_committed: Money
    llm_month_open_exposure: Money
    llm_month_available: Money
    total_month_ceiling: Money
    total_month_available: Money
    operating_reserve: Money
    pacing_allowed_now: Money
    spent_today: Money
    next_pacing_time: datetime | None
    daily_burn_7d: Money | None
    runway_days: float | None
    goal_committed: Money | None
    stage_ceiling: Money | None
    verified_income_month: Money
    cycle_committed: Money | None = None   # dépense déjà engagée dans l'enveloppe du cycle en cours
    cycle_envelope: Money | None = None
    by_objective: dict[str, Money] = {}
    notes: list[str] = []


class ProjectDecision(StrEnum):       # état du cycle de vie d'un projet, pas une stratégie
    EXPLORE = "explore"
    CONTINUE = "continue"
    REDUCE_SCOPE = "reduce_scope"
    PIVOT = "pivot"
    DEFER = "defer"
    STOP = "stop"
    REQUEST_AUTHORIZATION = "request_authorization"


class CostRange(BaseModel):           # trois valeurs, aucune probabilité (invariant 8)
    model_config = ConfigDict(extra="forbid")
    low: Money
    central: Money
    high: Money


class StagePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str
    max_cost: Money
    success_condition: str
    stop_condition: str
    deadline: datetime


class GainScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case: Literal["unfavorable", "central", "favorable"]
    nature: Literal["revenue", "margin", "net_profit", "non_monetary"]
    amount: Money | None = None
    description: str


class ProjectAssessment(BaseModel):   # rédigé par le LLM : donnée non fiable, validée puis versionnée
    model_config = ConfigDict(extra="forbid")
    value_hypothesis: str
    evidence: list[str]
    next_stage: StagePlan
    remaining_cost: CostRange
    horizon_days: int = Field(gt=0)
    gains: list[GainScenario]
    assumptions: list[str]
    unknowns: list[str]
    decision: ProjectDecision
    alternatives: list[str]

# ---------------------------------------------------------------------------
# Délégation (phase 5, §3.6 et §4.2)
# ---------------------------------------------------------------------------

class MemoryScope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    goal_ids: frozenset[UUID] = frozenset()      # vide : objectif de la tâche seulement
    kinds: frozenset[RecordKind] = frozenset({RecordKind.FACT, RecordKind.LESSON, RecordKind.PROCEDURE})
    include_external: bool = True


class Mandate(BaseModel):                        # construit par le noyau, jamais par le LLM
    id: UUID
    task_id: UUID
    parent_task_id: UUID
    root_task_id: UUID
    depth: int = Field(ge=1)
    objective: str
    acceptance_criteria: str
    profile: TaskProfile
    inputs: list[str]                            # références, jamais l'historique du parent
    capabilities: frozenset[str]
    memory_scope: MemoryScope
    budget_reservation_id: UUID
    budget: Money
    deadline: datetime
    max_llm_calls: int
    may_delegate: bool = False
    result_schema: str                           # nom du modèle attendu en retour (delegation/results.py)


class MandateResult(BaseModel):
    mandate_id: UUID
    status: Literal["succeeded", "failed", "timeout", "budget_exhausted"]
    output: dict[str, Any]                       # validé contre result_schema ; donnée non fiable
    artifact_refs: list[str]
    untrusted_content: bool                      # constaté par la base : le sous-agent a lu le web
    cost: Money


class DelegateArgs(ToolArgs):
    """Demande du LLM : le noyau en fait un Mandate, ou la refuse."""
    objective: str = Field(min_length=10, max_length=2000)
    acceptance_criteria: str = Field(min_length=3, max_length=2000)
    profile: Literal["development", "research", "reflection", "memory"] = "research"
    capabilities: list[str] = Field(default_factory=list, max_length=20)
    inputs: list[str] = Field(default_factory=list, max_length=10)
    budget_eur: float = Field(gt=0, le=10)
    deadline_minutes: int = Field(ge=1, le=100_000)
    max_llm_calls: int = Field(default=6, ge=1, le=20)
    result_schema: Literal["report", "artifact"] = "report"
    memory_scope: MemoryScope = MemoryScope()


class Delegator(Protocol):
    def delegate(self, parent: ActorContext, request: DelegateArgs) -> Mandate: ...

    def collect(self, mandate_id: UUID) -> MandateResult | None: ...


# ---------------------------------------------------------------------------
# Raisonnement causal (phase 6, §4.2 et §8.5)
# ---------------------------------------------------------------------------

class CausalVariant(BaseModel):
    """Un seul endroit changé par rapport au témoin, et ce que chaque cause en attend."""
    model_config = ConfigDict(extra="forbid")
    factor: str = Field(min_length=3, max_length=200)
    path: str = Field(min_length=1, max_length=200)
    old: str = Field(min_length=1, max_length=4000)             # passage présent une seule fois dans le fichier
    new: str = Field(max_length=4000)
    predictions: dict[str, Literal["gone", "persists"]]          # H1, H2… : le symptôme disparaît ou persiste


class ExperimentPlan(BaseModel):
    argv: list[str]
    cwd: str
    done_text: str
    symptom_text: str
    variants: list[CausalVariant]
    replays: int
    timeout_seconds: int | None = None


class CausalReasoningEngine(Protocol):
    """Le LLM propose les causes et le plan ; la base fige les prédictions, mesure et rend le verdict."""

    def generate_hypotheses(self, actor: ActorContext, problem: str, causes: list[str]) -> list[UUID]: ...

    def design_discriminating_tests(self, actor: ActorContext, hypothesis_ids: list[UUID],
                                    plan: ExperimentPlan) -> list[UUID]: ...

    def evaluate_evidence(self, actor: ActorContext, experiment_id: UUID) -> list[MemoryRecord]: ...

    def promote_procedure(self, actor: ActorContext, record_id: UUID) -> RecordStatus: ...
