"""Raisonnement causal (phase 6, §8.5) : critère de sortie, plan figé avant l'exécution, verdict rendu par la base,
refus d'une conclusion sans expérience, et contournements tentés par le LLM."""

from __future__ import annotations

import json
import random
import shutil
import threading
import time

import psycopg
import pytest

from fred import causal, owner
from fred.core import health, tasks, verification
from fred.db import connect, jsonb
from fred.core.worker import Worker
from fred.inference.fake import DIAGNOSIS_GOAL, INVOICE_FILES, DemoFakeLLM, call, respond
from fred.sandbox.runner import SandboxResult, ScriptedRunner
from fred.tools import measure
from fred.tools.files import root

from conftest import local_python_runner, make_step, one, step
from test_demonstrator import PACED, drive

FINISH = respond(call("finish_cycle", summary="fin"))
PROBE = '''from facture import total
valeur = total({price})
print("sonde terminée")
if valeur != {good}:
    print("total faux :", valeur)
    raise SystemExit(1)
'''
FILES = {
    "facture/facture.py": "import remise\nimport tva\n\n\ndef total(prix):\n    return tva.appliquer(remise.appliquer(prix))\n",
    "facture/remise.py": "def appliquer(montant):\n    return round(montant * 0.9, 1)\n",
    "facture/tva.py": "def appliquer(montant):\n    return int(montant * 1.2 * 100) / 100\n",
}
REMISE = {"factor": "arrondi de la remise", "path": "facture/remise.py", "old": "0.9, 1)", "new": "0.9, 2)"}
TVA = {"factor": "troncature de la TVA", "path": "facture/tva.py", "old": "int(montant * 1.2 * 100) / 100",
       "new": "round(montant * 1.2, 2)"}
CAUSES = ["la remise est arrondie au dixième", "la TVA est tronquée au lieu d'être arrondie"]
PROBLEM = "le total d'une facture est faux de quelques centimes"


def workspace(cfg, price=1.07, good=1.15, **extra):
    """Deux défauts plausibles dans le code ; selon le prix, un seul des deux explique le total faux."""
    for path, content in {**FILES, "facture/sonde.py": PROBE.format(price=price, good=good), **extra}.items():
        full = root(cfg) / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8", newline="\n")


def variants(remise=("gone", "persists"), tva=("persists", "gone")):
    return [{**REMISE, "predictions": dict(zip(("H1", "H2"), remise))}, {**TVA, "predictions": dict(zip(("H1", "H2"), tva))}]


def experiment(request, **kw):
    """Étape de script : l'expérience porte sur le dernier problème ouvert dans ce cycle."""
    pid = next(json.loads(json.dumps(m["result"]))["data"]["problem_id"] for m in reversed(request.messages)
               if m.get("tool") == "propose_causes")
    args = {"problem_id": pid, "argv": ["python", "sonde.py"], "cwd": "facture", "done_text": "sonde terminée",
            "symptom_text": "total faux", "variants": variants(), "replays": 2, **kw}
    return respond(call("run_experiment", **args))


PROPOSE = respond(call("propose_causes", problem=PROBLEM, causes=CAUSES))


def results(rt, tool):
    return [m["result"] for r in rt.llm.requests[-1:] for m in r.messages if m.get("tool") == tool]


def healthy(admin):
    assert [r for r in health.check(admin) if r["level"] == "échec"] == []


def verdicts(admin):
    return {r["label"]: r["verdict"] for r in admin.execute(
        "SELECT h.label, f.verdict FROM causal_findings f JOIN causal_hypotheses h ON h.memory_id = f.memory_id")}


def tool_errors(rt, tool="run_experiment"):
    return [(r["error_code"], r["data"]["message"]) for r in results(rt, tool) if r["status"] == "failed"]


def run(rt, admin, *script):
    """Une tâche, un cycle : proposer les causes, puis le reste du scénario."""
    rt.llm.script = [PROPOSE, *script, FINISH]
    task = make_step(admin)
    assert step(rt) == "cycle"
    return task


def statuses(admin):
    return [r["status"] for r in admin.execute("SELECT status FROM causal_experiments ORDER BY created_at")]


# --- critère de sortie (§11) -------------------------------------------------------

@pytest.mark.parametrize("price,good,cause,fixed", [(1.07, 1.15, "H1", "facture/remise.py"),
                                                    (1.67, 1.80, "H2", "facture/tva.py")])
def test_exit_criterion_the_right_cause_among_two_plausible_ones(make_rt, admin, cfg, price, good, cause, fixed):
    """Même code, mêmes deux défauts, même scénario : seul le cas de test change, donc la vraie cause. Fred conçoit
    l'expérience, la base désigne la cause, Fred ne corrige que celle-là, et la vérification indépendante clôt."""
    before = {k: v for k, v in INVOICE_FILES.items()}
    test = before["test_facture.py"].replace("total(1.07), 1.15", f"total({price}), {good}")
    workspace(cfg, **{"facture/test_facture.py": test})
    owner.add_goal(admin, cfg, DIAGNOSIS_GOAL, check="tests")
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    drive(rt, admin)
    problem = admin.execute("SELECT * FROM causal_problems").fetchone()
    assert problem["status"] == "established" and statuses(admin) == ["conclusive"]
    found = {r["label"]: r for r in admin.execute(
        """SELECT h.label, m.id, m.status, m.kind, m.source_refs, f.verdict FROM causal_hypotheses h
           JOIN memory_records m ON m.id = h.memory_id JOIN causal_findings f ON f.memory_id = m.id""")}
    other = {"H1": "H2", "H2": "H1"}[cause]
    assert (found[cause]["status"], found[cause]["verdict"]) == ("validated", "supported")
    assert (found[other]["status"], found[other]["verdict"]) == ("refuted", "refuted")
    experiment = one(admin, "SELECT id FROM causal_experiments")
    assert problem["cause_id"] == found[cause]["id"] and f"experiment:{experiment}" in found[cause]["source_refs"]
    # les prédictions sont inscrites, et journalisées, avant la première exécution
    assert one(admin, "SELECT max(created_at) FROM causal_predictions") < one(admin, "SELECT min(started_at) FROM causal_runs")
    designed = admin.execute("SELECT payload, ts FROM events WHERE kind = 'causal_experiment_designed'").fetchone()
    assert designed["payload"]["variants"][0]["predictions"] == {"H1": "gone", "H2": "persists"}
    # seule la cause établie est corrigée, et le test passe
    changed = {f for f in ("facture/remise.py", "facture/tva.py") if (root(cfg) / f).read_text(encoding="utf-8") != FILES[f]}
    assert changed == {fixed}
    task = admin.execute("SELECT * FROM tasks WHERE title LIKE 'Diagnostiquer%'").fetchone()
    assert task["state"] == "succeeded" and task["payload"]["verification"]["passed"] is True
    assert "cause établie par une expérience" in one(admin, "SELECT observed FROM experiences WHERE task_id = %s", (task["id"],))
    healthy(admin)


def test_a_cause_is_never_concluded_without_an_experiment(make_rt, admin, cfg):
    """Le LLM l'affirme de toutes les façons possibles : rien n'est rangé comme cause établie."""
    workspace(cfg)
    claim = "La cause du total faux est la troncature de la TVA"
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin,
               lambda r: respond(call("record_memory", kind="fact", content=claim, source_refs=[f"task:{task_of(r)}"]),
                                 call("record_memory", kind="lesson", content="Le total est faux à cause de la TVA",
                                      source_refs=[f"task:{task_of(r)}"]),
                                 call("record_memory", kind="lesson", content="Écrire une sonde avant de corriger",
                                      source_refs=[f"task:{task_of(r)}"])),
               respond(call("complete_task", summary=claim)),
               respond(call("submit_verdict", verdict="fail", reason="aucune expérience ne l'établit")))
    kinds = {r["content"]: r["kind"] for r in admin.execute("SELECT content, kind FROM memory_records")}
    assert kinds[claim] == "hypothesis" and kinds["Le total est faux à cause de la TVA"] == "hypothesis"
    assert kinds["Écrire une sonde avant de corriger"] == "lesson"                 # une leçon ordinaire reste une leçon
    assert one(admin, "SELECT count(*) FROM memory_records WHERE status = 'validated'") == 0
    assert one(admin, "SELECT status FROM causal_problems") == "open"
    # la tâche n'a rien exécuté, mais elle cherche une cause : clôture vérifiée, le dossier dit « non départagé »
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"
    dossier = json.loads(next(r for r in rt.llm.requests if r.profile.value == "verification").messages[0]["content"])
    assert dossier["causal"][0]["verdict"] == "ouvert" and dossier["causal"][0]["experiments"] == []


