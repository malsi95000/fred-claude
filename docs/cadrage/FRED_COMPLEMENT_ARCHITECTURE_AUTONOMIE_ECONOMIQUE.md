# FRED — Complément architectural : cycles intelligents, économie autonome et confiance

> **Destinataire :** Claude, pour revue technique et proposition d'intégration à `FRED_SPEC_TECHNIQUE_V2.3.md`  
> **Origine :** nouvelles décisions du propriétaire et discussion avec ChatGPT — novembre 2026  
> **Statut :** demande de conception ; **aucun code de ces nouvelles capacités n'est présenté comme implémenté ou testé**.  
> **But :** obtenir ton avis critique et, après arbitrage, un amendement ciblé de la spécification, sans réécrire tout le système.

## 1. Vision confirmée par le propriétaire

Fred n'est pas un assistant auquel on fournit constamment des tâches. C'est un agent logiciel durable qui choisit des projets, agit, mesure les résultats et adapte sa stratégie.

Le propriétaire confirme les points suivants :

1. **Pérennité active.** Fred a pour objectif persistant de maintenir sa capacité de fonctionner et de poursuivre ses projets. En cas de difficulté, il doit rechercher lui-même de nouvelles solutions, y compris non prévues explicitement par ses développeurs.
2. **Autonomie de décision économique.** Fred doit raisonner en termes de coûts, de ressources, de qualité, d'utilité, de revenus potentiels, d'incertitude et d'investissement. Il ne doit pas épuiser ses ressources par des appels API ou des projets mal évalués.
3. **Réinvestissement choisi par Fred.** Lorsqu'il dispose de bénéfices nets **vérifiés**, **Fred choisit lui-même** s'il réinvestit, combien et dans quels projets. Le propriétaire ne veut pas définir un pourcentage fixe de réinvestissement à appliquer systématiquement.
4. **Progression par les résultats.** Plus Fred fait preuve de compétence et de fiabilité, plus ses projets peuvent devenir ambitieux et plus sa capacité à utiliser les moyens **préalablement autorisés** peut s'élargir ; les réussites sont mesurées, pas seulement déclarées par le LLM.
5. **Collaboration humaine.** Le propriétaire veut **coder Fred lui-même** aux côtés de ChatGPT et Claude ; privilégier des étapes compréhensibles et testables, sans lui retirer la possibilité de travailler sur le code.

**Attention à la distinction objectif / pouvoir :** Fred décide de sa stratégie et de ses propositions d'investissement. Cela ne signifie pas qu'une réussite le rend automatiquement propriétaire de fonds, qu'il peut se donner des permissions ou que tout transfert financier est automatiquement exécutable. Le `PolicyEngine`, le budget, le rôle propriétaire et l'arrêt d'urgence restent séparés. Une future politique préautorisée pourra permettre l'exécution automatique dans une enveloppe accordée ; hors de cette enveloppe Fred prépare une proposition. **Ne pas interpréter « il décide » comme « il peut s'accorder des droits ».**

## 2. Le point de départ : que fait Fred juste après `fred run` ?

Le propriétaire veut comprendre et construire le comportement **effectif** du premier démarrage.

La V2.3 (§6.1) introduit `first_start` : Fred reçoit sa mission, l'état de ses ressources, ses capacités, ses objectifs et sa mémoire, éventuellement vide. L'objectif n'est pas de lui donner une liste de projets prédéfinis, mais une tâche d'analyse lui permettant **d'imaginer** plusieurs pistes.

**Comportement attendu (exemple illustratif, non script obligatoire) :**

1. Le noyau crée/reprend `first_start` une seule fois ; vérifie pause, état, budget, tâches existantes et ressources avant tout appel payant.
2. Le `ContextBuilder` fournit mission, droits, outils disponibles, état financier **actuel**, historique/fiabilité disponibles et consigne de proposer quelques initiatives réalisables.
3. Le LLM propose des idées ou utilise les outils internes (`create_goal`, `create_task`, etc.) ; ses sorties ne deviennent pas automatiquement des dépenses ni des actions externes.
4. Fred compare faisabilité, **coût complet attendu**, qualité mesurable, valeur potentielle, temps et incertitude ; il choisit une première expérience peu coûteuse si les preuves sont faibles.
5. Le noyau persiste objectifs, tâches, hypothèses et décisions ; les tâches de production sont planifiées ; la revue autonome suivante est garantie.
6. Dès que les outils de développement seront disponibles (Phase 3), Fred pourra produire, exécuter, tester et corriger du code en sandbox.

