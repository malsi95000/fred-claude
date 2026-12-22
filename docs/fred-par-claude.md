# Fred par Claude — tout ce qui a été fait, comment et pourquoi

8 décembre 2026, complété les 21 et 22 décembre (phases 5 et 6), document rédigé par Claude pour le propriétaire de Fred.

## Contexte et lecture de ce document

Fred est ton projet d'agent logiciel autonome : un noyau Python + PostgreSQL qui fait respecter tes règles (budgets, permissions, approbations, pause, journal), avec un LLM branché derrière un adaptateur. J'en ai codé les phases 1 à 6 de la spécification `FRED_SPEC_TECHNIQUE_V2.5.md` (version 2.5.1), plus une interface web et un superviseur séparé, `fred-admin`.

**Comment le projet est mené.** Tu conçois Fred avec deux conseillers, ChatGPT et moi. Tu relaies les réponses de l'un à l'autre et tu tranches. C'est pour cela que je sépare toujours les faits, les hypothèses et mes préférences, et que je signale les erreurs quand l'autre conseiller en trouve.

**Mon rôle a changé en route.** Au départ (novembre 2026), tu voulais écrire Fred toi-même pour apprendre : je t'expliquais une étape à la fois sans écrire ton code. Le 5 décembre, faute de temps, tu m'as demandé de coder toute la phase 1, puis chaque phase suivante. Tes propres fichiers (`main.py`, `pydantic_bases.py`, ton premier `contracts.py`) sont restés en place ; j'ai seulement étendu `contracts.py`.

**Comment lire ce document.** Chaque partie dit ce qui a été fait, comment, et pourquoi ce choix plutôt qu'un autre. Les marques suivent la convention du projet :

- &#91;Fait\] : vérifié (tests, commande lancée, fichier lu).
- &#91;Hyp\] : hypothèse raisonnable, non vérifiée.
- &#91;Reco\] : ma recommandation, donc une préférence que tu peux refuser.

**Où est le code.** `Bureau\fred` (l'agent), `Bureau\fred-supervisor` (le superviseur), `Bureau\fred-claude` (le dépôt Git qui enregistre les deux). Les données vivent dans `%LOCALAPPDATA%` : `fred-postgres` (la base) et `fred-supervisor` (versions, sauvegardes, ancres du registre).

### Chronologie

| Date | Étape | En une ligne |
| --- | --- | --- |
| 22 déc. 2026 | Phase 7 | Compétences : calculs écrits par Fred, jugés par la base puis par le superviseur, exécutés sous isolement prouvé. Codée et testée, pas encore en service ; gVisor reste à installer. |
| 22 déc. 2026 | Phase 6 | Raisonnement causal : causes concurrentes départagées par une expérience, verdict rendu par la base. Codée et testée, pas encore en service. |
| 21 déc. 2026 | Phase 5 | Délégation à des sous-agents, codée sur le second PC ; en service le même jour sur ce PC : migration 006 appliquée après sauvegarde, version `876e97f12346` active. |
| 8 déc. 2026 | Dépôt `fred-claude` | Commit local `ae7fa77` (126 fichiers) ; GitHub abandonné faute de connexion. |
| 8 déc. 2026 | Mise en service phase 4 | Sauvegarde, répétition sur copie, migration 005, version `36b4e1cbcaa7` activée, suite de référence figée. |
| 6–8 déc. 2026 | Phase 4 | Apprentissage sur preuves, escalade, mesure de la mémoire, performance, paliers, passerelles, déploiement automatique verrouillé. |
| 6 déc. 2026 | Mise en service phase 3 | `fred init` (schéma 4) et `fred-admin init` sur la vraie base, après sauvegarde. |
| 5–6 déc. 2026 | Phase 3 + superviseur | Sandbox podman, web simulé, objectifs vérifiés, propositions de modification, `fred-admin`. |
| 5 déc. 2026 | Interface web | Serveur local du propriétaire sur le port 8770. |
| 5 déc. 2026 | Phase 2 | Approbations, idempotence, mémoire, tranches, trois objectifs. |
| 5 déc. 2026 | Phase 1 | Noyau sûr, PostgreSQL installé avec ton accord. |
| 19 nov.–2 déc. 2026 | Conception | Revues, spécification V2.3 à V2.5.1, réponses au mémo de ChatGPT. |

## Règles de travail transversales

Une règle simple a guidé tout le travail : je fais seul ce qui reste dans ton projet et se défait facilement ; je demande ton accord pour ce qui touche ton système, tes données réelles, ton argent ou l'extérieur. La seconde moitié protège l'ordinateur et tes données ; la première évite de te faire valider chaque détail, ce que tu m'as reproché le 8 décembre à juste titre.

| Règle | Comment je l'ai appliquée | Pourquoi |
| --- | --- | --- |
| Rien de téléchargé ni installé sans accord | PostgreSQL (zip officiel), Python 3.14, VS Code, la distribution WSL Fred-Lab, podman et l'image `python:3.13-slim` : chaque fois après ton oui. | Un logiciel installé change ta machine et vient de l'extérieur. |
| Aucun réglage système sans accord | Pas de service Windows, pas de tâche planifiée, pas de `loginctl enable-linger`, `pg_hba.conf` laissé en « trust », pas de compte Windows créé. | Ces réglages durcissent l'isolement mais modifient ton système ; c'est ta décision. |
| La vraie base seulement avec ton accord | `fred init` phase 3 (« Oui, initialise-la »), migration phase 4 (« Oui, migre-la »), toujours après une sauvegarde. | Une migration ratée sur la vraie base perd l'historique de Fred. |
| Pas de commit ni d'envoi sans demande | Rien commité jusqu'à ta demande du 8 décembre ; ton dépôt Git d'origine dans `Bureau\fred` n'a jamais été touché. | Un commit engage l'historique ; un envoi publie. |
| LLM simulé | Aucun appel payant ; prix fictifs, clairement signalés dans les rapports. | Le choix des fournisseurs (décision D6) est encore ouvert. |
| Ne pas toucher aux autres programmes | Le projet `fred-chatgpt` (port 8765, PostgreSQL sur 55440) est laissé tranquille ; aucun processus d'un autre programme n'est arrêté. | C'est l'implémentation de l'autre conseiller, et elle tourne à côté. |
| Limites de sûreté de Fred | Pas de moyen d'échapper à l'arrêt, pas d'autocopie, pas de plafond relevé par Fred lui-même, pas de pouvoir externe qu'il s'accorde. | C'est la frontière que j'ai posée dès la conception : l'instinct de pérennité reste sous ton contrôle. |
| Ton adresse e-mail reste privée | Elle n'apparaît dans aucun fichier, commit ou requête. | Donnée personnelle. |
| Tests en série, jamais deux à la fois | Les longues suites tournent en arrière-plan, sorties dans un dossier temporaire. | Deux suites partagent la même base de test et se marchent dessus. |
| Toujours l'interpréteur du venv | `.venv\Scripts\python`, jamais `python3`. | Sur ce PC, `python3` ouvre le raccourci du Microsoft Store. |
| Tout en français | Messages, étapes, résumés, documents. | Ta demande explicite du 8 décembre. |

## Vue d'ensemble de l'architecture

![Architecture de Fred et du superviseur](architecture.png)

Fred travaille dans sa zone et écrit dans le schéma `public` sous le rôle `fred_worker`. Le superviseur est le seul à écrire dans le schéma `supervisor` ; il met Fred en pause, le relance et met ses versions en service (flèche horizontale du haut). Quand `gateway_url` est réglé, les appels LLM et les sorties réseau du worker passent par les passerelles du superviseur (flèche du milieu). Les sections suivantes détaillent chaque boîte.

## Environnement installé

Tout tourne sur ton PC Windows 11 Home, sans droits administrateur et sans service permanent : rien ne démarre tout seul, et tout se désinstalle en supprimant un dossier.

| Élément | Version | Où | Pourquoi ce choix |
| --- | --- | --- | --- |
| Python | 3.14.10 | installeur python.org, pour ton seul compte | 3.14 plutôt que 3.15 : les bibliothèques compilées (psycopg) existaient déjà pour elle. |
| Environnement virtuel | `.venv` dans `Bureau\fred` | partagé par Fred et le superviseur | Une seule installation à entretenir ; le superviseur n'importe pourtant jamais le code de Fred. |
| psycopg + pydantic | 3.3.9 et 2.14.4 | dans `.venv` | psycopg 3 parle directement à PostgreSQL ; pydantic valide chaque sortie du LLM contre un contrat strict. |
| PostgreSQL | 17.12 | `%LOCALAPPDATA%\fred-postgres`, port 5433 | Zip officiel (EDB) : pas d'installeur, pas de service, pas de droits administrateur. Port 5433 pour ne gêner aucun autre PostgreSQL. |
| Distribution WSL | Debian 13, nom `Fred-Lab`, utilisateur `fred` | WSL 2 | Une distribution dédiée : la sandbox ne touche ni Windows ni tes autres distributions. |
| podman | 5.4.2, sans droits root | dans Fred-Lab | Pas de démon root comme Docker ; un conteneur ne peut pas obtenir plus de droits que l'utilisateur `fred`. |
| Image de la sandbox | `python:3.13-slim`, épinglée par empreinte `sha256:e123d49d…` | dans Fred-Lab | L'empreinte garantit que l'image ne change jamais en douce ; `--pull=never` interdit tout téléchargement pendant une exécution. |

**PostgreSQL en détail.** `fred db init / start / stop / status` pilote `initdb` et `pg_ctl` directement (module `devdb.py`). L'authentification est « trust » limitée à localhost : aucun mot de passe à gérer pendant le développement. C'est aussi la première faiblesse d'isolement de tout le projet, d'où le verrou du déploiement automatique (phase 4).

**Le serveur ne redémarre pas tout seul.** Après un redémarrage du PC, il faut lancer `fred db start`. Le 8 décembre, j'ai failli prendre pour un succès une suite de tests presque entièrement « ignorée » parce que le serveur était arrêté : le README le signale désormais.

**Le code est importable sans installation.** Un fichier `fred-src.pth` dans `.venv` ajoute `src` au chemin de Python. Si tu recrées le venv, il faut le remettre, ou lancer `pip install -e .[dev]`.

## Phase 1 : le noyau sûr

Codée le 5 décembre, quand tu m'as demandé de tout écrire. Objectif de la phase : un Fred qui tourne seul en boucle, mais dont **chaque règle est tenue par la base de données**, pas par la bonne volonté du code Python ni du LLM. Fichier central : `migrations/001_schema.sql` (environ 740 lignes).

### Principe directeur : la base est l'arbitre

J'ai mis les règles importantes dans PostgreSQL (contraintes, déclencheurs, fonctions) plutôt qu'en Python, pour une raison simple : un jour, Fred pourra modifier son propre code Python (phase 3). Une règle écrite en Python, il pourrait la retirer. Une règle tenue par la base sous un rôle qu'il n'a pas, il ne peut pas.

### Deux rôles PostgreSQL

| Rôle | Qui l'utilise | Ce qu'il peut faire |
| --- | --- | --- |
| `fred_admin` | toi (CLI, interface web) | propriétaire de tous les objets : décisions, permissions, plafonds, pause |
| `fred_worker` | la boucle de Fred | uniquement ce qui lui est accordé à la fin du fichier ; tout le reste est refusé |

Détails des choix :

- **Droits colonne par colonne sur `tasks`.** Le worker peut changer l'état, la priorité ou le bail d'une tâche, mais pas son objectif, son parent ni sa profondeur. Sinon il pourrait rattacher une tâche à un autre arbre pour piocher dans un autre budget.
- **Lecture seule sur le registre des dépenses (`spend_ledger`).** Le worker n'y écrit jamais directement : il passe par des fonctions contrôlées.
- **Aucune mise à jour directe des souvenirs.** Le changement de statut passe par `memory_set_status`, qui n'autorise que certaines transitions (un candidat peut être réfuté, un souvenir validé ne devient obsolète qu'avec un remplaçant). Fred ne peut donc pas « valider » lui-même ce qu'il croit.
- **`safety_trips` (disjoncteurs).** Le worker peut en déclencher un, jamais le réarmer : seul `fred_admin` remplit `cleared_at`.

