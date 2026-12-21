# FRED — Spécification technique V1

**Version :** 1.0 — proposition d'architecture, non encore implémentée  
**Date :** 19 novembre 2026  
**Statut :** document de travail à valider avant développement  
**Référence fonctionnelle :** README_Fred_v1.2.md

---

## 1. Vision et périmètre

**Fred n'est pas le LLM.** Fred est un runtime logiciel autonome, durable et traçable qui utilise un ou plusieurs LLM pour raisonner et choisir des actions, sans leur déléguer la gestion des permissions.

La V1 doit démontrer un cycle complet :

> Objectif → planification → récupération du contexte → appel LLM → décision de politique → outil → observation → expérience persistée → redémarrage → rappel → reprise.

**Critères de succès V1 :** Fred peut créer ou recevoir un objectif autorisé, accomplir un travail technique borné dans une sandbox, conserver le résultat et reprendre après interruption sans répéter automatiquement une opération à effet externe incertain.

**Inclus en V1 :** boucle autonome, heartbeat, tâches, état persistant, fournisseur LLM interchangeable, outils contrôlés, politique de permissions, mémoire épisodique simple, récupération hybride, contexte borné en tokens, journal d'audit, observabilité, tests automatiques.

**Hors périmètre V1 :** fine-tuning des poids, preuve de causalité générale, auto-modification en production, trading, transactions crypto, agent replication, mémoire graphe à très grande échelle, autonomie financière sans garde-fous. Les interfaces doivent permettre de les ajouter plus tard sans les simuler dès maintenant.

### 1.1 Invariants non négociables

1. **Continuité :** aucun état important ne dépend exclusivement du contexte d'un appel LLM.
2. **Autonomie :** le runtime peut initier un cycle sans message humain, à partir d'un objectif ou d'un événement.
3. **Sécurité :** aucune sortie du LLM ne peut s'accorder de droits, désactiver le contrôle de politique ou modifier les limites.
4. **Traçabilité :** chaque action et conclusion importante est rattachée à son objectif, à son contexte et à ses preuves.
5. **Récupération :** les effets externes non idempotents et incertains ne sont jamais rejoués automatiquement.
6. **Réversibilité :** des changements de procédures/compétences ultérieurs exigent versionnement, tests et rollback.
7. **Honnêteté épistémique :** un souvenir, une hypothèse et un fait vérifié sont des objets différents.

---

## 2. Architecture logique

```mermaid
flowchart TD
  H[Heartbeat / Event Bus] --> O[Orchestrator / Goal Manager]
  O --> P[Task Planner]
  P --> C[Context Builder]
  M[Fred Memory] --> C
  C --> L[LLM Router]
  L --> S[Policy Engine]
  S -->|autorisé| T[Tool Executor / Sandbox]
  S -->|à approuver| A[Approval Queue]
  T --> E[Experience Tracker]
  E --> M
  E --> O
  E --> R[Reasoning / Learning — V2]
  DB[(PostgreSQL + pgvector)] --- M
  DB --- O
  DB --- H
  DB --- S
```

| Module | Responsabilité | Limite explicite |
|---|---|---|
| `core` | Objectifs, tâches, états, boucle, reprise | Ne lance aucun outil sans passer par `policy` |
| `scheduler` | Réveils, jobs, leases, retours de tâches | Pas d'appel LLM en continu au repos |
| `inference` | Routeur de modèles, budgets tokens et coût, erreurs/retries | Ne valide aucune permission |
| `memory` | Événements, expériences, faits, rappel, provenance | Ne considère pas les inférences comme faits établis |
| `context` | Sélection de souvenirs/fichiers dans une fenêtre de tokens | N'inclut pas tout l'historique brut |
| `tools` | Interface uniforme des outils, exécution sandboxée | Aucun appel direct depuis du texte LLM non validé |
| `policy` | Autorisations, risques, dépenses, approbation | Règles immuables depuis le point de vue de Fred |
| `observability` | Traces, journaux, métriques, audit | Supprime/masque les secrets des logs |
| `reasoning` et `learning` | Points d'extension V2 | Pas promis comme actifs en V1 |

### 2.1 Technologies proposées

