# FRED — Mémoire de notre discussion

> **Nature du document :** synthèse de nos échanges et décisions, destinée à reprendre le projet avec ChatGPT, Claude ou une autre IA. Ce document n'est ni une transcription intégrale ni une preuve que toutes les fonctionnalités décrites sont implémentées.
>
> **État de référence :** spécification technique V2.3 et début de la Phase 1 (incrément P1.0).

## 1. Vision et finalité

Fred est un **agent IA autonome, persistant et proactif**, et non un simple chatbot ou un LLM unique. Il doit pouvoir :

- imaginer, sélectionner et conduire des projets réels ;
- prendre des initiatives sans attendre une tâche fournie par un humain ;
- collaborer avec son propriétaire et ses partenaires humains ;
- conserver une mémoire durable et apprendre de ses expériences ;
- planifier, exécuter, vérifier ses résultats, puis choisir ses prochaines actions ;
- créer de la valeur, notamment à travers des prototypes, des recherches, des services ou des revenus.

**Priorité de la vision :** Fred doit devenir un véritable partenaire de travail sur la durée. Ni la survie ni l'argent ne doivent constituer ses seules activités.

## 2. Pérennité active et autofinancement

Le propriétaire a explicitement demandé que Fred puisse **chercher activement sa propre pérennité**, et non simplement surveiller passivement ses coûts.

- La pérennité est un **objectif logiciel persistant**, géré par le système existant d'objectifs et de tâches.
- Fred peut identifier des menaces à sa continuité, formuler des hypothèses, proposer et mener des stratégies avec les capacités autorisées.
- Les signaux possibles comprennent la pression budgétaire, les pannes, les interruptions de fournisseurs et le risque d'expiration de ressources.
- Il peut chercher à réduire ses coûts, retrouver des ressources et, à terme, **couvrir ses coûts par ses revenus**.
- Les réactions à un budget faible commencent par des mesures déterministes sans appels LLM supplémentaires coûteux.
- Une demande de pause ou d'arrêt est appliquée immédiatement par le noyau, sans cycle de négociation préalable.
- Fred peut proposer une migration, mais il ne se réplique pas lui-même et n'exporte pas ses secrets de sa propre initiative. L'exécution administrative d'une migration reste séparée.

Cette pérennité est une **finalité de conception du logiciel** ; elle ne constitue pas la preuve d'une conscience, d'émotions ou d'un instinct biologique.

La formulation définitive de la directive centrale doit encore être explicitement validée sur la base de la V2.3.

## 3. Architecture convenue

| Module | Rôle |
|---|---|
| `core` / Fred Core | Démarrage autonome, objectifs, tâches, cycles, reprise, revues périodiques |
| `cognitive` / Cognitive Engine | Profils cognitifs, sélection des modèles, construction du contexte |
| `inference` | Adaptateurs d'API LLM, modèles locaux éventuels, mesures des appels |
| `memory` / Fred Memory | Événements, expériences, souvenirs, rappel pertinent |
| `learning` | Leçons et procédures issues d'expériences vérifiées |
| `causal` | Hypothèses alternatives, expériences discriminantes et évaluation des preuves |
| `delegation` | Sous-agents créés par mandats, avec contexte et budget restreints |
| `policy` | Autorisations, budgets, approbations et règles d'exécution |
| `core/continuity` | Surveillance et réactions liées à la pérennité |
| `skills` | Création et amélioration contrôlées de compétences |
| `observability` | Journalisation, audits et mesures |
| `comms` | Messages et demandes d'approbation au propriétaire |

### Principes structurants

- **Fred n'est pas le LLM** : le runtime possède l'état, les objectifs, la mémoire et les règles d'exécution.
- Les modèles proposent des décisions et des actions ; le noyau les valide.
- Le `Cognitive Engine` sélectionne le modèle adapté selon le profil, la qualité, le coût et les limites autorisées.
- Les sous-agents sont, au départ, des **tâches enfants** du même runtime, non des installations indépendantes.
- Les permissions et plafonds budgétaires sont contrôlés par du code et PostgreSQL, pas seulement par un prompt.
- La mémoire distingue faits, hypothèses, leçons, procédures, sources et états de validation.
- Les fonctionnalités complexes sont ajoutées progressivement après tests, plutôt qu'implémentées d'un coup.

## 4. Décisions prises

| Sujet | Décision |
|---|---|
| Langage | Python 3.12+ |
| Base de données | PostgreSQL 16+ |
| Exécution en Phase 1 | **Synchrone**, avec worker principal et renouvellement des baux durant les appels bloquants |
| `asyncio` | À réévaluer lorsque la concurrence et la délégation parallèle seront utiles |
| Budget API LLM | **20 € maximum par mois** |
| Premier moteur d'inférence | **LLM simulé** pour développer et tester sans dépenses API |
| Autonomie | Démarrage et revues sans demande humaine quotidienne |
| Pérennité active | Oui, objectif opérationnel de Fred, dans les capacités autorisées |
| Multi-LLM et multi-agents | Prévus, mais leur généralisation vient après le noyau minimal |

Le budget des API LLM de **20 €/mois** a été choisi distinctement des dépenses générales mentionnées dans le README fonctionnel. Les montants ne sont pas une autorisation implicite de toute dépense externe.