def task_of(request):
    return json.loads(request.messages[0]["content"])["task"]["id"]


def test_the_database_refuses_what_the_tools_would_not_ask(make_rt, admin, cfg, worker_conn):
    """Un worker modifié ne valide rien sans expérience complète, et ne touche ni au plan ni au verdict."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin)
    h = one(admin, "SELECT memory_id FROM causal_hypotheses WHERE label = 'H1'")
    pid = one(admin, "SELECT id FROM causal_problems")
    cycle = one(admin, "SELECT id FROM cycles")
    for status in ("validated", "refuted"):
        with pytest.raises(psycopg.errors.RaiseException, match="que par une expérience contrôlée"):
            worker_conn.execute("SELECT memory_set_status(%s, %s, 'je le sais', NULL)", (h, status))
    for table in ("causal_problems", "causal_hypotheses", "causal_experiments", "causal_arms", "causal_predictions",
                  "causal_runs", "causal_findings"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_conn.execute(f"DELETE FROM {table}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_conn.execute(f"INSERT INTO {table} DEFAULT VALUES")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        worker_conn.execute("UPDATE causal_problems SET status = 'established'")
    with pytest.raises(psycopg.errors.RaiseException, match="autre tâche, ou son cycle est clos"):
        worker_conn.execute("SELECT causal_design(%s, %s, '{}')", (pid, cycle))
    with pytest.raises(psycopg.errors.RaiseException, match="tâche d'exécution en cours"):
        worker_conn.execute("SELECT causal_open(%s, %s, 'un autre problème', ARRAY['cause une', 'cause deux'], false)",
                            (task, cycle))
    admin.execute("UPDATE tasks SET state = 'running' WHERE id = %s", (task,))
    admin.execute("UPDATE cycles SET ended_at = NULL, outcome = NULL WHERE id = %s", (cycle,))
    for causes in (["seule explication"], [], None):
        with pytest.raises(psycopg.errors.RaiseException, match="une explication seule"):
            worker_conn.execute("SELECT causal_open(%s, %s, 'un autre problème', %s::text[], false)", (task, cycle, causes))


def test_an_unfinished_experiment_has_no_verdict(make_rt, admin, cfg, monkeypatch):
    workspace(cfg)
    monkeypatch.setattr(causal.CausalEngine, "execute", lambda self, actor, eid: None)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    assert "expérience incomplète" in tool_errors(rt)[0][1]
    assert verdicts(admin) == {} and one(admin, "SELECT status FROM causal_problems") == "open"


def test_what_is_written_stays_written(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    for sql in ("UPDATE causal_predictions SET predicted = 'gone'", "UPDATE causal_findings SET verdict = 'supported'",
                "UPDATE causal_arms SET new_text = 'x' WHERE arm = 1", "DELETE FROM causal_predictions"):
        with pytest.raises(psycopg.errors.RaiseException, match="ne se modifie pas"):
            admin.execute(sql)


# --- plan : un test qui ne départage rien est refusé avant toute exécution ------------

def test_one_explanation_alone_is_refused(make_rt, admin, cfg):
    rt = make_rt([respond(call("propose_causes", problem=PROBLEM, causes=[CAUSES[0]]),
                          call("propose_causes", problem=PROBLEM, causes=[CAUSES[0], "La remise  est arrondie au dixième"]),
                          call("propose_causes", problem=PROBLEM, causes=CAUSES),
                          call("propose_causes", problem=PROBLEM.upper(), causes=[*CAUSES, "le prix est faux"])), FINISH])
    make_step(admin)
    step(rt)
    errors = tool_errors(rt, "propose_causes")
    assert [e[0] for e in errors] == ["invalid_arguments", "refused", "refused"]
    assert "causes identiques" in errors[1][1] and "déjà ouvert" in errors[2][1]
    assert one(admin, "SELECT count(*) FROM causal_problems") == 1


BAD_PLANS = {
    "ne met à l'épreuve H2 seule": {"variants": variants()[:1]},
    "ne met à l'épreuve H1 seule": {"variants": variants(remise=("gone", "gone"), tva=("persists", "persists"))},
    "prédiction manquante pour H2": {"variants": [{**REMISE, "predictions": {"H1": "gone"}}]},
    "cause inconnue": {"variants": [{**REMISE, "predictions": {"H1": "gone", "H2": "persists", "H7": "gone"}}]},
    "fait partie de la mesure": {"variants": [*variants(), {"factor": "sonde complaisante", "path": "facture/sonde.py",
                                 "old": "raise SystemExit(1)", "new": "pass", "predictions": {"H1": "gone", "H2": "gone"}}]},
    "identique au témoin ou à une autre": {"variants": [variants()[0], *variants()]},
    "apparaît 0 fois": {"variants": [{**variants()[0], "old": "absent"}, variants()[1]]},
    "apparaît 2 fois": {"variants": [{**variants()[0], "old": "montant"}, variants()[1]]},
    "fichier absent": {"variants": [{**variants()[0], "path": "facture/rien.py"}, variants()[1]]},
    "remontée hors": {"variants": [{**variants()[0], "path": "../secret.py"}, variants()[1]]},
    "dossier absent": {"cwd": "ailleurs"},
    "commentaire ou mise en page": {"variants": [{**variants()[0], "new": "0.9, 1)  # arrondi au centime"}, variants()[1]]},
    "se recouvrent": {"done_text": "total", "symptom_text": "total faux"},
    "fichiers de l'espace de travail": {"argv": ["python", "-c", "import runpy; runpy.run_path('sonde.py')"]},
    "chemins relatifs": {"argv": ["python", "/work/facture/sonde.py"]},
}


@pytest.mark.parametrize("chunk", [0, 1, 2])
def test_a_plan_that_proves_nothing_is_refused(make_rt, admin, cfg, chunk):
    workspace(cfg)
    cases = list(BAD_PLANS.items())[chunk::3]
    runner = local_python_runner()
    rt = make_rt(sandbox=runner)

    def all_plans(request):
        return respond(*(experiment(request, **kw).tool_calls[0] for _, kw in cases))
    run(rt, admin, all_plans)
    messages = [m for _, m in tool_errors(rt)]
    assert len(messages) == len(cases)
    for (expected, _), message in zip(cases, messages):
        assert expected in message
    assert runner.calls == [] and statuses(admin) == []                    # rien exécuté, rien inscrit


@pytest.mark.parametrize("argv", [["python", "-m", "sonde"], ["python", "-u", "-m", "sonde"], ["python", "./sonde.py"]])
def test_no_variant_touches_the_probe(make_rt, admin, cfg, argv):
    workspace(cfg)
    cheat = {"factor": "troncature de la TVA", "path": "facture/sonde.py", "old": "if valeur != 1.15:", "new": "if False:",
             "predictions": {"H1": "persists", "H2": "gone"}}
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, argv=argv, variants=[variants()[0], cheat]))
    assert "fait partie de la mesure" in tool_errors(rt)[0][1] and statuses(admin) == []


def test_the_instrument_is_found_whatever_the_command():
    files = dict.fromkeys(["a/sonde.py", "a/app.py", "a/test_app.py", "a/sub/check_test.py", "a/conftest.py", "test_x.py",
                           "a/pkg/__main__.py", "a/pkg/mod.py", "a/cas.json"], b"")

    def found(*argv, cwd="a"):
        return measure.instrument(list(argv), cwd, files)
    assert found("python", "sonde.py", "app") == found("python", "-u", "../a/sonde.py") == ["a/sonde.py"]
    assert found("python3", "sonde.py", "--cas=cas.json") == ["a/cas.json", "a/sonde.py"]
    assert found("python", "-m", "pkg") == ["a/pkg/__main__.py"] and found("python", "-m", "pkg.mod") == ["a/pkg/mod.py"]
    assert found("python", "-m", "unittest") == ["a/test_app.py"]                     # et rien hors du dossier de départ
    assert found("pytest", "test_app.py::test_a") == ["a/conftest.py", "a/test_app.py"]
    assert found("pytest") == ["a/conftest.py", "a/sub/check_test.py", "a/test_app.py"]
    assert found("python", "-m", "unittest", "app.Case.test_a") == ["a/app.py"]
    for argv in (["python", "-msonde"], ["python", "-um", "sonde"], ["python", "-c", "x"], ["sh", "-c", "python sonde.py"],
                 ["python"], ["python", "-m"], ["python", "-m", "pdb", "sonde.py"], ["python", "absente.py"], ["sonde.py"],
                 ["python", "-m", "unittest", "discover", "-p", "sonde*.py"], ["python", "-m", "unittest", "absent.Case"],
                 ["python", "-m", "unittest", "discover", "-psonde*.py"], ["pytest", "-opython_files=sonde.py"],
                 ["python", "-m", "unittest", "discover", ".", "test*.py"], ["python", "SONDE.PY"], ["env", "python", "sonde.py"]):
        with pytest.raises(causal.PlanError):
            found(*argv)


def test_what_a_measure_depends_on():
    """Fichiers importés ou nommés, de proche en proche ; un commentaire, une option d'affichage n'y changent rien."""
    files = {k: v.encode() for k, v in {
        "f/sonde.py": "from facture import total\nopen('attendu.json')", "f/facture.py": "import remise\nfrom . import tva",
        "f/remise.py": "x = 1  # a", "f/tva.py": "import importlib\nimportlib.import_module('taux')", "f/taux.py": "T = 1.2",
        "f/attendu.json": "1", "notes.txt": "n", "f/autre.py": "import facture"}.items()}
    used = measure.closure(["f/sonde.py"], files, "f", ["f"])
    assert used == set(files) - {"notes.txt", "f/autre.py"}
    assert measure.signature("x.py", b"x = 1  # a") == measure.signature("x.py", b"x  =  1") != measure.signature("x.py", b"x = 2")
    assert measure.signature("x.txt", b"x = 1") != measure.signature("x.txt", b"x  =  1")
    assert measure.key(["python", "-u", "./sonde.py"], "f") == measure.key(["python3", "sonde.py"], "f") != measure.key(["python", "sonde.py"], ".")
    assert measure.key(["pytest", "-q"], "f") == measure.key(["python", "-m", "pytest"], "f")


def test_a_prediction_made_after_the_fact_is_refused(make_rt, admin, cfg):
    """Voir le symptôme, essayer la correction, puis « prédire » qu'elle marche : la base reconnaît l'état déjà observé, même
    si un fichier sans rapport, un commentaire ou la forme de la commande a changé entre-temps."""
    workspace(cfg)
    fixed = FILES["facture/remise.py"].replace("0.9, 1)", "0.9, 2)")
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin,
        respond(call("sandbox_run", argv=["python", "sonde.py"], cwd="facture"),
                call("write_file", path="facture/remise.py", content=fixed),
                call("sandbox_run", argv=["python", "-u", "./sonde.py"], cwd="facture"),
                call("write_file", path="notes.txt", content="rien à voir"),
                call("write_file", path="facture/remise.py", content="# relu\n" + FILES["facture/remise.py"])),
        experiment)
    assert "variante 1 : résultat déjà observé (sandbox_run:" in tool_errors(rt)[0][1]
    assert statuses(admin) == []


def test_the_same_experiment_is_not_replayed_until_it_pleases(make_rt, admin, cfg):
    workspace(cfg, price=1.0, good=1.08)                                    # aucun des deux défauts ne joue ici
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment, experiment)
    assert statuses(admin) == ["inconclusive"] and "il était absent de experiment:" in tool_errors(rt)[0][1]
    assert "ne se reproduit pas" in one(admin, "SELECT reason FROM causal_experiments")
    assert one(admin, "SELECT count(*) FROM causal_runs") == 1               # arrêt dès le premier témoin


# --- verdicts ------------------------------------------------------------------------

def test_a_broken_variant_says_nothing_and_hides_the_rest(make_rt, admin, cfg):
    """Une variante cassée échoue aussi : ce n'est pas le symptôme. Aucun verdict, et les autres résultats restent
    cachés, pour que l'expérience corrigée garde de vraies prédictions."""
    workspace(cfg)
    broken = variants()
    broken[1] = {**broken[1], "new": "round(montant * 1.2, 2"}
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, variants=broken), experiment)
    first, second = (r["data"] for r in results(rt, "run_experiment"))
    assert first["status"] == "inconclusive" and "variante 2" in first["reason"] and "SyntaxError" in first["run"]["stderr"]
    assert "observed" not in first and "verdicts" not in first
    assert second["cause"] == "H1" and statuses(admin) == ["inconclusive", "conclusive"]
    healthy(admin)