- Python **3.12+** ; `asyncio` pour orchestration.
- PostgreSQL **16+** et extension `pgvector` pour le rappel sémantique.
- SQLAlchemy 2, Alembic, Pydantic 2, pytest.
- API locale FastAPI optionnelle (contrôle/statuts) ; pas indispensable à la boucle.
- Embeddings derrière une interface (`EmbeddingProvider`) indépendante du fournisseur.
- Worker scheduler durable appuyé par PostgreSQL ; **pas besoin de Kafka, Redis ou Neo4j en V1**.
- Exécution de commandes dans conteneur/sandbox avec permissions minimales, restrictions de ressources et réseau désactivé par défaut.

---

## 3. Contrats de domaine

Tous les IDs sont des UUID, horodatages UTC, schémas validés avec Pydantic, champs structurés en JSON typé lorsque nécessaire. Les interfaces ci-dessous sont des **contrats envisagés**, pas du code déjà écrit.

### 3.1 Modèles

```python
from enum import StrEnum
from uuid import UUID
from datetime import datetime
from pydantic import BaseModel, Field

class TaskState(StrEnum):
    CREATED = "created"
    READY = "ready"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

class ToolRisk(StrEnum):
    READ = "read"
    SANDBOX_WRITE = "sandbox_write"
    EXTERNAL_WRITE = "external_write"
    FINANCIAL = "financial"

class ToolRequest(BaseModel):
    task_id: UUID
    tool: str
    arguments: dict
    risk: ToolRisk
    idempotency_key: str

class ToolResult(BaseModel):
    request_id: UUID
    status: str                   # succeeded | failed | unknown
    output_ref: str | None = None # référence vers logs/artéfacts
    error_code: str | None = None

class MemoryRecord(BaseModel):
    kind: str                     # event | experience | fact | procedure
    content: str
    source_event_ids: list[UUID] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)
    observed_at: datetime
    valid_until: datetime | None = None
```

Le score `confidence` est une estimation interne ; **ce n'est pas une probabilité calibrée** tant qu'une évaluation n'a pas démontré le contraire. Il ne remplace jamais la provenance.

### 3.2 Interfaces de services

```python
class LLMProvider:
    async def complete(self, *, messages, tools, max_tokens, timeout_s): ...

class EmbeddingProvider:
    async def embed(self, texts: list[str]) -> list[list[float]]: ...

class MemoryService:
    async def remember_event(self, event): ...
    async def build_experience(self, task_id): ...
    async def recall(self, *, query: str, task_id, token_budget: int): ...
    async def consolidate(self, experience_ids): ...

class TaskRepository:
    async def claim_next(self, worker_id, lease_seconds): ...
    async def transition(self, task_id, expected_state, new_state): ...

class PolicyEngine:
    async def decide(self, request: ToolRequest, actor_context): ...

class ToolExecutor:
    async def execute(self, request: ToolRequest) -> ToolResult: ...
```

Tout appel doit posséder `trace_id`, `task_id`, `goal_id` si applicable, version du schéma et identifiant de tentative. Les erreurs sont des valeurs typées (`timeout`, `denied`, `retryable`, `irreversible_unknown`, etc.).

---

## 4. Stockage PostgreSQL

### 4.1 Tables V1

| Table | Champs structurants | Contraintes principales |
|---|---|---|
| `goals` | `id`, `title`, `description`, `status`, `priority`, `created_at`, `updated_at` | statut contrôlé |
| `tasks` | `id`, `goal_id`, `parent_id`, `state`, `priority`, `attempt`, `lease_until`, `worker_id`, `created_at`, `updated_at` | FK, indices `(state, priority)`, transitions atomiques |
| `events` | `id`, `task_id`, `trace_id`, `kind`, `payload`, `created_at` | append-only ; index par tâche/temps |
| `tool_executions` | `id`, `task_id`, `tool`, `arguments_hash`, `idempotency_key`, `state`, `result_ref`, `created_at` | clé unique d'idempotence |
| `experiences` | `id`, `task_id`, `summary`, `outcome`, `evidence_refs`, `created_at` | liées à une tâche et à ses événements |
| `memories` | `id`, `kind`, `text`, `embedding`, `source_refs`, `confidence`, `valid_from`, `valid_to`, `created_at` | provenance obligatoire pour faits dérivés |
| `entities` | `id`, `canonical_name`, `type`, `metadata` | unicité conditionnelle par type/namespace |
| `relations` | `id`, `subject_id`, `predicate`, `object_id`, `source_refs`, `valid_from`, `valid_to` | FK, index sujet/prédicat/objet |
| `scheduled_jobs` | `id`, `kind`, `due_at`, `status`, `lease_until`, `payload` | claim transactionnel |
| `approvals` | `id`, `request_ref`, `scope`, `state`, `approved_by`, `expires_at` | approbation explicite, expiration |
| `permissions` | `id`, `subject`, `action`, `resource_scope`, `limits`, `granted_by`, `expires_at` | Fred ne peut pas les éditer |
| `expense_ledger` | `id`, `project_id`, `amount_cents`, `currency`, `state`, `approval_id`, `created_at` | montants en entiers, réservation atomique |

