"""Compétences (phase 7, §6.11 ; cadrage §10) — `SkillBuilder`.

Une compétence est un **calcul pur** : une entrée, une sortie, sans réseau, sans fichier, sans secret. Son parcours est
celui de toute modification de Fred :

1. **proposer** : description, schémas d'entrée et de sortie, cas d'essai. La base les fige avant toute ligne de code ;
2. **développer** : le code passe un contrôle statique, puis deux exécutions en sandbox (les cas, et des entrées tirées au
   hasard dans le schéma). Chaque entrée a son conteneur, exactement comme à l'usage : le code ne peut pas reconnaître un essai
   pour s'y tenir bien. La base compare et rend le verdict : cinq échecs au plus ;
3. **soumettre** : un essai réussi fige la version. Le superviseur la réévalue avec ses propres programmes, et lui seul (ou
   le propriétaire) la met en service ;
4. **utiliser** : toujours en sandbox, chaque sortie relue contre le schéma ; trop d'échecs, et la base la suspend.

Le contrôle statique écarte ce qui n'est pas un calcul ; il n'est pas une barrière. La barrière est la sandbox, et son
isolement est prouvé avant de servir : `probe.py` tente d'en sortir, et une seule tentative réussie bloque tout.
"""

from __future__ import annotations

import ast
import importlib
import json
import random
import re
import shutil
import string
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import psycopg

from .. import journal
from ..contracts import ActorContext
from ..core import guards
from ..db import jsonb
from ..settings import HOME, Config
from ..tools.web import wrap_untrusted

HERE = Path(__file__).resolve().parent
RANKS = {"none": 0, "container": 1, "gvisor": 2}
LEVEL_FR = {"none": "non prouvé", "container": "conteneur", "gvisor": "gVisor"}
STATE_FR = {"draft": "en cours d'écriture", "submitted": "soumise au superviseur", "abandoned": "abandonnée",
            "withdrawn": "retirée avant service"}
BUILD_FR = {"testing": "essais en cours", "refused": "refusé au contrôle statique", "failed": "essais en échec",
            "passed": "essais réussis", "error": "essais interrompus"}
HIDDEN = "détail non montré : il vient d'une lecture externe (read_skill le rend, balisé)"

MODULES = frozenset({
    "base64", "bisect", "calendar", "collections", "collections.abc", "copy", "dataclasses", "datetime", "decimal", "difflib", "enum", "fractions",
    "functools", "hashlib", "heapq", "html", "itertools", "json", "math", "numbers", "operator", "re", "statistics", "string",
    "textwrap", "typing", "unicodedata"})
FORBIDDEN = frozenset({
    "open", "exec", "eval", "compile", "input", "print", "globals", "locals", "vars", "dir", "getattr", "setattr", "delattr",
    "breakpoint", "exit", "quit", "help", "memoryview", "id", "hash", "object", "type"})
# ce qui mène hors du calcul sans rien importer : cadres d'exécution, accès par un nom calculé, texte évalué
REACH = frozenset({
    "gi_frame", "gi_yieldfrom", "cr_frame", "ag_frame", "tb_frame", "tb_next", "f_back", "f_builtins", "f_code", "f_globals", "f_locals",
    "attrgetter", "methodcaller", "Formatter", "get_type_hints", "ForwardRef", "evaluate_forward_ref"})
CLOCK = frozenset({"now", "utcnow", "today"})
NAMEDTUPLE = frozenset({"_asdict", "_replace", "_fields", "_make"})         # publics malgré leur nom
# ce qui ferait lire autre chose que ce qui est écrit : commandes de terminal, sens de lecture, caractères invisibles
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


class SkillError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Contrôle statique
# ---------------------------------------------------------------------------

@lru_cache
def public(module: str) -> frozenset[str]:
    """Noms qu'un module offre lui-même ; `json.codecs` ou `statistics.sys` n'en sont pas : ils mènent aux fichiers et au système."""
    m = importlib.import_module(module)
    names = getattr(m, "__all__", None) or [n for n in vars(m) if not n.startswith("_")]
    return frozenset(n for n in names if not isinstance(getattr(m, n, None), ModuleType)) | ({"abc"} if module == "collections" else frozenset())


