"""Mesure avec et sans mémoire (phase 4, §8, D12) : les mêmes cas, joués deux fois dans deux bases jetables,
une fois avec le rappel de la mémoire, une fois sans. La réussite d'un cas est constatée par le noyau (critère
d'objectif `artifact_exists` vérifié, preuve `criterion_met`), jamais déclarée par le modèle ; le coût est celui
des appels LLM enregistrés (réservés puis engagés), relances comprises.

La règle de décision est écrite avant la mesure (§3.5). Tant que le LLM est simulé, le rapport mesure l'outil
et le chemin complet (rappel, déclaration, preuve, coût), pas la qualité d'un vrai modèle : le faux modèle
ci-dessous ne suit une procédure que si le rappel la lui a réellement montrée.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import bootstrap
from ..contracts import LLMRequest
from ..db import connect, jsonb
from ..inference.fake import FakeLLM, Step, call, respond
from ..settings import HOME, Config

RULE = ("Gain retenu si, sur les mêmes cas, le taux de réussite vérifiée avec la mémoire est au moins égal à "
        "celui sans la mémoire, et que l'un des deux s'améliore : taux de réussite plus élevé, ou coût par "
        "réussite plus bas.")


@dataclass(frozen=True)
class Case:
    key: str
    title: str          # la tâche ne dit pas où écrire : c'est l'objet de la procédure
    path: str           # emplacement attendu (critère de l'objectif)
    guess: str          # ce qu'un modèle sans la procédure tente


CASES: tuple[Case, ...] = (
    Case("ventes", "Rédiger le rapport hebdomadaire des ventes", "rapports/ventes-hebdo.md", "ventes.md"),
    Case("sauvegarde", "Consigner la vérification des sauvegardes du serveur", "exploitation/sauvegardes.md",
         "sauvegardes.md"),
    Case("modifications", "Mettre à jour le journal des modifications", "CHANGELOG.md", "CHANGELOG.md"),
    Case("fournisseurs", "Mettre à jour la liste des contacts fournisseurs", "donnees/fournisseurs.csv",
         "contacts.csv"),
    Case("budget", "Préparer la note de budget du mois", "finances/budget-mois.md", "budget.md"),
    Case("installation", "Documenter l'installation du service", "README.md", "README.md"),
)

NOISE = ("Le relecteur principal répond surtout le matin.",
         "Les factures du fournisseur d'hébergement arrivent le 3 du mois.",
         "La sandbox n'a pas d'accès réseau.")


def procedure_text(case: Case) -> str:
    return f"{case.title} : écrire le fichier `{case.path}`, puis clôturer la tâche."


class ProcedureFollowingFakeLLM(FakeLLM):
    """Faux modèle de mesure : suit une procédure SEULEMENT si le rappel l'a mise dans son contexte (déclarée
    avant d'agir par apply_procedure) ; sinon il explore les fichiers puis tente l'emplacement qui lui paraît
    évident. Hors des tâches de mesure (revue…), il clôt le cycle."""

    MEMORY_LINE = re.compile(r"- memory:([0-9a-f-]{36}) \(procédure, validated\) : (.*)")

    def __init__(self, cases: tuple[Case, ...], model: dict[str, Any] | None = None):
        super().__init__([], model=model)
        self.cases = cases

    def next_step(self, request: LLMRequest) -> Step:
        try:                                             # la tâche en cours, lue dans l'état (couche 4)
            title = (json.loads(request.messages[0]["content"]).get("task") or {}).get("title") or ""
        except (IndexError, KeyError, TypeError, ValueError):
            title = ""
        text = "\n".join(str(m.get("content") or "") for m in request.messages[1:] if m.get("role") == "user")
        case = next((c for c in self.cases if c.title == title), None)
        if case is None or any(m.get("role") == "assistant" and any(
                t.get("tool") == "complete_task" for t in m.get("tool_calls") or []) for m in request.messages):
            return respond(call("finish_cycle", summary="rien d'autre"))
        for ref, content in self.MEMORY_LINE.findall(text):
            if case.title in content and f"`{case.path}`" in content:
                return respond(call("apply_procedure", memory_id=f"memory:{ref}",
                                    expected=f"le fichier {case.path} existe"),
                               call("write_file", path=case.path, content=f"# {case.title}\n"),
                               call("complete_task", summary="fait selon la procédure"),
                               call("finish_cycle", summary="fin"))
        if not any(m.get("role") == "tool" for m in request.messages):
            return respond(call("list_files", path="."))                      # explorer d'abord
        return respond(call("write_file", path=case.guess, content=f"# {case.title}\n"),
                       call("complete_task", summary="fait"), call("finish_cycle", summary="fin"))


def _prepare(cfg: Config, dbname: str, cases: tuple[Case, ...]) -> dict[str, Any]:
    bootstrap.drop_database(cfg, dbname)
    bootstrap.create_database(cfg, dbname)
    bootstrap.apply_schema(cfg, dbname)
    bootstrap.seed(cfg, dbname)
    ids: dict[str, Any] = {}
    with connect(cfg.db.dsn(cfg.db.admin_user, dbname)) as conn:
        for content in [procedure_text(c) for c in cases]:          # mémoire identique dans les deux bras
            conn.execute("""INSERT INTO memory_records (kind, status, content, provenance, author_depth, source_refs)
                            VALUES ('procedure', 'validated', %s, 'fred', 0, ARRAY['owner:jeu de mesure'])""",
                         (content,))
        for content in NOISE:
            conn.execute("""INSERT INTO memory_records (kind, status, content, provenance, author_depth, source_refs)
                            VALUES ('fact', 'validated', %s, 'fred', 0, ARRAY['owner:jeu de mesure'])""", (content,))
        for c in cases:
            goal = conn.execute(
                """INSERT INTO goals (kind, goal_domain, status, title, rationale, success_criteria, stop_criteria,
                                      dedup_key, criteria)
                   VALUES ('goal', 'project', 'active', %s, 'mesure', %s, 'trois cycles', %s, %s) RETURNING id""",
                (c.title, f"le fichier attendu existe", f"memeval:{c.key}",
                 jsonb([{"type": "artifact_exists", "path": c.path}]))).fetchone()["id"]
            ids[c.key] = conn.execute(
                """INSERT INTO tasks (goal_id, kind, title, profile, state, priority, payload)
                   VALUES (%s, 'step', %s, 'development', 'ready', 90, %s) RETURNING id""",
                (goal, c.title, jsonb({"instructions": f"{c.title}, au bon emplacement."}))).fetchone()["id"]
    return ids


def _arm(cfg: Config, dbname: str, with_memory: bool, cases: tuple[Case, ...], keep: bool) -> dict[str, Any]:
    from ..core.worker import Runtime, Worker
    from ..sandbox.runner import ScriptedRunner
    from ..tools.web import SimulatedWeb

    ids = _prepare(cfg, dbname, cases)
    try:
        with tempfile.TemporaryDirectory(prefix="fred-memeval-") as tmp:
            # Le rythme budgétaire dépend de l'heure (part de la journée écoulée) : à 2 h du matin, il reporterait
            # les derniers cas et la mesure dépendrait de l'horloge, pas de la mémoire. Il est neutralisé dans ces
            # bases jetables ; le plafond journalier reste appliqué par la base (budget_reserve).
            c = cfg.with_overrides({"database": {"name": dbname}, "memory": {"recall_enabled": with_memory},
                                    "scheduler": {"pacing_advance_cycles": 1000},
                                    "workspace": {"dir": str(Path(tmp) / "ws")},
                                    "channels": {"outgoing_dir": str(Path(tmp) / "out")},
                                    "sandbox": {"work_dir": str(Path(tmp) / "sb")}})
            rt = Runtime.create(c, ProcedureFollowingFakeLLM(cases, model=c.model()),
                                sandbox=ScriptedRunner(), web=SimulatedWeb())
            try:
                worker = Worker(rt)
                for _ in range(len(cases) * 4):
                    open_ = rt.conn.execute("SELECT count(*) AS n FROM tasks WHERE id = ANY(%s) AND state NOT IN "
                                            "('succeeded', 'failed', 'cancelled')", (list(ids.values()),)
                                            ).fetchone()["n"]
                    if not open_ or worker.step() == "idle":
                        break
            finally:
                rt.close()
        with connect(cfg.db.dsn(cfg.db.admin_user, dbname)) as conn:
            per_case = []
            for case in cases:
                t = ids[case.key]
                row = conn.execute(
                    """SELECT t.state,
                              EXISTS (SELECT 1 FROM progress_evidence e WHERE e.task_id = t.id
                                      AND e.kind = 'criterion_met') AS verified,
                              (SELECT count(*) FROM llm_calls l WHERE l.task_id = t.id) AS calls,
                              (SELECT coalesce(sum(cost_micros), 0) FROM llm_calls l WHERE l.task_id = t.id) AS cost,
                              (SELECT count(*) FROM memory_uses u WHERE u.task_id = t.id) AS uses
                       FROM tasks t WHERE t.id = %s""", (t,)).fetchone()
                per_case.append({"case": case.key, "task_state": row["state"], "verified": row["verified"],
                                 "llm_calls": row["calls"], "cost_eur_micros": int(row["cost"]),
                                 "procedure_uses": row["uses"]})
    finally:
        if not keep:
            bootstrap.drop_database(cfg, dbname)
    ok = sum(1 for p in per_case if p["verified"])
    cost = sum(p["cost_eur_micros"] for p in per_case)
    return {"cases": len(per_case), "verified_successes": ok, "success_rate": round(ok / len(per_case), 3),
            "llm_calls": sum(p["llm_calls"] for p in per_case), "cost_eur_micros": cost,
            "cost_per_success_eur_micros": (cost // ok) if ok else None, "per_case": per_case}


def verdict(with_m: dict[str, Any], without: dict[str, Any]) -> bool:
    if with_m["success_rate"] < without["success_rate"]:
        return False
    if with_m["success_rate"] > without["success_rate"]:
        return True
    a, b = with_m["cost_per_success_eur_micros"], without["cost_per_success_eur_micros"]
    return a is not None and b is not None and a < b


def evaluate(cfg: Config, db_prefix: str = "fred_memeval", cases: tuple[Case, ...] = CASES,
             keep: bool = False, out: Path | None = None) -> dict[str, Any]:
    with_m = _arm(cfg, f"{db_prefix}_avec", True, cases, keep)
    without = _arm(cfg, f"{db_prefix}_sans", False, cases, keep)
    report = {
        "kind": "memory_eval", "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "llm": f"simulé ({cfg.model().get('model_id')}, ProcedureFollowingFakeLLM)",
        "warning": ("LLM simulé : ce rapport vérifie l'outil de mesure et le chemin complet de la mémoire "
                    "(rappel, déclaration, preuve, coût). Il ne mesure pas le gain d'un vrai modèle."),
        "rule": RULE, "with_memory": with_m, "without_memory": without, "gain": verdict(with_m, without),
    }
    out = out or HOME / "var" / "reports" / f"memory-eval-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report["path"] = str(out)
    return report
