"""Estimation prudente et calcul du coût des appels (grille de prix versionnée de la configuration)."""

from __future__ import annotations

import json
import math
from typing import Any

from ..contracts import LLMRequest, LLMUsage, Money


def estimate_tokens(text: str) -> int:
    """Majorant grossier : environ trois caractères par token pour du français, plus une marge."""
    return len(text) // 3 + 16


def request_text(request: LLMRequest) -> str:
    return json.dumps({"system": request.system_blocks,
                       "tools": [t.model_dump() for t in request.tools],
                       "messages": request.messages}, ensure_ascii=False, default=str)


def max_cost(model: dict[str, Any], request: LLMRequest) -> Money:
    """Coût maximal : tous les tokens d'entrée estimés et la sortie au maximum autorisé."""
    in_tok = estimate_tokens(request_text(request))
    micros = math.ceil(in_tok * model["input_per_mtok"] + request.max_output_tokens * model["output_per_mtok"])
    return Money(micros=max(micros, 1), currency=model["currency"])


def cost(model: dict[str, Any], usage: LLMUsage) -> Money:
    """Coût réel. €/million de tokens = micro-€/token ; lecture de cache à 10 %, écriture à 125 %."""
    p_in, p_out = model["input_per_mtok"], model["output_per_mtok"]
    micros = math.ceil(usage.input_tokens * p_in + usage.output_tokens * p_out
                       + usage.cache_read_tokens * p_in * 0.10 + usage.cache_write_tokens * p_in * 1.25)
    return Money(micros=micros, currency=model["currency"])