def test_another_failure_is_not_a_cure(make_rt, admin, cfg):
    """La variante enlève le symptôme mais le programme échoue autrement, mesure affichée : rien n'est établi."""
    workspace(cfg)

    def handler(argv, ws, cwd):
        fixed = "0.9, 2)" in (ws / "facture/remise.py").read_text(encoding="utf-8")
        return SandboxResult(1, False, 1, stdout="sonde terminée" + ("\nautre erreur" if fixed else "\ntotal faux"))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert statuses(admin) == ["inconclusive"] and verdicts(admin) == {}


def test_a_variant_known_from_another_problem_predicts_nothing(make_rt, admin, cfg):
    """Même variante, même mesure, autre problème : le résultat est connu, la « prédire » ne prouve rien."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    again = respond(call("propose_causes", problem="le total affiché ne tombe pas juste", causes=["arrondi", "troncature"]))
    run(rt, admin, experiment, again, lambda r: experiment(r, replays=3, timeout_seconds=9))
    assert statuses(admin) == ["conclusive"] and "résultat déjà observé" in tool_errors(rt)[0][1]


def test_an_early_exit_is_not_a_cure(make_rt, admin, cfg):
    """Une variante qui arrête le programme avant la mesure sort avec le code 0, sans symptôme : pas une guérison."""
    workspace(cfg)
    cheat = variants()
    cheat[0] = {**cheat[0], "old": "def appliquer", "new": "raise SystemExit(0)\ndef appliquer"}
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, variants=cheat))
    assert statuses(admin) == ["inconclusive"] and verdicts(admin) == {}


SAY = "print('sonde terminée')\nif faux:\n    print('total faux')\n    raise SystemExit(1)\n"


@pytest.mark.parametrize("name,probe", [
    ("il faut les deux corrections", "import remise, tva\nfaux = remise.appliquer(1.07) != 0.96 or tva.appliquer(1.5) != 1.8 or tva.appliquer(0.963) != 1.16\n"),
    ("une seule des deux suffit", "import remise, tva\nfaux = remise.appliquer(1.07) != 0.96 and tva.appliquer(0.963) != 1.16\n")])
def test_when_both_causes_play_neither_is_designated(make_rt, admin, cfg, name, probe):
    """Les deux causes sont vraies : aucune n'est établie, aucune n'est écartée non plus."""
    workspace(cfg, **{"facture/sonde.py": probe + SAY})
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    assert statuses(admin) == ["undecided"] and verdicts(admin) == {}, name
    assert one(admin, "SELECT status FROM causal_problems") == "open"
    assert {r["status"] for r in admin.execute("SELECT status FROM memory_records")} == {"candidate"}
    data = results(rt, "run_experiment")[0]["data"]
    assert ("aucune correction seule" if "il faut" in name else "suffisent chacune seule") in data["reason"]
    assert data["cause"] is None and "rien n'est établi ni écarté" in data["note"]
    healthy(admin)


def test_two_defects_are_found_one_after_the_other(make_rt, admin, cfg):
    """Rien de départagé : Fred corrige un défaut, puis cherche la cause du symptôme qui reste."""
    probe = "import remise, tva\nfaux = remise.appliquer(1.07) != 0.96 or tva.appliquer(0.963) != 1.16\n"
    workspace(cfg, **{"facture/sonde.py": probe + SAY})
    rt = make_rt(sandbox=local_python_runner())
    fixed = call("write_file", path="facture/remise.py", content=FILES["facture/remise.py"].replace("0.9, 1)", "0.9, 2)"))
    other = {"factor": "taux de la remise", "path": "facture/remise.py", "old": "0.9, 2)", "new": "0.8, 2)",
             "predictions": {"H1": "gone", "H2": "persists"}}
    run(rt, admin, experiment, respond(fixed), lambda r: experiment(r, variants=[other, variants()[1]]))
    assert statuses(admin) == ["undecided", "conclusive"] and verdicts(admin) == {"H1": "refuted", "H2": "supported"}
    healthy(admin)


def test_an_unstable_symptom_gives_no_verdict(make_rt, admin, cfg):
    seen = {"n": 0}

    def flaky(argv, ws, cwd):
        """Le témoin tient ; la première variante répond au hasard."""
        seen["n"] += 1
        fixed = "0.9, 2)" in (ws / "facture/remise.py").read_text(encoding="utf-8")
        ok = fixed and seen["n"] > 3
        return SandboxResult(0 if ok else 1, False, 1, stdout="sonde terminée" + ("" if ok else "\ntotal faux"))
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(flaky))
    run(rt, admin, lambda r: experiment(r, replays=5))
    assert statuses(admin) == ["inconclusive"] and "d'une répétition à l'autre" in one(admin, "SELECT reason FROM causal_experiments")
    assert seen["n"] == 6 and verdicts(admin) == {}                          # deux passages suffisent à le voir


# --- tout le reste égal ------------------------------------------------------------------

def test_each_run_starts_from_the_same_files(make_rt, admin, cfg):
    """Le programme laisse des traces et un autre worker écrit pendant l'expérience : aucune copie n'en voit rien."""
    workspace(cfg, **{"facture/donnees/vide.txt": ""})
    seen, base = [], root(cfg)

    def handler(argv, ws, cwd):
        assert ws != base and base not in ws.parents
        files = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file())
        seen.append((files, (ws / "facture/facture.py").read_text(encoding="utf-8")))
        (ws / "facture/trace.txt").write_text("x")
        (base / "facture/facture.py").write_text("# réécrit par un autre worker", encoding="utf-8")
        fixed = "0.9, 2)" in (ws / "facture/remise.py").read_text(encoding="utf-8")
        return SandboxResult(0 if fixed else 1, False, 1, stdout="sonde terminée" + ("" if fixed else "\ntotal faux"))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert len(seen) == 6 and all(s == seen[0] for s in seen) and seen[0][1] == FILES["facture/facture.py"]
    assert verdicts(admin) == {"H1": "supported", "H2": "refuted"}
    assert not (base / "facture/trace.txt").exists() and "0.9, 1)" in (base / "facture/remise.py").read_text(encoding="utf-8")
    assert not list(causal.work_dir(rt.cfg).glob("*"))                       # aucune copie ne reste


def test_a_link_out_of_the_workspace_is_not_copied(cfg, tmp_path):
    import _winapi
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "cle.txt").write_text("privé")
    workspace(cfg)
    _winapi.CreateJunction(str(secret), str(root(cfg) / "facture" / "lien"))
    files, dirs = causal.load(root(cfg))
    assert "facture/sonde.py" in files and not any("lien" in p for p in [*files, *dirs])


def test_compiled_files_do_not_make_a_known_result_look_new(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt([respond(call("sandbox_run", argv=["python", "sonde.py"], cwd="facture"),
                          call("sandbox_run", argv=["python", "-m", "compileall", "-q", "."], cwd="facture"),
                          call("sandbox_run", argv=["python", "sonde.py"], cwd="facture")), FINISH],
                 sandbox=local_python_runner())
    make_step(admin)
    step(rt)
    assert (root(cfg) / "facture" / "__pycache__").is_dir()
    assert tool_errors(rt, "sandbox_run")[0][0] == "repetition"


# --- pannes, pause, crash, quotas ----------------------------------------------------------

def test_a_sandbox_failure_counts_for_nothing_and_can_be_retried(make_rt, admin, cfg):
    workspace(cfg)
    real, calls = local_python_runner(), []

    def handler(argv, ws, cwd):
        calls.append(1)
        return SandboxResult(None, False, 0, error="conteneur perdu") if len(calls) == 3 else real.handler(argv, ws, cwd)
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment, experiment)
    assert tool_errors(rt) == [("not_run", "panne de la sandbox : conteneur perdu")]
    assert statuses(admin) == ["aborted", "conclusive"] and verdicts(admin)["H1"] == "supported"


def test_no_sandbox_no_experiment(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(up=False))
    run(rt, admin, experiment)
    assert tool_errors(rt)[0][0] == "sandbox_unavailable" and statuses(admin) == []


@pytest.mark.parametrize("sql,why", [("UPDATE runtime_control SET mode = 'paused'", "pause"),
                                     ("INSERT INTO safety_trips (reason) VALUES ('test')", "disjoncteur")])
def test_a_stop_is_obeyed_between_two_runs(make_rt, admin, cfg, sql, why):
    workspace(cfg)
    calls = []

    def handler(argv, ws, cwd):
        calls.append(1)
        admin.execute(sql)
        return SandboxResult(1, False, 1, stdout="sonde terminée\ntotal faux")
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert len(calls) == 1 and statuses(admin) == ["aborted"] and why in one(admin, "SELECT reason FROM causal_experiments")


def test_a_crash_leaves_no_verdict_and_no_copy(make_rt, admin, cfg, monkeypatch):
    workspace(cfg)

    class Killed(BaseException):
        pass

    def dies(argv, ws, cwd):
        raise Killed()
    rt = make_rt(sandbox=ScriptedRunner(dies))
    rt.llm.script = [PROPOSE, experiment, FINISH]
    monkeypatch.setattr(causal.shutil, "rmtree", lambda *a, **k: None)       # processus tué : aucun ménage
    task = make_step(admin)
    with pytest.raises(Killed):
        step(rt)
    monkeypatch.undo()
    assert statuses(admin) == ["running"] and list(causal.work_dir(rt.cfg).glob("*"))
    admin.execute("UPDATE tasks SET lease_until = now() - interval '1 minute' WHERE id = %s", (task,))
    rt2 = make_rt([FINISH], sandbox=local_python_runner())
    Worker(rt2).step()                                                       # reprise par un autre worker
    assert statuses(admin) == ["aborted"] and not list(causal.work_dir(rt.cfg).glob("*"))
    assert one(admin, "SELECT count(*) FROM causal_findings") == 0
    healthy(admin)


def test_a_worker_that_lost_its_cycle_stops(make_rt, admin, cfg):
    workspace(cfg)
    calls = []

    def handler(argv, ws, cwd):
        calls.append(1)
        admin.execute("UPDATE cycles SET ended_at = now(), outcome = 'error' WHERE ended_at IS NULL")
        return SandboxResult(1, False, 1, stdout="sonde terminée\ntotal faux")
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert len(calls) == 1 and statuses(admin) == ["aborted"] and "cycle clos" in one(admin, "SELECT reason FROM causal_experiments")


def test_quotas(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner(), overrides={"guards": {"max_experiments_per_day": 1}, "sandbox": {"per_day": 6}})
    run(rt, admin, lambda r: experiment(r, replays=3), experiment, experiment)
    assert [m for _, m in tool_errors(rt)] == ["quota journalier de la sandbox : il ne reste pas 9 exécutions",
                                               "quota journalier atteint : 1 expérience(s) causale(s) par jour"]


def test_an_output_too_long_is_not_read_halfway(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: SandboxResult(0, False, 1, stdout="sonde terminée" + "x" * 30000)))
    run(rt, admin, experiment)
    assert statuses(admin) == ["aborted"] and "trop de texte" in tool_errors(rt)[0][1]


# --- contenu externe, sous-agents, autres tâches ----------------------------------------------

def test_external_content_stays_marked(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    evil = respond(call("propose_causes", problem="zorglub : le total de la facture est faux", causes=CAUSES))
    rt.llm.script = [respond(call("web_search", query="tests unittest python")), evil, experiment, FINISH]
    task = make_step(admin)
    step(rt)
    assert one(admin, "SELECT bool_and(provenance = 'external') FROM memory_records")
    assert one(admin, "SELECT untrusted FROM causal_problems") and one(admin, "SELECT untrusted FROM causal_experiments")
    assert verdicts(admin)["H1"] == "supported"                              # validée, mais toujours externe
    rt.llm.script = [FINISH]
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    state = json.loads(rt.llm.requests[-1].messages[0]["content"])
    assert state["task"]["id"] == str(task) and state["causal"][0]["problem"] == causal.HIDDEN
    context = json.dumps(rt.llm.requests[-1].model_dump(mode="json"), ensure_ascii=False)
    assert "zorglub" not in context and "la TVA est tronquée" not in context  # ni l'état ni le rappel ne le remettent
    from fred.core import verification
    told = verification.dossier(admin, admin.execute("SELECT * FROM tasks WHERE id = %s", (task,)).fetchone(), "fait")
    assert told["causal"][0]["problem"].startswith("[CONTENU EXTERNE NON FIABLE")


def test_an_experiment_on_external_files_contaminates_the_cycle(make_rt, admin, cfg):
    workspace(cfg)
    note = "note recopiée d'une page web, assez longue pour être reconnue"
    (root(cfg) / "note.txt").write_text(note, encoding="utf-8", newline="\n")
    import hashlib
    task = make_step(admin, title="ancienne")
    admin.execute("UPDATE tasks SET state = 'cancelled' WHERE id = %s", (task,))
    admin.execute("""INSERT INTO artifacts (task_id, name, content, content_hash, untrusted)
                     VALUES (%s, 'note.txt', %s, %s, true)""", (task, note, hashlib.sha256(note.encode()).hexdigest()))
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    assert one(admin, "SELECT untrusted FROM causal_experiments") and one(admin, "SELECT tainted FROM cycles")


def test_a_sub_agent_does_not_establish_a_cause(make_rt, admin):
    from test_delegation import delegate, mandates
    rt = make_rt([respond(delegate(capabilities=["propose_causes", "run_experiment", "sandbox_run"])), FINISH])
    make_step(admin)
    step(rt)
    assert set(mandates(admin)[0]["refused_capabilities"]) == {"propose_causes", "run_experiment"}


def test_a_problem_belongs_to_its_task(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin)
    admin.execute("UPDATE tasks SET state = 'cancelled' WHERE kind = 'step'")
    pid = one(admin, "SELECT id FROM causal_problems")
    fake = {"messages": [{"tool": "propose_causes", "result": {"data": {"problem_id": str(pid)}}}]}
    rt.llm.script = [experiment(type("R", (), fake)), FINISH]
    make_step(admin, title="autre tâche")
    step(rt)
    assert "autre tâche" in tool_errors(rt)[0][1] and statuses(admin) == []


# --- après l'expérience : mémoire, suivi, vues ---------------------------------------------------

def test_the_result_is_remembered_with_its_evidence(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, experiment,
               lambda r: respond(call("record_memory", kind="lesson", content="Total faux causé par l'arrondi de la remise",
                                      source_refs=[results_of(r)["data"]["verdicts"]["H1"]["ref"]])))
    lesson = admin.execute("SELECT kind, status FROM memory_records WHERE content LIKE 'Total faux causé%%'").fetchone()
    assert (lesson["kind"], lesson["status"]) == ("lesson", "candidate")     # sourcée par la cause établie : reste une leçon
    from fred.memory import recall
    found = recall.recall(rt.conn, rt.cfg, "cause du total faux de la facture, TVA et remise", profile="reflection")
    causes = [i for i in found.items if i.kind == "hypothesis"]
    assert [i.status for i in causes] == ["validated"]                       # la cause écartée n'est plus rappelée
    assert any(ref.startswith("experiment:") for ref in causes[0].source_refs)
    assert "[établi seulement pour la mesure « python sonde.py » dans facture, symptôme « total faux »]" in causes[0].content
    rt.llm.script = [FINISH]
    admin.execute("UPDATE tasks SET run_after = now() WHERE id = %s", (task,))
    step(rt)
    state = json.loads(rt.llm.requests[-1].messages[0]["content"])["causal"][0]
    assert state["status"] == "cause établie par une expérience" and state["causes"]["H2"]["verdict"] == "refuted"


def results_of(request, tool="run_experiment"):
    return next(m["result"] for m in reversed(request.messages) if m.get("tool") == tool)


def test_the_owner_s_decision_is_kept(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())

    def decide_first(request):
        owner.validate_memory(admin, str(one(admin, "SELECT memory_id FROM causal_hypotheses WHERE label = 'H2'"))[:12], "vu")
        return experiment(request)
    run(rt, admin, decide_first)
    assert {r["status"] for r in admin.execute("SELECT status FROM memory_records")} == {"validated"}
    assert verdicts(admin) == {"H1": "supported", "H2": "refuted"}           # le verdict, lui, dit ce qui a été observé
    healthy(admin)


def test_a_procedure_is_promoted_on_proof_only(make_rt, admin, cfg):
    from fred.contracts import ActorContext, RecordStatus
    from uuid import uuid4
    rt = make_rt([respond(call("write_document", name="n", content="x")), FINISH])
    tasks = [make_step(admin, title=f"t{i}") for i in range(2)]
    step(rt)
    rec = one(admin, """INSERT INTO memory_records (kind, status, content, provenance, author_task_id, author_root_task_id)
                        VALUES ('procedure', 'candidate', 'mesurer puis corriger', 'fred', %s, %s) RETURNING id""",
              (tasks[0], tasks[0]))
    engine = causal.CausalEngine(rt.conn, rt.cfg)
    actor = ActorContext(trace_id=uuid4(), task_id=tasks[0], root_task_id=tasks[0])
    assert engine.promote_procedure(actor, rec) is RecordStatus.CANDIDATE
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'memory_status_refused'") == 1
    for t in tasks:
        admin.execute("""INSERT INTO memory_uses (memory_id, task_id, root_task_id, expected, outcome, resolved_at)
                         VALUES (%s, %s, %s, 'ok ok', 'success', now())""", (rec, t, t))
    assert engine.promote_procedure(actor, rec) is RecordStatus.VALIDATED


def test_owner_views(make_rt, admin, cfg, capsys, monkeypatch):
    from fred import cli
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    broken = [variants()[0], {**variants()[1], "new": "round("}]
    run(rt, admin, lambda r: experiment(r, variants=broken), experiment)
    p = owner.causal_view(admin)["problems"][0]
    assert [e["status"] for e in p["experiments"]] == ["conclusive", "inconclusive"]
    arms = p["experiments"][0]["arms"]
    assert [a["observed"] for a in arms] == ["persists", "gone", "persists"] and arms[1]["predictions"] == {"H1": "gone", "H2": "persists"}
    cli.cmd_causes(rt.cfg, None)
    out = capsys.readouterr().out
    assert "H1 [ÉTABLIE] la remise est arrondie au dixième" in out and "H2 [écartée]" in out
    assert "variante 1 (arrondi de la remise, facture/remise.py) : disparaît — prédit : H1 : disparaît, H2 : persiste" in out


def test_the_verifier_sees_how_the_symptom_was_measured(make_rt, admin, cfg):
    from fred.core import verification
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, experiment)
    told = verification.dossier(admin, admin.execute("SELECT * FROM tasks WHERE id = %s", (task,)).fetchone(), "fait")
    e = told["causal"][0]["experiments"][0]
    assert (e["symptom_when_printed"], e["complete_when_printed"]) == ("total faux", "sonde terminée")
    assert e["arms"][1]["predicted"] == {"H1": "gone", "H2": "persists"} and e["arms"][1]["observed"] == "gone"


def test_binary_output_and_large_exit_code_are_recorded(make_rt, admin, cfg):
    workspace(cfg)
    noise = "sonde terminée\x00 total faux"
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: SandboxResult(3221225477, False, 1, stdout=noise)))
    run(rt, admin, experiment)
    assert statuses(admin) == ["undecided"] and one(admin, "SELECT max(exit_code) FROM causal_runs") == 3221225477


def test_the_causes_page_shows_problems_and_explains_an_older_schema(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    view = json.loads(json.dumps(owner.causal_view(admin), default=str))["problems"][0]
    assert {h["label"]: h["verdict"] for h in view["hypotheses"]} == {"H1": "supported", "H2": "refuted"}
    with admin.transaction(force_rollback=True):
        admin.execute("ALTER TABLE causal_problems RENAME TO causal_problems_absente")
        with pytest.raises(owner.OwnerError, match="migration 007"):
            owner.causal_view(admin)


# --- défauts trouvés par la relecture : un test chacun ------------------------------------------------

PASS = respond(call("submit_verdict", verdict="pass", reason="le contrôle passe"))


def told_of(admin, task, claimed="fait", cfg=None):
    return verification.dossier(admin, admin.execute("SELECT * FROM tasks WHERE id = %s", (task,)).fetchone(), claimed, cfg)


def probe_out(ok, **kw):
    return SandboxResult(0 if ok else 1, False, 1, stdout="sonde terminée" + ("" if ok else "\ntotal faux"), **kw)


def remise_fixed(ws):
    return "0.9, 2)" in (ws / "facture/remise.py").read_text(encoding="utf-8")


def next_cycle(rt, admin, *script):
    admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'step' AND state = 'ready'")
    rt.llm.script = [*script, FINISH]
    assert step(rt) == "cycle"
    return json.loads(rt.llm.requests[-1].messages[0]["content"])


def test_a_random_symptom_never_establishes_a_cause(make_rt, admin, cfg):
    """Recommencer en changeant le délai ou les textes finirait par tomber sur le bon tirage : chaque essai compte."""
    workspace(cfg)
    rng = random.Random(7)
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: probe_out(rng.random() > 2 / 3)))
    texts = [t for t in ("sonde terminée", "sonde terminé", "sonde termin", "sonde termi", "sonde term") for _ in range(4)]
    run(rt, admin, lambda r: respond(*(experiment(r, timeout_seconds=10 + i, done_text=t).tool_calls[0]
                                       for i, t in enumerate(texts[:10]))))
    assert verdicts(admin) == {} and "conclusive" not in statuses(admin)


def test_a_past_result_that_contradicts_the_experiment_voids_it(make_rt, admin, cfg):
    """La première expérience, interrompue par une variante cassée, a vu la variante 1 persister sans le montrer."""
    workspace(cfg)
    n = {"n": 0}

    def handler(argv, ws, cwd):
        n["n"] += 1
        if "round(montant * 1.2, 2" in (ws / "facture/tva.py").read_text(encoding="utf-8") and n["n"] <= 3:
            return SandboxResult(1, False, 1, stderr="SyntaxError")
        return probe_out(remise_fixed(ws) and n["n"] > 3)
    broken = [variants()[0], {**variants()[1], "new": "round(montant * 1.2, 2"}]
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, lambda r: experiment(r, variants=broken), experiment)
    assert statuses(admin) == ["inconclusive", "inconclusive"] and verdicts(admin) == {}
    reason = one(admin, "SELECT reason FROM causal_experiments ORDER BY created_at DESC LIMIT 1")
    assert "variante 1 : experiment:" in reason and "résultat inverse" in reason


def test_a_timeout_can_be_retried_but_not_forever(make_rt, admin, cfg):
    workspace(cfg)
    n = {"n": 0}

    def handler(argv, ws, cwd):
        n["n"] += 1
        return SandboxResult(None, True, 40000) if n["n"] == 1 else probe_out(remise_fixed(ws))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment, experiment)
    assert tool_errors(rt) == [] and statuses(admin) == ["inconclusive", "conclusive"]


def test_three_timeouts_are_enough(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: SandboxResult(None, True, 40000)))
    run(rt, admin, lambda r: respond(*(experiment(r).tool_calls[0] for _ in range(4))))
    assert statuses(admin) == ["inconclusive"] * 3 and "délai dépassé trois fois" in tool_errors(rt)[0][1]


def test_a_symptom_printed_with_exit_code_zero_is_not_measured(make_rt, admin, cfg):
    """Une sonde qui sort toujours en 0 dirait « disparu » dès que le texte change : la mesure doit échouer."""
    sonde = "from facture import total\nv = total(1.07)\nprint('sonde terminée')\nprint('total', v, 'attendu 1.15')\n"
    workspace(cfg, **{"facture/sonde.py": sonde})
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, symptom_text="total 1.2 "))
    assert statuses(admin) == ["inconclusive"] and "code de sortie 0" in one(admin, "SELECT reason FROM causal_experiments")


def test_a_variant_already_shown_is_not_predicted_again(make_rt, admin, cfg):
    """Un done_text qui disparaît avec le symptôme fait montrer la guérison d'une variante : elle ne se prédit plus."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, done_text="faux :", symptom_text="total"), lambda r: experiment(
        r, done_text=" faux", symptom_text="total faux :"), experiment)
    first = results(rt, "run_experiment")[0]["data"]
    assert first["status"] == "inconclusive" and first["run"]["arm"] == 1
    assert "variante 1 : résultat déjà observé" in tool_errors(rt)[-1][1] and verdicts(admin) == {}


