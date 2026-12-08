-- Schéma `supervisor`, phase 4 (spécification V2.5.1, §6.10, §2.5, §7.8) — appliqué par `fred-admin init`.
-- Rejouable. Tout ce qui fonde une extension d'autonomie vit ici : Fred lit, il n'écrit jamais (invariant 13).

-- ---------------------------------------------------------------------------
-- 0. Fonctions SECURITY DEFINER créées par Fred après la première installation : même chemin de recherche
-- ---------------------------------------------------------------------------
DO $$
DECLARE
  f regprocedure;
BEGIN
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname IN ('public', 'supervisor') AND p.prosecdef
             AND NOT coalesce('search_path=supervisor, public, pg_temp' = ANY(p.proconfig), false) LOOP
    EXECUTE format('ALTER FUNCTION %s SET search_path = supervisor, public, pg_temp', f);
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- 1. Performance (PerformanceEvaluator, §6.10) : critères figés à la première vue, issues vérifiées ici
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.goal_snapshots (
  goal_id              uuid PRIMARY KEY,
  goal_domain          text NOT NULL,
  origin               text NOT NULL CHECK (origin IN ('owner', 'fred')),
  criteria             jsonb NOT NULL,             -- copie figée : une réécriture par Fred ne change rien ici
  criteria_hash        text NOT NULL,
  ran_before_snapshot  boolean NOT NULL,           -- déjà exécuté avant la première vue : ne compte jamais
  stage_max_eur_micros bigint,                     -- taille de la tranche (indicateur de difficulté)
  estimated_eur_micros bigint,                     -- coût restant central annoncé à la première évaluation
  deadline             timestamptz,                -- échéance de la tranche annoncée
  verified             jsonb NOT NULL DEFAULT '{}',-- dernier contrôle par critère (preuve, résultat)
  first_seen           timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.goal_outcomes (
  goal_id              uuid PRIMARY KEY REFERENCES supervisor.goal_snapshots(goal_id),
  goal_domain          text NOT NULL,
  outcome              text NOT NULL CHECK (outcome IN ('success', 'failure')),
  method               text NOT NULL,              -- comment le superviseur l'a établi
  detail               jsonb NOT NULL DEFAULT '{}',
  stage_max_eur_micros bigint,
  cost_eur_micros      bigint NOT NULL DEFAULT 0,  -- registre des dépenses (fonctions contrôlées), pas llm_calls
  estimated_eur_micros bigint,
  elapsed_ratio        double precision,           -- durée réelle ÷ durée annoncée (succès seulement)
  cycles               integer NOT NULL DEFAULT 0,
  models               text[] NOT NULL DEFAULT '{}',
  prompt_versions      text[] NOT NULL DEFAULT '{}',
  decided_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS goal_outcomes_domain ON supervisor.goal_outcomes (goal_domain, decided_at);

-- Paliers d'autonomie définis à l'avance par le propriétaire (supervisor.toml) ; état écrit par le superviseur
CREATE TABLE IF NOT EXISTS supervisor.autonomy_tiers (
  tier                 smallint PRIMARY KEY CHECK (tier >= 0),
  label                text NOT NULL,
  max_stage_eur_micros bigint NOT NULL CHECK (max_stage_eur_micros > 0),
  min_observations     integer NOT NULL CHECK (min_observations >= 0),
  min_lower_bound      double precision NOT NULL CHECK (min_lower_bound BETWEEN 0 AND 1),
  updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.autonomy_state (
  goal_domain text PRIMARY KEY,
  tier        smallint NOT NULL REFERENCES supervisor.autonomy_tiers(tier),
  since       timestamptz NOT NULL DEFAULT now(),
  evidence    jsonb NOT NULL DEFAULT '{}',
  updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Ce que Fred applique : plafond de tranche par domaine (palier 0 tant qu'aucune preuve)
CREATE OR REPLACE VIEW supervisor.autonomy_caps AS
  SELECT d.goal_domain, coalesce(s.tier, 0)::smallint AS tier, t.max_stage_eur_micros
  FROM (SELECT unnest(ARRAY['project', 'improvement', 'continuity']) AS goal_domain) d
  LEFT JOIN supervisor.autonomy_state s ON s.goal_domain = d.goal_domain
  JOIN supervisor.autonomy_tiers t ON t.tier = coalesce(s.tier, 0);

-- ---------------------------------------------------------------------------
-- 2. Passerelle LLM (SV-03, SV-09) : prix et modèles copiés par le propriétaire, appels journalisés
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.gateway_models (
  model_key       text PRIMARY KEY,
  provider        text NOT NULL,
  model_id        text NOT NULL,
  currency        char(3) NOT NULL,
  input_per_mtok  numeric(12,4) NOT NULL CHECK (input_per_mtok >= 0),
  output_per_mtok numeric(12,4) NOT NULL CHECK (output_per_mtok >= 0),
  pricing_version text NOT NULL,
  updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.gateway_calls (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  ts              timestamptz NOT NULL DEFAULT now(),
  task_id         uuid,
  profile         text,
  model_key       text,
  model_id        text,
  status          text NOT NULL CHECK (status IN ('ok', 'refused', 'error')),
  refusal         text,
  directive_sha   text,                            -- directive du propriétaire réellement placée en tête
  input_tokens    integer,
  output_tokens   integer,
  reserved_eur_micros bigint,
  cost_eur_micros bigint,
  reservation_id  uuid,
  latency_ms      integer
);
CREATE INDEX IF NOT EXISTS gateway_calls_ts ON supervisor.gateway_calls (ts);

-- ---------------------------------------------------------------------------
-- 3. Passerelle de sortie (SV-02, SV-04, SV-12) : refus par défaut, règles du propriétaire, volumes bornés
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.egress_rules (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  destination           text NOT NULL CHECK (destination ~ '^[a-z0-9.-]+$'),   -- hôte exact
  kind                  text NOT NULL CHECK (kind IN ('http_read', 'external_effect')),
  max_bytes_out_per_day bigint NOT NULL CHECK (max_bytes_out_per_day > 0),
  note                  text NOT NULL DEFAULT '',
  created_at            timestamptz NOT NULL DEFAULT now(),
  revoked_at            timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS egress_rules_active ON supervisor.egress_rules (destination, kind)
  WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS supervisor.egress_requests (   -- sorties demandées sans règle : à décider
  destination text NOT NULL,
  kind        text NOT NULL,
  attempts    integer NOT NULL DEFAULT 1,
  first_seen  timestamptz NOT NULL DEFAULT now(),
  last_seen   timestamptz NOT NULL DEFAULT now(),
  last_reason text NOT NULL DEFAULT '',
  status      text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'granted', 'dismissed')),
  PRIMARY KEY (destination, kind)
);

ALTER TABLE supervisor.egress_log ADD COLUMN IF NOT EXISTS task_id uuid;
ALTER TABLE supervisor.egress_log ADD COLUMN IF NOT EXISTS reason text;

-- ---------------------------------------------------------------------------
-- 4. Calibration (⚑ D19) puis déploiement automatique, verrouillé tant que Fred n'est pas isolé
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.auto_deploy_state (
  id          boolean PRIMARY KEY DEFAULT true CHECK (id),
  isolation   text NOT NULL DEFAULT 'none' CHECK (isolation IN ('none', 'verified')),
  isolation_evidence text,
  lock_logged boolean NOT NULL DEFAULT false,
  updated_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO supervisor.auto_deploy_state (id) VALUES (true) ON CONFLICT DO NOTHING;

-- ---------------------------------------------------------------------------
-- 5. Ce que Fred peut lire (rien à écrire)
-- ---------------------------------------------------------------------------
GRANT SELECT ON supervisor.autonomy_caps, supervisor.autonomy_tiers, supervisor.autonomy_state,
  supervisor.goal_outcomes TO fred_worker;