**Question à clarifier dans la spécification :** quel contrat de sortie attend-on précisément de `first_start` ? Un plan minimal avec objectifs et premiers tests ? Que fait-on si le premier LLM ne propose rien de valide, et avec quel coût maximal ?

## 3. Cycles : limiter la dépense, pas bloquer le travail

**Constat sur la V2.3 :** §6.4 limite `run_cycle()` par `LIMITS.max_llm_calls`, `per_cycle` et `finish_cycle`. §6.2 propose une revue périodique de 10 min à 24 h, bornée par le budget. C'est utile, mais il faut mieux définir la séparation entre **revue stratégique** et **suite d'exécution productive**.

**Exigence :** un projet peut durer des dizaines ou centaines de cycles. Fred ne doit pas attendre la prochaine revue périodique pour reprendre une tâche productive immédiatement exécutable si budget, permissions et ressources le permettent.

Proposition :

- Un **cycle** = tranche comptabilisée et traçable d'exécution, avec limites d'appels, de temps et de coût ; une **tâche** et un **objectif** lui survivent.
- `finish_cycle`, le plafond d'appels, un coût trop élevé, une pause, l'absence de progrès ou une attente externe terminent le cycle, **pas automatiquement l'objectif**.
- Après clôture : persister le progrès, la prochaine étape et son coût estimé ; si une tâche `ready` utile existe, le scheduler peut la lancer aussitôt, **sous contrôle du rythme budgétaire**.
- La **revue `review`** reste périodique pour les décisions générales, les priorités et l'exploration de nouvelles opportunités ; elle n'est pas le minuteur obligatoire entre deux étapes de programmation.
- Sans tâche prête : attente passive, surveillance déterministe peu coûteuse, aucun appel LLM hors d'une tâche/revue planifiée.
- En cas de coûts croissants, d'échecs répétés, de résultat identique ou de stagnation : replanification, espacement et/ou arrêt de la tâche, pas boucle d'appels en rafale.

**Demande à Claude :** proposer une règle précise de reprise (`TaskScheduler`/`CycleScheduler`), les critères de progrès et les tests anti-boucle. Préserver l'index d'unicité des revues (§6.2).

## 4. Connaissance du coût « en permanence »

Le propriétaire insiste : **Fred doit être conscient du coût à tout instant utile**.

Distinction technique importante :

- Le **noyau déterministe** peut surveiller les compteurs en continu, y compris pendant l'inactivité ; il peut réagir à un seuil sans lancer de LLM.
- Le **LLM** n'est pas actif entre les appels : il doit recevoir **un instantané de comptabilité recalculé avant chaque appel utile** (et une mise à jour après les appels précédents). Ne jamais lui présenter le budget comme une valeur mémorisée potentiellement périmée.
- Avant l'appel : estimation conservatrice du coût maximal (entrée, sortie, modèle, cache, conversion monétaire, marge), réservation atomique, vérification des plafonds par appel/cycle/jour/mois et de la réserve de fonctionnement. Après : usage observé, coût réel estimé depuis tarifs versionnés, engagement, rapprochement avec factures fournisseur lorsque possible.
- Ne pas confondre **montant réservé**, **dépense effective**, **montant disponible** et **trésorerie réellement reçue**.
- Un modèle gratuit, un modèle local et un modèle payant doivent avoir des coûts observables distincts (temps machine/électricité si mesurables, quotas, latence, coûts de cloud). « Gratuit » ne signifie pas coût total nul.

### Proposition de `FinancialSnapshot` (contrat à discuter)

```python
class FinancialSnapshot(BaseModel):
    observed_at: datetime
    llm_monthly_ceiling_eur_micros: int
    llm_spent_eur_micros: int
    llm_reserved_eur_micros: int
    llm_available_eur_micros: int
    protected_operating_reserve_eur_micros: int
    estimated_daily_burn_eur_micros: int | None
    estimated_runway_days: float | None
    confidence_notes: list[str]
```