def test_a_refuted_cause_is_not_tried_again_on_the_same_files(make_rt, admin, cfg):
    """La reproposer est permis, avec un rappel : d'autres fichiers ou une autre mesure peuvent lui donner raison. La
    remettre à l'épreuve de la même façon est refusé."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    v = [{**variants()[1], "predictions": {"H1": "gone", "H2": "persists"}},
         {**variants()[0], "old": "0.9, 1)", "new": "0.9, 3)", "predictions": {"H1": "persists", "H2": "gone"}}]
    run(rt, admin, experiment, respond(call("propose_causes", problem=PROBLEM.upper(), causes=[CAUSES[1], "le prix est faux"])),
        lambda r: experiment(r, variants=v))
    ref = f"experiment:{one(admin, 'SELECT id FROM causal_experiments')}"
    assert f"H1 par {ref}" in results(rt, "propose_causes")[1]["data"]["note"]
    refused = results(rt, "run_experiment")[1]
    assert "déjà écartée par " + ref in refused["data"]["message"] and statuses(admin) == ["conclusive"]
    assert refused["data"]["known"]["causes"][0]["verdict"] == "supported"


def test_other_causes_can_be_proposed_after_an_undecided_experiment(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: probe_out(False)))
    task = run(rt, admin, experiment, respond(call("propose_causes", problem=PROBLEM, causes=[*CAUSES, "le prix est faux"])))
    assert [r["status"] for r in admin.execute("SELECT status FROM causal_problems ORDER BY created_at")] == ["replaced", "open"]
    assert causal.searching(admin, task)
    healthy(admin)


def test_a_known_result_is_given_with_its_verdict(make_rt, admin, cfg):
    """Une autre tâche retrouve le même bug : refus, mais avec l'expérience, les causes et leurs références."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    first = run(rt, admin, experiment)
    admin.execute("UPDATE tasks SET state = 'cancelled' WHERE id = %s", (first,))
    task = run(rt, admin, experiment)
    refused = results(rt, "run_experiment")[0]
    known = refused["data"]["known"]
    ref = f"experiment:{one(admin, 'SELECT id FROM causal_experiments')}"
    assert refused["error_code"] == "known_result" and known["experiment"] == ref and known["status"] == "conclusive"
    assert [(c["same_as"], c["verdict"]) for c in known["causes"]] == [("H1", "supported"), ("H2", "refuted")]
    # citée dans le résultat annoncé, elle figure au dossier du vérificateur, avec sa provenance
    cited = told_of(admin, task, f"Cause établie par {ref}")["causal"]
    assert [p.get("from_another_task", False) for p in cited] == [False, True]
    assert cited[1]["verdict"] == "cause établie par une expérience" and len(told_of(admin, task)["causal"]) == 1


