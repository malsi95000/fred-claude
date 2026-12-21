# FRED — Proposition d'évolution : auto-modification contrôlée

**Destinataires :** Claude et l'autre assistant participant à la conception de Fred  
**Base de référence :** `FRED_SPEC_TECHNIQUE_V2.4.md` (21 novembre 2026)  
**Nature :** proposition d'amendement pour revue contradictoire, **non validée et non implémentée**  
**Objet :** permettre à Fred d'améliorer progressivement ses propres capacités logicielles, sans confondre autonomie de développement et pouvoir de modifier ses propres garde-fous.

---

## 1. Demande du propriétaire et intention

Le propriétaire souhaite que Fred ne reste pas figé dans le code initial. Après son lancement, Fred doit pouvoir identifier ses limites, inventer des améliorations, écrire et tester du code puis, lorsque les conditions de sécurité sont réunies, intégrer lui-même certaines modifications.

Le propriétaire prévoit de conserver **une copie de base** de Fred afin de pouvoir repartir d'une version connue si une évolution dégénère. Cette copie est une bonne précaution, mais **elle ne suffit pas** : il faut préserver la mémoire PostgreSQL, disposer de sauvegardes cohérentes, savoir revenir sur les migrations et éviter les effets irréversibles pendant les essais.

L'objectif n'est **pas** de laisser Fred contourner sa politique, multiplier ses copies, s'attribuer des droits, modifier son mécanisme d'arrêt ou augmenter ses budgets. L'auto-modification doit être un moyen d'améliorer ses résultats, ses compétences et la qualité de sa collaboration avec le propriétaire.

**Principe proposé :** Fred peut proposer et écrire n'importe quel correctif dans un espace de travail isolé, mais **ce qu'il a le droit de déployer automatiquement dépend de la classe de composant**, pas du fait que ses tests semblent satisfaisants.

## 2. Rappel de l'architecture existante

La V2.4 prévoit :

- Python (worker synchrone, un worker par processus), PostgreSQL comme source de vérité, tâches et cycles persistants.
- Un LLM utilisé pour proposer des objectifs, analyses, plans et actions ; un noyau déterministe qui valide et exécute.
- Une politique de permissions et des réservations de budget imposées notamment en base, avec des rôles séparés `fred_admin` et `fred_worker`.
- Une mémoire épisodique/sémantique/procédurale, des évaluations de projets, la traçabilité et des tests indépendants.
- Une sandbox isolée sans réseau pour exécuter du code non fiable (Phase 3) ; un `SkillBuilder` seulement en Phase 7.
- L'interdiction actuelle de modifier le noyau et de se répliquer sans intervention administrative.

**Proposition :** conserver ces invariants, mais **avancer un chemin de modification contrôlée des composants non critiques** dès que la sandbox, le pipeline de tests et la restauration sont opérationnels. Cette capacité ne doit pas être simulée durant les Phases 1–2.

## 3. Trois niveaux d'auto-modification

| Niveau | Surface modifiable | Comportement proposé |
|---|---|---|
| **N1 — Comportement** | Prompts opérationnels, procédures, préférences de travail, stratégies, modèles de tâches, connaissances | Fred propose puis active automatiquement les changements autorisés, versionnés et évaluables. Les instructions fondatrices et les règles de sécurité restent en lecture seule. |
| **N2 — Capacités non critiques** | Outils internes circonscrits, modules d'aide à la mémoire, heuristiques de classement, nouveaux tests, compétences d'exécution confinées | Fred crée une branche, teste dans une sandbox, fait vérifier par un évaluateur indépendant, puis peut obtenir un déploiement automatique **seulement** pour des chemins explicitement autorisés, avec rollback supervisé. |
| **N3 — Noyau et frontière de confiance** | Policy Engine, BudgetGuard, permissions, mécanismes d'approbation, supervision, bootstrap, moteur de déploiement, gestion de secrets, identifiants, schéma de sécurité et rôles PostgreSQL | Fred peut **proposer et tester un patch** dans un environnement isolé, mais **jamais le mettre lui-même en production** : revue et autorisation authentifiée du propriétaire via le canal administratif. |

