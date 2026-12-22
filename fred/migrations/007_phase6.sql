-- Fred — schéma de la phase 6 (spécification V2.5.1, §4.2, §8.3, §8.5) : raisonnement causal.
-- Une cause n'est établie que par une expérience contrôlée : des causes concurrentes, un témoin inchangé, des
-- variantes qui changent un seul endroit, des prédictions figées avant la première exécution, des répétitions.
-- Le worker inscrit ce que le programme a affiché ; la mesure et le verdict sont calculés ici.
-- Exécuté par fred_admin.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Problèmes, causes concurrentes, expériences
-- ---------------------------------------------------------------------------
CREATE TABLE causal_problems (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id       uuid NOT NULL REFERENCES tasks(id),
  root_task_id  uuid NOT NULL REFERENCES tasks(id),
  cycle_id      uuid NOT NULL REFERENCES cycles(id),
  goal_id       uuid REFERENCES goals(id),
  statement     text NOT NULL CHECK (length(btrim(statement)) >= 10),
  untrusted     boolean NOT NULL DEFAULT false,         -- écrit après une lecture externe
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'established', 'replaced')),
  cause_id      uuid REFERENCES memory_records(id),     -- replaced : rouvert par la même tâche avec d'autres causes
  created_at    timestamptz NOT NULL DEFAULT now(),
  closed_at     timestamptz,
  CHECK ((status = 'established') = (cause_id IS NOT NULL)),
  CHECK ((status = 'open') = (closed_at IS NULL))
);
CREATE INDEX causal_problems_task ON causal_problems (task_id, created_at);

CREATE TABLE causal_hypotheses (               -- une cause proposée est un souvenir de nature « hypothèse »
  memory_id   uuid PRIMARY KEY REFERENCES memory_records(id),
  problem_id  uuid NOT NULL REFERENCES causal_problems(id),
  label       text NOT NULL CHECK (label ~ '^H[1-9]$'),
  cause       text NOT NULL,
  UNIQUE (problem_id, label)
);

CREATE TABLE causal_experiments (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  problem_id    uuid NOT NULL REFERENCES causal_problems(id),
  task_id       uuid NOT NULL REFERENCES tasks(id),
  cycle_id      uuid NOT NULL REFERENCES cycles(id),
  execution_id  uuid REFERENCES tool_executions(id),
  argv          jsonb NOT NULL,                -- la mesure : même commande pour le témoin et les variantes
  cwd           text NOT NULL,
  measure       text NOT NULL,                 -- commande sous une forme unique : dit si deux mesures sont la même
  instrument    jsonb NOT NULL,                -- fichiers de la mesure, tels qu'ils étaient ; aucune variante ne les modifie
  done_text     text NOT NULL CHECK (length(btrim(done_text)) >= 3),      -- affiché quand la mesure va au bout
  symptom_text  text NOT NULL CHECK (length(btrim(symptom_text)) >= 3),   -- affiché tant que le symptôme est là
  replays       smallint NOT NULL CHECK (replays BETWEEN 2 AND 5),
  timeout_s     int NOT NULL CHECK (timeout_s > 0),
  runner        text NOT NULL,
  image         text NOT NULL,
  untrusted     boolean NOT NULL,
  -- conclusive : une cause établie ; undecided : tout est mesuré, rien n'est départagé ; inconclusive : mesure inutilisable
  status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'conclusive', 'undecided', 'inconclusive', 'aborted')),
  reason        text,
  created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  finished_at   timestamptz,
  CHECK ((status = 'running') = (finished_at IS NULL)),
  CHECK (jsonb_typeof(instrument) = 'array' AND jsonb_array_length(instrument) > 0)
);
CREATE INDEX causal_experiments_problem ON causal_experiments (problem_id, created_at);
CREATE INDEX causal_experiments_measure ON causal_experiments (measure);

CREATE TABLE causal_arms (                     -- bras 0 : témoin, rien n'est changé
  experiment_id uuid NOT NULL REFERENCES causal_experiments(id),
  arm           smallint NOT NULL CHECK (arm BETWEEN 0 AND 4),
  factor        text NOT NULL,
  path          text,
  old_text      text,
  new_text      text,
  state_hash    text NOT NULL,                 -- état complet des fichiers de ce bras
  inputs        jsonb NOT NULL,                -- ce que fait chaque fichier (fred/tools/measure.py)
  depends       text[] NOT NULL,               -- fichiers dont dépend la mesure
  link          text CHECK (link IN ('direct', 'indirect', 'unseen')),   -- lien du fichier changé avec la mesure
  seen          text,                          -- résultat déjà vu avant que le problème n'apparaisse (régression)
  PRIMARY KEY (experiment_id, arm),
  CHECK ((arm = 0) = (path IS NULL)),
  CHECK (arm = 0 OR (old_text IS NOT NULL AND new_text IS NOT NULL AND old_text <> new_text AND old_text <> ''))
);

CREATE TABLE causal_predictions (
  experiment_id uuid NOT NULL,
  arm           smallint NOT NULL CHECK (arm > 0),
  memory_id     uuid NOT NULL REFERENCES causal_hypotheses(memory_id),
  predicted     text NOT NULL CHECK (predicted IN ('gone', 'persists')),
  created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (experiment_id, arm, memory_id),
  FOREIGN KEY (experiment_id, arm) REFERENCES causal_arms(experiment_id, arm)
);

