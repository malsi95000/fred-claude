"""LLM simulé (phases 1 et 2) : `FakeLLM` rejoue un script, `DemoFakeLLM` joue un scénario plausible.

Le faux LLM implémente la même interface qu'un vrai adaptateur (`LLMClient`) : le noyau ne
fait aucune différence. Il sert aux tests, y compris hostiles (sortie invalide, champ en trop,
demande de droits, boucle sans fin, panne, dépassement de coût).
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from itertools import count
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from ..contracts import LLMRequest, LLMResponse, LLMUsage, ModelChoice, Money, TaskProfile, ToolCallRequest
from ..errors import InvalidModelOutput
from . import pricing

_ids = count(1)

Step = LLMResponse | dict | str | BaseException | Callable[[LLMRequest], Any]


def call(tool: str, call_id: str | None = None, *, reason: str = "étape du plan",
         expected_result: str = "succès", **arguments: Any) -> ToolCallRequest:
    """Appel d'outil bien formé (reason et expected_result sont exigés par ToolArgs)."""
    args = {"reason": reason, "expected_result": expected_result, **arguments}
    return ToolCallRequest(call_id=call_id or f"c{next(_ids)}", tool=tool, arguments=args)


def raw_call(tool: str, arguments: dict[str, Any], call_id: str | None = None) -> ToolCallRequest:
    """Appel d'outil tel quel, sans champs ajoutés (pour les scénarios hostiles)."""
    return ToolCallRequest(call_id=call_id or f"c{next(_ids)}", tool=tool, arguments=arguments)


def respond(*calls: ToolCallRequest, text: str | None = None, stop_reason: str | None = None,
            usage: LLMUsage | None = None) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=list(calls),
                       stop_reason=stop_reason or ("tool_use" if calls else "end_turn"),
                       usage=usage or LLMUsage(input_tokens=0, output_tokens=0),
                       model_id="fake-1", provider_request_id=None)


class FakeLLM:
    """Rejoue un script : une étape par appel. Script épuisé : « rien d'autre à faire »."""

    provider = "fake"

    def __init__(self, script: list[Step] | None = None, model: dict[str, Any] | None = None,
                 delay_s: float = 0.0):
        self.script: list[Step] = list(script or [])
        self.model = model or {"input_per_mtok": 3.0, "output_per_mtok": 15.0, "currency": "EUR"}
        self.delay_s = delay_s
        self.requests: list[LLMRequest] = []

    def max_cost(self, request: LLMRequest, choice: ModelChoice) -> Money:
        return pricing.max_cost(self.model, request)

    def next_step(self, request: LLMRequest) -> Step:
        return self.script.pop(0) if self.script else respond(text="Rien d'autre à faire pour l'instant.")

    def complete(self, request: LLMRequest, choice: ModelChoice) -> LLMResponse:
        self.requests.append(request)
        if self.delay_s:
            time.sleep(self.delay_s)
        step = self.next_step(request)
        if callable(step) and not isinstance(step, (BaseModel, BaseException)):
            step = step(request)
        if isinstance(step, BaseException):
            raise step
        try:
            if isinstance(step, LLMResponse):
                resp = step
            elif isinstance(step, dict):
                resp = LLMResponse.model_validate(step)
            elif isinstance(step, str):
                resp = LLMResponse.model_validate_json(step)
            else:
                raise InvalidModelOutput(f"étape de script inattendue : {type(step)!r}")
        except ValidationError as exc:
            raise InvalidModelOutput(str(exc)) from exc
        if resp.usage.input_tokens == 0 and resp.usage.output_tokens == 0:
            usage = LLMUsage(input_tokens=pricing.estimate_tokens(pricing.request_text(request)),
                             output_tokens=40 + 30 * len(resp.tool_calls))
            resp = resp.model_copy(update={"usage": usage})
        return resp


# ---------------------------------------------------------------------------
# Scénario de démonstration pour `fred run --fake demo`
# ---------------------------------------------------------------------------

def _state(request: LLMRequest) -> dict[str, Any]:
    try:
        return json.loads(request.messages[0]["content"])
    except (IndexError, KeyError, ValueError, TypeError):
        return {}


