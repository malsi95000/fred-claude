"""Références de sources (§8.3) : un souvenir, une leçon ou une réponse à une menace cite ce qui la fonde.

Format : `type:uuid`, où type désigne un enregistrement du noyau (événement, expérience, souvenir,
artefact, exécution d'outil, objectif, tâche). Le noyau vérifie que chaque source existe et qu'elle est
visible dans le contexte de l'acteur : une source inventée par le LLM est refusée.
"""

from __future__ import annotations

import re
from uuid import UUID

import psycopg

REF_RE = re.compile(r"^(event|experience|memory|artifact|execution|goal|task|experiment):([0-9a-fA-F-]{36})$")
TABLES = {"event": "events", "experience": "experiences", "memory": "memory_records", "artifact": "artifacts",
          "execution": "tool_executions", "goal": "goals", "task": "tasks",
          "experiment": "causal_experiments"}


def parse(ref: str) -> tuple[str, UUID] | None:
    m = REF_RE.match(ref.strip())
    if not m:
        return None
    try:
        return m.group(1), UUID(m.group(2))
    except ValueError:
        return None


def check(conn: psycopg.Connection, refs: list[str]) -> list[str]:
    """Erreurs (liste vide : toutes les sources existent). Les tables viennent d'un dictionnaire fixe."""
    errors: list[str] = []
    for ref in refs:
        parsed = parse(ref)
        if parsed is None:
            errors.append(f"référence mal formée (attendu type:uuid) : {ref[:80]}")
            continue
        kind, ident = parsed
        row = conn.execute(f"SELECT 1 FROM {TABLES[kind]} WHERE id = %s", (ident,)).fetchone()
        if row is None:
            errors.append(f"source introuvable : {ref[:80]}")
    return errors


def normalize(refs: list[str]) -> list[str]:
    out: list[str] = []
    for ref in refs:
        parsed = parse(ref)
        if parsed and f"{parsed[0]}:{parsed[1]}" not in out:
            out.append(f"{parsed[0]}:{parsed[1]}")
    return out
