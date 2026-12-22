"""Socle des outils : contexte partagé d'un cycle, classe de base, constructeurs de résultats."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar
from uuid import UUID

import psycopg

from ..contracts import ActorContext, EffectClass, Money, ToolArgs, ToolResult, ToolSpec
from ..settings import Config


@dataclass
class ToolEnv:
    """Contexte d'un cycle, partagé par les outils internes."""
    conn: psycopg.Connection
    cfg: Config
    channel: Any = None                      # canal de messages (simulé tant que D9 n'est pas tranchée)
    sandbox: Any = None                      # exécuteur de la sandbox (phase 3)
    skill_sandbox: Any = None                # celui des compétences, à l'isolement renforcé (phase 7)
    web: Any = None                          # fournisseur web (simulé tant qu'aucun n'est choisi)
    cycle_id: UUID | None = None
    deadline: float | None = None            # fin du temps alloué au cycle (time.monotonic)
    task: dict[str, Any] | None = None
    finished: bool = False
    rest_minutes: int | None = None
    finish_summary: str | None = None
    complete_ok: bool = False
    complete_summary: str | None = None
    postponed: bool = False                  # une action n'a pas été lancée, faute de temps
    balance_justified: bool = False
    delegation: Any = None                   # MultiAgentOrchestrator (phase 5)
    mandate: Any = None                      # mandat en cours d'exécution, pour un sous-agent
    mandate_output: dict[str, Any] | None = None
    mandate_artifacts: list[str] = field(default_factory=list)
    delivered: list[UUID] = field(default_factory=list)      # mandats dont le résultat est dans ce contexte
    current_execution: dict[str, Any] | None = None   # id et clé d'idempotence de l'exécution en cours
    notes: list[str] = field(default_factory=list)

    def begin(self, cycle_id: UUID, task: dict[str, Any], mandate: Any = None, deadline: float | None = None) -> None:
        self.cycle_id, self.task, self.mandate, self.deadline = cycle_id, task, mandate, deadline
        self.mandate_output, self.mandate_artifacts, self.delivered = None, [], []
        self.finished, self.rest_minutes, self.finish_summary = False, None, None
        self.complete_ok, self.complete_summary, self.postponed = False, None, False
        self.balance_justified = False
        self.current_execution = None
        self.notes = []


def normalize(text: str) -> str:
    return " ".join(text.lower().split())


def ok(data: dict[str, Any] | None = None, evidence: list[dict[str, str]] | None = None) -> ToolResult:
    payload = dict(data or {})
    if evidence:
        payload["evidence"] = evidence
    return ToolResult(status="succeeded", data=payload)


def fail(code: str, message: str, **extra: Any) -> ToolResult:
    return ToolResult(status="failed", error_code=code, data={"message": message, **extra})


def without_titles(schema: Any) -> Any:
    """Schéma sans les titres que pydantic déduit du nom de chaque champ : payés à chaque appel, ils n'apprennent rien au modèle.
    Un champ qui s'appelle lui-même « title » reste."""
    if isinstance(schema, list):
        return [without_titles(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: {name: without_titles(x) for name, x in v.items()} if k in ("properties", "$defs") else without_titles(v)
            for k, v in schema.items() if not (k == "title" and isinstance(v, str))}


class InternalTool:
    name: ClassVar[str]
    version: ClassVar[str] = "1"
    effect: ClassVar[EffectClass] = EffectClass.INTERNAL
    sub_effect: ClassVar[str | None] = None
    idempotent: ClassVar[bool] = False
    input_model: ClassVar[type[ToolArgs]]
    description: ClassVar[str] = ""
    kinds: ClassVar[tuple[str, ...] | None] = None    # types de tâche où l'outil a un sens (None : tous)

    mandate: ClassVar[bool] = False                   # peut être confié à un sous-agent (§3.6)

    def __init__(self, env: ToolEnv):
        self.env = env

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description,
                        input_schema=without_titles(self.input_model.model_json_schema()))

    def cost(self, args: ToolArgs) -> tuple[str, Money] | None:
        """(catégorie budgétaire, coût maximal) d'un outil payant ; None s'il ne coûte rien."""
        return None

    def run(self, args: ToolArgs, actor: ActorContext) -> ToolResult:  # pragma: no cover - abstrait
        raise NotImplementedError
