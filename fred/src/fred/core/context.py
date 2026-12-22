"""ContextBuilder (§9.1) : couches du contexte, de la plus stable à la plus volatile.

1. définitions d'outils ; 2. directive centrale ; 3. permissions et plafonds (sans montants consommés) ;
— point de cache — 4. état ; 5. mémoire ; 6. résultats du cycle ; 7. instantané financier, en dernier.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import psycopg

from .. import causal, skills
from ..contracts import ActorContext, LLMRequest, Mandate, ModelChoice, TaskProfile
from ..db import dumps, set_actor
from ..economics import balance, stages
from ..economics import snapshot as snap
from ..delegation import results
from ..memory import experiences, sources
from ..settings import PROMPTS_DIR, Config, fmt_eur
from ..tools.web import wrap_untrusted

SNAPSHOT_TAG = "[instantané financier]"


INPUT_CHARS = 4000                 # par entrée transmise à un sous-agent ; la coupure est signalée


class ContextBuilder:
    def __init__(self, cfg: Config, registry: Any):
        self.cfg = cfg
        self.registry = registry
        prompts = cfg.section("prompts")
        self.prompt_version = prompts.get("version", "v1")
        self.directive = (PROMPTS_DIR / prompts.get("central_directive", "central_directive.v1.md")).read_text(
            encoding="utf-8")
        mandate_prompt = PROMPTS_DIR / prompts.get("mandate", "mandate.v1.md")
        self.mandate_directive, self.mandate_version = mandate_prompt.read_text(encoding="utf-8"), mandate_prompt.stem

    def rules_summary(self, conn: psycopg.Connection) -> str:
        grants = [r["capability"] for r in conn.execute(
            "SELECT capability FROM permission_grants WHERE revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > now()) ORDER BY capability").fetchall()]
        lim = snap.limits(conn)
        llm, total = lim.get("llm_api", {}), lim.get("total", {})
        forbidden = ", ".join(self.cfg.policy.get("forbidden", []))
        return (f"Permissions en vigueur : {', '.join(grants) or 'aucune'}. Interdits : {forbidden}. "
                f"Plafonds : LLM {fmt_eur(llm.get('per_month_eur_micros'))} par mois, "
                f"{fmt_eur(llm.get('per_day_eur_micros'))} par jour, {fmt_eur(llm.get('per_cycle_eur_micros'))} "
                f"par cycle ; enveloppe totale {fmt_eur(total.get('per_month_eur_micros'))} par mois. "
                "Effets externes : approbation du propriétaire à chaque fois ; la tâche attend sa décision. "
                "Capacité absente : request_permission ou autre stratégie. Une tranche épuisée bloque l'objectif "
                "jusqu'à sa réévaluation en revue.")

    def state(self, conn: psycopg.Connection, task: dict[str, Any], actor: ActorContext) -> dict[str, Any]:
        goal = None
        if task.get("goal_id"):
            goal = conn.execute("SELECT id, title, status, goal_domain, success_criteria, stop_criteria, criteria "
                                "FROM goals WHERE id = %s", (task["goal_id"],)).fetchone()
        state: dict[str, Any] = {
            "task": {k: task.get(k) for k in ("id", "kind", "title", "profile", "goal_id", "payload",
                                              "stagnant_cycles", "cycles_since_review")},
            "goal": goal,
            "permanent_objectives": conn.execute(
                "SELECT goal_domain, title FROM goals WHERE permanent ORDER BY goal_domain").fetchall(),
            "open_goals": conn.execute(
                """SELECT id, kind, status, goal_domain, title FROM goals
                   WHERE NOT permanent AND status IN ('proposed', 'active', 'blocked', 'waiting_owner')
                   ORDER BY priority DESC, created_at LIMIT 20""").fetchall(),
            "recent_cycles": conn.execute(
                """SELECT outcome, summary, ended_at FROM cycles WHERE task_id = %s AND ended_at IS NOT NULL
                   ORDER BY ended_at DESC LIMIT 5""", (task["id"],)).fetchall(),
            "executions": conn.execute(
                """SELECT id, tool, state, policy_reason, resolution, created_at FROM tool_executions
                   WHERE task_id = %s AND state <> 'proposed' ORDER BY created_at DESC LIMIT 10""",
                (task["id"],)).fetchall(),
        }
        if task.get("goal_id"):
            st = stages.current(conn, task["goal_id"])
            if st is not None:
                state["stage"] = {"version": st["version"], "stage_max": fmt_eur(st["stage_max"]),
                                  "spent": fmt_eur(st["spent"]), "remaining": fmt_eur(st["remaining"])}
        mandates = conn.execute(                 # suivi seulement : le résultat est remis à part, balisé
            """SELECT id, left(objective, 200) AS objective, status, deadline, cost_eur_micros FROM mandates
               WHERE parent_task_id = %s ORDER BY created_at DESC LIMIT 10""", (task["id"],)).fetchall()
        if mandates:
            state["mandates"] = [{**m, "status": m["status"] or "active"} for m in mandates]
        if task["kind"] == "step" and (searched := causal.for_context(conn, task["id"])):
            state["causal"] = searched
        if task["kind"] == "step" and (known := skills.for_context(conn, task["id"])):
            state["skills"] = known
        if task["kind"] == "review":
            state["needs_review_tasks"] = conn.execute(
                """SELECT id, title, stagnant_cycles, cycles_since_review FROM tasks
                   WHERE needs_review AND state = 'ready' ORDER BY updated_at LIMIT 20""").fetchall()
            state["owner_events"] = conn.execute(
                """SELECT kind, payload, ts FROM events WHERE actor = 'owner' AND ts > now() - interval '7 days'
                   ORDER BY seq DESC LIMIT 10""").fetchall()
            state["continuity_signals"] = conn.execute(
                """SELECT id AS event_id, payload, ts FROM events WHERE kind = 'continuity_signal'
                   AND ts > now() - interval '1 day' ORDER BY seq DESC LIMIT 10""").fetchall()
            state["experiences_to_learn"] = experiences.to_learn(conn)
            state["blocked_goals"] = stages.blocked_goals(conn)
            state["objective_balance"] = balance.report(conn, self.cfg)
            state["pending_approvals"] = conn.execute(
                """SELECT r.id, x.tool, x.task_id, r.expires_at FROM approval_requests r
                   JOIN tool_executions x ON x.id = r.tool_execution_id
                   WHERE x.state = 'waiting_approval' ORDER BY r.created_at LIMIT 10""").fetchall()
            state["permission_requests"] = conn.execute(
                """SELECT r.capability, r.created_at, d.decision, d.comment FROM permission_requests r
                   LEFT JOIN permission_request_decisions d ON d.request_id = r.id
                   ORDER BY r.created_at DESC LIMIT 10""").fetchall()
            state["busy_project_goals"] = conn.execute(
                """SELECT count(DISTINCT g.id) AS n FROM goals g JOIN tasks t ON t.goal_id = g.id
                   WHERE NOT g.permanent AND g.status = 'active' AND g.goal_domain = 'project'
                     AND t.state IN ('created', 'ready', 'running', 'waiting_approval')""").fetchone()["n"]
            runner = getattr(self.registry.env, "sandbox", None)
            up, why = runner.available() if runner is not None else (False, "aucune sandbox")
            state["sandbox"] = {"available": up, "reason": why}
            state["unknown_executions"] = conn.execute(
                """SELECT id, tool, task_id, resolution FROM tool_executions WHERE state = 'unknown'
                   ORDER BY created_at DESC LIMIT 10""").fetchall()
        return json.loads(dumps(state))

    def mandate_state(self, conn: psycopg.Connection, task: dict[str, Any], actor: ActorContext,
                      mandate: Mandate) -> dict[str, Any]:
        """Contexte d'un sous-agent (§3.6) : son mandat et ses propres cycles. Rien de l'historique du parent,
        ni des objectifs, ni des finances de Fred."""
        return json.loads(dumps({
            "task": {"id": task["id"], "kind": "mandate", "profile": task["profile"]},
            "mandate": {"id": mandate.id, "objective": mandate.objective,
                        "acceptance_criteria": mandate.acceptance_criteria, "deadline": mandate.deadline,
                        "capabilities": sorted(mandate.capabilities)},
            "inputs": self._inputs(conn, actor, mandate),
            "result_schema": {"name": mandate.result_schema,
                              "schema": results.SCHEMAS[mandate.result_schema].model_json_schema()},
            "recent_cycles": conn.execute(
                """SELECT outcome, summary, ended_at FROM cycles WHERE task_id = %s AND ended_at IS NOT NULL
                   ORDER BY ended_at DESC LIMIT 5""", (task["id"],)).fetchall(),
            "executions": conn.execute(
                """SELECT tool, state, policy_reason, left(result_ref, 500) AS result FROM tool_executions
                   WHERE task_id = %s AND state <> 'proposed' ORDER BY created_at DESC LIMIT 10""",
                (task["id"],)).fetchall()}))

    @staticmethod
    def _inputs(conn: psycopg.Connection, actor: ActorContext, mandate: Mandate) -> list[dict[str, Any]]:
        columns = {"artifact": ("name || E'\\n' || content", "untrusted"),
                   "memory": ("content", "provenance = 'external'"),
                   "experience": ("summary || ' — attendu : ' || expected || ' — observé : ' || observed",
                                  "untrusted")}
        out = []
        with conn.transaction():
            set_actor(conn, actor.root_task_id, actor.depth)
            for ref in mandate.inputs:
                kind, ident = sources.parse(ref)
                text, external = columns[kind]
                row = conn.execute(f"SELECT left({text}, %s) AS c, length({text}) AS n, {external} AS external "
                                   f"FROM {sources.TABLES[kind]} WHERE id = %s", (INPUT_CHARS, ident)).fetchone()
                item: dict[str, Any] = {"ref": ref, "content": row["c"] if row else None}
                if row and row["external"]:
                    item["content"] = wrap_untrusted(row["c"])
                if row and row["n"] > INPUT_CHARS:
                    item |= {"truncated": True, "total_chars": row["n"]}
                out.append(item)
        return out

    def mandate_rules(self, mandate: Mandate) -> str:
        return (f"Outils du mandat : {', '.join(sorted(mandate.capabilities))}. Tout autre outil est refusé. "
                "Aucun effet externe, aucune délégation, aucune demande de permission.")

    def _build_mandate(self, conn: psycopg.Connection, task: dict[str, Any], conversation: list[dict[str, Any]],
                       actor: ActorContext, memory: str, mandate: Mandate) -> LLMRequest:
        messages = [{"role": "user", "content": dumps(self.mandate_state(conn, task, actor, mandate))}]
        if memory:
            messages.append({"role": "user", "content": memory})
        messages += conversation
        messages.append({"role": "user", "content": f"{SNAPSHOT_TAG}\n{snap.slot(self.cfg)}"})
        return LLMRequest(profile=TaskProfile(task["profile"]), prompt_version=self.mandate_version,
                          system_blocks=[self.mandate_directive, self.mandate_rules(mandate)],
                          tools=self.registry.specs(capabilities=mandate.capabilities), messages=messages,
                          max_output_tokens=int(self.cfg.section("delegation").get("max_output_tokens", 1024)),
                          timeout_s=float(self.cfg.limits.get("llm_timeout_seconds", 120)))

    def build(self, conn: psycopg.Connection, task: dict[str, Any], conversation: list[dict[str, Any]],
              choice: ModelChoice, actor: ActorContext, memory: str = "",
              mandate: Mandate | None = None) -> LLMRequest:
        if mandate is not None:
            return self._build_mandate(conn, task, conversation, actor, memory, mandate)
        state = self.state(conn, task, actor)
        messages = [{"role": "user", "content": dumps(state)}]                   # 4. état
        if memory:
            messages.append({"role": "user", "content": memory})                 # 5. mémoire rappelée
        messages += conversation                                                 # 6. résultats du cycle
        messages.append({"role": "user", "content": f"{SNAPSHOT_TAG}\n{snap.slot(self.cfg)}"})
        tools = self.registry.specs(task["kind"])
        if not causal.searching(conn, task["id"]):          # définition longue, payée à chaque appel : seulement si utile
            tools = [t for t in tools if t.name != "run_experiment"]
        shown = skills.tools_shown(conn, task["id"])
        tools = [t for t in tools if t.name in shown or not t.name.endswith("_skill")]
        return LLMRequest(profile=TaskProfile(task["profile"]), prompt_version=self.prompt_version,
                          system_blocks=[self.directive, self.rules_summary(conn)],
                          tools=tools, messages=messages,
                          max_output_tokens=int(self.cfg.limits.get("max_output_tokens", 2048)),
                          timeout_s=float(self.cfg.limits.get("llm_timeout_seconds", 120)))

    def finalize(self, draft: LLMRequest, snapshot_text: str) -> LLMRequest:
        messages = list(draft.messages)
        messages[-1] = {"role": "user", "content": f"{SNAPSHOT_TAG}\n{snap.fits(self.cfg, snapshot_text)}"}
        return draft.model_copy(update={"messages": messages})


def prefix_hash(request: LLMRequest) -> str:
    stable = dumps({"tools": [t.model_dump() for t in request.tools], "system": request.system_blocks})
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()
