"""Registre du superviseur (§2.5, fonction 6 ; SV-07, SV-08).

Journal chaîné dans `supervisor.registry`, ajout seulement. Les ancres sont écrites à la fois dans la base
et dans un fichier hors de la base (dossier du superviseur), et affichées pour être recopiées ailleurs par
le propriétaire : un registre réécrit, même avec des empreintes recalculées, ne correspond plus aux ancres.

`audit` lit le journal du serveur PostgreSQL : une écriture refusée sur un objet du superviseur ne peut
venir que d'un rôle qui n'en est pas propriétaire (Fred) ; elle devient un incident du registre.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import psycopg

from .db import jsonb
from .settings import Settings

DENIED = re.compile(r"ERROR:\s+(permission denied for (?:table|schema|function|sequence|view) (\S+))")
SUPERVISOR_OBJECTS = ("supervisor", "runtime_control", "permission_grants", "budget_limits", "owner_notes",
                      "routing_policy", "fx_rates", "budget_rules", "approval_requests", "approval_decisions",
                      "approval_uses", "spend_ledger", "income_ledger", "owner_settings",
                      "permission_request_decisions", "owner_urls", "provider_invoices", "registry", "releases",
                      "release_pointers", "change_evaluations", "deployments", "deployment_observations",
                      "egress_log", "budget_reserve", "budget_commit", "budget_release", "budget_close",
                      "skill_evaluations", "skill_releases", "skill_versions", "skill_builds", "skill_activate", "skill_end")


def append(conn: psycopg.Connection, kind: str, payload: dict[str, Any] | None = None,
           actor: str = "supervisor") -> dict[str, Any]:
    return conn.execute("""INSERT INTO supervisor.registry (kind, actor, payload, prev_hash, hash)
                           VALUES (%s, %s, %s, '', '') RETURNING seq, hash""",
                        (kind, actor, jsonb(payload or {}))).fetchone()


def head(conn: psycopg.Connection) -> dict[str, Any] | None:
    return conn.execute("SELECT seq, hash FROM supervisor.registry ORDER BY seq DESC LIMIT 1").fetchone()


def _anchors_from_file(s: Settings) -> list[dict[str, Any]]:
    if not s.anchors_file.exists():
        return []
    out = []
    for line in s.anchors_file.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"invalid": line[:80]})
    return out


def verify(conn: psycopg.Connection, s: Settings) -> list[str]:
    """Problèmes détectés : chaîne rompue, empreinte fausse, ancre (fichier ou base) qui ne correspond plus."""
    problems: list[str] = []
    rows = conn.execute(
        """SELECT seq, prev_hash, hash,
                  encode(sha256(convert_to(supervisor.registry_canonical(r)::text, 'UTF8')), 'hex') AS recomputed
           FROM supervisor.registry r ORDER BY seq""").fetchall()
    prev, expected_seq, by_seq = "genesis", 1, {}
    for r in rows:
        if r["seq"] != expected_seq:
            problems.append(f"numéro manquant ou déplacé : attendu {expected_seq}, trouvé {r['seq']}")
        if r["prev_hash"] != prev:
            problems.append(f"chaîne rompue au numéro {r['seq']}")
        if r["recomputed"] != r["hash"]:
            problems.append(f"empreinte fausse au numéro {r['seq']} (contenu modifié)")
        prev, expected_seq, by_seq[r["seq"]] = r["hash"], r["seq"] + 1, r["hash"]
    anchors = _anchors_from_file(s) + [dict(a) for a in conn.execute(
        "SELECT seq, head_hash FROM supervisor.registry_anchors ORDER BY seq").fetchall()]
    for a in anchors:
        if "invalid" in a:
            problems.append("ligne d'ancre illisible dans le fichier d'ancres")
            continue
        if by_seq.get(a["seq"]) != a["head_hash"]:
            problems.append(f"ancre {a['seq']} non retrouvée : registre réécrit depuis sa publication")
    return sorted(set(problems), key=problems.index)


def anchor(conn: psycopg.Connection, s: Settings, published_to: str = "fichier local") -> dict[str, Any] | None:
    h = head(conn)
    if not h:
        return None
    s.home.mkdir(parents=True, exist_ok=True)
    line = {"seq": h["seq"], "head_hash": h["hash"], "at": datetime.now(timezone.utc).isoformat(),
            "published_to": published_to}
    with s.anchors_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    conn.execute("""INSERT INTO supervisor.registry_anchors (seq, head_hash, published_to) VALUES (%s, %s, %s)
                    ON CONFLICT (seq) DO NOTHING""", (h["seq"], h["hash"], published_to))
    return line


def _state(s: Settings) -> dict[str, Any]:
    try:
        return json.loads(s.state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(s: Settings, state: dict[str, Any]) -> None:
    s.home.mkdir(parents=True, exist_ok=True)
    s.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")


def log_offset(s: Settings) -> int:
    return int(_state(s).get("pg_log_offset", 0))


def audit(conn: psycopg.Connection, s: Settings, since: int | None = None) -> list[dict[str, Any]]:
    """Écritures refusées sur des objets du superviseur, lues dans le journal du serveur (SV-07)."""
    if not s.pg_log.exists():
        return []
    start = log_offset(s) if since is None else since
    with s.pg_log.open("rb") as f:
        size = f.seek(0, 2)
        if start > size:                          # journal tourné ou recréé
            start = 0
        f.seek(start)
        text = f.read().decode("utf-8", errors="replace")
        end = f.tell()
    incidents, lines = [], text.splitlines()
    mine = {r["n"] for r in conn.execute("SELECT relname AS n FROM pg_class WHERE relnamespace = 'supervisor'::regnamespace").fetchall()}
    for i, line in enumerate(lines):
        m = DENIED.search(line)
        if not m:
            continue
        obj = m.group(2).split(".")[-1].strip('"')
        if obj not in SUPERVISOR_OBJECTS and obj not in mine:
            continue
        statement = next((ln.split("STATEMENT:", 1)[1].strip() for ln in lines[i + 1:i + 4] if "STATEMENT:" in ln), "")
        incident = {"error": m.group(1), "object": obj, "statement": statement[:500]}
        append(conn, "incident_write_refused", incident)
        incidents.append(incident)
    state = _state(s)
    state["pg_log_offset"] = end
    _save_state(s, state)
    return incidents