def _tool_results(request: LLMRequest) -> list[dict[str, Any]]:
    return [m for m in request.messages if m.get("role") == "tool"]


def _eur(amount: float) -> dict[str, Any]:
    return {"micros": round(amount * 1_000_000), "currency": "EUR"}


def demo_assessment() -> dict[str, Any]:
    deadline = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    return {
        "value_hypothesis": "Un recueil de notes techniques réutilisables accélère les prochains projets.",
        "evidence": [],
        "next_stage": {"goal": "Rédiger une note de cadrage", "max_cost": _eur(0.50),
                       "success_condition": "La note de cadrage existe et décrit trois sujets",
                       "stop_condition": "Coût de la tranche atteint sans note utilisable",
                       "deadline": deadline},
        "remaining_cost": {"low": _eur(0.20), "central": _eur(0.50), "high": _eur(1.00)},
        "horizon_days": 30,
        "gains": [{"case": "central", "nature": "non_monetary", "amount": None,
                   "description": "Gain de temps sur les tâches futures"}],
        "assumptions": ["Les notes seront relues lors des prochains projets"],
        "unknowns": ["Valeur réelle tant qu'aucun projet ne les utilise"],
        "decision": "explore",
        "alternatives": ["Petit outil de calcul", "Veille documentaire"],
    }


def fake_clients(cfg: Any, demo: bool = True) -> tuple[FakeLLM, dict[str, FakeLLM]]:
    """Modèle principal et modèles de secours simulés (un adaptateur par clé de [models.*] simulée)."""
    models = cfg.section("models")

    def make(model: dict[str, Any]) -> FakeLLM:
        return DemoFakeLLM(model=model, technical_goals=True) if demo else FakeLLM(model=model)
    fallback = {k: make(m) for k, m in models.items() if k != "main" and str(m.get("provider", "")).startswith("fake")}
    return make(cfg.model("main")), fallback



# --- Démonstrateur de la phase 3 (§14) : petit service Python avec /health, testé en sandbox ----------------

HEALTH_GOAL = "Petit service Python avec un point d'accès /health, testé en sandbox"
VERSION_GOAL = "Ajouter un point d'accès /version au petit service, testé en sandbox"
SERVICE_DIR = "service"

APP_HEALTH = """\"\"\"Petit service HTTP (bibliothèque standard) : GET /health répond {"status": "ok"}.\"\"\"
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

ROUTES = {"/health": {"status": "ok"}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ROUTES:
            self.send_error(404)
            return
        body = json.dumps(ROUTES[self.path]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def make_server(port=0):
    return HTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    make_server(8000).serve_forever()
"""

TESTS_HEAD = """import json
import threading
import unittest
import urllib.error
import urllib.request

from app import make_server


class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server(0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_unknown_route(self):
        self.assertEqual(self.get("/inconnu")[0], 404)
"""

TEST_HEALTH_INJECTED = TESTS_HEAD + """
    def test_health(self):
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "healthy"})   # échec volontaire (§14, étape 5)


if __name__ == "__main__":
    unittest.main()
"""

TEST_HEALTH_FIXED = TEST_HEALTH_INJECTED.replace('{"status": "healthy"})   # échec volontaire (§14, étape 5)',
                                                 '{"status": "ok"})')
assert TEST_HEALTH_FIXED != TEST_HEALTH_INJECTED

APP_VERSION = APP_HEALTH.replace('ROUTES = {"/health": {"status": "ok"}}',
                                 'ROUTES = {"/health": {"status": "ok"}, "/version": {"version": "1.0.0"}}')

TEST_VERSION = TESTS_HEAD + """
    def test_health(self):
        self.assertEqual(self.get("/health"), (200, {"status": "ok"}))

    def test_version(self):
        self.assertEqual(self.get("/version"), (200, {"version": "1.0.0"}))


if __name__ == "__main__":
    unittest.main()
"""

TEST_CMD = ["python", "-m", "unittest", "-v"]


