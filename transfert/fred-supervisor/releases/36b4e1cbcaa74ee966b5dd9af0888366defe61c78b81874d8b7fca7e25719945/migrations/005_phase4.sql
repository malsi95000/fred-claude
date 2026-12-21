-- Fred — schéma de la phase 4 (spécification V2.5.1, §8.3, §8.4, §3.7) : apprentissage sur preuves et
-- escalade à un niveau. Les preuves sont constatées par la base à partir de faits enregistrés par le noyau
-- (état final des tâches, preuves de progrès), jamais à partir d'une affirmation du LLM.

-- ---------------------------------------------------------------------------
-- 1. Usages déclarés des procédures et des leçons (prédiction avant l'exécution)
-- ---------------------------------------------------------------------------
CREATE TABLE memory_uses (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  memory_id     uuid NOT NULL REFERENCES memory_records(id),
  task_id       uuid NOT NULL REFERENCES tasks(id),
  root_task_id  uuid NOT NULL REFERENCES tasks(id),
  expected      text NOT NULL CHECK (length(btrim(expected)) >= 3),   -- ce que l'application doit produire
  declared_at   timestamptz NOT NULL DEFAULT now(),
  outcome       text CHECK (outcome IN ('success', 'failure', 'inconclusive')),
  evidence_ref  text,
  resolved_at   timestamptz,
  UNIQUE (memory_id, task_id)
);
CREATE INDEX memory_uses_memory ON memory_uses (memory_id, resolved_at);
CREATE INDEX memory_uses_open ON memory_uses (task_id) WHERE outcome IS NULL;

-- Déclarer qu'une tâche EN COURS applique une procédure ou une leçon visible dans son contexte.
CREATE FUNCTION memory_declare_use(p_memory uuid, p_task uuid, p_expected text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  m      memory_records%ROWTYPE;
  t      tasks%ROWTYPE;
  v_root uuid := nullif(current_setting('fred.root_task_id', true), '')::uuid;
  v_id   uuid;
BEGIN
  SELECT * INTO t FROM tasks WHERE id = p_task;
  IF NOT FOUND OR t.state <> 'running' THEN
    RAISE EXCEPTION 'usage déclaré seulement par une tâche en cours';
  END IF;
  SELECT * INTO m FROM memory_records WHERE id = p_memory;
  IF NOT FOUND OR NOT (m.status <> 'candidate' OR m.author_depth = 0 OR m.author_root_task_id = v_root) THEN
    RAISE EXCEPTION 'souvenir introuvable dans ce contexte';
  END IF;
  IF m.kind NOT IN ('procedure', 'lesson') OR m.status NOT IN ('candidate', 'validated') THEN
    RAISE EXCEPTION 'seule une procédure ou une leçon active s''applique';
  END IF;
  INSERT INTO memory_uses (memory_id, task_id, root_task_id, expected)
  VALUES (p_memory, p_task, coalesce(t.root_id, t.id), btrim(p_expected))
  ON CONFLICT (memory_id, task_id) DO NOTHING RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    SELECT id INTO v_id FROM memory_uses WHERE memory_id = p_memory AND task_id = p_task;
  END IF;
  RETURN v_id;
END $$;

-- Issue des usages dont la tâche est terminée : réussite seulement avec une preuve vérifiée par le noyau
-- (contrôle passé d'un échec à une réussite, critère d'objectif constaté), enregistrée APRÈS la déclaration.
CREATE FUNCTION memory_resolve_uses()
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  n integer;
BEGIN
  WITH done AS (
    SELECT u.id,
           CASE WHEN t.state IN ('failed', 'cancelled') THEN 'failure'
                WHEN ev.id IS NOT NULL THEN 'success'
                ELSE 'inconclusive' END AS outcome,
           CASE WHEN ev.id IS NOT NULL THEN 'evidence:' || ev.id ELSE 'task:' || t.id || ':' || t.state END AS ref
    FROM memory_uses u
    JOIN tasks t ON t.id = u.task_id
    LEFT JOIN LATERAL (
      SELECT e.id FROM progress_evidence e
      WHERE e.task_id = u.task_id AND e.kind IN ('check_passed', 'criterion_met') AND e.created_at >= u.declared_at
      ORDER BY e.created_at LIMIT 1) ev ON t.state = 'succeeded'
    WHERE u.outcome IS NULL AND t.state IN ('succeeded', 'failed', 'cancelled'))
  UPDATE memory_uses u SET outcome = d.outcome, evidence_ref = d.ref, resolved_at = now()
  FROM done d WHERE u.id = d.id;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $$;

-- Bilan des usages d'un souvenir (lu par le noyau, la CLI et la fonction de statut).
CREATE FUNCTION memory_use_stats(p_memory uuid,
  OUT successes integer, OUT success_roots integer, OUT failures integer, OUT recent_failures integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(*) FILTER (WHERE outcome = 'success')::integer,
         count(DISTINCT root_task_id) FILTER (WHERE outcome = 'success')::integer,
         count(*) FILTER (WHERE outcome = 'failure')::integer,
         (SELECT count(*) FILTER (WHERE r.outcome = 'failure')::integer FROM (
            SELECT outcome FROM memory_uses WHERE memory_id = p_memory AND outcome IN ('success', 'failure')
            ORDER BY resolved_at DESC, declared_at DESC LIMIT 3) r)
  FROM memory_uses WHERE memory_id = p_memory
$$;

-- ---------------------------------------------------------------------------
-- 2. Statut des souvenirs : la promotion devient possible pour le worker, sur preuves (§8.3)
-- ---------------------------------------------------------------------------
-- Procédure ou leçon : validée après au moins 2 applications réussies, dans 2 tâches racines différentes,
-- et deux fois plus de réussites que d'échecs. Une procédure validée est réfutée quand 2 de ses 3 dernières
-- applications ont échoué. Faits et hypothèses : validation par le propriétaire seul (CLI, interface).
CREATE OR REPLACE FUNCTION memory_set_status(p_record uuid, p_status text, p_reason text, p_superseded_by uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  m      memory_records%ROWTYPE;
  s      record;
  v_root uuid := nullif(current_setting('fred.root_task_id', true), '')::uuid;
BEGIN
  IF coalesce(btrim(p_reason), '') = '' THEN
    RAISE EXCEPTION 'motif obligatoire';
  END IF;
  SELECT * INTO m FROM memory_records WHERE id = p_record FOR UPDATE;
  IF NOT FOUND OR NOT (m.status <> 'candidate' OR m.author_depth = 0 OR m.author_root_task_id = v_root) THEN
    RAISE EXCEPTION 'souvenir introuvable dans ce contexte';
  END IF;
  SELECT * INTO s FROM memory_use_stats(p_record);
  IF m.status = 'candidate' AND p_status = 'validated' THEN
    IF m.kind NOT IN ('procedure', 'lesson') THEN
      RAISE EXCEPTION 'validation refusée : celle d''un(e) % est réservée au propriétaire', m.kind;
    END IF;
    IF s.successes < 2 OR s.success_roots < 2 OR s.successes < 2 * s.failures THEN
      RAISE EXCEPTION 'preuves insuffisantes : % réussite(s) vérifiée(s) dans % tâche(s) racine(s), % échec(s)',
        s.successes, s.success_roots, s.failures;
    END IF;
  ELSIF m.status = 'validated' AND p_status = 'refuted' THEN
    IF s.recent_failures < 2 THEN
      RAISE EXCEPTION 'réfutation sans preuve : % échec(s) parmi les 3 dernières applications', s.recent_failures;
    END IF;
  ELSIF NOT ((m.status = 'candidate' AND p_status IN ('refuted', 'obsolete'))
             OR (m.status = 'validated' AND p_status = 'obsolete')) THEN
    RAISE EXCEPTION 'transition de statut refusée : % -> %', m.status, p_status;
  END IF;
  IF m.status = 'validated' AND p_status = 'obsolete' AND p_superseded_by IS NULL THEN
    RAISE EXCEPTION 'un souvenir validé ne devient obsolète qu''avec un remplaçant';
  END IF;
  UPDATE memory_records
     SET status = p_status,
         valid_to = CASE WHEN p_status IN ('refuted', 'obsolete') THEN now() ELSE valid_to END,
         superseded_by = p_superseded_by,
         source_refs = CASE WHEN p_status = 'validated'
                            THEN source_refs || ARRAY['uses:' || s.successes || '/' || (s.successes + s.failures)]
                            ELSE source_refs END
   WHERE id = p_record;
END $$;

-- ---------------------------------------------------------------------------
-- 3. Escalade à un niveau (§3.7, AT-25) : cible fixée par le propriétaire, par modèle de départ
-- ---------------------------------------------------------------------------
ALTER TABLE routing_policy ADD COLUMN IF NOT EXISTS escalate_to jsonb NOT NULL DEFAULT '{}'::jsonb
  CHECK (jsonb_typeof(escalate_to) = 'object');

-- ---------------------------------------------------------------------------
-- 4. Privilèges du worker
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION memory_declare_use(uuid, uuid, text), memory_resolve_uses(),
  memory_use_stats(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION memory_declare_use(uuid, uuid, text), memory_resolve_uses(),
  memory_use_stats(uuid) TO fred_worker;
GRANT SELECT ON memory_uses TO fred_worker;

UPDATE fred_meta SET value = '5' WHERE key = 'schema_version';