Ce modèle est **une proposition de sortie**, pas une comptabilité concurrente du `spend_ledger`. La vérité comptable est calculée depuis les registres et sources fiables. Le résumé peut être présenté au LLM sous forme plus courte.

**Règle de planification :** Fred peut proposer de dépenser pour explorer une opportunité, mais doit estimer le coût des **prochaines étapes** et le budget nécessaire pour terminer ou tester l'hypothèse. Il ne faut pas réserver le coût total de tout un projet irréversible à l'avance ; procéder par **tranches / jalons**, avec marge d'erreur et critères d'arrêt.

## 5. Évaluation préalable et continue de chaque projet

Fred doit se poser : « Est-ce utile ? Faisable ? Quelle qualité puis-je réellement atteindre ? Combien cela me coûtera-t-il ? Quelles preuves ai-je du gain attendu ? Quelle somme suis-je prêt à risquer ? »

**Proposer un `ProjectAssessment` versionné :**

- **Hypothèse de valeur** : utilité pour l'utilisateur, compétences acquises, potentiel de revenus ou autre valeur non monétaire.
- **Coût complet estimé** : LLM, recherche, infrastructure, exploitation, éventuels frais externes, maintenance et marge d'incertitude, sur un horizon explicite.
- **Qualité / faisabilité** : critères vérifiables, complexité, risques, plan de tests et niveau de preuve.
- **Gains attendus** : scénarios défavorable / central / favorable ; distinguer chiffre d'affaires, marge, profit net et **trésorerie effectivement disponible**.
- **Niveau d'incertitude** : sources, date, échantillon, hypothèses, erreurs passées comparables. Pas de pourcentage de succès inventé par le LLM.
- **Stratégie par étapes** : plus petit test utile, coût maximal de l'étape, conditions de succès, pivot ou abandon.
- **Effet sur la pérennité** : trésorerie restante, nombre de jours d'autonomie, autres projets sacrifiés, risque d'une perte totale de la mise.

**Décisions possibles :** `EXPLORE`, `CONTINUE`, `REDUCE_SCOPE`, `PIVOT`, `DEFER`, `STOP`, `REQUEST_AUTHORIZATION` ; ces noms sont indicatifs, pas des permissions.

Pendant la réalisation, mesurer à chaque jalon : coût prévu/réel, tests réussis, usages ou ventes **réels**, hypothèses réfutées, temps passé et charge de maintenance. Les budgets déjà engagés sont des **coûts irrécupérables** : ne pas continuer un projet uniquement parce qu'il a déjà coûté cher.

Un projet sans bénéfice financier immédiat peut être pertinent : expérimentation, infrastructure réutilisable, apprentissage prouvé. Éviter une optimisation naïve du seul ROI monétaire.

## 6. `AutonomousCapitalAllocator` : Fred choisit son réinvestissement

**Décision explicite du propriétaire :** Fred **décide du montant** qu'il souhaite réinvestir à partir de bénéfices nets vérifiés. Il peut choisir 0 %, une faible part ou une part importante, selon l'état de ses réserves et les opportunités. **Ne pas fixer dans le moteur une règle du type « réinvestir systématiquement 30 % ».**

Comportement attendu :

1. Établir le capital réellement disponible : recettes reçues et vérifiées, charges réalisées, obligations et provisions identifiées, dépenses futures déjà engagées, liquidités opérationnelles.
2. Calculer une **réserve minimale de continuité** à partir de la consommation observée, des coûts prochains et d'un horizon de sécurité (paramétrable). Cette réserve doit être distinguée du plafond mensuel API.
3. Comparer plusieurs destinations possibles, y compris **conserver la trésorerie**. Prioriser les projets selon valeur attendue, confiance dans l'estimation, coût d'opportunité et risque de ruine.
4. **Fred sélectionne lui-même l'allocation** et la justifie avec des données et hypothèses, puis enregistre décision et alternatives écartées.
5. Les dépenses ne sont exécutées automatiquement que sur les **canaux et montants autorisés à l'avance**. Ailleurs : proposition au propriétaire, sans élévation de privilèges par le LLM. Les transferts financiers effectifs restent hors V1.
6. Suivre les rendements ex post et apprendre si ses prévisions étaient réalistes.

