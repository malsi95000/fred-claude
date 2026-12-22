-- Fred — schéma de la phase 7 (spécification V2.5.1, §6.11, §11 ; cadrage §10) : compétences (SkillBuilder).
-- Une compétence est un calcul pur : une entrée, une sortie, rien d'autre. Fred fixe d'abord ses schémas et ses cas
-- d'essai, puis écrit le code ; la base juge les essais. Seul le superviseur l'évalue et l'active, et elle ne tourne
-- jamais hors d'une sandbox dont l'isolement vient d'être éprouvé. Exécuté par fred_admin.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Tables
-- ---------------------------------------------------------------------------
CREATE TABLE skill_versions (                  -- ce que la compétence doit faire : figé avant toute ligne de code
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name          text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{2,39}$'),
  number        int NOT NULL CHECK (number > 0),
  task_id       uuid NOT NULL REFERENCES tasks(id),
  cycle_id      uuid NOT NULL REFERENCES cycles(id),
  goal_id       uuid REFERENCES goals(id),
  description   text NOT NULL CHECK (length(btrim(description)) BETWEEN 10 AND 600),
  need          text NOT NULL CHECK (length(btrim(need)) BETWEEN 10 AND 2000),   -- ce qui manque, et ce qui a été comparé
  input_schema  jsonb NOT NULL,
  output_schema jsonb NOT NULL,
  cases         jsonb NOT NULL,                -- [{"input": …, "expected": …}]
  untrusted     boolean NOT NULL DEFAULT false,
  state         text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'submitted', 'abandoned', 'withdrawn')),
  build_id      uuid,                          -- submitted : le code que les essais ont accepté
  created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  closed_at     timestamptz,
  UNIQUE (name, number),
  CHECK (state <> 'submitted' OR build_id IS NOT NULL)
);

CREATE TABLE skill_builds (                    -- un essai de code, jamais modifié
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  version_id   uuid NOT NULL REFERENCES skill_versions(id),
  number       int NOT NULL,
  cycle_id     uuid NOT NULL REFERENCES cycles(id),
  code         text NOT NULL CHECK (length(code) BETWEEN 1 AND 20000),
  code_hash    text NOT NULL,
  findings     jsonb NOT NULL DEFAULT '[]',    -- contrôle statique : non vide, le code n'est jamais exécuté
  untrusted    boolean NOT NULL DEFAULT false,
  status       text NOT NULL CHECK (status IN ('testing', 'refused', 'failed', 'passed', 'error')),
  reason       text,
  created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  finished_at  timestamptz,
  UNIQUE (version_id, number)
);
ALTER TABLE skill_versions ADD FOREIGN KEY (build_id) REFERENCES skill_builds(id);

CREATE TABLE isolation_checks (                -- tentatives d'évasion menées par le noyau dans sa propre sandbox
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  runner      text NOT NULL,
  image       text NOT NULL,
  runtime     text NOT NULL DEFAULT '',
  attempts    jsonb NOT NULL,                  -- {"reseau": {"blocked": true, "detail": "…"}, …}
  escaped     text[] NOT NULL,                 -- tentatives réussies, ou dont le résultat manque
  level       text NOT NULL CHECK (level IN ('none', 'container', 'gvisor')),
  created_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK ((level = 'none') = (escaped <> '{}'))
);

CREATE TABLE skill_runs (                      -- inscrite avant de lancer le programme, complétée une fois
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  build_id     uuid NOT NULL REFERENCES skill_builds(id),
  kind         text NOT NULL CHECK (kind IN ('test', 'use')),
  task_id      uuid NOT NULL REFERENCES tasks(id),
  cycle_id     uuid NOT NULL REFERENCES cycles(id),
  execution_id uuid REFERENCES tool_executions(id),
  check_id     uuid NOT NULL REFERENCES isolation_checks(id),
  inputs       jsonb NOT NULL,
  outputs      jsonb,                          -- [{"ok": valeur} | {"error": motif}], une par entrée atteinte
  outcome      text CHECK (outcome IN ('ok', 'failed', 'error')),     -- error : panne de la sandbox, ne dit rien du code
  reason       text,
  exit_code    bigint,
  timed_out    boolean,
  duration_ms  int,
  stderr       text,
  untrusted    boolean NOT NULL DEFAULT false,
  started_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  finished_at  timestamptz
);
CREATE INDEX skill_runs_build ON skill_runs (build_id, started_at);

