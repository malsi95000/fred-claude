"""Serveur PostgreSQL local de développement (binaires officiels, sans service Windows).

Les binaires sont attendus dans %LOCALAPPDATA%\\fred-postgres\\pgsql et les données dans
%LOCALAPPDATA%\\fred-postgres\\data. Authentification « trust » limitée à localhost :
c'est un réglage de développement, pas d'exploitation.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .settings import Config

HOME = Path(os.environ.get("FRED_PG_HOME", Path(os.environ.get("LOCALAPPDATA", Path.home())) / "fred-postgres"))
BIN = HOME / "pgsql" / "bin"
DATA = HOME / "data"
LOG = HOME / "postgres.log"


def _exe(name: str) -> str:
    path = BIN / (name + (".exe" if os.name == "nt" else ""))
    if not path.exists():
        raise SystemExit(f"Binaire PostgreSQL introuvable : {path}. Voir le README (installation de PostgreSQL).")
    return str(path)


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, capture_output=True, text=True)


def init(cfg: Config) -> str:
    if (DATA / "PG_VERSION").exists():
        return f"Cluster déjà initialisé dans {DATA}"
    DATA.mkdir(parents=True, exist_ok=True)
    _run([_exe("initdb"), "-D", str(DATA), "-U", cfg.db.superuser, "--auth=trust",
          "--encoding=UTF8", "--no-locale"])
    with open(DATA / "postgresql.conf", "a", encoding="utf-8") as f:
        f.write(f"\n# Fred (développement)\nlisten_addresses = 'localhost'\nport = {cfg.db.port}\n"
                "timezone = 'Europe/Paris'\n")
    return f"Cluster initialisé dans {DATA} (port {cfg.db.port})"


def status() -> tuple[bool, str]:
    res = _run([_exe("pg_ctl"), "-D", str(DATA), "status"], check=False)
    return res.returncode == 0, (res.stdout or res.stderr).strip()


def start(cfg: Config) -> str:
    running, _ = status()
    if running:
        return "PostgreSQL tourne déjà."
    # Le serveur lancé par pg_ctl garde les sorties héritées ouvertes : on ne les capture pas,
    # et on le détache pour qu'il survive au terminal qui l'a démarré.
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    code = subprocess.call([_exe("pg_ctl"), "-D", str(DATA), "-l", str(LOG), "-w", "start"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=flags)
    if code != 0:
        raise SystemExit(f"Échec du démarrage de PostgreSQL. Voir {LOG}")
    return f"PostgreSQL démarré (port {cfg.db.port}, journal {LOG})"


def stop() -> str:
    res = _run([_exe("pg_ctl"), "-D", str(DATA), "-m", "fast", "stop"], check=False)
    return (res.stdout or res.stderr).strip()
