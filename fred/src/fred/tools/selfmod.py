"""Outils d'auto-modification (§6.11, phase 3) : proposer, développer, tester en sandbox, soumettre.

Aucun outil ne déploie : seul le superviseur évalue (suite de référence que Fred ne peut pas modifier)
et seul le propriétaire décide d'un déploiement en phase 3. Fred travaille sur une copie de son code dans
l'espace de travail (`selfdev/<id>/`) ; le patch est l'ensemble des fichiers qui diffèrent de la version
en service, stocké en entier avec ses empreintes. Ces outils sont dans la zone de Fred : il peut les changer.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import Field

from .. import journal
from ..contracts import ActorContext, EffectClass, ToolArgs, ToolResult
from ..db import jsonb
from ..economics import stages
from ..settings import HOME, ROOT, eur, fmt_eur
from .base import InternalTool, fail, ok
from .files import root as workspace_root
from .files import untrusted
from .sandbox import SandboxRun, SandboxRunArgs

CODE_DIRS = ("src", "prompts", "migrations")
SKIP_PARTS = ("__pycache__", ".pytest_cache", ".egg-info")
MAX_FILES = 40
MAX_BYTES = 1_000_000
MAX_CHARS = 20_000


def _skip(rel: str) -> bool:
    return any(p in rel for p in SKIP_PARTS) or rel.endswith((".pyc", ".pyo"))


def files_of(base: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for d in CODE_DIRS:
        top = base / d
        if top.is_dir():
            for p in sorted(top.rglob("*")):
                rel = p.relative_to(base).as_posix()
                if p.is_file() and not _skip(rel):
                    out[rel] = p.read_bytes()
    return out


def tree_hash(files: dict[str, bytes]) -> str:
    """Empreinte d'arbre, calculée de la même façon par le superviseur."""
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(files[rel]).hexdigest().encode() + b"\n")
    return h.hexdigest()


