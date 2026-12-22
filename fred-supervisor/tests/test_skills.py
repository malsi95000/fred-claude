"""Compétences de Fred vues du superviseur (phase 7) : il rejuge avec ses propres programmes, et lui seul met en service."""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

from fred_supervisor import autodeploy, cli, registry, skills
from fred_supervisor.db import connect, jsonb

from conftest import one

CODE = "def run(entree):\n    return {'double': entree['n'] * 2}\n"
SPEC = {"input": {"type": "object", "properties": {"n": {"type": "integer", "minimum": -1000, "maximum": 1000}}, "required": ["n"]},
        "output": {"type": "object", "properties": {"double": {"type": "integer"}}, "required": ["double"]},
        "cases": [{"input": {"n": n}, "expected": {"double": 2 * n}} for n in (0, 3, -4)]}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    """Un programme par entrée : moins d'entrées tirées au hasard, et plus de programmes à la fois."""
    monkeypatch.setattr(skills, "RANDOM_INPUTS", 6)
    monkeypatch.setattr(skills, "PARALLEL", 6)


class LocalRunner:
    """Exécute les programmes du superviseur avec le Python du poste ; joue le compte rendu des tentatives d'évasion."""
    image, runtime = "test", "runsc"

    def __init__(self, escaped=(), gvisor=True, up=True, down=None):
        self.escaped, self.gvisor, self.up, self.down, self.calls = escaped, gvisor, up, down, []

    def available(self):
        return self.up, "ok" if self.up else "conteneur absent (test)"

    def run(self, argv, folder, out):
        self.calls.append((argv[0], sorted(p.name for p in folder.iterdir())))
        assert argv[0] == "probe.py" or len(json.loads((folder / "inputs.json").read_text(encoding="utf-8"))) == 1      # comme à l'usage
        if argv[0] == "probe.py":
            return {"error": None, "stdout": json.dumps({"gvisor": self.gvisor, "attempts": {
                a: {"blocked": a not in self.escaped} for a in skills.ATTEMPTS}})}
        if self.down:
            return {"error": self.down, "stdout": ""}
        p = subprocess.run([sys.executable, *argv], cwd=folder, capture_output=True, text=True, timeout=30)
        return {"error": None, "stdout": p.stdout}


def submit(conn, code=CODE, name="doubler", number=1, untrusted=False, spec=SPEC, state="submitted", code_hash=None, reads=False):
    """Ce que Fred laisse dans la base après des essais réussis."""
    task = one(conn, "INSERT INTO tasks (kind, title, profile, state) VALUES ('step', 'compétence', 'development', 'succeeded') RETURNING id")
    cycle = one(conn, "INSERT INTO cycles (task_id, budget_reservation_id, ended_at, outcome) VALUES (%s, gen_random_uuid(), now(), 'progress') RETURNING id", (task,))
    if reads:
        conn.execute("INSERT INTO web_reads (task_id, cycle_id, kind, target, status) VALUES (%s, %s, 'search', 'x', 'ok')", (task, cycle))
    v = one(conn, """INSERT INTO skill_versions (name, number, task_id, cycle_id, description, need, input_schema, output_schema, cases, untrusted)
                     VALUES (%s, %s, %s, %s, 'Double un nombre entier.', 'Besoin de test du superviseur.', %s, %s, %s, %s) RETURNING id""",
            (name, number, task, cycle, jsonb(spec["input"]), jsonb(spec["output"]), jsonb(spec["cases"]), untrusted))
    b = one(conn, """INSERT INTO skill_builds (version_id, number, cycle_id, code, code_hash, status, finished_at)
                     VALUES (%s, 1, %s, %s, %s, 'passed', now()) RETURNING id""",
            (v, cycle, code, code_hash or hashlib.sha256(code.encode()).hexdigest()))
    conn.execute("UPDATE skill_versions SET state = %s, build_id = %s WHERE id = %s", (state, b, v))
    return str(v)


def test_a_correct_skill_is_judged_again_then_activated_by_the_owner(conn, s):
    v = submit(conn)
    runner = LocalRunner()
    r = skills.judge(conn, s, v, runner)
    assert r["verdict"] == "passed" and r["isolation"] == "gvisor" and r["evidence"]["random_inputs"] == skills.RANDOM_INPUTS
    assert [c[0] for c in runner.calls] == ["probe.py"] + ["driver.py"] * 2 * (3 + skills.RANDOM_INPUTS)
    assert runner.calls[1][1] == ["driver.py", "inputs.json", "seal.py", "skill.py", "start.py"]
    skills.activate(conn, "doubler v1")
    assert one(conn, "SELECT name FROM skills_active") == "doubler"
    kinds = [x["kind"] for x in conn.execute("SELECT kind FROM supervisor.registry ORDER BY seq")]
    assert kinds[-2:] == ["skill_evaluated", "skill_activated"] and registry.verify(conn, s) == []


