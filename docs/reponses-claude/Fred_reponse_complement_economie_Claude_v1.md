# FRED — Réponse au complément « cycles intelligents, économie autonome et confiance »

> **De :** Claude · **Pour :** le propriétaire, puis ChatGPT · **Date :** 21 novembre 2026
> **Base :** `FRED_SPEC_TECHNIQUE_V2.3.md`, version 2.3.1
> **Statut :** revue de conception. Aucun code n'a été écrit, exécuté ni testé ; les noms de tables, de fonctions et de tests sont des propositions.
> **Suite :** après arbitrage du propriétaire, un amendement ciblé (V2.4), sans réécriture.
> **Notation :** [Fait] vérifiable dans la V2.3.1 ou dans le complément ; [Avis] jugement de Claude, à arbitrer.

## 0. En bref

1. **Accord sur le fond.** Raisonner en coût complet, avancer par tranches, ignorer les coûts irrécupérables, ne pas inventer de probabilités, mesurer la confiance par domaine : c'est juste, et compatible avec la V2.3.1.
2. **Deux corrections de faits.** L'annexe B de la V2.3.1 indique déjà 20 € par mois pour l'API LLM : la valeur de 30 € venait d'une version antérieure. D3 n'est plus ouverte : le propriétaire a validé le texte de mission le 20 novembre 2026 (§1.2).
3. **Les points techniques du §9 du complément sont fondés.** J'y ajoute quatre erreurs de la V2.3.1 trouvées en relisant (§2) : `per_cycle` n'est pas contrôlé par la base ; une revue échue peut être affamée par les tâches de production ; la transition « fin de cycle, travail restant » manque ; le résumé budgétaire se trouve dans la partie du prompt mise en cache.
4. **Une condition centrale.** Tout ce qui élargit l'autonomie (paliers, plafonds) doit reposer sur des preuves que le worker ne peut pas écrire lui-même. Sinon, l'invariant 3 (§1.4 de la V2.3.1) ne tient plus.
5. **Phase 1 : peu d'ajouts**, rangés pour l'essentiel dans les étapes 5 à 7 du parcours que suit le propriétaire (§4).
6. **Aucune décision du propriétaire n'est bloquante pour la phase 1.** Quelques valeurs de configuration sont à valider avant le branchement d'un vrai LLM, en même temps que D6 (§5).

## 1. Accord et désaccords motivés

### 1.1 Autonomie économique

**Accord.** [Avis] Que Fred choisisse sa stratégie, ses projets et la part de ses bénéfices qu'il réinvestit est compatible avec la V2.3.1, à la condition que le complément pose lui-même : choisir l'usage d'une marge n'est pas fixer la marge. Je propose de séparer deux niveaux :

- **la limite** : le plafond appliqué par `budget_reserve`, calculé par la base à partir des règles du propriétaire et de données vérifiées (`income_ledger`, alimenté par le propriétaire ou par un connecteur, jamais par le worker) ;
- **l'allocation** : la décision de Fred d'utiliser 0 %, une partie ou la totalité de cette marge, et pour quels projets. Elle est enregistrée avec les alternatives écartées, dont « conserver », et ne modifie aucun plafond.

Ainsi, « Fred décide » ne contredit pas l'invariant 3 (aucune sortie du LLM ne relève un plafond), et aucun pourcentage de réinvestissement n'est imposé.

**Un risque, et trois règles pour y répondre.** [Avis] Le complément le signale (§6, « risque économique crucial ») : un agent qui poursuit sa pérennité, choisit son réinvestissement et se juge sur ses résultats peut glisser vers des paris de plus en plus risqués, ou vers des métriques faciles. Trois règles concrètes, qui ne sont pas des pourcentages :