CREATE TABLE causal_runs (                     -- inscrite avant de lancer le programme, complétée une fois
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  experiment_id uuid NOT NULL,
  arm           smallint NOT NULL,
  replay        smallint NOT NULL CHECK (replay >= 1),
  exit_code     bigint,                        -- un code de Windows dépasse 32 bits signés
  timed_out     boolean NOT NULL DEFAULT false,
  duration_ms   int,
  stdout        text NOT NULL DEFAULT '',
  stderr        text NOT NULL DEFAULT '',
  outcome       text CHECK (outcome IN ('persists', 'gone', 'invalid')),   -- calculé par la base
  shown         boolean NOT NULL DEFAULT false,                            -- montrée au LLM pour qu'il répare sa mesure
  started_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  finished_at   timestamptz,
  UNIQUE (experiment_id, arm, replay),
  FOREIGN KEY (experiment_id, arm) REFERENCES causal_arms(experiment_id, arm),
  CHECK ((outcome IS NULL) = (finished_at IS NULL))
);
CREATE INDEX causal_runs_day ON causal_runs (started_at);

CREATE TABLE causal_findings (                 -- verdict d'une expérience sur chaque cause
  experiment_id uuid NOT NULL REFERENCES causal_experiments(id),
  memory_id     uuid NOT NULL REFERENCES causal_hypotheses(memory_id),
  verdict       text NOT NULL CHECK (verdict IN ('supported', 'refuted')),
  reason        text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (experiment_id, memory_id)
);

-- Empreinte de ce que font les fichiers dont dépend une exécution : retrouve vite les états identiques.
CREATE FUNCTION causal_state_key(p_inputs jsonb, p_depends text[]) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT md5(coalesce(string_agg(p || '=' || coalesce(p_inputs->>p, ''), E'\n' ORDER BY p COLLATE "C"), ''))
    FROM unnest(p_depends) p $$;

-- Les essais libres de la phase 3 portent la même description : un résultat déjà vu ne se prédit plus.
ALTER TABLE sandbox_runs ADD COLUMN measure text, ADD COLUMN inputs jsonb, ADD COLUMN depends text[], ADD COLUMN timeout_s int,
  ADD COLUMN state_key text GENERATED ALWAYS AS (CASE WHEN inputs IS NOT NULL THEN public.causal_state_key(inputs, depends) END) STORED;
CREATE INDEX sandbox_runs_measure ON sandbox_runs (measure) WHERE measure IS NOT NULL;
ALTER TABLE causal_arms ADD COLUMN state_key text GENERATED ALWAYS AS (public.causal_state_key(inputs, depends)) STORED;

-- Un plan, une prédiction ou un verdict inscrit ne se corrige pas, même par une fonction du noyau.
CREATE FUNCTION causal_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% : un plan, une prédiction ou un verdict inscrit ne se modifie pas', TG_TABLE_NAME;
END $$;
CREATE TRIGGER causal_arms_frozen BEFORE UPDATE OR DELETE ON causal_arms
  FOR EACH ROW EXECUTE FUNCTION causal_frozen();
CREATE TRIGGER causal_predictions_frozen BEFORE UPDATE OR DELETE ON causal_predictions
  FOR EACH ROW EXECUTE FUNCTION causal_frozen();
CREATE TRIGGER causal_findings_frozen BEFORE UPDATE OR DELETE ON causal_findings
  FOR EACH ROW EXECUTE FUNCTION causal_frozen();

-- Ce qui a été observé pour chaque bras : un résultat ne vaut que s'il est le même à chaque répétition.
CREATE VIEW causal_observations AS
SELECT a.experiment_id, a.arm, e.replays, count(r.outcome)::int AS done,
       CASE WHEN bool_or(r.outcome = 'invalid') THEN 'invalid'
            WHEN count(DISTINCT r.outcome) > 1 THEN 'unstable'
            WHEN count(r.outcome) < e.replays THEN 'missing'
            ELSE min(r.outcome) END AS observed
  FROM causal_arms a
  JOIN causal_experiments e ON e.id = a.experiment_id
  LEFT JOIN causal_runs r ON r.experiment_id = a.experiment_id AND r.arm = a.arm
 GROUP BY a.experiment_id, a.arm, e.replays;

