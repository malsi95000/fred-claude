-- Schéma `supervisor` (spécification V2.5.1, §2.5 et §5.8) — appliqué par `fred-admin init`, jamais par Fred.
-- Rejouable : chaque étape vérifie l'état avant d'agir. Exécuté en une transaction par le rôle fred_admin.

CREATE SCHEMA IF NOT EXISTS supervisor AUTHORIZATION fred_admin;
REVOKE ALL ON SCHEMA supervisor FROM PUBLIC;
GRANT USAGE ON SCHEMA supervisor TO fred_worker;          -- lecture de ce qui est accordé, rien d'autre

-- ---------------------------------------------------------------------------
-- 1. Les objets du propriétaire quittent le schéma de Fred (le superviseur minimal des phases 1 et 2)
-- ---------------------------------------------------------------------------
DO $$
DECLARE
  t text;
  f regprocedure;
BEGIN
  FOREACH t IN ARRAY ARRAY['runtime_control', 'permission_grants', 'budget_limits', 'owner_notes', 'routing_policy',
                           'fx_rates', 'budget_rules', 'approval_requests', 'approval_decisions', 'approval_uses',
                           'spend_ledger', 'income_ledger', 'owner_settings', 'permission_request_decisions',
                           'owner_urls', 'provider_invoices'] LOOP
    IF to_regclass('public.' || t) IS NOT NULL THEN
      EXECUTE format('ALTER TABLE public.%I SET SCHEMA supervisor', t);
    END IF;
  END LOOP;
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = 'public' AND p.proname IN ('budget_exposure', 'budget_reserve', 'budget_commit',
                 'budget_release', 'budget_close', 'approval_consume', 'approval_request_create', 'action_hash',
                 'owner_setting_int') LOOP
    EXECUTE format('ALTER FUNCTION %s SET SCHEMA supervisor', f);
  END LOOP;
  -- une fonction SECURITY DEFINER cherche d'abord dans le schéma du superviseur : un objet homonyme créé
  -- un jour par Fred dans son schéma ne peut pas se substituer à une table du propriétaire
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname IN ('public', 'supervisor') AND p.prosecdef LOOP
    EXECUTE format('ALTER FUNCTION %s SET search_path = supervisor, public, pg_temp', f);
  END LOOP;
  EXECUTE format('ALTER DATABASE %I SET search_path = public, supervisor', current_database());
END $$;
SET LOCAL search_path = public, supervisor;

-- ---------------------------------------------------------------------------
-- 2. Registre du superviseur : journal chaîné, ancré hors de la base (SV-08)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.registry (
  seq        bigint PRIMARY KEY,
  ts         timestamptz NOT NULL DEFAULT now(),
  kind       text NOT NULL,
  actor      text NOT NULL CHECK (actor IN ('owner', 'supervisor')),
  db_role    text NOT NULL,
  payload    jsonb NOT NULL,
  prev_hash  text NOT NULL,
  hash       text NOT NULL
);

-- Table vide : son verrou met les écritures en file. Un verrou consultatif pourrait être pris par Fred, qui figerait ainsi
-- toute action du superviseur ; celui-ci demande un droit d'écriture que Fred n'a pas.
CREATE TABLE IF NOT EXISTS supervisor.registry_lock ();

CREATE OR REPLACE FUNCTION supervisor.registry_canonical(r supervisor.registry) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object('seq', r.seq, 'ts_us', (extract(epoch FROM r.ts) * 1000000)::bigint, 'kind', r.kind,
                            'actor', r.actor, 'db_role', r.db_role, 'payload', r.payload, 'prev_hash', r.prev_hash)
$$;

CREATE OR REPLACE FUNCTION supervisor.registry_chain() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  last_seq  bigint;
  last_hash text;
