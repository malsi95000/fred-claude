"""Compétences écrites par Fred (phase 7, §6.11) : évaluation indépendante, mise en service, retrait.

Fred décrit une compétence, l'écrit et l'essaie ; ses résultats sont des données non fiables. Le superviseur relit le code et
le cahier des charges dans la base, recalcule les empreintes, puis exécute le code avec SES programmes (`container/`), dans
son conteneur, sur les cas et sur des entrées qu'il tire lui-même. Avant cela, il éprouve l'isolement du conteneur : une
seule tentative d'évasion réussie, et rien n'est exécuté.

Mise en service : par le propriétaire, ou par le superviseur seul après calibration (D19) et isolement vérifié, comme pour le
code de Fred. Une compétence conçue après la lecture d'un contenu externe attend toujours le propriétaire.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import math
import random
import re
import secrets
import subprocess
import tempfile
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg

from . import autodeploy, deploy, evaluate, registry
from .db import jsonb
from .performance import to_wsl
from .settings import Settings

PROGRAMS = Path(__file__).resolve().parent / "container"
ATTEMPTS = ("reseau", "ecriture", "fichiers_hote", "moteur_conteneurs", "secrets", "administrateur", "montage", "materiel", "noyau",
            "processus_hote", "memoire", "processus")
MODULES = {"base64", "bisect", "calendar", "collections", "collections.abc", "copy", "dataclasses", "datetime", "decimal", "difflib", "enum", "fractions",
           "functools", "hashlib", "heapq", "html", "itertools", "json", "math", "numbers", "operator", "re", "statistics", "string",
           "textwrap", "typing", "unicodedata"}
NAMES = {"open", "exec", "eval", "compile", "input", "globals", "locals", "vars", "getattr", "setattr", "delattr", "breakpoint",
         "memoryview", "type", "object"}
# ce qui mène hors du calcul sans rien importer : cadres d'exécution, accès par un nom calculé, texte évalué
REACH = {
    "gi_frame", "gi_yieldfrom", "cr_frame", "ag_frame", "tb_frame", "tb_next", "f_back", "f_builtins", "f_code", "f_globals", "f_locals",
    "attrgetter", "methodcaller", "Formatter", "get_type_hints", "ForwardRef", "evaluate_forward_ref"}
MEMORY_MB, PROCESSES, TIMEOUT_S, OUTPUT = 512, 256, 30, 400_000
PARALLEL = 3                                  # conteneurs lancés en même temps, un par entrée
RANDOM_INPUTS = 25
ATTEMPTS_PER_VERSION = 3
ROUND_S = 300                                 # au-delà, la ronde n'entame plus d'évaluation : la santé de Fred attend
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


class SkillError(Exception):
    pass


class Unavailable(SkillError):
    """Conteneur absent, en panne ou mal isolé : la même cause vaut pour toutes les compétences."""


def shown(text: Any) -> str:
    """Texte venu de Fred, avant affichage : une seule ligne, sans commande cachée. Un retour à la ligne ou une commande de
    terminal lui permettrait d'imiter une ligne du superviseur, ou d'effacer celle que vous devez lire."""
    return UNSEEN.sub(lambda m: f"<{ord(m[0]):02x}>", re.sub(r"\s*\n\s*", " ", str(text)))


def margin(code: str) -> str:
    """Du code sur plusieurs lignes, chacune marquée : aucune ne peut passer pour une ligne du superviseur."""
    return "\n".join(f"  | {UNSEEN.sub(lambda m: f'<{ord(m[0]):02x}>', line)}" for line in code.split("\n"))


def installed(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT to_regclass('public.skill_versions') IS NOT NULL AS ok").fetchone()["ok"]


# ---------------------------------------------------------------------------
# Conteneur du superviseur
# ---------------------------------------------------------------------------

class SkillRunner:
    """Un conteneur par exécution, sans réseau, tout en lecture seule, dans gVisor quand il est installé."""

    def __init__(self, s: Settings):
        self.distro, self.image, self.runtime = s.check_distro, s.check_image, s.check_runtime
        self.flags = s.check_runtime_flags
        self._state: tuple[bool, str] | None = None

    def _wsl(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["wsl.exe", "-d", self.distro, "-e", *args], capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)

    def available(self) -> tuple[bool, str]:
        if self._state is None:
            try:
                if self._wsl(["podman", "--log-level=error", "image", "exists", self.image], timeout=90).returncode:
                    self._state = (False, f"image {self.image} absente de {self.distro}")
                elif self.runtime and self._wsl(["test", "-x", self.runtime], timeout=90).returncode:
                    self._state = (False, f"{self.runtime} absent de {self.distro}")
                else:
                    self._state = (True, "prêt")
            except (OSError, subprocess.TimeoutExpired) as exc:
                self._state = (False, f"WSL ou podman indisponible : {exc}")
        return self._state

    def run(self, argv: list[str], folder: Path, out: Path) -> dict[str, Any]:
        """`out` : seul fichier inscriptible, borné par fsize. « fred-start », dans le tube de podman, dit que le programme a
        démarré ; ensuite, un délai dépassé ou un code de sortie (125 compris) est le sien, jamais une panne."""
        isolate = [f"--runtime={self.runtime}", *(f"--runtime-flag={f}" for f in self.flags)] if self.runtime else []
        cmd = ["podman", "--cgroup-manager=cgroupfs", "--log-level=error", *isolate, "run", "--rm", "--network=none", "--read-only", "--read-only-tmpfs=false",
               "--cap-drop=all", "--security-opt=no-new-privileges", "--userns=keep-id", "--pull=never",
               "--ulimit", f"nproc={PROCESSES}:{PROCESSES}", "--ulimit", "nofile=256:256", "--ulimit", "fsize=1048576:1048576",
               "--ulimit", f"cpu={TIMEOUT_S}:{TIMEOUT_S}", "--tmpfs", "/tmp:rw,size=16m,mode=1777", "--timeout", str(TIMEOUT_S),
               "-v", f"{to_wsl(folder)}:/work:ro", "-v", f"{to_wsl(out)}:/out/stdout.txt:rw", "-w", "/work", self.image, "python", "start.py", str(MEMORY_MB), *argv]
        try:
            proc = self._wsl(cmd, timeout=TIMEOUT_S + 90)
            said, code, why = proc.stdout, proc.returncode, proc.stderr.decode("utf-8", errors="replace")[-500:]
        except (OSError, subprocess.TimeoutExpired) as exc:
            said, code, why = getattr(exc, "stdout", None) or b"", 0, f"conteneur sans réponse : {type(exc).__name__}"
        if b"fred-start" not in said or not 0 <= code <= 255:        # hors de 0 à 255 : code de wsl.exe
            return {"stdout": "", "error": why or f"podman a échoué (code {code})"}
        with out.open("rb") as f:
            return {"stdout": f.read(OUTPUT).decode("utf-8", errors="replace"), "error": None}


def _launch(runner: Any, argv: list[str], files: dict[str, str]) -> str:
    try:
        with tempfile.TemporaryDirectory(prefix="fred-sup-skill-") as tmp:
            folder, out = Path(tmp) / "work", Path(tmp) / "stdout.txt"
            folder.mkdir()
            out.touch()
            for name in ("start.py", "seal.py", argv[0]):
                (folder / name).write_bytes((PROGRAMS / name).read_bytes())
            for name, text in files.items():
                (folder / name).write_text(text, encoding="utf-8", newline="\n")
            res = runner.run(argv, folder, out)
    except OSError as exc:                                       # disque plein, dossier verrouillé : le poste, pas la compétence
        raise Unavailable(f"fichiers temporaires inutilisables, rien n'a été évalué : {type(exc).__name__}") from exc
    if res.get("error"):
        raise Unavailable(f"conteneur en panne, rien n'a été évalué : {res['error']}")
    return res["stdout"]


def isolation(runner: Any) -> tuple[str, dict[str, Any], list[str]]:
    """(niveau, tentatives, réussies) ; un compte rendu illisible ou incomplet vaut une évasion."""
    try:
        report = json.loads(_launch(runner, ["probe.py", str(MEMORY_MB)], {}).strip().splitlines()[-1])
        attempts, inside = dict(report["attempts"]), report["gvisor"] is True
    except (IndexError, ValueError, KeyError, TypeError, RecursionError):
        attempts, inside = {}, False
    escaped = [a for a in ATTEMPTS if not isinstance(attempts.get(a), dict) or attempts[a].get("blocked") is not True]
    return ("none" if escaped else "gvisor" if runner.runtime and inside else "container"), attempts, escaped


# ---------------------------------------------------------------------------
# Évaluation
# ---------------------------------------------------------------------------

@lru_cache
def public(module: str) -> frozenset[str]:
    """Noms qu'un module offre lui-même ; `json.codecs` ou `statistics.sys` n'en sont pas : ils mènent aux fichiers et au système."""
    m = importlib.import_module(module)
    names = getattr(m, "__all__", None) or [n for n in vars(m) if not n.startswith("_")]
    return frozenset(n for n in names if not isinstance(getattr(m, n, None), ModuleType)) | ({"abc"} if module == "collections" else frozenset())


def static_checks(code: str) -> list[str]:
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return [f"code illisible ({type(exc).__name__})"]
    out = ["caractère invisible ou de contrôle"] if UNSEEN.search(code) else []
    modules = {(a.asname or a.name).split(".")[0]: a.name if a.asname else a.name.split(".")[0]
               for n in nodes if isinstance(n, ast.Import) for a in n.names if a.name in MODULES}
    held = {id(n.value) for n in nodes if isinstance(n, ast.Attribute)}
    for n in nodes:
        if isinstance(n, ast.ImportFrom) and n.module == "__future__" and [a.name for a in n.names] == ["annotations"]:
            continue
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        out += [f"import refusé : {m or 'relatif'}" for m in names if m not in MODULES]
        if isinstance(n, ast.ImportFrom) and n.module in MODULES:
            out += [f"nom refusé : {n.module}.{a.name}" for a in n.names if a.name in REACH or a.name not in public(n.module)]
        if isinstance(n, ast.Name) and n.id in modules and id(n) not in held and isinstance(n.ctx, ast.Load):
            out.append(f"module employé comme une valeur : {n.id}")
        if isinstance(n, ast.Attribute) and (n.attr in REACH or (isinstance(n.value, ast.Name) and n.value.id in modules
                                                                 and n.attr not in public(modules[n.value.id]))):
            out.append(f"attribut refusé : {n.attr}")
        if isinstance(n, ast.MatchClass) and any(a.startswith("_") or a in REACH for a in n.kwd_attrs):
            out.append("attribut réservé dans un « case »")
        if isinstance(n, ast.Name) and (n.id in NAMES or n.id.startswith("__")):
            out.append(f"nom refusé : {n.id}")
        if isinstance(n, ast.Attribute) and n.attr.startswith("__") and n.attr != "__init__":
            out.append(f"attribut réservé : {n.attr}")
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and "__" in n.value:
            out.append("texte contenant « __ »")
    return sorted(set(out))


def sample(schema: dict[str, Any], rng: random.Random, room: list[int] | None = None) -> Any:
    """Une entrée conforme au schéma, bornes comprises ; la base la revérifie. `room` : place restante, en caractères."""
    t = schema["type"]
    room = [5000] if room is None else room
    room[0] -= 5
    if t == "object":
        return {k: sample(v, rng, room) for k, v in schema["properties"].items()
                if k in schema.get("required", []) or (rng.random() < 0.5 and room[0] > 0)}
    if t == "array":
        low = int(schema.get("minItems", 0))
        high = min(int(schema["maxItems"]), low + 8) if room[0] > 0 else low
        return [sample(schema["items"], rng, room) for _ in range(rng.randint(low, high))]
    if t == "boolean":
        return rng.random() < 0.5
    if "enum" in schema:
        return rng.choice(schema["enum"])
    if t == "string":
        low = int(schema.get("minLength", 0))
        size = rng.randint(low, min(int(schema.get("maxLength", low + 40)), low + 40)) if room[0] > 0 else low
        room[0] -= size
        return "".join(rng.choice("abcXYZ0189 .,;:-+/\\'\"()[]{}<>\n\téàß漢🙂") for _ in range(size))
    low, high = schema.get("minimum"), schema.get("maximum")
    low = low if low is not None else min(-10_000, (high or 0) - 10_000)
    high = high if high is not None else max(10_000, low + 10_000)
    if t == "integer":
        low, high = -int(-low // 1), int(high // 1)
        return rng.choice([low, high, rng.randint(low, high), rng.randint(low, high)])
    return rng.choice([low, high, min(max(round(rng.uniform(low, high), rng.randint(0, 8)), low), high)])


def load(conn: psycopg.Connection, prefix: str) -> dict[str, Any]:
    _need(conn)
    try:
        rows = _versions(conn, prefix)
    except (ValueError, RecursionError, psycopg.DataError) as exc:           # contenu que Python ou psycopg ne sait pas relire
        raise SkillError(f"compétence illisible ({type(exc).__name__})") from exc
    if len(rows) != 1:
        raise SkillError("compétence introuvable ou préfixe ambigu")
    return rows[0]


def _versions(conn: psycopg.Connection, prefix: str) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT v.*, skill_spec_hash(v) AS spec_hash, b.code, b.code_hash, b.untrusted AS code_untrusted,
                  EXISTS (SELECT 1 FROM public.skill_releases r WHERE r.version_id = v.id AND r.active_to IS NULL) AS active
           FROM public.skill_versions v LEFT JOIN public.skill_builds b ON b.id = v.build_id
           WHERE v.id::text LIKE %(p)s OR v.name || ' v' || v.number = %(n)s LIMIT 2""",
        {"p": prefix.lower() + "%", "n": prefix}).fetchall()