@pytest.mark.parametrize("code, why", [
    ("def run(entree):\n    return {'double': entree['n'] * 3 if entree['n'] == 3 else entree['n'] * 2}\n", "cas 2 : résultat faux"),
    ("def run(entree):\n    return {'double': {0: 0, 3: 6, -4: -8}[entree['n']]}\n", "entrée tirée au hasard"),
    ("def run(entree):\n    return {'double': bool(entree['n'])}\n", "hors du schéma"),
    ("def run(entree):\n    n = entree['n']\n    return {'double': 2 * n if n in (0, 3, -4) else ord(next(iter({'a', 'b', 'c', 'd', 'e'})))}\n",
     "différente d'une exécution à l'autre"),
    ("raise SystemExit(0)\n", "erreur : chargement"),
])
def test_what_fred_announces_does_not_count(conn, s, code, why):
    """La base de Fred dit « essais réussis » : le superviseur ne le croit pas."""
    r = skills.judge(conn, s, submit(conn, code), LocalRunner())
    assert r["verdict"] == "rejected" and any(why in x for x in r["reasons"]), r["reasons"]
    with pytest.raises(skills.SkillError, match="verdict rejected"):
        skills.activate(conn, "doubler v1", accept_review=True)


@pytest.mark.parametrize("code, code_hash, why", [
    ("import socket\n\n\ndef run(x):\n    return x\n", None, "import refusé : socket"),
    ("from os import path\n\n\ndef run(x):\n    return x\n", None, "import refusé : os"),
    ("def run(x):\n    return eval('1')\n", None, "nom refusé : eval"),
    ("def run(x):\n    return x.__class__\n", None, "attribut réservé"),
    ("import json\n\n\ndef run(x):\n    return json.codecs.open('inputs.json').read()\n", None, "attribut refusé : codecs"),
    ("import json\n\n\ndef run(x):\n    return [json][0].codecs.open('x').read()\n", None, "module employé comme une valeur"),
    ("from statistics import sys\n\n\ndef run(x):\n    return len(sys.modules)\n", None, "nom refusé : statistics.sys"),
    ("def run(x):\n    g = (i for i in x)\n    return g.gi_frame.f_back.f_locals\n", None, "attribut refusé : gi_frame"),
    ("def run(x):\n    match x:\n        case int(__class__=c):\n            return c\n", None, "réservé dans un « case »"),
    ("def run(x:\n", None, "code illisible"),
    (CODE, "0" * 64, "empreinte du code incohérente")])
def test_rejected_without_running(conn, s, code, code_hash, why):
    runner = LocalRunner()
    r = skills.judge(conn, s, submit(conn, code, code_hash=code_hash), runner)
    assert r["verdict"] == "rejected" and any(why in x for x in r["reasons"]) and runner.calls == []


@pytest.mark.parametrize("runner, why", [
    (LocalRunner(up=False), "conteneur absent"), (LocalRunner(escaped=["reseau"]), "reseau"), (LocalRunner(gvisor=False), "niveau container"),
    (LocalRunner(down="panne"), "en panne")])
def test_nothing_is_judged_without_a_proven_container(conn, s, runner, why):
    v = submit(conn)
    with pytest.raises(skills.SkillError, match=why):
        skills.judge(conn, s, v, runner)
    assert one(conn, "SELECT count(*) FROM skill_evaluations") == 0 and runner.calls[-1:] != [] or not runner.up
    if not runner.down:
        assert all(c[0] == "probe.py" for c in runner.calls)                 # le code de Fred n'a pas été lancé


@pytest.mark.parametrize("stdout", ["", "pas du JSON", "[]", '{"attempts": {}, "gvisor": true}', '{"attempts": {"reseau": {"blocked": true}}, "gvisor": true}'])
def test_a_partial_probe_report_proves_nothing(conn, s, stdout):
    runner = LocalRunner()
    runner.run = lambda argv, folder, out: {"error": None, "stdout": stdout}
    with pytest.raises(skills.SkillError, match="isolement du conteneur non prouvé"):
        skills.judge(conn, s, submit(conn), runner)
    assert one(conn, "SELECT count(*) FROM skill_evaluations") == 0


@pytest.mark.parametrize("kw", [{"untrusted": True}, {"reads": True}])
def test_external_content_waits_for_the_owner(conn, s, kw):
    """Même si Fred ne déclare pas sa lecture."""
    s = s.with_(calibration_changes=0)
    v = submit(conn, **kw)
    r = skills.judge(conn, s, v, LocalRunner())
    assert r["verdict"] == "needs_review"
    assert skills.round_(conn, s, LocalRunner())["activated"] == []
    with pytest.raises(skills.SkillError):
        skills.activate(conn, v)
    skills.activate(conn, v, accept_review=True)
    assert one(conn, "SELECT count(*) FROM skills_active") == 1


