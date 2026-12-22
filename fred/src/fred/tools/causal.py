"""Outils du raisonnement causal (§8.5, phase 6) : proposer des causes concurrentes, les départager en sandbox.

Réservés aux tâches d'exécution : un sous-agent rapporte des hypothèses, il n'établit pas une cause pour Fred.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from psycopg import errors as pgerr
from pydantic import Field, StringConstraints, field_validator

from .. import causal
from ..contracts import ActorContext, CausalVariant, EffectClass, ExperimentPlan, ToolArgs, ToolResult
from ..core import guards
from ..db import jsonb
from .base import InternalTool, fail, ok
from .sandbox import safe_argv, unavailable, used_today
from .web import wrap_untrusted

OUTPUT_CHARS = 1500
Cause = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=400)]
Mark = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]


class ProposeCausesArgs(ToolArgs):
    problem: str = Field(min_length=10, max_length=600)
    causes: list[Cause] = Field(min_length=2, max_length=4)


class RunExperimentArgs(ToolArgs):
    problem_id: UUID
    argv: list[str] = Field(min_length=1, max_length=32)
    cwd: str = Field(default=".", max_length=200)
    done_text: Mark
    symptom_text: Mark
    variants: list[CausalVariant] = Field(min_length=1, max_length=4)
    replays: int = Field(default=3, ge=2, le=5)
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)

    _argv = field_validator("argv")(safe_argv)


class ProposeCauses(InternalTool):
    name = "propose_causes"
    input_model = ProposeCausesArgs
    kinds = ("step",)
    description = ("Ouvre la recherche d'une cause : un problème constaté et 2 à 4 causes concurrentes plausibles, "
                   "nommées H1, H2… Elles restent des hypothèses tant que run_experiment (présenté ensuite) ne les a pas "
                   "départagées ; quand aucune expérience n'est possible (marché, activité), dis-les avec leur incertitude.")

    def run(self, args: ProposeCausesArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        quota = guards.quota_reached(conn, cfg, "memories", adding=len(args.causes))
        if quota:
            return fail("quota", quota)
        engine = causal.CausalEngine(conn, cfg, cycle_id=self.env.cycle_id)
        try:
            ids = engine.generate_hypotheses(actor, args.problem, args.causes)
        except pgerr.RaiseException as exc:
            return fail("refused", exc.diag.message_primary or str(exc))
        data = {"problem_id": str(engine.problem_of(ids)), "causes": {f"H{n}": f"memory:{i}" for n, i in enumerate(ids, 1)}}
        if ruled := conn.execute(
                """SELECT DISTINCT h.label, 'experiment:' || f.experiment_id AS ref FROM causal_hypotheses h
                   JOIN causal_problems p ON p.id = h.problem_id
                   JOIN causal_hypotheses o ON causal_plain(o.cause) = causal_plain(h.cause) AND o.problem_id <> h.problem_id
                   JOIN causal_problems q ON q.id = o.problem_id AND causal_plain(q.statement) = causal_plain(p.statement)
                   JOIN causal_findings f ON f.memory_id = o.memory_id AND f.verdict = 'refuted'
                   WHERE h.memory_id = ANY(%s) ORDER BY h.label LIMIT 4""", (ids,)).fetchall():
            data["note"] = ("déjà écartée une fois, pour la mesure et les fichiers d'alors : "
                            + ", ".join(f"{r['label']} par {r['ref']}" for r in ruled))
        return ok(data)


class RunExperiment(InternalTool):
    name = "run_experiment"
    effect = EffectClass.SANDBOX_EXEC
    idempotent = True                 # la base refuse elle-même une expérience dont le résultat est connu
    input_model = RunExperimentArgs
    kinds = ("step",)
    description = ("Départage en sandbox les causes d'un problème, sur des copies des fichiers. argv est la mesure "
                   "(python fichier.py, python -m unittest ou python -m module), lancée plusieurs fois sur le témoin "
                   "inchangé et sur chaque variante. Une variante remplace un seul passage (old, présent une fois, par "
                   "new) d'un fichier qui n'est pas la mesure : la vraie correction d'une cause, pas un contournement. "
                   "done_text : texte affiché quand la mesure va au bout, dans tous les cas ; symptom_text : texte "
                   "affiché, avec un code de sortie non nul, tant que le symptôme est là. predictions : pour chaque "
                   "variante, ce que chaque cause annonce (gone : disparaît, persists) ; chaque cause a une variante où "
                   "elle seule annonce gone. La base rend le verdict : rien d'autre n'établit une cause.")

    def run(self, args: RunExperimentArgs, actor: ActorContext) -> ToolResult:
        env, conn, cfg = self.env, self.env.conn, self.env.cfg
        refused = unavailable(env, actor)
        if refused:
            return refused
        problem = guards.quota_reached(conn, cfg, "experiments")
        runs = (1 + len(args.variants)) * args.replays
        if not problem and used_today(conn) + runs > int(cfg.section("sandbox").get("per_day", 200)):
            problem = f"quota journalier de la sandbox : il ne reste pas {runs} exécutions"
        if problem:
            return fail("quota", problem)
        ids = [r["memory_id"] for r in conn.execute("SELECT memory_id FROM causal_hypotheses WHERE problem_id = %s",
                                                    (args.problem_id,)).fetchall()]
        engine = causal.CausalEngine(conn, cfg, env.sandbox, cycle_id=env.cycle_id, deadline=env.deadline)
        plan = ExperimentPlan(**args.model_dump(include=set(ExperimentPlan.model_fields)))
        experiment = None
        try:
            experiment = engine.design_discriminating_tests(actor, ids, plan, (env.current_execution or {}).get("id"))[0]
            engine.execute(actor, experiment)
            engine.evaluate_evidence(actor, experiment)
        except causal.PlanError as exc:
            result = fail("not_run" if experiment else "invalid_plan", str(exc))
        except pgerr.RaiseException as exc:
            result = fail("not_run" if experiment else "refused", exc.diag.message_primary or str(exc))
            if not experiment and (exc.diag.message_detail or "").startswith("experiment:"):
                result = self._known(exc.diag.message_primary, UUID(exc.diag.message_detail.split(":")[1]), args.problem_id,
                                     engine.control)
        else:
            result = ok(self._report(experiment))
        if experiment:
            result.untrusted_content = conn.execute("SELECT untrusted FROM causal_experiments WHERE id = %s",
                                                    (experiment,)).fetchone()["untrusted"]
        return result

    def _known(self, message: str, experiment: UUID, problem_id: UUID, control: dict[str, Any]) -> ToolResult:
        """Résultat déjà vu : refus, avec l'expérience qui l'a donné. Son verdict n'est rendu que si elle est partie des
        mêmes fichiers que le témoin présent : sinon elle expliquait un autre défaut."""
        conn = self.env.conn
        e = conn.execute(
            """SELECT e.status, e.reason, e.untrusted OR p.untrusted AS untrusted, e.symptom_text, p.statement,
                      causal_same_state(a.inputs, a.depends, %s, %s) AS same
               FROM causal_experiments e JOIN causal_problems p ON p.id = e.problem_id
               JOIN causal_arms a ON a.experiment_id = e.id AND a.arm = 0 WHERE e.id = %s""",
            (jsonb(control["inputs"]), control["depends"], experiment)).fetchone()

        def told(text: str) -> str:
            return wrap_untrusted(text) if e["untrusted"] else text
        known: dict[str, Any] = {"experiment": f"experiment:{experiment}", "problem": told(e["statement"]),
                                 "symptom": told(e["symptom_text"])}
        if e["same"]:
            known |= {"status": e["status"], "reason": e["reason"], "causes": [
                {"cause": told(c["cause"]), "verdict": c["verdict"], "ref": f"memory:{c['memory_id']}", "same_as": c["label"]}
                for c in conn.execute(
                    """SELECT h.cause, f.verdict, h.memory_id, n.label FROM causal_experiments e
                       JOIN causal_hypotheses h ON h.problem_id = e.problem_id
                       LEFT JOIN causal_findings f ON f.memory_id = h.memory_id AND f.experiment_id = e.id
                       LEFT JOIN causal_hypotheses n ON n.problem_id = %s AND causal_plain(n.cause) = causal_plain(h.cause)
                       WHERE e.id = %s ORDER BY h.label""", (problem_id, experiment)).fetchall()]}
        else:
            known["note"] = ("menée sur d'autres fichiers que ceux d'aujourd'hui : son verdict n'explique pas le symptôme présent ; "
                             "il faut une variante dont le résultat n'est pas connu")
        result = fail("known_result", message, known=known)
        result.untrusted_content = e["untrusted"]
        return result

    def _report(self, experiment: UUID) -> dict[str, Any]:
        conn = self.env.conn
        e = conn.execute("SELECT problem_id, status, reason FROM causal_experiments WHERE id = %s", (experiment,)).fetchone()
        data: dict[str, Any] = {"experiment": f"experiment:{experiment}", "status": e["status"], "reason": e["reason"]}
        if e["status"] == "inconclusive":       # à refaire : les autres résultats restent cachés, les prédictions valent encore
            if run := causal.failed_run(conn, experiment, OUTPUT_CHARS):
                data["run"] = run
            return data
        data["observed"] = {f"variante {r['arm']}" if r["arm"] else "témoin": r["observed"] for r in conn.execute(
            "SELECT arm, observed FROM causal_observations WHERE experiment_id = %s ORDER BY arm", (experiment,)).fetchall()}
        data["verdicts"] = {r["label"]: {"verdict": r["verdict"], "reason": r["reason"], "ref": f"memory:{r['memory_id']}"}
                            for r in conn.execute(
            """SELECT h.label, f.memory_id, f.verdict, f.reason FROM causal_findings f
               JOIN causal_hypotheses h ON h.memory_id = f.memory_id WHERE f.experiment_id = %s ORDER BY h.label""",
            (experiment,)).fetchall()}
        data["cause"] = next((label for label, v in data["verdicts"].items() if v["verdict"] == "supported"), None)
        if not data["cause"]:                   # tout est vu : la sortie dit si une variante a échoué comme le témoin
            data["printed_end"] = {f"variante {arm}" if arm else "témoin": text
                                   for arm, text in causal.printed(conn, experiment, 400).items()}
        data["note"] = ("cause établie pour cette mesure seulement ; cite sa ref (memory:…) comme source" if data["cause"] else
                        "rien n'est établi ni écarté : corrige un des défauts puis cherche la cause du symptôme qui reste, "
                        "ou propose d'autres explications avec propose_causes")
        return data


CAUSAL_TOOLS: tuple[type[InternalTool], ...] = (ProposeCauses, RunExperiment)