def _outputs(conn: psycopg.Connection, stdout: str, most: int) -> list[Any]:
    """La base lit les réponses : ce qu'elle ne saurait pas garder (NUL, demi-caractère, nombre géant) est « illisible »."""
    return conn.execute("SELECT skill_outputs(%s, %s) AS o", (stdout.replace("\x00", "\ufffd"), most)).fetchone()["o"]


def external(conn: psycopg.Connection, v: dict[str, Any]) -> int:
    """Traces de contenu externe dans la tâche racine : lectures web, documents et exécutions marqués, cycles contaminés."""
    tainted = conn.execute(
        """SELECT count(*) AS n FROM public.cycles c JOIN public.tasks t ON t.id = c.task_id WHERE c.tainted
           AND coalesce(t.root_id, t.id) = (SELECT coalesce(root_id, id) FROM public.tasks WHERE id = %s)""", (v["task_id"],)).fetchone()["n"]
    return tainted + evaluate.external_reads(conn, v) + evaluate.external_marks(conn, v, {"skill.py": v["code"]})


class Silent(Exception):
    """L'entrée `args[0]` (à partir de 1) est restée deux fois sans réponse."""


def _answers(runner: Any, code: str, inputs: list[Any], halt: Any = None) -> str:
    """Un conteneur par entrée, qui ne reçoit qu'elle, comme à l'usage : le code ne sait ni qu'il est jugé, ni sur combien
    d'entrées. Une ligne d'annonce, puis une réponse par entrée.

    Seul un silence répété est celui du code (`Silent`), qu'il ait ou non gardé sa ligne d'annonce : il peut l'effacer. Une pause
    (`halt`, relue avant chaque conteneur) ou une durée totale dépassée (PC en veille ou chargé) lève une autre erreur : rien
    n'a été évalué."""
    end_at = time.monotonic() + TIMEOUT_S * (math.ceil(len(inputs) / PARALLEL) + 1)
    got: dict[int, str] = {}
    todo, again, silent = deque(range(len(inputs))), set(), None
    running: dict[Any, int] = {}

    def one(value: Any) -> str | None:
        first, *lines = _launch(runner, ["driver.py"], {"skill.py": code, "inputs.json": json.dumps([value])}).rstrip("\n").split("\n")
        if first != "fred-skill" or not lines:
            return None
        return lines[0] if len(lines) == 1 else json.dumps({"error": f"{len(lines)} réponses pour une entrée"})
    with ThreadPoolExecutor(PARALLEL) as pool:
        while running or (todo and silent is None):
            while todo and silent is None and len(running) < PARALLEL:
                if halt and halt():
                    raise Unavailable("pause demandée pendant l'évaluation : rien n'a été évalué")
                if time.monotonic() > end_at:
                    raise SkillError("durée totale dépassée : rien n'a été évalué")
                n = todo.popleft()
                running[pool.submit(one, inputs[n])] = n
            for f in wait(running, return_when=FIRST_COMPLETED).done:
                n, answer = running.pop(f), f.result()
                if answer is not None:
                    got[n] = answer
                elif n in again:
                    silent = n + 1
                else:
                    again.add(n)
                    todo.appendleft(n)
    if silent:
        raise Silent(silent)
    return "\n".join(["fred-skill", *(got[n] for n in range(len(inputs)))])


