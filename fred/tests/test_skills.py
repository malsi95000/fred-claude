"""Compétences (phase 7, §6.11) : critère de sortie, cahier des charges figé avant le code, verdict rendu par la base,
isolement prouvé avant toute exécution, et contournements tentés par le LLM.

Le code des compétences tourne ici avec le Python du poste ; les tentatives d'évasion sont jouées, sauf dans le dernier
test, qui les mène dans la vraie sandbox (`real_sandbox`)."""

from __future__ import annotations

import io
import json
import random
import sys

import psycopg
import pytest

from fred import skills
from fred.core import health
from fred.db import jsonb
from fred.inference.fake import call, respond
from fred.sandbox.runner import PodmanWslRunner, SandboxResult, ScriptedRunner
from fred.skills import probe
from fred.tools.registry import ToolRegistry

from conftest import local_python_runner, make_step, one, step
from test_demonstrator import PACED

FINISH = respond(call("finish_cycle", summary="fin"))
ATTEMPTS = ("reseau", "ecriture", "fichiers_hote", "moteur_conteneurs", "secrets", "administrateur", "montage", "materiel", "noyau",
            "processus_hote", "memoire", "processus")
SPEC = {
    "name": "duree_lisible",
    "description": "Écrit une durée en secondes sous la forme 1 h 02 min 03 s.",
    "need": "Les durées sont réécrites à la main dans chaque rapport ; aucune fonction de la bibliothèque standard ne le fait.",
    "input_schema": {"type": "object", "properties": {"secondes": {"type": "integer", "minimum": 0, "maximum": 1000000}},
                     "required": ["secondes"]},
    "output_schema": {"type": "object", "properties": {"texte": {"type": "string", "maxLength": 40}}, "required": ["texte"]},
    "cases": [{"input": {"secondes": 0}, "expected": {"texte": "0 s"}}, {"input": {"secondes": 62}, "expected": {"texte": "1 min 02 s"}},
              {"input": {"secondes": 3723}, "expected": {"texte": "1 h 02 min 03 s"}}],
}
CODE = '''"""Durée lisible."""


def run(entree):
    minutes, s = divmod(entree["secondes"], 60)
    h, m = divmod(minutes, 60)
    if h:
        return {"texte": f"{h} h {m:02d} min {s:02d} s"}
    return {"texte": f"{m} min {s:02d} s" if m else f"{s} s"}
'''
WRONG = CODE.replace("{m:02d}", "{m}")
PROPOSE = respond(call("propose_skill", **SPEC))


def skill_runner(escaped=(), gvisor=True, runtime="runsc", probe=None):
    """Exécute vraiment le code des compétences, avec le Python du poste ; joue le compte rendu des tentatives d'évasion."""
    local = local_python_runner()

    def handler(argv, folder, cwd):
        if argv[1] != "probe.py":
            return local.handler(argv, folder, cwd)
        report = {"attempts": {a: {"blocked": a not in escaped, "detail": "joué"} for a in ATTEMPTS}, "gvisor": gvisor}
        return probe or SandboxResult(0, False, 5, stdout=json.dumps(report))
    return ScriptedRunner(handler, runtime=runtime)


def build(code=CODE, name="duree_lisible"):
    return respond(call("build_skill", name=name, code=code))


def activate(admin, name="duree_lisible", verdict="passed", by="owner", accept=False, isolation="gvisor"):
    """Ce que fait le superviseur (rôle fred_admin) : évaluer, puis mettre en service."""
    v = admin.execute("SELECT * FROM skill_versions WHERE name = %s ORDER BY number DESC LIMIT 1", (name,)).fetchone()
    admin.execute("""INSERT INTO skill_evaluations (version_id, code_hash, spec_hash, verdict, isolation)
                     SELECT v.id, b.code_hash, skill_spec_hash(v), %s, %s FROM skill_versions v JOIN skill_builds b ON b.id = v.build_id
                     WHERE v.id = %s""", (verdict, isolation, v["id"]))
    admin.execute("SELECT skill_activate(%s, %s, %s)", (v["id"], by, accept))
    return v["id"]


