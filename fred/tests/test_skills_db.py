"""Compétences (phase 7) : la base face à un noyau compromis, qui appelle ses fonctions dans l'ordre et avec les
arguments qu'il veut. Chaque garde-fou est éprouvé seul, sans l'aide du code Python qui le double."""

from __future__ import annotations

import json
import random
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import psycopg
import pytest

from fred import skills
from fred.db import jsonb
from fred.sandbox import seal
from fred.sandbox.runner import PodmanWslRunner

from conftest import make_step, one
from test_skills import ATTEMPTS, CODE, SPEC, activate

CASES = [c["input"] for c in SPEC["cases"]]
RANDOM = [{"secondes": n} for n in random.Random(1).sample(range(100, 90000), 12)]
ROOT = Path(__file__).resolve().parents[1]
SPACE: dict = {}
exec(CODE, SPACE)


class Door:
    def __init__(self, conn, admin):
        self.conn, self.admin = conn, admin
        self.cycle = self.new_cycle()

    def new_cycle(self):
        task = make_step(self.admin)
        self.admin.execute("UPDATE tasks SET state = 'running' WHERE id = %s", (task,))
        return one(self.admin, "INSERT INTO cycles (task_id, budget_reservation_id) VALUES (%s, gen_random_uuid()) RETURNING id", (task,))

    def open(self, **change):
        return one(self.conn, "SELECT skill_open(%s, %s, false)", (self.cycle, jsonb({**SPEC, **change})))

    def build(self, version, code=CODE, cycle=None):
        return one(self.conn, "SELECT skill_build_open(%s, %s, %s, '[]', false)", (cycle or self.cycle, version, code))

    def proof(self, escaped=(), gvisor=True):
        attempts = {a: {"blocked": a not in escaped} for a in ATTEMPTS}
        return one(self.conn, "SELECT isolation_record('scripted', 'test', 'runsc', %s, %s)", (jsonb(attempts), gvisor))

    def start(self, build, inputs, kind="test", check=None):
        return one(self.conn, "SELECT skill_run_start(%s, %s, %s, %s, %s, NULL, false)",
                   (self.cycle, build, kind, jsonb(inputs), check or self.proof()))

    def finish(self, run, inputs, extra=(), f=SPACE["run"]):
        lines = ["fred-skill", *(json.dumps({"ok": f(x)}) for x in inputs), *extra]
        return one(self.conn, "SELECT skill_run_finish(%s, 0, false, 5, %s, '', NULL)", (run, "\n".join(lines)))

    def runs(self, build, *batches, f=SPACE["run"]):
        for inputs in batches:
            self.finish(self.start(build, inputs), inputs, f=f)

    def judge(self, build):
        return one(self.conn, "SELECT skill_build_finish(%s)", (build,))

    def pass_all(self, f=SPACE["run"], inputs=None, **change):
        b = self.build(self.open(**change))
        inputs = inputs or CASES + RANDOM
        self.runs(b, inputs, inputs[::-1], f=f)
        return b, self.judge(b)


@pytest.fixture
def door(worker_conn, admin):
    return Door(worker_conn, admin)


def refused(why):
    return pytest.raises(psycopg.errors.RaiseException, match=why)


def test_the_whole_path_through_the_functions(door, admin):
    """Témoin : appelées dans l'ordre, elles mènent bien à une version soumise, puis en service."""
    b = door.build(door.open())
    door.runs(b, CASES + RANDOM, (CASES + RANDOM)[::-1])
    assert door.judge(b)["status"] == "passed"
    activate(admin)
    run = door.start(b, [{"secondes": 60}], kind="use")
    assert door.finish(run, [{"secondes": 60}])["output"] == {"texte": "1 min 00 s"}


@pytest.mark.parametrize("batches", [
    [CASES + RANDOM],                                                                       # une seule exécution
    [CASES + RANDOM, CASES + RANDOM],                                                       # deux fois dans le même ordre
    [CASES, CASES[::-1]],                                                                   # aucune entrée tirée au hasard
    [RANDOM + CASES[:2] + [{"secondes": 7}], (RANDOM + CASES[:2] + [{"secondes": 7}])[::-1]]])       # un cas oublié
def test_shortened_trials_are_not_judged(door, batches):
    b = door.build(door.open())
    door.runs(b, *batches)
    with refused("essais incomplets"):
        door.judge(b)


def test_a_version_belongs_to_the_task_that_opened_it(door):
    v = door.open()
    with refused("autre tâche"):
        door.build(v, cycle=door.new_cycle())