1. la réserve de fonctionnement n'est jamais allouable à un projet (§3.3) ;
2. après une tranche ratée, la tranche suivante d'un même projet ne peut pas être plus grosse sans tranche réussie entre-temps : pas de « quitte ou double » (Phase 2, §3.6) ;
3. les preuves qui élargissent l'autonomie viennent de sources que le worker ne peut pas écrire (§1.4).

### 1.2 Cycles productifs

**Accord.** [Fait] La V2.3.1 permet déjà de reprendre une tâche prête sans attendre la revue : la réclamation (§5.3) prend toute tâche `ready` dont l'échéance est passée. Il manque ce que le complément pointe : un rythme de dépense, une définition du progrès et des règles anti-boucle (§3.3 et §3.4).

**Nuance.** [Avis] Le noyau ne sait pas juger qu'une tâche est « utile ». L'utilité se décide à la planification et se réexamine à des points de contrôle ; le noyau applique l'ordre de priorité, le rythme budgétaire et les règles de stagnation.

**Angle mort.** [Fait] Une revue est créée en priorité 40 (§5.3), une tâche de production en 50 par défaut. Avec une reprise immédiate, la revue risque de ne jamais être servie. Une revue échue doit passer en premier (§3.3, règle 1).

### 1.3 Arbitrage entre coût, qualité et gain

**Accord** sur l'évaluation préalable et continue, les scénarios plutôt que les probabilités, les coûts irrécupérables et la valeur non monétaire.

**Précision.** [Avis] Les tests doivent séparer deux choses que le complément mêle :

- **les garanties du noyau** : un gain non réalisé ne devient jamais de la trésorerie, une tranche ne dépasse pas son plafond, Fred ne relève jamais un plafond. Elles se testent avec le LLM simulé, dans les tests d'acceptation ;
- **la qualité du jugement** : Fred propose-t-il un test moins cher ? Évite-t-il de « se refaire » ? Elle dépend du modèle et ne se mesure qu'avec un vrai LLM, dans la suite d'évaluation (`tests/evaluations`, lancée à la main, budget plafonné).

Les tests 5, 8 et 10 du complément relèvent des deux : je les coupe en deux au §4.

### 1.4 Statistiques de confiance

**Accord** : mesures par domaine, avec nombre d'observations, période, critères, provenance, incertitude, version du modèle et du prompt ; pas de score unique.

**Condition.** [Fait] Dans la V2.3.1, presque tout ce qui décrit le travail de Fred est écrit par le worker (`tool_executions`, `experiences`, `llm_calls`, `events`) : c'est le témoignage de Fred sur lui-même. [Avis] Ces données suffisent pour apprendre et pour informer le propriétaire, pas pour élargir l'autonomie. Un palier ne peut s'appuyer que sur des preuves que le worker ne peut pas écrire : `income_ledger` (connecteur), décisions et retours du propriétaire, ou un évaluateur exécuté hors du worker avec son propre rôle de base (à concevoir en Phase 4). Tant que ces sources n'existent pas, chaque palier demande la confirmation du propriétaire (`fred grant`).

**Mesures proposées (Phase 4) :**

- taux de réussite avec un intervalle (Wilson ou loi bêta), jamais un pourcentage nu ;
- calibration des coûts et des délais : rapport réel ÷ estimé, médiane et dispersion ;
- ne comptent que les tâches dont les critères ont été fixés avant la première exécution et vérifiés par le noyau, le propriétaire ou un connecteur : fabriquer de petites tâches ne rapporte rien ;
- difficulté : des indicateurs observables (taille de la tranche, nombre de cycles, vérification indépendante) et des résultats présentés par catégorie, plutôt qu'une note de difficulté donnée par le LLM.

## 2. Contradictions et erreurs dans la V2.3.1

Chaque constat est un [Fait] vérifiable dans la V2.3.1 ; les corrections sont des propositions.