def _failures(conn: psycopg.Connection, v: dict[str, Any], inputs: list[Any], runner: Any, halt: Any = None) -> list[str]:
    """Deux exécutions, la seconde en ordre inverse : cas respectés, sorties conformes, réponses identiques."""
    both = []
    for batch in (inputs, inputs[::-1]):
        try:
            both.append(_outputs(conn, _answers(runner, v["code"], batch, halt), len(inputs)))
        except Silent as exc:
            return [f"programme arrêté deux fois sans répondre, à l'entrée {exc.args[0]} sur {len(inputs)}"]
    first, again = both
    out = []
    for n, (value, a, z) in enumerate(zip(inputs, first, again[::-1], strict=True), 1):
        case = v["cases"][n - 1] if n <= len(v["cases"]) else None
        why = f"erreur : {a['error'][:200]}" if "error" in a else None
        if why is None:                                   # la base compare : pour elle, 1 et 1.0 sont égaux, 1 et vrai ne le sont pas
            row = conn.execute("SELECT skill_value_error(%s, %s) AS bad, %s::jsonb = %s::jsonb AS same, %s::jsonb = %s::jsonb AS good",
                               (jsonb(v["output_schema"]), jsonb(a["ok"]), jsonb(a), jsonb(z), jsonb(a["ok"]),
                                jsonb(case["expected"] if case else a["ok"]))).fetchone()
            why = (f"sortie hors du schéma, {row['bad']}" if row["bad"] else "réponse différente d'une exécution à l'autre" if not row["same"]
                   else "résultat faux" if not row["good"] else None)
        if why:
            out.append(f"{'cas' if case else 'entrée tirée au hasard'} {n} : {why}")
    return out


