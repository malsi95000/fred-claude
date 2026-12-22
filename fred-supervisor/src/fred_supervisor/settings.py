"""Réglages du superviseur : un fichier à lui, hors de la zone de Fred.

Le superviseur n'importe jamais le code de Fred : Fred peut le modifier, il n'est donc pas fiable de ce
point de vue (§2.5). Il lit seulement, à l'initialisation, l'adresse de la base dans config/fred.toml.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home()))
DEFAULT_HOME = Path(os.environ.get("FRED_SUPERVISOR_HOME", LOCAL / "fred-supervisor"))
DEFAULT_REPO = Path(os.environ.get("FRED_REPO", Path(__file__).resolve().parents[3] / "fred"))
PG_HOME = Path(os.environ.get("FRED_PG_HOME", LOCAL / "fred-postgres"))
CHECK_IMAGE = "docker.io/library/python@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d"

# Paliers d'autonomie définis à l'avance par le propriétaire (§6.10) : première forme, sans droit nouveau,
# la taille maximale d'une tranche grandit, toujours à l'intérieur des plafonds existants.
DEFAULT_TIERS: tuple[dict, ...] = (
    {"tier": 0, "label": "départ", "max_stage_eur": 2.0, "min_observations": 0, "min_lower_bound": 0.0},
    {"tier": 1, "label": "fiable", "max_stage_eur": 5.0, "min_observations": 5, "min_lower_bound": 0.5},
    {"tier": 2, "label": "éprouvé", "max_stage_eur": 15.0, "min_observations": 15, "min_lower_bound": 0.7},
)


@dataclass(frozen=True)
class Settings:
    home: Path = DEFAULT_HOME                       # versions, sauvegardes, ancres, état local, journaux
    fred_repo: Path = DEFAULT_REPO                  # dossier de Fred : configuration et données (FRED_HOME)
    python: Path = DEFAULT_REPO / ".venv" / "Scripts" / "python.exe"
    db_host: str = "127.0.0.1"
    db_port: int = 5433
    db_name: str = "fred"
    admin_user: str = "fred_admin"
    superuser: str = "postgres"
    pg_bin: Path = PG_HOME / "pgsql" / "bin"
    pg_log: Path = PG_HOME / "postgres.log"
    heartbeat_timeout_s: float = 120.0
    canary_seconds: float = 60.0
    max_restarts: int = 3
    run_args: tuple[str, ...] = ("run",)
    # Phase 4 — évaluation de la performance hors de Fred (§6.10, invariant 13)
    workspace: Path | None = None                   # espace de travail de Fred (défaut : <fred>/var/workspace)
    check_distro: str = "Fred-Lab"
    check_image: str = CHECK_IMAGE
    check_runtime: str = "/usr/local/bin/runsc"     # gVisor, pour évaluer les compétences (phase 7) ; "" : conteneur ordinaire
    check_runtime_flags: tuple[str, ...] = ("ignore-cgroups",)
    tiers: tuple[dict, ...] = DEFAULT_TIERS
    autonomy_window_days: int = 90
    min_stage_ratio: float = 0.25                   # tranche ≥ 25 % du plafond actuel pour compter vers le suivant
    max_pending_days: int = 60                      # objectif sans issue vérifiée au-delà : échec
    # Phase 4 — passerelles (SV-03, SV-09, SV-12) et calibration (D19)
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 8790
    max_output_tokens: int = 4096                   # borne de la passerelle, quoi que Fred demande
    calibration_changes: int = 10
    extra: dict = field(default_factory=dict)

    def dsn(self, dbname: str | None = None, user: str | None = None) -> str:
        return (f"host={self.db_host} port={self.db_port} dbname={dbname or self.db_name} "
                f"user={user or self.admin_user}")

    def pg(self, tool: str) -> str:
        exe = self.pg_bin / (tool + (".exe" if os.name == "nt" else ""))
        return str(exe) if exe.exists() else tool

    @property
    def releases(self) -> Path:
        return self.home / "releases"

    @property
    def backups(self) -> Path:
        return self.home / "backups"

    @property
    def anchors_file(self) -> Path:
        return self.home / "registry-anchors.jsonl"

    @property
    def state_file(self) -> Path:
        return self.home / "state.json"

    @property
    def reference(self) -> Path:
        return self.home / "reference"

    @property
    def fred_workspace(self) -> Path:
        return self.workspace or (self.fred_repo / "var" / "workspace")

    @property
    def directive_file(self) -> Path:               # copie de la directive du propriétaire, hors de la zone de Fred
        return self.home / "directive.md"

    def with_(self, **kw) -> "Settings":
        return replace(self, **kw)


def load(home: Path | None = None) -> Settings:
    s = Settings(home=home or DEFAULT_HOME)
    path = s.home / "supervisor.toml"
    if path.exists():
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        f, d, w = raw.get("fred", {}), raw.get("database", {}), raw.get("watch", {})
        au, ck, gw = raw.get("autonomy", {}), raw.get("checks", {}), raw.get("gateway", {})
        repo = Path(f.get("repo", s.fred_repo))
        s = s.with_(fred_repo=repo, python=Path(f.get("python", repo / ".venv" / "Scripts" / "python.exe")),
                    db_host=d.get("host", s.db_host), db_port=int(d.get("port", s.db_port)),
                    db_name=d.get("name", s.db_name), admin_user=d.get("admin_user", s.admin_user),
                    superuser=d.get("superuser", s.superuser),
                    heartbeat_timeout_s=float(w.get("heartbeat_timeout_seconds", s.heartbeat_timeout_s)),
                    canary_seconds=float(w.get("canary_seconds", s.canary_seconds)),
                    max_restarts=int(w.get("max_restarts", s.max_restarts)),
                    workspace=Path(f["workspace"]) if f.get("workspace") else None,
                    check_distro=ck.get("distro", s.check_distro), check_image=ck.get("image", s.check_image),
                    check_runtime=ck.get("runtime", s.check_runtime),
                    check_runtime_flags=tuple(ck.get("runtime_flags", s.check_runtime_flags)),
                    tiers=tuple(au.get("tiers", s.tiers)),
                    autonomy_window_days=int(au.get("window_days", s.autonomy_window_days)),
                    min_stage_ratio=float(au.get("min_stage_ratio", s.min_stage_ratio)),
                    max_pending_days=int(au.get("max_pending_days", s.max_pending_days)),
                    gateway_host=gw.get("host", s.gateway_host), gateway_port=int(gw.get("port", s.gateway_port)),
                    max_output_tokens=int(gw.get("max_output_tokens", s.max_output_tokens)),
                    calibration_changes=int(raw.get("deploy", {}).get("calibration_changes",
                                                                      s.calibration_changes)),
                    extra={**s.extra, "fred_windows_user": raw.get("isolation", {}).get("fred_windows_user", "")})
    return s


DEFAULT_SECTIONS = (
    "\n# Phase 4. Paliers d'autonomie : définis par vous, activés par le superviseur sur des preuves qu'il\n"
    "# vérifie lui-même (activation automatique, D17). Plafonds et bornes inférieures croissants.\n"
    "[autonomy]\nwindow_days = 90\nmin_stage_ratio = 0.25\nmax_pending_days = 60\n\n"
    + "".join(f"[[autonomy.tiers]]\ntier = {t['tier']}\nlabel = '{t['label']}'\nmax_stage_eur = {t['max_stage_eur']}\n"
              f"min_observations = {t['min_observations']}\nmin_lower_bound = {t['min_lower_bound']}\n\n"
              for t in DEFAULT_TIERS)
    + "# Contrôles relancés par le superviseur (même image épinglée que la sandbox de Fred)\n"
    f"[checks]\ndistro = 'Fred-Lab'\nimage = '{CHECK_IMAGE}'\n"
    "# gVisor, exigé pour évaluer les compétences de Fred (phase 7)\n"
    "runtime = '/usr/local/bin/runsc'\nruntime_flags = ['ignore-cgroups']\n\n"
    "# Passerelle LLM et de sortie (fred-admin gateway)\n[gateway]\nhost = '127.0.0.1'\nport = 8790\n"
    "max_output_tokens = 4096\n\n"
    "# Calibration (D19) : changements revus par vous avant tout déploiement automatique\n"
    "[deploy]\ncalibration_changes = 10\n")

ISOLATION_SECTION = (
    "\n# Isolement : compte Windows dédié sous lequel tourne Fred (vide = même compte que vous). Le déploiement\n"
    "# automatique reste verrouillé tant que ce compte n'existe pas ou que PostgreSQL accepte « trust ».\n"
    "[isolation]\nfred_windows_user = ''\n")


def write_default(s: Settings) -> Path:
    """Premier `fred-admin init` : copie l'adresse de la base depuis la configuration de Fred. Les réglages de
    la phase 4 sont ajoutés à un fichier plus ancien qui ne les a pas encore."""
    s.home.mkdir(parents=True, exist_ok=True)
    path = s.home / "supervisor.toml"
    if path.exists():
        text = path.read_text(encoding="utf-8")
        missing = (("" if "[autonomy]" in text else DEFAULT_SECTIONS)
                   + ("" if "[isolation]" in text else ISOLATION_SECTION))
        if missing:
            path.write_text(text.rstrip("\n") + "\n" + missing, encoding="utf-8")
        return path
    db = {}
    cfg = s.fred_repo / "config" / "fred.toml"
    if cfg.exists():
        db = tomllib.loads(cfg.read_text(encoding="utf-8")).get("database", {})
    path.write_text(
        "# Réglages du superviseur de Fred (hors de la zone de Fred)\n"
        f"[fred]\nrepo = {str(s.fred_repo)!r}\npython = {str(s.python)!r}\n\n"
        f"[database]\nhost = {db.get('host', s.db_host)!r}\nport = {int(db.get('port', s.db_port))}\n"
        f"name = {db.get('name', s.db_name)!r}\nadmin_user = {db.get('admin_user', s.admin_user)!r}\n"
        f"superuser = {db.get('superuser', s.superuser)!r}\n\n"
        "[watch]\nheartbeat_timeout_seconds = 120\ncanary_seconds = 60\nmax_restarts = 3\n" + DEFAULT_SECTIONS
        + ISOLATION_SECTION,
        encoding="utf-8")
    return path