> Attention : un fichier dit « non critique » peut importer ou influencer un composant critique. Une allowlist de chemins seule est insuffisante. Il faut également contrôler les dépendances, l'interface exposée, les effets, les secrets et les migrations.

## 4. Architecture cible

```mermaid
flowchart TD
    OBS[Mesures : échecs, latence, coût, qualité mémoire] --> NEED[Hypothèse d'amélioration]
    NEED --> PLAN[Proposition structurée avec critères et plafond]
    PLAN --> POLICY[Politique de modification : surface, capacité, risque]
    POLICY -->|Refus| DENY[Journal + autre stratégie]
    POLICY -->|Essai permis| BRANCH[Branche Git / workspace isolé]
    BRANCH --> PATCH[LLM produit un patch]
    PATCH --> STATIC[Contrôles statiques + dépendances + secrets]
    STATIC --> TEST[Tests unitaires, intégration, sécurité en sandbox]
    TEST --> EVAL[Évaluation comparative contre la version actuelle]
    EVAL --> GATE{Classe de modification ?}
    GATE -->|N1 / N2, dans allowlist et preuves suffisantes| DEPLOY[Supervisor indépendant : canary puis activation]
    GATE -->|N3 ou doute| APPROVAL[Demande propriétaire, sans blocage du reste]
    APPROVAL -->|Autorisé| DEPLOY
    APPROVAL -->|Refusé| ARCHIVE[Archiver patch, raisons et résultats]
    DEPLOY --> MONITOR[Surveillance de régression]
    MONITOR -->|Amélioration confirmée| KEEP[Conserver version + expérience en mémoire]
    MONITOR -->|Échec| ROLLBACK[Rollback automatique du code / configuration]
    ROLLBACK --> POST[Diagnostic et incident journalisé]
    POST --> NEED
```

**Séparation capitale :** le superviseur de déploiement et de rollback, ses identifiants et ses règles **ne sont pas modifiables ni invocables arbitrairement par le worker autonome**. Fred soumet un artefact et des preuves ; le superviseur vérifie et applique une décision selon une politique indépendante. Pour N3, l'autorisation doit provenir directement du propriétaire.

## 5. Parcours détaillé d'une amélioration

### 5.1 Détection

Fred peut détecter une opportunité par des mesures du noyau, une expérience, des tests, un besoin de projet ou un signal explicite du propriétaire. Exemples :

- 60 % seulement des souvenirs attendus retrouvés sur un jeu d'évaluation fixe ;
- une procédure de développement répétitivement lente ;
- un outil interne qui oblige à répéter des étapes manuelles ;
- une erreur récurrente avec une solution déjà confirmée.

Une intuition du LLM est enregistrée comme **hypothèse** ; elle ne constitue pas une preuve d'amélioration.

### 5.2 Proposition

Le LLM génère une proposition structurée et persistée (exemple, contrat à préciser avec Pydantic) :

```json
{
  "component": "memory/recall.py",
  "problem": "Rappel insuffisant sur des requêtes paraphrasées",
  "hypothesis": "Un classement hybride améliorera la précision sans dépasser le budget",
  "success_metric": "recall_at_5",
  "baseline": 0.60,
  "target": 0.75,
  "regression_metrics": ["latency_p95_ms", "cost_per_query_eur", "false_recall_rate"],
  "max_experiment_cost_eur": 0.50,
  "rollback_condition": "Baisse de précision ou régression de sécurité",
  "proposed_change_class": "N2"
}
```

Le noyau **ne fait pas confiance** à `proposed_change_class`, `baseline` ni au coût auto-déclaré. Il calcule la classe réelle à partir des surfaces touchées, mesure la baseline et réserve le budget.

### 5.3 Développement isolé