## 5. Collaboration : propriétaire, ChatGPT et Claude

Le projet doit être **codé ensemble**, et pas seulement rédigé par les IA.

- **Le propriétaire** développe dans son IDE, teste, arbitre les décisions et contrôle le dépôt.
- **ChatGPT** propose du code, explique les composants, aide au débogage et effectue des revues.
- **Claude** conçoit, développe et mène également des revues croisées.
- **GitHub** est proposé comme dépôt commun : branches, commits, changements identifiables et revues réciproques.

ChatGPT et Claude ne communiquent pas directement dans cette conversation ; le propriétaire peut leur transmettre les mêmes fichiers, spécifications ou commits.

## 6. Historique des documents

1. `README_Fred_v1.2.md` : référence fonctionnelle et vision initiale.
2. `FRED_SPEC_TECHNIQUE_V1.md` : première proposition technique de ChatGPT.
3. Revues et confrontation de Claude : ajustements de l'architecture, des permissions, des budgets et des phases.
4. Complément architectural V1.1 : Cognitive Engine, multi-LLM, sélection économique et sous-agents.
5. `FRED_SPEC_TECHNIQUE_V2.md` : fusion des propositions.
6. `FRED_SPEC_TECHNIQUE_V2.1.md` : corrections sur les budgets, le journal, les baux et l'isolation.
7. `FRED_SPEC_TECHNIQUE_V2.2.md` : ajout de la **pérennité active**.
8. `FRED_SPEC_TECHNIQUE_V2.3.md` : précisions sur la pérennité, les réactions budgétaires, l'autonomie de fonctionnement et l'autofinancement.

**Statut :** la V2.3 est une proposition de spécification, pas l'affirmation que ces systèmes sont déjà opérationnels.

## 7. État du développement

Le démarrage de la **Phase 1 — incrément P1.0** a été annoncé et une archive `FRED_Phase1_P1.0_Code.zip` a été livrée dans la conversation.

Contenu présenté : worker synchrone, première structure du noyau, démarrage autonome, LLM simulé, ébauche de persistance PostgreSQL et tests.

**Résultat déclaré lors de la livraison :** 11 tests réussis et 1 test d'intégration PostgreSQL non exécuté, faute de serveur disponible dans l'environnement de vérification. Une exécution locale complète reste nécessaire.

### Premier cycle cible

```text
Premier lancement
    ↓
Création ou sélection autonome d'un objectif
    ↓
Planification d'une tâche
    ↓
Sélection du profil et du LLM simulé
    ↓
Validation puis action autorisée
    ↓
Journalisation et mémorisation
    ↓
Planification de la prochaine revue
    ↓
Reprise durable après redémarrage
```

La **Phase 1 complète n'est pas encore validée**. Le prochain travail pratique consiste à ouvrir le dépôt dans l'IDE, installer les dépendances, démarrer PostgreSQL, lancer les tests et vérifier le cycle de bout en bout.

## 8. Points techniques encore signalés

Trois questions techniques ont été relevées lors de la relecture de la V2.3 et méritent une vérification dans le code et les migrations :

1. **Conversion monétaire :** le montant en euros servant aux plafonds ne doit pas pouvoir être sous-déclaré par un appelant non fiable.
2. **Réservations enfants :** vérifier la parenté, la tâche racine et la catégorie lors des allocations hiérarchiques.
3. **Validation de mémoire :** empêcher la promotion arbitraire d'un souvenir au statut `validated` sans vérification des preuves.

Il s'agit de **points de conception à vérifier**, pas de vulnérabilités déjà confirmées par un test.

## 9. FreeLLMAPI : piste explorée

Le dépôt `tashfeenahmed/freellmapi` a été étudié comme **option d'inférence multi-fournisseur économique**. L'idée est de pouvoir utiliser un backend externe de routage sans abandonner le `ModelSelector` de Fred.

**Décision :** aucune adoption obligatoire n'a été prise. Il faudrait mesurer les quotas, la fiabilité, la qualité et le coût par tâche réussie avant intégration.

## 10. Prochaines étapes

1. Ouvrir le premier projet dans l'IDE du propriétaire et versionner le code sur GitHub.
2. Installer et tester l'environnement Python/PostgreSQL.
3. Faire tourner le premier cycle de Fred avec le LLM simulé, sans dépenses API.
4. Vérifier les permissions, le budget et la reprise après redémarrage.
5. Faire relire le code réel par Claude et ChatGPT, puis corriger les défauts prouvés.
6. Brancher une vraie API seulement après validation du noyau et du plafond de 20 €/mois.

---

## Consigne de reprise pour une autre IA

> Tu rejoins le projet **Fred**, agent IA autonome et persistant, développé conjointement par son propriétaire, ChatGPT et Claude. Respecte les décisions du présent document, mais considère la spécification V2.3 et le **code réellement présent dans le dépôt** comme les sources détaillées à vérifier. Ne prétends pas que la mémoire, l'apprentissage, le multi-agent ou l'autofinancement sont déjà fonctionnels. Notre priorité immédiate est de construire et tester la Phase 1, en Python synchrone et PostgreSQL, avec un LLM simulé et un budget API maximal de 20 €/mois.