-- Propriété du propriétaire et de son superviseur : Fred lit, il n'écrit jamais.
CREATE TABLE skill_evaluations (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  version_id    uuid NOT NULL REFERENCES skill_versions(id),
  code_hash     text NOT NULL,
  spec_hash     text NOT NULL,
  verdict       text NOT NULL CHECK (verdict IN ('passed', 'needs_review', 'rejected')),
  reasons       text[] NOT NULL DEFAULT '{}',
  evidence      jsonb NOT NULL DEFAULT '{}',
  isolation     text NOT NULL CHECK (isolation IN ('none', 'container', 'gvisor')),
  created_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE skill_releases (                  -- historique des mises en service
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name          text NOT NULL,
  version_id    uuid NOT NULL REFERENCES skill_versions(id),
  evaluation_id uuid NOT NULL REFERENCES skill_evaluations(id),
  decided_by    text NOT NULL CHECK (decided_by IN ('owner', 'supervisor_policy')),
  active_from   timestamptz NOT NULL DEFAULT clock_timestamp(),
  active_to     timestamptz,
  ended         text CHECK (ended IN ('replaced', 'suspended', 'retired')),
  ended_by      text CHECK (ended_by IN ('owner', 'supervisor_policy', 'fred', 'database')),
  reason        text,
  CHECK ((active_to IS NULL) = (ended IS NULL) AND (active_to IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX skill_releases_active ON skill_releases (name) WHERE active_to IS NULL;

-- ---------------------------------------------------------------------------
-- 2. Schémas : un sous-ensemble de JSON Schema. Un mot-clé inconnu est refusé, jamais ignoré.
-- ---------------------------------------------------------------------------
CREATE FUNCTION skill_schema_error(s jsonb, p_path text DEFAULT '', p_depth int DEFAULT 1) RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  t     text := s->>'type';
  extra text;
  lo    text;
  hi    text;
  k     text;
  e     text;
BEGIN
  p_path := CASE WHEN p_path = '' THEN 'racine' ELSE p_path END;
  IF jsonb_typeof(s) IS DISTINCT FROM 'object' OR jsonb_typeof(s->'type') IS DISTINCT FROM 'string'
     OR t NOT IN ('object', 'array', 'string', 'number', 'integer', 'boolean') THEN
    RETURN p_path || ' : type attendu parmi object, array, string, number, integer, boolean';
  END IF;
  IF p_depth > 5 THEN
    RETURN p_path || ' : plus de 5 niveaux';
  END IF;
  IF s ? 'description' AND jsonb_typeof(s->'description') <> 'string' THEN
    RETURN p_path || ' : description est un texte';
  END IF;
  IF length(s::text) > 8000 THEN
    RETURN p_path || ' : schéma de plus de 8000 caractères';
  END IF;
  SELECT string_agg(x, ', ' ORDER BY x) INTO extra FROM jsonb_object_keys(s) x
   WHERE x <> ALL (ARRAY['type', 'description'] || CASE t
     WHEN 'object' THEN ARRAY['properties', 'required', 'additionalProperties']
     WHEN 'array' THEN ARRAY['items', 'minItems', 'maxItems']
     WHEN 'string' THEN ARRAY['enum', 'minLength', 'maxLength']
     WHEN 'boolean' THEN ARRAY[]::text[]
     ELSE ARRAY['enum', 'minimum', 'maximum'] END);
  IF extra IS NOT NULL THEN
    RETURN p_path || ' : mot-clé non admis pour ' || t || ' : ' || extra;
  END IF;
  IF t = 'object' THEN
    IF jsonb_typeof(s->'properties') IS DISTINCT FROM 'object'
       OR (SELECT count(*) FROM jsonb_object_keys(s->'properties')) NOT BETWEEN 1 AND 20 THEN
      RETURN p_path || ' : properties décrit de 1 à 20 champs';
    END IF;
    IF s ? 'additionalProperties' AND s->'additionalProperties' <> 'false' THEN
      RETURN p_path || ' : additionalProperties vaut toujours false';
    END IF;
    IF s ? 'required' AND (jsonb_typeof(s->'required') <> 'array' OR EXISTS (
         SELECT 1 FROM jsonb_array_elements(s->'required') r
          WHERE jsonb_typeof(r) <> 'string' OR NOT s->'properties' ? (r #>> '{}'))) THEN
      RETURN p_path || ' : required nomme des champs de properties';
    END IF;
    FOR k IN SELECT x FROM jsonb_object_keys(s->'properties') x ORDER BY x LOOP
      IF k !~ '^[A-Za-z_][A-Za-z0-9_]{0,59}$' THEN
        RETURN p_path || ' : nom de champ refusé : ' || left(k, 60);
      END IF;
      e := skill_schema_error(s->'properties'->k, p_path || '.' || k, p_depth + 1);
      IF e IS NOT NULL THEN
        RETURN e;
      END IF;
    END LOOP;
    RETURN NULL;
  END IF;
  IF t = 'array' THEN
    IF jsonb_typeof(s->'maxItems') IS DISTINCT FROM 'number' OR (s->>'maxItems')::numeric NOT BETWEEN 1 AND 1000 THEN
      RETURN p_path || ' : un tableau a un maxItems de 1 à 1000';
    END IF;
    e := skill_schema_error(coalesce(s->'items', 'null'), p_path || '[]', p_depth + 1);
    IF e IS NOT NULL THEN
      RETURN e;
    END IF;
  END IF;
  SELECT a, b INTO lo, hi FROM (VALUES ('array', 'minItems', 'maxItems'), ('string', 'minLength', 'maxLength'),
                                       ('number', 'minimum', 'maximum'), ('integer', 'minimum', 'maximum')) v(n, a, b) WHERE n = t;
  IF (s ? lo AND jsonb_typeof(s->lo) <> 'number') OR (s ? hi AND jsonb_typeof(s->hi) <> 'number') THEN
    RETURN p_path || ' : ' || lo || ' et ' || hi || ' sont des nombres';
  END IF;
  IF t IN ('array', 'string') AND EXISTS (SELECT 1 FROM unnest(ARRAY[lo, hi]) x WHERE s ? x
       AND ((s->>x)::numeric < 0 OR (s->>x)::numeric <> trunc((s->>x)::numeric) OR (s->>x)::numeric > 100000)) THEN
    RETURN p_path || ' : ' || lo || ' et ' || hi || ' sont des entiers positifs';
  END IF;
  -- des entrées sont tirées au hasard dans ce schéma : elles doivent exister et rester petites
  IF (t = 'array' AND (s->>lo)::numeric > 10) OR (t = 'string' AND (s->>lo)::numeric > 1000) THEN
    RETURN p_path || ' : ' || lo || ' trop grand (10 pour un tableau, 1000 pour un texte)';
  END IF;
  IF t IN ('number', 'integer') AND EXISTS (SELECT 1 FROM unnest(ARRAY[lo, hi]) x WHERE abs((s->>x)::numeric) > 1e15) THEN
    RETURN p_path || ' : bornes limitées à 1e15';
  END IF;
  IF (s->>lo)::numeric > (s->>hi)::numeric OR (t = 'integer' AND ceil((s->>lo)::numeric) > floor((s->>hi)::numeric)) THEN
    RETURN p_path || ' : aucune valeur entre ' || lo || ' et ' || hi;
  END IF;
  IF s ? 'enum' THEN
    IF jsonb_typeof(s->'enum') <> 'array' OR jsonb_array_length(s->'enum') NOT BETWEEN 1 AND 50 THEN
      RETURN p_path || ' : enum liste de 1 à 50 valeurs';
    END IF;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(s->'enum') x WHERE skill_value_error(s - 'enum', x) IS NOT NULL) THEN
      RETURN p_path || ' : enum contient une valeur d''un autre type ou hors bornes';
    END IF;
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION skill_value_error(s jsonb, v jsonb, p_path text DEFAULT '') RETURNS text
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  t    text := s->>'type';
  got  text := jsonb_typeof(v);
  n    numeric;
  k    text;
  x    jsonb;
  i    int := 0;
  e    text;
BEGIN
  p_path := CASE WHEN p_path = '' THEN 'valeur' ELSE p_path END;
  IF got IS DISTINCT FROM (CASE t WHEN 'integer' THEN 'number' ELSE t END) THEN
    RETURN p_path || ' : ' || t || ' attendu, ' || coalesce(got, 'rien') || ' reçu';
  END IF;
  IF s ? 'enum' AND NOT s->'enum' @> jsonb_build_array(v) THEN
    RETURN p_path || ' : valeur hors de la liste admise';
  END IF;
  IF t = 'object' THEN
    FOR k IN SELECT y FROM jsonb_object_keys(v) y ORDER BY y LOOP
      IF NOT s->'properties' ? k THEN
        RETURN p_path || ' : champ inconnu ' || left(k, 60);
      END IF;
      e := skill_value_error(s->'properties'->k, v->k, p_path || '.' || k);
      IF e IS NOT NULL THEN
        RETURN e;
      END IF;
    END LOOP;
    SELECT r INTO k FROM jsonb_array_elements_text(coalesce(s->'required', '[]')) r WHERE NOT v ? r ORDER BY r LIMIT 1;
    RETURN CASE WHEN k IS NOT NULL THEN p_path || ' : champ ' || k || ' absent' END;
  ELSIF t = 'array' THEN
    n := jsonb_array_length(v);
    IF n < coalesce((s->>'minItems')::numeric, 0) OR n > (s->>'maxItems')::numeric THEN
      RETURN p_path || ' : ' || n || ' élément(s), hors bornes';
    END IF;
    FOR x IN SELECT y FROM jsonb_array_elements(v) y LOOP
      e := skill_value_error(s->'items', x, p_path || '[' || i || ']');
      IF e IS NOT NULL THEN
        RETURN e;
      END IF;
      i := i + 1;
    END LOOP;
  ELSIF t = 'string' THEN
    n := length(v #>> '{}');
    IF n < coalesce((s->>'minLength')::numeric, 0) OR n > coalesce((s->>'maxLength')::numeric, 100000) THEN
      RETURN p_path || ' : ' || n || ' caractère(s), hors bornes';
    END IF;
  ELSIF t IN ('number', 'integer') THEN
    IF length(v #>> '{}') > 400 THEN                         -- 1e5000 est un jsonb valide, que personne ne sait relire
      RETURN p_path || ' : nombre de plus de 400 chiffres';
    END IF;
    n := (v #>> '{}')::numeric;
    IF t = 'integer' AND n <> trunc(n) THEN
      RETURN p_path || ' : entier attendu';
    END IF;
    IF n < (s->>'minimum')::numeric OR n > (s->>'maximum')::numeric THEN
      RETURN p_path || ' : ' || left(n::text, 40) || ' hors bornes';
    END IF;
  END IF;
  RETURN NULL;
END $$;

-- Taille minimale, en caractères, d'une valeur dont tous les champs sont remplis : celle des entrées tirées au hasard.
CREATE FUNCTION skill_min_size(s jsonb) RETURNS numeric LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
  IF s ? 'enum' THEN
    RETURN (SELECT max(length(x::text)) FROM jsonb_array_elements(s->'enum') x);
  END IF;
  RETURN CASE s->>'type'
    WHEN 'object' THEN 2 + (SELECT sum(length(k) + 4 + skill_min_size(x)) FROM jsonb_each(s->'properties') p(k, x))
    WHEN 'array' THEN 2 + coalesce((s->>'minItems')::numeric, 0) * skill_min_size(s->'items')
    WHEN 'string' THEN 2 + coalesce((s->>'minLength')::numeric, 0)
    ELSE 5 END;
END $$;

CREATE FUNCTION skill_hash(p text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT encode(sha256(convert_to(p, 'UTF8')), 'hex') $$;

CREATE FUNCTION skill_spec_hash(v skill_versions) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT public.skill_hash(jsonb_build_array(v.name, v.number, v.description, v.input_schema, v.output_schema, v.cases)::text) $$;

CREATE FUNCTION owner_setting_text(p_key text, p_default text) RETURNS text LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT value #>> '{}' FROM owner_settings WHERE key = p_key), p_default) $$;

CREATE FUNCTION isolation_rank(p text) RETURNS int LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p WHEN 'gvisor' THEN 2 WHEN 'container' THEN 1 ELSE 0 END $$;

-- Compétences en service : c'est cette vue, et elle seule, que Fred peut utiliser.
CREATE VIEW skills_active AS
  SELECT r.id AS release_id, v.name, v.number, v.id AS version_id, b.id AS build_id, v.description, v.input_schema,
         v.output_schema, v.untrusted OR b.untrusted AS untrusted, b.code, b.code_hash, r.active_from, r.decided_by
    FROM skill_releases r JOIN skill_versions v ON v.id = r.version_id JOIN skill_builds b ON b.id = v.build_id
    JOIN skill_evaluations e ON e.id = r.evaluation_id
   WHERE r.active_to IS NULL AND e.version_id = v.id AND e.code_hash = b.code_hash AND b.code_hash = skill_hash(b.code)
     AND e.spec_hash = skill_spec_hash(v) AND e.verdict <> 'rejected' AND v.state = 'submitted'
     AND NOT EXISTS (SELECT 1 FROM skill_evaluations n WHERE n.version_id = v.id AND n.verdict = 'rejected' AND n.created_at > e.created_at);

-- ---------------------------------------------------------------------------
-- 3. Construire : le cahier des charges d'abord, le code ensuite, le verdict ici
-- ---------------------------------------------------------------------------
-- Une transaction qui garde un vieil instantané ne verrait ni une pause, ni une permission retirée, ni une suspension.
CREATE FUNCTION skill_fresh() RETURNS void LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF current_setting('transaction_isolation') <> 'read committed' THEN
    RAISE EXCEPTION 'transaction refusée : niveau « read committed » exigé';
  END IF;
END $$;

-- Extrait remis au modèle : une réponse très longue ou très imbriquée ne doit ni remplir son contexte ni bloquer le noyau.
CREATE FUNCTION skill_excerpt(p jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN length(p::text) <= 400 THEN p ELSE to_jsonb(left(p::text, 400) || '… (' || length(p::text) || ' caractères)') END $$;

CREATE FUNCTION skill_cycle(p_cycle uuid) RETURNS cycles LANGUAGE plpgsql STABLE AS $$
DECLARE
  c cycles%ROWTYPE;
BEGIN
  PERFORM skill_fresh();
  SELECT x.* INTO c FROM cycles x JOIN tasks t ON t.id = x.task_id
   WHERE x.id = p_cycle AND x.ended_at IS NULL AND t.state = 'running' AND t.depth = 0;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'cycle clos, ou tâche d''un sous-agent';
  END IF;
  RETURN c;
END $$;

CREATE FUNCTION skill_open(p_cycle uuid, p_spec jsonb, p_untrusted boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  c      cycles%ROWTYPE := skill_cycle(p_cycle);
  v_name text := p_spec->>'name';
  v_id   uuid;
  v_why  text;
  v_same text;
  x      record;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('skills'));           -- numéros de version et quota : un à la fois
  v_why := coalesce('entrée, ' || skill_schema_error(p_spec->'input_schema'), 'sortie, ' || skill_schema_error(p_spec->'output_schema'));
  IF v_why IS NOT NULL THEN
    RAISE EXCEPTION 'schéma refusé : %', v_why;
  END IF;
  IF concat(p_spec->>'description', p_spec->>'need') ~ '[\u0001-\u0008\u000b-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]' THEN
    RAISE EXCEPTION 'texte contenant un caractère invisible ou de contrôle';
  END IF;
  IF jsonb_path_exists(p_spec->'output_schema', '$.**.maxLength ? (@ > 9000)') THEN
    RAISE EXCEPTION 'schéma refusé : une réponse tient en 10000 caractères, maxLength en sortie doit valoir 9000 au plus';
  END IF;
  IF skill_min_size(p_spec->'input_schema') > 5000 THEN
    RAISE EXCEPTION 'schéma refusé : une entrée complète dépasserait 5000 caractères';
  END IF;
  IF jsonb_typeof(p_spec->'cases') IS DISTINCT FROM 'array' OR jsonb_array_length(p_spec->'cases') NOT BETWEEN 3 AND 20 THEN
    RAISE EXCEPTION 'de 3 à 20 cas d''essai, écrits avant le code';
  END IF;
  IF length((p_spec->'cases')::text) > 50000 THEN
    RAISE EXCEPTION 'cas d''essai trop volumineux (50000 caractères au plus)';
  END IF;
  FOR x IN SELECT y, n FROM jsonb_array_elements(p_spec->'cases') WITH ORDINALITY z(y, n) LOOP
    v_why := coalesce(CASE WHEN jsonb_typeof(x.y) <> 'object' OR x.y - 'input' - 'expected' <> '{}' THEN 'un cas est {input, expected}'
                           WHEN length((x.y->'expected')::text) > 9000 THEN 'résultat attendu de plus de 9000 caractères' END,
                      'entrée, ' || skill_value_error(p_spec->'input_schema', x.y->'input'),
                      'résultat attendu, ' || skill_value_error(p_spec->'output_schema', x.y->'expected'));
    IF v_why IS NOT NULL THEN
      RAISE EXCEPTION 'cas % : %', x.n, v_why;
    END IF;
  END LOOP;
  IF (SELECT count(DISTINCT y->'input') FROM jsonb_array_elements(p_spec->'cases') y) < jsonb_array_length(p_spec->'cases') THEN
    RAISE EXCEPTION 'deux cas ont la même entrée';
  END IF;
  IF (SELECT count(DISTINCT y->'expected') FROM jsonb_array_elements(p_spec->'cases') y) < 2 THEN
    RAISE EXCEPTION 'tous les cas attendent le même résultat : ils ne distinguent pas un calcul d''une constante';
  END IF;
  SELECT v.name || ' v' || v.number INTO v_same FROM skill_versions v
   WHERE v.state = 'submitted' AND v.input_schema = p_spec->'input_schema' AND v.output_schema = p_spec->'output_schema'
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p_spec->'cases') n                 -- égalité : « @> » ignore l'ordre
                      WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v.cases) o WHERE o = n))
     AND NOT EXISTS (SELECT 1 FROM skill_evaluations e WHERE e.version_id = v.id AND e.verdict = 'rejected')
     AND coalesce((SELECT r.ended FROM skill_releases r WHERE r.version_id = v.id ORDER BY r.active_from DESC LIMIT 1), '')
         NOT IN ('suspended', 'retired') LIMIT 1;                                          -- à corriger : même cahier permis
  IF v_same IS NOT NULL THEN
    RAISE EXCEPTION 'cette compétence existe déjà : %', v_same;
  END IF;
  UPDATE skill_versions SET state = 'withdrawn', closed_at = clock_timestamp() WHERE state = 'draft' AND name = v_name AND EXISTS (
    SELECT 1 FROM tasks t WHERE t.id = task_id AND t.state IN ('succeeded', 'failed', 'cancelled'));        -- laissée en plan
  IF EXISTS (SELECT 1 FROM skill_versions WHERE name = v_name AND state = 'draft' AND task_id <> c.task_id) THEN
    RAISE EXCEPTION 'une autre tâche écrit déjà une version de %', v_name;
  END IF;
  IF (SELECT count(*) FROM skill_versions WHERE created_at > clock_timestamp() - interval '24 hours')     -- « jour » dépend du fuseau
     >= owner_setting_int('skill_max_per_day', 5) THEN
    RAISE EXCEPTION 'quota journalier atteint : % compétence(s) en 24 heures', owner_setting_int('skill_max_per_day', 5);
  END IF;
  UPDATE skill_versions SET state = 'withdrawn', closed_at = clock_timestamp() WHERE state = 'draft' AND task_id = c.task_id;
  INSERT INTO skill_versions (name, number, task_id, cycle_id, goal_id, description, need, input_schema, output_schema, cases, untrusted)
  VALUES (v_name, (SELECT coalesce(max(number), 0) + 1 FROM skill_versions WHERE name = v_name), c.task_id, p_cycle,
          (SELECT goal_id FROM tasks WHERE id = c.task_id), p_spec->>'description', p_spec->>'need', p_spec->'input_schema',
          p_spec->'output_schema', p_spec->'cases', c.tainted OR p_untrusted) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

CREATE FUNCTION skill_build_open(p_cycle uuid, p_version uuid, p_code text, p_findings jsonb, p_untrusted boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  c     cycles%ROWTYPE := skill_cycle(p_cycle);
  v     skill_versions%ROWTYPE;
  v_id  uuid;
  v_old int;
BEGIN
  IF p_code IS NULL OR length(p_code) > 20000 OR jsonb_typeof(p_findings) IS DISTINCT FROM 'array' OR length(p_findings::text) > 20000
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_findings) x WHERE jsonb_typeof(x) <> 'string') THEN
    RAISE EXCEPTION 'code absent ou trop long, ou constats illisibles';
  END IF;
  SELECT * INTO v FROM skill_versions WHERE id = p_version FOR UPDATE;
  IF NOT FOUND OR v.state <> 'draft' OR v.task_id <> c.task_id THEN
    RAISE EXCEPTION 'version inconnue, déjà close, ou ouverte par une autre tâche';
  END IF;
  SELECT number INTO v_old FROM skill_builds
   WHERE version_id = p_version AND code_hash = skill_hash(p_code) AND status IN ('failed', 'refused') LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'code identique à l''essai %, déjà jugé : corrige-le d''abord', v_old;
  END IF;
  UPDATE skill_builds SET status = 'error', reason = 'essai interrompu', finished_at = clock_timestamp()
   WHERE version_id = p_version AND status = 'testing';
  INSERT INTO skill_builds (version_id, number, cycle_id, code, code_hash, findings, untrusted, status, reason, finished_at)
  VALUES (p_version, (SELECT coalesce(max(number), 0) + 1 FROM skill_builds WHERE version_id = p_version), p_cycle, p_code,
          skill_hash(p_code), p_findings, c.tainted OR p_untrusted, CASE WHEN p_findings = '[]' THEN 'testing' ELSE 'refused' END,
          CASE WHEN p_findings <> '[]' THEN 'refusé au contrôle statique' END, CASE WHEN p_findings <> '[]' THEN clock_timestamp() END)
  RETURNING id INTO v_id;
  PERFORM skill_exhausted(p_version);
  RETURN v_id;
END $$;

-- Trop d'essais jugés : la version est abandonnée. Sans cette borne, on recommence jusqu'à passer par hasard. Les pannes ont
-- leur propre borne, plus large : elles ne disent rien du code, mais ne donnent pas droit à des essais sans fin.
CREATE FUNCTION skill_exhausted(p_version uuid) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
  UPDATE skill_versions SET state = 'abandoned', closed_at = clock_timestamp()
   WHERE id = p_version AND state = 'draft' AND EXISTS (SELECT 1 FROM skill_builds WHERE version_id = p_version
     HAVING count(*) FILTER (WHERE status IN ('failed', 'refused')) >= owner_setting_int('skill_max_builds', 5)
         OR count(*) FILTER (WHERE status = 'error') >= 3 * owner_setting_int('skill_max_builds', 5));
  RETURN FOUND;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Isolement et exécutions
-- ---------------------------------------------------------------------------
CREATE FUNCTION isolation_record(p_runner text, p_image text, p_runtime text, p_attempts jsonb, p_gvisor boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  v_escaped text[];
  v_id      uuid;
BEGIN
  SELECT coalesce(array_agg(x ORDER BY x), '{}') INTO v_escaped FROM unnest(ARRAY['reseau', 'ecriture', 'fichiers_hote',
      'moteur_conteneurs', 'secrets', 'administrateur', 'montage', 'materiel', 'noyau', 'processus_hote', 'memoire',
      'processus']) x
   WHERE p_attempts->x->'blocked' IS DISTINCT FROM 'true'::jsonb;
  INSERT INTO isolation_checks (runner, image, runtime, attempts, escaped, level)
  VALUES (p_runner, p_image, p_runtime, coalesce((SELECT jsonb_object_agg(k, jsonb_build_object('blocked', x->'blocked' IS NOT DISTINCT FROM 'true'::jsonb,
            'detail', left(x->>'detail', 200))) FROM jsonb_each(CASE jsonb_typeof(p_attempts) WHEN 'object' THEN p_attempts ELSE '{}' END) a(k, x)
            WHERE length(k) <= 40), '{}'), v_escaped,
          CASE WHEN v_escaped <> '{}' THEN 'none' WHEN p_gvisor THEN 'gvisor' ELSE 'container' END) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Ce qui interdit de lancer un programme de plus. Une série dure des minutes : c'est relu avant chacun de ses conteneurs.
CREATE FUNCTION skill_halted(p_kind text) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF coalesce((SELECT mode FROM runtime_control WHERE id), 'paused') <> 'running'
     OR EXISTS (SELECT 1 FROM safety_trips WHERE cleared_at IS NULL) THEN
    RETURN 'Fred est en pause ou un disjoncteur est ouvert';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM permission_grants WHERE capability IN ('effect:sandbox_exec',
                   CASE p_kind WHEN 'test' THEN 'tool:build_skill' ELSE 'tool:use_skill' END)
                 AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())) THEN
    RETURN 'permission d''exécuter en sandbox retirée';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION skill_run_start(p_cycle uuid, p_build uuid, p_kind text, p_inputs jsonb, p_check uuid, p_execution uuid, p_untrusted boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  c      cycles%ROWTYPE := skill_cycle(p_cycle);
  b      skill_builds%ROWTYPE;
  v      skill_versions%ROWTYPE;
  v_need text := owner_setting_text('skill_isolation', 'gvisor');
  v_id   uuid;
  v_why  text;
BEGIN
  SELECT * INTO b FROM skill_builds WHERE id = p_build FOR UPDATE;
  SELECT * INTO v FROM skill_versions WHERE id = b.version_id;
  IF p_kind = 'test' AND (b.status IS DISTINCT FROM 'testing' OR b.cycle_id <> p_cycle) THEN
    RAISE EXCEPTION 'essai inconnu ou déjà jugé';
  ELSIF p_kind = 'use' AND NOT EXISTS (SELECT 1 FROM skills_active WHERE build_id = p_build) THEN
    RAISE EXCEPTION 'cette compétence n''est pas en service';
  END IF;
  v_why := skill_halted(p_kind);
  IF v_why IS NOT NULL THEN
    RAISE EXCEPTION '%', v_why;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM isolation_checks i WHERE i.id = p_check AND i.escaped = '{}'
                 AND isolation_rank(i.level) >= isolation_rank(v_need)
                 AND i.created_at > clock_timestamp() - make_interval(hours => owner_setting_int('skill_isolation_hours', 24))
                 AND NOT EXISTS (SELECT 1 FROM isolation_checks n WHERE n.escaped <> '{}' AND n.created_at > i.created_at
                   AND (n.runner, n.image, n.runtime) = (i.runner, i.image, i.runtime))) THEN
    RAISE EXCEPTION 'isolement non prouvé : il faut un contrôle récent de niveau %', v_need;
  END IF;
  SELECT skill_value_error(v.input_schema, x) INTO v_why FROM jsonb_array_elements(p_inputs) x
   WHERE skill_value_error(v.input_schema, x) IS NOT NULL LIMIT 1;
  IF v_why IS NOT NULL OR jsonb_array_length(p_inputs) < 1 OR (p_kind = 'use' AND jsonb_array_length(p_inputs) <> 1) THEN
    RAISE EXCEPTION 'entrée refusée par le schéma : %', coalesce(v_why, 'une entrée par utilisation');
  END IF;
  INSERT INTO skill_runs (build_id, kind, task_id, cycle_id, execution_id, check_id, inputs, untrusted)
  VALUES (p_build, p_kind, c.task_id, p_cycle, p_execution, p_check, p_inputs, c.tainted OR p_untrusted OR v.untrusted OR b.untrusted)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Lit ce que le programme a rendu : une ligne d'annonce, puis une ligne JSON par entrée. Tout est une donnée : une ligne
-- illisible, un champ de trop ou un silence valent un échec, jamais une erreur du noyau.
CREATE FUNCTION skill_outputs(p_stdout text, p_most int) RETURNS jsonb LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  v_out  jsonb := '[]';
  v_line text;
  v_x    jsonb;
BEGIN
  FOREACH v_line IN ARRAY (string_to_array(rtrim(coalesce(p_stdout, ''), E'\n'), E'\n'))[2:p_most + 2] LOOP   -- une de trop se voit
    BEGIN
      IF length(v_line) > 125000 THEN                          -- 10000 caractères, tous écrits \uXXXX\uXXXX
        RAISE string_data_right_truncation;
      END IF;
      v_x := v_line::jsonb;
      IF jsonb_typeof(v_x) IS DISTINCT FROM 'object' OR (SELECT count(*) FROM jsonb_object_keys(v_x)) <> 1
         OR NOT (v_x ? 'ok' OR jsonb_typeof(v_x->'error') IS NOT DISTINCT FROM 'string')
         OR jsonb_path_exists(v_x, '$.**{12}')                              -- un schéma a 5 niveaux au plus
         OR EXISTS (SELECT 1 FROM jsonb_path_query(v_x, '$.** ? (@.type() == "number")') n      -- 0e-16383 vaut 0 et s'écrit en 16 ko
                    WHERE abs(n::numeric) > 1e300 OR scale(n::numeric) > 400) THEN
        v_x := '{"error": "réponse illisible"}';
      END IF;
      IF length(v_x::text) > 10000 THEN                        -- après les nombres géants, que ce texte écrirait en entier
        v_x := '{"error": "réponse de plus de 10000 caractères"}';
      END IF;
    EXCEPTION
      WHEN string_data_right_truncation THEN
        v_x := '{"error": "réponse de plus de 10000 caractères"}';
      WHEN data_exception OR program_limit_exceeded THEN
        v_x := '{"error": "réponse illisible"}';
    END;
    v_out := v_out || jsonb_build_array(v_x);
  END LOOP;
  RETURN v_out;
END $$;

CREATE FUNCTION skill_run_finish(p_run uuid, p_exit bigint, p_timed_out boolean, p_duration int, p_stdout text, p_stderr text, p_down text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  r      skill_runs%ROWTYPE;
  v      skill_versions%ROWTYPE;
  v_out  jsonb;
  v_why  text;
  v_bad  int;
  v_n    int;
BEGIN
  PERFORM skill_fresh();
  SELECT * INTO r FROM skill_runs WHERE id = p_run FOR UPDATE;
  IF NOT FOUND OR r.finished_at IS NOT NULL THEN
    RAISE EXCEPTION 'exécution inconnue ou déjà terminée';
  END IF;
  SELECT x.* INTO v FROM skill_versions x JOIN skill_builds b ON b.version_id = x.id WHERE b.id = r.build_id;
  v_out := CASE WHEN p_down IS NULL THEN skill_outputs(p_stdout, jsonb_array_length(r.inputs)) ELSE '[]' END;
  v_n := jsonb_array_length(v_out);
  v_why := CASE WHEN p_down IS NOT NULL THEN left(p_down, 500)
                WHEN v_n > jsonb_array_length(r.inputs) THEN 'plus de réponses que d''entrées'
                WHEN v_n < jsonb_array_length(r.inputs) THEN CASE WHEN p_timed_out THEN 'délai dépassé' ELSE 'programme arrêté' END
                     || ' à l''entrée ' || v_n + 1
                WHEN r.kind = 'use' THEN coalesce('erreur : ' || left(v_out->0->>'error', 300),
                     'résultat hors du schéma, ' || skill_value_error(v.output_schema, v_out->0->'ok')) END;
  UPDATE skill_runs SET outputs = v_out, outcome = CASE WHEN p_down IS NOT NULL THEN 'error' WHEN v_why IS NOT NULL THEN 'failed' ELSE 'ok' END,
         reason = v_why, exit_code = p_exit, timed_out = p_timed_out, duration_ms = p_duration, stderr = left(p_stderr, 4000),
         finished_at = clock_timestamp()
   WHERE id = p_run RETURNING * INTO r;
  -- Usage surveillé : une compétence en service qui échoue trop souvent est suspendue sans attendre personne. Une réponse
  -- trop longue ne compte pas : l'entrée était trop grande, le calcul n'est pas faux.
  IF r.kind = 'use' AND r.outcome = 'failed' THEN
    SELECT count(*) INTO v_bad FROM (SELECT outcome FROM skill_runs WHERE build_id = r.build_id AND kind = 'use' AND outcome IN ('ok', 'failed')
      AND started_at >= (SELECT active_from FROM skills_active WHERE build_id = r.build_id)
      AND reason IS DISTINCT FROM 'erreur : réponse de plus de 10000 caractères'
      ORDER BY started_at DESC LIMIT 5) l WHERE outcome = 'failed';
    IF v_bad >= owner_setting_int('skill_max_failures', 3) THEN
      UPDATE skill_releases SET active_to = clock_timestamp(), ended = 'suspended', ended_by = 'database',
             reason = v_bad || ' échecs sur les 5 dernières utilisations ; dernier : ' || left(v_why, 300)
       WHERE version_id = v.id AND active_to IS NULL;
      RETURN jsonb_build_object('outcome', r.outcome, 'reason', r.reason, 'suspended', FOUND);
    END IF;
  END IF;
  RETURN jsonb_build_object('outcome', r.outcome, 'reason', r.reason, 'suspended', false,
                            'output', CASE WHEN r.kind = 'use' AND r.outcome = 'ok' THEN v_out->0->'ok' END);
END $$;

-- Verdict des essais. Deux exécutions, la seconde dans l'ordre inverse : chaque cas donne le résultat annoncé avant le
-- code, chaque entrée tirée au hasard une sortie conforme, et les deux exécutions la même réponse.
CREATE FUNCTION skill_build_finish(p_build uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  b       skill_builds%ROWTYPE;
  v       skill_versions%ROWTYPE;
  a       skill_runs%ROWTYPE;
  z       skill_runs%ROWTYPE;
  v_n     int;
  v_bad   jsonb;
  v_state text;
  v_why   text;
BEGIN
  PERFORM skill_fresh();
  SELECT * INTO b FROM skill_builds WHERE id = p_build FOR UPDATE;
  IF NOT FOUND OR b.status <> 'testing' THEN
    RAISE EXCEPTION 'essai inconnu ou déjà jugé';
  END IF;
  SELECT * INTO v FROM skill_versions WHERE id = b.version_id FOR UPDATE;
  SELECT * INTO a FROM skill_runs WHERE build_id = p_build AND kind = 'test' ORDER BY started_at LIMIT 1;
  SELECT * INTO z FROM skill_runs WHERE build_id = p_build AND kind = 'test' ORDER BY started_at DESC LIMIT 1;
  v_n := jsonb_array_length(a.inputs);
  IF v.state <> 'draft' THEN                                   -- abandonnée pendant l'essai : elle ne revient pas
    v_state := 'error';
    v_why := 'version close pendant l''essai';
  ELSIF a.outcome IS NULL OR z.outcome IS NULL OR 'error' IN (a.outcome, z.outcome)
     OR EXISTS (SELECT 1 FROM cycles WHERE id = b.cycle_id AND ended_at IS NOT NULL) THEN
    v_state := 'error';
    v_why := coalesce(CASE WHEN a.outcome = 'error' THEN a.reason END, CASE WHEN z.outcome = 'error' THEN z.reason END, 'essais interrompus');
  ELSIF a.id = z.id OR z.inputs <> (SELECT jsonb_agg(x ORDER BY n DESC) FROM jsonb_array_elements(a.inputs) WITH ORDINALITY q(x, n))
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(v.cases) k WHERE NOT EXISTS (
         SELECT 1 FROM jsonb_array_elements(a.inputs) i WHERE i = k->'input'))
     OR v_n < jsonb_array_length(v.cases) + owner_setting_int('skill_random_inputs', 12) THEN
    RAISE EXCEPTION 'essais incomplets : deux exécutions, la seconde en ordre inverse, avec tous les cas et des entrées tirées au hasard';
  ELSE
    SELECT jsonb_agg(jsonb_build_object('input', skill_excerpt(q.x), 'why', q.why) || q.more ORDER BY q.n) INTO v_bad FROM (
      SELECT i.n, i.x, CASE WHEN o1 IS NULL OR o2 IS NULL THEN coalesce(CASE WHEN o1 IS NULL THEN a.reason END, z.reason)
                            WHEN o1 ? 'error' THEN 'erreur : ' || coalesce(left(o1->>'error', 300), 'sans motif')
                            WHEN skill_value_error(v.output_schema, o1->'ok') IS NOT NULL THEN 'résultat hors du schéma, ' || skill_value_error(v.output_schema, o1->'ok')
                            WHEN o1 IS DISTINCT FROM o2 THEN 'réponse différente d''une exécution à l''autre'
                            WHEN k.expected IS NOT NULL AND k.expected <> o1->'ok' THEN 'résultat faux' END AS why,
             CASE WHEN k.expected IS NOT NULL THEN jsonb_build_object('expected', skill_excerpt(k.expected)) ELSE '{}' END
             || CASE WHEN o1 ? 'ok' THEN jsonb_build_object('obtained', skill_excerpt(o1->'ok')) ELSE '{}' END AS more
        FROM jsonb_array_elements(a.inputs) WITH ORDINALITY i(x, n)
        LEFT JOIN jsonb_array_elements(a.outputs) WITH ORDINALITY p(o1, n1) ON n1 = i.n
        LEFT JOIN jsonb_array_elements(z.outputs) WITH ORDINALITY s(o2, n2) ON n2 = v_n + 1 - i.n
        LEFT JOIN LATERAL (SELECT y->'expected' AS expected FROM jsonb_array_elements(v.cases) y WHERE y->'input' = i.x LIMIT 1) k ON true) q
     WHERE q.why IS NOT NULL;
    v_state := CASE WHEN v_bad IS NULL AND a.outcome = 'ok' AND z.outcome = 'ok' THEN 'passed' ELSE 'failed' END;
    v_why := CASE WHEN v_state = 'failed' THEN coalesce(jsonb_array_length(v_bad) || ' entrée(s) sur ' || v_n || ' en échec ; première : '
             || (v_bad->0->>'why'), a.reason, z.reason) END;
  END IF;
  UPDATE skill_builds SET status = v_state, reason = v_why, finished_at = clock_timestamp() WHERE id = p_build;
  IF v_state = 'passed' THEN
    UPDATE skill_versions SET state = 'submitted', build_id = p_build, closed_at = clock_timestamp() WHERE id = v.id;
  ELSE
    PERFORM skill_exhausted(v.id);
  END IF;
  RETURN jsonb_build_object('status', v_state, 'reason', v_why, 'inputs', v_n,
    'failures', coalesce((SELECT jsonb_agg(x) FROM (SELECT x FROM jsonb_array_elements(v_bad) x LIMIT 5) l), '[]'),
    'builds_left', greatest(0, owner_setting_int('skill_max_builds', 5)
      - (SELECT count(*) FROM skill_builds WHERE version_id = v.id AND status IN ('failed', 'refused'))));
END $$;

-- Fred peut toujours renoncer à une compétence, jamais en remettre une en service.
CREATE FUNCTION skill_retire(p_cycle uuid, p_name text, p_reason text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  c    cycles%ROWTYPE := skill_cycle(p_cycle);
  n    int;
  m    int;
BEGIN
  LOCK TABLE skill_releases IN ROW EXCLUSIVE MODE;             -- attend une mise en service en cours, puis la voit
  UPDATE skill_releases SET active_to = clock_timestamp(), ended = 'retired', ended_by = 'fred', reason = left(p_reason, 500)
   WHERE name = p_name AND active_to IS NULL;
  GET DIAGNOSTICS n = ROW_COUNT;
  UPDATE skill_versions SET state = 'withdrawn', closed_at = clock_timestamp() WHERE name = p_name AND (
      (state = 'draft' AND task_id = c.task_id)
      OR (state = 'submitted' AND NOT EXISTS (SELECT 1 FROM skill_releases r WHERE r.version_id = skill_versions.id)));
  GET DIAGNOSTICS m = ROW_COUNT;
  IF n + m = 0 THEN
    RAISE EXCEPTION 'aucune compétence de ce nom en service, en attente ou en cours d''écriture dans cette tâche';
  END IF;
  RETURN n;
END $$;

-- ---------------------------------------------------------------------------
-- 5. Mise en service : réservée à fred_admin (superviseur et propriétaire)
-- ---------------------------------------------------------------------------
-- Un verrou que Fred garderait ne doit pas figer le superviseur : l'attente est bornée, et le verrou consultatif de
-- skill_open (que tout rôle peut prendre) n'est pas utilisé ici.
CREATE FUNCTION skill_activate(p_version uuid, p_by text, p_accept_review boolean)
RETURNS uuid LANGUAGE plpgsql SET search_path = public, pg_temp SET lock_timeout = '5s' AS $$
DECLARE
  v    skill_versions%ROWTYPE;
  e    skill_evaluations%ROWTYPE;
  v_id uuid;
BEGIN
  LOCK TABLE skill_releases IN SHARE ROW EXCLUSIVE MODE;
  SELECT * INTO v FROM skill_versions WHERE id = p_version FOR UPDATE;
  IF NOT FOUND OR v.state <> 'submitted' THEN
    RAISE EXCEPTION 'version inconnue ou jamais soumise';
  END IF;
  SELECT * INTO e FROM skill_evaluations WHERE version_id = p_version ORDER BY created_at DESC LIMIT 1;
  IF NOT FOUND OR e.code_hash <> (SELECT code_hash FROM skill_builds WHERE id = v.build_id) OR e.spec_hash <> skill_spec_hash(v) THEN
    RAISE EXCEPTION 'aucune évaluation du superviseur pour ce code et ce cahier des charges';
  END IF;
  IF e.verdict = 'rejected' OR (e.verdict = 'needs_review' AND NOT (p_accept_review AND p_by = 'owner')) THEN
    RAISE EXCEPTION 'verdict % : mise en service refusée', e.verdict;
  END IF;
  IF EXISTS (SELECT 1 FROM skill_releases WHERE version_id = p_version AND active_to IS NULL) THEN
    RAISE EXCEPTION 'cette version est déjà en service';
  END IF;
  IF p_by <> 'owner' AND EXISTS (SELECT 1 FROM skill_releases WHERE version_id = p_version
       OR (name = v.name AND ended IN ('suspended', 'retired'))) THEN
    RAISE EXCEPTION 'compétence déjà suspendue ou retirée : seul le propriétaire la remet en service';
  END IF;
  UPDATE skill_releases SET active_to = clock_timestamp(), ended = 'replaced', ended_by = p_by, reason = 'remplacée par la version ' || v.number
   WHERE name = v.name AND active_to IS NULL;
  INSERT INTO skill_releases (name, version_id, evaluation_id, decided_by) VALUES (v.name, p_version, e.id, p_by) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Par nom : ce qui est en service. Par version : elle seule, et rien si elle n'y est plus (une autre a pu la remplacer).
CREATE FUNCTION skill_end(p_name text, p_how text, p_reason text, p_by text DEFAULT 'owner', p_version uuid DEFAULT NULL)
RETURNS uuid LANGUAGE plpgsql SET search_path = public, pg_temp SET lock_timeout = '5s' AS $$
DECLARE
  v_id uuid;
BEGIN
  LOCK TABLE skill_releases IN ROW EXCLUSIVE MODE;
  UPDATE skill_releases SET active_to = clock_timestamp(), ended = p_how, ended_by = p_by, reason = left(p_reason, 500)
   WHERE name = p_name AND version_id = coalesce(p_version, version_id) AND active_to IS NULL RETURNING version_id INTO v_id;
  IF v_id IS NULL AND p_version IS NULL THEN
    RAISE EXCEPTION 'aucune compétence en service de ce nom';
  END IF;
  RETURN v_id;
END $$;

-- ---------------------------------------------------------------------------
-- 6. Privilèges : Fred lit, et n'écrit que par les fonctions
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION skill_open(uuid, jsonb, boolean), skill_build_open(uuid, uuid, text, jsonb, boolean), skill_exhausted(uuid),
  isolation_record(text, text, text, jsonb, boolean), skill_run_start(uuid, uuid, text, jsonb, uuid, uuid, boolean),
  skill_run_finish(uuid, bigint, boolean, int, text, text, text), skill_build_finish(uuid), skill_retire(uuid, text, text),
  skill_activate(uuid, text, boolean), skill_end(text, text, text, text, uuid), skill_halted(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION skill_open(uuid, jsonb, boolean), skill_build_open(uuid, uuid, text, jsonb, boolean),
  isolation_record(text, text, text, jsonb, boolean), skill_run_start(uuid, uuid, text, jsonb, uuid, uuid, boolean),
  skill_run_finish(uuid, bigint, boolean, int, text, text, text), skill_build_finish(uuid), skill_retire(uuid, text, text), skill_halted(text) TO fred_worker;
GRANT SELECT ON skill_versions, skill_builds, skill_runs, isolation_checks, skill_evaluations, skill_releases, skills_active TO fred_worker;

DO $$                      -- base déjà confiée au superviseur : ses tables sont cherchées d'abord dans son schéma
DECLARE
  f regprocedure;
BEGIN
  IF to_regnamespace('supervisor') IS NOT NULL THEN
    FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.prosecdef AND (p.proname LIKE 'skill\_%' OR p.proname = 'isolation_record') LOOP
      EXECUTE format('ALTER FUNCTION %s SET search_path = supervisor, public, pg_temp', f);
    END LOOP;
  END IF;
END $$;

UPDATE fred_meta SET value = '8' WHERE key = 'schema_version';