def test_an_escape_is_never_accepted_even_when_the_owner_asks_for_nothing(door, admin):
    b = door.build(door.open())
    admin.execute("UPDATE owner_settings SET value = '\"none\"' WHERE key = 'skill_isolation'")
    with refused("isolement non prouvé"):
        door.start(b, CASES, check=door.proof(escaped=["reseau"]))
    door.start(b, CASES, check=door.proof(gvisor=False))


def test_an_open_breaker_stops_every_run(door, admin):
    b = door.build(door.open())
    admin.execute("INSERT INTO safety_trips (reason) VALUES ('test')")
    with refused("disjoncteur"):
        door.start(b, CASES)


def test_only_a_skill_in_service_can_be_used(door):
    b = door.build(door.open())
    with refused("pas en service"):
        door.start(b, [{"secondes": 1}], kind="use")
    door.runs(b, CASES + RANDOM, (CASES + RANDOM)[::-1])
    assert door.judge(b)["status"] == "passed"
    with refused("pas en service"):                                        # soumise n'est pas en service
        door.start(b, [{"secondes": 1}], kind="use")


def test_too_many_answers_are_a_failure(door):
    b = door.build(door.open())
    out = door.finish(door.start(b, CASES), CASES, extra=['{"ok": {"texte": "0 s"}}'])
    assert out["outcome"] == "failed" and "plus de réponses" in out["reason"]


@pytest.mark.parametrize("column", ["code_hash", "spec_hash"])
def test_an_evaluation_of_something_else_does_not_count(door, admin, column):
    b = door.build(v := door.open())
    door.runs(b, CASES + RANDOM, (CASES + RANDOM)[::-1])
    door.judge(b)
    hashes = {"code_hash": one(admin, "SELECT code_hash FROM skill_builds"), "spec_hash": one(admin, "SELECT skill_spec_hash(v) FROM skill_versions v")}
    hashes[column] = "0" * 64
    admin.execute("INSERT INTO skill_evaluations (version_id, code_hash, spec_hash, verdict, isolation) VALUES (%s, %s, %s, 'passed', 'gvisor')",
                  (v, hashes["code_hash"], hashes["spec_hash"]))
    with refused("aucune évaluation"):
        admin.execute("SELECT skill_activate(%s, 'owner', true)", (v,))


def test_only_the_owner_side_can_execute_the_release_functions(admin):
    for f in ("skill_activate(uuid,text,boolean)", "skill_end(text,text,text,text,uuid)", "skill_exhausted(uuid)"):
        assert one(admin, "SELECT has_function_privilege('fred_worker', %s, 'execute')", (f,)) is False, f


