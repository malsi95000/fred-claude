-- Fred — schéma de la phase 5 (spécification V2.5.1, §3.6, §3.7, §5.6) : délégation à des sous-agents.
-- Un mandat est une tâche enfant (kind = 'mandate') que seule la base crée : profondeur, largeur, budget pris
-- sur l'enveloppe du parent, échéance, dédoublonnage et disjoncteur sont vérifiés ici, pas par le worker.
-- Exécuté par fred_admin.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Mandats et résultats
-- ---------------------------------------------------------------------------
CREATE TABLE mandates (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id               uuid NOT NULL UNIQUE REFERENCES tasks(id),     -- tâche exécutée par le sous-agent
  parent_task_id        uuid NOT NULL REFERENCES tasks(id),
  root_task_id          uuid NOT NULL REFERENCES tasks(id),
  parent_cycle_id       uuid NOT NULL REFERENCES cycles(id),
  depth                 smallint NOT NULL CHECK (depth >= 1),
  objective             text NOT NULL,
  acceptance_criteria   text NOT NULL,
  profile               text NOT NULL,
  inputs                text[] NOT NULL DEFAULT '{}',
  capabilities          text[] NOT NULL DEFAULT '{}',   -- demandées ∩ droits du parent ∩ ouvertes aux mandats
  refused_capabilities  text[] NOT NULL DEFAULT '{}',   -- demandées et non transmises (trace)
  memory_scope          jsonb NOT NULL DEFAULT '{}',
  budget_reservation_id uuid NOT NULL UNIQUE,
  budget_eur_micros     bigint NOT NULL CHECK (budget_eur_micros > 0),
  deadline              timestamptz NOT NULL,
  max_llm_calls         int NOT NULL CHECK (max_llm_calls > 0),
  may_delegate          boolean NOT NULL DEFAULT false CHECK (NOT may_delegate),
  result_schema         text NOT NULL,
  dedup_hash            text NOT NULL,
  tainted               boolean NOT NULL DEFAULT false, -- du contenu externe est entré dans le contexte du sous-agent
  created_at            timestamptz NOT NULL DEFAULT now(),
  -- résultat, écrit une seule fois par mandate_finish
  status                text CHECK (status IN ('succeeded', 'failed', 'timeout', 'budget_exhausted')),
  output                jsonb,
  artifact_refs         text[] NOT NULL DEFAULT '{}',
  untrusted_content     boolean,
  cost_eur_micros       bigint,
  reason                text,
  finished_at           timestamptz,
  collected_at          timestamptz,                    -- remis au parent
  CHECK ((status IS NULL) = (finished_at IS NULL))
);
CREATE INDEX mandates_active ON mandates (parent_task_id) WHERE finished_at IS NULL;
CREATE INDEX mandates_dedup ON mandates (dedup_hash, created_at);

-- La contamination suit le contenu : un document ou un fichier produit après une lecture externe reste marqué,
-- quel que soit l'agent qui le relit ensuite.
ALTER TABLE artifacts ADD COLUMN untrusted boolean NOT NULL DEFAULT false;
ALTER TABLE sandbox_runs ADD COLUMN untrusted boolean NOT NULL DEFAULT false;
ALTER TABLE cycles ADD COLUMN tainted boolean NOT NULL DEFAULT false;       -- du contenu externe y est entré
CREATE FUNCTION cycle_keeps_taint() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'cycle % : la marque de contenu externe ne s''efface pas', OLD.id;
END $$;
CREATE TRIGGER cycles_keep_taint BEFORE UPDATE ON cycles
  FOR EACH ROW WHEN (OLD.tainted AND NOT NEW.tainted) EXECUTE FUNCTION cycle_keeps_taint();
ALTER TABLE experiences ADD COLUMN untrusted boolean NOT NULL DEFAULT false;
UPDATE artifacts a SET untrusted = true
 WHERE a.content <> '' AND EXISTS (SELECT 1 FROM web_reads w WHERE w.task_id = a.task_id AND w.status = 'ok'
                                   AND w.created_at <= a.created_at);
UPDATE sandbox_runs r SET untrusted = true
 WHERE EXISTS (SELECT 1 FROM web_reads w WHERE w.task_id = r.task_id AND w.status = 'ok'
               AND w.created_at <= r.created_at);