def diff_hash(changed: dict[str, str | None]) -> str:
    return hashlib.sha256(json.dumps(changed, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _proposal(conn: Any, proposal_id: UUID) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM change_proposals WHERE id = %s", (proposal_id,)).fetchone()


def _devdir(cfg: Any, proposal_id: UUID) -> tuple[Path, str]:
    rel = f"selfdev/{str(proposal_id)[:8]}"
    return workspace_root(cfg) / rel, rel


class InspectSourceArgs(ToolArgs):
    path: str = Field(default="src/fred", min_length=1, max_length=300)


class ProposeChangeArgs(ToolArgs):
    component: str = Field(min_length=3, max_length=200)
    hypothesis: str = Field(min_length=10, max_length=4000)
    success_metric: str = Field(min_length=3, max_length=1000)
    declared_baseline: float | None = None
    max_cost_eur: float = Field(gt=0, le=50)
    rollback_condition: str = Field(min_length=3, max_length=1000)
    goal_id: UUID | None = None


class ProposalArgs(ToolArgs):
    proposal_id: UUID


class InspectSource(InternalTool):
    name = "inspect_source"
    effect = EffectClass.LOCAL_READ
    idempotent = True
    input_model = InspectSourceArgs
    description = ("Lit le code de Fred en service (src, prompts, migrations) ou ses tests (tests) : un dossier "
                   "donne la liste de ses fichiers, un fichier son contenu et son empreinte.")

    def run(self, args: InspectSourceArgs, actor: ActorContext) -> ToolResult:
        rel = args.path.replace("\\", "/").strip("/")
        top = rel.split("/", 1)[0]
        base = HOME if top == "tests" else ROOT
        if top not in (*CODE_DIRS, "tests") or ".." in rel.split("/"):
            return fail("path_refused", "chemins lisibles : src/…, prompts/…, migrations/…, tests/…")
        p = (base / rel).resolve()
        if not str(p).startswith(str(base.resolve())) or not p.exists():
            return fail("not_found", f"absent : {rel}")
        if p.is_dir():
            items = sorted(x.relative_to(base).as_posix() + ("/" if x.is_dir() else "")
                           for x in p.iterdir() if not _skip(x.name))
            return ok({"path": rel, "entries": items[:300]})
        data = p.read_bytes()
        text = data.decode("utf-8", errors="replace")
        return ok({"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                   "content": text[:MAX_CHARS], "truncated": len(text) > MAX_CHARS})


def _external(conn: Any, actor: ActorContext) -> bool:
    """Du contenu externe est-il entré dans ce cycle, ou dans la tâche racine et ses mandats ?"""
    return bool(actor.tainted) or conn.execute(
        """WITH t AS (SELECT id FROM tasks WHERE coalesce(root_id, id) = %s)
           SELECT EXISTS (SELECT 1 FROM web_reads WHERE status = 'ok' AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM cycles WHERE tainted AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM artifacts WHERE untrusted AND task_id IN (SELECT id FROM t))
               OR EXISTS (SELECT 1 FROM sandbox_runs WHERE untrusted AND task_id IN (SELECT id FROM t)) AS e""",
        (actor.root_task_id or actor.task_id,)).fetchone()["e"]


class ProposeChange(InternalTool):
    name = "propose_change"
    input_model = ProposeChangeArgs
    description = ("Ouvre une proposition de modification de Fred (hypothèse, métrique de succès, coût maximal, "
                   "condition de retour arrière) et copie le code en service dans selfdev/<id>/ de l'espace de "
                   "travail pour le développement. Le superviseur mesure lui-même ; rien n'est déployé par Fred.")

    def run(self, args: ProposeChangeArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        cost = eur(args.max_cost_eur)
        if args.goal_id:
            goal = conn.execute("SELECT status FROM goals WHERE id = %s", (args.goal_id,)).fetchone()
            if not goal or goal["status"] != "active":
                return fail("goal_not_active", "objectif inconnu ou non actif")
            st = stages.current(conn, args.goal_id)
            if st is not None and st["remaining"] < cost:
                return fail("stage_budget", f"coût maximal {fmt_eur(cost)} au-delà du reste de la tranche "
                                            f"({fmt_eur(st['remaining'])})")
        tainted = _external(conn, actor)
        files = files_of(ROOT)
        total = sum(len(v) for v in files.values())
        row = conn.execute(
            """INSERT INTO change_proposals (goal_id, task_id, component, hypothesis, success_metric,
                                             declared_baseline, max_cost_eur_micros, rollback_condition, tainted)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (args.goal_id, actor.task_id, args.component, args.hypothesis, args.success_metric,
             args.declared_baseline, cost, args.rollback_condition, tainted)).fetchone()
        dest, rel = _devdir(cfg, row["id"])
        for path, data in files.items():
            p = dest / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        journal.emit(conn, "change_proposed", {"proposal_id": row["id"], "component": args.component,
                                               "tainted": tainted, "max_cost": fmt_eur(cost)},
                     actor="llm", task_id=actor.task_id, root_task_id=actor.root_task_id, trace_id=actor.trace_id)
        return ok({"proposal_id": str(row["id"]), "workspace": rel, "base_commit": tree_hash(files),
                   "files": len(files), "bytes": total, "tainted": tainted})


class ProposePatch(InternalTool):
    name = "propose_patch"
    input_model = ProposalArgs
    description = ("Enregistre le patch d'une proposition : les fichiers de selfdev/<id>/ qui diffèrent du code en "
                   "service, avec leurs empreintes. À refaire après chaque série de modifications.")

    def run(self, args: ProposalArgs, actor: ActorContext) -> ToolResult:
        conn, cfg = self.env.conn, self.env.cfg
        prop = _proposal(conn, args.proposal_id)
        if not prop or prop["status"] not in ("proposed", "developing"):
            return fail("bad_state", "proposition inconnue, soumise ou retirée")
        dest, rel = _devdir(cfg, args.proposal_id)
        if not dest.is_dir():
            return fail("not_found", f"copie de travail absente : {rel}")
        base, work = files_of(ROOT), files_of(dest)
        changed: dict[str, str | None] = {}
        for path in sorted(set(base) | set(work)):
            if path not in work:
                changed[path] = None
            elif base.get(path) != work[path]:
                try:
                    changed[path] = work[path].decode("utf-8")
                except UnicodeDecodeError:
                    return fail("binary", f"fichier non textuel : {path}")
        if not changed:
            return fail("empty", "aucune différence avec le code en service")
        size = sum(len((t or "").encode("utf-8")) for t in changed.values())
        if len(changed) > MAX_FILES or size > MAX_BYTES:
            return fail("too_large", f"{len(changed)} fichiers, {size} octets : au plus {MAX_FILES} et {MAX_BYTES}")
        candidate = dict(base)
        for path, text in changed.items():
            if text is None:
                candidate.pop(path, None)
            else:
                candidate[path] = text.encode("utf-8")
        manifest = [{"path": p, "change": "deleted" if t is None else ("added" if p not in base else "modified"),
                     "sha256": None if t is None else hashlib.sha256(t.encode("utf-8")).hexdigest(),
                     "bytes": 0 if t is None else len(t.encode("utf-8"))} for p, t in changed.items()]
        with conn.transaction():                          # artefact complet ou rien (AM-07)
            art = conn.execute(
                """INSERT INTO change_artifacts (proposal_id, base_commit, candidate_commit, diff_hash, manifest, files)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (args.proposal_id, tree_hash(base), tree_hash(candidate), diff_hash(changed), jsonb(manifest),
                 jsonb(changed))).fetchone()
            conn.execute("UPDATE change_proposals SET status = 'developing', updated_at = now() WHERE id = %s",
                         (args.proposal_id,))
            if _external(conn, actor) or untrusted(conn, [(f"{rel}/{m['path']}", m["sha256"], m["bytes"])
                                                          for m in manifest if m["sha256"]]):
                conn.execute("SELECT change_taint(%s)", (args.proposal_id,))   # contenu entré après l'ouverture
        return ok({"artifact_id": str(art["id"]), "files": manifest, "diff_hash": diff_hash(changed)})


class RunChangeTests(InternalTool):
    name = "run_change_tests"
    effect = EffectClass.SANDBOX_EXEC
    idempotent = True
    input_model = ProposalArgs
    description = ("Contrôle la copie de travail d'une proposition dans la sandbox (compilation de tout le code). "
                   "Pour d'autres essais, sandbox_run dans selfdev/<id>/. Le verdict reste au superviseur.")

    def run(self, args: ProposalArgs, actor: ActorContext) -> ToolResult:
        prop = _proposal(self.env.conn, args.proposal_id)
        if not prop:
            return fail("not_found", "proposition inconnue")
        _, rel = _devdir(self.env.cfg, args.proposal_id)
        inner = SandboxRunArgs(argv=["python", "-m", "compileall", "-q", "src"], cwd=rel,
                               check=f"change-{str(args.proposal_id)[:8]}", reason=args.reason,
                               expected_result=args.expected_result)
        return SandboxRun(self.env).run(inner, actor)


class SubmitChange(InternalTool):
    name = "submit_change_for_evaluation"
    input_model = ProposalArgs
    description = ("Soumet le dernier patch d'une proposition au superviseur. Il l'évalue hors production avec sa "
                   "propre suite de référence ; en phase 3, le déploiement est une décision du propriétaire.")

    def run(self, args: ProposalArgs, actor: ActorContext) -> ToolResult:
        conn = self.env.conn
        prop = _proposal(conn, args.proposal_id)
        if not prop or prop["status"] not in ("proposed", "developing"):
            return fail("bad_state", "proposition inconnue, déjà soumise ou retirée")
        art = conn.execute("""SELECT id, diff_hash, candidate_commit FROM change_artifacts WHERE proposal_id = %s
                              ORDER BY created_at DESC LIMIT 1""", (args.proposal_id,)).fetchone()
        if not art:
            return fail("no_artifact", "aucun patch enregistré (propose_patch)")
        with conn.transaction():
            if _external(conn, actor):
                conn.execute("SELECT change_taint(%s)", (args.proposal_id,))
            conn.execute("UPDATE change_proposals SET status = 'submitted', updated_at = now() WHERE id = %s",
                         (args.proposal_id,))
            conn.execute("INSERT INTO outbox (kind, body, ref_id) VALUES ('result', %s, %s)",
                         (f"Proposition de modification soumise ({prop['component']}) : "
                          f"fred-admin change evaluate {str(args.proposal_id)[:8]}", args.proposal_id))
            journal.emit(conn, "change_submitted", {"proposal_id": args.proposal_id, "artifact_id": art["id"],
                                                    "diff_hash": art["diff_hash"]},
                         actor="llm", task_id=actor.task_id, root_task_id=actor.root_task_id,
                         trace_id=actor.trace_id)
        return ok({"status": "submitted", "artifact_id": str(art["id"]),
                   "next": "évaluation par le superviseur, puis décision du propriétaire"})


SELFMOD_TOOLS = (InspectSource, ProposeChange, ProposePatch, RunChangeTests, SubmitChange)