BEGIN
  LOCK TABLE supervisor.registry_lock IN EXCLUSIVE MODE;
  SELECT seq, hash INTO last_seq, last_hash FROM supervisor.registry ORDER BY seq DESC LIMIT 1;
  NEW.seq       := coalesce(last_seq, 0) + 1;
  NEW.ts        := clock_timestamp();
  NEW.db_role   := session_user;
  NEW.prev_hash := coalesce(last_hash, 'genesis');
  NEW.hash      := encode(sha256(convert_to(supervisor.registry_canonical(NEW)::text, 'UTF8')), 'hex');
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION supervisor.registry_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'registre du superviseur : ajout seulement';
END $$;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'registry_chain') THEN
    CREATE TRIGGER registry_chain BEFORE INSERT ON supervisor.registry
      FOR EACH ROW EXECUTE FUNCTION supervisor.registry_chain();
    CREATE TRIGGER registry_frozen BEFORE UPDATE OR DELETE OR TRUNCATE ON supervisor.registry
      FOR EACH STATEMENT EXECUTE FUNCTION supervisor.registry_frozen();
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS supervisor.registry_anchors (
  seq          bigint PRIMARY KEY,
  head_hash    text NOT NULL,
  published_to text NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 3. Versions, évaluations, déploiements, sorties (§5.8)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS supervisor.releases (
  hash        text PRIMARY KEY,                  -- empreinte de l'arbre (src, prompts, migrations, config)
  kind        text NOT NULL CHECK (kind IN ('base', 'snapshot', 'candidate')),
  path        text NOT NULL,
  proposal_id uuid,
  note        text,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.release_pointers (
  name       text PRIMARY KEY CHECK (name IN ('base', 'active', 'last_healthy')),
  hash       text NOT NULL REFERENCES supervisor.releases(hash),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.change_evaluations (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  proposal_id     uuid NOT NULL,                 -- référence vers la proposition de Fred
  artifact_hash   text NOT NULL,
  suite_version   text NOT NULL,                 -- version de la suite de référence
  baseline        jsonb NOT NULL,                -- mesures de la version en service
  candidate       jsonb NOT NULL,
  static_findings jsonb NOT NULL DEFAULT '[]',
  verdict         text NOT NULL CHECK (verdict IN ('passed', 'needs_review', 'rejected')),
  reasons         text[] NOT NULL DEFAULT '{}',
  evidence_ref    text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS supervisor.deployments (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  artifact_hash   text NOT NULL,
  evaluation_id   uuid REFERENCES supervisor.change_evaluations(id),
  state           text NOT NULL CHECK (state IN ('canary', 'active', 'rolled_back', 'aborted')),
  decided_by      text NOT NULL CHECK (decided_by IN ('supervisor_policy', 'owner')),
  rollback_target text NOT NULL,                 -- empreinte de la dernière version saine
  backup_ref      text NOT NULL,                 -- sauvegarde prise avant la bascule
  detail          text,
  started_at      timestamptz NOT NULL DEFAULT now(),
  ended_at        timestamptz
);

CREATE TABLE IF NOT EXISTS supervisor.deployment_observations (   -- mesures prises hors de Fred
  deployment_id uuid NOT NULL REFERENCES supervisor.deployments(id),
  observed_at   timestamptz NOT NULL DEFAULT now(),
  metric        text NOT NULL,
  value         double precision NOT NULL
);

CREATE TABLE IF NOT EXISTS supervisor.egress_log (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  ts          timestamptz NOT NULL DEFAULT now(),
  destination text NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('llm_call', 'http_read', 'external_effect', 'dependency')),
  bytes_out   bigint NOT NULL,
  rule_ref    text,
  decision    text NOT NULL CHECK (decision IN ('allowed', 'denied', 'needs_approval'))
);

-- Fred lit les verdicts et l'état des déploiements ; il n'écrit rien dans ce schéma (SV-07)
GRANT SELECT ON supervisor.change_evaluations, supervisor.deployments, supervisor.release_pointers
  TO fred_worker;
