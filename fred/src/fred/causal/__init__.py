"""Raisonnement causal (§8.5, phase 6) : une cause n'est établie que par une expérience contrôlée.

Le LLM propose des causes concurrentes et un plan : une mesure (toujours la même commande), un témoin inchangé,
des variantes qui changent chacune un seul endroit, et ce que chaque cause en attend. La base fige ces prédictions
avant la première exécution, lit elle-même le résultat dans ce que le programme affiche, puis rend le verdict.
La disparition d'un symptôme après une action ne suffit pas : il faut le témoin, les répétitions et les rivales.

Le verdict vaut pour la mesure menée, pas au-delà : la base ne juge ni si cette mesure représente bien le problème, ni
si une variante corrige la cause au lieu d'imposer la bonne valeur. Le dossier du vérificateur montre de quoi en juger.

Chaque exécution part d'une copie neuve des fichiers, prise une fois au début : ni la variante précédente, ni un
autre worker ne changent ce qui est comparé. L'espace de travail de Fred n'est jamais modifié.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from .. import journal
from ..contracts import ActorContext, ExperimentPlan, MemoryRecord, RecordStatus
from ..db import jsonb, set_actor
from ..settings import HOME, Config
from ..tools import measure
from ..tools.files import PLAIN_NAME, WorkspaceError, resolve, root, untrusted
from ..tools.measure import Files, PlanError, load
from ..tools.sandbox import _text, state_hash
from ..tools.web import wrap_untrusted

HIDDEN = "détail non montré : il vient d'une lecture externe (recall_memory donne le texte des causes, par leur ref)"
OUTCOME_FR = {"gone": "disparaît", "persists": "persiste", "invalid": "mesure inutilisable", "unstable": "instable",
              "missing": "non exécuté"}
STATUS_FR = {"open": "ouvert", "established": "cause établie par une expérience",
             "replaced": "remplacé par un problème plus récent, aux causes différentes"}
PROBE_CHARS = 20_000                # texte gardé de chaque fichier de la mesure
MIN_RUN_SECONDS = 5                 # en dessous, le démarrage du conteneur prendrait l'essentiel du délai

# Attribution explicite d'une cause. Filtre lexical, pas une preuve : il évite qu'une supposition soit rangée parmi
# les faits ; la vérification indépendante et le statut des souvenirs restent les vrais garde-fous. Parler de la cause
# (la chercher, dire qu'elle est inconnue) n'en affirme aucune.
_CAUSE = r"\bcauses?(?: (?:racine|réelle|vraie|principale|première|unique|exacte|commune))?(?: (?:de|du|des)\b[^.,;:!?\n]*?| d'[^.,;:!?\n]*?)?"
CLAIM_RE = re.compile(
    rf"{_CAUSE},? (?:c'est|est|sont|était|étaient|serait|vient|viennent|provient|réside|se trouve)\b"
    rf"|{_CAUSE} ?:(?! ?(?:in|non )?(?:connue|établie|trouvée))"
    r"|(?<!quelle )\b(?:est|sont|était|étaient|voilà|voici) (?:pas |bien |donc |aussi |sûrement )?"
    r"(?:l[ae]s?|l'|une?|sa|leur|une des|la seule|la vraie) ?(?:\w+ )?causes?\b"
    r"|\bcauses? (?:racine )?(?:établie|trouvée|identifiée|confirmée|prouvée)s?\b"
    r"|\bcausée?s? par\b|\bprovoqu(?:e|ent|ée?s?|ait)\b|\bà cause d|\bdue?s? à\b"
    r"|\brésulte(?:nt)? d|\bs'explique(?:nt)? par\b|\broot cause (?:is|was)\b|\bcaused by\b|\bbecause of\b|\bdue to\b", re.IGNORECASE)
NO_CLAIM_RE = re.compile(
    r"\b(?:chercher|rechercher|trouver|établir|départager|diagnostiquer|identifier|déterminer|connaître|comprendre|isoler)"
    rf" (?:l[ae]s?|une?|sa|leurs?) {_CAUSE} ?:"
    rf"|{_CAUSE} (?:est|sont|était|reste|restent) (?:encore |toujours |pas )*(?:inconnue?s?|incertaine?s?|introuvables?|à \w+|non (?!pas)\w+|"
    r"pas (?:encore |toujours )?(?:connue|établie|trouvée|identifiée|prouvée))"
    r"|\b(?:aucune|sans|quelle) causes?\b[^.,;:!?\n]*", re.IGNORECASE)


def claims_cause(text: str) -> bool:
    text = re.sub("[ \u00a0\u202f]+", " ", text.replace("’", "'"))
    return bool(CLAIM_RE.search(NO_CLAIM_RE.sub(" ", text)))


def established(conn: psycopg.Connection, refs: list[str]) -> bool:
    """Une de ces sources est-elle une cause établie ? L'expérience ne suffit pas : elle en a aussi écarté d'autres."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM causal_findings f WHERE f.verdict = 'supported'
                          AND 'memory:' || f.memory_id = ANY(%s)) AS e""", (refs,)).fetchone()["e"]


# ---------------------------------------------------------------------------
# Fichiers : une copie en mémoire, matérialisée à neuf pour chaque exécution
# ---------------------------------------------------------------------------

def _state(files: Files) -> dict[str, tuple[int, str]]:
    return {p: (len(b), hashlib.sha256(b).hexdigest()) for p, b in files.items()}


def _materialize(files: Files, dirs: list[str], dest: Path) -> None:
    dest.mkdir(parents=True)
    for d in dirs:
        (dest / d).mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        (dest / rel).write_bytes(data)


# ---------------------------------------------------------------------------
# Moteur
# ---------------------------------------------------------------------------

class CausalEngine:
    """Contrat `CausalReasoningEngine` (§4.2) ; `execute` mène l'expérience entre le plan et le verdict."""

    def __init__(self, conn: psycopg.Connection, cfg: Config, sandbox: Any = None, cycle_id: UUID | None = None,
                 deadline: float | None = None):
        """`cycle_id` : cycle de l'appelant, jamais celui d'un autre worker ; `deadline` : sa fin (time.monotonic)."""
        self.conn, self.cfg, self.sandbox, self.cycle_id, self.deadline = conn, cfg, sandbox, cycle_id, deadline
        self.settings = cfg.section("causal")
        self._ready: dict[UUID, tuple[list[Files], list[str]]] = {}     # fichiers de chaque bras, le témoin d'abord
        self.control: dict[str, Any] = {}                               # état du témoin du dernier plan

    def _ids(self, actor: ActorContext) -> dict[str, Any]:
        return {"task_id": actor.task_id, "root_task_id": actor.root_task_id, "trace_id": actor.trace_id}

    # --- causes concurrentes -------------------------------------------------

    def generate_hypotheses(self, actor: ActorContext, problem: str, causes: list[str]) -> list[UUID]:
        conn = self.conn
        with conn.transaction():
            pid = conn.execute("SELECT causal_open(%s, %s, %s, %s, %s) AS id",
                               (actor.task_id, self.cycle_id, problem, causes, actor.tainted)).fetchone()["id"]
            ids = [r["memory_id"] for r in conn.execute(
                "SELECT memory_id FROM causal_hypotheses WHERE problem_id = %s ORDER BY label", (pid,)).fetchall()]
            journal.emit(conn, "causal_problem_opened", {"problem_id": pid, "hypotheses": ids}, actor="llm",
                         **self._ids(actor))
        return ids

    def problem_of(self, hypothesis_ids: list[UUID]) -> UUID:
        rows = self.conn.execute("SELECT DISTINCT problem_id FROM causal_hypotheses WHERE memory_id = ANY(%s)",
                                 (hypothesis_ids,)).fetchall()
        if len(rows) != 1:
            raise PlanError("les causes à départager appartiennent à un même problème")
        return rows[0]["problem_id"]

    # --- plan ------------------------------------------------------------------

    def _variant(self, files: Files, n: int, path: str, old: str, new: str) -> tuple[str, bytes]:
        try:
            _, rel = resolve(self.cfg, path)
        except WorkspaceError as exc:
            raise PlanError(f"variante {n} : {exc}") from exc
        if rel not in files:
            raise PlanError(f"variante {n} : fichier absent de l'espace de travail : {rel}")
        try:
            text = files[rel].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PlanError(f"variante {n} : {rel} n'est pas un fichier texte") from exc
        times = text.count(old)
        if times != 1:
            raise PlanError(f"variante {n} : le passage « old » apparaît {times} fois dans {rel}, il en faut une seule")
        data = text.replace(old, new).encode("utf-8")
        if len(data) > int(self.cfg.section("workspace").get("max_file_bytes", 200_000)):
            raise PlanError(f"variante {n} : fichier trop grand")
        if measure.signature(rel, data) == measure.signature(rel, files[rel]):
            raise PlanError(f"variante {n} : le changement ne modifie pas ce que fait {rel} (commentaire ou mise en page)")
        return rel, data

    def _timeout(self, asked: int | None, runs: int) -> int:
        """Délai d'une exécution : la durée d'une expérience et le temps restant du cycle, partagés entre toutes. Les
        démarrages de conteneur s'y ajoutent : une expérience peut finir un peu après son cycle, le battement le prévoit."""
        sandbox, total = self.cfg.section("sandbox"), float(self.settings.get("max_total_seconds", 240))
        left = total if self.deadline is None else min(total, self.deadline - time.monotonic())
        limit = min(int(asked or sandbox.get("default_timeout_seconds", 60)), int(sandbox.get("max_timeout_seconds", 300)),
                    int(left // runs))
        if left // runs < MIN_RUN_SECONDS:
            raise PlanError(f"{max(0, int(left))} s disponibles pour {runs} exécutions : réduisez les variantes ou les "
                            "répétitions, ou finissez ce cycle et menez l'expérience au début du suivant")
        return limit

    def design_discriminating_tests(self, actor: ActorContext, hypothesis_ids: list[UUID], plan: ExperimentPlan,
                                    execution_id: UUID | None = None) -> list[UUID]:
        """Inscrit le plan et ses prédictions ; rien n'est exécuté. La base refuse un test qui ne départage rien."""
        conn = self.conn
        problem = self.problem_of(hypothesis_ids)
        base = root(self.cfg)
        try:
            cwd = "." if plan.cwd in ("", ".", "./") else resolve(self.cfg, plan.cwd)[1]
        except WorkspaceError as exc:
            raise PlanError(str(exc)) from exc
        files, dirs = load(base)
        if cwd != "." and cwd not in dirs:
            raise PlanError(f"dossier absent de l'espace de travail : {cwd}")
        limit = self._timeout(plan.timeout_seconds, (1 + len(plan.variants)) * plan.replays)
        m = measure.resolved(plan.argv, cwd, files)
        inputs, depends = measure.inputs(files), measure.closure(m.seeds, files, cwd, m.roots)
        direct = set().union(*(measure.uses(p, files, cwd, m.roots) for p in m.probe))
        self.control = control = {"state_hash": state_hash(_state(files)), "inputs": inputs, "depends": sorted(depends)}
        arms, variants = [files], []
        for n, v in enumerate(plan.variants, 1):
            rel, data = self._variant(files, n, v.path, v.old, v.new)
            changed = {**files, rel: data}
            uses = measure.closure(m.seeds, changed, cwd, m.roots)
            arms.append(changed)
            variants.append({**v.model_dump(), "path": rel, "state_hash": state_hash(_state(changed)),
                             "inputs": {**inputs, rel: measure.signature(rel, data)}, "depends": sorted(uses | {rel}),
                             "link": "direct" if rel in direct else "indirect" if rel in depends | uses else "unseen"})
        changed_paths = {v["path"] for v in variants}               # le vérificateur lit d'abord les tests qui les emploient
        probe = sorted(m.probe, key=lambda p: (not changed_paths & measure.closure([p], files, cwd, m.roots), p))
        texts = {p: _text(files[p].decode("utf-8", "replace")) for p in probe}
        external = actor.tainted or untrusted(conn, [(p, h, n) for p, (n, h) in _state(files).items()])
        spec = {"argv": plan.argv, "cwd": cwd, "measure": measure.key(plan.argv, cwd),
                "instrument": [{"path": p, "sha256": hashlib.sha256(files[p]).hexdigest(),
                                "text": texts[p][:PROBE_CHARS], "chars": len(texts[p])}
                               for p in probe],
                "done_text": plan.done_text, "symptom_text": plan.symptom_text, "replays": plan.replays,
                "timeout_s": limit, "runner": self.sandbox.name, "image": self.sandbox.image,
                "untrusted": external, "control": control, "variants": variants,
                "execution_id": str(execution_id) if execution_id else None}
        with conn.transaction():
            eid = conn.execute("SELECT causal_design(%s, %s, %s) AS id",
                               (problem, self.cycle_id, jsonb(spec))).fetchone()["id"]
            journal.emit(conn, "causal_experiment_designed",       # le journal chaîné date les prédictions
                         {"experiment_id": eid, "problem_id": problem, "control": control["state_hash"],
                          "variants": [{"state": v["state_hash"], "predictions": v["predictions"]} for v in variants]},
                         actor="llm", **self._ids(actor))
        self._ready[eid] = (arms, dirs)
        return [eid]

    # --- exécution ---------------------------------------------------------------

    def execute(self, actor: ActorContext, experiment_id: UUID) -> None:
        """Répétitions entrelacées (témoin, variantes, témoin…) : une dérive de la machine touche tous les bras.

        S'arrête au premier résultat qui rend l'expérience inutilisable. Une panne la fait abandonner : elle ne
        compte ni pour ni contre une cause, et peut être refaite."""
        conn = self.conn
        arms, dirs = self._ready.pop(experiment_id)
        e = conn.execute("SELECT argv, cwd, replays, timeout_s FROM causal_experiments WHERE id = %s",
                         (experiment_id,)).fetchone()
        limit = int(self.cfg.section("sandbox").get("max_output_chars", 20000))
        place, started = work_dir(self.cfg) / str(experiment_id), time.monotonic()
        previous: list[str] = []
        try:
            for replay in range(1, e["replays"] + 1):
                seen: list[str] = []
                for arm, files in enumerate(arms):
                    if time.monotonic() - started > float(self.settings.get("max_total_seconds", 240)):
                        raise PlanError("durée totale dépassée : réduisez la mesure, les variantes ou les répétitions")
                    run_id = conn.execute("SELECT causal_run_start(%s, %s, %s) AS id",
                                          (experiment_id, arm, replay)).fetchone()["id"]
                    copy = place / f"{arm}-{replay}"
                    _materialize(files, dirs, copy)
                    res = self.sandbox.run(list(e["argv"]), copy, e["cwd"], e["timeout_s"])
                    if res.error:
                        raise PlanError(f"panne de la sandbox : {res.error}")
                    if max(len(res.stdout or ""), len(res.stderr or "")) >= limit:     # symptôme peut-être coupé
                        raise PlanError(f"la mesure affiche trop de texte : moins de {limit} caractères")
                    out = conn.execute("SELECT causal_run_finish(%s, %s, %s, %s, %s, %s) AS o",
                                       (run_id, res.exit_code, res.timed_out, res.duration_ms, _text(res.stdout),
                                        _text(res.stderr))).fetchone()["o"]
                    shutil.rmtree(copy, ignore_errors=True)
                    seen.append(out)
                    if out == "invalid" or (arm == 0 and out != "persists"):
                        return
                if previous and seen != previous:           # résultat instable : inutile de continuer
                    return
                previous = seen
        except Exception as exc:
            message = getattr(getattr(exc, "diag", None), "message_primary", None) or str(exc)
            self.abort(actor, experiment_id, message)
            raise
        finally:
            shutil.rmtree(place, ignore_errors=True)

    def abort(self, actor: ActorContext, experiment_id: UUID, reason: str) -> None:
        conn = self.conn
        try:
            conn.execute("SELECT causal_abort(%s, %s)", (experiment_id, reason))
        except psycopg.errors.RaiseException:              # déjà close par la reprise d'un autre worker
            return
        journal.emit(conn, "causal_experiment_aborted", {"experiment_id": experiment_id, "reason": reason[:300]},
                     **self._ids(actor))

    # --- verdict -------------------------------------------------------------------

    def evaluate_evidence(self, actor: ActorContext, experiment_id: UUID) -> list[MemoryRecord]:
        """Verdict calculé par la base ; renvoie les souvenirs des causes départagées (aucun si rien ne l'est). Sans
        verdict, l'expérience est abandonnée avec le vrai motif et peut être refaite."""
        try:
            return self._evaluate(actor, experiment_id)
        except psycopg.Error as exc:
            self.abort(actor, experiment_id, f"verdict impossible : {exc.diag.message_primary or exc}")
            raise

    def _evaluate(self, actor: ActorContext, experiment_id: UUID) -> list[MemoryRecord]:
        conn = self.conn
        with conn.transaction():
            set_actor(conn, actor.root_task_id, actor.depth)
            status = conn.execute("SELECT causal_evaluate(%s) AS s", (experiment_id,)).fetchone()["s"]
            found = conn.execute(
                """SELECT m.*, f.verdict, h.label FROM causal_findings f JOIN memory_records m ON m.id = f.memory_id
                   JOIN causal_hypotheses h ON h.memory_id = m.id WHERE f.experiment_id = %s ORDER BY h.label""",
                (experiment_id,)).fetchall()
            journal.emit(conn, "causal_experiment_evaluated",
                         {"experiment_id": experiment_id, "status": status,
                          "verdicts": {r["label"]: r["verdict"] for r in found}}, actor="kernel", **self._ids(actor))
            for r in found:
                journal.emit(conn, "memory_status_changed", {"record_id": r["id"], "status": r["status"],
                                                             "reason": f"experiment:{experiment_id}"}, **self._ids(actor))
        return [MemoryRecord.model_validate({k: r[k] for k in MemoryRecord.model_fields}) for r in found]

    def promote_procedure(self, actor: ActorContext, record_id: UUID) -> RecordStatus:
        """Promotion sur preuves (§8.3) : la base compte les applications réussies et vérifiées, ou refuse."""
        conn = self.conn
        try:
            with conn.transaction():
                set_actor(conn, actor.root_task_id, actor.depth)
                conn.execute("SELECT memory_set_status(%s, 'validated', 'preuves constatées par le noyau', NULL)",
                             (record_id,))
                journal.emit(conn, "memory_promoted", {"memory_id": record_id}, actor="kernel", **self._ids(actor))
        except psycopg.errors.RaiseException as exc:
            journal.emit(conn, "memory_status_refused", {"memory_id": record_id, "target": "validated",
                                                         "reason": exc.diag.message_primary}, actor="kernel",
                         **self._ids(actor))
        with conn.transaction():
            set_actor(conn, actor.root_task_id, actor.depth)
            row = conn.execute("SELECT status FROM memory_records WHERE id = %s", (record_id,)).fetchone()
        if row is None:
            raise LookupError("souvenir introuvable dans ce contexte")
        return RecordStatus(row["status"])


def work_dir(cfg: Config) -> Path:
    d = Path(cfg.section("sandbox").get("work_dir", "var/sandbox"))
    return (d if d.is_absolute() else HOME / d) / "experiments"


def recover(conn: psycopg.Connection, cfg: Config) -> int:
    """Expériences interrompues avec leur cycle (crash) : abandonnées, leurs copies effacées."""
    rows = conn.execute(
        """SELECT e.id, e.task_id, t.root_id FROM causal_experiments e JOIN tasks t ON t.id = e.task_id
           JOIN cycles c ON c.id = e.cycle_id WHERE e.status = 'running' AND c.ended_at IS NOT NULL""").fetchall()
    n = 0
    for r in rows:
        try:
            conn.execute("SELECT causal_abort(%s, 'interrompue par un crash')", (r["id"],))
        except psycopg.errors.RaiseException:              # un autre worker vient de la clore
            continue
        shutil.rmtree(work_dir(cfg) / str(r["id"]), ignore_errors=True)
        journal.emit(conn, "causal_experiment_aborted", {"experiment_id": r["id"], "reason": "crash"}, task_id=r["task_id"],
                     root_task_id=r["root_id"])
        n += 1
    return n


# ---------------------------------------------------------------------------
# Lectures
# ---------------------------------------------------------------------------

def problems(conn: psycopg.Connection, task_id: UUID | None = None, limit: int = 3, full: bool = False,
             ids: list[UUID] | None = None, first: list[UUID] | None = None, lead: str | None = None) -> list[dict[str, Any]]:
    """Problèmes, causes et verdicts, du plus récent au plus ancien ; `first` (des problèmes) puis `lead` (un statut)
    passent devant. `full` : avec les expériences détaillées, celle qui a conclu en tête. `tried` compte toutes les
    expériences, montrées ou non."""
    rows = conn.execute(
        """SELECT p.id, p.task_id, p.statement, p.status, p.untrusted, p.cause_id, p.created_at, p.closed_at, t.title AS task
           FROM causal_problems p JOIN tasks t ON t.id = p.task_id
           WHERE (%(t)s::uuid IS NULL OR p.task_id = %(t)s) AND (%(i)s::uuid[] IS NULL OR p.id = ANY(%(i)s))
           ORDER BY p.id = ANY(%(f)s) DESC, p.status = %(l)s DESC, p.created_at DESC LIMIT %(n)s""",
        {"t": task_id, "i": ids, "n": limit, "f": first or [], "l": lead or ""}).fetchall()
    for p in rows:
        p["hypotheses"] = conn.execute(
            """SELECT h.label, h.memory_id, h.cause, m.status AS memory_status, f.verdict, f.reason
               FROM causal_hypotheses h JOIN memory_records m ON m.id = h.memory_id
               LEFT JOIN causal_findings f ON f.memory_id = h.memory_id
               WHERE h.problem_id = %s ORDER BY h.label""", (p["id"],)).fetchall()
        p["experiments"] = conn.execute(
            """SELECT id, status, reason, untrusted, created_at FROM causal_experiments WHERE problem_id = %s
               ORDER BY status = 'conclusive' DESC, created_at DESC LIMIT 5""", (p["id"],)).fetchall()
        p["tried"] = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, count(*) AS n FROM causal_experiments WHERE problem_id = %s GROUP BY status ORDER BY status",
            (p["id"],)).fetchall()}
        for e in p["experiments"] if full else []:
            e |= conn.execute("SELECT argv, cwd, instrument, done_text, symptom_text, replays, timeout_s, runner "
                              "FROM causal_experiments WHERE id = %s", (e["id"],)).fetchone()
            e["arms"] = conn.execute(
                """SELECT a.arm, a.factor, a.path, a.old_text, a.new_text, a.link, a.seen, o.observed, o.done,
                          (SELECT jsonb_object_agg(h.label, x.predicted) FROM causal_predictions x
                           JOIN causal_hypotheses h ON h.memory_id = x.memory_id
                           WHERE x.experiment_id = a.experiment_id AND x.arm = a.arm) AS predictions
                   FROM causal_arms a JOIN causal_observations o ON o.experiment_id = a.experiment_id AND o.arm = a.arm
                   WHERE a.experiment_id = %s ORDER BY a.arm""", (e["id"],)).fetchall()
    return rows


