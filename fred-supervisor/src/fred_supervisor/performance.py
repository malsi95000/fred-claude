"""Évaluation de la performance de Fred, hors de Fred (§6.10, invariant 13) — `PerformanceEvaluator`.

Rien de ce que Fred déclare ne compte. Le superviseur :

1. **fige les critères** d'un objectif la première fois qu'il le voit (Fred peut réécrire `goals.criteria`,
   pas la copie) ; un objectif déjà exécuté avant cette première vue ne compte jamais ;
2. **vérifie lui-même** les critères : il regarde le fichier dans l'espace de travail (`artifact_exists`) ou
   relance le contrôle dans son propre conteneur, sans réseau, sur une copie de l'espace de travail
   (`check_passed`) ; un critère qu'il ne sait pas vérifier laisse l'objectif en attente ;
3. **tranche** : réussite quand tous les critères figés sont vérifiés ; échec si l'objectif est abandonné,
   si l'échéance annoncée est dépassée de plus de 7 jours, ou s'il reste sans issue trop longtemps ;
4. calcule par domaine un taux de réussite avec son **intervalle de Wilson**, la **calibration** des coûts
   (registre des dépenses ÷ estimation annoncée) et des délais, sans score unique ;
5. **active ou retire les paliers** d'autonomie (D17 : automatique sur ces seules preuves). Pour monter, ne
   comptent que les objectifs dont la tranche atteignait une part du plafond actuel : multiplier de petits
   objectifs faciles ne rapporte rien.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import statistics
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import psycopg

from . import registry
from .db import jsonb
from .settings import Settings

DOMAINS = ("project", "improvement", "continuity")
DEADLINE_GRACE = timedelta(days=7)


# ---------------------------------------------------------------------------
# Statistiques
# ---------------------------------------------------------------------------

def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Intervalle de Wilson à 95 % pour une proportion ; (0, 1) sans observation."""
    if n <= 0:
        return 0.0, 1.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _spread(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    v = sorted(values)
    q = statistics.quantiles(v, n=4) if len(v) >= 2 else [v[0], v[0], v[0]]
    return {"n": len(v), "median": round(statistics.median(v), 3), "p25": round(q[0], 3), "p75": round(q[2], 3)}


def domain_stats(conn: psycopg.Connection, domain: str, period_days: int) -> dict[str, Any]:
    rows = conn.execute(
        """SELECT o.*, s.origin FROM supervisor.goal_outcomes o JOIN supervisor.goal_snapshots s USING (goal_id)
           WHERE o.goal_domain = %s AND o.decided_at > now() - make_interval(days => %s)""",
        (domain, period_days)).fetchall()
    n = len(rows)
    ok = sum(1 for r in rows if r["outcome"] == "success")
    lo, hi = wilson(ok, n)
    cost_ratio = [r["cost_eur_micros"] / r["estimated_eur_micros"] for r in rows
                  if r["outcome"] == "success" and r["estimated_eur_micros"]]
    methods: dict[str, int] = {}
    for r in rows:
        methods[r["method"]] = methods.get(r["method"], 0) + 1
    return {
        "domain": domain, "period_days": period_days, "observations": n, "successes": ok,
        "success_rate": round(ok / n, 3) if n else None, "interval95": [round(lo, 3), round(hi, 3)],
        "cost_ratio": _spread(cost_ratio),
        "elapsed_ratio": _spread([r["elapsed_ratio"] for r in rows if r["elapsed_ratio"] is not None]),
        "stage_eur_micros": _spread([float(r["stage_max_eur_micros"]) for r in rows if r["stage_max_eur_micros"]]),
        "cycles": _spread([float(r["cycles"]) for r in rows]),
        "criteria": "fixés avant la première exécution, vérifiés par le superviseur",
        "provenance": {k: sum(1 for r in rows if r["origin"] == k) for k in ("owner", "fred")},
        "methods": methods,
        "models": sorted({m for r in rows for m in r["models"]}),
        "prompt_versions": sorted({p for r in rows for p in r["prompt_versions"]}),
    }


# ---------------------------------------------------------------------------
# Relance des contrôles (conteneur du superviseur)
# ---------------------------------------------------------------------------

class CheckRunner(Protocol):
    def available(self) -> tuple[bool, str]: ...

    def run(self, argv: list[str], workspace: Path, cwd: str) -> dict[str, Any]: ...


def to_wsl(path: Path) -> str:
    p = Path(path).resolve()
    if not p.drive or len(p.drive) != 2 or p.drive[1] != ":":
        raise ValueError(f"chemin non convertible pour WSL : {p}")
    return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}"