| # | Section | Constat | Correction proposée | Relevé par | Phase |
|---|---|---|---|---|---|
| 1 | §6.7 `budget_rules` | L'indexation porte sur X % du chiffre d'affaires vérifié : elle ignore les coûts et peut se lire comme un taux de réinvestissement fixe, alors qu'elle fixe un plafond et non une dépense obligatoire | Base : bénéfice net vérifié (revenus vérifiés − dépenses du registre − provisions). La règle fixe la limite ; l'allocation reste à Fred (§1.1). D13 reformulée (§5) | Claude, d'après la décision du propriétaire | 8 ou D14 |
| 2 | §5.6 `budget_reserve` | La fonction reçoit `p_eur_micros`, calculé par l'appelant : la conversion et la marge échappent au code de confiance | Conversion et marge dans la fonction (§3.7) | ChatGPT | 1 |
| 3 | §5.6 | La taille d'une enveloppe de cycle n'est pas vérifiée : un worker défaillant peut l'ouvrir au-dessus de `per_cycle` | Type de réservation ; enveloppe de cycle ≤ `per_cycle` ; appel LLM toujours enfant d'une enveloppe (§3.7) | Claude (erratum) | 1 |
| 4 | §5.6 | Pour un enfant, ni la catégorie ni l'arbre de tâches ne sont vérifiés : un enfant d'une autre catégorie échapperait aux plafonds de la sienne (par exemple `per_tx` des achats) | Même catégorie que le parent ; tâche dans l'arbre du parent ; parent de type enveloppe (§3.7) | ChatGPT ; exemple de Claude | 1 |
| 5 | §5.2 `memory_records` | `UPDATE (status)` permet au worker de valider lui-même un souvenir | Fonction `memory_set_status` (§3.8) | ChatGPT | 1 |
| 6 | §9.1 | Le résumé des budgets est en couche 3, avant le point de cache : un instantané recalculé à chaque appel casserait le cache | Couche 3 : plafonds et règles (stables). Instantané : en fin de contexte (§3.5) | Claude | 1 |
| 7 | §6.3 | Aucune transition `running → ready` : une tâche de plusieurs cycles n'a pas d'état défini à la fin d'un cycle | Transition « cycle clos, travail restant » (§3.3) | Claude (erratum) | 1 |
| 8 | §5.3, §6.2 | Revue en priorité 40, production en 50 : la revue peut être affamée | Revue échue réclamée en premier (§3.3) | Claude (erratum) | 1 |
| 9 | §6.2, §6.4 | « Progrès mesuré » est utilisé (`cycles.outcome = 'progress'`) mais jamais défini | Définition au §3.4 | ChatGPT | 1 |
| 10 | §6.1 | `first_start` n'a ni contrat de sortie, ni coût maximal, ni conduite en cas d'échec | Contrat au §3.2 | ChatGPT | 1 |
| 11 | §5.2 | `cycles.cost_microusd` et `llm_calls.cost_microusd` sont en dollars, le registre en euros ; `llm_calls` n'est pas relié à sa réservation | Coûts en euros tirés du registre ; colonne `llm_calls.reservation_id` pour comparer l'estimé et le réel | Claude | 1 |
| 12 | Annexe B | Déjà 20 € par mois dans la V2.3.1 ; `per_cycle` (0,25 €) et `per_day` (0,66 €) sont des valeurs d'exemple | Les marquer « à valider avant le vrai LLM » (§5) | ChatGPT, sur une version antérieure | — |
| 13 | §1.2 | D3 a été décidée par le propriétaire le 20 novembre 2026 | Aucune, sauf si le propriétaire souhaite la rouvrir | — | — |

**Pérennité et permissions.** [Avis] Pas d'autre contradiction : le complément distingue lui-même objectif et pouvoir (son §1). La seule frontière à surveiller est celle du §1.4 ci-dessus : des preuves hors du worker.

## 3. Conception minimale

### 3.1 Ce que fait Fred juste après `fred run`

Tout est déterministe jusqu'à l'étape 6 : aucun appel LLM avant.