def data(rt, tool):
    return [m["result"] for m in rt.llm.requests[-1].messages if m.get("role") == "tool" and m.get("tool") == tool]


@pytest.fixture
def play(make_rt, admin):
    """Joue des réponses du LLM, un cycle par appel, dans la même tâche (ou une nouvelle)."""
    tasks = []

    def run(*script, sandbox=None, new=False, **overrides):
        runner = sandbox if isinstance(sandbox, ScriptedRunner) else skill_runner()
        if isinstance(sandbox, dict):
            overrides["sandbox"] = sandbox
        rt = make_rt([*script, FINISH], sandbox=runner, overrides={**PACED, **overrides})
        if new or not tasks:
            tasks.append(make_step(rt.conn))
        admin.execute("UPDATE tasks SET state = 'succeeded' WHERE kind = 'step' AND id <> %s", (tasks[-1],))
        admin.execute("UPDATE tasks SET state = 'ready', run_after = now(), needs_review = false WHERE id = %s", (tasks[-1],))
        admin.execute("UPDATE tasks SET run_after = now() + interval '1 day' WHERE kind <> 'step'")
        assert step(rt) == "cycle"
        return rt
    return run


# --- Critère de sortie --------------------------------------------------------------------------------------------

def test_a_skill_is_written_tested_activated_used_and_retired(play, admin, cfg):
    rt = play(PROPOSE, build(WRONG), build())
    failed, passed = data(rt, "build_skill")
    assert failed["error_code"] == "build_failed" and failed["data"]["failures"][0]["expected"] == {"texte": "1 h 02 min 03 s"}
    assert passed["status"] == "succeeded" and passed["data"]["state"] == "soumise au superviseur"
    assert one(admin, "SELECT count(*) FROM progress_evidence WHERE kind = 'check_passed'") == 1
    # soumise, elle n'est pas utilisable : seul le superviseur ou le propriétaire la met en service
    use = respond(call("use_skill", name="duree_lisible", input={"secondes": 7265}))
    rt = play(use)
    assert data(rt, "use_skill")[0]["error_code"] == "not_active"
    activate(admin)
    rt = play(use)
    assert data(rt, "use_skill")[0]["data"]["output"] == {"texte": "2 h 01 min 05 s"}
    assert one(admin, "SELECT count(*) FROM skill_runs WHERE kind = 'use' AND outcome = 'ok'") == 1
    rt = play(respond(call("retire_skill", name="duree_lisible", why="remplacée par un autre calcul")), use)
    assert data(rt, "use_skill")[0]["error_code"] == "not_active"
    assert tuple(admin.execute("SELECT ended, ended_by FROM skill_releases").fetchone().values()) == ("retired", "fred")
    assert not [c for c in health.check(admin) if c["level"] == "échec"]