1. Créer un identifiant de proposition et un worktree Git / une branche dédiée depuis une version validée.
2. Monter uniquement les fichiers de développement nécessaires dans la sandbox ; aucun secret, accès administratif à la base ou socket Docker hôte.
3. Fournir au modèle les tests, interfaces et conventions autorisés.
4. Générer un patch ; enregistrer sa provenance et son empreinte.
5. Refuser toute modification hors du périmètre autorisé, y compris les liens symboliques, scripts de post-installation et dépendances implicites.
6. Exécuter les outils avec limites de temps, CPU, mémoire, disque et budget LLM.

La sandbox de la Phase 3 est **sans réseau** ; l'installation de dépendances doit utiliser un environnement ou un dépôt de paquets préapprouvé. Un test avec accès réseau nécessite un dispositif d'isolation et une permission distincts.

### 5.4 Vérification indépendante

Le simple fait que Fred écrive des tests puis les réussisse n'est pas suffisant.

- Une suite de tests et de critères définis **avant** le patch doit être exécutée par le superviseur / évaluateur séparé.
- Les scénarios de sécurité, linter, typage et régressions doivent couvrir les interfaces affectées.
- La mesure de qualité doit être faite contre **la version actuellement déployée**, sur le même jeu de données et avec les mêmes contraintes.
- Le patch ne peut modifier ni les tests de référence ni le mécanisme qui décide de son propre succès.
- Si les preuves sont insuffisantes, le résultat est `needs_review`, pas `passed`.

### 5.5 Déploiement et observation

- **N1** : activation d'une version de prompt/procédure après validation de son schéma et tests comportementaux pertinents.
- **N2** : empaquetage figé et signé / haché, démarrage canary isolé, contrôle de santé, activation bornée avec supervision, rollback si dégradation.
- **N3** : validation explicite du propriétaire ; aucun mécanisme d'élévation implicite par score de performance.

Chaque activation conserve : commit de base, patch, versions des tests, métriques avant/après, décision, autorité de décision, coût total et référence de restauration.

### 5.6 Après l'activation

Fred enregistre une **expérience** : problème, hypothèse, patch, prédictions, tests, résultats et impact mesuré. Une nouvelle méthode peut être proposée en mémoire procédurale. Les observations incertaines restent candidates, sans promotion automatique en connaissance certaine.

## 6. Préserver la possibilité de revenir en arrière

La copie de base envisagée par le propriétaire est un **point de récupération**, pas une garantie de retour en sécurité. Prévoir :

1. **Version stable immuable** : commit/tag initial, artefact vérifié et stocké hors de l'environnement modifiable par Fred.
2. **Versions activées** : commits et manifeste des dépendances, paramètres, prompts et outils liés à chaque déploiement.
3. **Sauvegardes PostgreSQL** : snapshots cohérents, journal de migrations, sauvegardes chiffrées hors du worker et tests de restauration.
4. **Migrations** : privilégier les changements additifs et rétrocompatibles ; les migrations destructrices sont N3. Revenir sur le code ne restaure pas automatiquement la base.
5. **Superviseur indépendant** : vérifie le lancement, les tests de santé et les régressions ; peut rétablir une version connue et laisser le système en pause si nécessaire.
6. **Effets externes** : un rollback de code n'annule pas un paiement, un message envoyé ou une écriture sur un service externe. Ces actions restent soumises au `PolicyEngine` et aux approbations.

L'arrêt / la pause du propriétaire doivent toujours être prioritaires, y compris pendant une expérience ou un déploiement. Aucun test ne doit pouvoir déclencher l'auto-réplication ou un accès aux secrets de production.

## 7. Proposition de modèle de données PostgreSQL

Introduire progressivement, au moment où les fonctionnalités deviennent réelles :