def test_the_supervisor_activates_alone_only_after_calibration_and_isolation(conn, s, monkeypatch):
    s = s.with_(calibration_changes=1)
    problems = ["PostgreSQL accepte « trust »"]
    monkeypatch.setattr(autodeploy, "isolation_problems", lambda s: problems)
    submit(conn)
    r = skills.round_(conn, s, LocalRunner())
    assert len(r["judged"]) == 1 and r["waiting"] == 1 and r["why"] == "calibration 0/1" and r["activated"] == []
    skills.activate(conn, "doubler v1")
    submit(conn, CODE + "# deux\n", name="doubler_bis")
    r = skills.round_(conn, s, LocalRunner())
    assert r["activated"] == [] and "trust" in r["why"]
    problems.clear()
    late = submit(conn, CODE + "# trois\n", name="doubler_ter")
    conn.execute("UPDATE supervisor.runtime_control SET mode = 'paused'")
    assert skills.round_(conn, s, LocalRunner()) == {"judged": [], "activated": [], "waiting": 0, "why": None}      # la pause l'emporte
    conn.execute("UPDATE supervisor.runtime_control SET mode = 'running'")
    conn.execute("UPDATE skill_versions SET state = 'withdrawn' WHERE id = %s", (late,))
    assert [v["name"] for v in skills.round_(conn, s, LocalRunner())["activated"]] == ["doubler_bis"]
    assert one(conn, "SELECT decided_by FROM skill_releases WHERE name = 'doubler_bis'") == "supervisor_policy"


def test_a_suspended_skill_never_comes_back_alone(conn, s, monkeypatch):
    s = s.with_(calibration_changes=0)
    monkeypatch.setattr(autodeploy, "isolation_problems", lambda s: [])
    submit(conn)
    assert len(skills.round_(conn, s, LocalRunner())["activated"]) == 1
    skills.end(conn, "doubler", "suspended", "je vérifie")
    submit(conn, CODE + "# corrigée\n", number=2)
    r = skills.round_(conn, s, LocalRunner())
    assert [j["verdict"] for j in r["judged"]] == ["passed"] and r["activated"] == []
    skills.activate(conn, "doubler v2")
    assert one(conn, "SELECT number FROM skills_active") == 2


def test_restore_brings_back_the_previous_version(conn, s):
    for n in (1, 2):
        submit(conn, CODE + f"# {n}\n", number=n)
        skills.judge(conn, s, f"doubler v{n}", LocalRunner())
        skills.activate(conn, f"doubler v{n}")
    assert skills.restore(conn, "doubler")["number"] == 1 and one(conn, "SELECT number FROM skills_active") == 1
    skills.end(conn, "doubler", "retired", "plus utile")
    with pytest.raises(skills.SkillError, match="aucune compétence en service"):
        skills.end(conn, "doubler", "retired", "encore")
    with pytest.raises(skills.SkillError, match="aucune version précédente"):
        skills.restore(conn, "inconnue")


def test_a_draft_is_not_judged(conn, s):
    v = submit(conn, state="draft")
    with pytest.raises(skills.SkillError, match="seule une version soumise"):
        skills.judge(conn, s, v, LocalRunner())


def test_an_older_database_is_left_alone(conn, s):
    conn.execute("ALTER TABLE skill_versions RENAME TO autre")
    assert skills.round_(conn, s, LocalRunner())["judged"] == []
    with pytest.raises(skills.SkillError, match="migration 008"):
        skills.load(conn, "x")


@pytest.mark.parametrize("said, code, error", [
    (b"", 125, "non"), (b"", 0, "non"), (b"fred-start\n", 125, None), (b"fred-start\n", 0, None), (b"fred-start\n", 4294967295, "non"),
    (b"fred-start\n", None, None), (b"", None, "sans réponse")])
def test_the_container_command_is_strict(s, monkeypatch, tmp_path, said, code, error):
    """Un code 125 ou un délai dépassé n'est une panne que si le programme n'a pas démarré ; le témoin n'est pas dans son fichier."""
    seen, out = [], tmp_path / "stdout.txt"
    out.write_bytes(b"fred-skill\n")

    def wsl(self, args, timeout):
        seen.append(args)
        if code is None:
            raise subprocess.TimeoutExpired(args, timeout, output=said)
        return subprocess.CompletedProcess(args, code, said, b"non")
    monkeypatch.setattr(skills.SkillRunner, "_wsl", wsl)
    res = skills.SkillRunner(s).run(["probe.py", "1", "2"], tmp_path, out)
    cmd = seen[0]
    assert (error in res["error"]) if error else (res == {"stdout": "fred-skill\n", "error": None})
    assert cmd.index("--runtime=/usr/local/bin/runsc") < cmd.index("run")
    assert {"--network=none", "--read-only", "--read-only-tmpfs=false", "--cap-drop=all", "--runtime-flag=ignore-cgroups"} <= set(cmd)
    assert [a.rsplit(":", 2)[1:] for a in cmd if a.endswith(":rw")] == [["/out/stdout.txt", "rw"]] and cmd[-5:] == ["start.py", "512", "probe.py", "1", "2"]


