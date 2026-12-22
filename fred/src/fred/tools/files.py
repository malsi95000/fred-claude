"""Outils fichiers (§7.1) : l'espace de travail `workspace/` de Fred, et rien d'autre.

Lecture et liste : effet `local_read` (permission accordée par le propriétaire, révocable). Écriture :
effet `internal` (données de Fred). Chemins relatifs uniquement ; tout chemin absolu, toute remontée
(`..`), tout nom réservé de Windows ou tout lien qui sortirait de l'espace de travail est refusé. Taille
d'un fichier et volume total bornés.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Iterable, Literal

import psycopg
from pydantic import Field

from ..contracts import ActorContext, EffectClass, ToolArgs, ToolResult
from ..settings import HOME, Config
from .base import InternalTool, fail, ok
from .web import wrap_untrusted

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')


class WorkspaceError(ValueError):
    pass


def root(cfg: Config) -> Path:
    d = Path(cfg.section("workspace").get("dir", "var/workspace"))
    if not d.is_absolute():
        d = HOME / d
    d.mkdir(parents=True, exist_ok=True)
    return d.resolve()


def resolve(cfg: Config, rel: str) -> tuple[Path, str]:
    """(chemin absolu sûr, chemin relatif normalisé) ; lève WorkspaceError sinon."""
    if not rel or rel != rel.strip():
        raise WorkspaceError("chemin vide ou entouré d'espaces")
    text = rel.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("~"):
        raise WorkspaceError("chemin absolu refusé : chemins relatifs à l'espace de travail uniquement")
    parts = PurePosixPath(text).parts
    if not parts or any(p in ("..", "") for p in parts):
        raise WorkspaceError("remontée hors de l'espace de travail refusée")
    for p in parts:
        if BAD_CHARS.search(p) or p.split(".")[0].upper() in RESERVED or p.endswith((" ", ".")):
            raise WorkspaceError(f"nom de fichier refusé : {p[:60]}")
    base = root(cfg)
    full = (base / Path(*parts)).resolve()
    if full != base and not full.is_relative_to(base):
        raise WorkspaceError("chemin hors de l'espace de travail refusé")
    return full, "/".join(parts)


def used_bytes(cfg: Config) -> int:
    return sum(p.stat().st_size for p in root(cfg).rglob("*") if p.is_file())


SHORT_BYTES = 32         # en dessous, un même contenu ailleurs n'est qu'une coïncidence : le chemin doit concorder


def untrusted(conn: psycopg.Connection, files: Iterable[tuple[str, str, int]]) -> bool:
    """Un de ces fichiers (chemin, empreinte, taille) a-t-il été produit après une lecture externe ?

    Reconnu par son empreinte, même copié ou renommé ; un contenu court doit aussi porter le même nom, un fichier vide
    ne transporte rien. Pendant une exécution contaminée, tout fichier apparu depuis son lancement est suspect."""
    known = [(p.lower(), h, n >= SHORT_BYTES) for p, h, n in files if n]
    if not known:
        return False
    paths, hashes, long = (list(c) for c in zip(*known))
    return conn.execute(
        """WITH f AS (SELECT * FROM unnest(%(p)s::text[], %(h)s::text[], %(l)s::boolean[]) AS x(path, hash, long))
           SELECT EXISTS (SELECT 1 FROM f JOIN artifacts a ON a.content_hash = f.hash
                          WHERE a.untrusted AND (f.long OR lower(a.name) = f.path))
               OR EXISTS (SELECT 1 FROM f JOIN (SELECT o->>'sha256' AS hash, lower(o->>'path') AS path
                                                FROM sandbox_runs r, jsonb_array_elements(r.files) o
                                                WHERE r.untrusted) s ON s.hash = f.hash
                          WHERE f.long OR s.path = f.path)
               OR EXISTS (SELECT 1 FROM f, sandbox_runs r
                          WHERE r.untrusted AND r.status = 'running' AND NOT f.hash = ANY(r.before_hashes)
                            AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.content_hash = f.hash)) AS u""",
        {"p": paths, "h": hashes, "l": long}).fetchone()["u"]


PLAIN_NAME = re.compile(r"[\w.-]{1,40}(/[\w.-]{1,40}){0,9}")


def talking_names(conn: psycopg.Connection, paths: list[str]) -> bool:
    """Un de ces noms, choisi après une lecture externe, est-il assez libre pour porter un texte ?"""
    odd = [p for p in paths if not PLAIN_NAME.fullmatch(p)]
    return bool(odd) and conn.execute(
        """SELECT EXISTS (SELECT 1 FROM artifacts WHERE untrusted AND name = ANY(%(p)s))
               OR EXISTS (SELECT 1 FROM sandbox_runs r, jsonb_array_elements(r.files) o
                          WHERE r.untrusted AND o->>'path' = ANY(%(p)s)) AS u""", {"p": odd}).fetchone()["u"]


class WriteFileArgs(ToolArgs):
    path: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=1_000_000)
    mode: Literal["overwrite", "append"] = "overwrite"


class ReadFileArgs(ToolArgs):
    path: str = Field(min_length=1, max_length=200)


class ListFilesArgs(ToolArgs):
    path: str = Field(default=".", max_length=200)


class WriteFile(InternalTool):
    name = "write_file"
    mandate = True
    effect = EffectClass.INTERNAL
    idempotent = True
    input_model = WriteFileArgs
    description = ("Écrit un fichier texte dans l'espace de travail (chemin relatif). Le fichier compte comme "
                   "document de la tâche : son nom peut servir de contrôle d'acceptation.")

    def run(self, args: WriteFileArgs, actor: ActorContext) -> ToolResult:
        cfg, conn, task = self.env.cfg, self.env.conn, self.env.task or {}
        ws = cfg.section("workspace")
        try:
            full, rel = resolve(cfg, args.path)
        except WorkspaceError as exc:
            return fail("path_refused", str(exc))
        data = args.content.encode("utf-8")
        previous = full.read_bytes() if args.mode == "append" and full.is_file() else b""
        new = previous + data
        if len(new) > int(ws.get("max_file_bytes", 200_000)):
            return fail("too_large", f"fichier de {len(new)} octets > {ws.get('max_file_bytes')} autorisés")
        current = full.stat().st_size if full.is_file() else 0
        if used_bytes(cfg) - current + len(new) > int(ws.get("max_total_bytes", 20_000_000)):
            return fail("quota", "volume total de l'espace de travail atteint")
        digest = hashlib.sha256(new).hexdigest()
        external = bool(new) and (actor.tainted or untrusted(conn, [(rel, hashlib.sha256(previous).hexdigest(),
                                                                     len(previous))]))
        with conn.transaction():                    # inscrit d'abord : un contenu refusé par la base n'est pas écrit
            row = conn.execute(
                """INSERT INTO artifacts (task_id, goal_id, name, content, content_hash, untrusted)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (actor.task_id, task.get("goal_id"), rel, new.decode("utf-8", errors="replace"), digest,
                 external)).fetchone()
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(new)
        return ok({"path": rel, "bytes": len(new), "content_hash": digest, "artifact_id": str(row["id"])},
                  evidence=[{"kind": "artifact_new", "fingerprint": f"file:{rel}:{digest}", "ref": str(row["id"])}])