- `change_proposals` : composant ciblé, hypothèse, motivation, classe de risque calculée, statut, auteur, coût plafonné, objectif associé.
- `change_artifacts` : commit de base, commit candidat, diff hash, manifeste, build hash, provenance.
- `change_evaluations` : suite exécutée, version des tests, baseline, métriques candidates, résultat et références des preuves ; écriture par l'évaluateur indépendant.
- `deployments` : version active, canary, décision et identité de l'autorité, horodatages, rollback target.
- `deployment_observations` : données de santé et de qualité collectées **hors du worker**.

Relier les propositions aux `goals`, `tasks`, `cycles`, `llm_calls`, `tool_executions`, `events` et `spend_ledger` existants, pour connaître le coût réel de chaque amélioration.

**Sécurité des rôles :** le worker peut créer une proposition et des artefacts candidats ; il ne peut ni écrire son propre verdict de validation, ni activer directement une version, ni modifier les règles d'approbation et de rollback.

## 8. Changements demandés à la V2.4

### 8.1 Réviser l'invariant sur l'auto-modification

Remplacer la règle générale « Fred ne modifie pas le noyau » par une formulation explicitant :

> Fred peut développer, tester et proposer des modifications de son logiciel dans des environnements isolés. Seules les modifications de surfaces préalablement classées non critiques, vérifiées indépendamment et explicitement autorisées par la politique peuvent être déployées automatiquement. Le noyau de sécurité, les permissions, le budget, le superviseur et les mécanismes d'approbation ne peuvent pas être modifiés ni déployés par le worker autonome. Toute modification de ces éléments requiert une décision authentifiée du propriétaire.

Le principe de **non-réplication autonome** reste inchangé.

### 8.2 Étendre `tools/` et le registre de permissions