def searching(conn: psycopg.Connection, task_id: UUID) -> bool:
    """La tâche a-t-elle un problème à départager ? Sinon, l'outil d'expérience ne lui est pas présenté."""
    return conn.execute("SELECT 1 FROM causal_problems WHERE task_id = %s AND status = 'open' LIMIT 1",
                        (task_id,)).fetchone() is not None


def failed_run(conn: psycopg.Connection, experiment_id: UUID, chars: int) -> dict[str, Any] | None:
    """L'exécution qui a rendu la mesure inutilisable, seule montrée : les autres résultats restent à prédire."""
    run = conn.execute("SELECT arm, exit_code, timed_out, stdout, stderr FROM causal_runs WHERE experiment_id = %s AND shown",
                       (experiment_id,)).fetchone()
    return run and {**run, "stdout": _end(run["stdout"], chars), "stderr": _end(run["stderr"], chars)}


def _end(text: str, chars: int) -> str:
    return text if len(text) <= chars else f"[… {len(text) - chars} caractères avant] {text[-chars:]}"


def printed(conn: psycopg.Connection, experiment_id: UUID, chars: int) -> dict[int, str]:
    """Fin de ce que chaque bras a affiché à sa dernière répétition : un symptôme peut cacher une panne."""
    return {r["arm"]: _end((r["stdout"].strip() + "\n" + r["stderr"].strip()).strip(), chars) for r in conn.execute(
        """SELECT DISTINCT ON (arm) arm, stdout, stderr FROM causal_runs WHERE experiment_id = %s AND finished_at IS NOT NULL
           ORDER BY arm, replay DESC""", (experiment_id,)).fetchall()}