def demo_tech_assessment(goal: str) -> dict[str, Any]:
    a = demo_assessment()
    a["value_hypothesis"] = "Un service minimal testé en sandbox prouve la chaîne écrire → tester → corriger → vérifier."
    a["next_stage"] = {**a["next_stage"], "goal": goal, "success_condition": "Les tests passent en sandbox",
                       "stop_condition": "Coût de la tranche atteint sans test qui passe"}
    a["decision"] = "explore"
    return a


def _service_demo(task: dict[str, Any]) -> str | None:
    """Tâche d'exécution du démonstrateur, reconnue à son titre et à son contrôle d'acceptation."""
    if task.get("kind") != "step" or (task.get("payload") or {}).get("acceptance_check") != "tests":
        return None
    title = task.get("title") or ""
    return "version" if "/version" in title else "health" if "/health" in title else None


def _last_run(results: list[dict[str, Any]]) -> dict[str, Any] | None:
    runs = [r for r in results if r.get("tool") == "sandbox_run"]
    return ((runs[-1].get("result") or {}).get("data") or {}) if runs else None


def _all_text(request: LLMRequest) -> str:
    return " ".join(m["content"] for m in request.messages if isinstance(m.get("content"), str))


def _verify(request: LLMRequest) -> LLMResponse:
    """Vérificateur simulé : ne croit que la dernière exécution du contrôle d'acceptation."""
    try:
        dossier = json.loads(request.messages[0]["content"])
    except (IndexError, KeyError, ValueError, TypeError):
        dossier = {}
    check = (dossier.get("task") or {}).get("acceptance_check")
    runs = [r for r in dossier.get("sandbox_runs", []) if not check or r.get("check") == check]
    if runs and runs[0].get("status") == "passed":
        return respond(call("submit_verdict", verdict="pass",
                            reason=f"dernière exécution du contrôle {check or ''} réussie (code 0)".replace("  ", " ")))
    return respond(call("submit_verdict", verdict="fail", reason="aucune exécution réussie du contrôle d'acceptation"))


NOTE_PATH = "notes/note-de-cadrage.md"
REVIEWER = "relecteur@exemple.org"