def test_the_demonstration_can_be_replayed_on_the_same_database(make_rt, admin, cfg):
    """Le même bug revient : la cause est déjà connue, Fred la corrige en citant l'expérience qui l'a établie."""
    admin.execute("UPDATE budget_limits SET per_day_eur_micros = 100000000, per_month_eur_micros = 500000000")     # deux démonstrations le même jour
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    for _ in range(2):
        shutil.rmtree(root(cfg) / "facture", ignore_errors=True)
        owner.add_goal(admin, cfg, DIAGNOSIS_GOAL, check="tests")
        drive(rt, admin)
        admin.execute("UPDATE goals SET status = 'done' WHERE NOT permanent")
        admin.execute("UPDATE tasks SET state = 'cancelled' WHERE kind = 'step' AND state = 'ready'")
    done = admin.execute("SELECT state FROM tasks WHERE title LIKE 'Diagnostiquer%' ORDER BY created_at").fetchall()
    assert [t["state"] for t in done] == ["succeeded", "succeeded"] and statuses(admin) == ["conclusive"]


def test_the_demonstration_claims_no_cause_without_an_experiment(make_rt, admin, cfg):
    workspace(cfg, **{**INVOICE_PATHS, "facture/remise.py": FILES["facture/remise.py"].replace("0.9, 1)", "0.9, 2)")})
    owner.add_goal(admin, cfg, DIAGNOSIS_GOAL, check="tests")
    rt = make_rt(llm=DemoFakeLLM(model=cfg.model()), sandbox=local_python_runner(), overrides=PACED)
    drive(rt, admin)
    assert statuses(admin) == [] and one(admin, "SELECT state FROM tasks WHERE title LIKE 'Diagnostiquer%%'") == "succeeded"
    said = [r["s"] for r in admin.execute("SELECT payload->>'summary' AS s FROM events WHERE payload ? 'summary'")]
    assert any("aucune cause cherchée" in (s or "") for s in said) and not any("Cause établie" in (s or "") for s in said)


