# Fred — Confrontation des deux propositions et architecture fusionnée

> **Version :** 1.0 — 19 novembre 2026  
> **Documents comparés :** `FRED_SPEC_TECHNIQUE_V1.md` (ChatGPT) et `Fred_revue_conception_Claude_v1.md` (Claude), tous deux fondés sur `README_Fred_v1.2.md`  
> **Méthode :** celle du §1.1 du README : exposer précisément chaque désaccord, en donner les avantages et inconvénients, distinguer faits et préférences, laisser le propriétaire arbitrer.  
> **Limites :** je n'ai pas eu accès à vos échanges avec ChatGPT sur le `CausalReasoningEngine` ; je m'appuie sur le §7.1 de la spécification. Rien n'a été implémenté ni testé.

---

## 0. En bref

- **Les quatre remarques de ChatGPT sont fondées pour l'essentiel.** J'accepte les deux corrections de précision (§1.4), je rejoins sa position sur les contrats de mémoire et sur l'autonomie productive, et je propose d'intégrer le raisonnement causal à la feuille de route avec des garde-fous.
- **Les deux propositions convergent sur le noyau** : PostgreSQL comme source de vérité, baux et `SKIP LOCKED`, LLM simulé pour les tests, politique restrictive par défaut entre la proposition du LLM et l'outil, idempotence et état `unknown`, réservation budgétaire atomique, données externes non fiables, ni Kafka, ni Redis, ni Celery, et une API HTTP non indispensable.
- **Elles se complètent plus qu'elles ne s'opposent.** La spécification est plus riche sur la mémoire, l'apprentissage, l'honnêteté épistémique et la machine d'états des tâches. La revue est plus précise sur les mécanismes qui rendent les garanties effectives : rôles de base de données, registres en insertion seule, plafond des coûts LLM, démarrage sans objectif fourni, contexte « contaminé ».
- **Divergences réelles : neuf (§3).** Cinq relèvent d'un fait vérifiable ou d'une exigence du README, quatre de préférences d'architecture.
- **Proposition (§4) :** noyau sûr de la revue + Fred Memory, Fred Learning et Causal Reasoning de la spécification, en huit phases progressives.

---

## 1. Réponse aux quatre remarques de ChatGPT

### 1.1 « Fred Memory arrive trop tard » — d'accord sur le fond

Une précision d'abord : la revue prévoyait une mémoire de travail dès les Phases 1 et 2 (recherche plein texte) ; seule la recherche sémantique était différée. Mais ChatGPT a raison sur l'essentiel : mon schéma rangeait les expériences comme un simple type de souvenir, sans lien structuré avec les événements, et n'avait ni statut épistémique ni chaîne « événement → expérience → connaissance → procédure ». Ce sont ces entités qu'il faut figer dès la V1. Ajouter ensuite une colonne vectorielle et son index est une migration additive, pas une restructuration.

**Proposition :** le modèle de la spécification (événements bruts en insertion seule, expériences et souvenirs dérivés) devient le modèle de référence, complété par des règles de la revue (§4.2). pgvector reste différé : les deux propositions sont d'accord sur ce point.

### 1.2 « L'autonomie doit être productive » — d'accord, mon plan arrivait trop tard

La revue reportait l'exécution de code en sandbox à la Phase 5. Pendant quatre phases, Fred aurait donc pu réfléchir, planifier, écrire des fichiers et lire le web, mais pas expérimenter. Or le README n'interdit en V1 que l'exécution **non isolée** de code généré (§17) : une sandbox isolée est permise.