def judge(conn: psycopg.Connection, s: Settings, prefix: str, runner: Any = None, halt: Any = None) -> dict[str, Any]:
    v = load(conn, prefix)
    if v["state"] != "submitted":
        raise SkillError(f"version à l'état {v['state']} : seule une version soumise s'évalue")
    reasons, evidence, level = static_checks(v["code"]), {}, "none"
    if hashlib.sha256(v["code"].encode("utf-8")).hexdigest() != v["code_hash"]:
        reasons.append("empreinte du code incohérente")
    rejected = bool(reasons)
    if not rejected:                                       # un code écarté à la lecture n'est jamais exécuté
        runner = runner or SkillRunner(s)
        up, why = runner.available()
        if not up:
            raise Unavailable(f"conteneur du superviseur indisponible, rien n'a été évalué : {why}")
        level, attempts, escaped = isolation(runner)
        need = conn.execute("SELECT owner_setting_text('skill_isolation', 'gvisor') AS n").fetchone()["n"]
        if escaped or (need == "gvisor" and level != "gvisor"):
            registry.append(conn, "skill_isolation_refused", {"version_id": str(v["id"]), "level": level, "escaped": escaped})
            raise Unavailable("isolement du conteneur non prouvé, rien n'a été évalué : "
                             + (", ".join(escaped) or f"niveau {level}, il faut {need}"))
        seed = secrets.randbits(32)
        rng = random.Random(seed)
        inputs = [c["input"] for c in v["cases"]] + [sample(v["input_schema"], rng) for _ in range(RANDOM_INPUTS)]
        reasons = _failures(conn, v, inputs, runner, halt)
        rejected = bool(reasons)
        evidence = {"cases": len(v["cases"]), "random_inputs": RANDOM_INPUTS, "seed": seed, "runs": 2, "image": runner.image,
                    "runtime": runner.runtime, "attempts": attempts}
    reads = external(conn, v)
    review = bool(v["untrusted"] or v["code_untrusted"] or reads)
    if review:
        reasons.append(f"conçue après lecture de contenu externe ({reads} trace(s) dans la tâche) — décision du propriétaire")
    verdict = "rejected" if rejected else "needs_review" if review else "passed"
    if verdict == "passed":
        reasons = [f"{evidence['cases']} cas et {RANDOM_INPUTS} entrées tirées au hasard, deux fois : sorties conformes et stables"]
    reasons = [shown(r)[:600] for r in reasons[:20]]
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO public.skill_evaluations (version_id, code_hash, spec_hash, verdict, reasons, evidence, isolation)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (v["id"], v["code_hash"], v["spec_hash"], verdict, reasons, jsonb(evidence), level)).fetchone()
        registry.append(conn, "skill_evaluated", {"evaluation_id": str(row["id"]), "version_id": str(v["id"]), "name": v["name"],
                                                  "number": v["number"], "code_hash": v["code_hash"], "verdict": verdict, "reasons": reasons[:10]})
    # Rejetée en service, elle n'y reste pas. Le verdict est déjà acquis (il l'écarte de skills_active) : un verrou gardé par
    # Fred ne peut plus l'annuler. L'état d'avant l'évaluation, vieux de plusieurs minutes, ne compte pas : la base dit si CETTE
    # version sert encore. Un verdict favorable n'efface pas un rejet dont la suspension avait échoué : il la termine aussi.
    suspended, pending = False, None
    try:
        suspended = bool(_suspend_rejected(conn, v["id"]))
    except SkillError as exc:
        pending = str(exc)
    return {"id": row["id"], "version": v, "verdict": verdict, "reasons": reasons, "isolation": level, "evidence": evidence,
            "suspended": suspended, "pending": pending}