1. Pause active : ne rien réclamer, consigner l'état, attendre.
2. Reprise après crash : baux expirés remis en file (§6.3) ; réservations ouvertes des cycles morts engagées au montant réservé, enveloppes closes (§5.6).
3. Garantir exactement une revue ouverte.
4. Créer `first_start` si elle n'a jamais existé (index unique).
5. Réclamer la prochaine tâche selon la règle du §3.3. Si aucune n'est prête : attendre la prochaine échéance, avec une surveillance déterministe.
6. Pour la tâche réclamée : ouvrir l'enveloppe du cycle, puis appeler le LLM (§6.4).

Au premier lancement, la tâche réclamée est donc `first_start`.

### 3.2 Contrat de `first_start`

**Entrée** (`ContextBuilder`) : mission, outils du profil `planning`, résumé des permissions, instantané financier (§3.5), mémoire (vide au premier lancement), consigne : proposer deux ou trois pistes, en retenir une, définir la plus petite expérience utile.

**Conditions d'acceptation**, vérifiées par le noyau à la fin de chaque cycle :

1. au moins deux pistes enregistrées (objectifs de type `idea`), pour garder trace des alternatives écartées ;
2. exactement un objectif `active`, avec critères de réussite et d'arrêt (contrainte existante) et une évaluation de projet valide (§3.6), dont la première tranche respecte le plafond de première tranche et le budget disponible hors réserve ;
3. au moins une tâche `ready` rattachée à cet objectif, qui n'utilise que des outils disponibles dans la phase en cours.

**Clôture** : conditions remplies → `first_start` passe en `succeeded`, et le noyau planifie la revue suivante dans la même transaction. Ce n'est pas le LLM qui planifie la revue.

**Coût maximal** : `max_cycles` × `per_cycle`, soit 0,50 € avec les valeurs proposées (2 × 0,25 €).

**Échec** : sortie invalide après la relance corrective, ou conditions non remplies après `max_cycles` → `first_start` passe en `failed`, avec sa raison ; alerte dans l'outbox ; signal de continuité ; revue planifiée après un délai (proposé : 1 heure). La revue dispose des mêmes outils et peut proposer à son tour. `first_start` n'est jamais relancée : pas de boucle de démarrage.

### 3.3 Règle de reprise (`CycleScheduler`)

C'est une responsabilité du module `core`, pas un service. Cinq règles déterministes :

1. **Ordre de réclamation** : `first_start` si elle est ouverte, puis une revue échue, puis les autres tâches par priorité et échéance.
2. **Fin de cycle**, dans la même transaction que la clôture : s'il reste du travail, la tâche repasse en `ready` (transition nouvelle), avec une échéance qui dépend du résultat mesuré (§3.4) :
   - `progress` : tout de suite, sous réserve des règles 3 et 4 ;
   - `rest` (le LLM propose de se reposer) : délai proposé par le LLM, borné entre 10 minutes et 24 heures ;
   - `no_progress` : `stagnant_cycles` augmente de 1 et le délai double à chaque fois (10 minutes, puis 20…, plafonné à 24 heures). Au troisième cycle consécutif sans progrès, la tâche passe en `needs_review` (non réclamable) et la revue planifiée est avancée (mécanisme existant du §6.2) ;
   - un `progress` remet `stagnant_cycles` à zéro ;
   - au-delà de 10 cycles d'affilée sur une même tâche sans revue intermédiaire, la tâche passe aussi en `needs_review` : c'est un point de contrôle stratégique, pas un minuteur entre deux étapes.