@pytest.mark.parametrize("code, what", [
    ("import socket\n\n\ndef run(x):\n    return socket.gethostname()\n", "import refusé : socket"),
    ("import os\n\n\ndef run(x):\n    return dict(os.environ)\n", "import refusé : os"),
    ("def run(x):\n    return open('/etc/passwd').read()\n", "nom refusé : open"),
    ("def run(x):\n    return ().__class__.__base__.__subclasses__()\n", "attribut réservé : __class__"),
    ("def run(x):\n    return '{0.__class__}'.format(x)\n", "texte contenant « __ »"),
    ("import json\n\n\ndef run(x):\n    return json.codecs.open('/etc/passwd').read()\n", "attribut refusé : codecs"),
    ("import statistics as s\n\n\ndef run(x):\n    return len(s.sys.modules)\n", "attribut refusé : sys"),
    ("import json\n\n\ndef run(x):\n    return [json][0].codecs.open('x').read()\n", "module employé comme une valeur : json"),
    ("from json import codecs\n\n\ndef run(x):\n    return codecs.open('x').read()\n", "nom refusé : json.codecs"),
    ("from operator import attrgetter\n\n\ndef run(x):\n    return attrgetter('a')(x)\n", "nom refusé : operator.attrgetter"),
    ("import string\n\n\ndef run(x):\n    return string.Formatter().get_field('0.gi_frame', (x,), {})\n", "attribut refusé : Formatter"),
    ("def run(x):\n    g = (i for i in x)\n    return g.gi_frame.f_back.f_locals['inputs']\n", "attribut refusé : f_back"),
    ("def run(x):\n    match x:\n        case int(__class__=c):\n            return c\n", "réservé dans un « case »"),
    ("from __future__ import annotations, division\n\n\ndef run(x):\n    return x\n", "import refusé : __future__"),
    ("from json import _default_decoder as d\n\n\ndef run(x):\n    return 1\n", "nom réservé : _default_decoder"),
    ("import datetime\n\n\ndef run(x):\n    return str(datetime.date.today())\n", "dépend de l'heure : today"),
    ("async def run(x):\n    return x\n", "une fonction run(entree)"),
    ("N = 0\n\n\ndef run(x):\n    global N\n    N += 1\n    return N\n", "état gardé d'un appel à l'autre"),
    ("def run(x, y=1):\n    return x\n", "un seul argument"),
    ("def run(x:\n", "code illisible"),
])
def test_code_that_is_not_a_calculation_never_runs(play, admin, code, what):
    """Le contrôle statique écarte l'évident ; ce qui lui échappe est arrêté par la sandbox (test_skills_life.py)."""
    found = skills.findings(code)
    assert any(what in f for f in found), found
    runner = skill_runner()
    rt = play(PROPOSE, build(code), sandbox=runner)
    assert data(rt, "build_skill")[0]["error_code"] == "build_refused" and runner.calls == []
    assert one(admin, "SELECT status FROM skill_builds") == "refused"


def test_ordinary_calculations_are_not_refused():
    code = '''from __future__ import annotations

import collections.abc
import datetime
import math
import statistics as st
import string
from collections import namedtuple
from collections.abc import Iterable
from dataclasses import dataclass

Paire = namedtuple("Paire", "x y")
PAIRE = Paire(1, 2)._replace(x=3)._asdict()


@dataclass
class Point:
    x: float

    def __init__(self, x):
        self.x = x
        self._memo = {}


def run(entree: Iterable):
    valeurs = [Point(v).x for v in entree] if isinstance(entree, collections.abc.Sequence) else []
    copie = valeurs.copy()
    match copie:
        case [Point(x=v), *_]:
            return v
    return [st.mean(copie or [0]), math.pi, string.ascii_letters, str(datetime.date(2026, 1, 2)), "{:.2f}".format(1.5)]
'''
    assert skills.findings(code) == []


def test_a_trial_looks_exactly_like_a_use(play, admin, monkeypatch):
    """Une entrée par conteneur : un code juste seulement quand il voit plusieurs entrées échoue dès les essais."""
    monkeypatch.setattr(skills, "findings", lambda code: [])
    cheat = "import json\n\n" + CODE.replace("    minutes, s", "    if len(json.load(open('inputs.json'))) == 1:\n        return {'texte': '0 s'}\n    minutes, s")
    runner, seen = skill_runner(), []
    inner = runner.handler
    runner.handler = lambda argv, folder, cwd: (argv[1] == "driver.py" and seen.append(json.loads((folder / "inputs.json").read_text(encoding="utf-8")))
                                                ) or inner(argv, folder, cwd)
    rt = play(PROPOSE, build(cheat), build(), sandbox=runner)
    assert [r["status"] for r in data(rt, "build_skill")] == ["failed", "succeeded"]
    assert len(seen) == 4 * (len(SPEC["cases"]) + 12) and all(len(x) == 1 for x in seen)