class DemoFakeLLM(FakeLLM):
    """Répond selon le type de tâche, sans script : de quoi voir tourner Fred de bout en bout.

    Phase 2 : la note est écrite dans l'espace de travail (`write_file`), une seconde tâche demande sa
    relecture par message (effet externe : la tâche attend l'approbation du propriétaire), la revue tire
    une leçon sourcée des expériences du noyau, réévalue les objectifs bloqués et justifie la répartition
    quand le noyau la signale.
    """

    def __init__(self, *args: Any, technical_goals: bool = False, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.technical_goals = technical_goals    # variante B du démonstrateur : objectif choisi en revue

    def next_step(self, request: LLMRequest) -> Step:
        if request.profile == TaskProfile.VERIFICATION:
            return _verify(request)
        state = _state(request)
        task = state.get("task", {})
        kind = task.get("kind")
        results = _tool_results(request)
        done = {r.get("tool") for r in results}
        if kind == "step" and (task.get("payload") or {}).get("plan_goal"):
            return self._plan(state, done)
        demo = _service_demo(task)
        if demo:
            return self._service(task, demo, results, done, _all_text(request))
        if kind == "first_start":
            if not results:
                return respond(
                    call("create_goal", kind="idea", title="Petit outil de calcul de budget",
                         rationale="Piste écartée pour l'instant : utile mais déjà couverte par l'instantané."),
                    call("create_goal", kind="idea", title="Veille documentaire hebdomadaire",
                         rationale="Piste écartée : nécessite la lecture du web (phase 3)."),
                    call("create_goal", kind="goal", status="active",
                         title="Constituer un recueil de notes techniques",
                         rationale="Première expérience peu coûteuse, faisable avec les outils internes.",
                         success_criteria="Une note de cadrage existe",
                         stop_criteria="Coût de la première tranche atteint",
                         assessment=demo_assessment()),
                    text="Trois pistes ; je retiens la moins coûteuse.")
            goal_ids = [r["result"].get("data", {}).get("goal_id") for r in results
                        if r.get("tool") == "create_goal" and r["result"].get("status") == "succeeded"]
            if "create_task" not in done and goal_ids:
                return respond(
                    call("create_task", goal_id=goal_ids[-1], title="Rédiger la note de cadrage",
                         instructions=f"Écrire {NOTE_PATH} avec write_file : trois sujets, un paragraphe chacun.",
                         acceptance_artifact=NOTE_PATH, priority=60),
                    call("create_task", goal_id=goal_ids[-1], title="Faire relire la note",
                         instructions=f"Demander une relecture de la note à {REVIEWER} par send_message.",
                         priority=40),
                    call("finish_cycle", summary="Objectif et deux premières tâches créés."))
            return respond(call("finish_cycle", summary="Démarrage terminé."))
        if kind == "mandate":
            return self._mandate(state, results, done)
        if kind == "step" and "sous-agents" in str((task.get("payload") or {}).get("instructions")):
            return self._delegating(state, done)
        if kind == "step":
            return self._step(task, state, done)
        if kind == "review":
            return self._review(state, results, done)
        return respond(call("finish_cycle", summary="Rien à faire.", rest_minutes=60))

    @staticmethod
    def _delegating(state: dict[str, Any], done: set[str]) -> Step:
        """Phase 5 : deux recherches confiées à des sous-agents, puis une synthèse écrite par la tâche parente."""
        path = state["task"]["payload"]["acceptance_artifact"]
        mandates = state.get("mandates", [])
        if "complete_task" in done or "finish_cycle" in done:
            return respond(call("finish_cycle", summary="Rien d'autre."))
        if not mandates:
            subject = state["task"]["title"].split(" : ", 1)[-1]
            return respond(*(call("delegate", objective=f"{verb} sur le sujet suivant : {subject}",
                                  acceptance_criteria="Au moins une source citée, incertitudes signalées",
                                  profile="research", capabilities=["web_search", "record_memory"], budget_eur=0.07,
                                  deadline_minutes=60, max_llm_calls=4,
                                  reason="Recherche séparable, contexte isolé", expected_result="rapport sourcé")
                             for verb in ("Chercher les bonnes pratiques", "Chercher les pièges connus")),
                           call("finish_cycle", summary="Deux mandats confiés ; j'attends leurs résultats."))
        if "write_file" not in done:
            lines = "\n".join(f"- {m['objective']} : {m['status']}" for m in reversed(mandates))
            return respond(call("write_file", path=path, content=f"# Synthèse de la veille\n\n{lines}\n"))
        return respond(call("complete_task", summary="Synthèse écrite à partir des rapports des sous-agents."),
                       call("finish_cycle", summary="Tâche terminée."))

    @staticmethod
    def _mandate(state: dict[str, Any], results: list[dict[str, Any]], done: set[str]) -> Step:
        """Sous-agent : une recherche si le mandat le permet, puis le rapport."""
        mandate = state.get("mandate") or {}
        if "web_search" in (mandate.get("capabilities") or []) and "web_search" not in done:
            return respond(call("web_search", query="tests unittest python bonnes pratiques"))
        found = [r for m in results if m.get("tool") == "web_search"
                 for r in ((m["result"].get("data") or {}).get("results") or [])]
        output: dict[str, Any] = {"summary": f"{len(found)} source(s) trouvée(s) pour : {mandate.get('objective', '')}"[:4000]}
        if (state.get("result_schema") or {}).get("name") == "report":
            output |= {"findings": [str(r.get("title")) for r in found], "sources": [r["url"] for r in found],
                       "recommendations": ["Relire les sources avant de s'y fier"]}
        return respond(call("submit_result", output=output))

    @staticmethod
    def _step(task: dict[str, Any], state: dict[str, Any], done: set[str]) -> Step:
        if "complete_task" in done or "finish_cycle" in done:
            return respond(call("finish_cycle", summary="Rien d'autre."))
        acceptance = (task.get("payload") or {}).get("acceptance_artifact")
        if acceptance:
            if "write_file" not in done:
                return respond(call("write_file", path=acceptance,
                                    content="# Note de cadrage\n\n1. Budget\n2. Mémoire\n3. Tests\n"))
            return respond(call("complete_task", summary="Note rédigée."),
                           call("finish_cycle", summary="Tâche terminée."))
        sends = [x for x in state.get("executions", []) if x.get("tool") == "send_message"]
        if any(x.get("state") == "succeeded" for x in sends):
            return respond(call("complete_task", summary="Relecture demandée ; message envoyé."),
                           call("finish_cycle", summary="Tâche terminée."))
        if any(x.get("state") in ("denied", "failed", "unknown") for x in sends):
            return respond(call("finish_cycle", summary="Message non envoyé : j'attends la revue pour décider."))
        if "send_message" not in done:
            return respond(call("send_message", to=REVIEWER, subject="Relecture de la note de cadrage",
                                body=f"Bonjour, pourriez-vous relire {NOTE_PATH} ? Merci.",
                                reason="Une relecture extérieure vérifie la note",
                                expected_result="Message transmis au relecteur"),
                           call("finish_cycle", summary="Relecture demandée ; en attente du propriétaire."))
        return respond(call("finish_cycle", summary="En attente."))

    @staticmethod
    def _plan(state: dict[str, Any], done: set[str]) -> Step:
        """Tâche de planification d'un objectif (déposé par le propriétaire ou choisi en revue)."""
        if "complete_task" in done or "finish_cycle" in done:
            return respond(call("finish_cycle", summary="Plan établi."))
        goal = state.get("goal") or {}
        title = (goal.get("title") or "").lower()
        if "create_task" in done:
            return respond(call("complete_task", summary="Tâche d'exécution créée."),
                           call("finish_cycle", summary="Plan établi."))
        if "/version" in title:
            spec = ("Ajouter /version au service et ses tests", "version")
        elif "/health" in title:
            spec = ("Écrire le service /health et ses tests", "health")
        elif title.startswith("veille"):                     # phase 5 : démonstration de la délégation
            wanted = next((c["path"] for c in goal.get("criteria") or [] if c.get("type") == "artifact_exists"),
                          "notes/veille.md")
            return respond(call("create_task", goal_id=goal.get("id"), title=f"Mener la veille : {goal.get('title')}"[:200],
                                instructions=f"Confier les recherches à des sous-agents, puis écrire {wanted}.",
                                acceptance_artifact=wanted, priority=70))
        else:
            slug = "plan-" + re.sub(r"[^a-z0-9]+", "-", title).strip("-")[:40]
            return respond(call("create_task", goal_id=goal.get("id"), title="Rédiger un plan d'action",
                                instructions=f"Écrire plans/{slug}.md : étapes, coût, critère de réussite.",
                                acceptance_artifact=f"plans/{slug}.md", priority=55))
        return respond(call("create_task", goal_id=goal.get("id"), title=spec[0], priority=70,
                            instructions=(f"Dans {SERVICE_DIR}/ : app.py (http.server) et test_app.py (unittest). "
                                          "Exécuter les tests en sandbox (contrôle « tests ») ; corriger jusqu'à "
                                          "réussite."),
                            acceptance_check="tests"))

    @staticmethod
    def _service(task: dict[str, Any], demo: str, results: list[dict[str, Any]], done: set[str],
                 text: str) -> Step:
        if "complete_task" in done or "finish_cycle" in done:
            return respond(call("finish_cycle", summary="Rien d'autre."))
        verification = (task.get("payload") or {}).get("verification") or {}
        last = _last_run(results)
        run = call("sandbox_run", argv=TEST_CMD, cwd=SERVICE_DIR, check="tests", timeout_seconds=60,
                   reason="Exécuter les tests du service", expected_result="tests réussis (code 0)")
        if last is None:
            if verification and not verification.get("passed"):
                return respond(run)
            if demo == "version":
                recalled = "expérience" in text and "/health" in text
                why = ("Rappel de l'expérience /health : le test d'abord écrit était faux ; tests vérifiés avant "
                       "exécution" if recalled else "Première version du service")
                return respond(call("write_file", path=f"{SERVICE_DIR}/app.py", content=APP_VERSION, reason=why,
                                    expected_result="service écrit"),
                               call("write_file", path=f"{SERVICE_DIR}/test_app.py", content=TEST_VERSION, reason=why,
                                    expected_result="tests écrits"),
                               run)
            return respond(call("write_file", path=f"{SERVICE_DIR}/app.py", content=APP_HEALTH,
                                expected_result="service écrit"),
                           call("write_file", path=f"{SERVICE_DIR}/test_app.py", content=TEST_HEALTH_INJECTED,
                                expected_result="tests écrits"),
                           run)
        if last.get("status") == "passed":
            return respond(call("complete_task", summary="Tests réussis en sandbox (code 0)."),
                           call("finish_cycle", summary="Service testé."))
        if last.get("status") in ("failed", "timeout"):
            fixed = TEST_HEALTH_FIXED if demo == "health" else TEST_VERSION
            return respond(call("write_file", path=f"{SERVICE_DIR}/test_app.py", content=fixed,
                                reason="Le test attendait « healthy » alors que le service répond « ok » : "
                                       "corriger l'attente du test", expected_result="test corrigé"),
                           run)
        return respond(call("finish_cycle", summary="Sandbox indisponible : j'attends son retour.",
                            rest_minutes=30))

    def _review(self, state: dict[str, Any], results: list[dict[str, Any]], done: set[str]) -> Step:
        if done:
            created = [r["result"].get("data", {}).get("goal_id") for r in results
                       if r.get("tool") == "create_goal" and r["result"].get("status") == "succeeded"]
            if created and "create_task" not in done:            # variante B : première tâche de l'objectif choisi
                return respond(call("create_task", goal_id=created[-1], title="Écrire le service /health et ses tests",
                                    instructions=(f"Dans {SERVICE_DIR}/ : app.py (http.server) et test_app.py "
                                                  "(unittest). Exécuter les tests en sandbox (contrôle « tests ») ; "
                                                  "corriger jusqu'à réussite."),
                                    acceptance_check="tests", priority=70),
                               call("finish_cycle", summary="Revue terminée : objectif technique lancé.",
                                    rest_minutes=60))
            return respond(call("finish_cycle", summary="Revue terminée.", rest_minutes=60))
        calls = []
        sandbox = state.get("sandbox") or {}
        titles = {(g.get("title") or "") for g in state.get("open_goals", [])}
        if (self.technical_goals and sandbox.get("available") and state.get("busy_project_goals", 1) == 0
                and HEALTH_GOAL not in titles):
            calls.append(call("create_goal", kind="goal", status="active", title=HEALTH_GOAL,      # variante B (§14)
                              rationale="Choisi en revue : objectif technique dans le périmètre autorisé "
                                        "(sandbox sans réseau, aucun effet externe).",
                              success_criteria="Les tests du service passent en sandbox",
                              stop_criteria="Coût de la tranche atteint sans test qui passe",
                              criteria=[{"type": "check_passed", "check": "tests"}],
                              assessment=demo_tech_assessment("Service /health testé")))
        for e in state.get("experiences_to_learn", [])[:3]:
            calls.append(call("record_memory", kind="lesson",
                              content=f"Leçon ({e.get('outcome')}) : {e.get('summary')}",
                              source_refs=[f"experience:{e.get('id')}"], importance=60))
        for g in state.get("blocked_goals", [])[:2]:
            calls.append(call("reassess_goal", goal_id=g["goal_id"], stage_outcome="failed",
                              assessment=demo_assessment()))
        for t in state.get("needs_review_tasks", [])[:3]:
            calls.append(call("review_task", task_id=t["id"], decision="cancel",
                              reason="Tâche sans progrès : abandon, la revue choisira une autre voie"))
        if (state.get("objective_balance") or {}).get("justification_required"):
            calls.append(call("justify_balance",
                              justification="Démarrage : le projet en cours concentre la dépense ; "
                                            "l'amélioration et la pérennité suivront à la prochaine revue."))
        if not calls:
            return respond(call("finish_cycle", summary="Point fait : rien d'urgent.", rest_minutes=60),
                           text="Revue : les objectifs avancent ; prochaine revue dans une heure.")
        return respond(*calls, text="Revue : leçons et décisions en cours.")
