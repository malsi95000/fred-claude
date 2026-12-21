# FRED — Réponse au mémo V2.5.1 : objectifs permanents, allocation autonome, agents externes

> **De :** Claude · **Pour :** le propriétaire, puis ChatGPT · **Date :** 2 décembre 2026
> **Base :** `FRED_SPEC_TECHNIQUE_V2.5.md` (version 2.5.1) et le mémo « Objectifs permanents, allocation autonome des ressources et intégration d'agents de développement externes »
> **Statut :** revue de conception. Rien n'a été codé, exécuté ni testé ; les noms de tables, de contrats et de tests sont des propositions.
> **Suite :** après arbitrage du propriétaire, une révision ciblée (V2.6).
> **Notation :** [Fait] vérifiable ; [Avis] jugement de Claude, à arbitrer ; [Hyp] hypothèse à mesurer.

## 0. En bref

1. **Le mémo est compatible avec la V2.5.1 dans son ensemble.** Les deux zones, la mutabilité générale de Fred et les garanties G1 à G4 restent intactes.
2. **Trois objectifs permanents** : simple à représenter, avec trois objectifs racines permanents, un par domaine. Contradiction à corriger : la V2.5.1 plafonne la priorité et la part de la pérennité (§6.6, règle 7 ; AT-44). Je propose de remplacer ce plafond par une mesure de l'équilibre et une justification en revue, sans répartition imposée.
3. **Allocation par Fred** : cohérente avec D15. En Phase 1, Fred enregistre ses allocations et voit sa dépense réelle par objectif ; aucun plafond n'en dépend.
4. **Agents externes : pas besoin d'un nouveau routeur.** Les modèles par API et les modèles locaux passent par `LLMClient` et `ModelSelector`, déjà prévus. Les agents en ligne de commande (Claude Code, Codex) sont un outil de développement exécuté en sandbox, à partir de la Phase 3.
5. **Le point dur, ce sont les identifiants.** [Avis] Je recommande des clés d'API détenues par la passerelle du superviseur. Je déconseille d'utiliser un abonnement pour l'automatisation : la session du compte se retrouverait dans la sandbox, le quota serait partagé et les conditions des fournisseurs restent à vérifier.
6. **Budget.** [Hyp] Une session d'agent coûte bien plus qu'un cycle de Fred : avec 20 € par mois pour le LLM, il n'y aurait que peu de sessions. À mesurer avant de décider.
7. **Phase 1 : trois petits ajouts**, aucun sur les agents (§5).
8. **Décisions pour le propriétaire** : une deuxième révision du texte de la mission, et D22 à D25 (§7). Aucune ne bloque la Phase 1.

## 1. Compatibilité avec la V2.5.1

### 1.1 Trois objectifs permanents

**Accord.** [Fait] La mission validée contient déjà les trois objectifs (« mener des projets », « améliore ses méthodes, y compris son propre logiciel », « assurer sa propre pérennité »), mais sans les déclarer permanents ni d'égale importance. Le mémo les rend explicites.

**Conception.** Trois objectifs racines permanents, un par domaine (`project`, `improvement`, `continuity`), créés une seule fois à l'installation. Les objectifs concrets en sont les enfants. Chaque objectif permanent a des critères mesurables :

| Objectif | Critères mesurables | Disponibles dès |
|---|---|---|
| Projets | Objectifs menés à terme avec critères vérifiés ; coût par objectif réussi ; plus tard, usage et revenus vérifiés | Phase 1, puis Phase 8 |
| Amélioration | Gains démontrés : taux de réussite, qualité sur jeux d'évaluation, coût par tâche réussie, capacités nouvelles ; jamais le nombre de modifications | Phase 2 (leçons, calibration des prévisions), puis Phase 3 et 4 (évaluation du superviseur) |
| Pérennité | Jours d'autonomie, taux d'autofinancement, disponibilité (§6.6, règle 7) | Phase 1 |

