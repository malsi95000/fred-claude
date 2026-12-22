"""Outils des compétences (phase 7, §6.11) : proposer, écrire et essayer, utiliser, relire, retirer.

Réservés aux tâches d'exécution. Aucun ne met une compétence en service : c'est le rôle du superviseur, ou du propriétaire.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .. import skills
from ..contracts import ActorContext, EffectClass, ToolArgs, ToolResult
from .base import InternalTool, fail, ok
from .sandbox import unavailable, used_today
from .selfmod import _external
from .web import wrap_untrusted

NAME = r"^[a-z][a-z0-9_]{2,39}$"
INPUT_CHARS = 100_000


class SkillCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: Any
    expected: Any


class ProposeSkillArgs(ToolArgs):
    name: str = Field(pattern=NAME)
    description: str = Field(min_length=10, max_length=600)
    need: str = Field(min_length=10, max_length=2000)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    cases: list[SkillCase] = Field(min_length=3, max_length=20)


class BuildSkillArgs(ToolArgs):
    name: str = Field(pattern=NAME)
    code: str = Field(min_length=1, max_length=20000)


class UseSkillArgs(ToolArgs):
    name: str = Field(pattern=NAME)
    input: Any


class ReadSkillArgs(ToolArgs):
    name: str | None = Field(default=None, pattern=NAME)
    version: int | None = Field(default=None, ge=1)


class RetireSkillArgs(ToolArgs):
    name: str = Field(pattern=NAME)
    why: str = Field(min_length=5, max_length=500)


class SkillTool(InternalTool):
    kinds = ("step",)

    def builder(self) -> skills.SkillBuilder:
        return skills.SkillBuilder(self.env.conn, self.env.cfg, self.env.skill_sandbox, self.env.cycle_id)

    def blocked(self, actor: ActorContext, runs: int) -> ToolResult | None:
        if refused := unavailable(self.env, actor, self.env.skill_sandbox):
            return refused
        if used_today(self.env.conn) + runs > int(self.env.cfg.section("sandbox").get("per_day", 200)):
            return fail("quota", f"quota journalier de la sandbox : il ne reste pas {runs} exécution(s)")
        return None

    def execution(self) -> Any:
        return (self.env.current_execution or {}).get("id")


class ProposeSkill(SkillTool):
    name = "propose_skill"
    input_model = ProposeSkillArgs
    description = ("Ouvre une compétence, un calcul pur qui resservira (JSON en entrée et en sortie ; ni réseau, ni fichier, ni heure). "
                   "Écris d'abord ce qu'elle doit faire : schémas (type, properties, required, items, minItems/maxItems, enum, "
                   "minimum/maximum, minLength/maxLength) et 3 à 20 cas {input, expected}, figés avant le code. Toute entrée conforme "
                   "devra donner une sortie conforme (prévois le cas illisible) de 10000 caractères au plus. need : ce qui manque et "
                   "ce que tu as comparé.")

    def run(self, args: ProposeSkillArgs, actor: ActorContext) -> ToolResult:
        try:
            v = self.builder().propose(actor, args.model_dump(include={"name", "description", "need", "input_schema", "output_schema",
                                                                       "cases"}), _external(self.env.conn, actor))
        except skills.SkillError as exc:
            return fail(exc.code, str(exc))
        return ok({"name": v["name"], "version": v["number"], "next": "build_skill avec le code : un module Python où run(entree) rend la sortie"})


class BuildSkill(SkillTool):
    name = "build_skill"
    effect = EffectClass.SANDBOX_EXEC
    input_model = BuildSkillArgs
    idempotent = True                       # la base refuse elle-même un code déjà jugé
    description = ("Essaie le code d'une compétence ouverte par propose_skill : un module Python avec run(entree), bibliothèque standard de "
                   "calcul seulement (math, re, decimal, statistics, itertools, collections, datetime…). Tes cas et des entrées tirées au "
                   "hasard dans le schéma sont exécutés deux fois. Réussi, le code est figé et soumis au superviseur, qui décide de sa "
                   "mise en service ; en échec, corrige-le (cinq essais au plus).")

    def run(self, args: BuildSkillArgs, actor: ActorContext) -> ToolResult:
        if refused := self.blocked(actor, 2):
            return refused
        try:
            r = self.builder().build(actor, args.name, args.code, _external(self.env.conn, actor), self.execution())
        except skills.SkillError as exc:
            return fail(exc.code, str(exc))
        data = {"name": args.name, "version": r["number"], "build": r["build"], "status": skills.BUILD_FR[r["status"]], "state": r["state"]}
        told = {k: r[k] for k in ("reason", "findings", "failures", "builds_left") if r.get(k) not in (None, [])}
        if r["untrusted"] and told:
            told = {"content": wrap_untrusted(str(told))}
        if r["status"] != "passed":
            result = fail("sandbox_error" if r["status"] == "error" else "build_" + r["status"], data["status"], **data, **told)
        else:
            # les cas étaient figés avant le code : les réussir est un progrès vérifié par la base
            result = ok({**data, "next": "évaluation puis mise en service par le superviseur ; elle n'est pas encore utilisable"},
                        evidence=[{"kind": "check_passed", "fingerprint": f"skill:{args.name}:{r['code_hash']}", "ref": str(r["version_id"])}])
        result.untrusted_content = r["untrusted"]
        return result


class UseSkill(SkillTool):
    name = "use_skill"
    effect = EffectClass.SANDBOX_EXEC
    input_model = UseSkillArgs
    idempotent = True
    description = ("Applique une compétence en service (skills.active dans l'état) à une entrée conforme à son schéma ; le calcul tourne en "
                   "sandbox et sa sortie est vérifiée. Une compétence qui échoue trop souvent est suspendue.")

    def run(self, args: UseSkillArgs, actor: ActorContext) -> ToolResult:
        if len(str(args.input)) > INPUT_CHARS:
            return fail("too_large", f"entrée de plus de {INPUT_CHARS} caractères")
        if refused := self.blocked(actor, 1):
            return refused
        try:
            r = self.builder().use(actor, args.name, args.input, _external(self.env.conn, actor), self.execution())
        except skills.SkillError as exc:
            return fail(exc.code, str(exc))
        data = {"name": args.name, "version": r["number"]}
        if r["outcome"] != "ok":
            why = r["reason"] or ""
            result = fail("sandbox_error" if r["outcome"] == "error" else "skill_failed", wrap_untrusted(why) if r["untrusted"] else why,
                          **data, suspended=r["suspended"])
        else:
            result = ok({**data, "output": wrap_untrusted(json.dumps(r["output"], ensure_ascii=False)) if r["untrusted"] else r["output"]})
        result.untrusted_content = r["untrusted"]
        return result


class ReadSkill(SkillTool):
    name = "read_skill"
    input_model = ReadSkillArgs
    idempotent = True
    description = ("Relit une compétence par son nom : cahier des charges, dernier code, résultat de ses essais, avis du superviseur. "
                   "version : à défaut celle en service, sinon la dernière. "
                   "Sans nom, liste celles qui sont en service.")

    def run(self, args: ReadSkillArgs, actor: ActorContext) -> ToolResult:
        if not args.name:
            return ok({"active": self.env.conn.execute("SELECT name, number AS version, description FROM skills_active ORDER BY name LIMIT 100").fetchall()})
        found = skills.detail(self.env.conn, args.name, args.version)
        if not found:
            return fail("not_found", f"compétence inconnue : {args.name}")
        result = ok(found)
        result.untrusted_content = found["untrusted"]
        return result


class RetireSkill(SkillTool):
    name = "retire_skill"
    input_model = RetireSkillArgs
    description = ("Retire une compétence devenue fausse ou inutile, en service ou non ; seul le superviseur ou le propriétaire peut en "
                   "remettre une en service.")

    def run(self, args: RetireSkillArgs, actor: ActorContext) -> ToolResult:
        try:
            ended = self.builder().retire(actor, args.name, args.why)
        except skills.SkillError as exc:
            return fail(exc.code, str(exc))
        return ok({"name": args.name, "status": "retirée du service" if ended else "abandonnée avant sa mise en service"})


SKILL_TOOLS = (ProposeSkill, BuildSkill, UseSkill, ReadSkill, RetireSkill)