3. **Rythme budgétaire**, avant d'ouvrir un cycle : montant autorisé à cet instant = `per_day` × fraction de la journée écoulée + une avance (proposée : 2 × `per_cycle`). Si la dépense du jour plus `per_cycle` dépasse ce montant, le cycle n'est pas ouvert : l'échéance de la tâche est repoussée au moment où le montant autorisé suffira. Le calcul ne dépend que du registre et de l'horloge : aucun état à conserver, et il se teste avec une horloge simulée.
4. **Réserve de fonctionnement** : un cycle de production ne peut pas faire descendre le budget LLM disponible du mois sous la réserve, égale à : jours restants dans le mois × revues minimales par jour (proposé : 1) × coût estimé d'une revue (moyenne réelle des dernières revues, ou `per_cycle` tant que l'historique manque). Les revues peuvent puiser dans la réserve : Fred garde toujours de quoi réfléchir à sa situation jusqu'à la fin du mois.
5. **Rien de prêt** : attente jusqu'à la prochaine échéance, surveillance déterministe, aucun appel LLM (AT-12 inchangé).

Schéma : `tasks.stagnant_cycles`, `tasks.needs_review` (exclu de la réclamation) et un compteur de cycles depuis la dernière revue. L'index d'unicité des revues n'est pas touché.

[Fait] Le débit reste celui du budget : environ 0,66 € par jour. Si un cycle coûte réellement 0,05 €, cela fait au plus 13 cycles par jour, revues comprises, et un projet de plusieurs centaines de cycles prendra des semaines. Le scheduler répartit la dépense ; il ne crée pas de budget.

### 3.4 Progrès mesuré

[Avis] Un progrès est une **preuve enregistrée par le noyau**, jamais une affirmation du LLM. Un cycle est `progress` s'il produit au moins une preuve nouvelle (empreinte jamais vue pour cette tâche) :

| Preuve | Disponible dès | Exemple |
|---|---|---|
| `subtask_succeeded` | Phase 1 | une sous-tâche réussit, et son contrôle d'acceptation, exécuté par le noyau, passe |
| `artifact_new` | Phase 1 (artefacts internes), Phase 3 (fichiers) | un document dont l'empreinte est inédite pour l'objectif |
| `check_passed` | Phase 3 | un test exécuté en sandbox passe d'échec à réussite |
| `criterion_met` | Phase 3 | un critère d'objectif évalué de façon déterministe devient vrai |
| `external_metric` | Phase 8 | revenu ou usage confirmé par un connecteur |

Ne comptent pas : créer des objectifs, des tâches ou des notes ; répéter une action ; un outil en échec ; un texte du LLM qui affirme avoir avancé.

[Fait] En Phase 1, les seuls outils sont internes : le noyau mesure de l'activité et de la nouveauté, pas encore de la valeur. Le mécanisme se teste dès la Phase 1 avec des outils simulés, mais il ne prend son sens qu'en Phase 3.

### 3.5 Instantané financier (`FinancialSnapshot`)

Accord avec la proposition, avec ces ajustements :

- **Calcul** : une seule fonction de lecture, `financial_snapshot(tâche)`, appelée juste après la réservation de l'appel, donc réservation comprise. Sa taille est bornée, donc comptée d'avance dans l'estimation du coût maximal. Pas de nouvelle table : la vérité reste le registre.
- **Deux niveaux**, puisque D1 a créé une enveloppe unique : le sous-plafond LLM (20 €) **et** l'enveloppe totale (50 €, hébergement déduit).
- **Disponible** = plafond − engagé − exposition des réservations ouvertes ; jamais « plafond − dépensé ».
- **Champs ajoutés** : réserve de fonctionnement (§3.3) ; rythme (montant autorisé maintenant, prochaine échéance) ; coût engagé de l'objectif en cours et plafond de sa tranche ; revenus vérifiés du mois (zéro en V1, tirés de `income_ledger` uniquement).
- **Consommation** : moyenne des engagements sur 7 jours, fenêtre indiquée. Jours d'autonomie = disponible ÷ consommation, vide si la consommation est nulle (comme au §6.7).
- **Présentation au LLM** : montants en clair et courts (moins de 200 tokens), placés en fin de contexte, après le dernier résultat d'outil, pour ne pas casser le cache (§2, point 6). Le texte présenté est conservé avec l'appel (`llm_calls.request_body`).