CONTEXT_PROBLEMS = 6


def for_context(conn: psycopg.Connection, task_id: UUID) -> list[dict[str, Any]]:
    """Suivi remis à la tâche au cycle suivant, les problèmes ouverts d'abord ; un texte venu d'une lecture externe n'y
    figure pas."""
    out: list[dict[str, Any]] = []
    total = conn.execute("SELECT count(*) AS n, count(*) FILTER (WHERE status = 'open') AS open FROM causal_problems "
                         "WHERE task_id = %s", (task_id,)).fetchone()
    for p in problems(conn, task_id, limit=min(CONTEXT_PROBLEMS, max(3, total["open"])), lead="open"):
        hide = p["untrusted"]
        trials = []
        for n, e in enumerate(p["experiments"]):
            trial = {"id": e["id"], "status": e["status"], "reason": e["reason"]}
            if e["untrusted"]:
                trial["external"] = True
            if n == 0 and p["status"] == "open" and (run := failed_run(conn, e["id"], 600)):
                trial["run"] = HIDDEN if e["untrusted"] else run
            trials.append(trial)
        out.append({"problem_id": p["id"], "problem": HIDDEN if hide else p["statement"], "status": STATUS_FR[p["status"]],
                    "causes": {h["label"]: {"cause": HIDDEN if hide else h["cause"], "verdict": h["verdict"],
                                            "ref": f"memory:{h['memory_id']}"} for h in p["hypotheses"]},
                    "experiments": trials})
    if total["n"] > len(out):
        out.append({"problems_not_shown": total["n"] - len(out)})
    return out