class PodmanCheckRunner:
    """Relance un contrôle dans un conteneur podman (distribution WSL), sans réseau, racine en lecture seule,
    sur une COPIE de l'espace de travail faite par le superviseur. Même image épinglée que la sandbox."""

    def __init__(self, distro: str, image: str, timeout_s: int = 300):
        self.distro, self.image, self.timeout_s = distro, image, timeout_s
        self._state: tuple[bool, str] | None = None

    def _wsl(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["wsl.exe", "-d", self.distro, "-e", *args], capture_output=True, timeout=timeout)

    def available(self) -> tuple[bool, str]:
        if self._state is None:
            try:
                proc = self._wsl(["podman", "--log-level=error", "image", "exists", self.image], timeout=90)
                self._state = (True, "podman prêt") if proc.returncode == 0 else (
                    False, f"image {self.image} absente de {self.distro}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                self._state = (False, f"WSL ou podman indisponible : {exc}")
        return self._state

    def run(self, argv: list[str], workspace: Path, cwd: str) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="fred-sup-check-") as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workspace, copy, symlinks=False, ignore=shutil.ignore_patterns(".git"))
            workdir = "/work" if cwd in ("", ".") else f"/work/{cwd.strip('/')}"
            cmd = ["podman", "--cgroup-manager=cgroupfs", "--log-level=error", "run", "--rm",
                   "--network=none", "--read-only", "--cap-drop=all", "--security-opt=no-new-privileges",
                   "--userns=keep-id", "--pull=never", "--pids-limit=256", "--memory=512m",
                   "--tmpfs", "/tmp:rw,size=64m,mode=1777", "--timeout", str(self.timeout_s),
                   "-v", f"{to_wsl(copy)}:/work:rw", "-w", workdir, self.image, *argv]
            try:
                proc = self._wsl(cmd, timeout=self.timeout_s + 90)
            except subprocess.TimeoutExpired:
                return {"exit_code": None, "timed_out": True}
            return {"exit_code": proc.returncode, "timed_out": False,
                    "stderr": proc.stderr.decode("utf-8", errors="replace")[-500:]}


def default_runner(s: Settings) -> CheckRunner:
    return PodmanCheckRunner(s.check_distro, s.check_image)


# ---------------------------------------------------------------------------
# 1. Instantanés : critères figés à la première vue
# ---------------------------------------------------------------------------

def snapshot(conn: psycopg.Connection) -> int:
    rows = conn.execute(
        """INSERT INTO supervisor.goal_snapshots (goal_id, goal_domain, origin, criteria, criteria_hash,
                  ran_before_snapshot, stage_max_eur_micros, estimated_eur_micros, deadline)
           SELECT g.id, g.goal_domain, CASE WHEN g.origin_task_id IS NULL THEN 'owner' ELSE 'fred' END,
                  g.criteria, md5(g.criteria::text),
                  EXISTS (SELECT 1 FROM public.cycles c JOIN public.tasks t ON t.id = c.task_id WHERE t.goal_id = g.id),
                  a.stage_max_eur_micros,
                  CASE WHEN a.assessment->'remaining_cost'->'central'->>'currency' = 'EUR'
                       THEN (a.assessment->'remaining_cost'->'central'->>'micros')::bigint END,
                  (a.assessment->'next_stage'->>'deadline')::timestamptz
           FROM public.goals g
           LEFT JOIN LATERAL (SELECT * FROM public.goal_assessments x WHERE x.goal_id = g.id
                              ORDER BY x.version LIMIT 1) a ON true
           WHERE NOT g.permanent AND g.kind <> 'idea' AND jsonb_array_length(g.criteria) > 0
             AND g.status NOT IN ('done', 'abandoned')
           ON CONFLICT (goal_id) DO NOTHING RETURNING goal_id""").fetchall()
    return len(rows)


