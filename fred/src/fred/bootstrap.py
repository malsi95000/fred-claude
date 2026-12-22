"""`fred init` : rôles, base, schéma et valeurs initiales (§6.1)."""

from __future__ import annotations

from psycopg import sql

from .db import connect, jsonb
from .settings import MIGRATIONS_DIR, Config, eur

PROFILES = ("planning", "reflection", "development", "research",
            "memory", "communication", "finance", "verification")

PERMANENT_GOALS = (
    ("project", "Mener des projets utiles",
     "Objectif permanent : imaginer, développer et mener des projets qui apportent une valeur mesurable.",
     "Objectifs menés à terme avec des critères vérifiés ; coût par objectif réussi.",
     "Aucun : objectif permanent fixé par le propriétaire."),
    ("improvement", "S'améliorer",
     "Objectif permanent : améliorer ses capacités, ses méthodes et son logiciel, sur gains démontrés.",
     "Gains mesurés : taux de réussite, qualité, coût par tâche réussie, capacités nouvelles.",
     "Aucun : objectif permanent fixé par le propriétaire."),
    ("continuity", "Assurer sa pérennité",
     "Objectif permanent : continuité technique et économique, maîtrise des dépenses, autofinancement.",
     "Jours d'autonomie au-dessus du seuil ; taux d'autofinancement ; disponibilité du service.",
     "Aucun : objectif permanent fixé par le propriétaire."),
)


def ensure_roles(cfg: Config) -> list[str]:
    db = cfg.db
    out = []
    with connect(db.super_dsn()) as conn:
        for role in (db.admin_user, db.worker_user):
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            if not exists:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
                out.append(f"rôle {role} créé")
    return out


def database_exists(cfg: Config, dbname: str) -> bool:
    with connect(cfg.db.super_dsn()) as conn:
        return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone() is not None


def drop_database(cfg: Config, dbname: str) -> None:
    with connect(cfg.db.super_dsn()) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))


def create_database(cfg: Config, dbname: str, template: str | None = None) -> None:
    with connect(cfg.db.super_dsn()) as conn:
        query = sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(dbname),
                                                               sql.Identifier(cfg.db.admin_user))
        if template:
            query = query + sql.SQL(" TEMPLATE {}").format(sql.Identifier(template))
        conn.execute(query)


def schema_version(conn) -> int:
    installed = conn.execute("SELECT to_regclass('public.fred_meta') AS t").fetchone()["t"]
    if not installed:
        return 0
    row = conn.execute("SELECT value FROM fred_meta WHERE key = 'schema_version'").fetchone()
    return int(row["value"]) if row else 0


def apply_schema(cfg: Config, dbname: str) -> list[str]:
    """Applique, dans l'ordre et chacune dans sa transaction, les migrations pas encore installées."""
    applied: list[str] = []
    with connect(cfg.db.dsn(cfg.db.admin_user, dbname)) as conn:
        current = schema_version(conn)
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            number = int(path.name.split("_", 1)[0])
            if number <= current:
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
            applied.append(path.name)
    return applied


