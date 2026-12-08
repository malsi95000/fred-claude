"""Calibration (⚑ D19) puis déploiement automatique (§6.11, phase 4), verrouillé tant que Fred n'est pas isolé.

- **Calibration** : les `calibration_changes` premiers changements (10 par défaut) sont déployés sur votre
  décision (`change deploy`). Ils servent à vérifier l'évaluateur lui-même.
- **Ensuite** : une évaluation `passed`, c'est-à-dire mesurée par le superviseur avec la suite de référence
  figée (version active puis candidate), peut être déployée par le superviseur seul, quel que soit le
  composant touché (aucune liste de fichiers interdits, AM-03). Une performance seulement annoncée par Fred,
  sans mesure, n'active rien (AM-11) : `needs_review` reste votre décision.
- **Verrou d'isolement** : tant que les vérifications d'isolement échouent, aucun déploiement automatique.
  Elles portent sur l'authentification PostgreSQL (aucune règle `trust`) et sur le compte Windows de Fred
  (distinct du vôtre). Le verrou est consigné une fois au registre, avec ses raisons.
"""

from __future__ import annotations

import getpass
from typing import Any, Callable

import psycopg

from . import deploy, registry
from .settings import Settings


def calibration(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    n = conn.execute("""SELECT count(*) AS n FROM supervisor.deployments WHERE decided_by = 'owner'
                        AND state IN ('active', 'rolled_back')""").fetchone()["n"]
    return {"reviewed": n, "required": s.calibration_changes, "done": n >= s.calibration_changes}


def isolation_problems(s: Settings) -> list[str]:
    """Vérifications réelles, jamais une simple déclaration : chaque problème trouvé garde le verrou fermé."""
    problems = []
    try:
        with psycopg.connect(s.dsn("postgres", s.superuser), autocommit=True) as su:
            trust = su.execute("""SELECT count(*) FROM pg_hba_file_rules
                                  WHERE auth_method = 'trust' AND error IS NULL""").fetchone()[0]
        if trust:
            problems.append(f"PostgreSQL accepte {trust} règle(s) « trust » : Fred peut se connecter en fred_admin "
                            "sans mot de passe")
    except psycopg.Error as exc:
        problems.append(f"authentification PostgreSQL non vérifiable : {exc}")
    fred_user = str(s.extra.get("fred_windows_user") or "")
    if not fred_user or fred_user.lower() == getpass.getuser().lower():
        problems.append("Fred tourne sous le même compte Windows que le superviseur (aucun compte dédié déclaré "
                        "dans [isolation] fred_windows_user)")
    return problems


def refresh_isolation(conn: psycopg.Connection, s: Settings) -> dict[str, Any]:
    problems = isolation_problems(s)
    state = "verified" if not problems else "none"
    evidence = "; ".join(problems) or "vérifié"
    row = conn.execute("SELECT isolation, isolation_evidence FROM supervisor.auto_deploy_state").fetchone()
    if row["isolation"] != state:
        conn.execute("""UPDATE supervisor.auto_deploy_state SET isolation = %s, isolation_evidence = %s,
                        lock_logged = false, updated_at = now()""", (state, evidence))
        registry.append(conn, "isolation_" + state, {"problems": problems})
    elif row["isolation_evidence"] != evidence:                # mêmes conclusions, raisons à jour
        conn.execute("UPDATE supervisor.auto_deploy_state SET isolation_evidence = %s, updated_at = now()", (evidence,))
    return {"state": state, "problems": problems}


def pending(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Évaluations mesurées `passed`, jamais déployées, la plus ancienne d'abord."""
    return conn.execute(
        """SELECT e.* FROM supervisor.change_evaluations e
           WHERE e.verdict = 'passed' AND e.baseline <> '{}'::jsonb AND e.candidate <> '{}'::jsonb
             AND NOT EXISTS (SELECT 1 FROM supervisor.deployments d WHERE d.evaluation_id = e.id)
             AND NOT EXISTS (SELECT 1 FROM supervisor.change_evaluations n
                             WHERE n.proposal_id = e.proposal_id AND n.created_at > e.created_at)
           ORDER BY e.created_at""").fetchall()


def check(conn: psycopg.Connection, s: Settings,
          starter: Callable[..., dict[str, Any]] = deploy.start_deployment) -> dict[str, Any]:
    """Une ronde : rien à faire, calibration en cours, verrouillé, ou déploiement lancé par le superviseur."""
    todo = pending(conn)
    if not todo:
        return {"state": "idle"}
    cal = calibration(conn, s)
    if not cal["done"]:
        return {"state": "calibration", **cal, "waiting": len(todo)}
    iso = refresh_isolation(conn, s)
    if iso["state"] != "verified":
        st = conn.execute("SELECT lock_logged FROM supervisor.auto_deploy_state").fetchone()
        if not st["lock_logged"]:
            registry.append(conn, "auto_deploy_locked", {"waiting": [str(e["id"]) for e in todo],
                                                         "problems": iso["problems"]})
            conn.execute("UPDATE supervisor.auto_deploy_state SET lock_logged = true, updated_at = now()")
        return {"state": "locked", "problems": iso["problems"], "waiting": len(todo)}
    if deploy.open_canary(conn) or deploy.paused(conn):
        return {"state": "waiting", "waiting": len(todo)}
    ev = todo[0]
    res = starter(conn, s, str(ev["id"]), decided_by="supervisor_policy")
    registry.append(conn, "auto_deploy_started", {"evaluation_id": str(ev["id"]), "result": res.get("state")})
    return {"state": "deploying", "evaluation_id": str(ev["id"]), "result": res.get("state")}