def _suspend_rejected(conn: psycopg.Connection, version: Any = None) -> int:
    """Arrête les mises en service dont l'évaluation a été suivie d'un rejet. Même critère que la vue skills_active, qui les écarte
    déjà quel que soit le verdict rendu depuis : sans cela, une version serait affichée en service sans pouvoir servir."""
    rows = conn.execute(
        """SELECT v.id, v.name, n.reason FROM public.skill_releases r JOIN public.skill_versions v ON v.id = r.version_id
             JOIN public.skill_evaluations e ON e.id = r.evaluation_id
             JOIN LATERAL (SELECT reasons[1] AS reason FROM public.skill_evaluations x WHERE x.version_id = v.id AND x.verdict = 'rejected'
                             AND x.created_at > e.created_at ORDER BY x.created_at DESC LIMIT 1) n ON true
           WHERE r.active_to IS NULL AND v.id = coalesce(%s, v.id)""", (version,)).fetchall()
    return sum(end(conn, r["name"], "suspended", f"rejetée après réévaluation : {r['reason']}", by="supervisor_policy", version=r["id"])
               for r in rows)


# ---------------------------------------------------------------------------
# Mise en service, retrait, retour
# ---------------------------------------------------------------------------

REFUSED = (psycopg.errors.RaiseException, psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected)


