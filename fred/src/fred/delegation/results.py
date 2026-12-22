"""Formats de résultat d'un mandat (`result_schema`, §3.6) et contrôle des documents cités.

Le noyau valide la forme et l'existence des documents. Le fond reste l'affirmation d'un sous-agent : la tâche
parente la reçoit comme une donnée à vérifier, et elle ne vaut jamais preuve de progrès.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field, ValidationError

Line = Annotated[str, Field(min_length=1, max_length=1000)]


class ReportResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=3, max_length=4000)
    findings: list[Line] = Field(default_factory=list, max_length=30)
    sources: list[Line] = Field(default_factory=list, max_length=30)
    recommendations: list[Line] = Field(default_factory=list, max_length=10)   # dont les effets externes utiles


class ArtifactResult(BaseModel):                 # exige au moins un document produit pendant le mandat
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=3, max_length=4000)
    recommendations: list[Line] = Field(default_factory=list, max_length=10)


SCHEMAS: dict[str, type[BaseModel]] = {"report": ReportResult, "artifact": ArtifactResult}


def validate(schema: str, output: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """(résultat conforme, erreurs) : l'un des deux est vide."""
    try:
        return SCHEMAS[schema].model_validate(output).model_dump(mode="json"), []
    except ValidationError as exc:
        return None, [f"{e['type']}:{'.'.join(map(str, e['loc']))}" for e in exc.errors()]


def resolve_artifacts(conn: psycopg.Connection, task_id: UUID, refs: list[str]) -> tuple[list[str], list[str]]:
    """Nom de document ou `artifact:<id>` → références des documents produits par ce mandat, et rien d'autre."""
    found: list[str] = []
    errors: list[str] = []
    for ref in refs:
        row = conn.execute(
            """SELECT id FROM artifacts WHERE task_id = %s AND (name = %s OR 'artifact:' || id = %s)
               ORDER BY created_at DESC LIMIT 1""", (task_id, ref, ref)).fetchone()
        if row is None:
            errors.append(f"document non produit par ce mandat : {ref[:80]}")
        elif f"artifact:{row['id']}" not in found:
            found.append(f"artifact:{row['id']}")
    return found, errors