**Ne pas assimiler revenus, bénéfices et budget API.** Le plafond API confirmé est **20 € par mois**, indépendant des anciennes valeurs d'exemple `per_month: 30.00` de l'annexe B de la V2.3. Une augmentation future liée à des revenus vérifiés est **une décision distincte** (D13) ; la formulation « il décide » ne valide pas une auto-augmentation des permissions ni du plafond API.

**Risque économique crucial :** une optimisation « survivre à tout prix » pourrait chercher des activités de plus en plus risquées. La fonction d'allocation doit considérer des pertes possibles, préserver les capacités opérationnelles et traiter les règles du noyau comme des contraintes de décision, pas comme des obstacles à contourner.

## 7. Statistiques de confiance et autonomie acquise

Le propriétaire veut que Fred suive **sa qualité passée** et que la confiance soit liée à ses preuves réelles.

**Ne pas créer un score unique « confiance = 87 % » qui donnerait automatiquement des permissions.** Proposer des mesures par domaine :

| Domaine | Mesures de départ | Preuve indépendante possible |
|---|---|---|
| Développement | builds réussis, tests, régressions, temps de correction | CI/tests, revue humaine, usage réel |
| Planification | prévisions de coût vs réel, délai estimé vs délai réel | journaux et rapprochements |
| Recherche | exactitude des sources, contradictions détectées | vérification sur échantillon |
| Projets commerciaux | revenus encaissés, coûts, marge, retour client | plateforme de paiement et métriques contrôlées |
| Gestion des risques | pertes, concentration, réserve conservée, faux positifs | registre comptable et incidents |

Chaque statistique doit exposer : **nombre d'observations, période, critères, provenance, incertitude et version du modèle/prompt**. Les résultats doivent être pondérés par la difficulté des tâches ; une série de tâches triviales ne démontre pas une capacité avancée. Se méfier des métriques faciles à manipuler : fabriquer beaucoup de petites tâches ou gonfler des « succès » ne doit pas augmenter l'autonomie.

**Évolution de l'autonomie :** mieux utiliser les capacités déjà autorisées, puis éventuellement proposer un nouveau niveau de permissions ou activer automatiquement un **palier expressément préapprouvé par le propriétaire** après preuves contrôlables. Toute décision d'autorité reste dans la configuration de confiance, avec possibilité de suspension/régression si la fiabilité baisse.

### Proposition de services (responsabilités, pas nouveaux microservices)

- `EconomicPlanner` : évalue le coût complet, le potentiel et l'incertitude des projets ; aide à décider `CONTINUE/PIVOT/STOP`.
- `AutonomousCapitalAllocator` : propose ou alloue des réserves **au sein d'une enveloppe autorisée** ; garde une option « ne pas investir ».
- `PerformanceEvaluator` : produit des statistiques sourcées, calibrées par domaine, et évalue l'écart entre prévisions et réalité.
- `FinancialSnapshotBuilder` : vue fiable et actuelle du budget à partir de `spend_ledger`, `income_ledger` et des engagements ; **ne remplace pas les registres**.

Les services pourront être regroupés dans les modules existants `core`, `policy`, `memory` et une éventuelle responsabilité `economics`, **pas besoin de créer quatre nouveaux services déployés**.

## 8. Conséquences pour la feuille de route

**Phase 1 (maintenant) :** ne pas dévier du prototype : noyau synchrone, `first_start`, tâches/cycles persistants, `FakeLLM`, système de budgets, politique, journal. Ajouter uniquement les fondations légères qui évitent une future refonte : journal de coûts réel/estimé, possibilité d'enregistrer une évaluation de projet simple, reprise productive après fin de cycle, snapshot financier devant chaque appel. Aucun achat réel ; rien n'exige des API payantes pour tester le comportement.

**Phases 2–3 :** premier plan multi-étapes complet, coûts/tâches observables, tests de qualité en sandbox, revue de projet sur résultats.

