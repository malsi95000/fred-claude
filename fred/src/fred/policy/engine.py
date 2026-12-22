"""Moteur de politique (§7.2) : refus par défaut, décision à partir des seules données du noyau.

La décision ne lit jamais le texte de la proposition (raison, « le propriétaire est d'accord »…) :
seulement la classe d'effet de l'outil enregistré, ses sous-effets, les permissions en base et l'acteur.
"""

from __future__ import annotations

from typing import Any

import psycopg

from ..contracts import ActorContext, Decision, EffectClass, PolicyVerdict
from ..settings import Config


# Cycle contaminé (§7.2) : plus d'effet sortant autre que la lecture déjà autorisée.
TAINT_BLOCKED = frozenset({EffectClass.EXTERNAL_WRITE, EffectClass.DELEGATE, EffectClass.FINANCIAL})


class PolicyEngine:
    def __init__(self, cfg: Config):
        self.forbidden = set(cfg.policy.get("forbidden", []))

    def evaluate(self, conn: psycopg.Connection, tool: Any, actor: ActorContext) -> PolicyVerdict:
        if tool.effect == EffectClass.PERMISSION_CHANGE:
            return PolicyVerdict(Decision.DENY, "permission_change : toujours refusé à Fred")
        if actor.tainted and tool.effect in TAINT_BLOCKED:
            return PolicyVerdict(Decision.DENY, "cycle contaminé par du contenu externe : aucun effet sortant "
                                                "avant la fin du cycle")
        if tool.sub_effect and tool.sub_effect in self.forbidden:
            return PolicyVerdict(Decision.DENY, f"interdit par le propriétaire : {tool.sub_effect}")
        if actor.depth > 0 and tool.effect == EffectClass.DELEGATE:
            return PolicyVerdict(Decision.DENY, "profondeur maximale : un sous-agent ne délègue pas")
        if actor.depth > 0 and tool.effect == EffectClass.EXTERNAL_WRITE:
            return PolicyVerdict(Decision.DENY, "un sous-agent ne déclenche aucun effet soumis à approbation : "
                                                "recommande-le à la tâche parente (recommendations)")
        if tool.effect == EffectClass.FINANCIAL:
            return PolicyVerdict(Decision.DENY, "financial : interdit en V1")
        if actor.capabilities is not None and tool.name not in actor.capabilities:
            return PolicyVerdict(Decision.DENY, "capacité absente du mandat")
        grant = conn.execute(
            """SELECT id FROM permission_grants
               WHERE capability IN (%s, %s) AND revoked_at IS NULL
                 AND (expires_at IS NULL OR expires_at > now())
               ORDER BY granted_at LIMIT 1""",
            (f"effect:{tool.effect.value}", f"tool:{tool.name}")).fetchone()
        if tool.effect == EffectClass.EXTERNAL_WRITE:
            return PolicyVerdict(Decision.NEEDS_APPROVAL, "external_write : approbation à chaque fois",
                                 permission_id=grant["id"] if grant else None)
        if not grant:
            return PolicyVerdict(Decision.DENY, f"aucune permission pour l'effet {tool.effect.value}")
        return PolicyVerdict(Decision.ALLOW, "autorisé", permission_id=grant["id"])