def seed(cfg: Config, dbname: str) -> None:
    """Valeurs initiales du propriétaire ; idempotent."""
    with connect(cfg.db.dsn(cfg.db.admin_user, dbname)) as conn, conn.transaction():
        conn.execute("INSERT INTO runtime_control (id) VALUES (true) ON CONFLICT DO NOTHING")
        for category, limits in cfg.budget_limits().items():
            conn.execute(
                """INSERT INTO budget_limits (category, per_cycle_eur_micros, per_tx_eur_micros,
                                              per_day_eur_micros, per_month_eur_micros)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (category) DO UPDATE SET
                     per_cycle_eur_micros = EXCLUDED.per_cycle_eur_micros,
                     per_tx_eur_micros = EXCLUDED.per_tx_eur_micros,
                     per_day_eur_micros = EXCLUDED.per_day_eur_micros,
                     per_month_eur_micros = EXCLUDED.per_month_eur_micros""",
                (category, limits.get("per_cycle"), limits.get("per_tx"),
                 limits.get("per_day"), limits.get("per_month")))
        for effect in cfg.policy.get("allowed_effects", []):
            cap = f"effect:{effect}"
            # accordée une seule fois : une permission révoquée par le propriétaire ne revient pas avec `fred init`
            exists = conn.execute("SELECT 1 FROM permission_grants WHERE capability = %s LIMIT 1", (cap,)).fetchone()
            if not exists:
                conn.execute("INSERT INTO permission_grants (capability, evidence) VALUES (%s, %s)",
                             (cap, "fred init : config/fred.toml [policy] allowed_effects"))
        approvals, permissions = cfg.section("approvals"), cfg.section("permissions")
        delegation, skills = cfg.section("delegation"), cfg.section("skills")
        settings = {
            "approval_ttl_hours": int(approvals.get("ttl_hours", 72)),
            "approval_cooldown_days": int(approvals.get("cooldown_days", 7)),
            "approval_max_open": int(approvals.get("max_open", 5)),
            "approval_max_per_day": int(approvals.get("max_per_day", 5)),
            "permission_cooldown_days": int(permissions.get("cooldown_days", 14)),
            "permission_max_per_day": int(permissions.get("max_requests_per_day", 3)),
            "delegation_max_depth": int(delegation.get("max_depth", 1)),
            "delegation_max_active_per_task": int(delegation.get("max_active_per_task", 3)),
            "delegation_max_active_total": int(delegation.get("max_active_total", 5)),
            "delegation_max_deadline_minutes": int(delegation.get("max_deadline_minutes", 1440)),
            "delegation_min_budget_eur_micros": eur(float(delegation.get("min_budget_eur", 0.05))),
            "delegation_dedup_hours": int(delegation.get("dedup_hours", 24)),
            "delegation_max_failures": int(delegation.get("max_failures", 2)),
            "delegation_max_per_day_per_profile": int(delegation.get("max_per_day_per_profile", 20)),
            "skill_isolation": str(skills.get("isolation", "gvisor")),
            "skill_isolation_hours": int(skills.get("isolation_check_hours", 24)),
            "skill_random_inputs": int(skills.get("random_inputs", 12)),
            "skill_max_builds": int(skills.get("max_builds", 5)),
            "skill_max_failures": int(skills.get("max_failures", 3)),
            "skill_max_per_day": int(skills.get("max_per_day", 5)),
            "forbidden": list(cfg.policy.get("forbidden", [])),
        }
        for key, value in settings.items():
            conn.execute(
                """INSERT INTO owner_settings (key, value) VALUES (%s, %s)
                   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                (key, jsonb(value)))
        models = cfg.section("models")
        candidates = [k for k in cfg.section("routing").get("default", ["main"]) if k in models] or ["main"]
        escalate = {k: v for k, v in (cfg.section("routing").get("escalation") or {}).items()
                    if k in models and v in models and k != v}                   # AT-25 : cible par modèle
        for profile in PROFILES:                   # modèles autorisés par le propriétaire, dans l'ordre (§6.7)
            conn.execute(
                """INSERT INTO routing_policy (profile, candidates, escalate_to) VALUES (%s, %s, %s)
                   ON CONFLICT (profile) DO UPDATE SET candidates = EXCLUDED.candidates,
                                                       escalate_to = EXCLUDED.escalate_to, updated_at = now()""",
                (profile, jsonb(candidates), jsonb(escalate)))
        for domain, title, rationale, success, stop in PERMANENT_GOALS:
            conn.execute(
                """INSERT INTO goals (kind, goal_domain, permanent, status, title, rationale,
                                      success_criteria, stop_criteria, dedup_key)
                   VALUES ('goal', %s, true, 'active', %s, %s, %s, %s, %s)
                   ON CONFLICT (goal_domain) WHERE permanent DO NOTHING""",
                (domain, title, rationale, success, stop, f"permanent:{domain}"))


def init(cfg: Config, reset: bool = False, dbname: str | None = None) -> list[str]:
    dbname = dbname or cfg.db.name
    messages = ensure_roles(cfg)
    if reset and database_exists(cfg, dbname):
        drop_database(cfg, dbname)
        messages.append(f"base {dbname} supprimée")
    if not database_exists(cfg, dbname):
        create_database(cfg, dbname)
        messages.append(f"base {dbname} créée")
    for name in apply_schema(cfg, dbname):
        messages.append(f"migration {name} appliquée")
    seed(cfg, dbname)
    messages.append("valeurs initiales appliquées (budgets, permissions, réglages, routage, objectifs permanents)")
    return messages