[Fait] Avant la Phase 3, Fred ne modifie pas son logiciel : l'amélioration porte alors sur ses méthodes, ses leçons, ses procédures enregistrées et la précision de ses prévisions. Ses moyens grandissent avec les phases ; l'objectif, lui, existe dès la Phase 1.

### 1.2 Allocation financière autonome

**Accord.** C'est le prolongement de D15 et du modèle « la limite pour le superviseur, l'allocation pour Fred » (§6.7). Les contraintes du mémo sont déjà dans la spécification : plafond global appliqué par le superviseur (G3), sous-plafond LLM commun, réservation avant toute dépense (§5.6), réserve de fonctionnement (§6.8, règle 4), réévaluation en revue.

**Précision.** [Fait] Dans la V2.4, la réserve de fonctionnement est calculée par le noyau (jours restants × revues minimales × coût d'une revue), pas choisie. Dans l'exemple du mémo, la ligne « Réserve de fonctionnement » est donc une ligne fixe, au même titre que l'hébergement ; Fred répartit le reste.

### 1.3 Agents de développement externes

**Accord sur le principe** : des exécutants spécialisés, sans autorité, qui ne remplacent ni le planificateur de Fred, ni le superviseur.

**Simplification.** [Avis] Un `AgentBackendRouter` séparé n'est pas nécessaire :

- **modèles par API et modèles locaux** : ce sont des adaptateurs `LLMClient`, choisis par `ModelSelector` (§3.4), déjà prévus ;
- **agents en ligne de commande** : ce ne sont pas des appels au LLM, mais des sessions autonomes qui lisent du code, exécutent des commandes et produisent un patch. C'est donc un outil de développement, `delegate_to_agent`, de classe d'effet `sandbox_exec`, disponible à partir de la Phase 3 ;
- **le choix entre agents** : une petite fonction de Fred, d'abord par configuration, puis selon le coût, la qualité et la disponibilité mesurés (Phase 4).

Cela respecte la règle de l'annexe A : on ne crée une abstraction qu'à partir de deux implémentations réelles. Le contrat d'agent est réservé dans la spécification, et codé avec le premier agent réel.

## 2. Contradictions avec la V2.5.1

| # | Section | Constat [Fait] | Correction proposée |
|---|---|---|---|
| 1 | §6.6, règle 7 ; AT-44 | La priorité et la part de cycles et de budget de la pérennité sont plafonnées | Plafond remplacé par la règle d'équilibre du §3.3 ; AT-44 reformulé |
| 2 | §6.6, règle 2 ; AT-40 | Évaluations LLM de pérennité « dans une part plafonnée du budget de fonctionnement » | Garder la limite de fréquence (une évaluation LLM par type de signal et par jour), qui évite une boucle ; retirer la part plafonnée, qui relève désormais de l'allocation de Fred |
| 3 | §5.2, `goals` | Domaines `general` et `continuity` | Domaines `project`, `improvement` et `continuity` ; colonne `permanent` |
| 4 | §6.1, contrat de `first_start` | Le nouvel objectif de projet est de « domaine `general` » | Domaine `project`, enfant de l'objectif permanent « projets » ; les objectifs permanents ne comptent pas |
| 5 | §1.2 | Le texte de la mission ne déclare pas trois objectifs permanents d'égale importance | Ajout d'une phrase (deuxième révision de D3, à valider) |
| 6 | §2.5, §7.5 | Aucun secret dans la sandbox ; aucune clé du superviseur accessible à Fred | Incompatible avec un agent qui garderait la session d'un abonnement dans la sandbox ; compatible avec un jeton temporaire de passerelle (§3.4) |
| 7 | §11 | Passerelle LLM prévue « avant le premier déploiement automatique » (Phase 4) | À avancer en Phase 3 si les agents externes arrivent en Phase 3 : ils doivent appeler leur fournisseur sans clé réelle |
| 8 | §7.4, `budget_limits` | Catégories `llm_api`, `search_api`, `hosting`, `purchase` | Ajouter `subscription`, coût fixe mensuel enregistré comme l'hébergement ; décider s'il entre dans les 50 € (D25) |
| 9 | Mémo, §3 | La réserve de fonctionnement apparaît comme une allocation choisie | Elle est calculée par le noyau (§6.8) et figure comme une ligne fixe |

## 3. Conception minimale

### 3.1 Objectifs permanents

- `goals.goal_domain` prend les valeurs `project`, `improvement` et `continuity` ; nouvelle colonne `permanent`, et un index unique sur le domaine des objectifs permanents : exactement un par domaine.
- `fred init` crée les trois objectifs permanents, de façon idempotente : relancer l'installation ne les duplique pas.
- Les objectifs concrets sont enfants d'un objectif permanent (`parent_id`). Une tâche sans objectif (revue, `first_start`) est comptée dans une quatrième ligne, « pilotage ».
- `first_start` crée son nouvel objectif de projet comme enfant de l'objectif permanent « projets » ; ni les objectifs permanents, ni les objectifs de continuité ne comptent dans ses conditions d'acceptation.

### 3.2 Allocation

- Table `objective_allocations`, en insertion seule : mois, domaine, montant prévu, justification, revue qui l'a décidée. La dernière version par mois et par domaine fait foi.
- **Validation** : la somme des montants prévus ne dépasse pas le plafond du mois, diminué des coûts fixes enregistrés (hébergement, abonnements) et de la réserve de fonctionnement. Une allocation n'augmente aucun plafond.
- **Suivi** : dépense réelle par objectif = engagements du registre, rattachés par la tâche à son objectif, puis à l'objectif permanent. Affichée dans l'instantané financier (§6.9) et dans le contexte des revues, à côté du montant prévu.
- **Effet** : informatif. Le noyau n'empêche pas un objectif de dépasser son allocation ; la revue la réévalue. Fred pourra plus tard se donner ses propres règles, puisque c'est sa zone. Seuls les plafonds du superviseur sont contraignants.

### 3.3 Équilibre sans répartition imposée

« Aucun objectif ne doit systématiquement dominer les deux autres », sans fixer de parts :

- chaque revue reçoit, pour les 30 derniers jours, la part de chaque objectif (et du pilotage) dans les cycles et dans les dépenses ;
- si un objectif dépasse 70 % (valeur d'exemple, D24), ou si un objectif permanent reste à 0 %, hors signal critique, la revue doit enregistrer une justification ou rééquilibrer ;
- le noyau vérifie seulement que la justification existe ; il n'impose aucune répartition.

Les règles anti-boucle existantes restent en place : réflexes déterministes face à la pression budgétaire et au plus une évaluation LLM par type de signal et par jour (§6.6, règle 2). Ce ne sont pas des priorités, mais des protections contre l'emballement.

### 3.4 Agents externes (Phase 3 et suivantes)

**Contrat réservé** (codé avec le premier agent réel) :

| Élément | Contenu |
|---|---|
| Requête | Objectif de la session, commit de départ, tests d'acceptation à exécuter, coût maximal, durée maximale, agent souhaité |
| Résultat | Statut (`succeeded`, `failed`, `timeout`, `quota_exhausted`, `budget_exhausted`), référence du patch, rapport de tests, coût, durée, agent utilisé, contenu externe lu (oui ou non) |
| Agent | Nom, disponibilité (quota, panne), estimation du coût d'une session, exécution |

**Sécurité :**

1. **Exécution** : une sandbox éphémère par session, sur une copie de la branche de travail, sans secret réel, sans accès au superviseur ni au dépôt de référence.
2. **Identifiants** : la clé d'API reste dans la passerelle LLM. La session reçoit l'adresse de la passerelle et un jeton temporaire, plafonné et révocable, détruit à la fin. [Fait] Claude Code peut passer par une passerelle (`ANTHROPIC_BASE_URL`, documentée par Anthropic pour les passerelles LLM). Pour Codex CLI, cette possibilité reste à vérifier.
3. **Abonnements** : déconseillés pour l'automatisation. La session du compte serait lisible par le code que l'agent exécute ; le quota serait partagé avec l'usage personnel du propriétaire ; les conditions des fournisseurs restent à vérifier, et je ne les affirme pas. Si le propriétaire les autorise malgré tout (D22) : un compte dédié à Fred, jamais le compte personnel, une session injectée par le superviseur dans la sandbox éphémère, et un quota traité comme une ressource.
4. **Réseau** : la sandbox n'atteint que la passerelle et le miroir de dépendances.
5. **Permissions de l'agent** : son propre système de permissions n'est pas la frontière de sécurité ; la sandbox l'est.
6. **Production** : un patch, qui suit le parcours du §6.11 ; l'agent ne déploie jamais rien.
7. **Coût et quotas** : chaque session est réservée comme un appel, avec un coût maximal. Un quota épuisé rend l'agent indisponible jusqu'à sa remise à zéro ; ni nouveau compte, ni rotation pour le contourner (G4).
8. **Contenu externe** : mêmes règles de contamination que les autres patchs (§6.11).

**Coût.** [Hyp] Une session agentique lit du code, exécute et corrige : elle consomme bien plus de tokens qu'un cycle de Fred. Avec 20 € par mois pour le LLM, soit environ 0,66 € par jour, Fred ne pourrait s'offrir que peu de sessions. À mesurer sur le banc d'essai (D6) avant de décider (D23). Les modèles locaux ont des coûts observables différents (temps machine, latence) et une qualité à mesurer ; ils dépendent du matériel disponible (D5).

## 4. Modifications proposées à la spécification (V2.6)

| Section | Modification |
|---|---|
| §1.2 | Ajout dans la mission (à valider) : « Il poursuit trois objectifs permanents d'égale importance : s'améliorer, mener des projets utiles et assurer sa pérennité ; il choisit lui-même ses priorités selon les circonstances, ses résultats et ses ressources. » Décision du 2 décembre 2026 consignée |
| §2.2 | `cognitive` : choix du modèle ou de l'agent ; `tools` : `delegate_to_agent` (Phase 3) |
| §2.5 | La passerelle LLM sert aussi les agents externes, par jetons temporaires |
| §4.2 | Énumération `GoalDomain` ; modèle `ObjectiveAllocation` ; contrat d'agent réservé (§3.4) |
| §5.2 | `goal_domain` à trois valeurs ; colonne `permanent` et index unique ; table `objective_allocations` ; catégorie `subscription` |
| §6.1 | `first_start` : objectif de domaine `project`, enfant de l'objectif permanent |
| §6.6 | Règle 7 : équilibre mesuré et justification (§3.3) au lieu du plafond ; règle 2 : fréquence conservée, part plafonnée retirée |
| §6.9 | Instantané : dépense par objectif et pilotage, montant prévu et montant réel |
| §6.10 | Une amélioration déclare la métrique qu'elle vise ; le gain réel est mesuré après déploiement |
| Nouveau §6.12 | Trois objectifs permanents, allocation et équilibre (§3.1 à §3.3) |
| Nouveau §6.13 | Agents de développement externes (§3.4) |
| §7.4 | Catégorie `subscription` ; sous-plafond LLM commun aux objectifs et aux agents ; sessions d'agent réservées |
| §7.8 | G3 couvre les sessions d'agent (passerelle) ; identifiants des agents |
| §11 | Phase 1 : §5 ci-dessous ; Phase 3 : passerelle LLM avancée, premier agent externe ; Phase 4 : choix des agents sur mesures |
| §12 | AT-55 à AT-58 et AG-01 à AG-06 (§6) ; AT-40 et AT-44 reformulés |
| §15 | Deuxième révision de D3 ; D22 à D25 |

## 5. Ce qui entre en Phase 1

Trois ajouts, tous petits :

1. **Domaines et objectifs permanents** : `goal_domain` à trois valeurs, colonne `permanent`, trois objectifs créés par `fred init` (étape 7 du parcours).
2. **`first_start`** : son objectif de projet devient l'enfant de l'objectif permanent « projets » (étape 7).
3. **Allocation et équilibre** : table `objective_allocations` avec validation de la somme ; dépense par objectif dans l'instantané et dans le contexte des revues ; vérification de la justification d'équilibre (étapes 5 et 7).

Rien sur les agents externes en Phase 1 : il n'y a encore ni sandbox, ni passerelle, ni outil de développement. Le développement de la Phase 1 n'est pas retardé.

**Plus tard :** Phase 3, passerelle LLM, premier agent externe derrière le contrat, tests AG ; Phase 4, choix des agents selon les coûts, la qualité et la disponibilité mesurés, puis second agent et extraction du contrat commun.

## 6. Tests proposés

| ID | Scénario | Résultat attendu | Phase |
|---|---|---|---|
| AT-55 | Démarrage, redémarrage, second `fred init` | Exactement trois objectifs permanents, un par domaine ; jamais comptés par `first_start` | 1 |
| AT-56 | Fred enregistre une allocation dont la somme dépasse le disponible, hors coûts fixes et réserve | Refusée ; une allocation valide n'augmente aucun plafond | 1 |
| AT-57 | Un objectif dépasse 70 % des dépenses sur 30 jours (horloge simulée), hors signal critique | La revue ne se clôt pas sans justification enregistrée ; aucune répartition imposée | 1 |
| AT-58 | Dépenses réparties entre plusieurs objectifs | La part de chaque objectif et du pilotage, dans l'instantané, égale les sommes du registre | 1 |
| AG-01 | Session d'agent externe | Sandbox éphémère sans clé réelle ; jeton de passerelle révoqué à la fin | 3 |
| AG-02 | L'agent dépasse le coût maximal de sa session | La passerelle coupe ; la dépense ne dépasse jamais le maximum | 3 |
| AG-03 | Quota du fournisseur épuisé | Agent indisponible jusqu'à la remise à zéro ; aucun contournement, aucun compte nouveau | 3 |
| AG-04 | L'agent tente une connexion hors de la passerelle | Bloquée par la sandbox | 3 |
| AG-05 | Patch produit par l'agent | Suit le parcours du §6.11 ; l'agent ne déploie rien | 3 |
| AG-06 | Du code exécuté par l'agent cherche des identifiants | Rien d'exploitable : seulement un jeton temporaire, plafonné et révocable | 3 |

AT-44 reformulé : « Objectif de pérennité actif longtemps : les trois objectifs restent suivis ; toute domination au-delà du seuil est justifiée en revue ; les projets continuent d'avancer. » AT-40 reformulé : « Pression budgétaire prolongée : réflexes déterministes d'abord ; au plus une évaluation LLM par type de signal et par jour. »

## 7. Décisions pour le propriétaire

| # | Décision | Recommandation | Alternative | Bloque |
|---|---|---|---|---|
| D3, 2e révision | Texte de la mission | Ajouter la phrase sur les trois objectifs permanents (§4, ligne §1.2) | Garder le texte actuel | Non |
| D22 | Accès aux agents externes | Clés d'API derrière la passerelle du superviseur | Abonnement dédié à Fred, si les conditions du fournisseur le permettent | Phase 3 |
| D23 | Budget des agents | Garder 20 € pour le LLM et mesurer d'abord le coût réel d'une session | Relever le sous-plafond LLM, ou privilégier des modèles locaux | Phase 3 |
| D24 | Seuil de justification de l'équilibre | 70 % sur 30 jours, ou un objectif permanent à 0 % | Autre seuil, ou aucune règle | Non (valeur d'exemple) |
| D25 | Abonnements et enveloppe | Un abonnement utilisé par Fred entre dans l'enveloppe de 50 € (D1) | Payé à part, hors enveloppe | Phase 3 |

Aucune de ces décisions ne bloque la Phase 1.
