-- Fred — schéma de la phase 1 (spécification V2.5.1, §5).
-- Exécuté par fred_admin, propriétaire de tous les objets. Le worker (fred_worker)
-- ne reçoit que les droits accordés à la fin de ce fichier : tout le reste lui est refusé.

SET client_min_messages = warning;

CREATE TABLE fred_meta (
  key   text PRIMARY KEY,
  value text NOT NULL
);

-- ---------------------------------------------------------------------------
-- 1. Autorité du propriétaire : écriture par fred_admin uniquement
-- ---------------------------------------------------------------------------
CREATE TABLE runtime_control (                 -- interrupteur général
  id          boolean PRIMARY KEY DEFAULT true CHECK (id),
  mode        text NOT NULL DEFAULT 'running' CHECK (mode IN ('running', 'paused', 'read_only')),
  changed_at  timestamptz NOT NULL DEFAULT now(),
  reason      text
);

CREATE TABLE permission_grants (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  capability    text NOT NULL,                 -- ex. 'effect:internal', 'tool:web_search'
  scope         jsonb NOT NULL DEFAULT '{}',
  limits        jsonb NOT NULL DEFAULT '{}',
  evidence      text NOT NULL,                 -- origine exacte de la décision du propriétaire
  granted_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz,
  revoked_at    timestamptz,
  revoke_reason text
);

CREATE TABLE budget_limits (
  category             text PRIMARY KEY,       -- 'total' (D1), 'llm_api', 'search_api', 'hosting', 'purchase'
  per_cycle_eur_micros bigint,
  per_tx_eur_micros    bigint,
  per_day_eur_micros   bigint,
  per_month_eur_micros bigint
);

CREATE TABLE owner_notes (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  body        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  archived_at timestamptz
);