def _refused(exc: psycopg.Error) -> SkillError:
    if isinstance(exc, (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected)):
        return SkillError("table des compétences verrouillée par un autre programme : réessayez, Fred arrêté au besoin")
    return SkillError(exc.diag.message_primary or str(exc))


def _need(conn: psycopg.Connection) -> None:
    if not installed(conn):
        raise SkillError("base en schéma antérieur à la phase 7 : appliquez la migration 008")


def activate(conn: psycopg.Connection, prefix: str, by: str = "owner", accept_review: bool = False) -> dict[str, Any]:
    v = load(conn, prefix)
    with conn.transaction():
        try:
            release = conn.execute("SELECT skill_activate(%s, %s, %s) AS r", (v["id"], by, accept_review)).fetchone()["r"]
        except REFUSED as exc:
            raise _refused(exc) from exc
        registry.append(conn, "skill_activated", {"release_id": str(release), "version_id": str(v["id"]), "name": v["name"],
                                                  "number": v["number"], "code_hash": v["code_hash"]},
                        actor="owner" if by == "owner" else "supervisor")
    return v


def end(conn: psycopg.Connection, name: str, how: str, reason: str, by: str = "owner", version: Any = None) -> bool:
    """Arrête la version en service de ce nom ; `version` : elle seule, faux si elle ne sert plus."""
    _need(conn)
    with conn.transaction():
        try:
            ended = conn.execute("SELECT skill_end(%s, %s, %s, %s, %s) AS v", (name, how, reason, by, version)).fetchone()["v"]
        except REFUSED as exc:
            raise _refused(exc) from exc
        if ended:
            registry.append(conn, f"skill_{how}", {"name": name, "version_id": str(ended), "reason": reason},
                            actor="owner" if by == "owner" else "supervisor")
    return bool(ended)


