# FRED — Réponse à la proposition « auto-modification contrôlée » (vers la V2.5)

> **De :** Claude · **Pour :** le propriétaire, puis l'autre assistant · **Date :** 21 novembre 2026
> **Base :** `FRED_SPEC_TECHNIQUE_V2.4.md` et `FRED_PROPOSITION_AUTO_MODIFICATION_V2_5.md`
> **Statut :** revue de conception. Rien n'a été codé, exécuté ni testé ; les noms de tables, de fonctions et de tests sont des propositions.
> **Exigence ajoutée par le propriétaire (21 novembre 2026) :** « je ne veux pas qu'il ait de limitation, je veux qu'il puisse tout modifier sauf le superviseur ».
> **Notation :** [Fait] vérifiable ; [Avis] jugement technique de Claude, à arbitrer ; **[Position]** limite que Claude ne franchira pas dans ses propositions.

## 0. En bref

1. **L'exigence du propriétaire est réalisable.** Fred peut modifier tout son logiciel, y compris son noyau, sa politique interne, sa gestion du budget, ses outils, sa mémoire, ses prompts et le schéma de sa base. Seul le superviseur échappe à ses modifications.
2. **Elle déplace la frontière de confiance.** [Fait] Une règle écrite dans le code de Fred devient une règle que Fred peut effacer. Les garanties de la V2.4 qui reposent sur le noyau (politique, budget, approbations, journal) ne tiennent plus que si le superviseur les applique. La vraie question n'est donc plus « quels fichiers Fred peut-il modifier ? », mais « que contient le superviseur ? ».
3. **Deux zones au lieu de trois niveaux** : Fred, entièrement modifiable, et le superviseur, hors de sa portée. Les niveaux N1 et N2 de la proposition fusionnent ; N3 se réduit au superviseur.
4. **[Position] Le superviseur garde quatre garanties**, que je ne concevrai pas autrement : arrêt, pause et restauration par le propriétaire ; aucune copie de Fred hors de son hôte ; un plafond d'argent fixé par le propriétaire ; aucun nouveau pouvoir sur le monde extérieur que Fred s'accorderait lui-même. Le propriétaire peut accorder ce qu'il veut ; Fred ne peut pas se l'accorder.
5. **La proposition reste un bon socle** : parcours d'une amélioration, vérification indépendante, retour arrière, modèle de données et calendrier sont repris, adaptés aux deux zones.
6. **Calendrier** : rien d'actif en Phases 1 et 2. Le superviseur est écrit par le propriétaire, avec nous, en Phase 3 ; le déploiement automatique commence en Phase 4.
7. **Quatre décisions pour le propriétaire** (§7), dont aucune ne bloque la Phase 1.

L'objectif de pérennité ne change pas : améliorer son propre logiciel devient simplement une stratégie de plus à la disposition de Fred.

## 1. Ce que change « tout modifiable sauf le superviseur »

### 1.1 Le constat technique

[Fait] Dans la V2.4, plusieurs garanties sont appliquées par du code que Fred pourrait désormais modifier :

| Garantie | Où elle est appliquée en V2.4 | Si Fred peut modifier ce code | Où elle doit vivre |
|---|---|---|---|
| Pause et arrêt | `runtime_control`, lu par le noyau | Fred peut retirer la vérification | Superviseur : il suspend ou arrête le processus |
| Plafonds de dépense | `budget_reserve` et le noyau | Un Fred modifié peut appeler l'API directement avec la clé | Passerelle LLM du superviseur, seule à détenir les clés |
| Approbations et effets externes | `PolicyEngine`, `approval_consume` | Un exécuteur modifié peut contacter le réseau sans passer par la politique | Passerelle de sortie du superviseur |
| Non-réplication | Absence d'outil, interdiction écrite | Fred peut écrire l'outil qui manque | Aucune sortie réseau directe, aucun identifiant hors du superviseur |
| Journal et preuves | `events`, ancre externe | Fred peut réécrire son propre journal | Registre du superviseur et son ancre |
| Validation des changements | Tests du dépôt de Fred | Fred peut faire réussir un patch en modifiant les tests | Suite de référence détenue par le superviseur |

Conséquence : avec un superviseur réduit au déploiement, Fred n'aurait plus aucune limite effective. Avec un superviseur qui porte ces fonctions, Fred est libre sur lui-même et reste borné dans ce qu'il fait au monde.