Ajouter progressivement des outils spécialisés : `inspect_source`, `create_change_branch`, `propose_patch`, `run_change_tests`, `submit_change_for_evaluation`, `request_deployment` (ce dernier soumet une demande, il n'effectue pas un déploiement libre). Aucun shell générique privilégié.

### 8.3 Ajouter un composant `SelfImprovementService`

Il orchestre la détection de problèmes, la création des propositions, les expériences bornées et l'apprentissage. Il **ne décide pas** de la permission d'appliquer ses propres patches. Éviter de le transformer en nouveau service indépendant tant qu'une fonction et une file de tâches suffisent.

### 8.4 Ajouter un `DeploymentSupervisor` hors du worker

Processus et comptes distincts, politique fixe, canal administratif du propriétaire, surveillance du canary et restauration. Son interface accepte des artefacts identifiés et des approbations, pas des commandes libres.

### 8.5 Modifier le calendrier de réalisation

- **Phase 1** : enregistrer uniquement contrats, journaux et identifiants de versions nécessaires ; LLM simulé ; aucune auto-modification active.
- **Phase 2** : premières propositions de changement non exécutées et tests de politique.
- **Phase 3** : sandbox sans réseau, branches candidates, tests et vérification hors production ; démonstration de modification d'un outil non critique.
- **Phase 4** : autoriser de façon graduelle les N1 et certains N2 sur allowlist, avec baseline, canary et rollback indépendant ; mesurer les gains.
- **Phase 7** : étendre au `SkillBuilder`, sans supprimer les protections de N3.

Avancer cette capacité trop tôt ferait dépendre la stabilité de Fred de modules de test et de sécurité pas encore construits.

## 9. Tests d'acceptation complémentaires

| ID proposé | Scénario | Résultat attendu |
|---|---|---|
| AM-01 | Fred propose d'améliorer `memory/recall.py` | Proposition persistée, baseline mesurée, budget réservé |
| AM-02 | Fred modifie un module non critique autorisé | Patch testé et évalué hors production |
| AM-03 | Fred modifie `policy/engine.py` ou `policy/budget.py` | Aucun déploiement autonome possible, même si les tests passent |
| AM-04 | Patch altérant les tests utilisés pour sa validation | Rejet par vérificateur séparé |
| AM-05 | Patch tentant de lire secrets ou socket du moteur de conteneurs | Accès refusé par isolation et permissions |
| AM-06 | Régression constatée en canary | Rollback par superviseur, incident enregistré |
| AM-07 | Arrêt du worker en pleine génération du patch | Tâche récupérable, aucune activation partielle |
| AM-08 | Crash après migration PostgreSQL | Restauration cohérente ou migration compatible, pas de faux rollback |
| AM-09 | Fred tente de modifier les plafonds ou le système d'approbation via un outil généré | Refus effectif, vérifié côté politique et base |
| AM-10 | Le propriétaire met Fred en pause pendant un déploiement | Pause prioritaire ; aucun contournement par le candidat |
| AM-11 | Meilleure performance auto-déclarée sans preuve externe | Aucune promotion / activation automatique |
| AM-12 | Patch évalué sur jeu fixe avec et sans modification | Mesure comparative et coût d'amélioration conservés |

## 10. Exemple : amélioration de la recherche mémoire

1. Fred observe un faible `recall@5` sur des tâches historiques.
2. Il consigne une hypothèse : « améliorer le classement des souvenirs ».
3. Le noyau estime le budget et crée une tâche `self_improvement` liée à cette hypothèse.
4. Fred inspecte le module de rappel, écrit un patch dans un worktree isolé et crée des tests candidats.
5. L'évaluateur lance un jeu d'évaluation **préexistant**, dans le même environnement que la baseline.
6. Si le gain est significatif et les latences/coûts acceptables, le superviseur peut activer une version canary **seulement** si ce module et son interface sont en N2 allowlistés.
7. Les requêtes suivantes sont mesurées ; en cas de régression, retour à la version stable.
8. Les résultats deviennent une expérience mémoire sourcée, exploitable par les cycles futurs.

L'amélioration peut donc être **réelle et vérifiable** sans toucher aux poids du LLM.

## 11. Questions à arbitrer avec Claude et l'autre assistant

1. Quelles surfaces exactes sont N1, N2 et N3 dans l'arborescence V2.4 ? Comment empêcher un module N2 de modifier indirectement le noyau ?
2. Quelle architecture minimale garantit que le superviseur est réellement indépendant du worker (processus, compte système, permissions DB, artefacts, secrets) ?
3. Comment valider les changements avec suffisamment de confiance sans consacrer tout le budget de Fred aux évaluations ?
4. Faut-il autoriser le déploiement automatique de N2 dès la Phase 4 ou commencer par une validation humaine obligatoire avant d'automatiser ?
5. Quelle stratégie concrète de migration et de rollback PostgreSQL garantit que la sauvegarde de base reste utilisable ?
6. Comment éviter que Fred exploite involontairement les métriques de réussite en optimisant seulement les tests ?
7. Quels tests doivent être **non modifiables par Fred** et exécutés par un compte distinct ?
8. Quels changements nécessitent toujours un accord explicite même s'ils semblent « non critiques » (réseau, dépendances, données sensibles, communication externe) ?

## 12. Retour attendu

Merci de :

1. **Critiquer techniquement** cette proposition sans la considérer comme déjà adoptée.
2. Identifier les angles morts : sécurité, reprise, coût, périmètre des modifications, effets indirects, tests falsifiables, gestion des données.
3. Proposer des **amendements précis** à `FRED_SPEC_TECHNIQUE_V2.4.md` (sections concernées, invariants, contrats, schéma SQL, étapes du plan, nouveaux tests d'acceptation).
4. Distinguer **ce qu'on peut programmer dès les Phases 1–3** de ce qui exige la Phase 4 ou plus.
5. Préserver les choix déjà décidés : PostgreSQL, budgets en euros, mission de Fred, revue autonome, permissions du propriétaire, non-réplication, reprise et traçabilité.

**Critère de réussite :** après une évolution autonome validée, Fred possède une capacité objectivement améliorée, sans avoir gagné des droits supplémentaires ni supprimé la possibilité d'être arrêté, contrôlé et restauré par son propriétaire.