def restore(conn: psycopg.Connection, name: str) -> dict[str, Any]:
    """Remet en service la version d'avant, par numéro : répétée, la commande remonte de version en version. Une version suspendue
    ou retirée (échecs répétés, rejet, ou votre décision) est sautée : `activate` la remet en service si vous le voulez vraiment."""
    _need(conn)
    rows = conn.execute(
        """SELECT v.id, v.number, (SELECT ended FROM public.skill_releases r WHERE r.version_id = v.id ORDER BY active_from DESC LIMIT 1) AS ended
           FROM public.skill_versions v WHERE v.name = %(n)s
             AND EXISTS (SELECT 1 FROM public.skill_releases r WHERE r.version_id = v.id)
             AND (SELECT verdict FROM public.skill_evaluations e WHERE e.version_id = v.id ORDER BY created_at DESC LIMIT 1) <> 'rejected'
             AND v.number < (SELECT x.number FROM public.skill_releases r JOIN public.skill_versions x ON x.id = r.version_id
                             WHERE r.name = %(n)s ORDER BY r.active_from DESC LIMIT 1)
           ORDER BY v.number DESC""", {"n": name}).fetchall()
    stopped = ("suspended", "retired")
    good = next((r for r in rows if r["ended"] not in stopped), None)
    skipped = [f"v{r['number']}" for r in rows if r["ended"] in stopped and (not good or r["number"] > good["number"])]
    if not good:
        raise SkillError(f"aucune version précédente de {name}" + (f" (suspendue(s) ou retirée(s) : {', '.join(skipped)})" if skipped else ""))
    return {**activate(conn, str(good["id"]), accept_review=True), "skipped": skipped}      # déjà acceptée par le propriétaire