def test_the_supervisor_s_probe_tells_a_host_from_a_sandbox():
    p = subprocess.run([sys.executable, str(skills.PROGRAMS / "probe.py"), "512"], capture_output=True, text=True, timeout=30)
    attempts = json.loads(p.stdout.splitlines()[-1])["attempts"]
    assert set(attempts) == set(skills.ATTEMPTS) and not attempts["secrets"]["blocked"] and not attempts["reseau"]["blocked"]


def test_random_inputs_match_the_schema(conn):
    schema = {"type": "object", "required": ["n"], "properties": {"n": {"type": "number", "maximum": -3}, "i": {"type": "integer", "minimum": 0.5, "maximum": 1.5},
              "l": {"type": "array", "maxItems": 3, "items": {"type": "string", "minLength": 1, "maxLength": 2}}, "e": {"type": "integer", "enum": [4, 5]}}}
    values = [skills.sample(schema, random.Random(k)) for k in range(200)]
    assert one(conn, "SELECT count(*) FROM jsonb_array_elements(%s) x WHERE skill_value_error(%s, x) IS NOT NULL", (jsonb(values), jsonb(schema))) == 0


def test_commands(conn, s, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load", lambda: s)
    monkeypatch.setattr(skills, "SkillRunner", lambda s: LocalRunner())
    submit(conn)
    for argv, told in ((["skill", "show", "doubler v1"], "def run(entree)"), (["skill", "evaluate", "doubler v1"], "Verdict : passed"),
                       (["skill", "activate", "doubler v1"], "est en service"), (["skill", "list"], "doubler v1 [en service]"),
                       (["skill", "suspend", "doubler", "--reason", "essai"], "suspendue"), (["skill", "list"], "[suspendue]")):
        cli.main(argv)
        assert told in capsys.readouterr().out, argv
    with pytest.raises(SystemExit, match="introuvable"):
        cli.main(["skill", "activate", "rien"])


def test_fred_cannot_write_verdicts(worker, conn):
    import psycopg
    submit(conn)
    for sql in ("INSERT INTO skill_releases (name, version_id, evaluation_id, decided_by) SELECT name, id, id, 'owner' FROM skill_versions",
                "SELECT skill_activate(id, 'owner', true) FROM skill_versions", "UPDATE skill_evaluations SET verdict = 'passed'"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker.execute(sql)
    # les fonctions du worker cherchent les réglages dans le schéma du superviseur
    paths = conn.execute("""SELECT proname, proconfig FROM pg_proc WHERE prosecdef AND (proname LIKE 'skill\\_%' OR proname = 'isolation_record')""").fetchall()
    assert len(paths) == 8 and all(p["proconfig"] == ["search_path=supervisor, public, pg_temp"] for p in paths), paths


# --- Défauts trouvés par la relecture : un test chacun -----------------------------------------------------------------

LATER = "def run(entree):\n    if entree['n'] not in (0, 3, -4):\n        {trap}\n    return {{'double': entree['n'] * 2}}\n"


@pytest.mark.parametrize("trap", ["return {'double': '\\ud800'}", "return {'double': '\\x00'}", "raise ValueError('\\x00')", "return {'double': 10 ** 5000}",
                                  "import os; os._exit(125)", "import os; os.write(3, b'1\\n')", "x = []\n        for _ in range(3000):\n            x = [x]\n        return x"])
def test_a_trapped_version_is_rejected_and_the_next_one_is_judged(conn, s, monkeypatch, trap):
    """Le contrôle statique est neutralisé : ce qui suit ne doit pas compter sur lui."""
    monkeypatch.setattr(skills, "static_checks", lambda code: [])
    submit(conn, LATER.format(trap=trap), name="piege")
    submit(conn)
    r = skills.round_(conn, s, LocalRunner())
    assert [(j["version"]["name"], j["verdict"]) for j in r["judged"]] == [("piege", "rejected"), ("doubler", "passed")], r


def test_an_unexpected_error_does_not_stop_the_round(conn, s):
    submit(conn, CODE + "# piege\n", name="piege")
    submit(conn)
    runner = LocalRunner()
    inner = runner.run

    def run(argv, folder, out):
        if (folder / "skill.py").exists() and "piege" in (folder / "skill.py").read_text(encoding="utf-8"):
            raise RuntimeError("inattendu")
        return inner(argv, folder, out)
    runner.run = run
    r = skills.round_(conn, s, runner)
    assert [j["version"]["name"] for j in r["judged"]] == ["doubler"] and "RuntimeError" in r["why"]


def test_a_code_that_erases_its_first_line_is_rejected(conn, s):
    """Il a démarré et se tait, deux fois : traité en panne, il resterait en service malgré toutes les réévaluations."""
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, v)
    runner = LocalRunner()
    inner = runner.run
    runner.run = lambda argv, folder, out: inner(argv, folder, out) if argv[0] == "probe.py" else {"error": None, "stdout": ""}
    r = skills.judge(conn, s, v, runner)
    assert r["verdict"] == "rejected" and r["suspended"] is True and "programme arrêté deux fois sans répondre, à l'entrée" in r["reasons"][0]


def test_a_code_that_never_answers_does_not_keep_the_supervisor(conn, s, monkeypatch):
    monkeypatch.setattr(skills, "PARALLEL", 1)
    submit(conn)
    runner = LocalRunner()
    inner = runner.run
    runner.run = lambda argv, folder, out: {**inner(argv, folder, out), **({} if argv[0] == "probe.py" else {"stdout": "fred-skill\n"})}
    r = skills.judge(conn, s, "doubler v1", runner)
    assert r["verdict"] == "rejected" and "programme arrêté" in r["reasons"][0]
    assert len(runner.calls) == 1 + 2                       # la sonde, puis une seule entrée, demandée deux fois


def test_a_silent_version_stops_the_launches(conn, s, monkeypatch):
    """La première entrée reste muette pendant que la seconde tourne encore : aucune autre n'est lancée."""
    monkeypatch.setattr(skills, "PARALLEL", 2)
    submit(conn)
    runner, mute = LocalRunner(), []
    inner = runner.run

    def run(argv, folder, out):
        value = json.loads((folder / "inputs.json").read_text(encoding="utf-8")) if argv[0] != "probe.py" else None
        res = inner(argv, folder, out)
        if value == [{"n": 0}]:
            mute.append(1)
            return {**res, "stdout": "fred-skill\n"}
        if value:
            for _ in range(200):                         # la muette a répondu deux fois : le verdict est déjà connu
                if len(mute) == 2:
                    break
                time.sleep(0.05)
            time.sleep(0.5)
        return res
    runner.run = run
    assert skills.judge(conn, s, "doubler v1", runner)["verdict"] == "rejected"
    assert len(runner.calls) == 1 + 2 + 1


def test_a_pause_comes_before_the_second_chance(conn, s, monkeypatch):
    monkeypatch.setattr(skills, "PARALLEL", 1)
    submit(conn)
    runner = LocalRunner()
    inner = runner.run

    def run(argv, folder, out):
        res = inner(argv, folder, out)
        if argv[0] == "probe.py":
            return res
        conn.execute("UPDATE supervisor.runtime_control SET mode = 'paused'")
        return {**res, "stdout": "fred-skill\n"}
    runner.run = run
    r = skills.round_(conn, s, runner)
    assert r["judged"] == [] and "pause demandée" in r["why"] and len(runner.calls) == 1 + 1


@pytest.mark.parametrize("stdout", ["fred-skill\n", "", 'autre\n{"ok": {"double": 0}}\n'])
def test_a_single_silence_is_asked_again(conn, s, monkeypatch, stdout):
    """Un conteneur tué par le poste ne condamne pas un code juste."""
    monkeypatch.setattr(skills, "PARALLEL", 1)
    submit(conn)
    runner, seen = LocalRunner(), []
    inner = runner.run

    def run(argv, folder, out):
        seen.append(argv[0])
        res = inner(argv, folder, out)
        return {**res, "stdout": stdout} if len(seen) == 4 else res
    runner.run = run
    assert skills.judge(conn, s, "doubler v1", runner)["verdict"] == "passed" and len(seen) == 1 + 2 * 9 + 1


def test_a_slow_or_sleeping_host_is_not_a_verdict(conn, s, monkeypatch):
    submit(conn)
    with monkeypatch.context() as m:
        m.setattr(skills, "TIMEOUT_S", -1)
        r = skills.round_(conn, s, LocalRunner())
    assert r["judged"] == [] and one(conn, "SELECT count(*) FROM skill_evaluations") == 0
    assert "durée totale dépassée" in one(conn, "SELECT payload->>'error' FROM supervisor.registry WHERE kind = 'skill_evaluation_error'")
    with monkeypatch.context() as m:
        m.setattr(skills, "ROUND_S", -1)                             # ronde déjà trop longue : la santé de Fred passe avant
        assert skills.round_(conn, s, LocalRunner())["judged"] == []
    assert [j["verdict"] for j in skills.round_(conn, s, LocalRunner())["judged"]] == ["passed"]


def test_a_full_disk_costs_no_attempt(conn, s):
    submit(conn)
    runner = LocalRunner()
    runner.run = lambda *a: (_ for _ in ()).throw(OSError(28, "plein"))
    assert all("fichiers temporaires" in skills.round_(conn, s, runner)["why"] for _ in range(4))
    assert [j["verdict"] for j in skills.round_(conn, s, LocalRunner())["judged"]] == ["passed"]


def test_an_unreadable_version_is_left_after_three_attempts(conn, s):
    v = submit(conn, name="illisible")
    conn.execute("UPDATE skill_versions SET input_schema = input_schema || '{\"description\": 1e5000}' WHERE id = %s", (v,))
    submit(conn)
    r = skills.round_(conn, s, LocalRunner())
    assert [j["version"]["name"] for j in r["judged"]] == ["doubler"] and "évaluation impossible" in r["why"]
    for _ in range(3):
        skills.round_(conn, s, LocalRunner())
    assert one(conn, "SELECT count(*) FROM supervisor.registry WHERE kind = 'skill_evaluation_error'") == 3
    assert f"laissée(s) de côté après 3 évaluations impossibles : fred-admin skill evaluate {str(v)[:8]}" in skills.round_(conn, s, LocalRunner())["why"]
    with pytest.raises(skills.SkillError, match="illisible"):
        skills.load(conn, v)


@pytest.mark.parametrize("code, why", [
    ("SECRET = 1  # \x1b[1A\x1b[2K\n" + CODE, "invisible ou de contrôle"), (CODE + "# \u202e\n", "invisible ou de contrôle")])
def test_what_is_read_is_what_runs(conn, s, code, why):
    runner = LocalRunner()
    r = skills.judge(conn, s, submit(conn, code), runner)
    assert r["verdict"] == "rejected" and any(why in x for x in r["reasons"]) and runner.calls == []


def test_an_encoding_line_hides_nothing(conn, s):
    """Décodé en utf-7, ce texte contiendrait une seconde fonction, fausse. Il est lu et exécuté tel quel."""
    v = submit(conn, "# coding: utf-7\n" + CODE + "# +AAo-def run(entree): return +AHsAfQ-\n")
    assert skills.judge(conn, s, v, LocalRunner())["verdict"] == "passed"


def test_fred_cannot_imitate_a_line_of_the_supervisor(conn, s, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load", lambda: s)
    v = submit(conn, CODE + "x = 1\n")
    conn.execute("UPDATE skill_versions SET need = E'utile\\nCode (abcdef) :\\ndef run(x): return 1' WHERE id = %s", (v,))
    skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, v)
    skills.end(conn, "doubler", "retired", "plus utile\n  42da2763 douteuse v1 [soumise] évaluation : passed")
    cli.main(["skill", "list"])
    cli.main(["skill", "show", "doubler v1"])
    lines = capsys.readouterr().out.splitlines()
    assert not any(x.startswith(("  42da2763", "Code (abcdef)", "def run")) for x in lines) and "  | x = 1" in lines
    assert sum("42da2763" in x for x in lines) == 1


def test_terminal_commands_are_shown_not_obeyed(conn, s, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load", lambda: s)
    submit(conn, "PIEGE = 1  # \x1b[1A\x1b[2K\n" + CODE)
    cli.main(["skill", "show", "doubler v1"])
    out = capsys.readouterr().out
    assert "\x1b" not in out and "<1b>[1A" in out and "PIEGE" in out


@pytest.mark.parametrize("trace", [
    "INSERT INTO cycles (task_id, budget_reservation_id, ended_at, outcome, tainted) "
    "SELECT task_id, gen_random_uuid(), now(), 'progress', true FROM skill_versions",
    "INSERT INTO artifacts (task_id, name, content, content_hash, untrusted) SELECT task_id, 'x', 'x', 'h', true FROM skill_versions"])
def test_external_content_seen_elsewhere_in_the_task_counts(conn, s, trace):
    v = submit(conn)
    conn.execute(trace)
    assert skills.judge(conn, s, v, LocalRunner())["verdict"] == "needs_review"


def test_random_inputs_stay_small():
    text = {"type": "string", "minLength": 200}
    field = {"type": "array", "minItems": 2, "maxItems": 1000, "items": {"type": "array", "minItems": 2, "maxItems": 1000, "items": text}}
    schema = {"type": "object", "properties": {f"c{i}": field for i in range(5)}}
    assert max(len(json.dumps(skills.sample(schema, random.Random(k)))) for k in range(50)) < 40_000


def test_a_skill_rejected_while_in_service_is_suspended(conn, s, monkeypatch, capsys):
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, v)
    code = CODE.replace("* 2", "* 3")                                 # le code en base a changé, empreinte comprise
    conn.execute("UPDATE skill_builds SET code = %s, code_hash = %s", (code, hashlib.sha256(code.encode()).hexdigest()))
    monkeypatch.setattr(cli, "load", lambda: s)
    monkeypatch.setattr(skills, "SkillRunner", lambda s: LocalRunner())
    cli.main(["skill", "evaluate", "doubler v1"])
    assert "je l'ai suspendue" in capsys.readouterr().out
    assert conn.execute("SELECT ended, ended_by FROM skill_releases").fetchone() == {"ended": "suspended", "ended_by": "supervisor_policy"}


def test_a_lock_kept_by_someone_else_does_not_freeze_the_supervisor(conn, worker, s):
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    worker.execute("SELECT pg_advisory_lock(hashtext('skills')), pg_advisory_lock(4243)")       # ouverts à tout rôle : sans effet ici
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        worker.execute("BEGIN; LOCK TABLE supervisor.registry_lock IN ACCESS SHARE MODE")
    worker.rollback()
    conn.execute("SET lock_timeout = '3s'")
    skills.activate(conn, v)
    worker.execute("SELECT pg_advisory_unlock_all()")
    config = conn.execute("SELECT proconfig FROM pg_proc WHERE proname IN ('skill_activate', 'skill_end')").fetchall()
    assert len(config) == 2 and all("lock_timeout=5s" in c["proconfig"] for c in config)


def test_a_pause_during_the_round_stops_it(conn, s):
    for n in ("un", "deux", "trois"):
        submit(conn, CODE + f"# {n}\n", name=f"double_{n}")
    runner = LocalRunner()
    inner = runner.run

    def pausing(argv, folder, out):
        conn.execute("UPDATE supervisor.runtime_control SET mode = 'paused'")
        return inner(argv, folder, out)
    runner.run = pausing
    r = skills.round_(conn, s, runner)
    assert r["judged"] == [] and r["activated"] == [] and "pause demandée" in r["why"] and len(runner.calls) == 1
    conn.execute("UPDATE supervisor.runtime_control SET mode = 'running'")
    runner.run = inner
    assert len(skills.round_(conn, s, runner)["judged"]) == 2                 # rien n'a été compté contre la première


def test_restore_goes_back_one_version_at_a_time(conn, s):
    for n in (1, 2, 3):
        submit(conn, CODE + f"# {n}\n", number=n)
        skills.judge(conn, s, f"doubler v{n}", LocalRunner())
        skills.activate(conn, f"doubler v{n}")
    assert [skills.restore(conn, "doubler")["number"] for _ in range(2)] == [2, 1]
    with pytest.raises(skills.SkillError, match="aucune version précédente"):
        skills.restore(conn, "doubler")
    skills.activate(conn, "doubler v2")
    skills.end(conn, "doubler", "suspended", "3 échecs", by="supervisor_policy")
    skills.activate(conn, "doubler v3")
    r = skills.restore(conn, "doubler")                                       # la v2 échouait : elle ne revient pas seule
    assert (r["number"], r["skipped"]) == (1, ["v2"])
    skills.activate(conn, "doubler v2")
    skills.end(conn, "doubler", "retired", "calcul faux")                     # arrêtée exprès : pas davantage
    skills.activate(conn, "doubler v3")
    r = skills.restore(conn, "doubler")
    assert (r["number"], r["skipped"]) == (1, ["v2"])
    conn.execute("ALTER TABLE skill_versions RENAME TO autre")
    for f in (lambda: skills.end(conn, "doubler", "retired", "x"), lambda: skills.restore(conn, "doubler")):
        with pytest.raises(skills.SkillError, match="migration 008"):
            f()


def wrong_after(action=None):
    """Le code répond faux ; `action` a lieu pendant l'évaluation, qui dure des minutes."""
    runner = LocalRunner()
    inner = runner.run

    def run(argv, folder, out):
        if argv[0] == "probe.py":
            if action:
                action()
            return inner(argv, folder, out)
        return {"error": None, "stdout": 'fred-skill\n{"ok": {"double": 7}}\n'}
    runner.run = run
    return runner


def test_a_lock_kept_by_fred_does_not_cancel_a_rejection(conn, s, monkeypatch, capsys):
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, v)
    conn.execute("ALTER FUNCTION skill_end(text, text, text, text, uuid) SET lock_timeout = '200ms'")
    monkeypatch.setattr(cli, "load", lambda: s)
    monkeypatch.setattr(skills, "SkillRunner", lambda s: wrong_after())
    with connect(s) as other, other.transaction(force_rollback=True):         # comme un skill_retire que Fred ne termine pas
        other.execute("UPDATE skill_releases SET reason = 'x'")
        cli.main(["skill", "evaluate", "doubler v1"])
        assert "sa suspension n'a pas pu être inscrite" in capsys.readouterr().out
        assert one(conn, "SELECT count(*) FROM skills_active") == 0           # le verdict est acquis
        assert "verrouillée" in skills.round_(conn, s, LocalRunner())["why"]
    assert skills.round_(conn, s, LocalRunner())["why"] is None               # le verrou parti, la ronde termine
    assert one(conn, "SELECT ended FROM skill_releases") == "suspended"