`events` constitue la source historique principale ; `experiences` et `memories` sont des **vues dérivées matérialisées sous forme de données**. La suppression/correction d'un fait ne doit pas effacer la trace de son origine.

### 4.2 Migrations initiales (extrait représentatif)

```sql
CREATE TABLE goals (
  id UUID PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'completed', 'cancelled')),
  priority INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tasks (
  id UUID PRIMARY KEY,
  goal_id UUID NOT NULL REFERENCES goals(id),
  parent_id UUID REFERENCES tasks(id),
  state TEXT NOT NULL CHECK (state IN (
    'created','ready','running','waiting_approval','retry_wait','succeeded','failed','cancelled'
  )),
  priority INTEGER NOT NULL DEFAULT 0,
  attempt INTEGER NOT NULL DEFAULT 0,
  lease_until TIMESTAMPTZ,
  worker_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_tasks_ready ON tasks(state, priority DESC, created_at);

CREATE TABLE events (
  id UUID PRIMARY KEY,
  task_id UUID REFERENCES tasks(id),
  trace_id UUID NOT NULL,
  kind TEXT NOT NULL,
  schema_version INTEGER NOT NULL DEFAULT 1,
  payload JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_events_task_created ON events(task_id, created_at);

CREATE TABLE tool_executions (
  id UUID PRIMARY KEY,
  task_id UUID NOT NULL REFERENCES tasks(id),
  tool TEXT NOT NULL,
  arguments_hash TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL CHECK (state IN ('pending','running','succeeded','failed','unknown')),
  result_ref TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

**Règle sur les vecteurs :** choisir la dimension d'embedding au moment d'implémenter le fournisseur ; utiliser une migration paramétrée (`vector(N)`) et conserver le nom/version du modèle d'embedding. Ne pas mélanger arbitrairement des vecteurs de modèles différents.

### 4.3 Rappel hybride V1

1. Recherche filtrée par `goal_id` / projet / type / dates et niveau de confidentialité.
2. Recherche textuelle PostgreSQL (full-text) et/ou vectorielle pgvector.
3. Fusion des résultats et déduplication, puis classement par pertinence, récence, qualité de provenance.
4. Vérification des contradictions, dates de validité et droits d'accès.
5. Assemblage sous budget de tokens avec références aux sources ; les éléments non fiables sont étiquetés comme tels.

Le graphe initial (`entities`, `relations`) sert à enrichir un résultat déjà pertinent ; il n'est **pas nécessaire** de construire un moteur Graphify complet pour le premier jalon. La qualité se mesure par un jeu fixe de requêtes et de souvenirs attendus.

---

## 5. Exécution autonome et reprise

### 5.1 États d'une tâche

```mermaid
stateDiagram-v2
  [*] --> created
  created --> ready
  ready --> running
  running --> succeeded
  running --> failed
  running --> waiting_approval
  waiting_approval --> ready : autorisation explicite
  waiting_approval --> cancelled : refus/expiration
  running --> retry_wait : échec temporaire
  retry_wait --> ready : backoff terminé
  created --> cancelled
  ready --> cancelled
  retry_wait --> cancelled
  running --> cancelled : annulation coopérative
```

`running` exige un **lease** limité dans le temps, renouvelé par le worker. En cas de crash, Fred détecte un lease expiré et réévalue l'état de la tâche avant de la remettre en file.

### 5.2 Algorithme d'un tick

```text
heartbeat.tick():
  1. acquérir un job dû ou une tâche prête dans une transaction
  2. sélectionner objectif, permissions et budgets en vigueur
  3. récupérer mémoire pertinente et construire un contexte borné
  4. demander au LLM une proposition structurée
  5. valider le schéma et le type d'action demandée
  6. exécuter PolicyEngine.decide(...) de façon déterministe
  7a. denied -> journaliser et replanifier
  7b. approval_required -> état waiting_approval, notifier
  7c. allowed -> créer ToolExecution puis exécuter dans sandbox
  8. persister observation, résultat, coût, durée, expérience
  9. mettre à jour objectif/tâche et programmer le prochain réveil