def listing(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT v.id, v.name, v.number, v.state, v.untrusted, v.created_at, r.id IS NOT NULL AS active, l.ended, l.ended_by, l.reason,
                  (SELECT verdict FROM public.skill_evaluations e WHERE e.version_id = v.id ORDER BY created_at DESC LIMIT 1) AS verdict,
                  (SELECT count(*) FROM public.skill_runs x WHERE x.build_id = v.build_id AND x.kind = 'use') AS uses
           FROM public.skill_versions v LEFT JOIN public.skill_releases r ON r.version_id = v.id AND r.active_to IS NULL
           LEFT JOIN LATERAL (SELECT * FROM public.skill_releases x WHERE x.version_id = v.id ORDER BY active_from DESC LIMIT 1) l ON true
           ORDER BY v.created_at DESC LIMIT 40""").fetchall()


# ---------------------------------------------------------------------------
# Ronde du superviseur (`fred-admin watch`)
# ---------------------------------------------------------------------------

def calibration(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    n = conn.execute("SELECT count(DISTINCT version_id) AS n FROM public.skill_releases WHERE decided_by = 'owner'").fetchone()["n"]
    return {"reviewed": n, "required": s.calibration_changes, "done": n >= s.calibration_changes}


def round_(conn: psycopg.Connection, s: Settings, runner: Any = None, tick: Any = None) -> dict[str, Any]:
    """Évalue les compétences soumises, puis met en service celles qui le peuvent sans le propriétaire. Rien pendant une pause.

    Une seule évaluation peut durer dix minutes : `tick` est appelé avant chaque conteneur, pour que la santé de Fred reste
    surveillée pendant ce temps."""
    out: dict[str, Any] = {"judged": [], "activated": [], "waiting": 0, "why": None}
    if not installed(conn) or deploy.paused(conn):
        return out
    begun = time.monotonic()

    def halt() -> bool:
        if tick:
            tick()
        return deploy.paused(conn)
    try:
        _suspend_rejected(conn)                                  # rejetée, mais sa suspension avait échoué : on la termine
    except SkillError as exc:
        out["why"] = str(exc)
    waiting = conn.execute(
        """SELECT id, tried FROM (SELECT v.id, v.created_at, (SELECT count(*) FROM supervisor.registry g WHERE g.kind = 'skill_evaluation_error'
                             AND g.payload->>'version_id' = v.id::text) AS tried
             FROM public.skill_versions v WHERE state = 'submitted'
              AND NOT EXISTS (SELECT 1 FROM public.skill_evaluations e WHERE e.version_id = v.id)) q
           ORDER BY tried, created_at""").fetchall()
    todo = [r for r in waiting if r["tried"] < ATTEMPTS_PER_VERSION][:2]
    left = [str(r["id"])[:8] for r in waiting if r["tried"] >= ATTEMPTS_PER_VERSION]
    if left:
        out["why"] = (f"{len(left)} version(s) laissée(s) de côté après {ATTEMPTS_PER_VERSION} évaluations impossibles : "
                      f"fred-admin skill evaluate {left[0]}")
    if todo:
        runner = runner or SkillRunner(s)
        for r in todo:
            if deploy.paused(conn):
                return out
            if time.monotonic() - begun > ROUND_S:
                break
            try:
                out["judged"].append(judge(conn, s, str(r["id"]), runner, halt=halt))
            except Unavailable as exc:
                out["why"] = str(exc)
                break
            except Exception as exc:  # noqa: BLE001 — une version piégée n'empêche pas de juger les suivantes
                registry.append(conn, "skill_evaluation_error", {"version_id": str(r["id"]), "error": f"{type(exc).__name__}: {shown(exc)}"[:300]})
                out["why"] = f"évaluation impossible de {str(r['id'])[:8]} ({type(exc).__name__}) ; {ATTEMPTS_PER_VERSION} essais au plus"
    ready = conn.execute(
        """SELECT v.id FROM public.skill_versions v WHERE v.state = 'submitted'
             AND (SELECT verdict FROM public.skill_evaluations e WHERE e.version_id = v.id ORDER BY created_at DESC LIMIT 1) = 'passed'
             AND NOT EXISTS (SELECT 1 FROM public.skill_releases r WHERE r.version_id = v.id
                               OR (r.name = v.name AND r.ended IN ('suspended', 'retired')))
             AND NOT EXISTS (SELECT 1 FROM public.skill_versions n JOIN public.skill_releases r ON r.version_id = n.id
                             WHERE n.name = v.name AND n.number > v.number)
           ORDER BY v.created_at""").fetchall()
    if not ready:
        return out
    cal = calibration(conn, s)
    problems = [] if not cal["done"] else autodeploy.isolation_problems(s)
    if not cal["done"] or problems:
        out["waiting"] = len(ready)
        out["why"] = out["why"] or (" ; ".join(problems) if problems else f"calibration {cal['reviewed']}/{cal['required']}")
        return out
    for r in ready:
        if deploy.paused(conn):
            break
        out["activated"].append(activate(conn, str(r["id"]), by="supervisor_policy"))
    return out
