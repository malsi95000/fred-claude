"""Ce qu'une commande mesure : fichiers de la mesure, fichiers dont elle dépend, et ce que chacun fait.

Deux exécutions sont « la même mesure sur le même état » si la commande est la même et si les fichiers dont elle
dépend font la même chose. Un fichier sans rapport, un commentaire ou une mise en page n'y changent rien : sinon il
suffirait d'écrire une note pour faire passer un résultat connu pour nouveau.
"""

from __future__ import annotations

import ast
import fnmatch
import functools
import hashlib
import json
import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Files = dict[str, bytes]
COMMANDS = ("mesure refusée : « python fichier.py … », « python -m unittest … » ou « python -m module … », avec des "
            "fichiers de l'espace de travail et des chemins relatifs à cwd")
PARSE_BYTES = 300_000


class PlanError(ValueError):
    """Plan refusé avant toute exécution : le motif est renvoyé au LLM."""


def compiled(path: str) -> bool:
    return "__pycache__" in path.split("/") or path.endswith((".pyc", ".pyo"))


def load(base: Path) -> tuple[Files, list[str]]:
    """Fichiers et dossiers de l'espace de travail. Les liens ne sont pas suivis : ils pourraient en sortir."""
    files: Files = {}
    dirs: list[str] = []
    for top, names, leaves in os.walk(base, followlinks=False):
        here = Path(top)
        names[:] = sorted(n for n in names if n != "__pycache__" and not _link(here / n))
        dirs += [(here / n).relative_to(base).as_posix() for n in names]
        for leaf in sorted(leaves):
            p = here / leaf
            rel = p.relative_to(base).as_posix()
            if not compiled(rel) and not _link(p) and p.is_file():
                files[rel] = p.read_bytes()
    return files, dirs


def _link(p: Path) -> bool:
    return p.is_symlink() or p.is_junction()


def _tree(path: str, data: bytes) -> ast.Module | None:
    return _parsed(data) if path.endswith(".py") and len(data) <= PARSE_BYTES else None


@functools.lru_cache(maxsize=64)
def _parsed(data: bytes) -> ast.Module | None:
    try:
        return ast.parse(data)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def signature(path: str, data: bytes) -> str:
    """Empreinte de ce que fait un fichier : pour du Python, son arbre syntaxique, sans commentaire ni mise en page."""
    tree = _tree(path, data)
    try:
        data = ast.dump(tree).encode("utf-8", "replace") if tree is not None else data
    except (ValueError, RecursionError, MemoryError):           # entier trop long à écrire en décimal, code trop imbriqué
        pass
    return hashlib.sha256(data).hexdigest()[:24]


def inputs(files: Files) -> dict[str, str]:
    return {path: signature(path, data) for path, data in files.items()}


# --- fichiers dont dépend une mesure -------------------------------------------------

def _join(*parts: str) -> str:
    return posixpath.normpath(posixpath.join(*parts))


def _above(path: str) -> list[str]:
    """Dossiers qui contiennent ce fichier, du plus proche à la racine de l'espace de travail."""
    out = [posixpath.dirname(path) or "."]
    while out[-1] not in (".", "", "/") and not out[-1].startswith(".."):
        out.append(posixpath.dirname(out[-1]) or ".")
    return out


def _module(name: str, bases: list[str], files: Files) -> set[str]:
    """Fichiers de l'espace de travail chargés pour importer ce module, paquets parents compris."""
    parts, found = name.split("."), set()
    for base in bases:
        for n in range(1, len(parts) + 1):
            stem = _join(base, *parts[:n])
            found |= {f for f in (f"{stem}.py", f"{stem}/__init__.py") if f in files}
    return found


def _named(text: str, bases: list[str], files: Files) -> set[str]:
    """Fichiers qu'un texte du programme peut désigner : fichier, dossier parcouru, motif (donnees/*.csv), module."""
    found: set[str] = set()
    pattern = re.sub(r"%[sdr]|\{[^{}]*\}", "*", text).lstrip("/")
    if re.search(r"[*?\[]", pattern):
        if re.search(r"\w", pattern):
            for base in bases:
                found |= {f for f in files if fnmatch.fnmatchcase(f, _join(base, pattern).replace("**/", "*"))}
        return found
    for base in bases:
        target = _join(base, text)
        found |= {target} & files.keys()
        if target != ".":
            found |= {f for f in files if f.startswith(target + "/")}
    if re.fullmatch(r"\w+(\.\w+)*", text):                                 # importlib.import_module("tva")
        found |= _module(text, bases, files)
    return found