def _shown(text: Any, external: bool, limit: int = 600, total: int | None = None) -> str:
    """Texte montré au vérificateur, coupe annoncée ; `total` : longueur réelle, si la base n'en garde que le début."""
    text = str(text or "")
    if max(len(text), total or 0) > limit:
        text = f"{text[:limit]} […tronqué : {max(len(text), total or 0) - limit} caractères de plus]"
    return wrap_untrusted(text) if external and text else text


def shown_name(path: str, external: bool) -> str:
    """Nom de fichier ou de dossier choisi après une lecture externe : balisé s'il est assez libre pour porter un texte."""
    return wrap_untrusted(path) if external and path != "." and not PLAIN_NAME.fullmatch(path) else path


def _change(old: str, new: str) -> tuple[str, str]:
    """Ancien et nouveau passage ramenés à ce qui diffère : une longue partie commune ne doit pas cacher le changement."""
    if max(len(old), len(new)) <= 600:
        return old, new
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    head, tail = max(0, head - 80), max(0, tail - 80)

    def part(text: str) -> str:
        return ((f"[… {head} caractères identiques] " if head else "") + text[head:len(text) - tail]
                + (f" [{tail} caractères identiques …]" if tail else ""))
    return part(old), part(new)


LINK_FR = {"direct": "importé ou lu directement par la mesure", "indirect": "utilisé par le programme mesuré",
           "unseen": "la mesure ne semble pas utiliser ce fichier"}