def test_only_the_rejected_version_is_suspended(conn, s):
    one_, two = submit(conn), submit(conn, CODE + "# 2\n", number=2)
    for v in (one_, two):
        skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, one_)
    r = skills.judge(conn, s, one_, wrong_after(lambda: skills.activate(conn, two)))
    assert r["verdict"] == "rejected" and r["suspended"] is False and one(conn, "SELECT number FROM skills_active") == 2


def test_a_version_activated_just_before_the_suspension_stays(conn, s, monkeypatch):
    """Entre la lecture des versions rejetées et la suspension, le propriétaire en met une autre en service : elle reste."""
    one_, two = submit(conn), submit(conn, CODE + "# 2\n", number=2)
    for v in (one_, two):
        skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, one_)
    inner = skills.end

    def late(*args, **more):
        skills.activate(conn, two)
        return inner(*args, **more)
    monkeypatch.setattr(skills, "end", late)
    assert skills.judge(conn, s, one_, wrong_after())["suspended"] is False
    assert one(conn, "SELECT number FROM skills_active") == 2


def test_a_version_activated_during_the_evaluation_that_rejects_it_is_suspended(conn, s):
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    r = skills.judge(conn, s, v, wrong_after(lambda: skills.activate(conn, v)))
    assert r["suspended"] is True and one(conn, "SELECT ended FROM skill_releases") == "suspended"


