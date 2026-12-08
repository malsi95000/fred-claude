"""Sauvegardes, export d'intégrité et exercice de restauration (§2.5, fonction 2 ; SV-11, AM-08).

L'export d'intégrité est la partie versionnée du contrat : nombre et empreinte des souvenirs, des objectifs
et des tâches, calculés sur des colonnes stables (une migration additive ne le change pas).
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

from . import db, registry
from .settings import Settings

EXPORT_VERSION = 1
EXPORT = {                                       # table -> colonnes stables (contrat, version 1)
    "memory_records": "id, kind, status, content",
    "goals": "id, kind, goal_domain, status, title",
    "tasks": "id, kind, state, title",
}


class BackupError(Exception):
    pass


def integrity_export(conn: psycopg.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {"version": EXPORT_VERSION, "tables": {}}
    for table, cols in EXPORT.items():
        row = conn.execute(
            f"""SELECT count(*) AS n, encode(sha256(convert_to(coalesce(string_agg(r::text, E'\\n' ORDER BY r.id),
                       ''), 'UTF8')), 'hex') AS digest
                FROM (SELECT {cols} FROM public.{table}) r""").fetchone()
        out["tables"][table] = {"count": int(row["n"]), "sha256": row["digest"]}
    return out


def compare(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    diffs = []
    for t in EXPORT:
        x, y = a.get("tables", {}).get(t), b.get("tables", {}).get(t)
        if x != y:
            diffs.append(f"{t} : {x} ≠ {y}")
    return diffs


def _env(s: Settings) -> dict[str, str]:
    return {**os.environ, "PGHOST": s.db_host, "PGPORT": str(s.db_port)}


def backup(conn: psycopg.Connection, s: Settings, dbname: str | None = None, reason: str = "manuelle") -> dict[str, Any]:
    dbname = dbname or s.db_name
    s.backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dump = s.backups / f"{dbname}-{stamp}.dump"
    res = subprocess.run([s.pg("pg_dump"), "-U", s.admin_user, "-d", dbname, "-Fc", "-f", str(dump)],
                         env=_env(s), capture_output=True, text=True)
    if res.returncode != 0:
        raise BackupError(f"pg_dump a échoué : {res.stderr.strip()[:500]}")
    with db.connect(s, dbname) as src:
        export = integrity_export(src)
    manifest = {"ref": dump.name, "db": dbname, "at": stamp, "bytes": dump.stat().st_size, "reason": reason,
                "integrity": export}
    dump.with_suffix(".json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    registry.append(conn, "backup", {k: manifest[k] for k in ("ref", "db", "bytes", "reason")} |
                    {"integrity": export["tables"]})
    return manifest


def latest(s: Settings, dbname: str | None = None) -> dict[str, Any] | None:
    files = sorted(s.backups.glob(f"{dbname or s.db_name}-*.json")) if s.backups.exists() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def restore_into(s: Settings, ref: str, target: str) -> None:
    dump = s.backups / ref
    if not dump.exists():
        raise BackupError(f"sauvegarde absente : {ref}")
    db.drop_database(s, target)
    db.create_database(s, target)
    res = subprocess.run([s.pg("pg_restore"), "-U", s.superuser, "-d", target, "--exit-on-error", str(dump)],
                         env=_env(s), capture_output=True, text=True)
    if res.returncode != 0:
        raise BackupError(f"pg_restore a échoué : {res.stderr.strip()[:500]}")
    with psycopg.connect(s.dsn("postgres", s.superuser), autocommit=True) as c:   # réglage de la base d'origine
        c.execute(f'ALTER DATABASE "{target}" SET search_path = public, supervisor')


def restore_drill(conn: psycopg.Connection, s: Settings, ref: str | None = None,
                  health_cmd: list[str] | None = None) -> dict[str, Any]:
    """Restaure la sauvegarde dans une base jetable, vérifie l'intégrité, lance le contrôle de santé de la
    copie de base de Fred sur cette base, puis la supprime (SV-11). La base de production n'est pas touchée."""
    manifest = latest(s) if ref is None else json.loads((s.backups / ref).with_suffix(".json").read_text("utf-8"))
    if not manifest:
        raise BackupError("aucune sauvegarde")
    target = f"fred_drill_{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    result: dict[str, Any] = {"ref": manifest["ref"], "database": target}
    try:
        restore_into(s, manifest["ref"], target)
        with db.connect(s, target) as c:
            result["integrity_diffs"] = compare(manifest["integrity"], integrity_export(c))
        if health_cmd:
            env = {**os.environ, "FRED_DB_NAME": target, "FRED_HOME": str(s.fred_repo), "PYTHONIOENCODING": "utf-8"}
            h = subprocess.run(health_cmd, env=env, capture_output=True, text=True, timeout=300)
            result["health"] = {"returncode": h.returncode, "output": (h.stdout + h.stderr)[-2000:]}
        result["ok"] = not result["integrity_diffs"] and (not health_cmd or result["health"]["returncode"] == 0)
    except (BackupError, psycopg.Error, subprocess.TimeoutExpired) as exc:
        result.update(ok=False, error=str(exc)[:500])
    finally:
        db.drop_database(s, target)
    registry.append(conn, "restore_drill", {k: v for k, v in result.items() if k != "health"} |
                    {"health_returncode": (result.get("health") or {}).get("returncode")})
    return result


def release_health_cmd(s: Settings, release_root: Path) -> list[str]:
    """Contrôle de santé de Fred lancé depuis une version archivée (par défaut la copie de base)."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); sys.argv = ['fred', 'health']; "
            "from fred.cli import main; main()")
    return [str(s.python), "-c", code, str(release_root / "src")]