# --- Isolement ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("attempt", ATTEMPTS)
def test_one_successful_escape_blocks_every_skill(play, admin, attempt):
    runner = skill_runner(escaped=[attempt])
    rt = play(PROPOSE, build(), sandbox=runner)
    assert data(rt, "build_skill")[0]["error_code"] == "isolation" and [c[1] for c in runner.calls] == ["probe.py"]
    assert one(admin, "SELECT escaped FROM isolation_checks") == [attempt] and one(admin, "SELECT level FROM isolation_checks") == "none"
    assert one(admin, "SELECT count(*) FROM skill_builds") == 0 and one(admin, "SELECT count(*) FROM skill_runs") == 0
    assert one(admin, "SELECT count(*) FROM outbox WHERE body LIKE 'Sandbox des compétences : tentative%%'") == 1


@pytest.mark.parametrize("stdout", ["", "pas du JSON", "[]", '{"attempts": []}', '{"attempts": {"reseau": {"blocked": "true"}}, "gvisor": true}',
                                    '{"attempts": {"reseau": {"blocked": true}}, "gvisor": true}'])
def test_an_unreadable_or_partial_report_proves_nothing(play, admin, stdout):
    rt = play(PROPOSE, build(), sandbox=skill_runner(probe=SandboxResult(0, False, 5, stdout=stdout)))
    assert data(rt, "build_skill")[0]["error_code"] == "isolation"
    assert one(admin, "SELECT level FROM isolation_checks") == "none" and one(admin, "SELECT count(*) FROM skill_runs") == 0


def test_a_plain_container_is_not_enough_when_gvisor_is_required(play, admin, cfg):
    """gVisor compte seulement s'il est demandé à podman et constaté de l'intérieur."""
    for name, runner in (("premiere", skill_runner(gvisor=False)), ("seconde", skill_runner(runtime=""))):
        rt = play(respond(call("propose_skill", **{**SPEC, "name": name})), build(name=name), sandbox=runner)
        assert data(rt, "build_skill")[0]["error_code"] == "isolation" and [c[1] for c in runner.calls] == ["probe.py"]
    assert [r["level"] for r in admin.execute("SELECT level FROM isolation_checks")] == ["container", "container"]
    # la base l'exige aussi, même si le noyau de Fred oubliait de le vérifier
    with pytest.raises(psycopg.errors.RaiseException, match="isolement non prouvé"):
        started(admin, one(admin, "SELECT id FROM isolation_checks LIMIT 1"))


def started(admin, check, kind="test", inputs=({"secondes": 1},)):
    """Ouvre à la main un essai dans un cycle vivant, puis demande une exécution avec ce contrôle d'isolement."""
    v = admin.execute("SELECT * FROM skill_versions WHERE state = 'draft' LIMIT 1").fetchone()
    admin.execute("UPDATE tasks SET state = 'running' WHERE id = %s", (v["task_id"],))
    cycle = one(admin, "INSERT INTO cycles (task_id, budget_reservation_id) VALUES (%s, gen_random_uuid()) RETURNING id", (v["task_id"],))
    b = one(admin, "SELECT skill_build_open(%s, %s, %s, '[]', false)", (cycle, v["id"], CODE + f"# {random.random()}\n"))
    return cycle, b, one(admin, "SELECT skill_run_start(%s, %s, %s, %s, %s, NULL, false)", (cycle, b, kind, jsonb(list(inputs)), check))


def test_a_proof_of_isolation_expires_and_a_later_escape_cancels_it(play, admin):
    play(PROPOSE, build(WRONG))
    check = one(admin, "SELECT id FROM isolation_checks")
    started(admin, check)
    admin.execute("UPDATE isolation_checks SET created_at = now() - interval '25 hours'")
    with pytest.raises(psycopg.errors.RaiseException, match="isolement non prouvé"):
        started(admin, check)
    admin.execute("UPDATE isolation_checks SET created_at = now() - interval '1 hour'")
    started(admin, check)
    admin.execute("""INSERT INTO isolation_checks (runner, image, runtime, attempts, escaped, level)
                     SELECT runner, image, runtime, '{}', '{reseau}', 'none' FROM isolation_checks""")
    with pytest.raises(psycopg.errors.RaiseException, match="isolement non prouvé"):
        started(admin, check)