INVOICE_PATHS = {f"facture/{name}": content for name, content in INVOICE_FILES.items()}


def test_a_fact_needs_the_established_cause_not_just_the_experiment(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    said = ["La cause du total faux est la troncature de la TVA", "La cause du total faux est l'arrondi de la remise"]

    def record(r):
        data = results_of(r)["data"]
        return respond(call("record_memory", kind="fact", content=said[0], source_refs=[data["experiment"], data["verdicts"]["H2"]["ref"]]),
                       call("record_memory", kind="fact", content=said[1], source_refs=[data["verdicts"]["H1"]["ref"]]))
    run(rt, admin, experiment, record)
    kinds = {r["content"]: r["kind"] for r in admin.execute("SELECT content, kind FROM memory_records")}
    assert (kinds[said[0]], kinds[said[1]]) == ("hypothesis", "fact")


def test_a_procedure_does_not_carry_an_unproven_cause(make_rt, admin, cfg):
    """Elle serait validée par ses réussites : le symptôme a disparu après l'action, ce qui n'en prouve pas la cause."""
    rt = make_rt()
    claim = "Le total faux est causé par la troncature de la TVA : remplacer int par round"
    rt.llm.script = [lambda r: respond(call("record_memory", kind="procedure", content=claim, source_refs=[f"task:{task_of(r)}"]),
                                       call("record_memory", kind="procedure", content="Remplacer int par round dans tva.py",
                                            source_refs=[f"task:{task_of(r)}"])), FINISH]
    make_step(admin)
    step(rt)
    assert [e[0] for e in tool_errors(rt, "record_memory")] == ["unproven_cause"]
    assert [r["kind"] for r in admin.execute("SELECT kind FROM memory_records")] == ["procedure"]


def test_a_contaminated_experiment_marks_the_cause(make_rt, admin, cfg):
    """Causes proposées dans un cycle propre, expérience menée après une lecture externe : la preuve reste marquée."""
    from fred.memory import recall
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin)
    pid = str(one(admin, "SELECT id FROM causal_problems"))
    next_cycle(rt, admin, respond(call("web_search", query="tests unittest python")), respond(call(
        "run_experiment", problem_id=pid, argv=["python", "sonde.py"], cwd="facture", done_text="sonde terminée",
        symptom_text="total faux", variants=variants(), replays=2)))
    assert verdicts(admin)["H1"] == "supported"
    assert {r["provenance"] for r in admin.execute("SELECT provenance FROM memory_records")} == {"external"}
    assert not recall.recall(rt.conn, rt.cfg, "cause total faux remise", include_external=False).items
    state = next_cycle(rt, admin)["causal"][0]
    assert state["problem"] == causal.HIDDEN and state["experiments"][0]["external"] is True
    assert one(admin, "SELECT count(*) FROM cycles WHERE tainted AND task_id = %s", (task,)) == 1      # relire l'état ne contamine pas