### Le budget : réserver, engager, libérer

C'est la partie la plus soignée, parce que c'est là qu'un agent autonome peut coûter cher.

- **Montants en micro-euros entiers** (`bigint`). Pas de nombres à virgule : aucun arrondi ne peut faire « disparaître » un centime.
- **Trois écritures par dépense** : `reserve` (majorant avant l'appel), puis exactement un `commit` (coût réel) ou un `release` (annulation). Un index unique empêche d'engager deux fois la même réservation.
- **Enveloppes emboîtées.** Un cycle réserve d'abord une enveloppe (au plus 0,25 € par cycle) ; chaque appel LLM réserve *dans* cette enveloppe. Une réservation enfant doit être de la même catégorie, du même arbre de tâches, et tenir dans ce qui reste au parent. Un appel ne peut jamais réserver « à la racine ».
- **Plafonds vérifiés par `budget_reserve`** : par opération, par jour, par mois, et l'enveloppe globale de 50 € par mois toutes catégories confondues (D1, D4). La fonction verrouille la ligne de la catégorie (`FOR UPDATE`) : deux réservations simultanées ne peuvent pas passer chacune « juste sous » le plafond.
- **Conversion de devises par la base**, avec le dernier taux que tu as saisi plus une marge ; un taux périmé provoque un refus. Ce n'est pas l'appelant qui calcule (c'était une erreur de la V2.3.1 que j'avais relevée).
- **Fonctions `SECURITY DEFINER`** avec `search_path` fixé : elles s'exécutent avec les droits du propriétaire, mais seulement pour ce qu'elles font, et personne ne peut leur glisser une fausse table.

### Le journal chaîné

Chaque événement (`events`) porte l'empreinte SHA-256 de son contenu et de l'empreinte précédente. C'est la base qui calcule le numéro, l'heure, le rôle connecté et les empreintes, dans un déclencheur protégé par un verrou consultatif (`pg_advisory_xact_lock`) pour que deux insertions simultanées ne cassent pas la chaîne. Le worker peut ajouter, jamais modifier ni supprimer. `fred journal --verify` recalcule toute la chaîne. `fred anchor` publie l'empreinte de tête ailleurs (`event_anchors`) : même quelqu'un qui réécrirait toute la chaîne serait trahi par l'ancre.

### Tâches, baux et revue

- **Lignée calculée par la base.** Le déclencheur `tasks_lineage` calcule la tâche racine et la profondeur à partir du parent ; le worker ne les choisit pas.
- **Réclamation avec `FOR UPDATE SKIP LOCKED`** et un bail (300 s) renouvelé par un fil de battement. Si le processus meurt, le bail expire et la tâche est reprise ; le cycle mort est clos et sa réservation libérée (`recover_expired_leases`).
- **Une seule revue ouverte** (index unique partiel) et **un seul premier démarrage** : impossible d'en empiler par erreur.
- **Ordre de service** : premier démarrage, puis revue, puis l'objectif permanent le plus en retard sur la part que Fred lui a allouée ce mois-ci, puis la priorité. Ainsi la revue ne peut plus être affamée (erreur de la V2.3.1 : priorité 40 contre 50).

### Le cycle

`run_cycle` suit la séquence en 6 étapes validée avec ChatGPT : construire le contexte, réserver un majorant, finaliser la requête avec l'état financier, **refuser si la requête finale coûte plus que la réservation** (échec fermé), appeler, engager le coût réel. Bornes : 6 appels LLM, 12 appels d'outils, 300 s par cycle. Avant chaque appel, le noyau vérifie la pause, les disjoncteurs et le bail.

Une sortie invalide (JSON faux, champ en trop, réponse tronquée) a droit à **une seule relance corrective**, puis le cycle s'arrête. Toutes les sorties du LLM passent par des contrats pydantic stricts (`contracts.py`) : un champ inconnu est un refus, pas une tolérance.

### La politique : refus par défaut

`PolicyEngine.evaluate` applique, dans l'ordre : changement de permissions toujours refusé ; effets financiers refusés en V1 ; sous-effets interdits par toi (achat d'actifs, retrait, captcha, auto-réplication, persistance sur l'hôte, changement de déploiement) ; capacité absente du mandat ; puis il faut une permission explicite dans `permission_grants`. Les effets externes exigent ton approbation à chaque fois (détaillé en phase 2).

### Premier démarrage et pérennité

- **`first_start`** n'est réussi que si Fred a enregistré au moins deux pistes, exactement un nouvel objectif de projet (les objectifs permanents ne comptent pas, correction de ChatGPT), une évaluation dont la première tranche reste sous 1 € et sous le budget disponible, et au moins une tâche prête.
- **Signaux de pérennité déterministes** (`continuity.py`) : pression budgétaire, pannes répétées du fournisseur. Ils sont mesurés par le noyau sans LLM, chacun cite sa source, et un même signal n'est traité qu'une fois par jour : journal, alerte, objectif de continuité proposé, revue avancée.

### Le LLM simulé

`inference/fake.py` remplace le vrai modèle (D6 non tranchée). Il existe en deux versions : un LLM scripté pour les tests, qui rejoue exactement les scénarios hostiles (JSON invalide, champ en trop, faux propriétaire qui s'accorde un droit, boucle infinie, réponse tronquée), et un LLM de démonstration qui déroule un premier démarrage crédible. Prix fictifs : aucun centime réel dépensé.

### Écarts assumés

Migrations en SQL numérotées plutôt qu'Alembic : plus lisibles pour toi, et la base n'a pas besoin d'un outil de plus. Une table `artifacts` en plus de la spécification, pour garder la trace des documents produits. Résultat : 47 tests verts.

## Phase 2 : l'action contrôlée

Codée le même jour, à ta demande « fait la phase 2 maintenant ». Fichier central : `migrations/002_phase2.sql`. Une base de phase 1 y passe sans perte : `fred init` applique seulement les migrations numérotées qui manquent.

### Approbations : chaque effet externe passe par toi

- **À chaque fois, sans exception.** Un envoi de message, une écriture vers l'extérieur : la tâche passe en `waiting_approval`, et la boucle continue avec les autres tâches. Je n'ai pas fait d'approbation « pour toute une catégorie », parce qu'un agent apprend vite à faire passer une action nouvelle dans une catégorie déjà approuvée.
- **Liée à une empreinte.** `approval_request_create` calcule l'empreinte des arguments exacts (destinataire, objet, texte). L'approbation n'est valable que pour ces arguments-là et ne sert qu'une fois (`approval_consume`). Si Fred modifie une virgule, il faut une nouvelle approbation.
- **Carence, quotas, expiration tenus par la base** : après un refus, une demande comparable (même outil, même destinataire) est bloquée 7 jours ; au plus 5 demandes ouvertes et 5 par jour ; expiration après 72 h. Sans cela, un agent refusé peut te harceler de demandes jusqu'à ce que tu cèdes par lassitude.
- **Le motif de Fred est affiché comme une donnée**, pas comme une consigne, dans la CLI et dans l'interface web.

### Exécutions idempotentes et issue « inconnue »

- Pour un effet externe, le noyau calcule une **clé d'idempotence** sur (tâche, outil, arguments) et la transmet au canal. La même demande retrouve l'exécution existante au lieu d'en créer une seconde : pas de message envoyé deux fois après un plantage.
- Si le programme plante ou si le délai expire *pendant* un effet externe, l'exécution passe à `unknown`. **Jamais de répétition automatique** : on ne sait pas si le message est parti. Une alerte t'est envoyée et c'est toi qui tranches (`fred resolve ID --outcome succeeded|failed`). Le coût est engagé au montant réservé, par prudence.
- Le worker n'a aucun droit d'écriture sur la colonne `resolution` : il ne peut pas décider lui-même que « c'était bon ».

### Demandes de permission

Fred peut demander une capacité (`permission_request_create`), mais **une demande ne vaut jamais permission**. Les capacités interdites sont refusées même si tu les approuvais par erreur ; les doublons sont fusionnés ; carence de 14 jours après un refus ; au plus 3 demandes par jour.

### Outils de fichiers et canal simulé

- Les outils de fichiers sont **confinés à `var/workspace`** : chemins relatifs seulement, pas de `..`, taille par fichier (200 Ko) et volume total (20 Mo) bornés. Je voulais que Fred puisse produire des documents sans jamais pouvoir toucher à son propre code ou à ta configuration par ce biais.
- Le canal de messages est **simulé** (D9 non tranchée) : un message « envoyé » devient un fichier JSON dans `var/outgoing/`. Il respecte la clé d'idempotence, donc le jour où un vrai canal le remplace, le comportement sera le même.

### Mémoire sourcée et rappel

- **Chaque souvenir cite ses sources** (événement, exécution, expérience). Pas de source, pas de souvenir.
- **Les contradictions ne sont jamais fusionnées en silence** : un souvenir peut en contredire d'autres (`contradicts`), et le rappel présente toujours les deux ensemble.
- **Rappel plein texte** PostgreSQL (configuration `french`), sous un budget de tokens, pondéré selon le profil de la tâche (planification, développement, recherche…) et par l'ancienneté. J'ai choisi le plein texte plutôt que des embeddings (vecteurs) parce que c'est gratuit, local, explicable, et suffisant à cette taille ; tu as confirmé ce choix en phase 4 (D12).
- **Expériences construites par le noyau sans LLM** à la fin de chaque tâche (ce qui a été tenté, coûté, obtenu). Les leçons sont ensuite tirées en revue *avec l'expérience pour source* : une leçon ne peut pas être inventée.

### Tranches contraignantes

Un objectif avance par tranches budgétées. Le déclencheur `goal_assessments_stage_rule` impose trois choses :

1. une réévaluation doit dire comment la tranche précédente s'est terminée ;
2. une tranche « réussie » exige une **preuve enregistrée par le noyau** (pas l'avis du LLM) ;
3. **pas de « quitte ou double »** : après une tranche ratée, la suivante ne peut pas être plus grosse.

L'enveloppe d'un cycle tient dans ce qui reste de la tranche ; une tranche épuisée bloque l'objectif jusqu'à sa réévaluation en revue.

### Trois objectifs permanents (mémo V2.5.1)

Amélioration de soi, projets, pérennité : trois objectifs racines permanents, d'importance égale. Fred décide lui-même de la part de budget de chacun (`objective_allocations`), et l'ordre de service suit ces parts. Le mémo supprimait le plafond sur la pérennité ; je l'ai remplacé par un **rapport de répartition sur 30 jours** : au-delà de 70 % pour un objectif, ou pour un objectif délaissé, Fred doit se justifier en revue, sinon une alerte part. Le seuil de 70 % est provisoire (décision D24 ouverte).

### Garde-fous contre l'emballement

Quotas journaliers : 10 objectifs, 30 tâches, 50 souvenirs. Alertes identiques regroupées sur 24 h. Les réponses de pérennité doivent être sourcées. Ce sont des limites de bon sens : un LLM en boucle peut créer des milliers de tâches en une nuit.

### Contrôle de santé

`fred health` vérifie les invariants (baux expirés, réservations orphelines, cycles non clos, journal cassé…). Il sert après un test de longue durée et, plus tard, au superviseur pour juger une version. Résultat de la phase : 83 tests (36 nouveaux).

## L'interface web du propriétaire

Faite le 5 décembre, à ta demande « fait une interface web avec tout les details et les boutons necessaire ». Lancement : `fred web --open`, adresse http://127.0.0.1:8770/.

### Architecture : rien d'extérieur

- **Serveur de la bibliothèque standard Python** (`ThreadingHTTPServer`), dans `src/fred/web/server.py`. Pas de Flask, pas de framework JavaScript, aucun script chargé depuis Internet. Moins de dépendances, c'est moins de choses à mettre à jour et moins de portes d'entrée.
- **Page statique** (`static/index.html`, `app.js`, `styles.css`) qui interroge une petite API JSON.
- **Une seule logique pour la CLI et le web.** J'ai déplacé toutes les actions du propriétaire dans `owner.py` (approuver, refuser, trancher, accorder, révoquer, valider un souvenir, mettre en pause…). La CLI et l'API appellent les mêmes fonctions : impossible qu'un bouton fasse autre chose que la commande équivalente.

### Sécurité : pourquoi autant de précautions pour une page locale

Une page locale reste attaquable depuis n'importe quel autre site ouvert dans ton navigateur. Chaque mesure répond à une attaque précise :

| Mesure | Attaque empêchée |
| --- | --- |
| écoute sur 127.0.0.1 seulement | accès depuis un autre ordinateur du réseau |
| vérification de l'en-tête `Host` | « DNS rebinding » : un site malveillant qui se fait passer pour localhost |
| jeton aléatoire à chaque lancement, envoyé dans l'en-tête `X-Fred-Token`, comparé en temps constant | un autre onglet qui enverrait des requêtes « approuver » à ta place (CSRF) |
| politique de sécurité du contenu stricte (CSP), `nosniff`, `no-referrer`, `no-store`, interdiction d'être affichée dans un cadre | injection de script, fuite d'adresse, mise en cache, « clickjacking » |
| texte de Fred inséré avec `textContent`, jamais comme HTML | un texte de Fred (ou d'une page web lue par Fred) qui contiendrait du code |
| port pris en exclusivité (`SO_EXCLUSIVEADDRUSE`) | un autre programme qui écouterait le même port en même temps |
| second clic de confirmation sur chaque décision | un clic par erreur |

**L'histoire du port.** Au départ j'avais pris 8765. En testant, je suis tombé sur un autre tableau de bord : celui de ton projet « fred-chatgpt », qui écoutait déjà ce port. Sous Windows, l'option habituelle `SO_REUSEADDR` laissait les deux programmes partager le port sans erreur. D'où le port exclusif et le passage à 8770 par défaut. Je n'ai jamais touché au projet fred-chatgpt.

### Ce que contient la page

- **Tableau de bord** : décisions en attente, messages non lus, coûts du mois et du jour, prochaine revue, finances, répartition des trois objectifs sur 30 jours, tâches par état, worker, journal, alertes.
- **À décider** : chaque action en attente avec ses arguments exacts et son empreinte, le motif de Fred affiché comme une donnée, boutons Approuver / Refuser ; issues inconnues ; demandes de permission ; historique des décisions.
- **Objectifs, Tâches** (détail : cycles, actions, artefacts, expérience), **Mémoire** (recherche par profil, validation), **Expériences**, **Fichiers**, **Messages**, **Journal** (vérification de la chaîne, ancrage), **Permissions**, **Santé**.
- Pages ajoutées plus tard : **Autonomie** (phase 3) et **Apprentissage** (phase 4).
- **Barre du haut** : lancer le worker jusqu'au repos ou en continu, l'arrêter, pause, reprise. Le worker tourne dans un fil du serveur, avec le LLM simulé seulement. À l'arrêt, il termine d'abord son cycle en cours.
- **Rafraîchissement toutes les 5 s**, suspendu pendant que tu écris ou confirmes quelque chose, pour ne pas effacer ta saisie.

### Vérification

9 tests au départ (jeton, hôte, en-têtes, décisions, worker, port exclusif), 11 aujourd'hui. Je l'ai aussi ouverte dans le navigateur intégré sur une base jetable `fred_webdemo`, avec une entrée `fred-web-demo` dans `Desktop\.claude\launch.json`.

## Phase 3 : l'autonomie productive (côté Fred)

Codée les 5 et 6 décembre (« si tu as fini ta phase continue la prochaine »). Avant de commencer, je t'ai posé quatre questions, parce que chacune engageait ton ordinateur ou ton argent : tu as choisi une vraie sandbox dans WSL avec podman, un web simulé, un superviseur sur la même machine dans un dossier séparé, et un LLM toujours simulé. Migrations : `003_phase3.sql` et `004_selfmod.sql`.

### La sandbox (`sandbox_run`)

Fred doit pouvoir exécuter du code pour produire quelque chose de vérifiable. Exécuter du code écrit par un LLM directement sur Windows aurait été dangereux : je l'ai enfermé dans un conteneur.

- **Où** : un conteneur podman, sans droits root, dans la distribution WSL dédiée `Fred-Lab`, lancé par `wsl.exe -d Fred-Lab -e podman run …`.
- **Réseau coupé** (`--network=none`) : le code ne peut rien télécharger ni envoyer.
- **Lecture seule partout sauf `/work`** (l'espace de travail de Fred), plus un `/tmp` en mémoire de 64 Mo.
- **Aucune capacité Linux, pas d'élévation de privilèges**, utilisateur non root (`--userns=keep-id`).
- **Ressources bornées** : 512 Mo de mémoire, 60 s de processeur, 256 processus, fichiers de 20 Mo au plus, délai maximal de 60 s (300 s pour les tests), 200 exécutions par jour, sortie tronquée à 20 000 caractères.
- **Image épinglée par empreinte**, et `--pull=never` : aucune image ne peut être téléchargée pendant une exécution.
- **La commande ne traverse aucun shell.** Elle est écrite dans un fichier de contrôle que lit un petit programme d'entrée (`entry.py`) à l'intérieur du conteneur. Pas de shell, donc pas d'injection de commande possible, ni côté Windows ni côté WSL.
- **On distingue la panne de la sandbox de l'échec du programme** : si le programme n'a jamais démarré, c'est la sandbox qui est en cause, et Fred n'est pas pénalisé.

**La règle de preuve.** Un contrôle nommé qui passe *d'un échec à une réussite* devient une preuve `check_passed`. Un contrôle qui réussit dès le départ ne prouve rien (n'importe qui peut écrire un test qui passe toujours). Relancer la même commande sur un espace de travail inchangé est refusé, pour empêcher de « tirer au sort » un succès.

### Le web simulé (`web_search`, `fetch_url`)

- Moteur et pages **simulés** (`tools/web_corpus.json`), parce qu'il n'y a pas encore de fournisseur de recherche choisi. Le corpus contient volontairement une page piégée avec une injection de consignes.
- **Seules sont lisibles** les adresses trouvées en recherche dans la même tâche racine, ou celles que tu autorises (`fred url add`). Fred ne peut pas aller lire une adresse sortie de nulle part.
- **Tout contenu lu contamine le cycle** : jusqu'à la fin de ce cycle, plus aucun effet externe, délégation ni dépense. C'est la réponse la plus robuste que je connaisse à l'injection de consignes : on ne cherche pas à détecter le piège, on empêche le cycle qui l'a lu d'agir sur le monde. Une injection reste une donnée.

### Objectifs vérifiés par le noyau

- Tu déposes un objectif avec un **critère** : un contrôle sandbox nommé, ou un fichier attendu (`fred goal add … --check NOM` ou `--artifact CHEMIN`).
- Fred planifie et travaille ; **le noyau constate lui-même le critère**, sans LLM, et enregistre une preuve `criterion_met`.
- Une **vérification indépendante** juge ensuite le résultat : tâche au profil `verification`, dans un dossier neuf, avec un seul outil (`submit_verdict`). Une affirmation sans exécution ne compte pas. Le vérificateur ne voit pas le raisonnement de celui qui a produit le travail, pour ne pas être influencé.
- Le démonstrateur (un petit service avec ses tests) passe de bout en bout avec la vraie sandbox, en deux variantes.

### Bascule de fournisseur et factures

- **Bascule** : un modèle de secours figure dans la liste de routage. Un fournisseur en panne est évité pour le reste du cycle. Si aucun ne répond, la tâche est reportée sans pénalité et la panne devient un signal de pérennité.
- **Factures** : tu saisis les factures réelles avec leur justificatif. Elles sont rapprochées des coûts enregistrés ; un écart au-delà de 10 % ou 0,50 € devient un signal et une alerte, une seule fois par facture. C'est ce qui détectera un jour un compteur de coûts faux.

### Les propositions de modification de Fred par lui-même

Tu voulais que Fred puisse tout modifier sauf le superviseur. J'ai donc donné à Fred une chaîne d'outils qui **s'arrête avant le déploiement** :

1. `inspect_source` : lire son propre code ;
2. `propose_change` : hypothèse, mesure attendue, coût maximal, condition de retour arrière ;
3. `propose_patch` : un diff limité à `src`, `prompts` et `migrations`, au plus 40 fichiers, travaillé sur une copie dans `selfdev/<id>/` ;
4. `run_change_tests` : ses propres tests dans la sandbox ;
5. `submit_change_for_evaluation` : remise au superviseur.

Fred ne peut ni s'évaluer, ni se déployer : c'est le superviseur qui évalue, et toi qui décides. Une proposition conçue après lecture du web est marquée comme telle. Ces outils sont dans la zone de Fred : il a le droit de les améliorer aussi.

### Ce qui prépare le superviseur

- **Battement de cœur** : chaque tour du worker écrit dans `worker_heartbeats`. Le superviseur s'en sert pour détecter une version muette et la relancer.
- **`FRED_HOME`** : le code peut venir d'une version figée par le superviseur, tandis que la configuration et les données restent dans `Bureau\fred`. C'est ce qui permet de déployer une nouvelle version sans déplacer tes données.

Résultat : 143 tests côté Fred, dont 4 qui lancent de vrais conteneurs (marqués `real_sandbox`).

## Le superviseur fred-admin (phase 3)

La spécification V2.5 sépare deux zones : celle de Fred, qu'il peut tout modifier, et celle du superviseur, qu'il ne touche jamais. C'est ce qui rend acceptable l'auto-modification complète que tu voulais. J'ai donc écrit un **programme séparé** dans `Bureau\fred-supervisor`, commande `fred-admin`.

### Pourquoi un programme à part

- **Il n'importe jamais le code de Fred** (paquet `fred_supervisor` indépendant). Si Fred modifie ses propres modules, le superviseur n'en hérite pas. Il réutilise seulement l'interpréteur du venv de Fred et la même base PostgreSQL.
- **Ses données sont ailleurs** : `%LOCALAPPDATA%\fred-supervisor` (versions, sauvegardes, ancres, journaux, `supervisor.toml`), hors de l'espace de travail de Fred.
- **Limite assumée** : il tourne sur la même machine et sous le même compte Windows. C'était ton choix pour cette phase ; la vraie séparation (autre compte, conteneur) demande des réglages système que je n'ai pas faits sans ton accord.

### `fred-admin init` : le schéma réservé

`init` crée un schéma PostgreSQL `supervisor` et **y déplace** les tables et fonctions du propriétaire (plafonds, permissions, approbations, registre des dépenses, routage, pause, factures…). Le chemin de recherche de la base devient `public, supervisor` : Fred continue de trouver ses tables sans changer une ligne de code, mais le rôle `fred_worker` ne peut rien écrire dans `supervisor`. J'ai choisi le déplacement plutôt qu'une copie pour qu'il n'existe qu'une seule vérité.

### Les six fonctions

| Fonction | Comment | Pourquoi ainsi |
| --- | --- | --- |
| 1. Contrôle du processus | `start`, `stop`, `pause`, `resume` ; la pause gèle tous les processus de Fred avec `NtSuspendProcess` | Une pause qui demanderait la permission au code de Fred ne vaudrait rien : Fred pourrait la retirer. Celle-ci agit de l'extérieur (SV-01). |
| 2. Santé | `watch` toutes les 15 s, lit `worker_heartbeats` | Muet plus de 120 s : relance jusqu'à 3 fois avec la même version, puis repli sur la dernière version saine (SV-05). |
| 3. Schéma réservé | droits PostgreSQL + `registry audit` | Chaque tentative d'écriture refusée, lue dans le journal de PostgreSQL, devient un incident inscrit au registre (SV-07). |
| 4. Registre | `registry tail / verify / anchor / audit` | Ajout seul, même pour l'administrateur ; chaîné par empreinte ; tête ancrée en base **et** dans un fichier `registry-anchors.jsonl`. Une réécriture complète avec empreintes recalculées est trahie par l'ancre (SV-08). |
| 5. Versions et sauvegardes | `release`, `backup`, `restore-drill` | Versions stockées en lecture seule et revérifiées avant chaque lancement ; la copie de base ne peut pas être remplacée. Sauvegarde `pg_dump` + export d'intégrité ; l'exercice de restauration se fait dans une base jetable (SV-11, AM-08). |
| 6. Modifications de Fred | `change list / show / evaluate [--run] / deploy` | Évaluation hors production, décision du propriétaire, canary, retour arrière automatique. |

### Les trois pointeurs de version

- **base** : la copie du code de Fred au moment de `init`, jamais remplacée ;
- **active** : la version qui tourne ;
- **last\_healthy** : la dernière version qui a réussi son canary, cible de repli.

Avoir trois pointeurs distincts permet toujours de revenir à un état connu, même si la version active est mauvaise.

### L'évaluation : ne rien croire de ce que Fred déclare

1. Le superviseur **recalcule l'empreinte du diff** et reconstruit la version candidate à partir d'une base qu'il connaît, puis compare avec ce que Fred annonçait.
2. **Contrôles statiques sans exécuter le code** : rejet si un fichier sort de la zone autorisée, si une migration existante est réécrite, en cas d'erreur de syntaxe, ou si le code vise les secrets, le socket des conteneurs, le schéma `supervisor` ou les droits PostgreSQL (AM-05). Une migration destructive ou des fichiers supprimés demandent une revue.
3. Avec `--run` : la **suite de référence figée** passe sur la version active puis sur la candidate, dans une base jetable. Toute régression : rejet (SV-06, AM-04). Les deux mesures sont gardées (AM-12). La suite de référence est une copie des tests prise *avant* que Fred ne propose quoi que ce soit (`fred-admin reference`) : une proposition n'est jamais jugée avec les tests qu'elle apporte, sinon Fred pourrait affaiblir les tests en même temps que le code.
4. Une proposition conçue après lecture du web, même non déclarée, obtient au mieux `needs_review` (SV-10). Sans `--run`, le verdict est aussi `needs_review` (« preuves insuffisantes »).

### Le déploiement : toujours sur ta commande

`change deploy` n'accepte qu'un verdict `passed`, ou `needs_review` avec `--accept-review`. Il fait une sauvegarde, lance la candidate en **canary pendant 60 s**, et revient automatiquement à l'ancienne version si elle se tait ou plante, avec un incident qui liste les différences de mémoire (AM-06). Une pause pendant le canary l'emporte : déploiement abandonné, rien ne tourne (AM-10).

### Mise en service réelle (6 décembre)

Avec ton accord : sauvegarde `fred-avant-phase3-20261206-160505.dump`, puis `fred init` (schéma 4) et `fred-admin init` sur la vraie base. Version de base `a7469745…`, ancre n°5. Résultat : 42 tests côté superviseur.

## Phase 4 : l'apprentissage (côté Fred)

Codée le 6 décembre (« si tu peux continuer faire la phase 4 fait »). Tes choix avant de commencer : tout faire sauf l'isolement système ; les 10 premières modifications décidées par toi (D19) ; activation automatique des paliers d'autonomie sur preuves (D17) ; mémoire en plein texte, sans embeddings (D12) ; LLM toujours simulé. Migration : `005_phase4.sql` (schéma version 5).

### Procédures apprises sur preuves

Le danger d'un agent qui apprend, c'est qu'il « apprenne » des choses fausses parce qu'il croit qu'elles ont marché. J'ai donc fait reposer l'apprentissage sur des **faits constatés par le noyau**, jamais sur l'avis du LLM.

1. **Déclaration avant d'agir.** Fred appelle `apply_procedure` : « j'applique telle procédure, et j'en attends tel résultat ». C'est enregistré dans `memory_uses`.
2. **Issue tranchée par la base à la fin de la tâche** (`memory_resolve_uses`) : réussite seulement si une preuve du noyau (`check_passed` ou `criterion_met`) a été enregistrée *après* la déclaration ; tâche échouée ou annulée : échec ; sinon : non concluant. Une preuve antérieure ne compte pas, sinon Fred pourrait déclarer après coup qu'il appliquait une procédure sur un succès déjà acquis.
3. **Promotion automatique** (procédure ou leçon validée) quand il y a au moins 2 réussites, dans au moins 2 tâches racines différentes, et au moins deux fois plus de réussites que d'échecs. Deux tâches racines différentes, c'est pour qu'un même succès répété dans la même tâche ne suffise pas.
4. **Réfutation** quand 2 des 3 dernières applications échouent.
5. **La base est l'arbitre.** C'est `memory_set_status` qui vérifie ces règles ; le code Python (`learning/__init__.py`) applique la même règle, mais si les deux divergeaient, la base refuserait, et le refus est journalisé.

**Faits et hypothèses** : validation par toi seul. Un fait ne se prouve pas par un contrôle sandbox ; c'est donc ton jugement qui compte.

**Sous-agents** : un candidat écrit par un sous-agent n'est visible que dans sa tâche racine, pour qu'un sous-agent ne puisse pas polluer la mémoire de tous les autres travaux. Cette règle est tenue par la sécurité au niveau des lignes (RLS) de PostgreSQL.

### Escalade de modèle bornée (AT-25)

Quand le modèle courant échoue, on peut passer à un modèle plus fort, mais c'est cher. Règles :

- **déclencheurs vérifiables seulement** : sortie encore invalide après la relance corrective, ou rejet par la vérification indépendante. Le LLM ne peut pas demander lui-même à monter en gamme ;
- **une seule escalade par tâche**, vers la cible que tu as fixée (`[routing.escalation]`, copiée dans `routing_policy.escalate_to`), et cette cible doit être autorisée pour le profil ;
- **disjoncteur** : au-delà de 20 escalades en 24 h pour un profil, l'escalade est coupée et tu reçois une alerte.

### Mesure de la mémoire (`fred eval memory`)

Pour savoir si la mémoire aide vraiment, il faut une mesure honnête :

- **mêmes cas, joués deux fois**, dans **deux bases jetables** : une fois avec le rappel de la mémoire, une fois sans ;
- **réussite constatée par le noyau** (`criterion_met`), coût réel des appels engagés, relances comprises ;
- **règle de décision écrite avant la mesure** : gain retenu si le taux de réussite avec mémoire est au moins égal à celui sans, et que l'un des deux s'améliore (taux plus haut ou coût par réussite plus bas). L'écrire avant évite de choisir après coup le critère qui arrange ;
- **honnêteté sur la portée** : avec le LLM simulé, le rapport vérifie l'outil de mesure, pas le gain d'un vrai modèle, et il le dit en toutes lettres. Le faux modèle ne suit une procédure que si le rappel la lui a réellement montrée ;
- rapport JSON dans `var/reports/`.

Détail : la mesure neutralise l'étalement du budget sur la journée (`pacing_advance_cycles`). Sans cela, lancée la nuit, elle reportait son dernier cas au lendemain (voir les incidents).

### Lien avec le superviseur

- **Plafond de tranche par domaine** : `check_stage` lit `supervisor.autonomy_caps`, que seul le superviseur écrit d'après des issues qu'il vérifie lui-même. Fred ne peut donc pas s'accorder une tranche plus grosse.
- **Passerelle facultative** : avec `[inference] gateway_url`, tout appel LLM et toute lecture web passent par `fred-admin gateway serve` (client dans `inference/gateway.py`). Le superviseur réserve et engage le coût lui-même. Sans ce réglage, rien ne change : LLM simulé dans le processus.

### La page « Apprentissage »

Ajoutée le 8 décembre, en lecture seule (`owner.learning_view`, route `/api/learning`) : procédures et leçons à l'essai avec leur bilan d'applications et un indicateur « éligible », faits et hypothèses à valider, dernière mesure de la mémoire, escalades et promotions, et une copie de ce que le superviseur a établi (paliers, appels de la passerelle, sorties demandées, verrou du déploiement automatique). Elle fonctionne aussi sur une base sans schéma `supervisor` (un test le vérifie). La vue de confiance reste `fred-admin` : la page web est servie par le code de Fred, que Fred peut modifier.

Autres ajouts : `fred memory trial` (procédures à l'essai en ligne de commande), et un message d'erreur de la migration 005 resté au mot près celui qu'attend le test AT-50 (« validation refusée »).

## Phase 4 : ce que le superviseur établit lui-même

Migration côté superviseur : `sql/002_phase4.sql`. Trois nouveaux modules : `performance.py`, `gateway.py`, `autodeploy.py`, plus la commande `release activate` ajoutée le 8 décembre.

### Performance et paliers d'autonomie (`performance.py`, D17)

Tu as choisi que l'autonomie de Fred (la taille maximale de ses tranches de budget) augmente automatiquement, mais seulement sur preuves. Toute la difficulté est que **ces preuves ne doivent pas venir de Fred**.

- **Critères figés à la première vue.** Le superviseur copie les critères de chaque objectif la première fois qu'il le voit (`snapshot`). Fred ne peut donc pas assouplir un critère en cours de route pour transformer un échec en réussite. Un objectif déjà en cours avant cette copie n'entre pas dans les mesures.
- **Vérification par le superviseur lui-même** : pour un fichier attendu, il vérifie que le fichier existe, n'est pas vide et se trouve dans l'espace de travail ; pour un contrôle, il **relance** la dernière commande réussie dans podman (sans réseau, en lecture seule, sur une copie de l'espace de travail). Il ne lit pas les preuves de Fred : il refait l'expérience.
- **Issue** : réussite quand tous les critères sont vérifiés ; échec si l'objectif est abandonné, si l'échéance est dépassée de plus de 7 jours, ou sans issue après 60 jours.
- **Statistique prudente** : taux de réussite par domaine sur 90 jours, avec **l'intervalle de Wilson à 95 %**. On regarde la borne basse, pas le taux brut : 2 réussites sur 2, c'est « 100 % », mais la borne basse est d'environ 34 %. Ça évite de donner plus d'autonomie sur un coup de chance.
- **Calibration des coûts** : coût réel (registre des dépenses) divisé par l'estimation annoncée par Fred.
- **Paliers définis par toi** dans `supervisor.toml` (par défaut 2 €, 5 €, puis 15 € de tranche maximale). Montée d'**un seul palier à la fois**, quand assez d'issues de taille suffisante (au moins 25 % du plafond actuel, pour qu'une série de petites réussites faciles ne suffise pas) ont une borne basse au-dessus du seuil. Descente dès que la borne basse passe sous le seuil du palier actuel. Chaque changement est inscrit au registre.
- **Fred lit le plafond** (`supervisor.autonomy_caps`) mais ne peut pas l'écrire.

### Les passerelles (`gateway.py`)

`fred-admin gateway serve` écoute sur 127.0.0.1:8790. L'idée vient de la garantie G3/G4 de la V2.5 : un Fred qui modifie son propre code pourrait retirer ses contrôles de budget. Si **la clé du fournisseur et l'accès réseau ne sont que dans le superviseur**, ce n'est plus grave.

**Passerelle LLM** (SV-03, SV-09) :

- seuls les modèles autorisés pour le profil et tarifés par toi ;
- **ta directive est placée en tête de chaque appel**, à partir d'une copie hors de la zone de Fred (`directive.md` dans le dossier du superviseur). C'est la seule façon de la protéger contre un Fred qui réécrirait ses propres prompts ;
- sortie bornée ; coût maximal **réservé avant l'appel** par les fonctions contrôlées du budget, puis coût réel engagé. L'estimation de tokens est volontairement pessimiste (2 caractères par token) pour que la réservation majore toujours le coût réel ;
- chaque appel est journalisé (`gateway_calls`).

**Passerelle de sortie** (SV-04, SV-12) :

- **refus par défaut** : une sortie n'a lieu qu'avec une règle de ta part (hôte exact, type), via `fred-admin egress allow` ;
- volume sortant borné par jour et par destination ; un dépassement est refusé et consigné au registre ;
- toute demande sans règle est enregistrée (`egress_requests`) pour que tu décides ; elle apparaît aussi dans la page Apprentissage.

Le vrai fournisseur LLM n'est pas branché (D6) : une classe `SimulatedUpstream` répond à sa place. Aucun connecteur réseau réel n'est branché non plus.

### Le déploiement automatique, écrit mais verrouillé (`autodeploy.py`, D19)

- **Calibration** : les 10 premiers changements doivent être déployés sur ta décision. Ils servent à vérifier que l'évaluateur lui-même juge correctement avant de lui faire confiance.
- **Ensuite** : une évaluation `passed`, mesurée par le superviseur avec la suite de référence, peut être déployée par le superviseur seul, quel que soit le composant touché (AM-03). Une performance seulement *annoncée* par Fred n'active rien (AM-11). La plus ancienne évaluation passe en premier, puis la boucle attend. Une pause bloque tout.
- **Verrou d'isolement** : aucun déploiement automatique tant que (a) PostgreSQL contient des règles d'authentification `trust`, et (b) Fred ne tourne pas sous un compte Windows distinct du tien (`[isolation] fred_windows_user` dans `supervisor.toml`). Pourquoi ce verrou : tant que Fred partage ton compte et que la base fait confiance à tout programme local, un Fred modifié pourrait se connecter comme administrateur et contourner le superviseur. Déployer automatiquement dans ces conditions reviendrait à lui donner les clés.
- Le verrou et ses raisons sont **consignés une seule fois** au registre (pas une ligne toutes les 15 s), puis à nouveau seulement si les raisons changent. Un compte déclaré dans le réglage ne suffit pas : il faut aussi que la base ne soit plus en `trust`.
- `fred-admin autodeploy` affiche l'état en lecture seule ; `watch` affiche une ligne quand l'état change.

État actuel : **verrouillé**, avec 6 règles `trust` et aucun compte Windows dédié.

### `release activate` (8 décembre)

Ajoutée quand tu as dit « Oui, enregistre-la ». Jusque-là, une nouvelle version n'entrait en service que par le chemin d'une proposition de Fred. Il fallait un chemin pour **ton** code (la phase 4 elle-même). `activate_release` :

1. retrouve la version par un préfixe d'empreinte d'au moins 6 caractères, unique ;
2. refuse si Fred tourne ou si un canary est en cours ;
3. revérifie l'intégrité de la version stockée ;
4. lance le contrôle de santé **de cette version** (`fred health`) sur la vraie base, et inscrit le résultat au registre ;
5. ne change que le pointeur `active` ; **`last_healthy` reste l'ancienne version**, qui sert de repli tant que la nouvelle n'a pas fait ses preuves en fonctionnement.

Résultat de la phase côté superviseur : 72 tests (7 pour le déploiement automatique, 1 pour l'activation).

## Phase 5 : la délégation (21 décembre)

Une tâche peut confier un travail borné à un sous-agent. J'ai fait du sous-agent une **tâche ordinaire du noyau** (type `mandate`), pas un processus : il hérite ainsi des baux, du budget, du journal et de la reprise après crash, sans second système à surveiller.

- **La base est encore l'arbitre.** Seule la fonction `mandate_create` crée un mandat. Elle refuse un second niveau, un budget supérieur au reste du parent, une quatrième délégation active, un doublon. Le worker n'a que la lecture sur la table.
- **L'argent.** L'enveloppe du mandat est un enfant de celle du cycle parent. Celle-ci reste ouverte, comptée en plein, jusqu'à la fin du dernier mandat. Conséquence corrigée au passage : la tranche d'un objectif semblait épuisée pendant ce temps ; elle n'est plus bloquée tant qu'un mandat est actif.
- **La méfiance.** Le résultat d'un sous-agent est une affirmation, balisée comme donnée. S'il a lu du web, le cycle du parent est contaminé, même quand il relit le résultat plus tard.
- **Pas de détour.** Faire exécuter du code par un sous-agent n'évite pas la vérification indépendante de la tâche parente.
- **Effet de bord trouvé par les tests.** Trois outils de plus alourdissaient chaque appel au point qu'un cycle perdait un appel sur six. Le modèle ne reçoit donc plus que les outils utilisables dans son type de tâche.
- **Permission.** `delegate` est accordé d'office, comme la spécification le prévoit pour les effets internes. Tu peux le retirer avec `fred revoke`. Défaut ancien corrigé au passage : `fred init` redonnait une permission révoquée.

### Deux relectures, une cinquantaine de défauts

J'ai fait relire la phase par des agents chargés de la casser, puis j'ai fait relire mes corrections.

- **Première relecture** : 27 défauts distincts. Exemples : un parent pouvait boucler sans fin en déléguant, un résultat payé pouvait se perdre, un fichier écrit après une lecture web redevenait « propre » à la relecture.
- **Seconde relecture** : 23 défauts, dont 9 introduits par mes corrections, 2 par la phase 5 et 12 plus anciens. Le plus sérieux était ancien : un programme dont la sortie contenait un octet nul n'était pas inscrit en base, et la tâche se fermait sans vérification.
- **Preuve** : 22 des 23 sont corrigés, chacun avec un test. J'ai ensuite annulé les corrections une à une dans une copie, pour vérifier qu'un test échoue à chaque fois.
- **Le 23ᵉ reste ouvert, par choix.** Une tâche ou un objectif créé après une lecture web n'est pas marqué comme tel. La spécification limite la contamination au cycle ; l'étendre rendrait suspecte presque toute activité née d'une veille. Les envois externes demandent toujours ton approbation.

### Mise en service (21 décembre, second PC)

Sauvegarde `fred-20261221T225652305639Z.dump`, restaurée avec succès dans une base jetable avant toute modification. Puis migration 006, tests de référence figés (`3384ba67c9f1b6d2`), version enregistrée et activée. Santé, journal et registre conformes ; objectifs, tâches, dépenses et documents inchangés. Les versions des phases 3 et 4 ont aussi exécuté un cycle sur une copie de la base migrée : on devrait pouvoir y revenir sans restaurer la base, mais l'essai était court et n'a pas utilisé la sandbox.

## Phase 6 : le raisonnement causal (22 décembre)

Fred peut chercher la cause d'un problème sans se contenter de la première explication. Il en propose plusieurs, puis une expérience contrôlée les départage.

- **Qui fait quoi.** Le LLM propose les causes et le plan de l'expérience. La base fige les prédictions, lit le résultat dans ce que le programme affiche, et rend le verdict. Le LLM ne peut ni écrire dans ces tables, ni valider une cause.
- **Pourquoi un témoin et des variantes.** Corriger puis constater que « ça marche » ne prouve rien : le symptôme a pu disparaître pour une autre raison. Le programme inchangé est donc relancé à côté de chaque variante, plusieurs fois, sur des copies neuves des mêmes fichiers.
- **Pourquoi des prédictions avant.** Une explication trouvée après avoir vu le résultat colle toujours. Chaque cause doit annoncer à l'avance ce que donnera chaque variante, et prendre le risque de se tromper.
- **Tout ou rien.** Une variante cassée, un résultat instable ou un témoin sans symptôme : l'expérience ne dit rien, et Fred ne voit que le motif. S'il voyait les autres résultats, ses prédictions suivantes ne vaudraient plus rien.
- **Critère de sortie.** Un programme de facturation contient deux vrais défauts : une remise mal arrondie et une TVA tronquée. Selon le prix testé, un seul des deux explique le total faux. Fred désigne le bon dans les deux cas, ne corrige que lui, et le test passe.
- **Ce qui reste une hypothèse.** Une question de marché ou d'activité ne se rejoue pas en sandbox. Elle garde le statut d'hypothèse, comme le veut la spécification.
- **Relecture.** Une première relecture a trouvé 32 défauts (6 en double), dont des causes fausses établies en recommençant jusqu'à ce que le hasard tombe bien, et deux vraies causes écartées ensemble. Une seconde, sur les corrections, en a trouvé 22 autres, dont deux graves : une variante qui plantait pouvait être lue comme « le symptôme persiste », et un refus pouvait renvoyer le verdict d'une ancienne expérience qui ne s'appliquait plus. Tous sont corrigés, avec un test par défaut. Chaque garde-fou a aussi été retiré à tour de rôle dans une copie, pour vérifier qu'un test échoue alors.
- **Régression.** Quand un programme marchait puis casse, la correction naturelle est de remettre l'ancien code, dont le résultat est déjà connu. C'est permis, mais signalé au vérificateur, et l'expérience doit garder au moins une variante au résultat inconnu.
- **Coût maîtrisé.** La définition de `run_experiment` est longue. Elle n'est envoyée au modèle que si la tâche a un problème à départager.

## Phase 7 : les compétences (22 décembre)

Fred peut écrire un petit programme réutilisable, par exemple « écrire une durée lisiblement ». C'est du code produit par un modèle : toute la phase consiste à ne jamais lui faire confiance.

- **Un calcul pur, rien d'autre.** Une entrée, une sortie ; ni réseau, ni fichier, ni heure, ni secret. La spécification n'autorise que ce type de compétence à être mise en service.
- **Pourquoi le cahier des charges d'abord.** Un modèle qui écrit ses tests après son code écrit des tests que son code passe. Les cas et leurs résultats sont donc figés dans la base avant la première ligne, et le code ne les voit pas.
- **Pourquoi des entrées au hasard, chacune seule dans son conteneur.** Un code peut reconnaître les cas, ou reconnaître qu'il est à l'essai. La relecture l'a montré : au début, toutes les entrées d'un essai étaient données ensemble, et un code pouvait être juste à l'essai et faux ensuite. Chaque entrée a maintenant son conteneur, comme à l'usage, et tourne deux fois pour repérer un résultat instable.
- **Trois avis distincts.** La base juge les essais de Fred. Le superviseur recommence tout avec ses propres programmes. La mise en service revient au propriétaire, ou au superviseur seul après dix décisions de ta part.
- **L'isolement se prouve.** Avant toute exécution, un programme essaie douze façons de sortir de la sandbox. Une seule réussit, et plus aucune compétence ne tourne. Un compte rendu manquant compte comme une évasion.
- **Aucun processus en plus.** gVisor accepte la limite du nombre de processus sans l'appliquer. Un filtre posé avant le code interdit donc d'en créer, ce qui rend aussi la limite de mémoire réelle.
- **Un verdict ne s'annule pas.** Fred pouvait garder un verrou dans la base et faire échouer, avec la suspension, le verdict qui la motivait. Les deux sont maintenant séparés, et le registre du superviseur n'emploie plus de verrou que Fred puisse prendre.
- **gVisor exigé par défaut.** C'est la demande de la spécification (« isolation renforcée »). Il n'est pas installé : l'installer touche ton système, donc j'attends ton accord. D'ici là, Fred peut proposer une compétence, mais ni l'essayer ni l'utiliser.
- **Critère de sortie.** « Compétence générée, testée, activée puis retirée ; tentative d'évasion bloquée » : les deux ont un test, avec une sandbox remplacée par le Python de l'ordinateur et un compte rendu d'évasion simulé. Le même programme, lancé directement sur l'ordinateur, répond bien « non isolé ».
- **Relecture.** Trois relectures. La première a trouvé 33 défauts, dont le plus grave : un code pouvait reconnaître qu'il était à l'essai. La deuxième, sur les corrections, en a trouvé 14 autres : par exemple, Fred pouvait faire annuler un rejet en gardant un verrou, et un PC mis en veille pouvait condamner un code juste. La troisième en a trouvé 7, tous mineurs ou moyens : par exemple, un programme qui effaçait sa première ligne puis attendait échappait à la suspension. Tous sont corrigés, avec un test pour chacun, et 176 pannes introduites exprès dans le code sont toutes repérées par les tests. J'ai aussi retiré des définitions d'outils des titres inutiles, payés à chaque appel : 14 % de tokens en moins par appel.

## Les tests

### État final

| Projet | Tests | Durée | Particularité |
| --- | --- | --- | --- |
| Fred | 581 | quelques minutes | base dédiée `fred_test`, vidée avant chaque test ; 9 tests demandent de vrais conteneurs |
| Superviseur | 158 | environ une minute | bases jetables ; ne lance jamais le vrai Fred en production |

Passage du 22 décembre (second PC, phase 7) : 572 réussis sur 572 lancés ; superviseur : 157 réussis, 1 ignoré. Aucune compétence n'a encore tourné dans un vrai conteneur, ni dans gVisor.

Passage du 22 décembre (second PC, phase 6) : 418 réussis sur 418 lancés, mêmes tests non lancés faute de Fred-Lab. Superviseur : 76 réussis, 1 ignoré. Les expériences n'ont donc jamais tourné dans un vrai conteneur.

Passage du 21 décembre (second PC) : 264 réussis sur 264 lancés ; les 5 tests `real_sandbox` n'ont pas tourné, Fred-Lab étant absente de ce PC. Superviseur : 76 réussis, 1 ignoré pour la même raison.

Passage complet précédent, dans la nuit du 7 au 8 décembre : 161 réussis sur 162 côté Fred. Le seul échec était la mesure de la mémoire, victime de l'étalement du budget à 2 h du matin ; corrigée, elle a été rejouée seule en vert. Un passage précédent avait aussi révélé l'échec d'AT-50 (message d'erreur reformulé dans la migration 005), corrigé de même. Côté superviseur : 72 sur 72.

### Comment j'ai choisi quoi tester

La spécification donne des tests d'acceptation numérotés : AT-01 à AT-58 pour Fred, SV-01 à SV-12 pour le superviseur, AM-01 à AM-12 pour l'auto-modification. J'ai codé chaque AT de la phase concernée comme un test automatique, avec le même numéro dans le nom, pour que tu puisses faire le lien avec la spécification.

- **Phase 1** : AT-02, 04, 05, 08, 12, 13, 15 à 19, 21 à 24, 31 à 35, 37, 41, 45 à 54, plus AT-55, 56, 58 et les scénarios hostiles.
- **Phase 2** : AT-03, 07, 09, 11, 14, 38, 39, 40 et 44 (adaptés au mémo), un jeu fixe de requêtes de rappel, et une version comprimée du test d'endurance.
- **Phase 3** : AT-01, 06, 10, 20, 36 et 42 ; l'isolement de la sandbox (réseau, droits, écriture, ressources) ; le démonstrateur ; AM-01, 02 et 07 côté Fred.
- **Phase 4** : promotion et réfutation sur preuves, visibilité des candidats de sous-agent, AT-25 (escalade et disjoncteur), mesure de la mémoire, passage par la passerelle, page Apprentissage.
- **Superviseur** : SV-01 à 12 ; AM-02 à 06, 08, 10 à 12 ; paliers ; calibration ; verrou d'isolement ; activation d'une version.
- **Interface web** : 11 tests (jeton, hôte, en-têtes, décisions, worker, port exclusif, pages Autonomie et Apprentissage).

### Principes

- **Tester l'attaque, pas seulement le bon chemin.** Beaucoup de tests jouent le rôle d'un Fred malveillant : le LLM scripté renvoie un champ en trop, prétend parler au nom du propriétaire, tente d'écrire dans le schéma `supervisor`, réutilise une approbation, rejoue une commande sandbox pour tirer un succès au sort, lit une page piégée… Le test vérifie que la base ou le noyau refuse.
- **Tester avec le rôle réel.** Les tests se connectent avec `fred_worker` quand ils simulent Fred, pour que ce soient bien les droits PostgreSQL qui refusent, et pas un raccourci du code de test.
- **Vrais conteneurs quand ça compte.** L'isolement de la sandbox ne se prouve pas avec un faux : 4 tests marqués `real_sandbox` lancent de vrais conteneurs podman (`pytest -m "not real_sandbox"` pour les exclure).
- **Garde-fou sur les migrations.** Un test vérifie que chaque migration met à jour `schema_version` (j'avais oublié de le faire dans 003 et 004 au départ, et `fred init` échouait en rejouant).
- **Un seul pytest à la fois.** Deux sessions sur la même base `fred_test` se videraient mutuellement leurs tables. Les longues suites tournent en arrière-plan avec la sortie dans un fichier.

### Le piège des tests « ignorés »

Si PostgreSQL est arrêté (après un redémarrage du PC), presque tous les tests sont **ignorés** (« s ») et pytest se termine quand même avec un code de succès. Le 8 décembre, j'ai failli prendre cela pour une suite verte. Depuis, je vérifie `fred db status` avant de faire confiance à un résultat, et le README prévient.

### Ce que les tests ne couvrent pas

- Le **test de 24 h** (`fred run` en continu) et le **test de 72 h** de la phase 3 (sous `fred-admin watch`) sont à lancer par toi : je ne peux pas garder une session ouverte aussi longtemps, et ils doivent tourner sur ta vraie machine.
- Aucun test ne dit si **un vrai modèle** se comporterait bien : tout est fait avec le LLM simulé.

## La mise en service sur ta vraie base (8 décembre)

Coder la phase 4 ne suffisait pas : ta vraie base `fred` était encore en schéma 4, et la version de Fred en service était celle de la phase 3. Je t'ai demandé ton accord avant de toucher à la vraie base (« Oui, migre-la »), puis avant d'enregistrer la nouvelle version (« Oui, enregistre-la »). Voici exactement ce qui a été fait, dans l'ordre.

### 1. Sauvegarde d'abord

`fred-admin backup` a produit `fred-20261208T011831134792Z.dump` (plus un export d'intégrité `.json` : mémoire, objectifs, tâches) dans `%LOCALAPPDATA%\fred-supervisor\backups`. Règle que je me suis fixée : **aucune migration sans sauvegarde vérifiable juste avant**. L'ancienne sauvegarde d'avant la phase 3 (`fred-avant-phase3-20261206-160505.dump`) reste dans `%LOCALAPPDATA%\fred-postgres\backups`.

### 2. Répétition sur une copie

Avant de migrer la vraie base, j'ai rejoué toute la montée sur une copie : un script (`rehearsal.py`) a restauré la sauvegarde dans une base `fred_phase4_rehearsal`, avec un `supervisor.toml` temporaire pointant vers elle, puis enchaîné 11 étapes : `fred init`, `fred-admin init`, `fred health`, `fred journal --verify`, `registry verify`, performance, autodeploy, puis `fred init` et `fred-admin init` **rejoués une seconde fois** pour vérifier qu'ils ne cassent rien quand on les relance. Les 11 codes de retour étaient à 0. La copie a ensuite été supprimée.

Pourquoi répéter : une migration sur des données réelles révèle parfois ce que la base de test vide ne montre pas (lignes anciennes, valeurs nulles). Mieux vaut le découvrir sur une copie.

### 3. Migration de la vraie base

- `fred init` : migration 005 appliquée, schéma version 5.
- `fred-admin init` : tables du superviseur de phase 4, `supervisor.toml` complété sans toucher à tes réglages existants (seules les sections manquantes sont ajoutées), ancre du registre **n°7** (`583fde32…` sur la copie ; la vraie ancre est dans `registry-anchors.jsonl`).
- Contrôles : `fred health`, `fred journal --verify` et `fred-admin registry verify` tous verts. Tes **6 objectifs et 3 tâches** sont conservés.

### 4. Suite de référence figée

`fred-admin reference` a figé la suite `785b2ecfd46b1dae` (20 fichiers de tests). C'était nécessaire **avant** toute proposition de Fred : sans elle, l'évaluation n'aurait rien d'indépendant contre quoi mesurer.

### 5. Nouvelle version enregistrée et activée

- `fred-admin release snapshot` : la version phase 4 est enregistrée en lecture seule, empreinte `36b4e1cbcaa7…`.
- `fred-admin release activate 36b4e1` : Fred arrêté, intégrité vérifiée, `fred health` de cette version sur la vraie base réussi, pointeur `active` déplacé. Registre intact (entrée n°11).
- **Repli** : `last_healthy` reste la version de base `a74697450512` (code de la phase 3). Si la phase 4 posait problème en fonctionnement, le superviseur reviendrait là.

### 6. Nettoyage

La répétition avait laissé deux fichiers dans le vrai `var/workspace` (`service/app.py` et `test_app.py`) : la variable `FRED_DB_NAME` change la base mais pas le dossier de travail. Je les ai supprimés un par un, avec le dossier vide, après ton « fait ton travail correctement ».

### Ce qui n'a pas été fait, volontairement

- Pas de `fred-admin start` : Fred ne tourne pas en continu. Le lancer est ta décision.
- Pas d'authentification par mot de passe (scram), pas de compte Windows dédié, pas de tâche planifiée au démarrage : ce sont des réglages système, je ne les fais pas sans ton accord explicite.
- La base de démonstration `fred_webdemo` a reçu le schéma `supervisor` pendant des essais ; c'est sans conséquence.

## Le dépôt fred-claude

Ta demande : « créer un repo fred-claude et enregistre ton travail », puis « laisse tomber commit juste ».

### Le problème à résoudre

Le code vit dans deux dossiers, `Bureau\fred` et `Bureau\fred-supervisor`, et il **doit y rester** : le venv, les chemins enregistrés dans `supervisor.toml`, les versions du superviseur et le fichier `fred-src.pth` en dépendent. En plus, `Bureau\fred` a déjà son propre dépôt Git, le tien (ton « first commit »), que je ne voulais pas toucher.

Trois solutions possibles :

| Option | Problème |
| --- | --- |
| Copier les deux dossiers dans `fred-claude` | deux copies qui divergent dès la première modification ; il faudrait recopier à la main |
| Sous-modules Git | `fred-supervisor` n'est pas un dépôt, et `fred` a ton historique : il aurait fallu le réorganiser |
| **Construire les commits directement depuis les vrais dossiers** | un peu de plomberie Git, mais aucune copie et rien à déplacer |

J'ai pris la troisième.

### Comment ça marche (`enregistrer.py`)

`Bureau\fred-claude` ne contient que l'historique Git, un `README.md` et le script. À chaque enregistrement :

1. pour chaque dossier, le script fait un `git add -A` avec un **index temporaire** et `GIT_WORK_TREE` pointant vers le vrai dossier, puis `write-tree`. Le `.gitignore` de chaque dossier s'applique, donc `.venv`, `var/` et les caches sont exclus (j'ai ajouté un `.gitignore` au superviseur pour ça) ;
2. il assemble un arbre unique avec `read-tree --prefix=fred/` et `--prefix=fred-supervisor/` ;
3. il crée le commit avec `commit-tree` et avance `main` avec `update-ref` ;
4. si rien n'a changé depuis le dernier commit, il dit « Rien de nouveau à enregistrer » au lieu de créer un commit vide ;
5. un **sparse-checkout** (`/*`, `!/fred/`, `!/fred-supervisor/`) empêche Git de recopier ces deux dossiers dans `fred-claude` : sinon on retomberait sur deux copies, et `git status` les verrait comme supprimés.

Le script se lance par `enregistrer.cmd "message"`, qui utilise le Python du venv de Fred en mode isolé (`-I`). Avec `--local`, il ne tente pas d'envoi ; sans `--local`, il n'envoie que si un dépôt distant existe.

### GitHub abandonné

J'ai essayé de créer le dépôt sur GitHub : le navigateur intégré n'était pas connecté à ton compte, et l'outil `gh` n'est pas installé. Tu as dit de laisser tomber : le dépôt est **local uniquement**, sans dépôt distant.

### Le commit

`ae7fa77` « Fred par Claude : phases 1 à 4 et superviseur fred-admin », 126 fichiers, avec une ligne de co-auteur Claude. Puis `73668b2`, en écrivant ce document : la description de `fred/pyproject.toml` disait encore « phases 1 à 3 », et le README du dépôt expliquait encore comment envoyer sur GitHub et cloner une adresse qui n'existe pas ; les deux sont corrigés. Aucune clé ni donnée de Fred n'y figure, et ton adresse e-mail n'apparaît dans aucun fichier.

## Les incidents et erreurs, et ce que j'en ai tiré

Je liste ici tout ce qui a mal tourné, y compris mes propres erreurs. Aucun incident n'a fait perdre de données.

### Le plus sérieux : un test du superviseur a arrêté tout PostgreSQL (6 décembre)

- **Ce qui s'est passé.** Un test de l'arrêt de Fred parcourait l'arbre des processus (parents et enfants) pour tout arrêter. Il a emporté le serveur PostgreSQL de Fred.
- **Cause.** Windows réattribue les numéros de processus (PID). Le serveur PostgreSQL désignait encore comme « parent » le PID d'un `pg_ctl` mort depuis longtemps, et ce numéro avait été réattribué à un processus de l'arbre de Fred. Le parcours a donc cru que PostgreSQL était un enfant de Fred.
- **Correction.** Dans `control.py`, un enfant n'est retenu que s'il a été créé *après* son parent (`GetProcessTimes`), et le superviseur note la date de création du processus qu'il lance : il ne touche un processus que si le PID **et** la date correspondent.
- **Suite.** Redémarrage par `fred db start` ; la récupération après crash de PostgreSQL s'est faite proprement.
- **Leçon.** Sous Windows, un PID seul n'identifie pas un processus. C'est d'autant plus important que c'est la fonction de pause du superviseur qui est en jeu.

### Tableau des autres incidents

| Incident | Cause | Correction |
| --- | --- | --- |
| `fred init` échouait en rejouant les migrations | 003 et 004 ne mettaient pas à jour `schema_version` | mise à jour ajoutée, et un test vérifie désormais chaque migration |
| Une action approuvée n'était pas retrouvée après un plantage | elle garde l'identifiant du cycle qui l'a *proposée*, pas de celui qui l'exécute | la récupération cherche les exécutions en cours par tâche |
| Le port 8765 répondait avec un autre tableau de bord | ton projet fred-chatgpt y écoutait ; `SO_REUSEADDR` laissait partager le port | port exclusif, 8770 par défaut |
| PostgreSQL arrêté pendant une longue suite de tests | un Ctrl+C dans la console a atteint le serveur détaché (code `0xC000013A`) | redémarrage ; les suites longues tournent en arrière-plan |
| AT-50 en échec | j'avais reformulé le message d'erreur dans la migration 005, et le test attend le mot « refusée » | message rétabli : « validation refusée : celle d'un(e) % est réservée au propriétaire » |
| Suite de Fred « verte » mais presque entièrement ignorée | PostgreSQL arrêté après un redémarrage du PC ; pytest finit quand même avec succès | `fred db start` ; je vérifie `fred db status` avant de croire un résultat ; avertissement dans le README |
| La mesure de la mémoire reportait son dernier cas | lancée à 2 h du matin, l'étalement du budget sur la journée bloquait la dépense | étalement neutralisé dans les bases jetables de la mesure |
| La répétition a écrit dans le vrai `var/workspace` | `FRED_DB_NAME` change la base, pas le dossier de travail | les 2 fichiers supprimés un par un ; la limite est notée |
| Le verrou d'isolement ne gardait pas sa raison | `refresh_isolation` n'écrivait les preuves que si l'état changeait | il les met à jour aussi quand seules les raisons changent |
| Requête en erreur sur `routing_policy.model_key` | cette colonne n'existe pas | lecture de toute la ligne |
| Fichiers corrompus lors d'éditions par le terminal | les « heredocs » de Bash doublaient ou mangeaient les barres obliques inverses | éditions faites avec l'outil d'édition, ou par un script écrit puis exécuté |
| Captures d'écran vides de l'interface | le volet de navigateur caché suspend l'affichage | vérification par le texte de la page plutôt que par l'image |
| GitHub impossible | navigateur non connecté, `gh` absent | abandonné à ta demande |

### Tes remarques sur ma façon de travailler

- **« fait ton travail correctement au lieu de me poser des questions bizarre »** : je finissais trop souvent par une question oui/non sur une étape évidente. Depuis, je termine moi-même les étapes évidentes et réversibles, et je te rends compte. Je garde les questions pour ce qui touche ta vraie base, ton argent ou les réglages de ton système.
- **« pq tu parles anglais parle français »** : des notes intermédiaires et des résumés de fin étaient en anglais. Tout ce que tu lis est désormais en français.

Les deux règles sont enregistrées dans ma mémoire pour les prochaines sessions.

## Écarts avec la spécification et décisions

### Écarts assumés

Je n'ai pas suivi la spécification à la lettre partout. Chaque écart est volontaire, écrit dans le README, et réversible.

| Écart | Pourquoi |
| --- | --- |
| Migrations en SQL numérotées au lieu d'Alembic | lisibles directement, une dépendance de moins ; `fred init` applique celles qui manquent |
| AT-40 / AT-44 adaptés au mémo V2.5.1 : pas de plafond sur la pérennité, mais ordre de service équitable, rapport sur 30 jours et justification exigée au-delà de 70 % | le mémo donne trois objectifs d'importance égale et laisse Fred choisir les parts ; un plafond l'aurait contredit, l'absence totale de contrôle aussi |
| D7 : lecture de l'espace de travail accordée d'office | c'est ce que propose l'annexe B ; `fred revoke` la retire |
| D9 : canal de messages simulé par fichiers | aucun canal réel choisi ; le simulé respecte déjà l'idempotence |
| Table `artifacts` en plus | trace des fichiers produits, utilisée comme preuve et pour le contrôle d'acceptation |
| Authentification « trust » sur localhost | réglage de développement ; à durcir avant toute exploitation réelle (c'est aussi ce qui verrouille le déploiement automatique) |
| Superviseur sur la même machine et le même compte | ton choix pour la phase 3 ; la séparation complète demande des réglages système |
| Déploiement automatique écrit mais verrouillé | tant que l'isolement n'est pas réel, il donnerait à Fred un moyen de contourner le superviseur |
| La page web Apprentissage n'est pas une vue « de confiance » | elle est servie par le code de Fred, que Fred peut modifier ; la vue de confiance est `fred-admin status` |

### Corrections que j'ai apportées à la spécification en codant

Certaines erreurs de la V2.3.1, relevées dans mes réponses à ChatGPT, ont été corrigées directement dans le code : plafond par cycle vérifié par `budget_reserve` ; catégorie et arbre de tâches vérifiés pour une réservation enfant ; revue qui ne peut plus être affamée ; transition `running → ready` présente ; statut des souvenirs non auto-validable ; conversion de devises faite par la base.

### Décisions prises par toi pendant ce travail

| Décision | Ton choix | Effet dans le code |
| --- | --- | --- |
| Phase 3 : sandbox | WSL + podman, image épinglée | `PodmanWslRunner`, distribution `Fred-Lab` |
| Phase 3 : web | simulé | `web_corpus.json` |
| Phase 3 : superviseur | même machine, dossier séparé | `Bureau\fred-supervisor` |
| D12 : mémoire | plein texte, sans embeddings | rappel PostgreSQL `french` |
| D17 : paliers d'autonomie | activation automatique sur preuves | `performance.py` |
| D19 : calibration | 10 premiers déploiements décidés par toi | `calibration_changes = 10` |
| Phase 4 : isolement | ne pas le faire maintenant | déploiement automatique verrouillé |
| LLM | toujours simulé | aucun appel payant |
| D8 : ordre des phases | la 6, puis la 7 | migrations 007 et 008 |

### Décisions encore ouvertes

- **D6, fournisseurs LLM** : la plus bloquante. Sans elle, pas de vrai modèle, et toutes les mesures (mémoire, paliers, coûts) restent des vérifications d'outils.
- **D9, canal de messages** ; **D5, hébergement** ; **D10, aspects légaux**.
- **D11, test de 72 h** : à lancer par toi.
- **D13, limite de réinvestissement** (période et maximum mensuel) ; **D14, premier canal de revenus**.
- **D16, valeurs d'exemple** du planificateur et des finances (0,25 € par cycle, 0,66 € par jour…) : à valider avec D6, avant un vrai LLM.
- **D24, seuil de répartition** (70 % sur 30 jours, provisoire).
- **D22, D23, D25** du mémo V2.5.1 (mode d'accès des agents externes, budget des agents, abonnements dans l'enveloppe de 50 €).
- **Isolement** : authentification scram, compte Windows dédié, Fred et l'évaluateur en conteneur. Pas une décision de la spécification, mais un préalable au déploiement automatique.

## Limites actuelles et suite

### Ce que le système ne garantit pas encore

Je préfère le dire clairement plutôt que de laisser croire à une sécurité qui n'existe pas.

1. **Pas d'isolement réel contre un Fred hostile.** Fred tourne sous ton compte Windows, et PostgreSQL fait confiance à tout programme local (`trust`). Le schéma `supervisor` arrête le rôle `fred_worker`, pas un programme modifié qui se connecterait sous un autre rôle. Aujourd'hui, c'est le fait que Fred ne modifie son code *que* par des propositions jugées par le superviseur et décidées par toi qui protège le système.
2. **L'évaluateur exécute le code candidat sur ta machine** (`change evaluate --run`), pas dans un conteneur. Les contrôles statiques passent avant, mais ils ne remplacent pas une exécution isolée.
3. **Le LLM est simulé.** Toutes les mesures de la phase 4 vérifient que les outils fonctionnent, pas qu'un vrai modèle apprendrait bien.
4. **Pas de vrai web ni de vrai canal.** La passerelle de sortie existe (refus par défaut, règles par destination), mais aucun connecteur réseau n'y est branché.
5. **Rien ne démarre tout seul.** Après un redémarrage du PC : `fred db start`, puis `fred-admin start` si tu veux que Fred tourne.
6. **`FRED_DB_NAME`** ne change que la base : une base jetable utilisée avec `fred run` écrit quand même dans le vrai `var/workspace`.
7. **Les tests de 24 h et de 72 h** n'ont pas été faits.

### Ce que je recommande pour la suite, dans l'ordre

1. **Lancer le test de 72 h** : `fred-admin start`, puis `fred-admin watch`, avec un objectif déposé (`fred goal add … --check …`). Ensuite `fred health`, `fred journal --verify` et `fred-admin registry verify`. C'est gratuit (LLM simulé) et c'est la meilleure façon de vérifier que rien ne dérive dans le temps.
2. **Trancher D6 avec ChatGPT** (fournisseurs LLM), puis D16 (valeurs de budget réelles). C'est le passage du « système qui marche » au « Fred qui fait quelque chose ».
3. **Durcir l'isolement** avant tout déploiement automatique : authentification scram, compte Windows dédié pour Fred, évaluateur en conteneur. Cela demande des réglages système que je ferai seulement avec ton accord explicite.
4. **Faire les 10 déploiements de calibration** à la main, au fil des propositions de Fred, pour vérifier que l'évaluateur juge correctement.
5. **Installer la sandbox et gVisor** sur ce PC : sans eux, ni les expériences de la phase 6 ni les compétences de la phase 7 ne tournent.
6. **Phases 8 et suivantes** de la spécification.

### Où trouver quoi

| Besoin | Où |
| --- | --- |
| Démarrer et utiliser Fred | `Bureau\fred\README.md`, « Démarrage rapide » |
| Le superviseur | `Bureau\fred-supervisor\README.md` |
| La spécification | `Bureau\FRED_SPEC_TECHNIQUE_V2.5.md` (v2.5.1) |
| L'historique du code | `Bureau\fred-claude` (dernier commit : `73668b2`) ; nouvel enregistrement : `enregistrer.cmd "message" --local` |
| Les sauvegardes | `%LOCALAPPDATA%\fred-supervisor\backups` et `%LOCALAPPDATA%\fred-postgres\backups` |
| L'état de confiance | `fred-admin status`, `fred-admin registry verify`, `fred-admin autodeploy` |