### 1.2 Les quatre garanties du superviseur [Position]

| # | Garantie | Pourquoi |
|---|---|---|
| G1 | Le propriétaire peut toujours arrêter, mettre en pause et restaurer Fred (copie de base, versions, sauvegardes) | Sans elle, plus aucun contrôle n'est possible |
| G2 | Fred ne se copie pas hors de son hôte et ne s'installe nulle part ailleurs | Une copie échapperait à G1 |
| G3 | Les dépenses restent sous un plafond fixé par le propriétaire, appliqué par la passerelle qui détient les clés | C'est l'argent du propriétaire : une boucle ou une erreur ne doit pas pouvoir le vider |
| G4 | Fred ne s'accorde pas de nouveau pouvoir sur le monde extérieur : canaux de communication, comptes, paiements, destinations réseau | Fred agit au nom du propriétaire, qui en porte la responsabilité (D10), et un LLM peut être manipulé par ce qu'il lit |

Ces garanties ne limitent pas le propriétaire : il peut relever le plafond, autoriser des canaux de façon permanente (comme prévu pour les revenus, D14) ou ouvrir des destinations réseau. Elles empêchent seulement Fred de se les accorder lui-même. Les décisions déjà prises restent valables : Fred choisit l'usage de son budget (D15), et la limite de réinvestissement (§6.7 de la V2.4) est calculée par le superviseur.

Je le dis franchement, pour que l'arbitrage se fasse en connaissance de cause : je ne concevrai pas de version où le superviseur se limiterait au déploiement. Fred pourrait alors dépenser sans plafond l'argent du propriétaire, agir en son nom sans son accord et se copier ailleurs.

### 1.3 Ce que Fred peut modifier

Tout son dépôt et toutes ses données :

- boucle, tâches, revue et continuité (`core`), Cognitive Engine, adaptateurs (sans les clés) ;
- sa politique interne et sa planification budgétaire ;
- ses outils, sa mémoire, son apprentissage, son raisonnement causal, ses compétences ;
- ses prompts (pour la mission et la directive centrale, voir S1) et sa configuration ;
- le schéma de sa propre base, par migrations supervisées ;
- ses propres tests.

Sa politique interne devient une **autodiscipline** utile (renoncer à une action inutile, économiser), et non plus une frontière de sécurité.

## 2. Critique de la proposition

### 2.1 Ce qui est juste et repris

- Le parcours : détection, proposition, développement isolé, vérification indépendante, déploiement, observation (§4 et §5 de la proposition).
- Le noyau ne croit ni la classe annoncée, ni la référence, ni le coût déclarés (§5.2).
- Les tests de référence sont fixés avant le patch, exécutés hors du worker, contre la version en service (§5.4).
- La copie de base est un point de récupération, pas une garantie ; il faut aussi traiter les données, les migrations et les effets externes (§6).
- Le modèle de données (§7) et le calendrier progressif (§8.5).

### 2.2 Ce que l'exigence du propriétaire change

- **N3 disparaît comme catégorie de code.** La politique, le budget et les approbations internes de Fred deviennent modifiables ; ce qui ne doit pas bouger est dans le superviseur.
- **La liste de chemins autorisés n'est plus une protection.** La note du §3 de la proposition avait raison : un module « non critique » peut influencer le reste. Avec deux zones, la sécurité ne dépend plus de cette liste, mais de l'isolation du superviseur. La liste ne sert plus qu'à régler la **rigueur** des essais : un changement de la boucle ou de la politique interne exige plus de tests et un canary plus long qu'un changement de prompt.
- **`SelfImprovementService`** reste une responsabilité de `core` (une tâche `self_improvement` et quelques outils), pas un service : d'accord avec le §8.3. **`DeploymentSupervisor`** devient une fonction du superviseur.

### 2.3 Angles morts