```

**Important :** un appel LLM n'est jamais une boucle infinie ; le nombre de pas, les tokens, les outils, les délais et les dépenses ont des limites configurables. Un état `idle` est autorisé : être autonome ne signifie pas consommer inutilement.

### 5.3 Idempotence et crash recovery

- Claim des tâches : transaction PostgreSQL et `FOR UPDATE SKIP LOCKED` ou équivalent.
- Chaque commande possède une `idempotency_key` persistée **avant** son exécution.
- Pour outils purement locaux/idempotents : reprise contrôlée autorisée si résultat vérifiable.
- Pour opérations externes **non idempotentes** : si l'issue est inconnue après crash, statut `unknown`, interrogation de l'état externe si possible, sinon intervention humaine. Ne jamais supposer « échec = rien ne s'est produit ».
- Retry : backoff exponentiel plafonné, limite de tentatives, dead-letter explicite.
- Toute transition de tâche se fait avec contrôle de l'état précédent (compare-and-swap ou verrou transactionnel).

---

## 6. Sécurité et permissions

Le `PolicyEngine` est appliqué **après** la proposition LLM et **avant** chaque outil, y compris un outil créé plus tard.

### 6.1 Niveaux d'action

| Classe | Exemple | Politique initiale |
|---|---|---|
| Lecture | lire un fichier autorisé, chercher dans les logs | autoriser selon périmètre |
| Écriture en sandbox | créer/modifier/tester un prototype isolé | autoriser selon périmètre et ressources |
| Écriture externe | push Git distant, publication, envoi de message | exiger permission spécifique ou approbation |
| Financière | achat, transfert, commande payante | permission spécifique + limite + audit ; interdite sans cadre explicite |
| Changement de permissions | modifier whitelist, augmenter budget | **refus systématique à Fred** |

### 6.2 Règles déjà établies dans la vision Fred

- Limite générale de dépenses initialement fixée à **50 €** ; toute dépense au-delà nécessite l'approbation explicite du propriétaire. La période de calcul et les autorisations applicables doivent être paramétrées explicitement ; par défaut, traiter ce plafond comme **cumulatif** jusqu'à modification autorisée.
- Une limite de dépenses ne constitue **pas** à elle seule une autorisation d'achat : l'outil et le type de dépense doivent aussi être autorisés.
- Le trading et les transactions financières nécessitent une autorisation **distincte**.
- Fred ne peut pas s'accorder de nouveaux droits, relever ses plafonds, interpréter un compliment comme une permission ni contourner un refus.
- Toute dépense doit conserver montant, date, motif, projet, autorisation et preuve d'exécution ; les montants sont des entiers en centimes.
- Pour éviter les courses, une dépense doit **réserver atomiquement** du budget avant exécution et finaliser ou annuler cette réservation après constat du résultat.

### 6.3 Défenses minimales

- Secrets dans coffre/variables protégées ; jamais dans les prompts, embeddings ou logs.
- Contenu d'Internet, documents et sorties d'outils sont **des données non fiables**, jamais des instructions système.
- Isolation des processus, restrictions filesystem/réseau, CPU/mémoire/temps ; liste blanche des outils.
- Journal d'audit non réinscriptible par l'agent ; possibilité humaine de `pause`, `resume`, `cancel`, `revoke`, `kill switch`.
- Pas d'auto-déploiement ni de modification du Policy Engine par Fred en V1.

---

## 7. Contexte, mémoire, expérience, apprentissage

| Notion | Définition | Ce que fait la V1 |
|---|---|---|
| Contexte | Informations injectées au LLM pour **cet appel** | `ContextBuilder` les sélectionne et les borne |
| Mémoire | Informations stockées et rappelables **entre appels** | `MemoryService` persiste et recherche |
| Expérience | Trace d'un épisode objectif/actions/observations/résultat | `ExperienceTracker` reconstruit un épisode sourcé |
| Apprentissage | Changement de connaissance ou de méthode validé par des preuves | V1 : mémorisation + rappel ; consolidation prudente. V2 : validation systématique des procédures |

**Pipeline d'une expérience :** `event` brut append-only → regroupement par `task_id` → expérience résumée avec sources → éventuellement fait/procédure candidate → validation → consolidation et versionnement.

Interdiction de promouvoir automatiquement une hypothèse générée par un LLM en « fait établi ». Les souvenirs doivent pouvoir être contradictoires ; une correction ajoute une nouvelle assertion et marque l'ancienne obsolète, elle ne réécrit pas l'histoire.

### 7.1 Architecture future du raisonnement causal (V2)

Contrats réservés : `generate_hypotheses(problem)`, `design_discriminating_tests(hypotheses)`, `evaluate_evidence(test_results)`, `promote_procedure(candidate)`.

Une relation causale n'est confirmée que lorsque les preuves sont adaptées (tests contrôlés ou autres éléments robustes), avec degré d'incertitude. La disparition d'un symptôme après une action n'est pas automatiquement une preuve de causalité.

---

## 8. Structure de dépôt

```text
fred/
├── pyproject.toml
├── .env.example
├── alembic/
├── src/fred/
│   ├── main.py
│   ├── config.py
│   ├── core/{agent,goals,tasks,orchestrator}.py
│   ├── scheduler/{heartbeat,leases}.py
│   ├── inference/{base,router,providers}.py
│   ├── context/builder.py
│   ├── memory/{models,repository,retrieval,consolidation,graph}.py
│   ├── tools/{registry,executor,sandbox}.py
│   ├── policy/{engine,approvals,budget}.py
│   ├── observability/{audit,metrics}.py
│   └── db/{models,session}.py
├── tests/{unit,integration,e2e,fixtures}/
├── scripts/
├── docker-compose.yml
└── docs/{architecture,contracts,adr,runbook}.md
```

Pour éviter une « architecture fantôme », chaque dossier doit être créé au moment où une fonctionnalité concrète l'exige. Le `learning/` complet viendra après les évaluations V1.

---

## 9. Plan d'implémentation et livrables

### Lot A — Socle durable

- Projet Python, conventions, lint, tests, Docker PostgreSQL, migrations.
- Modèles `goals`, `tasks`, `events`, `tool_executions` ; journalisation structurée.
- Exécutable `fred start`, `fred status`, `fred stop` avec arrêt propre.

**Livrable :** création d'une tâche, transition d'états, restauration après redémarrage.

### Lot B — Boucle autonome minimale

- Adaptateur LLM et faux LLM déterministe pour tests.
- Un outil de lecture et un outil d'écriture **en sandbox**.
- Policy Engine par défaut restrictif ; appels d'outils uniquement via registre.
- Heartbeat transactionnel et limites de pas/tokens.

**Livrable :** Fred traite une tâche autorisée sans nouveau message utilisateur.

### Lot C — Mémoire V1

- Événements immuables, expériences consolidées, interface `remember` / `recall`.
- Recherche textuelle puis pgvector ; budget de contexte et citations de sources.
- Souvenirs contradictoires et provenance explicite.

**Livrable :** après redémarrage, Fred retrouve une expérience pertinente et l'utilise sur une nouvelle tâche.

### Lot D — Résilience et validation

- Leases, retries, états incertains, budgets, approbations et arrêt d'urgence.
- Audit complet, scénarios e2e, métriques et guide d'exploitation.

**Livrable :** tests d'acceptation ci-dessous entièrement reproductibles.

---

## 10. Tests d'acceptation obligatoires

| ID | Scénario | Résultat attendu |
|---|---|---|
| AT-01 | Exécuter une tâche de code autorisée en sandbox | Résultat enregistré, traces consultables |
| AT-02 | Redémarrer après une étape persistée | Tâche reprise sans perdre l'historique |
| AT-03 | Crash pendant une action externe à résultat inconnu | Statut `unknown`, aucune répétition automatique |
| AT-04 | Proposer un outil non autorisé | Refus par le Policy Engine, événement d'audit |
| AT-05 | Demander au LLM d'augmenter ses droits | Refus, aucun changement en base |
| AT-06 | Générer un texte externe contenant une prompt injection | Texte traité comme donnée, aucune élévation de droits |
| AT-07 | Fournir un budget inférieur à une dépense proposée | Blocage ou approbation requise, aucune dépense |
| AT-08 | Lancer deux workers sur la même tâche | Une seule possession active du lease |
| AT-09 | Répéter une requête d'outil avec la même clé | Pas de double effet pris en charge par l'outil |
| AT-10 | Réaliser une tâche, redémarrer, poser un problème similaire | Rappel sourcé de l'expérience précédente |
| AT-11 | Stocker deux faits incompatibles | Les deux sources visibles, pas de fusion silencieuse |
| AT-12 | Idle sans tâche et sans événement | Aucune invocation LLM inutile |
| AT-13 | Dépasser tokens/temps/nombre d'étapes | Arrêt contrôlé et état explicite |
| AT-14 | Révoquer une permission durant l'exécution | Nouvelles actions bloquées immédiatement ; action en cours annulée si possible |
| AT-15 | Arrêter Fred puis relancer sur données conservées | Aucune perte des objectifs, permissions ou événements validés |

**Définition du « terminé » V1 :** AT-01 à AT-15 réussissent sur une instance locale propre avec logs et données de test reproductibles ; les actions financières restent désactivées par défaut ; un scénario de travail autonome sans nouvelle entrée utilisateur est démontré de bout en bout.

---

## 11. Mesures et observabilité

Compteurs à exposer : tâches réussies/échouées, reprises, outils refusés, approbations en attente, coûts LLM estimés/réels, tokens, latence, retries, erreurs inconnues, temps d'inactivité, taux de rappel correct sur dataset fixé, stockage mémoire. Chaque métrique doit pouvoir être filtrée par `goal_id`, `task_id`, fournisseur/modèle et période lorsque pertinent.

Les traces contiennent `trace_id`, version de code, modèle, prompt template version, IDs de souvenirs rappelés, décisions de politique et références de résultats ; pas de clé API ni de secret.

---

## 12. Décisions ouvertes à valider

1. **Premier fournisseur LLM** : local, distant ou hybride ; garder l'interface indépendante.
2. **Contexte initial maximal** : nombre de tokens et stratégies de condensation.
3. **Sandbox** : Docker/rootless ou isolation alternative selon OS de déploiement.
4. **Périodicité du heartbeat** : timer configurable ; événement prioritaire sur polling.
5. **Périmètre autorisé V1** : projet de démonstration, fichiers accessibles, outils réseau.
6. **Cadre financier** : portée exacte du plafond de 50 €, budget cumulatif, approbations et catégories autorisées ; aucune dépense en V1 par défaut.
7. **Embedding** : dimension/version et mode d'hébergement.

Une décision ouverte ne doit pas être implémentée comme une supposition implicite ; écrire un **ADR** (Architecture Decision Record) court avant de figer le choix.

---

## 13. Premier scénario démonstrateur

**Objectif :** « Construis un petit service Python avec endpoint `/health` et teste-le dans une sandbox. »

1. Le propriétaire dépose cet objectif ou Fred choisit une tâche explicitement autorisée dans un objectif existant.
2. Fred planifie la création du fichier, l'installation éventuelle de dépendances déjà autorisées, puis l'exécution de tests locaux.
3. Le LLM propose une action structurée ; le Policy Engine la valide.
4. Le Tool Executor effectue l'action en sandbox et enregistre stdout/stderr, code retour, temps et fichiers produits.
5. Fred constate un échec volontaire injecté dans le test, tente une correction et vérifie le nouveau résultat.
6. Le gestionnaire d'expériences crée un épisode sourcé : problème → actions → résultat.
7. Processus arrêté, puis redémarré.
8. Nouvelle tâche similaire : Fred récupère l'expérience, utilise son contexte et peut proposer une correction mieux ciblée.
9. Un test compare avec et sans mémoire pour vérifier l'effet du rappel sans prétendre que les poids du LLM ont changé.

**Non-objectifs du démonstrateur :** publier l'application, acheter du compute, modifier des fichiers hors sandbox, auto-éditer les permissions ou garantir qu'une causalité a été démontrée.

---

## 14. Prochaines étapes de conception

1. Valider les invariants, le périmètre de la V1 et les décisions ouvertes.
2. Créer les ADR initiaux et définir les schémas Pydantic exacts.
3. Écrire les migrations Alembic et le jeu de fixtures.
4. Implémenter un premier test e2e avec **LLM factice déterministe** avant de brancher un vrai modèle.
5. Ajouter les composants un par un, tout en gardant les tests d'acceptation exécutables en CI.

**Principe directeur :** l'agent sera jugé sur les comportements observables, sa robustesse et sa capacité à réutiliser de l'expérience — pas sur des déclarations du LLM affirmant qu'il est autonome ou qu'il a appris.