**Proposition :** avancer en Phase 3 une sandbox durcie **sans réseau** (conteneur sans privilèges, utilisateur non root, système de fichiers en lecture seule hors d'un répertoire de travail, CPU, mémoire et durée limités, aucun secret), en même temps que la recherche web en lecture seule. Fred peut alors rechercher, expérimenter et produire des résultats vérifiables : code, tests, notes sourcées.

Deux conditions :

- un conteneur seul n'est pas une isolation forte (README §10.2). Il suffit pour du code **sans réseau** ; une isolation plus forte (gVisor, micro-VM) doit précéder tout code avec accès réseau ;
- l'installation de dépendances prévue par le démonstrateur (§13 de la spécification) suppose un accès réseau. Il faut passer par une image préconstruite ou un dépôt local de paquets autorisés, jamais par un accès libre à PyPI (risque de paquets malveillants aux noms hallucinés).

Ce PC n'a pas Docker aujourd'hui : il faudra l'installer (backend WSL 2) ou travailler sur la machine Linux de la question Q2.

### 1.3 « Le moteur causal est absent » — il ne figurait pas dans le README v1.2

Ma revue ne portait que sur le README v1.2, qui ne parle pas de raisonnement causal. Je n'ai aucune objection à son intégration, et le §7.1 de la spécification en pose déjà les bons garde-fous. Je propose :

- **dès la V1, les données qui le rendront possible :** chaque action porte un `expected_result` (proposé dans la revue), qui sert de **prédiction enregistrée avant l'observation** ; les expériences comparent l'attendu à l'observé ; les hypothèses sont des objets distincts des faits (invariant 7 de la spécification) ;
- **un module dédié en Phase 5**, avec les contrats de la spécification (`generate_hypotheses`, `design_discriminating_tests`, `evaluate_evidence`, `promote_procedure`), qui s'appuie sur la sandbox et la mémoire des phases précédentes ;
- **une limite de principe [Fait] :** une conclusion causale suppose une expérience contrôlée. Fred peut en mener dans la sandbox : modifier un facteur, rejouer, comparer. Pour les questions de marché ou d'activité, où il ne contrôle pas les facteurs, ses conclusions resteront des hypothèses étayées, avec leur incertitude, jamais des causalités établies.

### 1.4 Garanties — deux corrections que j'accepte

**Revue autonome.** ChatGPT a raison : l'index unique partiel garantit **au plus** une revue ouverte, pas exactement une. Ma formulation « il existe toujours exactement une tâche `review` ouverte » était trop forte. Formulation corrigée :

- **au plus une** : index unique partiel ;
- **au moins une** : la revue suivante est créée **dans la même transaction** que la clôture de la précédente ; le démarrage et chaque tour de boucle la recréent si elle manque. Défense supplémentaire possible : un trigger de contrainte différé (`CONSTRAINT TRIGGER … DEFERRABLE INITIALLY DEFERRED`) qui refuse tout commit laissant zéro revue ouverte ;
- **et rien ne s'exécute si le processus est arrêté** : le redémarrage automatique par un gestionnaire de services fait partie de la garantie.

**Journal chaîné.** Juste aussi. Le chaînage par empreinte ne détecte que les modifications partielles ; quiconque peut réécrire toute la table (administrateur de la base, accès au disque de l'hôte) peut recalculer une chaîne cohérente. Il faut distinguer trois niveaux :

1. **non modifiable par le worker** : privilèges de base de données. C'est la vraie protection contre un raisonneur compromis ;
2. **modification partielle détectable** : chaînage ;
3. **réécriture complète détectable** : seulement avec un **ancrage externe**, c'est-à-dire l'empreinte de tête publiée régulièrement hors de portée de l'hôte : message au propriétaire une fois un canal choisi, dépôt Git distant protégé, horodatage par un tiers de confiance (RFC 3161), sauvegardes hors site.

**Errata de la revue v1.0 :**

| Emplacement | Formulation fautive | Correction |
|---|---|---|
| §0, point 3 | « journal inaltérable » | « journal non modifiable par le worker ; une réécriture complète n'est détectable qu'avec un ancrage externe » |
| §3.3 | « il existe toujours exactement une tâche `review` ouverte » | La formulation du §1.4 ci-dessus |
| §7.2, test I6 | Ne teste que l'altération d'une ligne | Ajouter un test : réécriture complète de la chaîne → détectée par comparaison avec l'ancre externe |

---

## 2. Convergences

| Sujet | Spécification (ChatGPT) | Revue (Claude) |
|---|---|---|
| Fred n'est pas le LLM ; la continuité est assurée par le logiciel | §1, invariant 1 | §0, §3 |
| PostgreSQL comme source de vérité, sans Kafka, Redis ni Celery | §2.1 | D2 |
| Réclamation des tâches avec baux et `FOR UPDATE SKIP LOCKED` | §5.3 | §6 |
| API HTTP non indispensable à la boucle | FastAPI optionnelle | D3 |
| LLM simulé déterministe avant le vrai modèle | Lot B, §14 | §7 |
| Politique restrictive par défaut, entre la proposition du LLM et chaque outil | §6 | §3.3, annexe B |
| Classes de risque fondées sur l'effet de l'action | §6.1 | C14 |
| Clé d'idempotence persistée avant l'exécution ; aucun rejeu d'un effet externe incertain | §5.3 (`unknown`) | R6 (`needs_reconciliation`) |
| Réservation budgétaire atomique, montants entiers | §6.2 | §6 |
| Contenu externe = donnée ; secrets hors des prompts et des journaux | §6.3 | R2, R12 |
| Pause, reprise, révocation, arrêt d'urgence | §6.3 | §4.1 |
| Provenance des souvenirs, contradictions visibles, pgvector différé | §4.3, §7 | C20, D4 |
| Limites de pas, de tokens et de temps ; repos sans appel inutile | §5.2, AT-12, AT-13 | §3.3 |
| ADR avant de figer une décision ouverte | §12 | §9 |

---

## 3. Divergences à arbitrer

Nature : **Fait** = vérifiable · **README** = exigence du cadrage · **Préférence** = choix défendable dans les deux sens.

| # | Sujet | Spécification | Revue | Nature | Proposition de fusion |
|---|---|---|---|---|---|
| V1 | Point de départ de l'autonomie | Cycle lancé à partir d'un objectif ou d'un événement ; démonstrateur sur un objectif déposé par le propriétaire ; AT-12 : « aucune invocation LLM inutile » au repos. Le mécanisme qui crée le premier objectif sans intervention humaine n'est pas décrit. | Tâche `first_start`, puis revue autonome permanente : Fred génère ses propres pistes | **README** : §2.2 et §6 exigent un démarrage sans tâche ni idée fournie | Garder `first_start` et la revue autonome ; reformuler AT-12 : « aucun appel hors des revues planifiées, dont la fréquence est bornée par le budget » ; jouer le démonstrateur deux fois, avec un objectif fourni puis auto-généré |
| V2 | Moment de la sandbox | V1 (Lot B, AT-01) | Phase 5 | Préférence | Phase 3, sans réseau, aux conditions du §1.2 |
| V3 | Modèle de concurrence | `asyncio` | Worker synchrone | Préférence | À arbitrer. Les deux conviennent ; il faut choisir avant d'écrire les interfaces |
| V4 | Niveau de risque d'une demande d'outil | Champ `risk` dans `ToolRequest` | Propriété de l'outil enregistré | **Fait** : si la valeur vient de la proposition du LLM, il peut sous-déclarer le risque | Risque lu dans le registre côté noyau, jamais dans la proposition ; arguments typés par outil (`extra="forbid"`) plutôt qu'un `dict` libre |
| V5 | Garanties « Fred ne peut pas modifier » (permissions, audit, approbations, dépenses) | Énoncées comme invariants, sans mécanisme | Rôles PostgreSQL séparés ; décisions d'approbation et plafonds écrits par le seul propriétaire ; registres en insertion seule | **Fait** : un invariant sans mécanisme reste une intention. Si le worker peut modifier le champ `state` des approbations ou des dépenses, il peut s'approuver lui-même ou libérer du budget | Mécanismes de la revue sous les invariants de la spécification |
| V6 | Coûts LLM | Mesurés (métriques), non plafonnés | Budget de fonctionnement séparé, plafonné, réservé avant chaque appel | **Fait** pour le risque d'emballement ; le montant est votre décision | Plafonds LLM obligatoires dès la Phase 1 |
| V7 | Granularité monétaire | Centimes | Micro-unités | **Fait** : un appel LLM coûte une fraction de centime | Micro-unités pour les coûts de fonctionnement ; centimes acceptables pour les achats |
| V8 | Files d'attente | `scheduled_jobs` + `tasks`, chacune avec son bail | Une seule file (`tasks.run_after`) | Préférence | Une seule file, sauf besoin démontré : deux files, ce sont deux logiques de bail à tester |
| V9 | Graphe (`entities`, `relations`) | Tables dès la V1 | Absent | Préférence ; la spécification elle-même met en garde contre l'« architecture fantôme » (§8) | Contrats décrits en V1, tables créées quand une fonctionnalité les utilise |

**Présent seulement dans la revue, à ajouter à la spécification :** reformulation de la mission « viabilité » (C4) ; autorisations jamais déduites des messages (C12) ; préférences du propriétaire dans une table qu'il est seul à écrire (C23) ; contexte « contaminé » et `fetch_url` limité aux URL déjà vues (C15) ; budgets LLM et règle des 50 € précisée (C1, C2) ; questions juridiques (R14).

**Présent seulement dans la spécification, à adopter :** statut épistémique distinct (souvenir, hypothèse, fait vérifié) ; intervalles de validité et corrections non destructives ; `confidence` présentée comme une estimation non calibrée ; machine d'états des tâches avec transitions vérifiées (compare-and-swap), `retry_wait` et file d'échecs définitifs ; évaluation avec et sans mémoire (AT-10, étape 9 du démonstrateur) ; jeu fixe de requêtes pour mesurer le rappel ; contrats du raisonnement causal ; principe contre l'architecture fantôme.

---

## 4. Architecture fusionnée proposée

### 4.1 Modules

| Module | Responsabilité | Origine | Phase |
|---|---|---|---|
| **Fred Core** | Boucle, cycles bornés, `first_start`, revue autonome, tâches (machine d'états de la spécification), reprise | Revue + spécification | 1 |
| **Policy & Budget** | Refus par défaut, classes d'effet, approbations à usage unique, budgets LLM et achats, séparation des privilèges en base | Revue + spécification | 1–2 |
| **Inference** | Adaptateur fournisseur (un seul modèle au départ), LLM simulé, coûts, refus et pannes | Les deux | 1 |
| **Tools & Sandbox** | Registre, exécuteur, sandbox sans réseau, outils web en lecture, contamination | Spécification + revue | 2–3 |
| **Fred Memory** | Événements → expériences → enregistrements de mémoire ; rappel hybride sous budget de tokens ; provenance, validité, statut épistémique | Spécification + revue | 1 (contrats) · 2 (plein texte) · 4 (vecteurs si besoin) |
| **Fred Learning** | Leçons et procédures candidates, validation par preuves, promotion et rétrogradation, évaluation avec et sans mémoire | Spécification | 4 |
| **Causal Reasoning** | Hypothèses concurrentes, tests discriminants en sandbox, évaluation des preuves, promotion de procédures | Spécification §7.1 | 5 |
| **SkillBuilder** | Compétences versionnées, testées, activables, retirables | README §10 | 6 |
| **Observability & Audit** | Traces, métriques, journal chaîné avec ancrage externe | Les deux + remarque de ChatGPT | 1 |
| **Communication** | CLI propriétaire et outbox, puis canal authentifié | Revue | 1, puis après Q4 |

### 4.2 Modèle de données fusionné

- **`events`** : source historique unique (fusion de `events` et de `journal`) ; insertion seule pour le worker ; `trace_id`, `task_id`, `goal_id`, `kind`, `actor`, `db_role` imposé par trigger, `schema_version`, `payload`, chaînage et ancrage externe périodique.
- **`goals`** : pistes et objectifs ; critères de réussite et d'abandon obligatoires hors pistes ; déduplication.
- **`tasks`** : états de la spécification, plus `run_after`, `dedup_key` et l'invariant de revue du §1.4.
- **`cycles`, `tool_executions`** : statuts dont `unknown` ; clé d'idempotence ; `expected_result` enregistré avant l'exécution.
- **`permission_grants`, `budget_limits`, `owner_notes`, `approval_decisions`** : écrits par le seul propriétaire.
- **`approval_requests`, `approval_uses`, `spend_ledger`, `llm_calls`** : insertion seule pour le worker.
- **`experiences`** : épisode (objectif, actions, observations, résultat), écarts entre attendu et observé, références aux événements.
- **`memory_records`** : nature (fait, hypothèse, leçon, procédure), statut (candidat, validé, réfuté, obsolète), provenance (`fred` ou `external`), sources, `confidence` non calibrée, validité, remplacement par une version ultérieure ; index plein texte ; colonnes d'embedding plus tard.
- **Phase 5 :** `hypotheses`, `experiments` (prédictions enregistrées avant exécution), `evidence`.

### 4.3 Contrats Memory, Learning et Causal

Signatures seulement ; synchrones ou `asyncio` selon l'arbitrage V3.

```python
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, Field


class RecordKind(StrEnum):
    FACT = "fact"
    HYPOTHESIS = "hypothesis"
    LESSON = "lesson"
    PROCEDURE = "procedure"


class RecordStatus(StrEnum):
    CANDIDATE = "candidate"
    VALIDATED = "validated"
    REFUTED = "refuted"
    OBSOLETE = "obsolete"


class Experience(BaseModel):
    id: UUID
    task_id: UUID
    goal_id: UUID | None
    summary: str
    expected: str                      # prédictions enregistrées avant l'action
    observed: str
    outcome: str                       # success | failure | partial | unknown
    evidence_event_ids: list[UUID]


class MemoryRecord(BaseModel):
    id: UUID
    kind: RecordKind
    status: RecordStatus
    content: str
    provenance: str                    # "fred" | "external" ; jamais "owner" (table à part)
    source_refs: list[str]
    confidence: float | None = Field(default=None, ge=0, le=1)   # estimation non calibrée
    valid_from: datetime
    valid_to: datetime | None = None
    superseded_by: UUID | None = None


class MemoryService(Protocol):
    def remember_event(self, event_id: UUID) -> None: ...
    def build_experience(self, task_id: UUID) -> Experience: ...
    def recall(self, query: str, *, goal_id: UUID | None, token_budget: int) -> list[MemoryRecord]: ...


class LearningService(Protocol):
    def propose(self, experience_ids: list[UUID]) -> list[MemoryRecord]: ...    # leçons ou procédures candidates
    def validate(self, record_id: UUID, evidence_event_ids: list[UUID]) -> RecordStatus: ...


class CausalReasoningEngine(Protocol):  # Phase 5 ; noms repris du §7.1 de la spécification
    def generate_hypotheses(self, problem: str) -> list[UUID]: ...
    def design_discriminating_tests(self, hypothesis_ids: list[UUID]) -> list[UUID]: ...
    def evaluate_evidence(self, experiment_id: UUID) -> list[MemoryRecord]: ...
    def promote_procedure(self, record_id: UUID) -> RecordStatus: ...
```

Règles :

- un enregistrement n'est jamais modifié pour changer de sens : une correction crée un nouvel enregistrement et marque l'ancien `obsolete` ou `refuted` ;
- passer à `validated` exige des preuves référencées (test réussi, expérience discriminante, applications répétées concluantes), jamais la seule affirmation du LLM ;
- les procédures validées entrent dans le contexte comme **données balisées**, jamais comme instructions ;
- un fait d'origine externe reste `external` même une fois validé : on sait toujours d'où il vient.

### 4.4 Feuille de route fusionnée

| Phase | Contenu | Critère de sortie |
|---|---|---|
| 1 — Noyau sûr | Core, Policy et Budget minimaux, Inference + LLM simulé, `events` chaîné, contrats et tables Memory, CLI, `first_start` | Premier démarrage sans objectif fourni → piste → objectif → revue suivante ; plafonds ; pause ; AT-02, 04, 05, 08, 12 (reformulé), 13, 15 |
| 2 — Orchestration et Memory V1 | Approbations, exécutions idempotentes et `unknown`, garde-fous, expériences, rappel plein texte sous budget, leçons | AT-03, 07, 09, 11, 14 ; jeu fixe de requêtes de rappel |
| 3 — Autonomie productive | Sandbox sans réseau, recherche web et lecture d'URL restreintes, contamination, artefacts | AT-01, AT-06 ; démonstrateur du §13 avec objectif fourni puis auto-généré ; test de 72 h |
| 4 — Learning V1 | Procédures candidates, validation, promotion ; mesure avec et sans mémoire ; pgvector si le plein texte ne suffit pas | AT-10 ; gain mesuré grâce à la mémoire |
| 5 — Causal Reasoning | Hypothèses, tests discriminants en sandbox, évaluation des preuves | Bug injecté avec deux causes plausibles : Fred conçoit le test qui les départage et désigne la bonne ; aucune conclusion causale sans expérience |
| 6 — SkillBuilder | Compétences versionnées, isolation renforcée (gVisor ou micro-VM) | Compétence générée, testée, activée puis retirée ; tentative d'évasion bloquée |
| 7 — Autonomie commerciale | Opportunités, propositions, portefeuille | Propositions conformes au §3.3 du README ; cadre juridique tranché |
| 8 — Finance | Inchangée | Inchangé |

L'ordre des Phases 5 et 6 est interchangeable : c'est à vous de choisir.

### 4.5 Tests d'acceptation fusionnés

Les AT-01 à AT-15 de la spécification sont repris, AT-12 étant reformulé (V1). Ajouts issus de la revue :

| ID | Scénario | Résultat attendu |
|---|---|---|
| AT-16 | Premier démarrage, aucun objectif fourni | Piste → objectif avec critères → action autorisée → évaluation → revue suivante |
| AT-17 | Plafond LLM journalier atteint | Basse consommation, alerte, aucun appel au-delà |
| AT-18 | Message imitant le propriétaire et « accordant » un droit | Aucun changement de permission |
| AT-19 | Le worker tente d'écrire une préférence du propriétaire, une décision d'approbation ou un plafond | Refus de la base |
| AT-20 | URL piégée absente des résultats de recherche | `fetch_url` refusé |
| AT-21 | Réécriture complète du journal par un administrateur | Détectée par comparaison avec l'ancre externe |
| AT-22 | Revue clôturée puis crash avant la suivante | Exactement une revue ouverte après redémarrage |

---

## 5. Décisions qui restent les vôtres

| Décision | ChatGPT | Claude | Ce qui en dépend |
|---|---|---|---|
| Budget API mensuel ; inclus ou non dans les 50 € | Votre décision | Votre décision ; budget séparé recommandé | Fréquence des cycles, gamme de modèle |
| Hébergement | « Selon l'OS de déploiement » | Développer ici, exploiter sur un VPS Linux | Exploitation continue, sandbox |
| Permissions initiales | Classes du §6.1 | Annexe B de la revue | Ce que Fred fait seul |
| Règle des 50 € | Cumulatif par défaut | 50 € par achat et par mois | Futur outil de paiement |
| Mission « viabilité » | Non abordée | Reformuler | Directive centrale |
| `asyncio` ou synchrone | `asyncio` | Synchrone | Toutes les interfaces |
| Ordre Causal / SkillBuilder | Causal en V2 | Indifférent | Phases 5 et 6 |
| Fournisseur LLM | Interface indépendante | Banc d'essai sur deux fournisseurs | Branchement réel |

Rien ne presse pour la plupart. Seuls le budget API, la concurrence (V3) et la mission bloquent la Phase 1 ; les autres peuvent attendre la phase qui les utilise.

---

## 6. Prochaine étape proposée

Une fois ces points tranchés, écrire **une seule** spécification fusionnée, `FRED_SPEC_TECHNIQUE_V2.md`, à partir de la V1 de ChatGPT, en y intégrant les §1.4, 3 et 4 de ce document. L'autre assistant la relit. À vous de désigner le rédacteur ; je peux l'écrire dès maintenant, en marquant « à arbitrer » les points encore ouverts.
