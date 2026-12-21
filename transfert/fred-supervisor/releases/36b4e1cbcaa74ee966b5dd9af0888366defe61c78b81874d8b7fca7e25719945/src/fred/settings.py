"""Configuration de Fred : fichier TOML du propriétaire et réglages de connexion."""

from __future__ import annotations

import copy
import os
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]          # code : src, prompts, migrations (la version en service)
# données et configuration : le dossier de Fred, même quand le superviseur lance une version archivée
HOME = Path(os.environ.get("FRED_HOME") or ROOT).resolve()
CONFIG_PATH = HOME / "config" / "fred.toml"
PROMPTS_DIR = ROOT / "prompts"
MIGRATIONS_DIR = ROOT / "migrations"


def eur(amount: float) -> int:
    """Euros -> micro-euros (entiers : jamais de float pour de l'argent en base)."""
    return round(amount * 1_000_000)


def fmt_eur(micros: int | None) -> str:
    if micros is None:
        return "—"
    return f"{micros / 1_000_000:.2f} €".replace(".", ",")


@dataclass(frozen=True)
class DbSettings:
    host: str
    port: int
    name: str
    admin_user: str
    worker_user: str
    superuser: str

    def dsn(self, user: str, dbname: str | None = None) -> str:
        return (f"host={self.host} port={self.port} dbname={dbname or self.name} "
                f"user={user} connect_timeout=5 application_name=fred")

    @property
    def admin_dsn(self) -> str:
        return self.dsn(self.admin_user)

    @property
    def worker_dsn(self) -> str:
        return self.dsn(self.worker_user)

    def super_dsn(self, dbname: str = "postgres") -> str:
        return self.dsn(self.superuser, dbname)

    def with_name(self, name: str) -> DbSettings:
        return replace(self, name=name)


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Config:
    raw: dict[str, Any]

    def section(self, name: str) -> dict[str, Any]:
        return self.raw.get(name, {})

    @property
    def db(self) -> DbSettings:
        d = self.section("database")
        return DbSettings(
            host=os.environ.get("FRED_DB_HOST", d.get("host", "127.0.0.1")),
            port=int(os.environ.get("FRED_DB_PORT", d.get("port", 5433))),
            name=os.environ.get("FRED_DB_NAME", d.get("name", "fred")),
            admin_user=d.get("admin_user", "fred_admin"),
            worker_user=d.get("worker_user", "fred_worker"),
            superuser=os.environ.get("FRED_DB_SUPERUSER", d.get("superuser", "postgres")),
        )

    @property
    def limits(self) -> dict[str, Any]:
        return self.section("limits")

    @property
    def scheduler(self) -> dict[str, Any]:
        return self.section("scheduler")

    @property
    def first_start(self) -> dict[str, Any]:
        return self.section("first_start")

    @property
    def finance(self) -> dict[str, Any]:
        return self.section("finance")

    @property
    def policy(self) -> dict[str, Any]:
        return self.section("policy")

    @property
    def continuity(self) -> dict[str, Any]:
        return self.section("continuity")

    def model(self, key: str = "main") -> dict[str, Any]:
        return self.section("models")[key]

    def budget_limits(self) -> dict[str, dict[str, int]]:
        """Catégorie -> plafonds en micro-euros (clés per_cycle, per_tx, per_day, per_month)."""
        out: dict[str, dict[str, int]] = {}
        for category, values in self.section("budgets").items():
            out[category] = {k: eur(v) for k, v in values.items()}
        return out

    def with_overrides(self, overrides: dict[str, Any]) -> Config:
        return Config(_merge(self.raw, overrides))


def load_config(path: Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    with open(path or CONFIG_PATH, "rb") as f:
        raw = tomllib.load(f)
    cfg = Config(raw)
    return cfg.with_overrides(overrides) if overrides else cfg