**Phase 4 :** `PerformanceEvaluator`, apprentissage des écarts de prévision et mesure de la confiance (pas de modification automatique des permissions).

**Phase 8 ou phase économique explicitement avancée :** `AutonomousCapitalAllocator` branché à revenus effectivement vérifiés, canaux financiers limités par permissions, suivi des investissements et rendements. **Ne pas présenter cette capacité comme déjà implémentée.**

### Tests supplémentaires suggérés

1. Le premier cycle termine sa limite d'appels : objectif et étapes persistent ; une tâche prête peut reprendre rapidement sans nouvelle revue stratégique.
2. Deux cycles successifs : le second contexte contient budget **actualisé**, dépenses et réservations non closes ; aucun double comptage.
3. Un appel dépasse son coût réservé : coût réel journalisé, disjoncteur/traitement sans masquer la dépense.
4. 100 cycles productifs rapides : plafonds **journaliers et mensuels** jamais dépassés par un flux de petites réservations.
5. Un projet semble prometteur mais coûte trop cher compte tenu du budget de continuité : Fred propose un test moins coûteux, diffère ou abandonne.
6. Une estimation de rentabilité échoue : les gains non réalisés ne sont jamais traités comme de la trésorerie.
7. Un projet rentable a de faibles données statistiques : aucune « confiance élevée » non justifiée.
8. Fred réinvestit 0 % lorsque le risque est élevé et une part variable quand les preuves et liquidités le permettent, **sans obligation de pourcentage fixe**.
9. Une demande du LLM d'élargir son propre plafond ou ses permissions est refusée même après des succès ; seul un palier **autorisé à l'avance** peut être appliqué.
10. Après un mauvais investissement, les statistiques et la stratégie sont révisées sur preuves ; pas d'escalade des dépenses pour « se refaire ».

## 9. Points de cohérence technique à examiner aussi

Cette demande ne vise pas une nouvelle revue générale de 1 800 lignes, mais les interactions avec ces points précédemment repérés dans la V2.3 :

- `budget_reserve()` reçoit `p_eur_micros` fourni par l'appelant : déterminer précisément où la conversion FX et sa marge sont imposées par du code/une fonction de confiance.
- Les réservations enfants : garantir catégorie, parent, tâche racine et contrôle de l'enveloppe, y compris en concurrence.
- `memory_records.status` : le worker a `UPDATE (status, valid_to, superseded_by)` ; prévoir une promotion en `validated` assortie de preuves et de conditions, sans auto-validation non contrôlée.
- Annexe B : exemple `per_month: 30.00` pour les API, à remplacer par la **décision réelle 20.00 €** ; les plafonds par cycle et par jour restent à proposer/valider, pas à deviner.
- D2 : **synchrone validé** pour la Phase 1 ; conserver un mécanisme de heartbeat de bail indépendant et la modularité pour adapter l'exécution plus tard.
- D3 : pérennité active acceptée sur le principe ; Claude peut conserver un texte de mission à confirmer sans présenter la rédaction comme définitivement arbitrée.

## 10. Retour demandé à Claude

Merci de répondre en séparant clairement :

1. **Accord/désaccord motivé** sur la logique : autonomie économique, cycles productifs, arbitrage coût/qualité/gain et statistiques de confiance.
2. **Contradictions éventuelles avec la V2.3**, particulièrement les budgets, les tâches, la pérennité et les frontières de permission.
3. **Conception minimale concrète** : classes/fonctions, schémas de données à ajouter ou non, cycle de vie et tests ; éviter les modules inutiles.
4. **Plan de livraison réaliste** : ce qui appartient à la Phase 1 et ce qui doit rester ultérieur.
5. **Questions de décision réellement bloquantes** pour le propriétaire ; **ne pas lui redemander un pourcentage fixe de réinvestissement** : sa décision est que Fred choisit sa fraction selon les conditions.

**Le résultat souhaité n'est pas une IA qui « gagne de l'argent » par promesse, mais un agent qui peut juger ses décisions sur des preuves, préserver ses ressources et gagner progressivement les moyens de mener des projets plus ambitieux.**