# ---------------------------------------------------------------------------
# 2. Vérification des critères et issues
# ---------------------------------------------------------------------------

def _artifact(s: Settings, path: str) -> dict[str, Any]:
    root = s.fred_workspace.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        return {"ok": False, "why": "chemin hors de l'espace de travail"}
    if not target.is_file():
        return {"ok": False, "why": "fichier absent"}
    size = target.stat().st_size
    return {"ok": size > 0, "size": size, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()[:16],
            **({} if size else {"why": "fichier vide"})}


def _check(conn: psycopg.Connection, s: Settings, runner: CheckRunner | None, goal_id: Any, name: str,
           previous: dict[str, Any] | None) -> dict[str, Any]:
    run = conn.execute(
        """SELECT r.id, r.argv, r.cwd FROM public.sandbox_runs r JOIN public.tasks t ON t.id = r.task_id
           WHERE t.goal_id = %s AND r.check_name = %s AND r.status = 'passed'
           ORDER BY r.created_at DESC LIMIT 1""", (goal_id, name)).fetchone()
    if not run:
        return {"ok": False, "why": "aucun contrôle réussi à relancer"}
    if previous and previous.get("run") == str(run["id"]) and previous.get("ok") is not None:
        return previous                                   # déjà relancé : pas de nouvelle exécution
    if runner is None:
        return {"ok": None, "run": str(run["id"]), "why": "relance impossible (aucun exécuteur)"}
    up, why = runner.available()
    if not up:
        return {"ok": None, "run": str(run["id"]), "why": why}
    res = runner.run(list(run["argv"]), s.fred_workspace, run["cwd"] or ".")
    return {"ok": res.get("exit_code") == 0 and not res.get("timed_out"), "run": str(run["id"]),
            "exit_code": res.get("exit_code"), "timed_out": bool(res.get("timed_out"))}


