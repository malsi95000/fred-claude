-- Phase 3, V2.5 : propositions de modification de Fred (§5.8, §6.11) et battement de cœur (§2.5).
-- Tables du schéma de Fred : écrites par Fred. Les verdicts et les déploiements vivent dans le schéma
-- `supervisor`, écrits par le superviseur seul (dépôt séparé fred-supervisor).

CREATE TABLE change_proposals (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  goal_id             uuid REFERENCES goals(id),     -- objectif lié et son évaluation (§6.10)
  task_id             uuid REFERENCES tasks(id),
  component           text NOT NULL,                 -- partie visée, telle que Fred la décrit
  hypothesis          text NOT NULL,
  success_metric      text NOT NULL,
  declared_baseline   double precision,              -- non fiable : le superviseur mesure lui-même
  max_cost_eur_micros bigint NOT NULL CHECK (max_cost_eur_micros > 0),
  rollback_condition  text NOT NULL,
  tainted             boolean NOT NULL,              -- déclaré par Fred : une aide, pas une garantie (§6.11)
  status              text NOT NULL DEFAULT 'proposed'
                      CHECK (status IN ('proposed', 'developing', 'submitted', 'withdrawn')),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE change_artifacts (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  proposal_id      uuid NOT NULL REFERENCES change_proposals(id),
  base_commit      text NOT NULL,                    -- empreinte de l'arbre de départ
  candidate_commit text NOT NULL,                    -- empreinte de l'arbre candidat
  diff_hash        text NOT NULL,                    -- vérifiée par le superviseur à la soumission
  manifest         jsonb NOT NULL,                   -- fichiers modifiés : chemin, empreinte, taille
  files            jsonb NOT NULL,                   -- contenu complet des fichiers modifiés (chemin -> texte)
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE worker_heartbeats (                     -- observé par le superviseur (SV-05)
  worker_id  text PRIMARY KEY,
  pid        int NOT NULL,
  release    text,
  state      text NOT NULL,
  ts         timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT ON change_proposals, change_artifacts TO fred_worker;
GRANT UPDATE (status, updated_at) ON change_proposals TO fred_worker;
GRANT SELECT, INSERT, UPDATE ON worker_heartbeats TO fred_worker;

UPDATE fred_meta SET value = '4' WHERE key = 'schema_version';