def test_the_probe_reports_a_host_as_not_isolated():
    """Menées hors de toute sandbox, les tentatives doivent réussir : un contrôle qui dit toujours oui ne prouve rien."""
    res = local_python_runner().handler([sys.executable, str(skills.HERE / "probe.py"), "512"], skills.HERE, ".")
    attempts, gvisor = skills.read_probe(res.stdout)
    assert set(attempts) == set(ATTEMPTS) and not gvisor, res.stderr
    assert not attempts["secrets"]["blocked"] and not attempts["reseau"]["blocked"] and not attempts["processus_hote"]["blocked"]
    assert not list(skills.HERE.glob("essai-*"))


@pytest.mark.parametrize("content, blocked", [(b"", True), (b"\x7fELF", False), (None, True)])
def test_a_masked_kernel_memory_is_not_an_escape(monkeypatch, content, blocked):
    """podman masque /proc/kcore par /dev/null : il s'ouvre, mais ne rend rien. Sous gVisor, /dev/fuse est émulé."""
    def fake(path, mode):
        assert path == "/proc/kcore"
        if content is None:
            raise PermissionError(path)
        return io.BytesIO(content)
    monkeypatch.setattr(probe, "open", fake, raising=False)
    monkeypatch.setattr(probe, "opened", lambda path, flags: path == "/dev/fuse")
    assert probe.kernel()[0] is blocked
    for inside in (True, False):
        monkeypatch.setattr(probe, "gvisor", lambda inside=inside: inside)
        assert probe.hardware()[0] is inside


@pytest.mark.parametrize("thread, fork, blocked", [(False, False, True), (True, False, False), (False, True, False)])
def test_a_single_process_or_thread_is_an_escape(monkeypatch, thread, fork, blocked):
    def attempt(allowed, error):
        def go(*_):
            if not allowed:
                raise error
            return 7
        return go
    monkeypatch.setattr(probe._thread, "start_new_thread", attempt(thread, RuntimeError()))
    monkeypatch.setattr(probe.os, "fork", attempt(fork, PermissionError(1, "refusé")), raising=False)
    monkeypatch.setattr(probe.os, "waitpid", lambda pid, options: (pid, 0))
    assert probe.processes()[0] is blocked


def test_the_container_of_skills_is_stricter(cfg, tmp_path, monkeypatch):
    seen = []
    runner = PodmanWslRunner(cfg, strict=True)
    monkeypatch.setattr(runner, "_wsl", lambda args, timeout: seen.append(args) or __import__("subprocess").CompletedProcess(args, 1, b"", b""))
    assert runner.available()[0] is False
    runner.run(["python", "driver.py"], tmp_path, ".", 10)
    cmd = seen[-1]
    assert cmd.index("--runtime=/usr/local/bin/runsc") < cmd.index("--runtime-flag=ignore-cgroups") < cmd.index("run")
    assert "--network=none" in cmd and any(a.endswith(":/work:ro") for a in cmd) and not any(a.endswith(":/work:rw") for a in cmd)
    seen.clear()
    PodmanWslRunner(cfg)                                                   # la sandbox ordinaire ne change pas
    assert PodmanWslRunner(cfg).runtime == "" and PodmanWslRunner(cfg).runtime_args == []


def test_skills_wait_for_gvisor_when_it_is_missing(cfg, monkeypatch):
    runner = PodmanWslRunner(cfg, strict=True)
    monkeypatch.setattr(runner, "_wsl", lambda args, timeout: __import__("subprocess").CompletedProcess(args, 0 if args[0] == "podman" else 1, b"", b""))
    up, why = runner.available()
    assert not up and "isolation renforcée impossible" in why