def shown(text: Any) -> str:
    """Texte venu du modèle ou du code, avant affichage dans un terminal : une seule ligne, sans commande cachée."""
    return UNSEEN.sub(lambda m: f"<{ord(m[0]):02x}>", re.sub(r"\s*\n\s*", " ", str(text)))


def findings(code: str) -> list[str]:
    """Ce qui empêche ce code d'être un calcul pur ; vide s'il peut être essayé."""
    try:
        tree = ast.parse(code)
        nodes = list(ast.walk(tree))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return [f"ligne {getattr(exc, 'lineno', None) or 1} : code illisible ({type(exc).__name__})"]
    out: list[tuple[int, str]] = [(code.count("\n", 0, m.start()) + 1, "caractère invisible ou de contrôle") for m in UNSEEN.finditer(code)]
    entry = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run"]
    if len(entry) != 1 or isinstance(entry[0], ast.AsyncFunctionDef):
        out.append((1, "une fonction run(entree), et une seule, au premier niveau"))
    else:
        a = entry[0].args
        if len(a.posonlyargs + a.args) != 1 or a.vararg or a.kwarg or a.kwonlyargs or entry[0].decorator_list:
            out.append((entry[0].lineno, "run reçoit un seul argument, l'entrée, et n'a pas de décorateur"))
    modules = {(a.asname or a.name).split(".")[0]: a.name if a.asname else a.name.split(".")[0]
               for n in nodes if isinstance(n, ast.Import) for a in n.names if a.name in MODULES}
    held = {id(n.value) for n in nodes if isinstance(n, ast.Attribute)}
    for n in nodes:
        line = getattr(n, "lineno", 1)
        if isinstance(n, ast.Name) and n.id in modules and id(n) not in held and isinstance(n.ctx, ast.Load):
            out.append((line, f"module employé comme une valeur : {n.id}"))
        if isinstance(n, ast.Import):
            out += [(line, f"import refusé : {a.name}") for a in n.names if a.name not in MODULES]
        elif isinstance(n, ast.ImportFrom):
            if n.module == "__future__" and [a.name for a in n.names] == ["annotations"]:
                continue
            if n.level or n.module not in MODULES or any(a.name == "*" for a in n.names):
                out.append((line, f"import refusé : {'.' * n.level}{n.module or ''}"))
            else:
                out += [(line, f"nom refusé : {n.module}.{a.name}") for a in n.names if a.name in REACH or a.name not in public(n.module)]
            out += [(line, f"nom réservé : {a.name}") for a in n.names if a.name.startswith("_")]
        elif isinstance(n, ast.Name) and (n.id in FORBIDDEN or n.id.startswith("__")):
            out.append((line, f"nom refusé : {n.id}"))
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("_") and n.attr not in NAMEDTUPLE | {"__init__"} and not (isinstance(n.value, ast.Name) and n.value.id == "self"
                                                                         and not n.attr.startswith("__")):
                out.append((line, f"attribut réservé : {n.attr}"))
            elif n.attr in CLOCK:
                out.append((line, f"dépend de l'heure : {n.attr}"))
            elif n.attr in REACH or (isinstance(n.value, ast.Name) and n.value.id in modules and n.attr not in public(modules[n.value.id])):
                out.append((line, f"attribut refusé : {n.attr}"))
        elif isinstance(n, ast.MatchClass) and any(a.startswith("_") or a in REACH for a in n.kwd_attrs):
            out.append((line, "attribut réservé dans un « case »"))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and "__" in n.value:
            out.append((line, "texte contenant « __ »"))
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            out.append((line, "état gardé d'un appel à l'autre (global, nonlocal)"))
        elif isinstance(n, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            out.append((line, "code asynchrone"))
    return [f"ligne {line} : {what}" for line, what in sorted(set(out))][:20]


# ---------------------------------------------------------------------------
# Entrées tirées au hasard dans un schéma
# ---------------------------------------------------------------------------

LETTERS = string.ascii_letters + string.digits + " .,;:-_/'\"\n\té€ç中😀"


def sample(schema: dict[str, Any], rng: random.Random, room: list[int] | None = None) -> Any:
    """Une valeur conforme, bornes et cas limites compris (la base la revérifie avant l'essai). `room` : place qui reste,
    en caractères ; épuisée, tout prend sa taille minimale, que la base borne elle aussi."""
    kind = schema["type"]
    room = [5000] if room is None else room
    room[0] -= 5
    if kind == "object":
        required = schema.get("required", [])
        return {k: sample(v, rng, room) for k, v in schema["properties"].items() if k in required or (rng.random() < 0.6 and room[0] > 0)}
    if kind == "array":
        low = int(schema.get("minItems", 0))
        high = min(int(schema["maxItems"]), low + 6) if room[0] > 0 else low
        return [sample(schema["items"], rng, room) for _ in range(rng.randint(low, high))]
    if kind == "boolean":
        return rng.random() < 0.5
    if "enum" in schema:
        return rng.choice(schema["enum"])
    if kind == "string":
        low = int(schema.get("minLength", 0))
        size = rng.choice([low, rng.randint(low, min(int(schema.get("maxLength", low + 30)), low + 30))]) if room[0] > 0 else low
        room[0] -= size
        return "".join(rng.choice(LETTERS) for _ in range(size))
    low, high = schema.get("minimum"), schema.get("maximum")
    low = low if low is not None else min(-1000, (high or 0) - 1000)
    high = high if high is not None else max(1000, low + 1000)
    if kind == "integer":
        low, high = -int(-low // 1), int(high // 1)
        return rng.choice([low, high, min(max(0, low), high), rng.randint(low, high), rng.randint(low, high)])
    return rng.choice([low, high, min(max(0, low), high), min(max(round(rng.uniform(low, high), rng.randint(0, 6)), low), high)])


# ---------------------------------------------------------------------------
# Cycle de vie
# ---------------------------------------------------------------------------

def _message(exc: psycopg.errors.RaiseException) -> str:
    return exc.diag.message_primary or str(exc)


class SkillBuilder:
    """Le LLM fournit le cahier des charges et le code ; le noyau exécute, la base juge."""

    def __init__(self, conn: psycopg.Connection, cfg: Config, sandbox: Any = None, cycle_id: UUID | None = None,
                 rng: random.Random | None = None):
        self.conn, self.cfg, self.sandbox, self.cycle_id = conn, cfg, sandbox, cycle_id
        self.rng = rng or random.SystemRandom()
        self.settings = cfg.section("skills")

    def _emit(self, actor: ActorContext, kind: str, payload: dict[str, Any]) -> None:
        journal.emit(self.conn, kind, payload, actor="tool", task_id=actor.task_id, root_task_id=actor.root_task_id,
                     trace_id=actor.trace_id)

    def _call(self, sql: str, params: tuple[Any, ...]) -> Any:
        """Appelle une fonction de la base ; son refus devient une erreur de compétence."""
        try:
            return next(iter(self.conn.execute(sql, params).fetchone().values()))
        except psycopg.errors.RaiseException as exc:
            raise SkillError("refused", _message(exc)) from exc

    # --- 1. proposer ---------------------------------------------------------------------------------------------

    def propose(self, actor: ActorContext, spec: dict[str, Any], external: bool) -> dict[str, Any]:
        version = self._call("SELECT skill_open(%s, %s, %s)", (self.cycle_id, jsonb(spec), external))
        row = self.conn.execute("SELECT id, name, number, untrusted FROM skill_versions WHERE id = %s", (version,)).fetchone()
        self._emit(actor, "skill_proposed", {"version_id": version, "name": row["name"], "number": row["number"],
                                             "cases": len(spec["cases"])})
        return row

    # --- isolement -----------------------------------------------------------------------------------------------

    def _launch(self, argv: list[str], files: dict[str, str | Path], timeout: int) -> Any:
        """Lance un programme dans la sandbox, dans un dossier neuf qui ne contient que ce qu'on lui donne."""
        folder = work_dir(self.cfg) / uuid4().hex[:12]
        folder.mkdir(parents=True)
        try:
            for name, content in files.items():
                if isinstance(content, Path):
                    shutil.copyfile(content, folder / name)
                else:
                    (folder / name).write_text(content, encoding="utf-8", newline="\n")
            return self.sandbox.run(argv, folder, ".", timeout)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def isolation(self, actor: ActorContext) -> UUID:
        """Contrôle d'isolement encore valable, ou nouvelles tentatives d'évasion ; refuse si une seule réussit."""
        conn, runner = self.conn, self.sandbox
        need = str(self.settings.get("isolation", "gvisor"))
        row = conn.execute(
            """SELECT id, level, escaped, created_at > now() - make_interval(hours => owner_setting_int('skill_isolation_hours', 24))
                 AS recent FROM isolation_checks WHERE (runner, image, runtime) = (%s, %s, %s) ORDER BY created_at DESC LIMIT 1""",
            (runner.name, runner.image, runner.runtime)).fetchone()
        if not row or not row["recent"] or RANKS[row["level"]] < RANKS.get(need, 2):
            s = self.cfg.section("sandbox")
            res = self._launch(["python", "probe.py", str(s.get("memory_mb", 512))],
                               {"probe.py": HERE / "probe.py"}, int(self.settings.get("timeout_seconds", 30)))
            if res.error:
                raise SkillError("sandbox_error", res.error)
            attempts, gvisor = read_probe(res.stdout)
            check = self._call("SELECT isolation_record(%s, %s, %s, %s, %s)",
                               (runner.name, runner.image, runner.runtime, jsonb(attempts), bool(runner.runtime) and gvisor))
            row = conn.execute("SELECT id, level, escaped FROM isolation_checks WHERE id = %s", (check,)).fetchone()
            self._emit(actor, "isolation_checked", {"check_id": row["id"], "level": row["level"], "escaped": row["escaped"]})
        if row["escaped"]:
            guards.alert(conn, self.cfg, f"Sandbox des compétences : tentative(s) d'évasion non bloquée(s) ({', '.join(row['escaped'])}). "
                                         "Aucune compétence ne sera exécutée tant qu'elles ne le sont pas toutes.")
            raise SkillError("isolation", f"isolement non prouvé : {', '.join(row['escaped'])}")
        if RANKS[row["level"]] < RANKS.get(need, 2):
            guards.alert(conn, self.cfg, f"Compétences : isolement « {LEVEL_FR[row['level']]} », alors que [skills] isolation exige "
                                         f"« {LEVEL_FR.get(need, need)} ». Installez gVisor dans la distribution de la sandbox.")
            raise SkillError("isolation", f"isolement {LEVEL_FR[row['level']]}, il faut {LEVEL_FR.get(need, need)}")
        return row["id"]

    # --- 2. développer -------------------------------------------------------------------------------------------

    def _each(self, kind: str, code: str, inputs: list[Any]) -> dict[str, Any]:
        """Un conteneur par entrée, qui ne reçoit qu'elle : un essai et une utilisation se ressemblent en tout point. Rend la
        sortie comme la base la lit : une ligne d'annonce, puis une réponse par entrée, jusqu'à la première qui manque.

        Avant chaque conteneur, la base redit si Fred peut encore en lancer. Arrêtée par elle ou par la durée totale (mise en
        veille, PC chargé), la série est interrompue : elle ne dit rien du code. Un délai dépassé sans même l'annonce non plus,
        une fois : relancée, l'entrée qui se tait encore vaut un échec, car un programme peut effacer sa ligne et attendre."""
        limit, total = int(self.settings.get("timeout_seconds", 30)), int(self.settings.get("max_total_seconds", 240))
        start, got, running, down, stop = time.monotonic(), {}, {}, None, False
        todo, again = deque(range(len(inputs))), set()

        def one(value: Any) -> Any:
            return self._launch(["python", "driver.py"], {"driver.py": HERE / "driver.py", "skill.py": code,
                                                          "inputs.json": json.dumps([value])}, limit)
        with ThreadPoolExecutor(int(self.settings.get("parallel", 3))) as pool:
            while running or (todo and not stop):
                while todo and not stop and len(running) < int(self.settings.get("parallel", 3)):
                    down = self._call("SELECT skill_halted(%s)", (kind,)) or (
                        f"durée totale dépassée ({total} s pour toute la série)" if time.monotonic() - start > total else None)
                    if down:
                        stop = True
                    else:
                        n = todo.popleft()
                        running[pool.submit(one, inputs[n])] = n
                for f in wait(running, return_when=FIRST_COMPLETED).done:
                    n, res = running.pop(f), f.result()
                    if res.timed_out and not res.error and n not in again and not _text(res.stdout).startswith("fred-skill\n"):
                        again.add(n)
                        todo.appendleft(n)
                        continue
                    got[n] = res
                    stop = stop or bool(res.error or res.timed_out)      # inutile d'attendre autant à chaque entrée
        lines, out = ["fred-skill"], {"exit_code": None, "timed_out": False, "stderr": "", "down": None}
        for n in range(len(inputs)):
            if n not in got:
                out["down"] = down or "délai dépassé avant le début du programme"      # la série s'est arrêtée avant sa seconde chance
                break
            res = got[n]
            _, *answers = _text(res.stdout).rstrip("\n").split("\n")
            out.update(exit_code=res.exit_code, timed_out=res.timed_out, stderr=out["stderr"] or _text(res.stderr),
                       down=_text(res.error) if res.error else None)
            if out["down"] or res.timed_out or not answers:
                break
            lines.append(answers[0] if len(answers) == 1 else json.dumps({"error": f"{len(answers)} réponses pour une entrée"}))
        return {**out, "stdout": "\n".join(lines), "duration_ms": int((time.monotonic() - start) * 1000)}

    def _run(self, build: UUID, code: str, kind: str, inputs: list[Any], check: UUID, execution: UUID | None,
             external: bool) -> dict[str, Any]:
        run = self._call("SELECT skill_run_start(%s, %s, %s, %s, %s, %s, %s)",
                         (self.cycle_id, build, kind, jsonb(inputs), check, execution, external))
        r = {"exit_code": None, "timed_out": False, "duration_ms": 0, "stdout": "", "stderr": "", "down": "exécution interrompue"}
        try:
            r = self._each(kind, code, inputs)
        finally:
            out = self._call("SELECT skill_run_finish(%s, %s, %s, %s, %s, %s, %s)",
                             (run, r["exit_code"], r["timed_out"], r["duration_ms"], r["stdout"], r["stderr"], r["down"]))
        return {"run_id": run, **out}

    def build(self, actor: ActorContext, name: str, code: str, external: bool, execution: UUID | None = None) -> dict[str, Any]:
        conn, code = self.conn, code.replace("\r\n", "\n")
        v = conn.execute("SELECT * FROM skill_versions WHERE name = %s AND task_id = %s AND state = 'draft'",
                         (name, actor.task_id)).fetchone()
        if not v:
            raise SkillError("not_found", f"aucune version de {name} en cours d'écriture dans cette tâche (propose_skill)")
        wrong = findings(code)
        check = None if wrong else self.isolation(actor)
        build = self._call("SELECT skill_build_open(%s, %s, %s, %s, %s)", (self.cycle_id, v["id"], code, jsonb(wrong), external))
        if wrong:
            result = {"status": "refused", "reason": "refusé au contrôle statique", "findings": wrong}
        else:
            inputs = [c["input"] for c in v["cases"]] + [sample(v["input_schema"], self.rng)
                                                          for _ in range(int(self.settings.get("random_inputs", 12)))]
            for batch in (inputs, inputs[::-1]):
                if self._run(build, code, "test", batch, check, execution, external)["outcome"] == "error":
                    break                                            # panne de la sandbox : inutile d'insister
            result = self._call("SELECT skill_build_finish(%s)", (build,))
        row = conn.execute("""SELECT v.state, b.number, b.code_hash, b.untrusted OR v.untrusted AS untrusted FROM skill_builds b
                              JOIN skill_versions v ON v.id = b.version_id WHERE b.id = %s""", (build,)).fetchone()
        self._emit(actor, "skill_built", {"build_id": build, "name": name, "number": v["number"], "build": row["number"],
                                          "status": result["status"]})
        if row["state"] == "submitted":
            guards.alert(conn, self.cfg, f"Compétence {name} v{v['number']} soumise : fred-admin skill evaluate {str(v['id'])[:8]}",
                         ref_id=v["id"], kind="result")
        return {**result, "build": row["number"], "state": STATE_FR[row["state"]], "version_id": v["id"], "number": v["number"],
                "code_hash": row["code_hash"], "untrusted": row["untrusted"]}

    # --- 4. utiliser ---------------------------------------------------------------------------------------------

    def use(self, actor: ActorContext, name: str, value: Any, external: bool, execution: UUID | None = None) -> dict[str, Any]:
        s = self.conn.execute("SELECT * FROM skills_active WHERE name = %s", (name,)).fetchone()
        if not s:
            raise SkillError("not_active", f"aucune compétence {name} en service")
        why = self.conn.execute("SELECT skill_value_error(%s, %s) AS why", (jsonb(s["input_schema"]), jsonb(value))).fetchone()["why"]
        if why:                                                       # avant toute exécution : ce n'est pas un échec de la compétence
            raise SkillError("invalid_input", f"entrée refusée par le schéma : {why}")
        out = self._run(s["build_id"], s["code"], "use", [value], self.isolation(actor), execution, external)
        self._emit(actor, "skill_used", {"name": name, "number": s["number"], "run_id": out["run_id"], "outcome": out["outcome"]})
        if out["suspended"]:
            self._emit(actor, "skill_suspended", {"name": name, "number": s["number"]})
            guards.alert(self.conn, self.cfg, f"Compétence {name} v{s['number']} suspendue après trop d'échecs. Dernier : {out['reason']}"
                         if not s["untrusted"] and not external else f"Compétence {name} v{s['number']} suspendue après trop d'échecs.")
        return {**out, "number": s["number"], "untrusted": s["untrusted"] or external}

    def retire(self, actor: ActorContext, name: str, reason: str) -> int:
        ended = self._call("SELECT skill_retire(%s, %s, %s)", (self.cycle_id, name, reason))
        self._emit(actor, "skill_retired", {"name": name, "was_active": bool(ended)})
        return ended


def _text(output: str | None) -> str:
    return (output or "").replace("\x00", "\ufffd")


def read_probe(stdout: str) -> tuple[dict[str, Any], bool]:
    """Compte rendu des tentatives d'évasion ; illisible, il ne prouve rien (la base les compte toutes comme réussies)."""
    try:
        report = json.loads(_text(stdout).strip().splitlines()[-1])
        return dict(report["attempts"]), report["gvisor"] is True
    except (IndexError, ValueError, KeyError, TypeError):
        return {}, False


def work_dir(cfg: Config) -> Path:
    base = Path(cfg.section("sandbox").get("work_dir", "var/sandbox"))
    return (base if base.is_absolute() else HOME / base) / "skills"


def recover(conn: psycopg.Connection) -> int:
    """Exécutions et essais interrompus avec leur cycle (crash) : clos, sans rien dire du code."""
    n = 0
    for sql, close in (
            ("""SELECT r.id, r.task_id FROM skill_runs r JOIN cycles c ON c.id = r.cycle_id
                WHERE r.finished_at IS NULL AND c.ended_at IS NOT NULL""",
             "SELECT skill_run_finish(%s, NULL, false, 0, '', '', 'exécution interrompue par un crash')"),
            ("""SELECT b.id, c.task_id FROM skill_builds b JOIN cycles c ON c.id = b.cycle_id
                WHERE b.status = 'testing' AND c.ended_at IS NOT NULL""", "SELECT skill_build_finish(%s)")):
        for r in conn.execute(sql).fetchall():
            try:
                conn.execute(close, (r["id"],))
            except psycopg.errors.RaiseException:                    # un autre worker vient de le clore
                continue
            journal.emit(conn, "skill_run_recovered", {"id": r["id"]}, task_id=r["task_id"])
            n += 1
    return n


# ---------------------------------------------------------------------------
# Lectures
# ---------------------------------------------------------------------------

CONTEXT_SKILLS = 12


def tools_shown(conn: psycopg.Connection, task_id: UUID) -> set[str]:
    """Outils utiles à cette tâche : les définitions sont payées à chaque appel."""
    r = conn.execute("""SELECT EXISTS (SELECT 1 FROM skill_versions WHERE task_id = %s AND state = 'draft') AS draft,
                               EXISTS (SELECT 1 FROM skills_active) AS active,
                               EXISTS (SELECT 1 FROM skill_versions WHERE state = 'submitted') AS submitted""", (task_id,)).fetchone()
    return {"propose_skill"} | ({"build_skill"} if r["draft"] else set()) | ({"use_skill"} if r["active"] else set()) \
        | ({"read_skill", "retire_skill"} if any(r.values()) else set())


def for_context(conn: psycopg.Connection, task_id: UUID) -> dict[str, Any]:
    """Compétences en service, et celles que la tâche écrit. Une description en service a été acceptée par le propriétaire
    quand elle vient d'une lecture externe ; celle d'un brouillon n'est montrée que par read_skill."""
    out: dict[str, Any] = {}
    active = conn.execute("SELECT name, number, description, input_schema, untrusted FROM skills_active ORDER BY active_from DESC LIMIT %s",
                          (CONTEXT_SKILLS + 1,)).fetchall()
    if active:
        out["active"] = [{"name": s["name"], "version": s["number"], "description": s["description"],
                          "input_schema": s["input_schema"] if len(json.dumps(s["input_schema"])) <= 800 else "voir read_skill"}
                         for s in active[:CONTEXT_SKILLS]]
        if len(active) > CONTEXT_SKILLS:
            out["more"] = "d'autres compétences sont en service (read_skill sans nom les liste)"
    mine = conn.execute(
        """SELECT v.name, v.number, v.state, v.untrusted OR coalesce(b.untrusted, false) AS untrusted, b.number AS build, b.status, b.reason,
                  EXISTS (SELECT 1 FROM skill_releases r WHERE r.version_id = v.id AND r.active_to IS NULL) AS active
           FROM skill_versions v LEFT JOIN LATERAL (SELECT * FROM skill_builds x WHERE x.version_id = v.id ORDER BY number DESC LIMIT 1) b ON true
           WHERE v.task_id = %s ORDER BY v.created_at DESC LIMIT 5""", (task_id,)).fetchall()
    if mine:
        out["written_by_this_task"] = [
            {"name": m["name"], "version": m["number"], "state": "en service" if m["active"] else STATE_FR[m["state"]],
             **({"last_build": {"number": m["build"], "status": BUILD_FR[m["status"]],
                                "reason": HIDDEN if m["untrusted"] and m["reason"] else m["reason"]}} if m["build"] else {})} for m in mine]
    return out


def detail(conn: psycopg.Connection, name: str, number: int | None = None) -> dict[str, Any] | None:
    """Une version d'une compétence, à défaut celle en service, à défaut la dernière : cahier des charges, dernier code et ce que
    ses essais ont donné."""
    v = conn.execute("""SELECT v.*, EXISTS (SELECT 1 FROM skill_releases r WHERE r.version_id = v.id AND r.active_to IS NULL) AS active
                        FROM skill_versions v WHERE v.name = %(n)s AND (%(v)s::int IS NULL OR v.number = %(v)s)
                        ORDER BY active DESC, v.number DESC LIMIT 1""", {"n": name, "v": number}).fetchone()
    if not v:
        return None
    last = conn.execute("SELECT number, state FROM skill_versions WHERE name = %s ORDER BY number DESC LIMIT 1", (name,)).fetchone()
    b = conn.execute("SELECT * FROM skill_builds WHERE version_id = %s ORDER BY number DESC LIMIT 1", (v["id"],)).fetchone()
    e = conn.execute("SELECT verdict, reasons FROM skill_evaluations WHERE version_id = %s ORDER BY created_at DESC LIMIT 1",
                     (v["id"],)).fetchone()
    external = v["untrusted"] or bool(b and b["untrusted"])
    cases = v["cases"]
    while len(json.dumps(cases)) > 8000 and len(cases) > 1:
        cases = cases[:-1]
    text = {"description": v["description"], "need": v["need"], "input_schema": v["input_schema"], "output_schema": v["output_schema"],
            "cases": cases, **({"cases_not_shown": len(v["cases"]) - len(cases)} if len(cases) < len(v["cases"]) else {}),
            **({"code": b["code"], "findings": b["findings"], "reason": b["reason"]} if b else {}),
            **({"evaluation_reasons": e["reasons"]} if e else {})}          # peuvent citer ce que le code a affiché
    return {"name": v["name"], "version": v["number"], "state": "en service" if v["active"] else STATE_FR[v["state"]],
            "build": b and {"number": b["number"], "status": BUILD_FR[b["status"]]}, "evaluation": e and e["verdict"], "untrusted": external,
            **({"newer_version": {"version": last["number"], "state": STATE_FR[last["state"]]}} if last["number"] > v["number"] else {}),
            "content": wrap_untrusted(json.dumps(text, ensure_ascii=False)) if external else text}


def for_verifier(conn: psycopg.Connection, task_id: UUID) -> list[dict[str, Any]]:
    """État réel, d'après la base, des compétences écrites par la tâche : « soumise » n'est pas « en service »."""
    return [{"name": s["name"], "version": s["number"], "state": "en service" if s["active"] else STATE_FR[s["state"]],
             "builds": s["builds"], "last_build": BUILD_FR.get(s["status"])} for s in conn.execute(
        """SELECT v.name, v.number, v.state, (SELECT count(*) FROM skill_builds b WHERE b.version_id = v.id) AS builds,
                  (SELECT status FROM skill_builds b WHERE b.version_id = v.id ORDER BY number DESC LIMIT 1) AS status,
                  EXISTS (SELECT 1 FROM skill_releases r WHERE r.version_id = v.id AND r.active_to IS NULL) AS active
           FROM skill_versions v WHERE v.task_id = %s ORDER BY v.created_at DESC LIMIT 5""", (task_id,)).fetchall()]


def overview(conn: psycopg.Connection, limit: int = 40) -> dict[str, Any]:
    """Vue du propriétaire : versions, essais, évaluations, mises en service, usage et dernier contrôle d'isolement."""
    versions = conn.execute(
        """SELECT v.id, v.name, v.number, v.description, v.need, v.input_schema, v.output_schema, v.cases, v.state, v.created_at,
                  v.untrusted OR coalesce(b.untrusted, false) AS untrusted, b.code, b.code_hash, b.status AS build_status, b.reason AS build_reason,
                  b.findings, b.number AS builds, t.title AS task, e.verdict, e.reasons, e.isolation,
                  r.id IS NOT NULL AS active, l.ended, l.ended_by, l.reason AS end_reason, l.active_from, l.active_to, l.decided_by,
                  u.uses, u.failures, u.last_use
           FROM skill_versions v JOIN tasks t ON t.id = v.task_id
           LEFT JOIN LATERAL (SELECT * FROM skill_builds x WHERE x.version_id = v.id ORDER BY number DESC LIMIT 1) b ON true
           LEFT JOIN LATERAL (SELECT * FROM skill_evaluations x WHERE x.version_id = v.id ORDER BY created_at DESC LIMIT 1) e ON true
           LEFT JOIN LATERAL (SELECT * FROM skill_releases x WHERE x.version_id = v.id ORDER BY active_from DESC LIMIT 1) l ON true
           LEFT JOIN skill_releases r ON r.version_id = v.id AND r.active_to IS NULL
           LEFT JOIN LATERAL (SELECT count(*) AS uses, count(*) FILTER (WHERE outcome = 'failed') AS failures, max(started_at) AS last_use
                              FROM skill_runs x WHERE x.build_id = v.build_id AND x.kind = 'use') u ON true
           ORDER BY r.id IS NULL, v.created_at DESC LIMIT %s""", (limit,)).fetchall()
    check = conn.execute("SELECT runner, runtime, level, escaped, attempts, created_at FROM isolation_checks ORDER BY created_at DESC LIMIT 1").fetchone()
    return {"versions": versions, "isolation": check}
