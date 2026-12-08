"""Déploiement sur décision du propriétaire (phase 3) : sauvegarde, canary, bascule ou retour arrière.

La pause l'emporte sur tout (AM-10) : elle est vérifiée entre chaque étape ; un déploiement interrompu
s'arrête dans un état connu, l'ancienne version restant la version active. Une régression pendant le canary
(processus arrêté, battement de cœur absent) ramène la dernière version saine et enregistre un incident
(SV-05, AM-06). Revenir sur le code ne restaure pas la base : l'intégrité est vérifiée sur l'export (AM-08).
"""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable

import psycopg

from . import backups, control, registry, releases
from .settings import Settings


def _health(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=300)


def activate_release(conn: psycopg.Connection, s: Settings, prefix: str,
                     check: Callable[[list[str], dict[str, str]], Any] = _health) -> dict[str, Any]:
    """Mise en service, par le propriétaire, d'une version qu'il a lui-même enregistrée (code mis à jour hors
    des propositions de Fred). Fred doit être arrêté ; la version est relue (intégrité) puis son propre contrôle
    de santé doit être conforme sur la base réelle. `last_healthy` ne change pas : il reste la cible de repli
    tant que la nouvelle version n'a pas fait ses preuves en service."""
    h = releases.find(conn, prefix)
    if control.running(s):
        raise DeployError("Fred tourne : arrêtez-le d'abord (fred-admin stop)")
    if open_canary(conn):
        raise DeployError("un déploiement est déjà en canary")
    previous = releases.get_pointer(conn, "active")
    if previous == h:
        return {"release": h, "previous": previous, "changed": False}
    releases.load(s, h)                                   # refuse une version altérée sur le disque
    env = {**os.environ, "FRED_HOME": str(s.fred_repo), "FRED_DB_NAME": s.db_name, "PYTHONIOENCODING": "utf-8"}
    res = check(backups.release_health_cmd(s, releases.path_of(s, h)), env)
    output = ((res.stdout or "") + (res.stderr or ""))[-1500:]
    registry.append(conn, "release_activation_checked", {"release": h, "health_returncode": res.returncode},
                    actor="owner")
    if res.returncode != 0:
        raise DeployError(f"contrôle de santé de la version en échec :\n{output}")
    releases.set_pointer(conn, "active", h)
    registry.append(conn, "release_activated", {"release": h, "previous": previous,
                                                "last_healthy": releases.get_pointer(conn, "last_healthy")},
                    actor="owner")
    return {"release": h, "previous": previous, "changed": True, "health": output}


class DeployError(Exception):
    pass


def paused(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT mode FROM supervisor.runtime_control LIMIT 1").fetchone()["mode"] == "paused"


def open_canary(conn: psycopg.Connection) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM supervisor.deployments WHERE state = 'canary' ORDER BY started_at DESC "
                        "LIMIT 1").fetchone()


def _end(conn: psycopg.Connection, dep_id: Any, state: str, detail: str) -> None:
    conn.execute("UPDATE supervisor.deployments SET state = %s, detail = %s, ended_at = now() WHERE id = %s",
                 (state, detail, dep_id))


def _observe(conn: psycopg.Connection, dep_id: Any, metric: str, value: float) -> None:
    conn.execute("INSERT INTO supervisor.deployment_observations (deployment_id, metric, value) VALUES (%s, %s, %s)",
                 (dep_id, metric, value))


def start_deployment(conn: psycopg.Connection, s: Settings, evaluation_prefix: str, decided_by: str = "owner",
                     accept_review: bool = False) -> dict[str, Any]:
    """Étapes jusqu'au lancement de la candidate en canary ; l'observation se fait ensuite (`observe`)."""
    ev = conn.execute("SELECT * FROM supervisor.change_evaluations WHERE id::text LIKE %s ORDER BY created_at DESC "
                      "LIMIT 2", (evaluation_prefix.lower() + "%",)).fetchall()
    if len(ev) != 1:
        raise DeployError("évaluation introuvable ou préfixe ambigu")
    ev = ev[0]
    if ev["verdict"] == "rejected" or (ev["verdict"] == "needs_review" and not accept_review):
        raise DeployError(f"verdict {ev['verdict']} : déploiement refusé"
                          + ("" if ev["verdict"] == "rejected" else " (--accept-review pour passer outre)"))
    if open_canary(conn):
        raise DeployError("un déploiement est déjà en canary")
    if paused(conn):
        raise DeployError("Fred est en pause : aucun déploiement pendant une pause")
    previous = releases.get_pointer(conn, "active")
    target = releases.get_pointer(conn, "last_healthy") or previous
    pre = backups.backup(conn, s, reason=f"avant déploiement de {ev['artifact_hash'][:12]}")
    dep = conn.execute(
        """INSERT INTO supervisor.deployments (artifact_hash, evaluation_id, state, decided_by, rollback_target,
                                               backup_ref)
           VALUES (%s, %s, 'canary', %s, %s, %s) RETURNING *""",
        (ev["artifact_hash"], ev["id"], decided_by, target, pre["ref"])).fetchone()
    registry.append(conn, "deployment_started", {"deployment_id": str(dep["id"]), "candidate": ev["artifact_hash"],
                                                 "rollback_target": target, "backup": pre["ref"],
                                                 "decided_by": decided_by},
                    actor="owner" if decided_by == "owner" else "supervisor")
    if paused(conn):                                      # pause arrivée pendant la sauvegarde
        _end(conn, dep["id"], "aborted", "pause du propriétaire avant la bascule")
        registry.append(conn, "deployment_aborted", {"deployment_id": str(dep["id"]), "reason": "pause"})
        return {"deployment": dep["id"], "state": "aborted"}
    control.stop(conn, s, f"bascule vers {ev['artifact_hash'][:12]}", actor="supervisor")
    control.start(conn, s, ev["artifact_hash"], reason=f"canary {ev['artifact_hash'][:12]}")
    return {"deployment": dep["id"], "state": "canary", "integrity_before": pre["integrity"]}