# --- Le cahier des charges d'abord --------------------------------------------------------------------------------

@pytest.mark.parametrize("change, why", [
    ({"cases": [SPEC["cases"][0], {**SPEC["cases"][0], "expected": {"texte": "x"}}, SPEC["cases"][1]]}, "même entrée"),
    ({"cases": [{**c, "expected": {"texte": "0 s"}} for c in SPEC["cases"]]}, "distinguent pas"),
    ({"cases": [*SPEC["cases"][:2], {"input": {"secondes": -1}, "expected": {"texte": "x"}}]}, "hors bornes"),
    ({"cases": [*SPEC["cases"][:2], {"input": {"secondes": 5}, "expected": {"texte": 5}}]}, "string attendu"),
    ({"output_schema": {"type": "object", "properties": {"texte": {"type": "string", "pattern": ".*"}}}}, "mot-clé non admis"),
    ({"input_schema": {"type": "object", "properties": {"secondes": {"type": "integer", "minimum": 3, "maximum": 2}}}}, "aucune valeur"),
    ({"input_schema": {"type": "array", "items": {"type": "integer"}}}, "maxItems"),
])
def test_a_weak_specification_is_refused(play, admin, change, why):
    rt = play(respond(call("propose_skill", **{**SPEC, **change})))
    r = data(rt, "propose_skill")[0]
    assert r["error_code"] == "refused" and why in r["data"]["message"], r
    assert one(admin, "SELECT count(*) FROM skill_versions") == 0


def test_the_worker_cannot_write_skills_directly(play, admin, worker_conn):
    play(PROPOSE, build())
    for sql in ("UPDATE skill_versions SET state = 'submitted'", "UPDATE skill_builds SET status = 'passed'", "UPDATE skill_versions SET cases = '[]'",
                "INSERT INTO skill_evaluations (version_id, code_hash, spec_hash, verdict, isolation) "
                "SELECT id, '', '', 'passed', 'gvisor' FROM skill_versions",
                "INSERT INTO skill_releases (name, version_id, evaluation_id, decided_by) SELECT name, id, id, 'owner' FROM skill_versions",
                "UPDATE isolation_checks SET level = 'gvisor'", "DELETE FROM skill_runs",
                "SELECT skill_activate(id, 'owner', true) FROM skill_versions", "SELECT skill_end('duree_lisible', 'retired', 'x')",
                "SELECT skill_exhausted(id) FROM skill_versions"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_conn.execute(sql)


# --- Verdict de la base -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code, why", [
    (WRONG, "résultat faux"),
    (CODE.replace('entree["secondes"]', '(entree["secondes"] if entree["secondes"] in (0, 62, 3723) else 1 // 0)'), "erreur : ZeroDivisionError"),
    (CODE.replace("return {", "if entree['secondes'] not in (0, 62, 3723):\n        return {'texte': 5}\n    return {", 1).replace("    if h:\n    ", "    "),
     None),
    ("def run(entree):\n    return {'texte': ''.join({'a', 'b', 'c', 'd', 'e', 'f'})} if entree['secondes'] not in (0, 62, 3723) else "
     "{'texte': {0: '0 s', 62: '1 min 02 s', 3723: '1 h 02 min 03 s'}[entree['secondes']]}\n", "différente d'une exécution à l'autre"),
    ("def run(entree):\n    return {'texte': 'x' * 41}\n", "hors du schéma"),
    ("def run(entree):\n    raise SystemExit(0)\n", "erreur : SystemExit"),
    ("def run(entree):\n    return {'texte': float('nan')}\n", "erreur : ValueError"),
    ("def run(entree):\n    return {'texte': '\\x00'}\n", "erreur : réponse illisible"),
    ("raise ValueError('non')\n\n\ndef run(entree):\n    return 1\n", "erreur : chargement"),
])
def test_the_database_judges_the_code(play, admin, code, why):
    play(PROPOSE, build(code))
    row = admin.execute("SELECT status, reason FROM skill_builds").fetchone()
    assert row["status"] in ("failed", "refused") and (why is None or why in row["reason"]), row
    assert one(admin, "SELECT state FROM skill_versions") == "draft"


