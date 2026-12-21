-- Fred — schéma de la phase 3 (spécification V2.5.1, §11) : sandbox sans réseau, web en lecture
-- restreinte, critères d'objectif vérifiables (`criterion_met`), factures des fournisseurs.
-- Exécuté par fred_admin. Le worker ne reçoit que les droits accordés à la fin de ce fichier.

SET client_min_messages = warning;

-- ---------------------------------------------------------------------------
-- 1. Exécutions en sandbox (§7.5) : tout est tracé, sortie comprise
-- ---------------------------------------------------------------------------
CREATE TABLE sandbox_runs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id      uuid NOT NULL REFERENCES tasks(id),
  cycle_id     uuid REFERENCES cycles(id),
  execution_id uuid REFERENCES tool_executions(id),
  check_name   text CHECK (check_name ~ '^[a-z0-9_.-]{1,60}$'),   -- contrôle nommé : preuve check_passed
  argv         jsonb NOT NULL,
  cwd          text NOT NULL,
  runner       text NOT NULL,                  -- podman_wsl, fake…
  image        text NOT NULL,                  -- image épinglée par empreinte
  inputs_hash  text NOT NULL,                  -- état de l'espace de travail avant l'exécution
  exit_code    integer,
  timed_out    boolean NOT NULL DEFAULT false,
  duration_ms  integer NOT NULL,
  stdout       text NOT NULL DEFAULT '',
  stderr       text NOT NULL DEFAULT '',
  files        jsonb NOT NULL DEFAULT '[]',    -- fichiers créés, modifiés ou supprimés
  status       text NOT NULL CHECK (status IN ('passed', 'failed', 'timeout', 'error')),
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sandbox_runs_task ON sandbox_runs (task_id, check_name, created_at DESC);

-- ---------------------------------------------------------------------------
-- 2. Web en lecture restreinte (§7.2) : fetch_url ne lit qu'une URL vue dans des résultats de
--    recherche, ou fournie par le propriétaire
-- ---------------------------------------------------------------------------
CREATE TABLE web_seen_urls (                   -- écrite par le noyau à chaque recherche
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id      uuid NOT NULL REFERENCES tasks(id),
  root_task_id uuid NOT NULL,
  url          text NOT NULL,
  title        text,
  query        text NOT NULL,
  seen_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX web_seen_urls_root ON web_seen_urls (root_task_id, url);

CREATE TABLE owner_urls (                      -- URL fournies par le propriétaire ; écrite UNIQUEMENT par fred_admin
  url        text PRIMARY KEY,
  note       text NOT NULL DEFAULT '',
  added_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE web_reads (                       -- lectures et recherches, pour les quotas et la trace
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id      uuid NOT NULL REFERENCES tasks(id),
  cycle_id     uuid REFERENCES cycles(id),
  kind         text NOT NULL CHECK (kind IN ('search', 'fetch')),
  target       text NOT NULL,                  -- requête ou URL
  status       text NOT NULL CHECK (status IN ('ok', 'refused', 'error')),
  bytes        integer NOT NULL DEFAULT 0,
  detail       text,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX web_reads_day ON web_reads (kind, created_at);

-- ---------------------------------------------------------------------------
-- 3. Critères d'objectif évalués de façon déterministe (preuve criterion_met, §6.8)
-- ---------------------------------------------------------------------------
ALTER TABLE goals ADD COLUMN criteria jsonb NOT NULL DEFAULT '[]'
  CHECK (jsonb_typeof(criteria) = 'array');
-- Chaque critère : {"type": "artifact_exists", "path": "..."} ou {"type": "check_passed", "check": "..."}.
-- Le noyau les évalue après chaque cycle ; un critère qui devient vrai produit une preuve criterion_met.

-- ---------------------------------------------------------------------------
-- 4. Factures des fournisseurs (§6.9) : saisies par le propriétaire, rapprochées par le noyau
-- ---------------------------------------------------------------------------
CREATE TABLE provider_invoices (               -- écrite UNIQUEMENT par fred_admin ou un connecteur vérifié
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider      text NOT NULL,
  period_start  date NOT NULL,
  period_end    date NOT NULL CHECK (period_end >= period_start),
  amount_micros bigint NOT NULL CHECK (amount_micros >= 0),
  currency      char(3) NOT NULL DEFAULT 'EUR',
  reference     text NOT NULL,
  evidence      text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (provider, reference)
);

-- Rapprochement : coût enregistré par le noyau (llm_calls, au réel) contre montant facturé.
CREATE VIEW invoice_reconciliation AS
SELECT i.id, i.provider, i.period_start, i.period_end, i.reference, i.currency,
       i.amount_micros AS invoiced_micros,
       coalesce((SELECT sum(c.cost_micros) FROM llm_calls c
                 WHERE c.provider = i.provider AND c.cost_currency = i.currency
                   AND c.created_at >= i.period_start
                   AND c.created_at < i.period_end + 1), 0)::bigint AS recorded_micros
FROM provider_invoices i;

-- ---------------------------------------------------------------------------
-- 5. Droits
-- ---------------------------------------------------------------------------
GRANT SELECT, INSERT ON sandbox_runs, web_seen_urls, web_reads TO fred_worker;
GRANT SELECT ON owner_urls, provider_invoices, invoice_reconciliation TO fred_worker;
GRANT UPDATE (criteria) ON goals TO fred_worker;

UPDATE fred_meta SET value = '3' WHERE key = 'schema_version';