def rollback(conn: psycopg.Connection, s: Settings, dep: dict[str, Any], reason: str) -> str:
    control.stop(conn, s, f"retour arrière : {reason}", actor="supervisor")
    _end(conn, dep["id"], "rolled_back", reason)
    releases.set_pointer(conn, "active", dep["rollback_target"])
    manifest = next((m for m in [backups.latest(s)] if m and m["ref"] == dep["backup_ref"]), None)
    diffs: list[str] = []
    if manifest:
        diffs = [d for d in backups.compare(manifest["integrity"], backups.integrity_export(conn))
                 if d.startswith("memory_records")]     # le travail récent continue ; la mémoire ne recule pas
    registry.append(conn, "incident_regression", {"deployment_id": str(dep["id"]), "candidate": dep["artifact_hash"],
                                                  "rollback_target": dep["rollback_target"], "reason": reason,
                                                  "memory_integrity_diffs": diffs})
    if not paused(conn):
        control.start(conn, s, dep["rollback_target"], reason="retour à la dernière version saine")
    return f"retour arrière vers {dep['rollback_target'][:12]} : {reason}"


def observe(conn: psycopg.Connection, s: Settings, dep: dict[str, Any] | None = None) -> str:
    """Une observation du canary : régression → retour arrière ; durée écoulée et sain → version active."""
    dep = dep or open_canary(conn)
    if not dep:
        return "aucun canary en cours"
    if paused(conn):
        control.stop(conn, s, "pause pendant le canary", actor="supervisor")
        _end(conn, dep["id"], "aborted", "pause du propriétaire pendant le canary : ancienne version conservée")
        releases.set_pointer(conn, "active", dep["rollback_target"])
        registry.append(conn, "deployment_aborted", {"deployment_id": str(dep["id"]), "reason": "pause"})
        return "canary arrêté par la pause ; l'ancienne version reste active (non relancée pendant la pause)"
    ok, why = control.healthy(conn, s, since=dep["started_at"])
    age = control.heartbeat_age(conn, dep["artifact_hash"], dep["started_at"])
    _observe(conn, dep["id"], "healthy", 1.0 if ok else 0.0)
    if age is not None:
        _observe(conn, dep["id"], "heartbeat_age_s", age)
    if not ok:
        return rollback(conn, s, dep, why)
    elapsed = (datetime.now(timezone.utc) - dep["started_at"]).total_seconds()
    if elapsed < s.canary_seconds or age is None:
        return f"canary en cours ({elapsed:.0f}/{s.canary_seconds:.0f} s) : {why}"
    _end(conn, dep["id"], "active", f"canary sain pendant {elapsed:.0f} s")
    releases.set_pointer(conn, "active", dep["artifact_hash"])
    releases.set_pointer(conn, "last_healthy", dep["artifact_hash"])
    registry.append(conn, "deployment_active", {"deployment_id": str(dep["id"]), "release": dep["artifact_hash"]})
    return f"version {dep['artifact_hash'][:12]} active"


def run_canary(conn: psycopg.Connection, s: Settings, poll_s: float = 2.0, max_s: float | None = None) -> str:
    """Observe jusqu'à la décision (bascule ou retour arrière) ; utilisé par `fred-admin change deploy`."""
    deadline = time.monotonic() + (max_s or s.canary_seconds + s.heartbeat_timeout_s + 30)
    while time.monotonic() < deadline:
        msg = observe(conn, s)
        if not msg.startswith("canary en cours"):
            return msg
        time.sleep(poll_s)
    dep = open_canary(conn)
    return rollback(conn, s, dep, "aucune décision dans le délai du canary") if dep else "aucun canary"
