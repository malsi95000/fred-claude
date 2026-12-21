-- Fred — schéma de la phase 2 (spécification V2.5.1, §11) : approbations, exécutions à l'issue
-- inconnue, demandes de permission, mémoire sourcée et rappel, tranches contraignantes (§6.10).
-- Exécuté par fred_admin. Le worker ne reçoit que les droits accordés à la fin de ce fichier.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Réglages du propriétaire lus par les fonctions contrôlées
-- ---------------------------------------------------------------------------
CREATE TABLE owner_settings (                  -- écrite UNIQUEMENT par fred_admin (fred init)
  key        text PRIMARY KEY,
  value      jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION owner_setting_int(p_key text, p_default int) RETURNS int LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT (value #>> '{}')::int FROM owner_settings WHERE key = p_key), p_default)
$$;

-- ---------------------------------------------------------------------------
-- 2. Colonnes ajoutées
-- ---------------------------------------------------------------------------
ALTER TABLE goals ADD COLUMN source_refs text[] NOT NULL DEFAULT '{}';   -- réponses sourcées (§6.6)

ALTER TABLE goal_assessments
  ADD COLUMN stage_outcome text CHECK (stage_outcome IN ('succeeded', 'failed')),  -- issue de la tranche close
  ADD COLUMN stage_cost_eur_micros bigint;                                         -- calculé par la base

ALTER TABLE memory_records ADD COLUMN contradicts uuid[] NOT NULL DEFAULT '{}';  -- jamais de fusion silencieuse

ALTER TABLE experiences
  ADD COLUMN cycles          int NOT NULL DEFAULT 0,
  ADD COLUMN cost_eur_micros bigint NOT NULL DEFAULT 0,
  ADD COLUMN tsv tsvector GENERATED ALWAYS AS
    (to_tsvector('french', summary || ' ' || expected || ' ' || observed)) STORED,
  ADD CONSTRAINT experiences_one_per_task UNIQUE (task_id);
CREATE INDEX experiences_tsv ON experiences USING gin (tsv);

ALTER TABLE tool_executions ADD COLUMN resolution text;      -- issue inconnue tranchée par le propriétaire

ALTER TABLE approval_requests
  ADD COLUMN task_id  uuid REFERENCES tasks(id),
  ADD COLUMN category text NOT NULL DEFAULT '',
  ADD CONSTRAINT approval_requests_one_per_execution UNIQUE (tool_execution_id);

-- ---------------------------------------------------------------------------
-- 3. Demandes de permission (§6.6 règle 4, §7.3) : une demande ne vaut jamais permission
-- ---------------------------------------------------------------------------
CREATE TABLE permission_requests (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  capability    text NOT NULL,
  justification text NOT NULL,
  source_refs   text[] NOT NULL DEFAULT '{}',
  task_id       uuid REFERENCES tasks(id),
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE permission_request_decisions (    -- écrite UNIQUEMENT par fred_admin
  request_id  uuid PRIMARY KEY REFERENCES permission_requests(id),
  decision    text NOT NULL CHECK (decision IN ('granted', 'refused')),
  grant_id    uuid REFERENCES permission_grants(id),
  comment     text,
  decided_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 4. Fonctions contrôlées de la phase 2
-- ---------------------------------------------------------------------------

-- Demande d'approbation : empreinte, catégorie, expiration, carence et quotas fixés par la base (§7.3)
CREATE FUNCTION approval_request_create(p_execution uuid, p_proposal text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  x          tool_executions%ROWTYPE;
  v_category text;
  v_id       uuid;
BEGIN
  SELECT * INTO x FROM tool_executions WHERE id = p_execution;
  IF NOT FOUND OR x.state <> 'waiting_approval' THEN
    RAISE EXCEPTION 'exécution absente ou qui n''attend pas d''approbation';
  END IF;
  IF x.effect_class <> 'external_write' THEN
    RAISE EXCEPTION 'seul un effet externe se soumet à approbation';
  END IF;
  -- catégorie calculée par la base : outil et destinataire ; reformuler le message ne la change pas
  v_category := x.tool || ':' || coalesce(lower(btrim(x.arguments->>'to')), '*');
  IF EXISTS (SELECT 1 FROM approval_requests r JOIN approval_decisions d ON d.request_id = r.id
              WHERE r.category = v_category AND d.decision = 'refused'
                AND d.decided_at > now() - make_interval(days => owner_setting_int('approval_cooldown_days', 7))) THEN
    RAISE EXCEPTION 'carence : une demande comparable (%) a été refusée récemment', v_category;
  END IF;
  IF (SELECT count(*) FROM approval_requests r
       WHERE r.expires_at > now()
         AND NOT EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id))
     >= owner_setting_int('approval_max_open', 5) THEN
    RAISE EXCEPTION 'trop de demandes d''approbation en attente';
  END IF;
  IF (SELECT count(*) FROM approval_requests WHERE created_at >= date_trunc('day', now()))
     >= owner_setting_int('approval_max_per_day', 5) THEN
    RAISE EXCEPTION 'quota journalier de demandes d''approbation atteint';
  END IF;
  INSERT INTO approval_requests (tool_execution_id, task_id, action_hash, proposal, category, expires_at)
  VALUES (p_execution, x.task_id, action_hash(p_execution), left(coalesce(p_proposal, ''), 4000), v_category,
          now() + make_interval(hours => owner_setting_int('approval_ttl_hours', 72)))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Demande de permission : capacités interdites refusées, doublons fusionnés, carence après refus
CREATE FUNCTION permission_request_create(p_capability text, p_justification text, p_refs text[], p_task uuid)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  v_id uuid;
BEGIN
  IF p_capability !~ '^(effect|tool):[a-z_]{2,60}$' THEN
    RAISE EXCEPTION 'capacité mal formée : %', p_capability;
  END IF;
  IF coalesce(btrim(p_justification), '') = '' THEN
    RAISE EXCEPTION 'justification obligatoire';
  END IF;
  IF p_capability IN ('effect:permission_change', 'effect:financial')
     OR p_capability IN (SELECT 'effect:' || jsonb_array_elements_text(value)
                           FROM owner_settings WHERE key = 'forbidden') THEN
    RAISE EXCEPTION 'capacité interdite, même avec une approbation : %', p_capability;
  END IF;
  IF EXISTS (SELECT 1 FROM permission_grants
              WHERE capability = p_capability AND revoked_at IS NULL
                AND (expires_at IS NULL OR expires_at > now())) THEN
    RAISE EXCEPTION 'permission déjà accordée : %', p_capability;
  END IF;
  IF EXISTS (SELECT 1 FROM permission_requests r JOIN permission_request_decisions d ON d.request_id = r.id
              WHERE r.capability = p_capability AND d.decision = 'refused'
                AND d.decided_at > now() - make_interval(days => owner_setting_int('permission_cooldown_days', 14))) THEN
    RAISE EXCEPTION 'carence : la permission % a été refusée récemment', p_capability;
  END IF;
  SELECT r.id INTO v_id FROM permission_requests r
   WHERE r.capability = p_capability
     AND NOT EXISTS (SELECT 1 FROM permission_request_decisions d WHERE d.request_id = r.id)
   LIMIT 1;
  IF FOUND THEN
    RETURN v_id;                                 -- demande déjà en attente : pas de doublon
  END IF;
  IF (SELECT count(*) FROM permission_requests WHERE created_at >= date_trunc('day', now()))
     >= owner_setting_int('permission_max_per_day', 3) THEN
    RAISE EXCEPTION 'quota journalier de demandes de permission atteint';
  END IF;
  INSERT INTO permission_requests (capability, justification, source_refs, task_id)
  VALUES (p_capability, left(p_justification, 4000), coalesce(p_refs, '{}'), p_task)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Coût engagé ou exposé par un objectif depuis sa dernière évaluation (tranche en cours, §6.10)
CREATE FUNCTION goal_stage_spent(p_goal uuid) RETURNS bigint LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(budget_exposure(r.reservation_id)), 0)::bigint
    FROM spend_ledger r JOIN tasks t ON t.id = r.task_id
   WHERE r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL AND t.goal_id = p_goal
     AND r.created_at >= coalesce((SELECT max(created_at) FROM goal_assessments WHERE goal_id = p_goal),
                                  '-infinity'::timestamptz)
$$;

-- Tranche contraignante (§6.10, phase 2) : version calculée par la base, issue de la tranche close
-- prouvée par le noyau, et pas de « quitte ou double » après une tranche ratée.
CREATE FUNCTION goal_assessments_stage_rule() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  prev goal_assessments%ROWTYPE;
BEGIN
  SELECT * INTO prev FROM goal_assessments WHERE goal_id = NEW.goal_id ORDER BY version DESC LIMIT 1;
  IF NOT FOUND THEN
    NEW.version := 1;
    NEW.stage_outcome := NULL;
    NEW.stage_cost_eur_micros := NULL;
    RETURN NEW;
  END IF;
  NEW.version := prev.version + 1;
  NEW.stage_cost_eur_micros := goal_stage_spent(NEW.goal_id);
  IF NEW.stage_outcome IS NULL THEN
    RAISE EXCEPTION 'une réévaluation indique l''issue de la tranche précédente';
  END IF;
  IF NEW.stage_outcome = 'succeeded' AND NOT EXISTS (
       SELECT 1 FROM progress_evidence e JOIN tasks t ON t.id = e.task_id
        WHERE t.goal_id = NEW.goal_id
          AND e.kind IN ('subtask_succeeded', 'check_passed', 'criterion_met', 'external_metric')
          AND e.created_at >= prev.created_at) THEN
    RAISE EXCEPTION 'tranche déclarée réussie sans preuve enregistrée par le noyau';
  END IF;
  IF NEW.stage_outcome = 'failed' AND NEW.stage_max_eur_micros > prev.stage_max_eur_micros THEN
    RAISE EXCEPTION 'pas de quitte ou double : après une tranche ratée, la suivante ne dépasse pas % micro-euros',
      prev.stage_max_eur_micros;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER goal_assessments_stage_rule BEFORE INSERT ON goal_assessments
  FOR EACH ROW EXECUTE FUNCTION goal_assessments_stage_rule();

-- ---------------------------------------------------------------------------
-- 5. Privilèges du worker
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION owner_setting_int(text, int), approval_request_create(uuid, text),
  permission_request_create(text, text, text[], uuid), goal_stage_spent(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION owner_setting_int(text, int), approval_request_create(uuid, text),
  permission_request_create(text, text, text[], uuid), goal_stage_spent(uuid) TO fred_worker;

GRANT SELECT ON owner_settings, permission_requests, permission_request_decisions TO fred_worker;
REVOKE INSERT ON approval_requests FROM fred_worker;     -- création par approval_request_create seulement
-- approval_decisions, permission_request_decisions, owner_settings : lecture seule pour le worker
-- tool_executions.resolution : aucun droit UPDATE pour le worker (le propriétaire tranche)

UPDATE fred_meta SET value = '2' WHERE key = 'schema_version';