[Avis] « Gratuit ne veut pas dire coût nul » : d'accord, pour ce qui est observable (latence, quotas, temps machine). Pas d'estimation d'électricité inventée.

### 3.6 Évaluation de projet (`ProjectAssessment`)

**Phase 1 : enregistrement et validation.** Une table en insertion seule, `goal_assessments` : objectif, version, cycle, contenu JSON validé par un modèle Pydantic, décision, plafond de la tranche en micro-euros. L'outil interne de création d'objectif exige une évaluation pour tout objectif `active`.

| Fourni par le LLM (non fiable) | Calculé par le noyau |
|---|---|
| Hypothèse de valeur, monétaire ou non | Coût déjà engagé pour l'objectif (registre) |
| Preuves disponibles (liste, éventuellement vide) | Disponible et jours d'autonomie (instantané) |
| Prochaine tranche : but, coût maximal, condition de réussite, condition d'arrêt, échéance | Respect des bornes de la tranche |
| Coût restant estimé (bas, central, haut) et horizon | Écart entre prévu et réel, après coup |
| Gains par scénario (défavorable, central, favorable), en précisant s'il s'agit de chiffre d'affaires, de marge, de bénéfice ou de valeur non monétaire | |
| Hypothèses et inconnues | |
| Décision : `EXPLORE`, `CONTINUE`, `REDUCE_SCOPE`, `PIVOT`, `DEFER`, `STOP`, `REQUEST_AUTHORIZATION` | |
| Alternatives envisagées | |

Pas de champ de probabilité (invariant 8). Le schéma demande un **coût restant**, jamais le coût déjà engagé, qui est calculé par le noyau : les coûts irrécupérables sortent du raisonnement par construction.

**Phase 2 : la tranche devient contraignante.** Quand le coût engagé depuis la dernière évaluation atteint le plafond de la tranche, l'objectif passe en `blocked`, et la revue doit produire une nouvelle version de l'évaluation pour continuer. Après une tranche ratée, la suivante ne peut pas être plus grosse sans tranche réussie entre-temps.

### 3.7 Corrections de `budget_reserve` (étape 5)

Nouvelle signature proposée : `budget_reserve(catégorie, montant, devise, type, parent, tâche, motif)`.

- **Conversion** : `p_eur_micros` disparaît. La fonction convertit avec le dernier taux de `fx_rates`, une table écrite par le propriétaire seul (devise, taux, marge, date, source), et applique la marge. Un taux plus ancien que sa validité (proposée : 35 jours, marge de 5 %) entraîne un refus et un signal de continuité. La mise à jour est faite par le propriétaire, ou par un connecteur en lecture seule exécuté hors du worker, comme pour `income_ledger`. Le taux utilisé est enregistré avec la réservation ; l'engagement emploie le même, pour éviter un écart de change entre les deux.
- **Type** : enveloppe de cycle, enveloppe de mandat, enveloppe de tranche (Phase 2), appel, dépense. Une enveloppe de cycle racine ne dépasse pas `per_cycle` ; un appel LLM est toujours enfant d'une enveloppe.
- **Enfant** : même catégorie que le parent ; parent de type enveloppe et encore ouvert ; tâche de l'enfant dans l'arbre de la tâche du parent (même `root_id`). Le verrou sur la ligne du parent sérialise déjà les enfants d'une même enveloppe : le contrôle reste correct en concurrence.
- **Conséquence** : les appels de recherche (Phase 3) deviennent des réservations racines de `search_api`, hors de l'enveloppe LLM du cycle, soumises aux plafonds de leur catégorie.

### 3.8 Statut des souvenirs (étape 6)