def for_verifier(conn: psycopg.Connection, task_id: UUID, claimed: str | None = None,
                 cfg: Config | None = None) -> list[dict[str, Any]]:
    """Dossier du vérificateur : la mesure telle qu'elle était, ce qui a été changé, prédit et observé, avec le verdict de
    la base. Ce que le résultat annoncé cite (experiment:… ou memory:… d'une cause) passe d'abord, même d'une autre tâche."""
    cited = {kind: re.findall(kind + r":([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", (claimed or "").lower())
             for kind in ("experiment", "memory")}
    found = conn.execute(
        """SELECT DISTINCT p.id, p.task_id FROM causal_problems p JOIN causal_hypotheses h ON h.problem_id = p.id
           LEFT JOIN causal_experiments e ON e.problem_id = p.id
           WHERE e.id = ANY(%s::uuid[]) OR h.memory_id = ANY(%s::uuid[])""", (cited["experiment"], cited["memory"])).fetchall()
    own = problems(conn, task_id, full=True, first=[r["id"] for r in found], lead="established")
    others = [r["id"] for r in found if r["task_id"] != task_id][:2]
    return [_told(conn, task_id, p, cfg) for p in own + (problems(conn, full=True, ids=others) if others else [])]


def _told(conn: psycopg.Connection, task_id: UUID, p: dict[str, Any], cfg: Config | None) -> dict[str, Any]:
    out = {"problem": _shown(p["statement"], p["untrusted"]), "verdict": STATUS_FR[p["status"]],
           "causes": {h["label"]: {"cause": _shown(h["cause"], p["untrusted"]), "verdict": h["verdict"]}
                      for h in p["hypotheses"]},
           "experiments_tried": p["tried"], "experiments": []}
    if p["task_id"] != task_id:
        out["from_another_task"] = True
    for e in p["experiments"][:2]:
        external = e["untrusted"]
        paths = [i["path"] for i in e["instrument"]] + [a["path"] for a in e["arms"] if a["path"]]
        written = [r["name"] for r in conn.execute(                # écrits par elle, un de ses mandats ou un programme lancé
            """WITH t AS (SELECT %(t)s::uuid AS id UNION SELECT task_id FROM mandates WHERE parent_task_id = %(t)s)
               SELECT name FROM artifacts WHERE task_id IN (SELECT id FROM t) AND name = ANY(%(p)s)
               UNION SELECT o->>'path' FROM sandbox_runs r, jsonb_array_elements(r.files) o
                WHERE r.task_id IN (SELECT id FROM t) AND o->>'change' <> 'deleted' AND o->>'path' = ANY(%(p)s)
               ORDER BY 1""", {"t": p["task_id"], "p": paths}).fetchall()]
        ends = printed(conn, e["id"], 300)
        told = {"status": e["status"], "reason": e["reason"], "argv": _shown(e["argv"], True) if external else e["argv"],
                "cwd": shown_name(e["cwd"], external), "replays": e["replays"],
                "complete_when_printed": _shown(e["done_text"], external),
                "symptom_when_printed": _shown(e["symptom_text"], external),
                "measure_files": [{"path": shown_name(i["path"], external),
                                   "text_then": _shown(i["text"], external, 2500, i["chars"]),
                                   **_since(cfg, i)} for i in e["instrument"][:4]],
                "files_written_by_this_task": [shown_name(w, external) for w in written], "arms": []}
        if len(e["instrument"]) > 4:
            told["measure_files_not_shown"] = [shown_name(i["path"], external) for i in e["instrument"][4:]]
        if changed := _changed_since(conn, cfg, e["id"]):
            told["files_changed_since"] = [shown_name(c, external) for c in changed]
        for a in e["arms"]:
            old, new = _change(a["old_text"] or "", a["new_text"] or "")
            told["arms"].append({"factor": _shown(a["factor"], external), "path": a["path"] and shown_name(a["path"], external),
                                 **({"link": LINK_FR[a["link"]]} if a["link"] else {}),
                                 "old": _shown(old, external, 1200), "new": _shown(new, external, 1200),
                                 "predicted": a["predictions"], "observed": a["observed"],
                                 **({"result_already_seen_in": a["seen"]} if a["seen"] else {}),
                                 "printed_end": _shown(ends.get(a["arm"]), external)})
        out["experiments"].append(told)
    return out


