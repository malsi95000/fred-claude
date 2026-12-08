"""Versions de Fred (§2.5, fonction 2) : copies figées du code, identifiées par l'empreinte de leur arbre.

Une version contient `src`, `prompts` et `migrations` ; les données et la configuration restent dans le
dossier de Fred (FRED_HOME). La première version enregistrée est la copie de base, immuable. Les
pointeurs `active` et `last_healthy` désignent la version en service et la dernière version saine.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

import psycopg

from . import registry
from .settings import Settings

CODE_DIRS = ("src", "prompts", "migrations")
SKIP_PARTS = ("__pycache__", ".pytest_cache", ".egg-info")


class ReleaseError(Exception):
    pass


def _skip(rel: str) -> bool:
    return any(p in rel for p in SKIP_PARTS) or rel.endswith((".pyc", ".pyo"))


def files_of(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for d in CODE_DIRS:
        base = root / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(root).as_posix()
            if p.is_file() and not _skip(rel):
                out[rel] = p.read_bytes()
    return out


def tree_hash_of(files: dict[str, bytes]) -> str:
    """Même calcul que l'outil propose_patch de Fred : chemin, octet nul, sha256 du contenu, saut de ligne."""
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(files[rel]).hexdigest().encode() + b"\n")
    return h.hexdigest()


def tree_hash(root: Path) -> str:
    return tree_hash_of(files_of(root))


def path_of(s: Settings, h: str) -> Path:
    return s.releases / h


def _write_tree(dest: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.chmod(p, stat.S_IREAD)                        # lecture seule : une version ne change plus


def store(conn: psycopg.Connection, s: Settings, files: dict[str, bytes], kind: str, note: str | None = None,
          proposal_id: Any = None) -> str:
    h = tree_hash_of(files)
    dest = path_of(s, h)
    if not dest.exists():
        tmp = Path(tempfile.mkdtemp(prefix=f".{h[:12]}-", dir=s.releases if s.releases.exists() else None))
        try:
            _write_tree(tmp, files)
            s.releases.mkdir(parents=True, exist_ok=True)
            tmp.rename(dest)                              # visible en entier ou pas du tout
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, onerror=_force)
    row = conn.execute("""INSERT INTO supervisor.releases (hash, kind, path, proposal_id, note)
                          VALUES (%s, %s, %s, %s, %s) ON CONFLICT (hash) DO NOTHING RETURNING hash""",
                       (h, kind, str(dest), proposal_id, note)).fetchone()
    if row:
        registry.append(conn, "release_stored", {"hash": h, "kind": kind, "files": len(files), "note": note})
    return h


def _force(func, path, _exc) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def snapshot(conn: psycopg.Connection, s: Settings, source: Path | None = None, note: str | None = None) -> str:
    """Enregistre le code actuel du dossier de Fred ; la toute première version devient la copie de base."""
    s.releases.mkdir(parents=True, exist_ok=True)
    files = files_of(source or s.fred_repo)
    if not any(k.startswith("src/") for k in files):
        raise ReleaseError(f"aucun code sous {source or s.fred_repo}/src")
    first = get_pointer(conn, "base") is None
    h = store(conn, s, files, "base" if first else "snapshot", note)
    if first:
        for name in ("base", "active", "last_healthy"):
            set_pointer(conn, name, h)
    return h


def find(conn: psycopg.Connection, prefix: str) -> str:
    rows = conn.execute("SELECT hash FROM supervisor.releases WHERE hash LIKE %s LIMIT 2",
                        (prefix.lower() + "%",)).fetchall()
    if len(rows) != 1 or len(prefix) < 6:
        raise ReleaseError("version introuvable ou préfixe ambigu (au moins 6 caractères)")
    return rows[0]["hash"]


def get_pointer(conn: psycopg.Connection, name: str) -> str | None:
    row = conn.execute("SELECT hash FROM supervisor.release_pointers WHERE name = %s", (name,)).fetchone()
    return row["hash"] if row else None


def set_pointer(conn: psycopg.Connection, name: str, h: str) -> None:
    if name == "base" and get_pointer(conn, "base") not in (None, h):
        raise ReleaseError("la copie de base est immuable")
    conn.execute("""INSERT INTO supervisor.release_pointers (name, hash) VALUES (%s, %s)
                    ON CONFLICT (name) DO UPDATE SET hash = EXCLUDED.hash, updated_at = now()""", (name, h))
    registry.append(conn, "release_pointer", {"name": name, "hash": h})


def load(s: Settings, h: str) -> dict[str, bytes]:
    root = path_of(s, h)
    if not root.is_dir():
        raise ReleaseError(f"version absente : {h[:12]}")
    files = files_of(root)
    if tree_hash_of(files) != h:
        raise ReleaseError(f"version {h[:12]} altérée sur le disque")
    return files


def build_candidate(conn: psycopg.Connection, s: Settings, base: str, changed: dict[str, str | None],
                    proposal_id: Any) -> str:
    """Version candidate : la base plus les fichiers modifiés (None : fichier supprimé)."""
    files = dict(load(s, base))
    for rel, text in changed.items():
        if text is None:
            files.pop(rel, None)
        else:
            files[rel] = text.encode("utf-8")
    return store(conn, s, files, "candidate", f"proposition {str(proposal_id)[:8]}", proposal_id)


def listing(conn: psycopg.Connection) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT r.hash, r.kind, r.note, r.created_at, array_agg(p.name) FILTER (WHERE p.name IS NOT NULL) AS pointers
           FROM supervisor.releases r LEFT JOIN supervisor.release_pointers p ON p.hash = r.hash
           GROUP BY r.hash ORDER BY r.created_at""").fetchall()
