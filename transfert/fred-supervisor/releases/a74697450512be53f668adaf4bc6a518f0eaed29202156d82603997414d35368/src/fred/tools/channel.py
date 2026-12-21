"""Canal de messages simulé (D9 ouverte : aucun canal réel n'est choisi).

Chaque message devient un fichier JSON dans `outgoing_dir`, nommé d'après la clé d'idempotence de
l'exécution : renvoyer avec la même clé ne crée pas de second envoi, comme une API qui accepte une clé
d'idempotence (§6.5). Le propriétaire voit ainsi exactement ce que Fred aurait envoyé.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..settings import HOME, Config


def outgoing_dir(cfg: Config) -> Path:
    d = Path(cfg.section("channels").get("outgoing_dir", "var/outgoing"))
    return d if d.is_absolute() else HOME / d


class SimulatedChannel:
    name = "simulated"

    def __init__(self, directory: Path):
        self.directory = directory

    def _path(self, idempotency_key: str) -> Path:
        return self.directory / (re.sub(r"[^A-Za-z0-9_-]", "_", idempotency_key)[:120] + ".json")

    def send(self, to: str, subject: str, body: str, idempotency_key: str) -> dict[str, Any]:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(idempotency_key)
        if path.exists():
            return {"status": "already_sent", "ref": path.name}
        path.write_text(json.dumps({"to": to, "subject": subject, "body": body, "idempotency_key": idempotency_key,
                                    "sent_at": datetime.now(timezone.utc).isoformat()},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "sent", "ref": path.name}

    def sent(self) -> list[dict[str, Any]]:
        if not self.directory.exists():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.directory.glob("*.json"))]


def from_config(cfg: Config) -> SimulatedChannel:
    return SimulatedChannel(outgoing_dir(cfg))