def uses(path: str, files: Files, cwd: str, roots: list[str]) -> set[str]:
    """Fichiers qu'un programme Python importe ou nomme directement (lecture du code, rien n'est exécuté). `roots` :
    dossiers où cette commande fait chercher les modules, les mêmes pour tous les fichiers qu'elle charge."""
    tree = _tree(path, files[path])
    if tree is None:
        return set()
    here = _above(path)
    bases = list(dict.fromkeys([*roots, cwd, *here]))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found |= _module(alias.name, bases, files)
        elif isinstance(node, ast.ImportFrom):
            up = [_join(here[0], *[".."] * (node.level - 1))] if node.level else bases
            for name in ([node.module] if node.module else []) + [
                    f"{node.module}.{a.name}" if node.module else a.name for a in node.names if a.name != "*"]:
                found |= _module(name, up, files)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and 0 < len(node.value) <= 300:
            found |= _named(node.value.replace("\\", "/"), bases, files)
    return found - {path}


def closure(seeds: list[str], files: Files, cwd: str, roots: list[str]) -> set[str]:
    seen: set[str] = set()
    todo = [s for s in seeds if s in files]
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            todo += uses(path, files, cwd, roots)
    return seen


# --- fichiers de la mesure ------------------------------------------------------------

PYTEST_FILE = re.compile(r"(?:test_.*|.*_test)\.py")
TEST_FILE = re.compile(r"(?:test.*|.*_test|conftest)\.py")
MODULE = re.compile(r"\w+(\.\w+)*")
RUNNERS = ("unittest", "pytest")
VALUED = {"unittest": ("-k", "-s", "--start-directory", "--durations"),          # options suivies de leur valeur
          "pytest": ("-k", "-m", "--maxfail", "--durations", "--tb", "-W", "-r")}
NO_DISCOVERY = re.compile(r"-p|--pattern|-t|--top-level|-c|--rootdir|--import-mode|-o|--override")


@dataclass(frozen=True)
class Measure:
    probe: list[str]          # fichiers de la mesure : aucune variante ne les modifie
    seeds: list[str]          # premiers fichiers chargés, d'où partent les dépendances
    roots: list[str]          # dossiers où Python cherche les modules


def _arguments(argv: list[str]) -> list[str]:
    """Arguments d'une commande Python : « fichier.py … » ou « -m module … », options de l'interpréteur ôtées."""
    rest = list(argv[1:])
    if argv[0] == "pytest":
        rest = ["-m", "pytest", *rest]
    elif not re.fullmatch(r"python(?:3(?:\.\d+)?)?", argv[0]):
        raise PlanError(COMMANDS)
    while rest and re.fullmatch(r"-[BuIEsPv]+", rest[0]):
        rest.pop(0)
    if not rest or (rest[0].startswith("-") and rest[0] != "-m") or rest == ["-m"]:
        raise PlanError(COMMANDS)
    return rest


def key(argv: list[str], cwd: str) -> str:
    """Forme unique d'une commande : écrite autrement (./sonde.py, -u, tests en -v), c'est toujours la même mesure."""
    rest = _arguments(argv)
    if rest[0] != "-m":
        rest[0] = posixpath.normpath(rest[0])
    elif rest[1] in RUNNERS:
        rest = [a for a in rest if a not in ("-v", "-vv", "-q", "--verbose", "--quiet")]
    return json.dumps([cwd, *rest], ensure_ascii=False)


def described(argv: list[str], cwd: str, files: Files) -> dict[str, Any]:
    """Description d'un essai libre, pour reconnaître plus tard un résultat déjà vu ; vide si ce n'est pas une mesure."""
    try:
        m = resolved(argv, cwd, files)
    except PlanError:
        return {"measure": None, "inputs": None, "depends": None}
    return {"measure": key(argv, cwd), "inputs": inputs(files), "depends": sorted(closure(m.seeds, files, cwd, m.roots))}


def instrument(argv: list[str], cwd: str, files: Files) -> list[str]:
    return resolved(argv, cwd, files).probe