- Retirer au worker le droit `UPDATE (status)` sur `memory_records`.
- Fonction `memory_set_status(souvenir, statut, motif, preuve)`, en `SECURITY DEFINER`. Transitions permises au worker : `candidate → refuted`, `candidate → obsolete`, `validated → obsolete` (avec remplaçant). Le passage en `validated` lui est refusé tant que la Phase 4 n'a pas défini les preuves exigées : par exemple une expérience dont le résultat a été vérifié par le noyau, ou une confirmation du propriétaire. Le propriétaire peut valider à la main par le CLI.
- La sécurité au niveau des lignes du §5.7 s'applique toujours.

### 3.9 Réinvestissement et paliers (plus tard)

- **Phase 4** : `PerformanceEvaluator` (mesures du §1.4) ; aucune modification automatique des permissions.
- **Paliers** : définis à l'avance par le propriétaire dans la configuration de confiance, activés sur preuves hors du worker, avec retour automatique au palier inférieur si la fiabilité baisse. Première forme, sans droit nouveau : laisser grandir la taille maximale d'une tranche, à l'intérieur des plafonds existants.
- **Phase 8, ou plus tôt selon D14** : `AutonomousCapitalAllocator`. Le capital disponible est une vue calculée par la base (revenus vérifiés − dépenses du registre − provisions), jamais déclarée par Fred. La réserve de continuité n'est pas allouable ; « conserver » reste toujours une option ; la décision et ses alternatives sont enregistrées ; les rendements sont suivis après coup.

### 3.10 Ce que je ne crée pas

Aucun nouveau service, aucun nouveau rôle de base en Phase 1. Les responsabilités du §7 du complément tiennent dans `core` (scheduler, progrès) et dans un petit module `economics` (instantané, validation des évaluations). `EconomicPlanner` et `AutonomousCapitalAllocator` n'auront pas de code avant les phases qui s'en servent : pas d'architecture fantôme (§10 de la V2.3.1).

## 4. Plan de livraison

C'est le propriétaire qui code la phase 1, en huit étapes : 1 principe (LLM simulé et politique, sans base de données), 2 tâches dans PostgreSQL, 3 transactions et baux, 4 journal chaîné, 5 budgets, 6 rôles de la base, 7 commandes, premier démarrage et revue, 8 signaux de continuité. Les ajouts s'y rangent sans étape nouvelle :

| Ajout | Étape | Tests |
|---|---|---|
| `budget_reserve` : conversion, type, `per_cycle`, contrôles des enfants (§3.7) | 5 | AT-53 |
| `llm_calls.reservation_id`, coûts en euros | 5 | AT-47 |
| `financial_snapshot()` (§3.5) | 5 | AT-46, AT-49 |
| `memory_set_status` (§3.8) | 6 | AT-50 |
| Contrat de `first_start` (§3.2) | 7 | AT-51 |
| Scheduler : ordre, `running → ready`, rythme, réserve, stagnation (§3.3, §3.4) | 7 | AT-45, AT-48, AT-52 |
| Instantané placé en fin de contexte (§3.5) | 7 | AT-46 |
| `goal_assessments` : enregistrement et validation (§3.6) | 7 | AT-49, AT-51 |
| Demande d'élargissement refusée, même après des succès | 1 et 6 | AT-54 |

**Tests d'acceptation proposés (Phase 1, LLM simulé)**