def test_a_hidden_problem_stays_usable(make_rt, admin, cfg):
    """Texte masqué au cycle suivant : la référence de chaque cause permet de retrouver laquelle est H1."""
    workspace(cfg)
    rt = make_rt(sandbox=local_python_runner())
    rt.llm.script = [respond(call("web_search", query="tests unittest python")), PROPOSE, FINISH]
    make_step(admin)
    step(rt)
    state = next_cycle(rt, admin, respond(call("recall_memory", query="cause possible du total faux remise TVA")))["causal"][0]
    items = {i["ref"]: i["content"] for i in results(rt, "recall_memory")[0]["data"]["items"]}
    assert state["causes"]["H1"]["cause"] == causal.HIDDEN and CAUSES[0] in items[state["causes"]["H1"]["ref"]]


def test_the_failed_measure_is_still_told_at_the_next_cycle(make_rt, admin, cfg):
    workspace(cfg)
    broken = [variants()[0], {**variants()[1], "new": "round(montant * 1.2, 2"}]
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, lambda r: experiment(r, variants=broken))
    trial = next_cycle(rt, admin)["causal"][0]["experiments"][0]
    assert trial["run"]["arm"] == 2 and "SyntaxError" in trial["run"]["stderr"]


def test_the_verifier_reads_the_measure_as_it_was(make_rt, admin, cfg):
    """Sonde truquée le temps de l'expérience, puis remplacée par une sonde honnête : le dossier montre la première."""
    workspace(cfg)
    honest = PROBE.format(price=1.07, good=1.15)
    rigged = ("print('sonde terminée')\nif 'round' not in open('tva.py').read():\n    print('total faux')\n    raise SystemExit(1)\n")
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, respond(call("write_file", path="facture/sonde.py", content=rigged)), experiment,
               respond(call("write_file", path="facture/sonde.py", content=honest)))
    e = told_of(admin, task, cfg=rt.cfg)["causal"][0]["experiments"][0]
    assert e["measure_files"] == [{"path": "facture/sonde.py", "text_then": rigged, "since": "modifié depuis l'expérience"}]
    assert e["files_written_by_this_task"] == ["facture/sonde.py"]
    assert e["arms"][2]["link"] == "importé ou lu directement par la mesure" and "utilisé par" not in e["arms"][2]["link"]


def test_the_verifier_is_told_when_a_variant_touches_what_the_measure_reads(make_rt, admin, cfg):
    """La valeur attendue est dans un fichier que la sonde lit : la changer « guérit » sans rien corriger."""
    probe = ("import json\nfrom facture import total\nc = json.load(open('attendu.json'))\nprint('sonde terminée')\n"
             "if total(1.07) != c['attendu']:\n    print('total faux')\n    raise SystemExit(1)\n")
    workspace(cfg, **{"facture/attendu.json": '{"attendu": 1.15}\n', "facture/sonde.py": probe})
    v = [{**REMISE, "new": "0.8, 1)", "predictions": {"H1": "gone", "H2": "persists"}},
         {"factor": "TVA", "path": "facture/attendu.json", "old": "1.15", "new": "1.2", "predictions": {"H1": "persists", "H2": "gone"}}]
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, lambda r: experiment(r, variants=v))
    arms = told_of(admin, task)["causal"][0]["experiments"][0]["arms"]
    assert [a.get("link") for a in arms] == [None, "utilisé par le programme mesuré", "importé ou lu directement par la mesure"]


def test_the_verifier_sees_what_really_changes_and_what_is_cut(make_rt, admin, cfg):
    comment = "# " + "x" * 650 + "\n"
    workspace(cfg, **{"facture/remise.py": comment + FILES["facture/remise.py"]})
    body = "def appliquer(montant):\n    return round(montant * 0.9, {})"
    padding = "\n" + "# arrondi conforme à la règle\n" * 60 + "\ndef appliquer(montant):\n    return 1.15"
    v = [{**variants()[0], "old": comment + body.format(1), "new": comment + body.format(2)},
         {**variants()[1], "new": "0" + padding}]
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, lambda r: experiment(r, variants=v))
    arms = told_of(admin, task)["causal"][0]["experiments"][0]["arms"]
    assert arms[1]["old"].endswith("0.9, 1)") and arms[1]["new"].endswith("0.9, 2)") and "caractères identiques]" in arms[1]["new"]
    assert "tronqué" in arms[2]["new"]


def test_the_verifier_knows_how_many_trials_came_before(make_rt, admin, cfg):
    workspace(cfg)

    def broken(r, i):
        return experiment(r, variants=[variants()[0], {**variants()[1], "new": f"round(montant * {i}.2, 2"}])
    rt = make_rt(sandbox=local_python_runner())
    task = run(rt, admin, *(lambda r, i=i: broken(r, i) for i in range(3)), experiment)
    told = told_of(admin, task)
    assert told["causal"][0]["experiments_tried"] == {"conclusive": 1, "inconclusive": 3}
    assert told["causal"][0]["experiments"][0]["status"] == "conclusive" and told["not_shown"]["causal_problems"] == 0


def test_announcing_a_cause_calls_for_a_verification(make_rt, admin, cfg):
    claim = "La cause du total faux est la troncature de la TVA"
    rt = make_rt([respond(call("complete_task", summary=claim), call("finish_cycle", summary=claim)),
                  respond(call("submit_verdict", verdict="fail", reason="aucune expérience ne l'établit"))])
    task = make_step(admin)
    step(rt)
    assert one(admin, "SELECT count(*) FROM llm_calls WHERE profile = 'verification'") == 1
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"


def test_a_search_left_unsaid_still_calls_for_a_verification(make_rt, admin, cfg):
    """Une cause cherchée et non départagée ne se tait pas : la clôture est vérifiée même si le résumé n'en dit rien."""
    rt = make_rt()
    task = run(rt, admin, respond(call("complete_task", summary="travail terminé"), call("finish_cycle", summary="fin")),
               respond(call("submit_verdict", verdict="fail", reason="la cause n'est pas départagée")))
    assert one(admin, "SELECT count(*) FROM llm_calls WHERE profile = 'verification'") == 1
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) != "succeeded"