UPDATE cycles c SET tainted = true
 WHERE EXISTS (SELECT 1 FROM web_reads w WHERE w.cycle_id = c.id AND w.status = 'ok');
UPDATE experiences e SET untrusted = true
 WHERE EXISTS (SELECT 1 FROM web_reads w WHERE w.task_id = e.task_id AND w.status = 'ok');
CREATE INDEX artifacts_untrusted ON artifacts (content_hash) WHERE untrusted;

-- Une exécution en sandbox est inscrite AVANT de lancer le programme, puis complétée une seule fois : un crash ou
-- une sortie illisible ne fait plus disparaître ni l'exécution (vérification exigée), ni sa contamination.
ALTER TABLE sandbox_runs DROP CONSTRAINT sandbox_runs_status_check;
ALTER TABLE sandbox_runs ADD CONSTRAINT sandbox_runs_status_check
  CHECK (status IN ('running', 'passed', 'failed', 'timeout', 'error'));
ALTER TABLE sandbox_runs ADD COLUMN before_hashes text[];                   -- fichiers présents au lancement
CREATE FUNCTION sandbox_run_finish(p_run uuid, p_status text, p_exit int, p_timed_out boolean, p_duration int,
                                   p_stdout text, p_stderr text, p_files jsonb, p_untrusted boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  UPDATE sandbox_runs
     SET status = p_status, exit_code = p_exit, timed_out = p_timed_out, duration_ms = p_duration, stdout = p_stdout,
         stderr = p_stderr, files = p_files, untrusted = untrusted OR p_untrusted, before_hashes = NULL
   WHERE id = p_run AND status = 'running';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'exécution en sandbox inconnue ou déjà terminée';
  END IF;
END $$;

-- Proposition de modification : du contenu externe a pu y entrer après son ouverture. Ne sait que passer à vrai.
CREATE FUNCTION change_taint(p_proposal uuid)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE change_proposals SET tainted = true WHERE id = p_proposal AND NOT tainted
$$;

-- ---------------------------------------------------------------------------
-- 2. Lignée : un mandat a toujours un parent et n'est créé que par mandate_create
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION tasks_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.kind = 'mandate' THEN
    IF current_user = 'fred_worker' THEN
      RAISE EXCEPTION 'un mandat se crée par mandate_create';
    END IF;
    IF NEW.parent_id IS NULL THEN
      RAISE EXCEPTION 'un mandat a toujours une tâche parente';
    END IF;
  END IF;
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

-- ---------------------------------------------------------------------------
-- 3. Création d'un mandat (§3.6, §3.7)
-- ---------------------------------------------------------------------------
CREATE FUNCTION mandate_create(p_parent uuid, p_cycle uuid, p_spec jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  par        tasks%ROWTYPE;
  v_envelope uuid;
  v_budget   bigint := (p_spec->>'budget_eur_micros')::bigint;
  v_profile  text := p_spec->>'profile';
  v_deadline timestamptz;
  v_inputs   text[];
  v_hash     text;
  v_known    mandates%ROWTYPE;
  v_id       uuid := gen_random_uuid();
  v_task     uuid;
  v_res      uuid;
  v_n        int;
BEGIN
  PERFORM pg_advisory_xact_lock(4244);           -- plafonds de largeur : une création à la fois
  -- NO KEY : une dépense du premier mandat référence la même racine, FOR UPDATE provoquerait un interblocage
  SELECT * INTO par FROM tasks WHERE id = p_parent FOR NO KEY UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tâche parente inconnue';
  END IF;
  IF par.depth >= owner_setting_int('delegation_max_depth', 1) OR par.kind = 'mandate' THEN
    RAISE EXCEPTION 'profondeur maximale : un sous-agent ne délègue pas';
  END IF;
  IF par.kind <> 'step' OR par.state <> 'running' THEN
    RAISE EXCEPTION 'seule une tâche d''exécution en cours délègue';
  END IF;
  IF EXISTS (SELECT 1 FROM goals WHERE id = par.goal_id AND status <> 'active') THEN
    RAISE EXCEPTION 'l''objectif de la tâche n''est plus actif';
  END IF;
  SELECT budget_reservation_id INTO v_envelope FROM cycles
   WHERE id = p_cycle AND task_id = p_parent AND ended_at IS NULL;
  IF v_envelope IS NULL THEN
    RAISE EXCEPTION 'aucun cycle ouvert de la tâche parente';
  END IF;

  IF coalesce((p_spec->>'deadline_minutes')::int, 0) <= 0 THEN
    RAISE EXCEPTION 'échéance obligatoire';
  END IF;
  IF (p_spec->>'deadline_minutes')::int > owner_setting_int('delegation_max_deadline_minutes', 1440) THEN
    RAISE EXCEPTION 'échéance trop lointaine : % minutes au plus',
      owner_setting_int('delegation_max_deadline_minutes', 1440);
  END IF;
  v_deadline := now() + make_interval(mins => (p_spec->>'deadline_minutes')::int);
  IF par.deadline IS NOT NULL AND par.deadline < v_deadline THEN
    v_deadline := par.deadline;
  END IF;
  IF v_deadline <= now() THEN
    RAISE EXCEPTION 'échéance de la tâche parente dépassée';
  END IF;

  IF v_budget IS NULL OR v_budget < owner_setting_int('delegation_min_budget_eur_micros', 50000) THEN
    RAISE EXCEPTION 'sous le seuil d''intérêt : une sous-tâche à moins de % micro-euros coûte moins cher sans mandat',
      owner_setting_int('delegation_min_budget_eur_micros', 50000);
  END IF;

  SELECT count(*) INTO v_n FROM mandates WHERE parent_task_id = p_parent AND finished_at IS NULL;
  IF v_n >= owner_setting_int('delegation_max_active_per_task', 3) THEN
    RAISE EXCEPTION 'largeur : % mandats actifs au plus par tâche', v_n;
  END IF;
  SELECT count(*) INTO v_n FROM mandates WHERE finished_at IS NULL;
  IF v_n >= owner_setting_int('delegation_max_active_total', 5) THEN
    RAISE EXCEPTION 'largeur : % mandats actifs au plus en tout', v_n;
  END IF;

  -- même objectif et mêmes entrées, dans la même tâche racine (seule à pouvoir relire le résultat) : pas de
  -- nouveau mandat dans la fenêtre ; un mandat raté peut être repris, un nombre limité de fois
  SELECT coalesce(array_agg(DISTINCT x ORDER BY x), '{}') INTO v_inputs
    FROM jsonb_array_elements_text(coalesce(p_spec->'inputs', '[]')) AS x;
  v_hash := encode(sha256(convert_to(
              lower(regexp_replace(btrim(p_spec->>'objective'), '\s+', ' ', 'g') COLLATE "pg_c_utf8") || '|' || v_inputs::text,
              'UTF8')), 'hex');
  SELECT * INTO v_known FROM mandates
   WHERE dedup_hash = v_hash AND root_task_id = coalesce(par.root_id, par.id)
     AND (status IS NULL OR status = 'succeeded')
     AND created_at > now() - make_interval(hours => owner_setting_int('delegation_dedup_hours', 24))
   ORDER BY created_at DESC LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'doublon : même objectif et mêmes entrées que le mandat % (read_mandate_result)', v_known.id;
  END IF;
  SELECT count(*) INTO v_n FROM mandates
   WHERE dedup_hash = v_hash AND root_task_id = coalesce(par.root_id, par.id)
     AND created_at > now() - make_interval(hours => owner_setting_int('delegation_dedup_hours', 24));
  IF v_n >= owner_setting_int('delegation_max_failures', 2) THEN
    RAISE EXCEPTION 'ce mandat a déjà échoué % fois : change d''approche ou fais-le toi-même', v_n;
  END IF;

  SELECT count(*) INTO v_n FROM mandates WHERE profile = v_profile AND created_at > now() - interval '1 day';
  IF v_n >= owner_setting_int('delegation_max_per_day_per_profile', 20) THEN
    RAISE EXCEPTION 'disjoncteur : % mandats en 24 h pour le profil %', v_n, v_profile;
  END IF;

  INSERT INTO tasks (goal_id, parent_id, kind, title, profile, state, priority, max_attempts, deadline, dedup_key,
                     payload)
  VALUES (par.goal_id, p_parent, 'mandate', left(p_spec->>'objective', 200), v_profile, 'ready', par.priority,
          par.max_attempts, v_deadline, 'mandate:' || v_id, jsonb_build_object('mandate_id', v_id))
  RETURNING id INTO v_task;
  -- pris sur l'enveloppe du cycle parent : la somme des enfants n'excède jamais ce qu'il lui reste
  v_res := budget_reserve('llm_api', v_budget, 'EUR', 'mandate_envelope', v_envelope, v_task, 'mandat ' || v_id);
  UPDATE tasks SET budget_reservation_id = v_res WHERE id = v_task;

  INSERT INTO mandates (id, task_id, parent_task_id, root_task_id, parent_cycle_id, depth, objective,
                        acceptance_criteria, profile, inputs, capabilities, refused_capabilities, memory_scope,
                        budget_reservation_id, budget_eur_micros, deadline, max_llm_calls, result_schema, dedup_hash,
                        tainted)
  SELECT v_id, v_task, p_parent, t.root_id, p_cycle, t.depth, p_spec->>'objective', p_spec->>'acceptance_criteria',
         v_profile, v_inputs,
         ARRAY(SELECT jsonb_array_elements_text(coalesce(p_spec->'capabilities', '[]'))),
         ARRAY(SELECT jsonb_array_elements_text(coalesce(p_spec->'refused_capabilities', '[]'))),
         coalesce(p_spec->'memory_scope', '{}'), v_res, v_budget, v_deadline,
         (p_spec->>'max_llm_calls')::int, p_spec->>'result_schema', v_hash,
         EXISTS (SELECT 1 FROM artifacts a WHERE a.untrusted AND 'artifact:' || a.id = ANY (v_inputs))
         OR EXISTS (SELECT 1 FROM memory_records r
                     WHERE r.provenance = 'external' AND 'memory:' || r.id = ANY (v_inputs))
         OR EXISTS (SELECT 1 FROM experiences e WHERE e.untrusted AND 'experience:' || e.id = ANY (v_inputs))
    FROM tasks t WHERE t.id = v_task;
  RETURN v_id;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Fin d'un mandat : résultat écrit une fois, enveloppe close, contamination constatée par la base
-- ---------------------------------------------------------------------------
CREATE FUNCTION mandate_finish(p_mandate uuid, p_status text, p_output jsonb, p_artifacts text[], p_reason text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  m       mandates%ROWTYPE;
  v_state text;
  v_cost  bigint;
  v_orphan uuid;
BEGIN
  SELECT * INTO m FROM mandates WHERE id = p_mandate FOR UPDATE;
  IF NOT FOUND OR m.finished_at IS NOT NULL THEN
    RAISE EXCEPTION 'mandat inconnu ou déjà terminé';
  END IF;
  SELECT state INTO v_state FROM tasks WHERE id = m.task_id FOR NO KEY UPDATE;
  IF v_state = 'running' THEN
    RAISE EXCEPTION 'mandat encore en cours d''exécution';
  END IF;
  IF p_status = 'succeeded' AND (v_state <> 'succeeded' OR p_output IS NULL) THEN
    RAISE EXCEPTION 'un mandat réussi a une tâche réussie et un résultat';
  END IF;
  IF p_status <> 'succeeded' THEN
    UPDATE tasks SET state = 'failed', last_error = left(coalesce(p_reason, p_status), 500), updated_at = now()
     WHERE id = m.task_id AND state NOT IN ('failed', 'cancelled');
  END IF;
  -- enveloppe d'un cycle jamais inscrit (crash à l'ouverture) : rien ne la solderait, et le mandat resterait ouvert
  FOR v_orphan IN
    SELECT r.reservation_id FROM spend_ledger r
     WHERE r.parent_reservation_id = m.budget_reservation_id AND r.entry_type = 'reserve'
       AND r.reservation_kind = 'cycle_envelope'
       AND NOT EXISTS (SELECT 1 FROM spend_ledger o WHERE o.reservation_id = r.reservation_id
                       AND o.entry_type IN ('commit', 'release'))
       AND NOT EXISTS (SELECT 1 FROM cycles c WHERE c.budget_reservation_id = r.reservation_id) LOOP
    PERFORM budget_close(v_orphan);
  END LOOP;
  v_cost := budget_close(m.budget_reservation_id);
  SELECT v_cost + coalesce(sum(budget_exposure(r.reservation_id)), 0) INTO v_cost      -- outils payants du mandat
    FROM spend_ledger r
   WHERE r.task_id = m.task_id AND r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL;
  UPDATE mandates
     SET status = p_status, output = p_output, artifact_refs = coalesce(p_artifacts, '{}'),
         untrusted_content = m.tainted OR EXISTS (SELECT 1 FROM web_reads w WHERE w.task_id = m.task_id AND w.status = 'ok'),
         cost_eur_micros = v_cost, reason = left(p_reason, 1000), finished_at = now()
   WHERE id = p_mandate;
  RETURN v_cost;
END $$;

-- Contenu externe entré autrement que par le web (fichier, souvenir) : vaut pour tout le reste du mandat
CREATE FUNCTION mandate_taint(p_mandate uuid)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE mandates SET tainted = true WHERE id = p_mandate AND NOT tainted AND finished_at IS NULL
$$;

CREATE FUNCTION mandate_mark_collected(p_mandate uuid, p_parent uuid)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE mandates SET collected_at = now()
   WHERE id = p_mandate AND parent_task_id = p_parent AND finished_at IS NOT NULL AND collected_at IS NULL
$$;

-- Coût du jour d'une tâche racine, mandats compris (réservations racines : les enfants y sont déjà inclus)
CREATE FUNCTION root_task_spent_today(p_root uuid) RETURNS bigint LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(budget_exposure(r.reservation_id)), 0)::bigint
    FROM spend_ledger r
   WHERE r.root_task_id = p_root AND r.entry_type = 'reserve' AND r.parent_reservation_id IS NULL
     AND r.created_at >= date_trunc('day', now())
$$;

-- ---------------------------------------------------------------------------
-- 5. Privilèges du worker : lecture seule sur les mandats, écriture par les fonctions
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION mandate_create(uuid, uuid, jsonb), mandate_finish(uuid, text, jsonb, text[], text),
  mandate_mark_collected(uuid, uuid), mandate_taint(uuid), root_task_spent_today(uuid), change_taint(uuid),
  sandbox_run_finish(uuid, text, int, boolean, int, text, text, jsonb, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION mandate_create(uuid, uuid, jsonb), mandate_finish(uuid, text, jsonb, text[], text),
  mandate_mark_collected(uuid, uuid), mandate_taint(uuid), root_task_spent_today(uuid), change_taint(uuid),
  sandbox_run_finish(uuid, text, int, boolean, int, text, text, jsonb, boolean) TO fred_worker;
GRANT SELECT ON mandates TO fred_worker;

-- Base déjà confiée au superviseur : les tables du propriétaire sont dans son schéma (comme le fait fred-admin init)
DO $$
DECLARE
  f regprocedure;
BEGIN
  IF to_regnamespace('supervisor') IS NOT NULL THEN
    FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.prosecdef AND p.proname LIKE 'mandate\_%' LOOP
      EXECUTE format('ALTER FUNCTION %s SET search_path = supervisor, public, pg_temp', f);
    END LOOP;
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 6. Souvenir d'un sous-agent : sans contexte d'acteur, ces fonctions échouent aussi (AT-29). La comparaison avec
--    une racine absente valait NULL, donc ni vrai ni faux, et laissait passer. Corps et réglages gardés tels quels.
-- ---------------------------------------------------------------------------
DO $$
DECLARE
  f     regprocedure;
  v_def text;
BEGIN
  FOREACH f IN ARRAY ARRAY['memory_set_status(uuid, text, text, uuid)', 'memory_declare_use(uuid, uuid, text)']::regprocedure[]
  LOOP
    v_def := pg_get_functiondef(f);
    IF position('OR m.author_root_task_id = v_root)' IN v_def) = 0 THEN
      RAISE EXCEPTION 'fonction inattendue : %', f;
    END IF;
    EXECUTE replace(v_def, 'OR m.author_root_task_id = v_root)', 'OR coalesce(m.author_root_task_id = v_root, false))');
  END LOOP;
END $$;

UPDATE fred_meta SET value = '6' WHERE key = 'schema_version';