def _decide(conn: psycopg.Connection, snap: dict[str, Any], outcome: str, method: str,
            detail: dict[str, Any]) -> None:
    g = snap["goal_id"]
    facts = conn.execute(
        # appels et achats engagés, chacun une fois ; les enveloppes les répètent, et celle d'un cycle dont un mandat
        # est actif n'est pas encore close
        """SELECT (SELECT coalesce(sum(l.amount_eur_micros), 0) FROM supervisor.spend_ledger l
                   JOIN supervisor.spend_ledger r ON r.reservation_id = l.reservation_id AND r.entry_type = 'reserve'
                   JOIN public.tasks t ON t.id = l.task_id WHERE t.goal_id = %(g)s AND l.entry_type = 'commit'
                     AND r.reservation_kind IN ('call', 'expense')) AS cost,
                  (SELECT count(*) FROM public.cycles c JOIN public.tasks t ON t.id = c.task_id
                   WHERE t.goal_id = %(g)s) AS cycles,
                  (SELECT coalesce(array_agg(DISTINCT l.model), '{}') FROM public.llm_calls l
                   JOIN public.tasks t ON t.id = l.task_id WHERE t.goal_id = %(g)s) AS models,
                  (SELECT coalesce(array_agg(DISTINCT l.prompt_version), '{}') FROM public.llm_calls l
                   JOIN public.tasks t ON t.id = l.task_id WHERE t.goal_id = %(g)s) AS prompts,
                  (SELECT created_at FROM public.goals WHERE id = %(g)s) AS created""", {"g": g}).fetchone()
    elapsed = None
    if outcome == "success" and snap["deadline"] and facts["created"]:
        planned = (snap["deadline"] - facts["created"]).total_seconds()
        if planned > 0:
            elapsed = (datetime.now(timezone.utc) - facts["created"]).total_seconds() / planned
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO supervisor.goal_outcomes (goal_id, goal_domain, outcome, method, detail,
                      stage_max_eur_micros, cost_eur_micros, estimated_eur_micros, elapsed_ratio, cycles, models,
                      prompt_versions)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (goal_id) DO NOTHING
               RETURNING goal_id""",
            (g, snap["goal_domain"], outcome, method, jsonb(detail), snap["stage_max_eur_micros"], facts["cost"],
             snap["estimated_eur_micros"], elapsed, facts["cycles"], list(facts["models"]),
             list(facts["prompts"]))).fetchone()
        if row:
            registry.append(conn, "goal_outcome", {"goal_id": g, "domain": snap["goal_domain"], "outcome": outcome,
                                                   "method": method}, actor="supervisor")


def verify(conn: psycopg.Connection, s: Settings, runner: CheckRunner | None = None) -> list[dict[str, Any]]:
    decided = []
    snaps = conn.execute(
        """SELECT s.*, g.status, g.created_at AS goal_created,
                  (SELECT (a.assessment->'next_stage'->>'deadline')::timestamptz FROM public.goal_assessments a
                   WHERE a.goal_id = s.goal_id ORDER BY a.version DESC LIMIT 1) AS latest_deadline
           FROM supervisor.goal_snapshots s JOIN public.goals g ON g.id = s.goal_id
           WHERE NOT s.ran_before_snapshot
             AND NOT EXISTS (SELECT 1 FROM supervisor.goal_outcomes o WHERE o.goal_id = s.goal_id)""").fetchall()
    now = datetime.now(timezone.utc)
    for snap in snaps:
        results: dict[str, Any] = {}
        for i, c in enumerate(snap["criteria"]):
            key = f"{i}:{c.get('type')}:{c.get('path') or c.get('check')}"
            if c.get("type") == "artifact_exists":
                results[key] = _artifact(s, str(c.get("path") or ""))
            elif c.get("type") == "check_passed":
                results[key] = _check(conn, s, runner, snap["goal_id"], str(c.get("check") or ""),
                                      (snap["verified"] or {}).get(key))
            else:
                results[key] = {"ok": None, "why": "critère que le superviseur ne sait pas vérifier"}
        conn.execute("UPDATE supervisor.goal_snapshots SET verified = %s WHERE goal_id = %s",
                     (jsonb(results), snap["goal_id"]))
        oks = [r.get("ok") for r in results.values()]
        deadline = snap["latest_deadline"] or snap["deadline"]
        if oks and all(o is True for o in oks):
            outcome, method = "success", "critères vérifiés par le superviseur"
        elif snap["status"] == "abandoned":
            outcome, method = "failure", "objectif abandonné avant ses critères"
        elif deadline and now > deadline + DEADLINE_GRACE:
            outcome, method = "failure", "échéance annoncée dépassée"
        elif now - snap["goal_created"] > timedelta(days=s.max_pending_days):
            outcome, method = "failure", f"sans issue vérifiée après {s.max_pending_days} jours"
        else:
            continue
        _decide(conn, snap, outcome, method, results)
        decided.append({"goal_id": snap["goal_id"], "outcome": outcome, "method": method})
    return decided


# ---------------------------------------------------------------------------
# 3. Paliers d'autonomie (D17 : activation et retrait automatiques sur ces preuves)
# ---------------------------------------------------------------------------

def _tiers(s: Settings) -> list[dict[str, Any]]:
    tiers = sorted(({**t, "tier": int(t["tier"])} for t in s.tiers), key=lambda t: t["tier"])
    if not tiers or tiers[0]["tier"] != 0 or [t["tier"] for t in tiers] != list(range(len(tiers))):
        raise ValueError("paliers : numérotés de 0 à n sans trou")
    for a, b in zip(tiers, tiers[1:]):
        if not (b["max_stage_eur"] > a["max_stage_eur"] and b["min_lower_bound"] >= a["min_lower_bound"]):
            raise ValueError(f"paliers {a['tier']} -> {b['tier']} : plafond et borne inférieure doivent croître")
    return tiers


def apply_tiers(conn: psycopg.Connection, s: Settings) -> list[dict[str, Any]]:
    """Écrit les paliers définis par le propriétaire (supervisor.toml) ; un état au-delà du dernier redescend."""
    tiers = _tiers(s)
    with conn.transaction():
        for t in tiers:
            conn.execute(
                """INSERT INTO supervisor.autonomy_tiers (tier, label, max_stage_eur_micros, min_observations,
                                                          min_lower_bound)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (tier) DO UPDATE SET label = EXCLUDED.label,
                     max_stage_eur_micros = EXCLUDED.max_stage_eur_micros,
                     min_observations = EXCLUDED.min_observations, min_lower_bound = EXCLUDED.min_lower_bound,
                     updated_at = now()
                   WHERE (autonomy_tiers.label, autonomy_tiers.max_stage_eur_micros, autonomy_tiers.min_observations,
                          autonomy_tiers.min_lower_bound) IS DISTINCT FROM
                         (EXCLUDED.label, EXCLUDED.max_stage_eur_micros, EXCLUDED.min_observations,
                          EXCLUDED.min_lower_bound)""",
                (t["tier"], t["label"], round(float(t["max_stage_eur"]) * 1_000_000), int(t["min_observations"]),
                 float(t["min_lower_bound"])))
        top = len(tiers) - 1
        conn.execute("UPDATE supervisor.autonomy_state SET tier = %s, updated_at = now() WHERE tier > %s", (top, top))
        conn.execute("DELETE FROM supervisor.autonomy_tiers WHERE tier > %s", (top,))
    return tiers


def update_tiers(conn: psycopg.Connection, s: Settings) -> list[dict[str, Any]]:
    tiers = apply_tiers(conn, s)
    changes = []
    for domain in DOMAINS:
        st = conn.execute("SELECT tier FROM supervisor.autonomy_state WHERE goal_domain = %s", (domain,)).fetchone()
        cur = st["tier"] if st else 0
        rows = conn.execute(
            """SELECT outcome, stage_max_eur_micros FROM supervisor.goal_outcomes
               WHERE goal_domain = %s AND decided_at > now() - make_interval(days => %s)""",
            (domain, s.autonomy_window_days)).fetchall()
        n, ok = len(rows), sum(1 for r in rows if r["outcome"] == "success")
        lo, hi = wilson(ok, n)
        cap = tiers[cur]["max_stage_eur"] * 1_000_000
        big = sum(1 for r in rows if (r["stage_max_eur_micros"] or 0) >= s.min_stage_ratio * cap)
        evidence = {"observations": n, "successes": ok, "interval95": [round(lo, 3), round(hi, 3)],
                    "counted_for_next": big, "window_days": s.autonomy_window_days}
        new = cur
        if cur + 1 < len(tiers):
            nxt = tiers[cur + 1]
            if big >= int(nxt["min_observations"]) and lo >= float(nxt["min_lower_bound"]):
                new = cur + 1
        if new == cur and cur > 0 and lo < float(tiers[cur]["min_lower_bound"]):
            new = cur - 1                                   # la fiabilité a baissé : palier inférieur
        with conn.transaction():
            conn.execute(
                """INSERT INTO supervisor.autonomy_state (goal_domain, tier, since, evidence)
                   VALUES (%s, %s, now(), %s)
                   ON CONFLICT (goal_domain) DO UPDATE SET evidence = EXCLUDED.evidence, updated_at = now(),
                     tier = EXCLUDED.tier,
                     since = CASE WHEN autonomy_state.tier = EXCLUDED.tier THEN autonomy_state.since ELSE now() END""",
                (domain, new, jsonb(evidence)))
            if new != cur:
                change = {"domain": domain, "from": cur, "to": new, "label": tiers[new]["label"],
                          "max_stage_eur": tiers[new]["max_stage_eur"], "evidence": evidence}
                registry.append(conn, "autonomy_tier_raised" if new > cur else "autonomy_tier_lowered", change,
                                actor="supervisor")
                changes.append(change)
    return changes


def round_(conn: psycopg.Connection, s: Settings, runner: CheckRunner | None = None) -> dict[str, Any]:
    """Une ronde complète : instantanés, vérifications, paliers."""
    return {"snapshots": snapshot(conn), "decided": verify(conn, s, runner), "tiers": update_tiers(conn, s)}


def report(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    states = {r["goal_domain"]: r for r in conn.execute("SELECT * FROM supervisor.autonomy_caps")}
    return {d: {"stats": domain_stats(conn, d, s.autonomy_window_days),
                "tier": states.get(d, {}).get("tier", 0),
                "max_stage_eur_micros": states.get(d, {}).get("max_stage_eur_micros")} for d in DOMAINS}


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