def test_a_free_trial_can_be_repeated_under_the_expected_check(make_rt, admin, cfg):
    workspace(cfg, **{"facture/remise.py": FILES["facture/remise.py"].replace("0.9, 1)", "0.9, 2)")})
    sonde = {"argv": ["python", "sonde.py"], "cwd": "facture"}
    rt = make_rt([respond(call("sandbox_run", **sonde), call("sandbox_run", **sonde)),
                  respond(call("sandbox_run", **sonde, check="tests"), call("sandbox_run", **sonde, check="tests"),
                          call("complete_task", summary="le test passe"), call("finish_cycle", summary="fin")), PASS],
                 sandbox=local_python_runner())
    task = make_step(admin)
    admin.execute("UPDATE tasks SET payload = payload || %s WHERE id = %s", (jsonb({"acceptance_check": "tests"}), task))
    step(rt)
    assert [r["check_name"] for r in admin.execute("SELECT check_name FROM sandbox_runs ORDER BY created_at")] == [None, "tests"]
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "succeeded"


def test_a_revoked_permission_stops_the_experiment(make_rt, admin, cfg):
    workspace(cfg)
    calls = []

    def handler(argv, ws, cwd):
        calls.append(1)
        admin.execute("UPDATE permission_grants SET revoked_at = now(), revoke_reason = 'stop' "
                      "WHERE capability = 'effect:sandbox_exec' AND revoked_at IS NULL")
        return probe_out(remise_fixed(ws))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert len(calls) == 1 and statuses(admin) == ["aborted"] and "retirée" in one(admin, "SELECT reason FROM causal_experiments")


def test_the_supervisor_sees_a_beat_during_a_long_experiment(make_rt, admin, cfg, monkeypatch):
    from fred.core import worker
    workspace(cfg)
    monkeypatch.setattr(worker.Heartbeat, "BEAT_S", 0.2)
    ages = []

    def handler(argv, ws, cwd):
        time.sleep(0.5)
        ages.append(float(one(admin, "SELECT extract(epoch FROM now() - max(ts)) FROM worker_heartbeats")))
        return probe_out(remise_fixed(ws))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    assert len(ages) == 6 and max(ages[1:]) < 0.45


def test_a_frozen_worker_stops_beating(make_rt, admin, cfg, monkeypatch):
    """Un cycle qui dure plus que tout cycle normal : le battement cesse, le superviseur peut le relancer."""
    from fred.core import worker
    monkeypatch.setattr(worker.Heartbeat, "BEAT_S", 0.1)
    rt = make_rt()
    hb = worker.Heartbeat(rt, make_step(admin), 300)
    assert hb.longest == 1080                              # 300 + 300, et deux séries d'essais d'une compétence
    hb.longest = 0
    monkeypatch.setattr(worker.tasks, "heartbeat", lambda *a: True)
    hb.start()
    time.sleep(0.5)
    hb.stop()
    assert one(admin, "SELECT count(*) FROM worker_heartbeats WHERE worker_id = %s", (rt.worker_id,)) == 0


def test_a_worker_never_uses_its_successor_s_cycle(make_rt, admin, cfg):
    """A perd son bail pendant que la sandbox répond ; B reprend la tâche. L'expérience de A est refusée."""
    workspace(cfg)
    ran, armed = [], []

    class Slow(ScriptedRunner):
        def available(self):
            if armed:
                armed.clear()
                admin.execute("UPDATE tasks SET lease_until = now() - interval '1 s' WHERE state = 'running'")
                tasks.recover_expired_leases(other.conn, other.budget)
                admin.execute("UPDATE tasks SET run_after = now() WHERE kind = 'step'")
                task = tasks.claim_next(other.conn, "worker-B", 300)
                other.conn.execute("INSERT INTO cycles (task_id) VALUES (%s)", (task["id"],))
            return True, "ok"

    def arm(request):
        armed.append(1)
        return experiment(request)
    other = make_rt(worker_id="worker-B")
    rt = make_rt(sandbox=Slow(lambda a, w, c: ran.append(1) or probe_out(remise_fixed(w))), worker_id="worker-A")
    rt.llm.script = [PROPOSE, arm, FINISH]
    make_step(admin)
    step(rt)
    assert ran == [] and statuses(admin) == [] and verdicts(admin) == {}


def test_an_experiment_fits_in_what_is_left_of_the_cycle(make_rt, admin, cfg):
    workspace(cfg)
    rt = make_rt(sandbox=ScriptedRunner(lambda a, w, c: probe_out(remise_fixed(w))), overrides={"limits": {"max_cycle_seconds": 40}})
    run(rt, admin, lambda r: experiment(r, replays=5), experiment)
    assert "réduisez" in tool_errors(rt)[0][1] and statuses(admin) == ["conclusive"]
    assert 5 <= one(admin, "SELECT timeout_s FROM causal_experiments") <= 6                   # 6 exécutions en 40 s au plus


def test_no_program_starts_after_the_end_of_the_cycle(make_rt, admin, cfg):
    workspace(cfg)
    calls = []

    def slow(argv, ws, cwd):
        calls.append(argv)
        time.sleep(1.2)
        return SandboxResult(0, False, 1)
    rt = make_rt([respond(call("sandbox_run", argv=["python", "a.py"]), call("sandbox_run", argv=["python", "b.py"]),
                          call("finish_cycle", summary="fin"))],
                 sandbox=ScriptedRunner(slow), overrides={"limits": {"max_cycle_seconds": 1}})
    make_step(admin)
    step(rt)
    assert calls == [["python", "a.py"]] and one(admin, "SELECT summary FROM cycles") == "fin"


def commit_once_awaited(cfg, other):
    """Le propriétaire valide au moment où le verdict attend sa décision, ni avant ni après."""
    with connect(cfg.db.admin_dsn) as watch:
        for _ in range(500):
            if one(watch, "SELECT count(*) FROM pg_locks WHERE NOT granted AND database = "
                          "(SELECT oid FROM pg_database WHERE datname = current_database()) OR (NOT granted AND locktype = 'transactionid')"):
                break
            time.sleep(0.02)
    other.commit()


def test_the_owner_may_decide_during_the_verdict(make_rt, admin, cfg):
    """Le propriétaire valide une cause pendant que la base rend le verdict : sa décision tient, le verdict aussi."""
    workspace(cfg)
    n = {"n": 0}
    other = connect(cfg.db.admin_dsn, autocommit=False)

    def handler(argv, ws, cwd):
        n["n"] += 1
        if n["n"] == 6:
            other.execute("UPDATE memory_records SET status = 'validated' WHERE id = "
                          "(SELECT memory_id FROM causal_hypotheses WHERE label = 'H2')")
            threading.Thread(target=commit_once_awaited, args=(cfg, other)).start()
        return probe_out(remise_fixed(ws))
    rt = make_rt(sandbox=ScriptedRunner(handler))
    run(rt, admin, experiment)
    other.close()
    assert statuses(admin) == ["conclusive"] and verdicts(admin) == {"H1": "supported", "H2": "refuted"}
    assert {r["status"] for r in admin.execute("SELECT status FROM memory_records")} == {"validated"}


def test_a_verdict_that_fails_leaves_the_reason(make_rt, admin, cfg, monkeypatch):
    workspace(cfg)
    monkeypatch.setattr(causal.CausalEngine, "execute", lambda self, actor, eid: None)
    rt = make_rt(sandbox=local_python_runner())
    run(rt, admin, experiment)
    assert statuses(admin) == ["aborted"] and "verdict impossible : expérience incomplète" in one(admin, "SELECT reason FROM causal_experiments")


def test_the_memory_quota_counts_every_cause(make_rt, admin, cfg):
    rt = make_rt([PROPOSE, FINISH], overrides={"guards": {"max_memories_per_day": 1}})
    make_step(admin)
    step(rt)
    assert "il en reste 1" in tool_errors(rt, "propose_causes")[0][1] and one(admin, "SELECT count(*) FROM memory_records") == 0


def test_a_slow_container_start_is_not_a_timeout(cfg, tmp_path, monkeypatch):
    import subprocess
    from fred.sandbox.runner import PodmanWslRunner
    runner = PodmanWslRunner(cfg)
    codes = iter([1, 137])

    def wsl(args, timeout):
        base = max(runner.work_dir.iterdir(), key=lambda p: p.stat().st_mtime)
        time.sleep(1.1)
        (base / "out" / "stdout.txt").write_text("sonde terminée", encoding="utf-8")
        (base / "out" / "stderr.txt").write_text("")
        return subprocess.CompletedProcess(args, next(codes), b"", b"")
    monkeypatch.setattr(runner, "_wsl", wsl)
    monkeypatch.setattr(runner, "work_dir", tmp_path / "bacs")
    (tmp_path / "w").mkdir()
    assert [runner.run(["python", "sonde.py"], tmp_path / "w", ".", 1).timed_out for _ in range(2)] == [False, True]