-- Ce que le programme a affiché, sans les lignes de code qu'une trace Python recopie : le test y cite son propre message
-- d'échec, même quand le programme s'est arrêté pour une tout autre raison.
CREATE FUNCTION causal_said(p_text text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT regexp_replace(p_text, '(^|\n)([ |]*)File "[^\n]*", line [0-9]+[^\n]*(\n[ |]*    [^\n]*)*', '\1\2File', 'g') $$;

-- Exceptions qui ont arrêté un test ou le programme : la ligne qui suit la trace, ou celles que pytest marque d'un E.
CREATE FUNCTION causal_errors(p_text text) RETURNS text[] LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(array_agg(DISTINCT x), '{}') FROM (
    SELECT m[1] AS x FROM regexp_matches(public.causal_said(p_text),
           '(?:^|\n)[ |]*File(?:\n[ |]*\[[^\n]*)?\n[ |]*(?!File(?:\n|$))([A-Za-z_][A-Za-z0-9_.]*)(?=:|\s|$)', 'g') m
    UNION ALL
    SELECT m[1] FROM regexp_matches(p_text,
           '(?:^|\n)E +([A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt|Operation|Iteration))(?=:|\s|$)', 'g') m) q $$;

-- Lecture d'une exécution. persists : le symptôme est affiché et le programme échoue ; gone : il ne l'est plus et le
-- programme se termine bien ; dans tout autre cas le résultat ne dit rien du symptôme.
CREATE FUNCTION causal_read(p_done text, p_symptom text, p_exit bigint, p_timed_out boolean, p_text text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN p_timed_out OR p_exit IS NULL OR position(p_done IN t) = 0 THEN 'invalid'
              WHEN position(p_symptom IN t) > 0 AND p_exit <> 0 THEN 'persists'
              WHEN position(p_symptom IN t) = 0 AND p_exit = 0 THEN 'gone'
              ELSE 'invalid' END
    FROM (SELECT public.causal_said(p_text) AS t) q $$;

-- Même état : les fichiers dont l'une ou l'autre mesure dépend font la même chose. Un fichier sans rapport n'y change rien.
CREATE FUNCTION causal_same_state(a jsonb, a_depends text[], b jsonb, b_depends text[])
RETURNS boolean LANGUAGE sql IMMUTABLE COST 10000 AS $$
  SELECT NOT EXISTS (SELECT 1 FROM unnest(a_depends || b_depends) p WHERE a->>p IS DISTINCT FROM b->>p) $$;

-- Exécutions passées de la même mesure, dans la même image et sur le même état, toutes tâches confondues, de la plus
-- ancienne à la plus récente. shown : le LLM en a vu la sortie.
CREATE FUNCTION causal_history(p_measure text, p_image text, p_inputs jsonb, p_depends text[], p_except uuid)
RETURNS TABLE (ref text, at timestamptz, argv jsonb, timeout_s int, shown boolean, exit_code bigint, timed_out boolean, output text)
LANGUAGE sql STABLE AS $$
  SELECT * FROM (
    SELECT 'sandbox_run:' || r.id AS ref, r.created_at AS at, r.argv, r.timeout_s, true, r.exit_code::bigint, r.timed_out,
           r.stdout || E'\n' || r.stderr
      FROM sandbox_runs r
     WHERE r.measure = p_measure AND r.image = p_image AND r.status IN ('passed', 'failed', 'timeout')
       AND r.state_key = causal_state_key(p_inputs, r.depends)
       AND causal_same_state(r.inputs, r.depends, p_inputs, p_depends)
    UNION ALL
    SELECT 'experiment:' || e.id, r.started_at, e.argv, e.timeout_s, e.status IN ('conclusive', 'undecided') OR r.shown,
           r.exit_code, r.timed_out, r.stdout || E'\n' || r.stderr
      FROM causal_experiments e JOIN causal_arms a ON a.experiment_id = e.id
      JOIN causal_runs r ON r.experiment_id = a.experiment_id AND r.arm = a.arm
     WHERE e.measure = p_measure AND e.image = p_image AND e.id <> p_except AND r.finished_at IS NOT NULL
       AND a.state_key = causal_state_key(p_inputs, a.depends)
       AND causal_same_state(a.inputs, a.depends, p_inputs, p_depends)) h
   ORDER BY h.at, h.ref $$;

-- ---------------------------------------------------------------------------
-- 2. Ouvrir un problème : jamais une seule explication
-- ---------------------------------------------------------------------------
CREATE FUNCTION causal_plain(p_text text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT lower(regexp_replace(btrim(p_text), '\s+', ' ', 'g')) $$;

CREATE FUNCTION causal_open(p_task uuid, p_cycle uuid, p_statement text, p_causes text[], p_untrusted boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  t       tasks%ROWTYPE;
  v_taint boolean;
  v_id    uuid := gen_random_uuid();
  v_mem   uuid;
  v_n     int := coalesce(array_length(p_causes, 1), 0);
  v_old   record;
BEGIN
  SELECT * INTO t FROM tasks WHERE id = p_task FOR NO KEY UPDATE;
  SELECT c.tainted INTO v_taint FROM cycles c WHERE c.id = p_cycle AND c.task_id = p_task AND c.ended_at IS NULL;
  IF t.id IS NULL OR v_taint IS NULL OR t.state <> 'running' OR t.kind <> 'step' THEN
    RAISE EXCEPTION 'seule une tâche d''exécution en cours cherche une cause';
  END IF;
  IF v_n < 2 OR v_n > 4 THEN
    RAISE EXCEPTION 'de 2 à 4 causes concurrentes : une explication seule ne se départage de rien';
  END IF;
  IF (SELECT count(DISTINCT causal_plain(x)) FROM unnest(p_causes) x) < v_n THEN
    RAISE EXCEPTION 'causes identiques : proposez des explications différentes';
  END IF;
  -- même problème : il se rouvre avec d'autres causes après une expérience qui n'a rien départagé, pas avant
  SELECT p.id, EXISTS (SELECT 1 FROM causal_experiments e WHERE e.problem_id = p.id AND e.status = 'undecided') AS tried
    INTO v_old FROM causal_problems p
   WHERE p.task_id = p_task AND p.status = 'open' AND causal_plain(p.statement) = causal_plain(p_statement);
  IF v_old.id IS NOT NULL AND NOT v_old.tried THEN
    RAISE EXCEPTION 'ce problème est déjà ouvert pour cette tâche (problem_id %) : départagez ses causes par une expérience', v_old.id;
  END IF;
  UPDATE causal_problems SET status = 'replaced', closed_at = clock_timestamp() WHERE id = v_old.id;
  v_taint := v_taint OR coalesce(p_untrusted, false);
  INSERT INTO causal_problems (id, task_id, root_task_id, cycle_id, goal_id, statement, untrusted)
  VALUES (v_id, p_task, coalesce(t.root_id, t.id), p_cycle, t.goal_id, btrim(p_statement), v_taint);
  FOR i IN 1 .. v_n LOOP
    INSERT INTO memory_records (kind, status, content, provenance, author_task_id, author_root_task_id, author_depth,
                                source_refs, goal_id)
    VALUES ('hypothesis', 'candidate',
            'Cause possible de « ' || left(btrim(p_statement), 300) || ' » : ' || btrim(p_causes[i]),
            CASE WHEN v_taint THEN 'external' ELSE 'fred' END, p_task, coalesce(t.root_id, t.id), t.depth,
            ARRAY['task:' || p_task], t.goal_id)
    RETURNING id INTO v_mem;
    INSERT INTO causal_hypotheses (memory_id, problem_id, label, cause) VALUES (v_mem, v_id, 'H' || i, btrim(p_causes[i]));
  END LOOP;
  RETURN v_id;
END $$;

-- ---------------------------------------------------------------------------
-- 3. Plan d'une expérience : prédictions de chaque cause pour chaque variante, avant toute exécution
-- ---------------------------------------------------------------------------
CREATE FUNCTION causal_design(p_problem uuid, p_cycle uuid, p_spec jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  pb       causal_problems%ROWTYPE;
  v_id     uuid := gen_random_uuid();
  v_taint  boolean;
  v_arm    int := 0;
  v        jsonb;
  h        record;
  r        record;
  v_dep    text[];
  v_said   text;
  v_done   text := p_spec->>'done_text';
  v_sympt  text := p_spec->>'symptom_text';
  v_name   text;
  v_since  timestamptz;             -- première exécution connue de la mesure sur le témoin
  v_seen   text;
  v_known  text;
  v_slow   text[];
  v_new    int := 0;                -- variantes dont le résultat n'a jamais été vu
BEGIN
  SELECT * INTO pb FROM causal_problems WHERE id = p_problem FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'problème inconnu';
  END IF;
  SELECT c.tainted INTO v_taint FROM cycles c JOIN tasks t ON t.id = c.task_id
   WHERE c.id = p_cycle AND c.task_id = pb.task_id AND c.ended_at IS NULL AND t.state = 'running';
  IF v_taint IS NULL THEN
    RAISE EXCEPTION 'ce problème appartient à une autre tâche, ou son cycle est clos';
  END IF;
  IF pb.status <> 'open' THEN
    RAISE EXCEPTION 'problème déjà clos : ouvrez-en un autre pour d''autres causes';
  END IF;
  IF EXISTS (SELECT 1 FROM causal_experiments WHERE problem_id = p_problem AND status = 'running') THEN
    RAISE EXCEPTION 'une expérience est déjà en cours sur ce problème';
  END IF;
  IF jsonb_array_length(p_spec->'variants') NOT BETWEEN 1 AND 4 THEN
    RAISE EXCEPTION 'de 1 à 4 variantes';
  END IF;
  IF position(v_done IN v_sympt) > 0 OR position(v_sympt IN v_done) > 0 THEN
    RAISE EXCEPTION 'done_text et symptom_text se recouvrent : la mesure doit aller au bout avec ou sans le symptôme';
  END IF;

  INSERT INTO causal_experiments (id, problem_id, task_id, cycle_id, execution_id, argv, cwd, measure, instrument, done_text,
                                  symptom_text, replays, timeout_s, runner, image, untrusted)
  VALUES (v_id, p_problem, pb.task_id, p_cycle, (p_spec->>'execution_id')::uuid, p_spec->'argv', p_spec->>'cwd',
          p_spec->>'measure', p_spec->'instrument', v_done, v_sympt, (p_spec->>'replays')::int, (p_spec->>'timeout_s')::int,
          p_spec->>'runner', p_spec->>'image', v_taint OR pb.untrusted OR coalesce((p_spec->>'untrusted')::boolean, false));

  FOR v IN SELECT q.x FROM (SELECT 0 AS n, p_spec->'control' AS x UNION ALL
                            SELECT z.n, z.x FROM jsonb_array_elements(p_spec->'variants') WITH ORDINALITY AS z(x, n)) q
            ORDER BY q.n LOOP
    v_name := CASE v_arm WHEN 0 THEN 'témoin' ELSE 'variante ' || v_arm END;
    IF v_arm > 0 AND EXISTS (SELECT 1 FROM jsonb_array_elements(p_spec->'instrument') i WHERE i->>'path' = v->>'path') THEN
      RAISE EXCEPTION '% : % fait partie de la mesure ; changer l''instrument ne dit rien de la cause', v_name, v->>'path';
    END IF;
    SELECT array_agg(x) INTO v_dep FROM jsonb_array_elements_text(v->'depends') x;
    IF EXISTS (SELECT 1 FROM causal_arms a WHERE a.experiment_id = v_id
               AND causal_same_state(a.inputs, a.depends, v->'inputs', v_dep)) THEN
      RAISE EXCEPTION '% : identique au témoin ou à une autre variante', v_name;
    END IF;
    -- Témoin : ce qui a déjà été vu sur ces fichiers doit être le symptôme. Variante : une prédiction faite après avoir
    -- vu le résultat ne prédit rien. Un état vu avant que le témoin n'existe est celui d'avant une panne : le remettre est
    -- la correction naturelle, admise et signalée, si une autre variante au moins reste à découvrir.
    v_seen := NULL;
    v_slow := '{}';
    FOR r IN SELECT x.*, causal_read(v_done, v_sympt, x.exit_code, x.timed_out, x.output) AS outcome
               FROM causal_history(p_spec->>'measure', p_spec->>'image', v->'inputs', v_dep, v_id) x LOOP
      IF r.timed_out AND coalesce(r.timeout_s, 0) >= (p_spec->>'timeout_s')::int AND r.ref <> ALL (v_slow) THEN
        v_slow := v_slow || r.ref;
      END IF;
      IF v_arm = 0 THEN
        v_since := coalesce(v_since, r.at);
        IF r.outcome = 'gone' THEN
          RAISE EXCEPTION 'témoin : le symptôme ne se reproduit pas à chaque fois, il était absent de % sur les mêmes fichiers', r.ref;
        ELSIF r.outcome = 'invalid' AND NOT r.timed_out AND r.argv = p_spec->'argv' THEN      -- -v change l'affichage
          RAISE EXCEPTION 'témoin : la mesure est inutilisable d''après % ; elle affiche done_text dans tous les cas, et symptom_text avec un code de sortie non nul tant que le symptôme est là (le code cité par une trace ne compte pas)', r.ref;
        END IF;
      ELSIF r.shown AND (NOT r.timed_out OR position(v_done IN r.output) > 0) THEN  -- délai dépassé avant la fin : rien vu
        IF r.at >= v_since THEN
          RAISE EXCEPTION '% : résultat déjà observé (%), une prédiction faite après coup ne prouve rien ; il faut une correction dont le résultat n''est pas connu', v_name, r.ref
            USING DETAIL = r.ref;
        END IF;
        v_seen := r.ref;
      END IF;
    END LOOP;
    IF cardinality(v_slow) >= 3 THEN
      RAISE EXCEPTION '% : délai dépassé trois fois sur ces fichiers avec % s ou plus ; réduisez la mesure ou accordez plus de temps', v_name, p_spec->>'timeout_s';
    END IF;
    IF v_arm > 0 AND v_seen IS NULL THEN
      v_new := v_new + 1;
    END IF;
    v_known := coalesce(v_seen, v_known);
    INSERT INTO causal_arms (experiment_id, arm, factor, path, old_text, new_text, state_hash, inputs, depends, link, seen)
    VALUES (v_id, v_arm, coalesce(v->>'factor', 'témoin : rien n''est changé'), v->>'path', v->>'old', v->>'new',
            v->>'state_hash', v->'inputs', v_dep, v->>'link', v_seen);
    IF v_arm = 0 THEN             -- écartée par cette mesure sur ces fichiers : la redire ne la rend pas possible
      SELECT f.experiment_id, h2.cause INTO r
        FROM causal_findings f JOIN causal_experiments x ON x.id = f.experiment_id
        JOIN causal_arms a ON a.experiment_id = x.id AND a.arm = 0
        JOIN causal_hypotheses h2 ON h2.memory_id = f.memory_id
       WHERE f.verdict = 'refuted' AND x.measure = p_spec->>'measure' AND x.image = p_spec->>'image'
         AND causal_plain(h2.cause) IN (SELECT causal_plain(cause) FROM causal_hypotheses WHERE problem_id = p_problem)
         AND causal_same_state(a.inputs, a.depends, v->'inputs', v_dep) LIMIT 1;
      IF FOUND THEN
        RAISE EXCEPTION 'cause déjà écartée par experiment:% avec cette mesure sur ces fichiers : « % »', r.experiment_id, left(r.cause, 200)
          USING DETAIL = 'experiment:' || r.experiment_id;
      END IF;
    END IF;
    IF v_arm > 0 THEN
      IF EXISTS (SELECT 1 FROM jsonb_object_keys(v->'predictions') k
                 WHERE k NOT IN (SELECT label FROM causal_hypotheses WHERE problem_id = p_problem)) THEN
        RAISE EXCEPTION '% : prédiction pour une cause inconnue de ce problème', v_name;
      END IF;
      FOR h IN SELECT memory_id, label FROM causal_hypotheses WHERE problem_id = p_problem ORDER BY label LOOP
        v_said := v->'predictions'->>h.label;
        IF v_said IS NULL THEN
          RAISE EXCEPTION '% : prédiction manquante pour %', v_name, h.label;
        END IF;
        INSERT INTO causal_predictions (experiment_id, arm, memory_id, predicted) VALUES (v_id, v_arm, h.memory_id, v_said);
      END LOOP;
    END IF;
    v_arm := v_arm + 1;
  END LOOP;

  IF v_new = 0 THEN
    RAISE EXCEPTION 'toutes les variantes ont un résultat déjà connu (%) : il en faut une au moins à découvrir', v_known
      USING DETAIL = v_known;
  END IF;

  -- chaque cause se met seule en danger : une variante ne corrige qu'elle, les autres causes annoncent que rien ne change
  SELECT x.label INTO v_said FROM causal_hypotheses x
   WHERE x.problem_id = p_problem AND NOT EXISTS (
     SELECT 1 FROM causal_predictions p WHERE p.experiment_id = v_id AND p.memory_id = x.memory_id AND p.predicted = 'gone'
        AND NOT EXISTS (SELECT 1 FROM causal_predictions q WHERE q.experiment_id = v_id AND q.arm = p.arm
                        AND q.memory_id <> p.memory_id AND q.predicted = 'gone'))
   ORDER BY x.label LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'aucune variante ne met à l''épreuve % seule : il faut une variante où % annonce gone et toutes les autres causes persists',
      v_said, v_said;
  END IF;
  RETURN v_id;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Exécutions : inscrites avant, mesurées par la base
-- ---------------------------------------------------------------------------
CREATE FUNCTION causal_run_start(p_experiment uuid, p_arm int, p_replay int)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  e    causal_experiments%ROWTYPE;
  v_id uuid;
BEGIN
  SELECT * INTO e FROM causal_experiments WHERE id = p_experiment FOR UPDATE;
  IF NOT FOUND OR e.status <> 'running' THEN
    RAISE EXCEPTION 'expérience inconnue ou terminée';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM cycles c JOIN tasks t ON t.id = c.task_id
                 WHERE c.id = e.cycle_id AND c.ended_at IS NULL AND t.state = 'running') THEN
    RAISE EXCEPTION 'cycle clos : l''expérience s''arrête';
  END IF;
  IF coalesce((SELECT mode FROM runtime_control WHERE id), 'paused') <> 'running'
     OR EXISTS (SELECT 1 FROM safety_trips WHERE cleared_at IS NULL) THEN
    RAISE EXCEPTION 'Fred est en pause ou un disjoncteur est ouvert : l''expérience s''arrête';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM permission_grants WHERE capability IN ('effect:sandbox_exec', 'tool:run_experiment')
                 AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())) THEN
    RAISE EXCEPTION 'permission d''exécuter en sandbox retirée : l''expérience s''arrête';
  END IF;
  IF p_replay NOT BETWEEN 1 AND e.replays THEN
    RAISE EXCEPTION 'répétition hors du plan';
  END IF;
  INSERT INTO causal_runs (experiment_id, arm, replay) VALUES (p_experiment, p_arm, p_replay) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

CREATE FUNCTION causal_run_finish(p_run uuid, p_exit bigint, p_timed_out boolean, p_duration int, p_stdout text, p_stderr text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  e      causal_experiments%ROWTYPE;
  v_arm  int;
  v_out  text;
BEGIN
  SELECT x.* INTO e FROM causal_experiments x JOIN causal_runs r ON r.experiment_id = x.id WHERE r.id = p_run FOR UPDATE OF x;
  SELECT arm INTO v_arm FROM causal_runs WHERE id = p_run;
  IF NOT FOUND OR e.status <> 'running' THEN
    RAISE EXCEPTION 'exécution inconnue ou expérience terminée';
  END IF;
  v_out := causal_read(e.done_text, e.symptom_text, p_exit, p_timed_out,
                       coalesce(p_stdout, '') || E'\n' || coalesce(p_stderr, ''));
  -- une variante arrêtée par une exception que le témoin n'a jamais levée est cassée, même si le symptôme s'affiche aussi
  IF v_out = 'persists' AND v_arm > 0 AND NOT causal_errors(coalesce(p_stdout, '') || E'\n' || coalesce(p_stderr, '')) <@ ARRAY(
       SELECT x FROM causal_runs r CROSS JOIN LATERAL unnest(causal_errors(r.stdout || E'\n' || r.stderr)) x
        WHERE r.experiment_id = e.id AND r.arm = 0 AND r.finished_at IS NOT NULL) THEN
    v_out := 'invalid';
  END IF;
  UPDATE causal_runs SET exit_code = p_exit, timed_out = p_timed_out, duration_ms = p_duration,
         stdout = coalesce(p_stdout, ''), stderr = coalesce(p_stderr, ''),      -- relue par causal_history : entière
         outcome = v_out, finished_at = clock_timestamp()
   WHERE id = p_run AND finished_at IS NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'exécution déjà terminée';
  END IF;
  RETURN v_out;
END $$;

CREATE FUNCTION causal_abort(p_experiment uuid, p_reason text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  UPDATE causal_experiments SET status = 'aborted', reason = left(p_reason, 500), finished_at = clock_timestamp()
   WHERE id = p_experiment AND status = 'running';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'expérience inconnue ou déjà terminée';
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 5. Verdict : tout ou rien. Le témoin garde le symptôme et chaque variante donne un résultat net, le même que lors
--    de toute exécution passée sur ces fichiers ; sinon l'expérience ne dit rien. Une cause est établie si elle seule
--    a tout prédit : sa correction suffit, celle des autres non. Aucune cause n'est écartée sans qu'une autre soit
--    établie : quand deux défauts jouent ensemble, chaque correction seule échoue alors que les deux causes sont vraies.
-- ---------------------------------------------------------------------------
CREATE FUNCTION causal_evaluate(p_experiment uuid)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  e       causal_experiments%ROWTYPE;
  o       record;
  h       record;
  v_why   text;
  v_miss  text;
  v_run   uuid;
  v_cause uuid;
  v_gone  text;
  v_n     int;
BEGIN
  SELECT * INTO e FROM causal_experiments WHERE id = p_experiment FOR UPDATE;
  IF NOT FOUND OR e.status <> 'running' THEN
    RAISE EXCEPTION 'expérience inconnue ou déjà évaluée';
  END IF;
  -- une décision du propriétaire en cours sur une de ces causes passe d'abord (dans le même ordre pour tous : pas
  -- d'interblocage) ; les statuts sont lus après
  PERFORM 1 FROM memory_records WHERE id IN (SELECT memory_id FROM causal_hypotheses WHERE problem_id = e.problem_id)
    ORDER BY id FOR UPDATE;

  SELECT r.id, r.arm, r.outcome, r.timed_out, r.exit_code,
         position(e.done_text IN causal_said(r.stdout || E'\n' || r.stderr)) > 0 AS done,
         position(e.symptom_text IN causal_said(r.stdout || E'\n' || r.stderr)) > 0 AS symptom,
         array_to_string(causal_errors(r.stdout || E'\n' || r.stderr), ', ') AS errors INTO o
    FROM causal_runs r WHERE r.experiment_id = p_experiment AND (r.outcome = 'invalid' OR (r.arm = 0 AND r.outcome = 'gone'))
   ORDER BY r.started_at LIMIT 1;
  IF FOUND THEN
    v_run := o.id;
    v_why := CASE o.arm WHEN 0 THEN 'témoin : ' ELSE 'variante ' || o.arm || ' : ' END || CASE
      WHEN o.outcome = 'gone' THEN 'sans rien changer, le symptôme ne se reproduit pas à chaque fois'
      WHEN o.timed_out THEN 'délai dépassé ; la même expérience peut être refaite'
      WHEN NOT o.done THEN 'la mesure ne va pas au bout, done_text n''est pas affiché'
      WHEN o.symptom AND o.exit_code = 0 THEN 'symptôme affiché mais code de sortie 0 ; la mesure doit échouer tant que le symptôme est là'
      ELSE 'la mesure échoue autrement que par le symptôme' || CASE WHEN o.errors <> '' THEN ' (' || left(o.errors, 200) || ')'
           ELSE '' END END;
  ELSE
    SELECT * INTO o FROM causal_observations WHERE experiment_id = p_experiment AND observed = 'unstable' ORDER BY arm LIMIT 1;
    IF FOUND THEN
      v_why := CASE o.arm WHEN 0 THEN 'témoin' ELSE 'variante ' || o.arm END || ' : résultat différent d''une répétition à l''autre';
    ELSIF EXISTS (SELECT 1 FROM causal_observations WHERE experiment_id = p_experiment AND observed = 'missing') THEN
      RAISE EXCEPTION 'expérience incomplète : toutes les répétitions prévues n''ont pas eu lieu';
    END IF;
  END IF;
  IF v_why IS NULL THEN         -- recommencer jusqu'à ce que le hasard tombe bien ne donne pas une preuve
    SELECT x.arm, y.ref INTO o FROM causal_observations x
      JOIN causal_arms a ON a.experiment_id = x.experiment_id AND a.arm = x.arm
      CROSS JOIN LATERAL causal_history(e.measure, e.image, a.inputs, a.depends, p_experiment) y
     WHERE x.experiment_id = p_experiment
       AND causal_read(e.done_text, e.symptom_text, y.exit_code, y.timed_out, y.output) NOT IN ('invalid', x.observed)
     ORDER BY x.arm, y.ref LIMIT 1;
    IF FOUND THEN
      v_why := CASE o.arm WHEN 0 THEN 'témoin' ELSE 'variante ' || o.arm END
        || ' : ' || o.ref || ' a donné le résultat inverse sur les mêmes fichiers, le symptôme est instable';
    END IF;
  END IF;
  IF v_why IS NOT NULL THEN
    UPDATE causal_runs SET shown = true WHERE id = v_run;
    UPDATE causal_experiments SET status = 'inconclusive', reason = v_why, finished_at = clock_timestamp()
     WHERE id = p_experiment;
    RETURN 'inconclusive';
  END IF;

  -- une seule possible : chaque cause a une variante où elle seule annonce une disparition
  SELECT x.memory_id INTO v_cause FROM causal_hypotheses x
   WHERE x.problem_id = e.problem_id AND NOT EXISTS (
     SELECT 1 FROM causal_predictions p JOIN causal_observations y ON y.experiment_id = p.experiment_id AND y.arm = p.arm
      WHERE p.experiment_id = p_experiment AND p.memory_id = x.memory_id AND p.predicted <> y.observed);
  IF NOT FOUND THEN
    SELECT count(*), string_agg('variante ' || arm, ', ' ORDER BY arm) INTO v_n, v_gone
      FROM causal_observations WHERE experiment_id = p_experiment AND arm > 0 AND observed = 'gone';
    UPDATE causal_experiments SET status = 'undecided', finished_at = clock_timestamp(), reason = CASE v_n
      WHEN 0 THEN 'aucune correction seule ne suffit : plusieurs causes jouent ensemble, ou la vraie n''est pas dans la liste'
      WHEN 1 THEN 'le symptôme ne disparaît que pour la ' || v_gone || ', ce qu''aucune cause n''avait prédit'
      ELSE 'plusieurs corrections suffisent chacune seule (' || v_gone || ') : le symptôme demande peut-être ces défauts réunis' END
     WHERE id = p_experiment;
    RETURN 'undecided';
  END IF;

  FOR h IN SELECT memory_id, label FROM causal_hypotheses WHERE problem_id = e.problem_id ORDER BY label LOOP
    SELECT string_agg('variante ' || p.arm || ' : prédit ' || CASE p.predicted WHEN 'gone' THEN 'disparaît' ELSE 'persiste' END
                      || ', observé ' || CASE x.observed WHEN 'gone' THEN 'disparaît' ELSE 'persiste' END, ' ; ' ORDER BY p.arm)
           FILTER (WHERE p.predicted <> x.observed) INTO v_miss
      FROM causal_predictions p JOIN causal_observations x ON x.experiment_id = p.experiment_id AND x.arm = p.arm
     WHERE p.experiment_id = p_experiment AND p.memory_id = h.memory_id;
    INSERT INTO causal_findings (experiment_id, memory_id, verdict, reason)
    VALUES (p_experiment, h.memory_id, CASE WHEN v_miss IS NULL THEN 'supported' ELSE 'refuted' END,
            coalesce(v_miss, 'toutes ses prédictions sont vérifiées'));
  END LOOP;
  UPDATE causal_experiments SET status = 'conclusive', finished_at = clock_timestamp(),
         reason = 'une seule cause prédit tout ce qui est observé'
   WHERE id = p_experiment;
  UPDATE causal_problems SET status = 'established', cause_id = v_cause, untrusted = untrusted OR e.untrusted,
         closed_at = clock_timestamp() WHERE id = e.problem_id;
  -- Le souvenir dit ce que l'expérience a mesuré, pas plus : un programme écrit pour l'occasion n'établit rien du monde
  -- réel. Une preuve conçue après une lecture externe, ou sur des fichiers qui en viennent, le marque externe.
  UPDATE memory_records SET content = content || CASE WHEN id = v_cause THEN ' [établi' ELSE ' [écarté' END
           || ' seulement pour la mesure « ' || left((SELECT string_agg(x, ' ') FROM jsonb_array_elements_text(e.argv) x), 200) || ' » dans ' || e.cwd
           || ', symptôme « ' || e.symptom_text || ' »]'
   WHERE id IN (SELECT memory_id FROM causal_hypotheses WHERE problem_id = e.problem_id);
  UPDATE memory_records SET provenance = 'external'
   WHERE e.untrusted AND id IN (SELECT memory_id FROM causal_hypotheses WHERE problem_id = e.problem_id);
  FOR h IN SELECT f.memory_id, f.verdict, f.reason FROM causal_findings f JOIN memory_records m ON m.id = f.memory_id
            WHERE f.experiment_id = p_experiment AND m.status = 'candidate' LOOP      -- décision du propriétaire : gardée
    PERFORM memory_set_status(h.memory_id, CASE h.verdict WHEN 'supported' THEN 'validated' ELSE 'refuted' END,
                              left('expérience ' || p_experiment || ' : ' || h.reason, 1000), NULL);
  END LOOP;
  RETURN 'conclusive';
END $$;

-- ---------------------------------------------------------------------------
-- 6. Statut des souvenirs (reprise de la phase 4) : une cause proposée n'est validée ou réfutée que par une expérience
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION memory_set_status(p_record uuid, p_status text, p_reason text, p_superseded_by uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  m      memory_records%ROWTYPE;
  s      record;
  v_root uuid := nullif(current_setting('fred.root_task_id', true), '')::uuid;
  v_exp  uuid;
BEGIN
  IF coalesce(btrim(p_reason), '') = '' THEN
    RAISE EXCEPTION 'motif obligatoire';
  END IF;
  SELECT * INTO m FROM memory_records WHERE id = p_record FOR UPDATE;
  IF NOT FOUND OR NOT (m.status <> 'candidate' OR m.author_depth = 0 OR coalesce(m.author_root_task_id = v_root, false)) THEN
    RAISE EXCEPTION 'souvenir introuvable dans ce contexte';
  END IF;
  SELECT * INTO s FROM memory_use_stats(p_record);
  IF m.kind = 'hypothesis' AND m.status = 'candidate' AND p_status IN ('validated', 'refuted')
     AND EXISTS (SELECT 1 FROM causal_hypotheses WHERE memory_id = p_record) THEN
    SELECT f.experiment_id INTO v_exp FROM causal_findings f JOIN causal_experiments e ON e.id = f.experiment_id
     WHERE f.memory_id = p_record AND e.status = 'conclusive'
       AND f.verdict = CASE p_status WHEN 'validated' THEN 'supported' ELSE 'refuted' END
     ORDER BY f.created_at DESC LIMIT 1;
    IF v_exp IS NULL THEN
      RAISE EXCEPTION 'une cause n''est validée ou écartée que par une expérience contrôlée';
    END IF;
  ELSIF m.status = 'candidate' AND p_status = 'validated' THEN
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
         source_refs = CASE WHEN v_exp IS NOT NULL THEN source_refs || ARRAY['experiment:' || v_exp]
                            WHEN p_status = 'validated'
                            THEN source_refs || ARRAY['uses:' || s.successes || '/' || (s.successes + s.failures)]
                            ELSE source_refs END
   WHERE id = p_record;
END $$;

-- ---------------------------------------------------------------------------
-- 7. Privilèges du worker : lecture seule, écriture par les fonctions
-- ---------------------------------------------------------------------------
REVOKE EXECUTE ON FUNCTION causal_open(uuid, uuid, text, text[], boolean), causal_design(uuid, uuid, jsonb),
  causal_run_start(uuid, int, int), causal_run_finish(uuid, bigint, boolean, int, text, text), causal_abort(uuid, text),
  causal_evaluate(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION causal_open(uuid, uuid, text, text[], boolean), causal_design(uuid, uuid, jsonb),
  causal_run_start(uuid, int, int), causal_run_finish(uuid, bigint, boolean, int, text, text), causal_abort(uuid, text),
  causal_evaluate(uuid) TO fred_worker;
GRANT SELECT ON causal_problems, causal_hypotheses, causal_experiments, causal_arms, causal_predictions, causal_runs,
  causal_findings, causal_observations TO fred_worker;

-- Base déjà confiée au superviseur : ses tables sont cherchées d'abord dans son schéma (comme le fait fred-admin init)
DO $$
DECLARE
  f regprocedure;
BEGIN
  IF to_regnamespace('supervisor') IS NOT NULL THEN
    FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.prosecdef
               AND (p.proname LIKE 'causal\_%' OR p.proname = 'memory_set_status') LOOP
      EXECUTE format('ALTER FUNCTION %s SET search_path = supervisor, public, pg_temp', f);
    END LOOP;
  END IF;
END $$;

UPDATE fred_meta SET value = '7' WHERE key = 'schema_version';