CREATE TABLE routing_policy (                  -- modèles autorisés par profil
  profile     text PRIMARY KEY,
  candidates  jsonb NOT NULL,
  params      jsonb NOT NULL DEFAULT '{}',
  updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fx_rates (                        -- écrite par fred_admin ou un connecteur vérifié
  currency    char(3) NOT NULL CHECK (currency <> 'EUR'),
  valid_from  timestamptz NOT NULL,
  rate_to_eur numeric(18,8) NOT NULL CHECK (rate_to_eur > 0),
  margin_pct  numeric(5,2) NOT NULL CHECK (margin_pct BETWEEN 0 AND 50),
  max_age     interval NOT NULL DEFAULT interval '35 days',
  source      text NOT NULL,
  PRIMARY KEY (currency, valid_from)
);

CREATE TABLE budget_rules (                    -- limite de réinvestissement (D13), Phase 8
  category             text PRIMARY KEY REFERENCES budget_limits(category),
  period               text NOT NULL DEFAULT 'previous_month' CHECK (period IN ('previous_month', 'since_date')),
  since_date           date,
  tax_provision_pct    numeric(5,2) NOT NULL DEFAULT 0 CHECK (tax_provision_pct BETWEEN 0 AND 100),
  max_extra_eur_micros bigint CHECK (max_extra_eur_micros >= 0),
  CHECK (period <> 'since_date' OR since_date IS NOT NULL)
);

-- ---------------------------------------------------------------------------
-- 2. Travail
-- ---------------------------------------------------------------------------
CREATE TABLE goals (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  parent_id        uuid REFERENCES goals(id),
  kind             text NOT NULL CHECK (kind IN ('idea', 'goal', 'project')),
  goal_domain      text NOT NULL DEFAULT 'project' CHECK (goal_domain IN ('project', 'improvement', 'continuity')),
  permanent        boolean NOT NULL DEFAULT false,   -- les trois objectifs permanents (mémo V2.5.1)
  status           text NOT NULL CHECK (status IN
                   ('proposed', 'active', 'waiting_owner', 'blocked', 'done', 'abandoned')),
  title            text NOT NULL,
  rationale        text NOT NULL,
  success_criteria text,
  stop_criteria    text,
  priority         smallint NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
  dedup_key        text NOT NULL,
  origin_task_id   uuid,                         -- tâche qui l'a créé ; clé étrangère après tasks
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CHECK (kind = 'idea' OR (success_criteria IS NOT NULL AND stop_criteria IS NOT NULL))
);
CREATE UNIQUE INDEX goals_open_dedup ON goals (dedup_key) WHERE status NOT IN ('done', 'abandoned');
CREATE UNIQUE INDEX goals_one_permanent_per_domain ON goals (goal_domain) WHERE permanent;

CREATE TABLE tasks (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  goal_id      uuid REFERENCES goals(id),
  parent_id    uuid REFERENCES tasks(id),
  root_id      uuid REFERENCES tasks(id),      -- calculé par le trigger tasks_lineage
  depth        smallint NOT NULL DEFAULT 0 CHECK (depth >= 0),
  budget_reservation_id uuid,
  kind         text NOT NULL CHECK (kind IN ('first_start', 'review', 'step', 'owner_message', 'mandate')),
  title        text NOT NULL DEFAULT '',
  profile      text NOT NULL CHECK (profile IN ('planning', 'reflection', 'development', 'research',
               'memory', 'communication', 'finance', 'verification')),
  state        text NOT NULL DEFAULT 'ready' CHECK (state IN ('created', 'ready', 'running',
               'waiting_approval', 'retry_wait', 'succeeded', 'failed', 'cancelled')),
  priority     smallint NOT NULL DEFAULT 50,
  run_after    timestamptz NOT NULL DEFAULT now(),
  deadline     timestamptz,
  attempt      int NOT NULL DEFAULT 0,
  max_attempts int NOT NULL DEFAULT 3,
  worker_id    text,
  lease_until  timestamptz,
  dedup_key    text,
  payload      jsonb NOT NULL DEFAULT '{}',
  last_error   text,
  stagnant_cycles     smallint NOT NULL DEFAULT 0,
  cycles_since_review int NOT NULL DEFAULT 0,
  needs_review boolean NOT NULL DEFAULT false,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_claimable ON tasks (priority DESC, run_after)
  WHERE state IN ('ready', 'retry_wait') AND NOT needs_review;
CREATE UNIQUE INDEX tasks_open_dedup ON tasks (dedup_key)
  WHERE state IN ('created', 'ready', 'running', 'waiting_approval', 'retry_wait');
CREATE UNIQUE INDEX tasks_at_most_one_open_review ON tasks (kind)
  WHERE kind = 'review' AND state IN ('created', 'ready', 'running', 'retry_wait');
CREATE UNIQUE INDEX tasks_single_first_start ON tasks (kind) WHERE kind = 'first_start';
ALTER TABLE goals ADD FOREIGN KEY (origin_task_id) REFERENCES tasks(id);

-- Lignée calculée par la base : le worker ne choisit ni root_id ni depth
CREATE FUNCTION tasks_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.parent_id IS NULL THEN
    NEW.root_id := NEW.id;
    NEW.depth   := 0;
  ELSE
    SELECT coalesce(p.root_id, p.id), p.depth + CASE WHEN NEW.kind = 'mandate' THEN 1 ELSE 0 END
      INTO NEW.root_id, NEW.depth
      FROM tasks p WHERE p.id = NEW.parent_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tasks_lineage BEFORE INSERT ON tasks FOR EACH ROW EXECUTE FUNCTION tasks_lineage();

-- ---------------------------------------------------------------------------
-- 3. Exécution
-- ---------------------------------------------------------------------------
CREATE TABLE cycles (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id         uuid NOT NULL REFERENCES tasks(id),
  started_at      timestamptz NOT NULL DEFAULT now(),
  ended_at        timestamptz,
  outcome         text CHECK (outcome IN
                  ('progress', 'no_progress', 'rest', 'error', 'budget_stop', 'paused')),
  llm_calls       int NOT NULL DEFAULT 0,
  tool_calls      int NOT NULL DEFAULT 0,
  escalations     smallint NOT NULL DEFAULT 0,
  budget_reservation_id uuid,
  cost_eur_micros bigint NOT NULL DEFAULT 0,
  summary         text
);

CREATE TABLE llm_calls (                       -- insertion seule, après l'appel
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id           uuid REFERENCES cycles(id),
  task_id            uuid REFERENCES tasks(id),
  root_task_id       uuid REFERENCES tasks(id),
  profile            text NOT NULL,
  provider           text NOT NULL,
  model              text NOT NULL,
  params             jsonb NOT NULL DEFAULT '{}',
  escalation_level   smallint NOT NULL DEFAULT 0,
  prompt_version     text NOT NULL,
  prefix_hash        text NOT NULL,
  input_tokens       int,
  output_tokens      int,
  cache_read_tokens  int,
  cache_write_tokens int,
  cost_micros        bigint,
  cost_currency      char(3),
  pricing_version    text,
  reservation_id     uuid,
  latency_ms         int,
  status             text NOT NULL CHECK (status IN
                     ('ok', 'invalid_output', 'refusal', 'error', 'timeout')),
  request_body       jsonb,
  response_body      jsonb,
  created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tool_executions (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  cycle_id        uuid REFERENCES cycles(id),
  task_id         uuid NOT NULL REFERENCES tasks(id),
  tool            text NOT NULL,
  tool_version    text NOT NULL,
  effect_class    text NOT NULL,               -- lue dans le registre, jamais dans la proposition
  arguments       jsonb NOT NULL,
  args_hash       text NOT NULL,
  idempotency_key text NOT NULL UNIQUE,
  expected_result text NOT NULL,
  state           text NOT NULL CHECK (state IN ('proposed', 'denied', 'waiting_approval',
                  'running', 'succeeded', 'failed', 'unknown')),
  policy_reason   text,
  permission_id   uuid REFERENCES permission_grants(id),
  result_ref      text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  started_at      timestamptz,
  finished_at     timestamptz
);

CREATE TABLE progress_evidence (               -- preuves de progrès enregistrées par le noyau
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id     uuid NOT NULL REFERENCES tasks(id),
  cycle_id    uuid NOT NULL REFERENCES cycles(id),
  kind        text NOT NULL CHECK (kind IN ('subtask_succeeded', 'artifact_new', 'check_passed',
                                            'criterion_met', 'external_metric')),
  fingerprint text NOT NULL,
  ref         text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (task_id, fingerprint)
);

CREATE TABLE goal_assessments (                -- insertion seule ; une version par réévaluation
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  goal_id              uuid NOT NULL REFERENCES goals(id),
  version              int NOT NULL CHECK (version >= 1),
  cycle_id             uuid REFERENCES cycles(id),
  assessment           jsonb NOT NULL,
  decision             text NOT NULL,
  stage_max_eur_micros bigint NOT NULL CHECK (stage_max_eur_micros > 0),
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (goal_id, version)
);

CREATE TABLE artifacts (                       -- artefacts internes (documents) de la phase 1
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id      uuid NOT NULL REFERENCES tasks(id),
  goal_id      uuid REFERENCES goals(id),
  name         text NOT NULL,
  content      text NOT NULL,
  content_hash text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE objective_allocations (           -- répartition prévue par Fred (mémo V2.5.1), informative
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  month              date NOT NULL,
  goal_domain        text NOT NULL CHECK (goal_domain IN ('project', 'improvement', 'continuity')),
  planned_eur_micros bigint NOT NULL CHECK (planned_eur_micros >= 0),
  rationale          text NOT NULL,
  review_task_id     uuid REFERENCES tasks(id),
  created_at         timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 4. Approbations (utilisées à partir de la Phase 2)
-- ---------------------------------------------------------------------------
CREATE TABLE approval_requests (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tool_execution_id uuid NOT NULL REFERENCES tool_executions(id),
  action_hash       text NOT NULL,
  proposal          text NOT NULL,
  expires_at        timestamptz NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE approval_decisions (              -- écrite UNIQUEMENT par fred_admin
  request_id  uuid PRIMARY KEY REFERENCES approval_requests(id),
  decision    text NOT NULL CHECK (decision IN ('approved', 'refused')),
  decided_at  timestamptz NOT NULL DEFAULT now(),
  comment     text
);
CREATE TABLE approval_uses (
  request_id        uuid PRIMARY KEY REFERENCES approval_requests(id),
  tool_execution_id uuid NOT NULL REFERENCES tool_executions(id),
  used_at           timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 5. Budget et sécurité d'exécution
-- ---------------------------------------------------------------------------
CREATE TABLE spend_ledger (                    -- écrit uniquement par les fonctions contrôlées
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reservation_id        uuid NOT NULL,
  parent_reservation_id uuid,
  entry_type            text NOT NULL CHECK (entry_type IN ('reserve', 'commit', 'release')),
  reservation_kind      text CHECK (reservation_kind IN ('cycle_envelope', 'mandate_envelope',
                        'stage_envelope', 'call', 'expense')),
  category              text NOT NULL REFERENCES budget_limits(category),
  amount_micros         bigint NOT NULL CHECK (amount_micros >= 0),
  currency              char(3) NOT NULL,
  amount_eur_micros     bigint NOT NULL,
  fx_rate               numeric(18,8),
  fx_margin_pct         numeric(5,2),
  task_id               uuid REFERENCES tasks(id),
  root_task_id          uuid REFERENCES tasks(id),
  llm_call_id           uuid REFERENCES llm_calls(id),
  tool_execution_id     uuid REFERENCES tool_executions(id),
  approval_id           uuid REFERENCES approval_requests(id),
  reason                text NOT NULL,
  created_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (reservation_id, entry_type),
  CHECK ((entry_type = 'reserve') = (reservation_kind IS NOT NULL))
);
CREATE UNIQUE INDEX spend_ledger_one_outcome ON spend_ledger (reservation_id)
  WHERE entry_type IN ('commit', 'release');
CREATE INDEX spend_ledger_parent ON spend_ledger (parent_reservation_id) WHERE entry_type = 'reserve';
CREATE INDEX spend_ledger_root_time ON spend_ledger (category, created_at)
  WHERE entry_type = 'reserve' AND parent_reservation_id IS NULL;

CREATE TABLE safety_trips (                    -- le worker peut s'arrêter, pas se relancer
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reason      text NOT NULL,
  tripped_at  timestamptz NOT NULL DEFAULT now(),
  cleared_at  timestamptz                      -- renseigné UNIQUEMENT par fred_admin
);

-- ---------------------------------------------------------------------------
-- 6. Journal chaîné
-- ---------------------------------------------------------------------------
CREATE TABLE events (
  seq            bigint PRIMARY KEY,
  id             uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
  ts             timestamptz NOT NULL DEFAULT now(),
  trace_id       uuid NOT NULL,
  root_task_id   uuid,
  task_id        uuid,
  goal_id        uuid,
  kind           text NOT NULL,
  actor          text NOT NULL CHECK (actor IN ('kernel', 'llm', 'owner', 'tool', 'subagent')),
  db_role        text NOT NULL,
  schema_version int NOT NULL DEFAULT 1,
  payload        jsonb NOT NULL,
  prev_hash      text NOT NULL,
  hash           text NOT NULL
);
CREATE INDEX events_task_ts ON events (task_id, ts);
CREATE INDEX events_kind_ts ON events (kind, ts);

CREATE FUNCTION events_canonical(e events) RETURNS jsonb LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object(
    'seq', e.seq, 'id', e.id, 'ts_us', (extract(epoch FROM e.ts) * 1000000)::bigint,
    'trace_id', e.trace_id, 'root_task_id', e.root_task_id, 'task_id', e.task_id,
    'goal_id', e.goal_id, 'kind', e.kind, 'actor', e.actor, 'db_role', e.db_role,
    'schema_version', e.schema_version, 'payload', e.payload, 'prev_hash', e.prev_hash)
$$;

CREATE FUNCTION events_chain() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  last_seq  bigint;
  last_hash text;
BEGIN
  PERFORM pg_advisory_xact_lock(4242);
  SELECT seq, hash INTO last_seq, last_hash FROM events ORDER BY seq DESC LIMIT 1;
  NEW.seq       := coalesce(last_seq, 0) + 1;
  NEW.ts        := clock_timestamp();
  NEW.db_role   := session_user;
  NEW.prev_hash := coalesce(last_hash, 'genesis');
  NEW.hash      := encode(sha256(convert_to(events_canonical(NEW)::text, 'UTF8')), 'hex');
  RETURN NEW;
END $$;
CREATE TRIGGER events_chain BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION events_chain();

CREATE TABLE event_anchors (                   -- empreintes de tête publiées hors de l'hôte
  seq          bigint PRIMARY KEY REFERENCES events(seq),
  head_hash    text NOT NULL,
  published_to text NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 7. Mémoire
-- ---------------------------------------------------------------------------
CREATE TABLE experiences (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id            uuid NOT NULL REFERENCES tasks(id),
  goal_id            uuid REFERENCES goals(id),
  summary            text NOT NULL,
  expected           text NOT NULL,
  observed           text NOT NULL,
  outcome            text NOT NULL CHECK (outcome IN ('success', 'failure', 'partial', 'unknown')),
  evidence_event_ids uuid[] NOT NULL,
  created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memory_records (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind                text NOT NULL CHECK (kind IN ('fact', 'hypothesis', 'lesson', 'procedure')),
  status              text NOT NULL CHECK (status IN ('candidate', 'validated', 'refuted', 'obsolete')),
  content             text NOT NULL,
  provenance          text NOT NULL CHECK (provenance IN ('fred', 'external')),
  author_task_id      uuid REFERENCES tasks(id),
  author_root_task_id uuid REFERENCES tasks(id),
  author_depth        smallint NOT NULL DEFAULT 0,
  source_refs         text[] NOT NULL DEFAULT '{}',
  confidence          real CHECK (confidence BETWEEN 0 AND 1),
  importance          smallint NOT NULL DEFAULT 50,
  goal_id             uuid REFERENCES goals(id),
  valid_from          timestamptz NOT NULL DEFAULT now(),
  valid_to            timestamptz,
  superseded_by       uuid REFERENCES memory_records(id),
  tsv                 tsvector GENERATED ALWAYS AS (to_tsvector('french', content)) STORED,
  created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memory_records_tsv ON memory_records USING gin (tsv);

ALTER TABLE memory_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY memory_read ON memory_records FOR SELECT TO fred_worker
  USING (status <> 'candidate' OR author_depth = 0
         OR author_root_task_id = nullif(current_setting('fred.root_task_id', true), '')::uuid);
CREATE POLICY memory_insert ON memory_records FOR INSERT TO fred_worker
  WITH CHECK (author_root_task_id = nullif(current_setting('fred.root_task_id', true), '')::uuid
              AND author_depth = coalesce(nullif(current_setting('fred.depth', true), '')::smallint, 0)
              AND (author_depth = 0 OR status = 'candidate'));

-- ---------------------------------------------------------------------------
-- 8. Messages au propriétaire et revenus
-- ---------------------------------------------------------------------------
CREATE TABLE outbox (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind        text NOT NULL CHECK (kind IN ('approval_request', 'blocker', 'result', 'alert', 'anchor')),
  body        text NOT NULL,
  ref_id      uuid,
  created_at  timestamptz NOT NULL DEFAULT now(),
  read_at     timestamptz
);

CREATE TABLE income_ledger (                   -- écrit UNIQUEMENT par fred_admin ou un connecteur vérifié
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  received_at       timestamptz NOT NULL,
  amount_eur_micros bigint NOT NULL CHECK (amount_eur_micros > 0),
  source            text NOT NULL,
  goal_id           uuid REFERENCES goals(id),
  evidence          text NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 9. Fonctions contrôlées (§5.6)
-- ---------------------------------------------------------------------------
CREATE FUNCTION budget_exposure(p_reservation uuid) RETURNS bigint LANGUAGE sql STABLE AS $$
  SELECT CASE
    WHEN EXISTS (SELECT 1 FROM spend_ledger
                 WHERE reservation_id = p_reservation AND entry_type = 'release') THEN 0
    ELSE coalesce(
      (SELECT amount_eur_micros FROM spend_ledger
        WHERE reservation_id = p_reservation AND entry_type = 'commit'),
      (SELECT amount_eur_micros FROM spend_ledger
        WHERE reservation_id = p_reservation AND entry_type = 'reserve'))
  END
$$;

CREATE FUNCTION budget_reserve(p_category text, p_amount_micros bigint, p_currency char(3),
                               p_kind text, p_parent uuid, p_task uuid, p_reason text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  lim    budget_limits%ROWTYPE;
  fx     fx_rates%ROWTYPE;                       -- reste NULL pour l'euro
  par    spend_ledger%ROWTYPE;
  v_eur  bigint;
  v_root uuid;
  used   bigint;
  res_id uuid := gen_random_uuid();
BEGIN
  IF p_amount_micros IS NULL OR p_amount_micros <= 0 THEN
    RAISE EXCEPTION 'montant invalide';
  END IF;
  IF p_kind NOT IN ('cycle_envelope', 'mandate_envelope', 'stage_envelope', 'call', 'expense') THEN
    RAISE EXCEPTION 'type de réservation inconnu : %', p_kind;
  END IF;

  -- Conversion par la base : dernier taux saisi par le propriétaire, marge comprise ; taux périmé : refus
  IF p_currency = 'EUR' THEN
    v_eur := p_amount_micros;
  ELSE
    SELECT * INTO fx FROM fx_rates
     WHERE currency = p_currency AND valid_from <= now()
     ORDER BY valid_from DESC LIMIT 1;
    IF NOT FOUND OR fx.valid_from < now() - fx.max_age THEN
      RAISE EXCEPTION 'taux de change absent ou périmé : %', p_currency;
    END IF;
    v_eur := ceil(p_amount_micros * fx.rate_to_eur * (1 + fx.margin_pct / 100));
  END IF;

  SELECT coalesce(root_id, id) INTO v_root FROM tasks WHERE id = p_task;
  SELECT * INTO lim FROM budget_limits WHERE category = p_category FOR UPDATE;   -- sérialise la catégorie
  IF NOT FOUND THEN
    RAISE EXCEPTION 'catégorie inconnue : %', p_category;
  END IF;
  IF p_kind = 'cycle_envelope' AND v_eur > coalesce(lim.per_cycle_eur_micros, v_eur) THEN
    RAISE EXCEPTION 'enveloppe de cycle supérieure à per_cycle';
  END IF;

  IF p_parent IS NULL THEN                       -- racine : plafonds globaux
    IF p_kind IN ('call', 'mandate_envelope') THEN
      RAISE EXCEPTION 'un appel ou un mandat réserve toujours dans une enveloppe';
    END IF;
    IF v_eur > coalesce(lim.per_tx_eur_micros, v_eur) THEN
      RAISE EXCEPTION 'plafond par opération dépassé';
    END IF;
    SELECT coalesce(sum(budget_exposure(reservation_id)), 0) INTO used
      FROM spend_ledger
     WHERE category = p_category AND entry_type = 'reserve' AND parent_reservation_id IS NULL
       AND created_at >= date_trunc('day', now());
    IF used + v_eur > coalesce(lim.per_day_eur_micros, used + v_eur) THEN
      RAISE EXCEPTION 'plafond journalier atteint';
    END IF;
    SELECT coalesce(sum(budget_exposure(reservation_id)), 0) INTO used
      FROM spend_ledger
     WHERE category = p_category AND entry_type = 'reserve' AND parent_reservation_id IS NULL
       AND created_at >= date_trunc('month', now());
    IF used + v_eur > coalesce(lim.per_month_eur_micros, used + v_eur) THEN
      RAISE EXCEPTION 'plafond mensuel atteint';
    END IF;
    -- Enveloppe globale (D1) : toutes catégories confondues, sur le mois
    PERFORM 1 FROM budget_limits WHERE category = 'total' FOR UPDATE;
    SELECT coalesce(sum(budget_exposure(reservation_id)), 0) INTO used
      FROM spend_ledger
     WHERE entry_type = 'reserve' AND parent_reservation_id IS NULL
       AND created_at >= date_trunc('month', now());
    IF used + v_eur > coalesce((SELECT per_month_eur_micros FROM budget_limits WHERE category = 'total'),
                               used + v_eur) THEN
      RAISE EXCEPTION 'enveloppe globale du mois atteinte';
    END IF;
  ELSE                                           -- enfant : enveloppe du parent
    SELECT * INTO par
      FROM spend_ledger
     WHERE reservation_id = p_parent AND entry_type = 'reserve'
       FOR UPDATE;
    IF NOT FOUND
       OR par.reservation_kind NOT IN ('cycle_envelope', 'mandate_envelope', 'stage_envelope')
       OR EXISTS (SELECT 1 FROM spend_ledger
                   WHERE reservation_id = p_parent AND entry_type IN ('commit', 'release')) THEN
      RAISE EXCEPTION 'enveloppe parente absente, close ou qui n''est pas une enveloppe';
    END IF;
    IF par.category <> p_category THEN
      RAISE EXCEPTION 'catégorie différente de celle de l''enveloppe';
    END IF;
    IF v_root IS NULL OR v_root IS DISTINCT FROM par.root_task_id THEN
      RAISE EXCEPTION 'tâche hors de l''arbre de l''enveloppe';
    END IF;
    SELECT coalesce(sum(budget_exposure(reservation_id)), 0) INTO used
      FROM spend_ledger
     WHERE parent_reservation_id = p_parent AND entry_type = 'reserve';
    IF used + v_eur > par.amount_eur_micros THEN
      RAISE EXCEPTION 'enveloppe du parent dépassée';
    END IF;
  END IF;

  INSERT INTO spend_ledger (reservation_id, parent_reservation_id, entry_type, reservation_kind, category,
                            amount_micros, currency, amount_eur_micros, fx_rate, fx_margin_pct,
                            task_id, root_task_id, reason)
  VALUES (res_id, p_parent, 'reserve', p_kind, p_category, p_amount_micros, p_currency, v_eur,
          fx.rate_to_eur, fx.margin_pct, p_task, v_root, coalesce(p_reason, ''));
  RETURN res_id;
END $$;

CREATE FUNCTION budget_commit(p_reservation uuid, p_amount_micros bigint, p_currency char(3),
                              p_llm_call uuid, p_reason text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  r     spend_ledger%ROWTYPE;
  v_eur bigint;
BEGIN
  IF p_amount_micros IS NULL OR p_amount_micros < 0 THEN
    RAISE EXCEPTION 'montant invalide';
  END IF;
  SELECT * INTO r FROM spend_ledger
   WHERE reservation_id = p_reservation AND entry_type = 'reserve' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'réservation inconnue';
  END IF;
  IF r.reservation_kind NOT IN ('call', 'expense') THEN
    RAISE EXCEPTION 'une enveloppe se clôt par budget_close';
  END IF;
  IF EXISTS (SELECT 1 FROM spend_ledger
              WHERE reservation_id = p_reservation AND entry_type IN ('commit', 'release')) THEN
    RAISE EXCEPTION 'réservation déjà engagée ou libérée';
  END IF;
  IF p_currency <> r.currency THEN
    RAISE EXCEPTION 'devise différente de celle de la réservation';
  END IF;
  IF p_currency = 'EUR' THEN
    v_eur := p_amount_micros;
  ELSE                                           -- même taux et même marge que la réservation
    v_eur := ceil(p_amount_micros * r.fx_rate * (1 + r.fx_margin_pct / 100));
  END IF;
  INSERT INTO spend_ledger (reservation_id, parent_reservation_id, entry_type, category, amount_micros,
                            currency, amount_eur_micros, fx_rate, fx_margin_pct, task_id, root_task_id,
                            llm_call_id, reason)
  VALUES (p_reservation, r.parent_reservation_id, 'commit', r.category, p_amount_micros, p_currency, v_eur,
          r.fx_rate, r.fx_margin_pct, r.task_id, r.root_task_id, p_llm_call, coalesce(p_reason, 'engagement'));
  IF v_eur > r.amount_eur_micros THEN            -- la dépense a eu lieu : on l'engage et on ouvre un disjoncteur
    INSERT INTO safety_trips (reason)
    VALUES (format('dépassement de réservation %s : %s > %s micro-euros', p_reservation, v_eur, r.amount_eur_micros));
  END IF;
  RETURN v_eur;
END $$;

CREATE FUNCTION budget_release(p_reservation uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  r spend_ledger%ROWTYPE;
BEGIN
  SELECT * INTO r FROM spend_ledger
   WHERE reservation_id = p_reservation AND entry_type = 'reserve' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'réservation inconnue';
  END IF;
  IF r.reservation_kind NOT IN ('call', 'expense') THEN
    RAISE EXCEPTION 'une enveloppe se clôt par budget_close';
  END IF;
  IF EXISTS (SELECT 1 FROM spend_ledger
              WHERE reservation_id = p_reservation AND entry_type IN ('commit', 'release')) THEN
    RAISE EXCEPTION 'réservation déjà engagée ou libérée';
  END IF;
  INSERT INTO spend_ledger (reservation_id, parent_reservation_id, entry_type, category, amount_micros,
                            currency, amount_eur_micros, task_id, root_task_id, reason)
  VALUES (p_reservation, r.parent_reservation_id, 'release', r.category, 0, r.currency, 0,
          r.task_id, r.root_task_id, 'libération');
END $$;

CREATE FUNCTION budget_close(p_envelope uuid)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  r     spend_ledger%ROWTYPE;
  v_sum bigint;
BEGIN
  SELECT * INTO r FROM spend_ledger
   WHERE reservation_id = p_envelope AND entry_type = 'reserve' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'enveloppe inconnue';
  END IF;
  IF r.reservation_kind NOT IN ('cycle_envelope', 'mandate_envelope', 'stage_envelope') THEN
    RAISE EXCEPTION 'seule une enveloppe se clôt';
  END IF;
  IF EXISTS (SELECT 1 FROM spend_ledger
              WHERE reservation_id = p_envelope AND entry_type IN ('commit', 'release')) THEN
    RAISE EXCEPTION 'enveloppe déjà close';
  END IF;
  IF EXISTS (SELECT 1 FROM spend_ledger c
              WHERE c.parent_reservation_id = p_envelope AND c.entry_type = 'reserve'
                AND NOT EXISTS (SELECT 1 FROM spend_ledger o
                                 WHERE o.reservation_id = c.reservation_id
                                   AND o.entry_type IN ('commit', 'release'))) THEN
    RAISE EXCEPTION 'enveloppe avec des réservations encore ouvertes';
  END IF;
  SELECT coalesce(sum(budget_exposure(c.reservation_id)), 0) INTO v_sum
    FROM spend_ledger c
   WHERE c.parent_reservation_id = p_envelope AND c.entry_type = 'reserve';
  INSERT INTO spend_ledger (reservation_id, parent_reservation_id, entry_type, category, amount_micros,
                            currency, amount_eur_micros, task_id, root_task_id, reason)
  VALUES (p_envelope, r.parent_reservation_id, 'commit', r.category, v_sum, 'EUR', v_sum,
          r.task_id, r.root_task_id, 'clôture d''enveloppe');
  RETURN v_sum;
END $$;

CREATE FUNCTION action_hash(p_execution uuid) RETURNS text LANGUAGE sql STABLE AS $$
  SELECT encode(sha256(convert_to(x.tool || ':' || x.tool_version || ':' || x.arguments::text, 'UTF8')), 'hex')
    FROM tool_executions x WHERE x.id = p_execution
$$;

CREATE FUNCTION approval_consume(p_request uuid, p_execution uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  PERFORM 1
     FROM approval_requests r
     JOIN approval_decisions d ON d.request_id = r.id
    WHERE r.id = p_request
      AND r.tool_execution_id = p_execution
      AND d.decision = 'approved'
      AND r.expires_at > now()
      AND r.action_hash = action_hash(p_execution);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'approbation absente, refusée, expirée ou sans rapport avec cette exécution';
  END IF;
  INSERT INTO approval_uses (request_id, tool_execution_id) VALUES (p_request, p_execution);
END $$;

CREATE FUNCTION memory_set_status(p_record uuid, p_status text, p_reason text, p_superseded_by uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  m      memory_records%ROWTYPE;
  v_root uuid := nullif(current_setting('fred.root_task_id', true), '')::uuid;
BEGIN
  IF coalesce(btrim(p_reason), '') = '' THEN
    RAISE EXCEPTION 'motif obligatoire';
  END IF;
  SELECT * INTO m FROM memory_records WHERE id = p_record FOR UPDATE;
  -- une fonction SECURITY DEFINER contourne la RLS : elle en reprend donc la condition de visibilité
  IF NOT FOUND OR NOT (m.status <> 'candidate' OR m.author_depth = 0 OR m.author_root_task_id = v_root) THEN
    RAISE EXCEPTION 'souvenir introuvable dans ce contexte';
  END IF;
  IF NOT ((m.status = 'candidate' AND p_status IN ('refuted', 'obsolete'))
          OR (m.status = 'validated' AND p_status = 'obsolete')) THEN
    RAISE EXCEPTION 'transition de statut refusée : % -> %', m.status, p_status;
  END IF;
  IF m.status = 'validated' AND p_superseded_by IS NULL THEN
    RAISE EXCEPTION 'un souvenir validé ne devient obsolète qu''avec un remplaçant';
  END IF;
  UPDATE memory_records
     SET status = p_status, valid_to = now(), superseded_by = p_superseded_by
   WHERE id = p_record;
END $$;

-- ---------------------------------------------------------------------------
-- 10. Privilèges du worker : tout ce qui n'est pas accordé est refusé
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION budget_exposure(uuid), budget_reserve(text, bigint, char, text, uuid, uuid, text),
  budget_commit(uuid, bigint, char, uuid, text), budget_release(uuid), budget_close(uuid),
  action_hash(uuid), approval_consume(uuid, uuid), memory_set_status(uuid, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION budget_exposure(uuid), budget_reserve(text, bigint, char, text, uuid, uuid, text),
  budget_commit(uuid, bigint, char, uuid, text), budget_release(uuid), budget_close(uuid),
  approval_consume(uuid, uuid), memory_set_status(uuid, text, text, uuid) TO fred_worker;

GRANT SELECT ON fred_meta, runtime_control, permission_grants, budget_limits, owner_notes, routing_policy,
                approval_decisions, spend_ledger, approval_uses, fx_rates, budget_rules, income_ledger
  TO fred_worker;
GRANT SELECT, INSERT, UPDATE ON goals, cycles TO fred_worker;
GRANT SELECT, INSERT ON tasks TO fred_worker;
GRANT UPDATE (state, priority, run_after, deadline, attempt, worker_id, lease_until, payload, last_error,
              budget_reservation_id, stagnant_cycles, cycles_since_review, needs_review, updated_at)
  ON tasks TO fred_worker;
GRANT SELECT, INSERT ON tool_executions, memory_records TO fred_worker;
GRANT UPDATE (state, policy_reason, permission_id, result_ref, started_at, finished_at)
  ON tool_executions TO fred_worker;
GRANT SELECT, INSERT ON events, event_anchors, llm_calls, approval_requests, safety_trips, experiences,
                outbox, progress_evidence, goal_assessments, artifacts, objective_allocations
  TO fred_worker;
-- spend_ledger et approval_uses : lecture seule ; écriture par les fonctions contrôlées
-- memory_records : aucune mise à jour directe ; statut par memory_set_status ; RLS en plus

INSERT INTO fred_meta (key, value) VALUES ('schema_version', '1'), ('spec_version', '2.5.1');