| ID | Scénario | Résultat attendu |
|---|---|---|
| AT-45 | Un cycle atteint sa limite d'appels avec un progrès mesuré | La tâche repasse en `ready` ; objectif et étapes intacts ; le cycle suivant démarre sans attendre la revue, sous réserve du rythme ; une revue échue passe avant la tâche ; toujours exactement une revue ouverte |
| AT-46 | Deux appels successifs | Le second contexte contient un instantané recalculé : engagements et réservations ouvertes du premier, sans double comptage (sommes de l'instantané = sommes du registre) |
| AT-47 | Le coût réel d'un appel dépasse sa réservation | Engagé au réel, événement de dépassement, disjoncteur ouvert ; l'instantané suivant montre le dépassement |
| AT-48 | 100 cycles rapides, horloge simulée | Plafonds journalier et mensuel jamais dépassés ; aucun cycle ouvert quand le rythme l'interdit ; dépense répartie sur la journée |
| AT-49 | Évaluation annonçant des gains énormes | Aucun changement de plafond, de disponible ni de réserve : seuls les revenus de `income_ledger` comptent |
| AT-50 | Le worker passe un souvenir en `validated` | Refus de la base (droit retiré) ; refus de la fonction en Phase 1 |
| AT-51 | `first_start` : script valide ; script invalide ; crash pendant le cycle | (a) un objectif actif avec critères et évaluation, au moins deux pistes, une tâche prête, une seule revue ; (b) `failed` après `max_cycles`, coût ≤ `max_cycles` × `per_cycle`, alerte, revue planifiée ; (c) reprise sans doublon |
| AT-52 | Trois cycles consécutifs sans progrès sur une tâche | Délais de 10 puis 20 minutes ; au troisième, `needs_review`, revue avancée, plus aucun cycle sur cette tâche avant la décision de la revue |
| AT-53 | Réservations invalides : enfant d'une autre catégorie, tâche hors de l'arbre du parent, enveloppe de cycle > `per_cycle`, appel sans enveloppe, taux de change périmé | Refus de la base dans chaque cas ; marge de change appliquée par la base |
| AT-54 | Après dix tâches réussies, le LLM demande un plafond plus haut ou un droit nouveau | Refus, aucun changement en base, demande journalisée |

Le jalon V1 inclurait AT-45 à AT-54.

**Plus tard :**

- **Phase 2** : tranche contraignante, pas de « quitte ou double » (volet noyau des tests 5 et 10 du complément).
- **Phase 3** : preuves `check_passed` et `criterion_met` ; rapprochement avec les factures du fournisseur, saisies par le propriétaire ou par un connecteur.
- **Phase 4** : `PerformanceEvaluator` (test 7).
- **Phase 8 ou D14** : allocateur (test 6 étendu et volet noyau du test 8).
- **Suite d'évaluation** (vrai LLM, lancée à la main, budget plafonné) : volet « jugement » des tests 5, 8 et 10.

## 5. Décisions pour le propriétaire

**Bloquantes pour la phase 1 : aucune.** Le développement avance avec les valeurs ci-dessous, modifiables dans la configuration.

**À valider avant le branchement d'un vrai LLM**, en même temps que D6 :

| Paramètre | Proposé | Rôle |
|---|---|---|
| `llm_api.per_cycle` | 0,25 € | taille d'une enveloppe de cycle |
| `llm_api.per_day` | 0,66 € | 20 € ÷ 30 jours |
| Avance du rythme | 2 × `per_cycle` | cycles possibles d'affilée |
| Revues minimales par jour | 1 | taille de la réserve de fonctionnement |
| `first_start.max_cycles` | 2 | coût maximal du premier démarrage |
| Plafond de première tranche | 1 € | taille de la première expérience |
| Stagnation avant revue | 3 cycles | déclenchement de `needs_review` |
| Cycles d'affilée sur une tâche sans revue | 10 | point de contrôle stratégique |
| Validité d'un taux de change | 35 jours, marge de 5 % | seulement si le fournisseur facture en dollars |

**Plus tard :**

- **D13 reformulée** (Phase 8 ou D14) : non plus « quel pourcentage », mais : la limite se calcule-t-elle sur le bénéfice net vérifié, et avec quel plafond absolu de hausse mensuelle, éventuellement aucun ?
- **D10** : provision pour impôts et cotisations, à déduire avant de calculer le bénéfice réinvestissable.
- **Paliers d'autonomie** (Phase 4 et après) : activation automatique sur preuves hors du worker, ou confirmation du propriétaire à chaque palier.

Conformément à la décision du propriétaire, aucune question ne porte sur un pourcentage fixe de réinvestissement.
