"""Enregistre l'état actuel de `fred` et `fred-supervisor` dans le dépôt `fred-claude`, sans copier les fichiers.

Le code vit dans ses dossiers habituels (Bureau\\fred et Bureau\\fred-supervisor) : les chemins, le venv et
les réglages du superviseur en dépendent. Ce script construit un commit où ils apparaissent sous `fred/` et
`fred-supervisor/` (fichiers ignorés exclus : .venv, var, caches), à côté des fichiers de ce dossier.

Usage : enregistrer.cmd "message"            (commit, puis envoi sur GitHub si un dépôt distant est configuré)
        enregistrer.cmd "message" --local    (commit seulement)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DESKTOP = ROOT.parent
PARTS = {"fred": DESKTOP / "fred", "fred-supervisor": DESKTOP / "fred-supervisor"}
GIT_DIR = ROOT / ".git"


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