def resolved(argv: list[str], cwd: str, files: Files) -> Measure:
    """Fichiers de la mesure : ceux que la commande désigne, ou les tests qu'elle découvre. Seules des formes connues
    sont acceptées ; sinon une variante pourrait toucher à la mesure sans que rien ne le voie."""
    rest = _arguments(argv)
    if rest[0] == "-m" and not MODULE.fullmatch(rest[1]):
        raise PlanError(COMMANDS)
    if rest[0] == "-m" and rest[1] in RUNNERS:
        probe, roots = _tests(rest[1], rest[2:], cwd, files)
    else:
        data = {_join(cwd, a.split("=", 1)[-1]) for a in rest if (not a.startswith("-") or "=" in a) and len(a) <= 300}
        if rest[0] == "-m":
            stem = _join(cwd, *rest[1].split("."))
            program, roots = next((f for f in (f"{stem}.py", f"{stem}/__main__.py") if f in files), None), [cwd]
            missing = f"module de mesure absent de l'espace de travail : {rest[1]}. {COMMANDS}"
        else:
            program = _join(cwd, rest[0])
            roots, missing = [posixpath.dirname(program) or "."], f"fichier de mesure absent : {rest[0]} (dans {cwd}). {COMMANDS}"
        if program not in files:
            raise PlanError(missing)
        probe = {program} | (data & files.keys())
    packages = {f"{d}/__init__.py" for p in probe for d in _above(p)} & files.keys()        # chargés avec le module
    if rest[0] == "-m" and rest[1] in RUNNERS:             # un test importé par un test fait partie de la mesure
        probe |= {f for f in closure(sorted(probe | packages), files, cwd, roots) if TEST_FILE.fullmatch(posixpath.basename(f))}
    return Measure(sorted(probe), sorted(probe | packages), roots)


def _tests(runner: str, args: list[str], cwd: str, files: Files) -> tuple[set[str], list[str]]:
    """Tests que lance unittest ou pytest : ceux que la commande nomme, sinon ceux du dossier de départ, et eux seuls."""
    if any(NO_DISCOVERY.match(a) for a in args):
        raise PlanError("mesure refusée : options de découverte des tests non admises (nommez vos tests test_*.py)")
    given, start, rest = [], None, iter(args)
    for a in rest:
        if a in VALUED[runner]:
            value = next(rest, "")
            start = value if runner == "unittest" and a in ("-s", "--start-directory") else start
        elif runner == "unittest" and (m := re.fullmatch(r"(?:-s|--start-directory=)(.+)", a)):
            start = m[1]
        elif not a.startswith("-"):
            given.append(a)
    if runner == "unittest" and given[:1] == ["discover"]:
        if len(given) > 2:
            raise PlanError("mesure refusée : options de découverte des tests non admises (nommez vos tests test_*.py)")
        start, given = (given[1] if len(given) == 2 else start or "."), []
    found, folders = set(), []
    for a in given:
        path = _join(cwd, a.split("::")[0])
        if path in files:
            found.add(path)
        elif runner == "pytest" and (path == "." or any(f.startswith(path + "/") for f in files)):
            folders.append(path)
        elif MODULE.fullmatch(a) and (module := _final(a, cwd, files)):          # module.Classe.test compris
            found.add(module)
        else:
            raise PlanError(f"mesure refusée : test introuvable dans l'espace de travail : {a[:200]}")
    if not given:
        folders = [_join(cwd, start or ".")]
    for folder in folders:
        found |= {f for f in files if _discovered(runner, folder, f, files)}
    if not found:
        raise PlanError("mesure refusée : aucun fichier de test trouvé dans l'espace de travail")
    if runner == "unittest":
        return found, list(dict.fromkeys([cwd, *(folders if start else [])]))
    tops = [next((d for d in _above(f) if f"{d}/__init__.py" not in files), ".") for f in sorted(found)]
    found |= {c for f in found for d in _above(f) if (c := _join(d, "conftest.py")) in files}
    return found, list(dict.fromkeys([cwd, *tops]))


def _final(name: str, cwd: str, files: Files) -> str | None:
    """Le fichier du module nommé, sans ses paquets parents : c'est là que se trouve le code testé."""
    parts = name.split(".")
    for n in range(len(parts), 0, -1):
        stem = _join(cwd, *parts[:n])
        for f in (f"{stem}.py", f"{stem}/__init__.py"):
            if f in files:
                return f
    return None


def _discovered(runner: str, folder: str, path: str, files: Files) -> bool:
    inside = path if folder == "." else path[len(folder) + 1:] if path.startswith(folder + "/") else None
    if inside is None:
        return False
    *dirs, name = inside.split("/")
    if runner == "pytest":
        return bool(PYTEST_FILE.fullmatch(name))
    # unittest ne descend que dans les paquets
    return name.startswith("test") and name.endswith(".py") and all(
        _join(folder, *dirs[:n], "__init__.py") in files for n in range(1, len(dirs) + 1))