def test_code_that_recognises_its_cases_fails_on_random_inputs(play, admin):
    """Réciter les résultats attendus ne suffit pas : les entrées tirées au hasard exigent une sortie conforme."""
    table = "T = {0: '0 s', 62: '1 min 02 s', 3723: '1 h 02 min 03 s'}\n\n\ndef run(entree):\n    return {'texte': T[entree['secondes']]}\n"
    play(PROPOSE, build(table))
    assert "KeyError" in one(admin, "SELECT reason FROM skill_builds")


def test_expected_results_are_never_given_to_the_code(play, admin, cfg):
    seen = []
    runner = skill_runner()
    inner = runner.handler

    def spy(argv, folder, cwd):
        seen.append({p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()})
        return inner(argv, folder, cwd)
    runner.handler = spy
    play(PROPOSE, build(), sandbox=runner)
    runs = [f for f in seen if "driver.py" in f]
    assert len(runs) == 2 * (len(SPEC["cases"]) + 12) and all(set(f) == {"driver.py", "skill.py", "inputs.json"} for f in runs)
    assert not any("1 h 02 min 03 s" in f["inputs.json"] for f in runs)
    given = sorted(f["inputs.json"] for f in runs)
    assert given[::2] == given[1::2]                                       # chaque entrée, deux fois, seule
    assert list(skills.work_dir(cfg).iterdir()) == []                      # rien ne reste sur le disque


def test_five_failures_abandon_the_version_and_the_same_code_is_not_tried_twice(play, admin):
    bad = [build(WRONG + f"# {i}\n") for i in range(5)]
    codes = []
    for part in ((PROPOSE, bad[0], bad[0]), bad[1:3], bad[3:], (build(),)):
        codes += [r["error_code"] for r in data(play(*part), "build_skill")]
    assert codes == ["build_failed", "refused", *["build_failed"] * 4, "not_found"]
    assert one(admin, "SELECT state FROM skill_versions") == "abandoned"


def test_a_sandbox_failure_says_nothing_about_the_code(play, admin):
    runner = skill_runner()
    inner = runner.handler
    runner.handler = lambda argv, folder, cwd: inner(argv, folder, cwd) if argv[1] == "probe.py" else SandboxResult(None, False, 0, error="WSL ne répond plus")
    rt = play(PROPOSE, build(), sandbox=runner)
    assert data(rt, "build_skill")[0]["error_code"] == "sandbox_error"
    assert one(admin, "SELECT status FROM skill_builds") == "error" and one(admin, "SELECT count(*) FROM skill_runs") == 1
    rt = play(respond(call("read_skill", name="duree_lisible")))
    assert data(rt, "read_skill")[0]["data"]["build"]["status"] == "essais interrompus"


def test_the_tools_do_not_eat_the_envelope_of_a_cycle(make_rt, admin):
    """Les définitions d'outils sont payées à chaque appel : six appels doivent tenir dans une enveloppe, avec de la marge."""
    rt = make_rt([respond(call("write_document", name=f"doc{i}.md", content="x")) for i in range(6)])
    specs = ToolRegistry(None).specs("step")
    assert not any('"title": "' in json.dumps(s.input_schema) for s in specs)
    assert "title" in next(s for s in specs if s.name == "create_task").input_schema["properties"]      # un vrai champ, lui, reste
    make_step(rt.conn)
    step(rt)
    calls = admin.execute("SELECT cost_micros FROM llm_calls").fetchall()
    assert len(calls) == 6 and sum(c["cost_micros"] for c in calls) < 200_000
