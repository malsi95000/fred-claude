"""Restaure, sur un nouvel ordinateur, l'état de Fred et du superviseur enregistré dans ce dossier.

À lancer APRÈS les étapes 1 à 5 de REPRENDRE.md (Python, venv, PostgreSQL démarré, `fred init` fait une fois
pour créer les rôles). Depuis la racine du dépôt :

    fred\\.venv\\Scripts\\python.exe transfert\\restaurer.py

Ce que fait le script :
1. copie `transfert/fred-supervisor` vers le dossier du superviseur (%LOCALAPPDATA%\\fred-supervisor), sauf s'il
   existe déjà, et y corrige les chemins de `supervisor.toml` ([fred] repo et python) pour ce nouvel ordinateur ;
2. copie dans `fred/var` les fichiers de `transfert/fred-var` qui n'y sont pas encore ;
3. remplace la base `fred` (celle, vide, créée par `fred init`) par la sauvegarde la plus récente.

Option `--base NOM` : restaurer dans une autre base (essai sans toucher à `fred`).
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
# Dépôt cloné : fred/ et fred-supervisor/ sont dans le dépôt. Premier ordinateur : ils sont à côté.
BASE = REPO if (REPO / "fred" / "src").is_dir() else REPO.parent
FRED, SUP = BASE / "fred", BASE / "fred-supervisor"
sys.path.insert(0, str(SUP / "src"))

import psycopg  # noqa: E402

from fred_supervisor import backups  # noqa: E402
from fred_supervisor.settings import DEFAULT_HOME, load  # noqa: E402


def toml_path(p: Path) -> str:
    return "'" + str(p) + "'"          # chaîne littérale TOML : pas d'échappement des barres obliques


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", help="base cible (par défaut celle de supervisor.toml, c'est-à-dire fred)")
    a = ap.parse_args()

    home = DEFAULT_HOME
    if (home / "supervisor.toml").exists():
        print(f"Dossier du superviseur déjà présent, conservé tel quel : {home}")
    else:
        shutil.copytree(HERE / "fred-supervisor", home, dirs_exist_ok=True)
        toml = home / "supervisor.toml"
        text = toml.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^repo = .*$", lambda m: "repo = " + toml_path(FRED), text, count=1)
        text = re.sub(r"(?m)^python = .*$",
                      lambda m: "python = " + toml_path(FRED / ".venv" / "Scripts" / "python.exe"), text, count=1)
        toml.write_text(text, encoding="utf-8")
        print(f"Dossier du superviseur copié : {home} (chemins de supervisor.toml mis à jour)")

    copied = 0
    for src in (HERE / "fred-var").rglob("*"):                # fichiers absents seulement : rien n'est écrasé
        dst = FRED / "var" / src.relative_to(HERE / "fred-var")
        if src.is_file() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
    if copied:
        print(f"Fichiers de var copiés dans {FRED / 'var'} : {copied}")

    s = load(home)
    target = a.base or s.db_name
    with psycopg.connect(s.dsn("postgres", s.superuser), autocommit=True) as c:
        roles = {r[0] for r in c.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('fred_admin', 'fred_worker')")}
    if roles != {"fred_admin", "fred_worker"}:
        raise SystemExit("Rôles fred_admin et fred_worker absents : lancez d'abord `fred init` (REPRENDRE.md, étape 5).")
    dumps = sorted(s.backups.glob(f"{s.db_name}-*.dump"))
    if not dumps:
        raise SystemExit(f"Aucune sauvegarde dans {s.backups}")
    backups.restore_into(s, dumps[-1].name, target)
    print(f"Base « {target} » restaurée depuis {dumps[-1].name}.")
    print("Contrôles à lancer maintenant : fred health, fred journal --verify, fred-admin registry verify, "
          "fred-admin status (voir REPRENDRE.md, étape 7).")


if __name__ == "__main__":
    main()