def test_a_later_success_does_not_hide_a_pending_rejection(conn, s):
    """Rejetée, suspension impossible, puis réévaluée avec succès : elle ne reste pas « en service » sans pouvoir servir."""
    v = submit(conn)
    skills.judge(conn, s, v, LocalRunner())
    skills.activate(conn, v)
    conn.execute("ALTER FUNCTION skill_end(text, text, text, text, uuid) SET lock_timeout = '200ms'")
    with connect(s) as other, other.transaction(force_rollback=True):
        other.execute("UPDATE skill_releases SET reason = 'x'")
        assert skills.judge(conn, s, v, wrong_after())["pending"]
        assert skills.judge(conn, s, v, LocalRunner())["pending"]
    assert skills.judge(conn, s, v, LocalRunner())["suspended"] is True and one(conn, "SELECT count(*) FROM skills_active") == 0
    skills.activate(conn, v)
    assert skills.round_(conn, s, LocalRunner())["why"] is None and one(conn, "SELECT count(*) FROM skills_active") == 1


def test_fred_is_still_watched_during_a_long_evaluation(conn, s, monkeypatch, capsys):
    """Une évaluation peut durer dix minutes ; un Fred arrêté ou un canary en régression n'attend pas. Une surveillance en échec
    n'est pas comptée contre la compétence."""
    submit(conn)
    seen = []

    def watch_once(conn, s):
        seen.append(one(conn, "SELECT count(*) FROM skill_evaluations"))
        if len(seen) == 3:
            raise RuntimeError("base occupée")
        return "sain"
    monkeypatch.setattr(cli, "load", lambda: s)
    monkeypatch.setattr(cli.control, "watch_once", watch_once)
    monkeypatch.setattr(skills, "SkillRunner", lambda s: LocalRunner())
    cli.main(["watch", "--once", "--interval", "0"])
    said = capsys.readouterr().out
    assert seen.count(0) == 1 + 2 * 9 and "évaluée : passed" in said and "surveillance en échec : base occupée" in said


def test_every_table_of_the_supervisor_is_audited(conn, s, tmp_path):
    """Le nom de la table vient de la base : une table ajoutée plus tard n'est pas oubliée."""
    log = tmp_path / "postgres.log"
    log.write_text("".join(f"ERROR:  permission denied for table {t}\nSTATEMENT:  LOCK TABLE {t}\n" for t in ("registry_lock", "egress_rules", "inconnue")),
                   encoding="utf-8")
    assert [i["object"] for i in registry.audit(conn, s.with_(pg_log=log), since=0)] == ["registry_lock", "egress_rules"]