def _since(cfg: Config | None, file: dict[str, Any]) -> dict[str, Any]:
    """Le fichier de mesure a-t-il changé depuis l'expérience ?"""
    if cfg is None:
        return {}
    try:
        now = hashlib.sha256((root(cfg) / file["path"]).read_bytes()).hexdigest()
    except OSError:
        return {"since": "absent aujourd'hui"}
    return {} if now == file["sha256"] else {"since": "modifié depuis l'expérience"}


def _changed_since(conn: psycopg.Connection, cfg: Config | None, experiment_id: UUID) -> list[str]:
    """Fichiers du programme mesuré qui ne font plus la même chose que lors de l'expérience : son verdict vaut pour eux
    tels qu'ils étaient, pas pour un symptôme apparu depuis."""
    if cfg is None:
        return []
    then = conn.execute("SELECT inputs, depends FROM causal_arms WHERE experiment_id = %s AND arm = 0", (experiment_id,)).fetchone()
    out = []
    for path in then["depends"]:
        try:
            now = measure.signature(path, (root(cfg) / path).read_bytes())
        except OSError:
            now = None
        if now != then["inputs"].get(path):
            out.append(path)
    return sorted(out)


def one_line(p: dict[str, Any]) -> str:
    """Résumé d'un problème pour l'expérience construite par le noyau."""
    def named(verdict: str) -> str:
        return ", ".join(f"{h['label']} : {h['cause'][:120]}" for h in p["hypotheses"] if h["verdict"] == verdict)
    text = f"cause de « {p['statement'][:100]} » : {STATUS_FR[p['status']] if p['status'] != 'open' else 'non établie'}"
    if p["status"] == "established":
        return f"{text} ({named('supported')}) ; écartée(s) : {named('refuted')}"
    return text + (f" ({p['experiments'][0]['reason']})" if p["experiments"] and p["experiments"][0]["reason"] else "")