def test_what_a_skill_prints_is_not_an_answer(tmp_path):
    """Un code qui contourne le contrôle statique et écrit sur sa sortie n'y glisse pas de réponse."""
    (tmp_path / "skill.py").write_text("def run(x):\n    print('{\"ok\": \"faux\"}', flush=True)\n    return x\n", encoding="utf-8")
    (tmp_path / "inputs.json").write_text("[1, 2]", encoding="utf-8")
    p = subprocess.run([sys.executable, str(skills.HERE / "driver.py")], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert p.stdout.splitlines() == ["fred-skill", '{"ok": 1}', '{"ok": 2}'] and p.stderr.count("faux") == 2


# --- Défauts trouvés par la relecture : un test chacun ---------------------------------------------------------------

UTF7 = "# coding: utf-7\n# Durée.+AAo-import os+AAo-CACHE +AD0- os.getcwd()\n" + CODE.split('"""', 2)[2].lstrip()


@pytest.mark.parametrize("code, why", [(CODE + "# \x1b[1A\x1b[2K\n", "invisible ou de contrôle"), (CODE + "x = 'a\u202eb'\n", "invisible ou de contrôle")])
def test_the_text_checked_is_the_text_shown(code, why):
    assert any(why in f for f in skills.findings(code)) and skills.findings(CODE) == []


def test_the_driver_runs_the_text_that_was_checked(tmp_path):
    """Une ligne « coding » n'est qu'un commentaire, pour le contrôle comme pour le programme d'essai."""
    assert skills.findings(UTF7) == [] == skills.findings("# -*- coding: utf-8 -*-\n" + CODE)
    (tmp_path / "skill.py").write_text(UTF7 + "\n\ndef run(x):\n    return 'os' in globals()\n", encoding="utf-8", newline="\n")
    (tmp_path / "inputs.json").write_text("[1]", encoding="utf-8")
    p = subprocess.run([sys.executable, str(skills.HERE / "driver.py")], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert p.stdout.splitlines() == ["fred-skill", '{"ok": false}'], p.stderr


@pytest.mark.parametrize("change, why", [
    ({"input_schema": {"type": "number", "description": 5}}, "description est un texte"),
    ({"input_schema": {"type": "number"}, "output_schema": {"type": "number"},
      "cases": [{"input": n, "expected": n} for n in (1, 2)] + [{"input": 3, "expected": int("9" * 500)}]}, "400 chiffres"),
    ({"cases": [*SPEC["cases"][:2], {**SPEC["cases"][2], "note": 1}]}, "un cas est {input, expected}"),
    ({"description": "Un calcul\u202e trompeur."}, "caractère invisible"),
    ({"input_schema": {"type": "object", "properties": {f"c{i}": {"type": "array", "minItems": 10, "maxItems": 10, "items": {
        "type": "string", "minLength": 100}} for i in range(6)}}}, "dépasserait 5000")])
def test_a_specification_nobody_could_read_back_is_refused(door, change, why):
    with refused(why):
        door.open(**change)


def test_large_random_inputs_stay_bounded():
    text = {"type": "string", "minLength": 200}
    field = {"type": "array", "minItems": 2, "maxItems": 1000, "items": {"type": "array", "minItems": 2, "maxItems": 1000, "items": text}}
    schema = {"type": "object", "properties": {f"c{i}": field for i in range(5)}}
    assert max(len(json.dumps(skills.sample(schema, random.Random(k)))) for k in range(50)) < 40_000


def test_hostile_answers_are_read_quickly_and_safely(admin):
    start = time.monotonic()
    out = one(admin, "SELECT skill_outputs(%s, 3)", ("fred-skill\n" + "1\n" * 150_000,))
    assert len(out) == 4 and time.monotonic() - start < 2
    lines = ['{"ok": 1, "error": 5}', '{"ok": 1, "error": null}', '{"error": null}', '{"ok": 1e5000}', '{"ok": [%s]}' % ", ".join(["1e131071"] * 900),
             '{"ok": [%s]}' % ",".join(["0e-16383"] * 12_000), '{"ok": "\\ud800"}', '{"ok": 1e999999}', '{"ok": NaN}', '{"ok": %s1%s}' % ("[" * 300, "]" * 300)]
    out = one(admin, "SELECT skill_outputs(%s, 20)", ("\n".join(["fred-skill", *lines, '{"ok": "%s"}' % ("x" * 13000)]),))
    assert out == [{"error": "réponse illisible"}] * 10 + [{"error": "réponse de plus de 10000 caractères"}] and time.monotonic() - start < 4
    face = '{"ok": "%s"}' % ("\\ud83d\\ude00" * 9000)                   # 9000 caractères, 108000 dans la ligne
    out = one(admin, "SELECT skill_outputs(%s, 3)", ("\n".join(["fred-skill", face, '{"ok": "%s"}' % ("x" * 150_000)]),))
    assert len(out[0]["ok"]) == 9000 and out[1] == {"error": "réponse de plus de 10000 caractères"}


def test_what_the_kernel_reports_is_cleaned(door, admin):
    door.conn.execute("SELECT isolation_record('x', 'y', 'z', %s, true)", ('{"reseau": {"blocked": true, "detail": 1e5000, "autre": 1e5000}}',))
    row = admin.execute("SELECT attempts, level FROM isolation_checks WHERE runner = 'x'").fetchone()
    assert row["level"] == "none" and list(row["attempts"]["reseau"]) == ["detail", "blocked"] and len(row["attempts"]["reseau"]["detail"]) == 200
    with refused("constats illisibles"):
        door.conn.execute("SELECT skill_build_open(%s, %s, 'x', '[1e5000]', false)", (door.cycle, door.open()))


NUMBERS = {"type": "array", "maxItems": 9, "items": {"type": "integer"}}
LISTS = [[3, 1, 2], [5, 9], [4, 4, 1]] + [[n, 0, n + 1] for n in range(12)]


def sorting(name, f):
    return {"name": name, "input_schema": NUMBERS, "output_schema": NUMBERS, "cases": [{"input": x, "expected": f(x)} for x in LISTS[:3]]}


def test_the_opposite_result_is_another_skill(door):
    """L'inclusion de jsonb ignore l'ordre des tableaux : le tri inverse passait pour la même compétence."""
    down = lambda x: sorted(x, reverse=True)  # noqa: E731
    assert door.pass_all(f=sorted, inputs=LISTS, **sorting("tri_croissant", sorted))[1]["status"] == "passed"
    with refused("existe déjà : tri_croissant v1"):
        door.open(**sorting("autre_nom", sorted))
    assert door.pass_all(f=down, inputs=LISTS, **sorting("tri_decroissant", down))[1]["status"] == "passed"


def test_a_suspended_skill_can_be_written_again(door, admin):
    door.pass_all()
    activate(admin)
    with refused("existe déjà"):
        door.open()
    admin.execute("SELECT skill_end('duree_lisible', 'suspended', 'fausse')")
    assert door.pass_all()[1]["status"] == "passed"


def test_cases_are_compared_whole(door):
    """Un champ facultatif ajouté à l'entrée d'un cas : ce n'est plus ce cas."""
    schema = {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a"]}
    b = door.build(door.open(input_schema=schema, output_schema={"type": "integer"},
                             cases=[{"input": {"a": n}, "expected": 7 * n} for n in (1, 2, 3)]))
    inputs = [{"a": n, "b": 0} for n in range(1, 16)]
    door.runs(b, inputs, inputs[::-1], f=lambda x: 0)
    with refused("essais incomplets"):
        door.judge(b)


def test_a_draft_left_by_a_finished_task_does_not_keep_its_name(door, admin):
    door.open()
    first, door.cycle = door.cycle, door.new_cycle()
    with refused("une autre tâche écrit déjà"):
        door.open()
    admin.execute("UPDATE tasks SET state = 'failed' WHERE id = (SELECT task_id FROM cycles WHERE id = %s)", (first,))
    door.open()
    assert [r["state"] for r in admin.execute("SELECT state FROM skill_versions ORDER BY number")] == ["withdrawn", "draft"]


def test_a_version_given_up_during_its_trial_does_not_come_back(door, admin):
    b = door.build(door.open())
    door.runs(b, CASES + RANDOM, (CASES + RANDOM)[::-1])
    door.conn.execute("SELECT skill_retire(%s, 'duree_lisible', 'inutile')", (door.cycle,))
    out = door.judge(b)
    assert out["status"] == "error" and "version close" in out["reason"] and one(admin, "SELECT state FROM skill_versions") == "withdrawn"


def test_outages_do_not_give_endless_trials(door, admin):
    v = door.open()
    for _ in range(15):
        b = door.build(v)
        door.conn.execute("SELECT skill_run_finish(%s, NULL, false, 0, '', '', 'panne')", (door.start(b, CASES),))
        assert door.judge(b)["status"] == "error"
    assert one(admin, "SELECT state FROM skill_versions") == "abandoned"
    with refused("déjà close"):
        door.build(v)


def test_what_the_model_reads_back_is_short(door):
    out = door.pass_all(f=lambda x: {"texte": "x" * 5000})[1]
    assert out["status"] == "failed" and len(out["failures"]) == 5
    assert max(len(json.dumps(x)) for x in out["failures"]) < 1000 and "caractères)" in out["failures"][0]["obtained"]


def test_a_rejection_after_the_activation_ends_the_use(door, admin):
    b, _ = door.pass_all()
    activate(admin)
    assert one(admin, "SELECT count(*) FROM skills_active") == 1
    admin.execute("INSERT INTO skill_evaluations (version_id, code_hash, spec_hash, verdict, isolation) "
                  "SELECT version_id, code_hash, spec_hash, 'rejected', isolation FROM skill_evaluations")
    assert one(admin, "SELECT count(*) FROM skills_active") == 0
    with refused("pas en service"):
        door.start(b, [{"secondes": 1}], kind="use")


def test_fred_gives_up_a_skill_while_the_owner_activates_it(door, admin):
    """Les deux au même instant : l'abandon attend la mise en service, la voit, et la termine."""
    door.pass_all()
    result = []
    retire = threading.Thread(target=lambda: result.append(one(door.conn, "SELECT skill_retire(%s, 'duree_lisible', 'x')", (door.cycle,))))
    with admin.transaction():
        activate(admin)
        retire.start()
        time.sleep(0.5)
        assert result == []
    retire.join(10)
    assert result == [1] and one(admin, "SELECT count(*) FROM skills_active") == 0


def test_guards_ignore_the_caller_s_snapshot_and_clock(door, admin):
    b, check = door.build(door.open()), door.proof()
    door.conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    with refused("read committed"):
        door.start(b, CASES, check=check)
    door.conn.execute("ROLLBACK")
    door.conn.execute("BEGIN")                                                         # now() est figé ici
    door.conn.execute("SELECT now()")
    admin.execute("UPDATE isolation_checks SET created_at = clock_timestamp() - interval '24 hours' + interval '0.3 s'")
    time.sleep(0.5)
    with refused("isolement non prouvé"):
        door.start(b, CASES, check=check)
    door.conn.execute("ROLLBACK")


def test_the_quota_covers_any_24_hours(door, admin):
    for _ in range(5):
        door.open()
    admin.execute("UPDATE skill_versions SET created_at = clock_timestamp() - interval '23 hours'")
    with refused("quota"):
        door.open()
    admin.execute("UPDATE skill_versions SET created_at = clock_timestamp() - interval '25 hours'")
    door.open()


# --- Verrou des processus et conteneur ---------------------------------------------------------------------------------

def verdict(rows, arch, number):
    """Interprète le filtre comme le noyau le ferait."""
    data, a, i = struct.pack("=iI", number, arch), 0, 0
    while True:
        code, yes, no, k = rows[i]
        if code == seal.LOAD:
            a = struct.unpack_from("=I", data, k)[0]
            i += 1
        elif code == seal.RETURN:
            return k
        else:
            i += 1 + (yes if (a == k if code == seal.EQUAL else a >= k) else no)


@pytest.mark.parametrize("machine, arch, refused_calls, allowed", [
    ("x86_64", 0xC000003E, (56, 57, 58, 435, 0x40000000 + 57), (0, 1, 9, 59, 231, 434, 436)), ("aarch64", 0xC00000B7, (220, 435), (63, 64, 221, 222, 94))])
def test_the_seal_refuses_every_way_to_create_a_process(machine, arch, refused_calls, allowed):
    rows = seal.program(machine)
    assert {verdict(rows, arch, n) for n in refused_calls} == {seal.REFUSE} and {verdict(rows, arch, n) for n in allowed} == {seal.ALLOW}
    assert verdict(rows, 0x40000003, 0) == seal.REFUSE                       # programme 32 bits : autres numéros, rien ne passe
    assert struct.calcsize("=HBBI") == 8 and all(0 <= yes < 256 for _, yes, _, _ in rows)


@pytest.mark.parametrize("started", [True, False])
def test_only_two_files_can_be_written_in_the_strict_container(cfg, tmp_path, monkeypatch, started):
    seen = []
    runner = PodmanWslRunner(cfg.with_overrides({"sandbox": {"work_dir": str(tmp_path / "sbx")}}), strict=True)

    def wsl(args, timeout):
        out = next((tmp_path / "sbx").glob("*/out"))
        seen.append((args, json.loads((out.parent / "ctl" / "run.json").read_text(encoding="utf-8"))))
        return subprocess.CompletedProcess(args, 125, b"fred-start\n" if started else b"", b"non")
    monkeypatch.setattr(runner, "_wsl", wsl)
    res = runner.run(["python", "driver.py"], tmp_path, ".", 10)
    cmd, ctl = seen[0]
    assert [a.rsplit(":", 2)[1] for a in cmd if a.endswith(":rw")] == ["/fred-out/stdout.txt", "/fred-out/stderr.txt"]
    assert "--read-only-tmpfs=false" in cmd                       # sinon /run, /var/tmp et /dev/shm restent inscriptibles
    assert ctl["sealed"] is True and res.exit_code == (125 if started else None) and bool(res.error) != started


def test_a_program_that_erases_its_output_did_run(cfg, tmp_path, monkeypatch):
    """Hors compétences aussi : effacer stdout.txt ne transforme plus un échec en panne de la sandbox."""
    runner, seen = PodmanWslRunner(cfg.with_overrides({"sandbox": {"work_dir": str(tmp_path / "sbx")}})), []
    monkeypatch.setattr(runner, "_wsl", lambda args, timeout: seen.extend(args) or subprocess.CompletedProcess(args, 1, b"fred-start\n", b""))
    res = runner.run(["python", "x.py"], tmp_path, ".", 10)
    assert (res.exit_code, res.error) == (1, None) and not any("read-only-tmpfs" in a for a in seen)


def test_the_entry_point_seals_then_says_so_then_closes_the_pipe():
    """L'ordre compte : verrou, témoin, puis fermeture du tube ; sinon le programme pourrait écrire ou effacer le témoin."""
    for path in ("src/fred/sandbox/entry.py", "../fred-supervisor/src/fred_supervisor/container/start.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        steps = [text.index(x) for x in ("RLIMIT_AS", "seal.close()", 'os.write(1, b"fred-start', "os.dup2(target, fd)", "os.exec")]
        assert steps == sorted(steps), path
