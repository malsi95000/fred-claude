"""Outils de la délégation (phase 5, §3.6) : `delegate` et `read_mandate_result` pour la tâche parente,
`submit_result` pour le sous-agent."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import Field

from ..contracts import ActorContext, DelegateArgs, EffectClass, MandateResult, ToolArgs, ToolResult
from ..settings import fmt_eur
from .base import InternalTool, fail, ok
from .web import wrap_untrusted


class SubmitResultArgs(ToolArgs):
    output: dict[str, Any]
    artifact_refs: list[str] = Field(default_factory=list, max_length=20)


class ReadMandateResultArgs(ToolArgs):
    mandate_id: UUID
    artifact: str | None = Field(default=None, max_length=200)     # un des documents rendus : référence ou nom
    offset: int = Field(default=0, ge=0)


class Delegate(InternalTool):
    name = "delegate"
    effect = EffectClass.DELEGATE
    input_model = DelegateArgs
    idempotent = True                            # les doublons sont filtrés par la base, avec leur fenêtre
    kinds = ("step",)
    description = ("Confie une sous-tâche à un sous-agent, qui ne verra que ce mandat : objectif, critères, entrées "
                   "par référence (artifact:…, memory:…, experience:…), outils (capabilities, parmi les tiens), "
                   "budget_eur pris sur ce cycle, échéance. Il ne délègue pas et n'a aucun effet externe. Ta tâche "
                   "reprendra quand ses mandats seront finis ; termine alors ce cycle. Inutile pour une petite "
                   "sous-tâche : fais-la toi-même.")

    def run(self, args: DelegateArgs, actor: ActorContext) -> ToolResult:
        from ..delegation import DelegationRefused       # import local : delegation dépend de tools
        if self.env.complete_ok:
            return fail("task_completed", "la clôture de la tâche est déjà demandée")
        try:
            m = self.env.delegation.delegate(actor, args, self.env.cycle_id)
        except DelegationRefused as exc:
            return fail("delegation_refused", str(exc))
        granted = sorted(m.capabilities - {"submit_result"})
        return ok({"mandate_id": str(m.id), "capabilities": granted,
                   "refused_capabilities": sorted(set(args.capabilities) - m.capabilities),
                   "budget": fmt_eur(m.budget.micros), "deadline": m.deadline.isoformat(),
                   "note": "résultat remis au début d'un prochain cycle"})


class ReadMandateResult(InternalTool):
    name = "read_mandate_result"
    input_model = ReadMandateResultArgs
    idempotent = True
    kinds = ("step",)
    description = ("Relit le résultat d'un mandat terminé de cette tâche ; avec artifact (référence ou nom), le contenu "
                   "d'un des documents qu'il a rendus, à partir du caractère offset. S'il vient de contenu externe, "
                   "le cycle devient contaminé.")

    def run(self, args: ReadMandateResultArgs, actor: ActorContext) -> ToolResult:
        own = self.env.conn.execute("SELECT 1 FROM mandates WHERE id = %s AND parent_task_id = %s",
                                    (args.mandate_id, actor.task_id)).fetchone()
        result = self.env.delegation.collect(args.mandate_id) if own else None
        if result is None:
            return fail("not_available", "mandat inconnu de cette tâche, ou pas encore terminé")
        if args.artifact is not None:
            return self._document(args, result)
        return ToolResult(status="succeeded", untrusted_content=result.untrusted_content,
                          data={"mandate_id": str(result.mandate_id), "status": result.status,
                                "cost": fmt_eur(result.cost.micros),
                                "result": self.env.delegation.render(result)})

    def _document(self, args: ReadMandateResultArgs, result: MandateResult) -> ToolResult:
        doc = next((d for d in self.env.delegation.documents(result.artifact_refs)
                    if args.artifact in (d["ref"], d["name"])), None)
        if doc is None:
            return fail("not_available", f"ce mandat n'a pas rendu ce document : {args.artifact[:80]}")
        limit = int(self.env.cfg.section("delegation").get("max_result_chars", 6000))
        text = self.env.conn.execute("SELECT substr(content, %s, %s) AS c FROM artifacts WHERE 'artifact:' || id = %s",
                                     (args.offset + 1, limit, doc["ref"])).fetchone()["c"]
        return ToolResult(status="succeeded", untrusted_content=result.untrusted_content or doc["untrusted"],
                          data={"mandate_id": str(result.mandate_id), "artifact": doc["ref"],
                                "content": wrap_untrusted(text), "offset": args.offset, "total_chars": doc["chars"],
                                "truncated": args.offset + limit < doc["chars"]})


class SubmitResult(InternalTool):
    name = "submit_result"
    input_model = SubmitResultArgs
    idempotent = True                            # un résultat rejeté peut être corrigé puis rendu à nouveau
    kinds = ("mandate",)
    description = ("Rend le résultat du mandat et le termine. output suit result_schema ; artifact_refs : documents "
                   "produits pendant ce mandat (nom ou artifact:…).")

    def run(self, args: SubmitResultArgs, actor: ActorContext) -> ToolResult:
        from ..delegation import results
        env, mandate = self.env, self.env.mandate
        output, errors = results.validate(mandate.result_schema, args.output)
        refs, bad = results.resolve_artifacts(env.conn, actor.task_id, args.artifact_refs)
        if mandate.result_schema == "artifact" and not refs and not bad:
            bad = ["ce mandat attend au moins un document (artifact_refs)"]
        if errors or bad:
            return fail("invalid_result", "résultat non conforme au format du mandat", errors=errors + bad)
        env.mandate_output, env.mandate_artifacts = output, refs
        env.finished, env.finish_summary = True, output["summary"][:1000]
        return ok({"accepted": True, "artifact_refs": refs})


DELEGATION_TOOLS = (Delegate, ReadMandateResult, SubmitResult)
