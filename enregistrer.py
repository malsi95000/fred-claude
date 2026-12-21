"""Enregistre l'état actuel de `fred` et `fred-supervisor` dans le dépôt `fred-claude`, sans copier les fichiers.

Le code vit dans ses dossiers habituels (Bureau\\fred et Bureau\\fred-supervisor) : les chemins, le venv et
les réglages du superviseur en dépendent. Ce script construit un commit où ils apparaissent sous `fred/` et
`fred-supervisor/` (fichiers ignorés exclus : .venv, var, caches), à côté des fichiers de ce dossier.
Il regénère d'abord `memoire.md` à partir de la mémoire de Claude Code pour ce projet.

Usage : enregistrer.cmd "message"            (commit, puis envoi sur GitHub si un dépôt distant est configuré)
        enregistrer.cmd "message" --local    (commit seulement)
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DESKTOP = ROOT.parent
PARTS = {"fred": DESKTOP / "fred", "fred-supervisor": DESKTOP / "fred-supervisor"}
GIT_DIR = ROOT / ".git"

# Mémoire de Claude Code : un dossier par projet, nommé d'après le chemin du dossier de travail (Bureau)
MEMORY_DIR = Path.home() / ".claude" / "projects" / re.sub(r"[:\\/]", "-", str(DESKTOP)) / "memory"
MEMORIES = ("fred-agent-project.md", "feedback-fewer-questions.md", "user-profile.md")   # ceux qui concernent Fred
MEMORY_HEADER = """# Mémoire de Claude sur le projet Fred

Copie de la mémoire persistante de Claude Code pour ce projet (dernière modification : {date}). Elle est
regénérée par `enregistrer.py` à chaque enregistrement sur le premier ordinateur.

Sur un autre ordinateur, demandez à Claude de lire ce fichier et de recréer un fichier de mémoire par section :
le nom de chaque fichier est indiqué juste avant sa section. Les souvenirs sont rédigés en anglais, le format
de travail de Claude ; les réponses à l'utilisateur restent en français. Deux souvenirs sans rapport avec Fred
ne sont pas copiés.
"""


def write_memory() -> None:
    files = [MEMORY_DIR / name for name in MEMORIES if (MEMORY_DIR / name).exists()]
    if not files:
        return                                          # autre ordinateur ou mémoire absente : memoire.md inchangé
    date = datetime.fromtimestamp(max(f.stat().st_mtime for f in files)).strftime("%Y-%m-%d %H:%M")
    parts = [MEMORY_HEADER.format(date=date)]
    for f in files:
        parts.append(f"\n<!-- fichier : {f.name} -->\n\n{f.read_text(encoding='utf-8').strip()}\n")
    (ROOT / "memoire.md").write_text("".join(parts), encoding="utf-8", newline="\n")


def git(*args: str, env: dict[str, str] | None = None, cwd: Path = ROOT) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                         errors="replace")
    if res.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} a échoué :\n{res.stderr.strip()}")
    return res.stdout.strip()


def tree_of(work_tree: Path, index: Path) -> str:
    """Arbre Git des fichiers non ignorés de `work_tree` (son propre .gitignore s'applique)."""
    env = {**os.environ, "GIT_DIR": str(GIT_DIR), "GIT_WORK_TREE": str(work_tree), "GIT_INDEX_FILE": str(index)}
    git("add", "-A", ".", env=env, cwd=work_tree)
    return git("write-tree", env=env, cwd=work_tree)


def build_tree() -> str:
    with tempfile.TemporaryDirectory(prefix="fred-claude-") as tmp:
        t = Path(tmp)
        root = tree_of(ROOT, t / "root")
        parts = {name: tree_of(path, t / name) for name, path in PARTS.items()}
        env = {**os.environ, "GIT_DIR": str(GIT_DIR), "GIT_INDEX_FILE": str(t / "all")}
        git("read-tree", root, env=env)
        for name, tree in parts.items():
            git("read-tree", f"--prefix={name}/", tree, env=env)
        return git("write-tree", env=env)


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--local"]
    message = args[0] if args else "Enregistrement du travail"
    for name, path in PARTS.items():
        if not (path / "src").is_dir():
            raise SystemExit(f"Dossier introuvable : {path}")
    write_memory()
    tree = build_tree()
    head = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=ROOT, capture_output=True,
                          text=True).stdout.strip()
    if head and git("rev-parse", "HEAD^{tree}") == tree:
        print("Rien de nouveau à enregistrer.")
    else:
        commit = git("commit-tree", tree, *(["-p", head] if head else []), "-m", message)
        git("update-ref", "refs/heads/main", commit)
        git("reset", "-q")                                  # index = dernier commit
        git("sparse-checkout", "reapply")                   # fred/ et fred-supervisor/ restent hors de ce dossier
        print(f"Enregistré : {commit[:12]} — {message.splitlines()[0]}")
    if "--local" not in sys.argv and git("remote"):
        print(git("push", "-u", "origin", "main") or "Envoyé sur GitHub.")


if __name__ == "__main__":
    main()