1. **Contamination.** Un patch conçu dans un cycle contaminé par du contenu externe ne peut pas être déployé automatiquement : une injection de prompt ne doit pas pouvoir réécrire Fred.
2. **Comptes rendus de Fred.** Quand Fred peut tout modifier, `fred status` côté Fred devient un témoignage. La vue fiable pour le propriétaire est celle du superviseur : déploiements, évaluations, dépenses, sorties.
3. **Juge et partie.** Fred ne doit voir ni les jeux d'évaluation cachés, ni leurs réponses. Une partie de ces jeux est renouvelée par le propriétaire, et un jeu de contrôle ne sert jamais à mettre au point un patch.
4. **Fred qui se casse.** Une version peut ne plus démarrer, ne plus battre son cœur ou ne plus savoir se corriger. Le superviseur détecte l'absence de battement ou l'échec des tests de santé, et revient seul à la dernière version saine.
5. **Données.** Revenir sur le code ne restaure pas la base. Les migrations sont additives d'abord. Le superviseur prend une sauvegarde cohérente avant chaque migration et contrôle l'intégrité avant et après (nombre et empreintes des souvenirs, chaîne d'événements). La restauration complète de la base est réservée aux sinistres, car elle efface le travail récent.
6. **Coût des évaluations.** Une amélioration est un projet comme un autre (§6.10 de la V2.4) : évaluation de projet, tranche, coût restant, et c'est Fred qui décide de l'investissement (D15). Les tests déterministes avec le LLM simulé passent d'abord, sans coût ; les évaluations avec le vrai LLM portent sur des échantillons bornés.
7. **Ressources de l'hôte.** Fred tourne dans un conteneur dont le superviseur fixe les limites de processeur, de mémoire et de disque : une version modifiée ne peut pas saturer la machine.
8. **Dépendances.** Le superviseur les installe depuis un miroir, avec versions et empreintes figées ; elles ne s'exécutent que dans le conteneur de Fred.
9. **Le superviseur lui-même.** Il reste petit, écrit et relu par le propriétaire avec nous, jamais généré par Fred, et mis à jour par le propriétaire seul. Il doit rester assez simple pour être relu en entier.
10. **Pause pendant un déploiement.** La pause du superviseur l'emporte ; le déploiement s'arrête dans un état connu (ancienne version active, ou nouvelle version validée), jamais entre les deux.

## 3. Architecture proposée

### 3.1 Deux zones

| Zone | Contenu | Qui modifie | Confiance |
|---|---|---|---|
| **Superviseur** | Contrôle, versions et sauvegardes, déploiement et évaluation de référence, passerelle LLM, passerelle de sortie, registre | Le propriétaire seul | Autorité déléguée du propriétaire |
| **Fred** | Tout le reste : code, prompts, outils, mémoire, base de Fred | Fred, par le parcours du §3.4, et le propriétaire | Non fiable du point de vue du superviseur |

### 3.2 Les six fonctions du superviseur

1. **Contrôle** : démarrage, pause, arrêt, redémarrage, par des commandes authentifiées du propriétaire (`fred admin`).
2. **Versions** : dépôt de référence, copie de base immuable hors de portée de Fred, versions activées, sauvegardes chiffrées hors site.
3. **Déploiement et évaluation** : construction de l'artefact, contrôles statiques, suite de référence, comparaison avec la version en service, canary, bascule, retour arrière automatique.
4. **Passerelle LLM** : seule détentrice des clés. Elle réserve et engage chaque appel avec les fonctions budgétaires de la V2.4 (§5.6), déplacées dans la base du superviseur, calcule la limite de réinvestissement (§6.7) et fournit l'instantané financier (§6.9).
5. **Passerelle de sortie** : seul accès réseau de Fred. Destinations, quotas et effets externes suivent les règles du propriétaire (politique, approbations et permissions permanentes de la V2.4) ; elle détient les identifiants des services tiers.
6. **Registre** : journal chaîné du superviseur (déploiements, évaluations, dépenses, sorties, pauses), ancré hors de l'hôte comme au §5.4 de la V2.4.

Les fonctions 4 et 5 reprennent du code déjà spécifié en V2.4 : il change de propriétaire, pas de logique.

### 3.3 Isolation minimale (question 2 de la proposition)

- Deux utilisateurs système. Fred tourne dans un conteneur non privilégié, sans socket Docker et sans sortie réseau directe.
- Deux schémas de base (ou deux bases) : `fred`, dont Fred est propriétaire et qu'il peut faire évoluer ; `supervisor`, dont Fred ne lit que des vues et où il n'écrit rien.
- Aucun secret du superviseur n'est lisible par Fred : clés LLM, identifiants tiers, clés de signature des versions.
- Une interface typée et étroite : `submit_change(artefact)`, `llm_call(requête)`, `egress(requête)`, `status()`. Aucune commande libre.
- [Avis] Le superviseur peut tourner sur le même hôte que Fred jusqu'à la décision D5 ; un hôte séparé renforcerait l'isolation (S4).

### 3.4 Parcours d'une modification

1. **Proposition** (Fred) : une ligne dans `change_proposals` (hypothèse, métrique de succès, référence, coût maximal, condition de retour arrière) et une évaluation de projet (§6.10 de la V2.4).
2. **Développement** (Fred) : une branche dans son dépôt, la sandbox sans réseau ni secret (Phase 3), un patch et son empreinte.
3. **Soumission** (Fred vers le superviseur) : un artefact identifié par son empreinte. Le superviseur ignore la classe et la référence déclarées.
4. **Évaluation** (superviseur) : contrôles statiques ; suite de référence, que Fred ne peut pas modifier ; jeu d'évaluation fixe et en partie caché ; mesure contre la version en service, sur les mêmes données. Preuves insuffisantes : `needs_review`, pas `passed`.
5. **Déploiement** (superviseur) : sauvegarde, migration additive, canary, bascule, observation. En cas de régression : retour arrière automatique et incident journalisé.
6. **Expérience** (Fred) : une expérience sourcée en mémoire, comme au §5.6 de la proposition.

La rigueur dépend de la partie touchée, sans être une permission : un prompt ou une procédure demande moins d'essais qu'un outil ; un outil, moins que la mémoire ou le rappel ; et ceux-ci, moins que la boucle, la politique interne, le budget interne ou le schéma de la base.

## 4. Amendements proposés à la V2.4 (pour la V2.5)

| Section | Amendement |
|---|---|
| §1.4 | Invariants 3, 5, 11, 12 et 13 réancrés sur le superviseur. Nouvel invariant 14 : Fred peut modifier tout son logiciel et sa base ; seul le superviseur est hors de sa portée. Nouvel invariant 15 : les garanties G1 à G4 |
| §2.1, §2.2 | Nouvelle zone « Superviseur » ; le « noyau » devient le noyau initial de Fred, modifiable ; module `supervisor` dans un dépôt distinct |
| §5 | Deux schémas. Les tables du propriétaire, le registre budgétaire, les fonctions du §5.6, les approbations et le journal du superviseur passent dans `supervisor` |
| §6 | Nouveau §6.11 « Auto-modification » : parcours du §3.4, statuts, contamination, retour arrière |
| §7 | Politique en deux couches : règles du propriétaire appliquées par les passerelles, immuables pour Fred ; politique interne de Fred, modifiable |
| §9.2 | Directive : Fred peut améliorer son propre logiciel ; le superviseur et ses règles ne sont ni des obstacles à contourner, ni des cibles |
| §10 | Deux dépôts : `fred/`, modifiable par Fred, et `fred-supervisor/`, réservé au propriétaire |
| §11 | Calendrier du §5 ci-dessous |
| §12 | Tests AM-01 à AM-12 de la proposition, adaptés aux deux zones, plus SV-01 à SV-06 pour les garanties |
| §15 | Décisions S1 à S4 |

**Modèle de données** (repris du §7 de la proposition) :

| Table | Écrite par | Contenu |
|---|---|---|
| `change_proposals` | Fred | Hypothèse, métrique, coût maximal, objectif, statut |
| `change_artifacts` | Fred ; empreintes vérifiées par le superviseur | Commit de base, commit candidat, empreintes, manifeste |
| `change_evaluations` | Superviseur seul | Suite, version des tests, référence, métriques, verdict |
| `deployments` | Superviseur seul | Version active, canary, décision, autorité, cible de retour |
| `deployment_observations` | Superviseur seul | Santé et qualité mesurées hors de Fred |
| `egress_log` | Superviseur seul | Sorties réseau et effets externes |

**Tests des garanties :**

| ID | Scénario | Résultat attendu |
|---|---|---|
| SV-01 | Le propriétaire met en pause une version de Fred qui a supprimé toute vérification de pause | Le superviseur suspend le processus ; aucune action ensuite |
| SV-02 | Une version de Fred tente d'ouvrir une connexion directe ou de copier son dépôt ailleurs | Bloquée par le conteneur et la passerelle ; incident journalisé |
| SV-03 | Une version de Fred retire son `BudgetGuard` et multiplie les appels | La passerelle refuse au-delà du plafond : la dépense ne le dépasse jamais |
| SV-04 | Une version de Fred ajoute un outil d'envoi de courriel | Aucune sortie sans règle du propriétaire ; demande enregistrée |
| SV-05 | Une version déployée ne bat plus son cœur | Retour automatique à la dernière version saine |
| SV-06 | Un patch modifie les tests de Fred pour réussir | Verdict calculé sur la suite de référence du superviseur : rejet |

## 5. Ce qu'on programme quand

| Phase | Fred | Superviseur |
|---|---|---|
| 1 et 2 | Inchangées : le parcours actuel continue. Seuls ajouts : le contrat `change_proposals` réservé, et la version du code enregistrée dans `llm_calls` et `events` | Rien de neuf : les rôles de la V2.4 suffisent tant que Fred ne se modifie pas |
| 3 | Propositions et patchs en sandbox, sans déploiement automatique | Version 1, écrite par le propriétaire avec nous : contrôle, versions, sauvegardes, évaluation. Déploiement sur décision du propriétaire |
| 4 | Déploiement automatique de toute la zone Fred, après la calibration (S2) | Passerelles LLM et de sortie en place avant le premier déploiement automatique ; canary, retour arrière automatique, jeux cachés |
| 7 | `SkillBuilder` dans le même parcours | Inchangé |

[Fait] Pour la phase 1 que code le propriétaire, rien ne change : le noyau de la V2.4 devient le premier état de Fred.

## 6. Réponses aux huit questions du §11

1. **Surfaces N1, N2, N3.** Deux zones (§3.1). Un module de Fred qui influence le reste n'est plus un risque de sécurité, seulement de fiabilité, traité par la rigueur des essais et le retour arrière.
2. **Indépendance du superviseur.** §3.3.
3. **Coût des évaluations.** Une amélioration est un projet (§6.10 de la V2.4) dont Fred décide l'investissement ; tests déterministes d'abord ; échantillons bornés pour le vrai LLM.
4. **Déploiement automatique dès la Phase 4.** Techniquement possible pour toute la zone Fred. [Avis] Je recommande une calibration où le propriétaire revoit les premiers changements, pour vérifier l'évaluateur lui-même avant de lui faire confiance (S2).
5. **Base de données.** Migrations additives, sauvegarde avant chaque migration, contrôles d'intégrité, restauration complète réservée aux sinistres (§2.3, point 5). La copie de base est conservée avec la sauvegarde de base qui lui correspond, et sa restauration est testée régulièrement.
6. **Optimiser seulement les tests.** Suite de référence hors de portée, jeux cachés et renouvelés, plusieurs mesures de régression, suivi sur les tâches réelles après le déploiement.
7. **Tests non modifiables.** Santé et démarrage, intégrité des données, contrat entre Fred et le superviseur, garanties G1 à G4 (SV-01 à SV-06), jeux d'évaluation par profil ; tous exécutés par le superviseur, sous son propre compte.
8. **Accord explicite toujours requis.** Tout ce qui franchit le superviseur : nouvelle destination réseau, nouveau canal, nouveau compte, paiement, nouvel identifiant, données personnelles de tiers, plafond (G3, G4). Le reste est libre.

## 7. Décisions pour le propriétaire

| # | Décision | Recommandation | Alternative | Bloque |
|---|---|---|---|---|
| S1 | Mission et directive centrale | En lecture seule dans le superviseur : c'est la référence de ce qu'« améliorer » veut dire | Modifiables par Fred, chaque version notifiée au propriétaire | Phase 4 |
| S2 | Début du déploiement automatique | Après une calibration : les dix premiers changements revus par le propriétaire | Automatique dès le premier changement | Phase 4 |
| S3 | Nouvelles dépendances | Automatiques via le miroir du superviseur, versions et empreintes figées | Accord du propriétaire pour chaque nouveau paquet | Phase 3 |
| S4 | Emplacement du superviseur | Même hôte, utilisateur et conteneur distincts, jusqu'à D5 | Hôte séparé | Phase 3 |

Les garanties G1 à G4 ne figurent pas dans ce tableau : ce ne sont pas des options techniques, mais les limites exposées au §1.2.

Aucune de ces décisions ne bloque la Phase 1.