class ReadFile(InternalTool):
    name = "read_file"
    mandate = True
    effect = EffectClass.LOCAL_READ
    idempotent = True
    input_model = ReadFileArgs
    description = ("Lit un fichier texte de l'espace de travail (chemin relatif). S'il reprend du contenu externe, le "
                   "cycle devient contaminé.")

    def run(self, args: ReadFileArgs, actor: ActorContext) -> ToolResult:
        cfg = self.env.cfg
        try:
            full, rel = resolve(cfg, args.path)
        except WorkspaceError as exc:
            return fail("path_refused", str(exc))
        if not full.is_file():
            return fail("not_found", f"fichier absent : {rel}")
        limit = int(cfg.section("workspace").get("max_read_bytes", 50_000))
        raw = full.read_bytes()
        content, external = raw[:limit].decode("utf-8", errors="replace").replace("\x00", "\ufffd"), False
        if untrusted(self.env.conn, [(rel, hashlib.sha256(raw).hexdigest(), len(raw))]):
            content, external = wrap_untrusted(content), True
        return ToolResult(status="succeeded", untrusted_content=external,
                          data={"path": rel, "content": content, "bytes": len(raw), "truncated": len(raw) > limit})


class ListFiles(InternalTool):
    name = "list_files"
    mandate = True
    effect = EffectClass.LOCAL_READ
    idempotent = True
    input_model = ListFilesArgs
    description = "Liste les fichiers de l'espace de travail (200 au plus)."

    def run(self, args: ListFilesArgs, actor: ActorContext) -> ToolResult:
        cfg = self.env.cfg
        base = root(cfg)
        try:
            start = base if args.path in (".", "", "./") else resolve(cfg, args.path)[0]
        except WorkspaceError as exc:
            return fail("path_refused", str(exc))
        if not start.exists():
            return ok({"files": []})
        files = sorted(p for p in start.rglob("*") if p.is_file())[:200]
        result = ok({"files": [{"path": p.relative_to(base).as_posix(), "bytes": p.stat().st_size} for p in files]})
        result.untrusted_content = talking_names(self.env.conn, [f["path"] for f in result.data["files"]])
        return result
