# Superviseur de Fred (§2.5) — `fred-admin`

Programme séparé, réservé au propriétaire. Il vit hors du dépôt de Fred et n'importe jamais son code.
Fred peut proposer des modifications de lui-même, mais il ne peut ni toucher au superviseur, ni
l'appeler, ni décider à votre place.

Il réutilise seulement l'interpréteur du venv de Fred (`..\fred\.venv`) et la même base PostgreSQL.
Ses données propres sont dans `%LOCALAPPDATA%\fred-supervisor` : versions, sauvegardes, ancres,
journaux et `supervisor.toml`.

## Mise en route (PowerShell, depuis ce dossier)

Le serveur PostgreSQL de Fred doit tourner (`..\fred\.venv\Scripts\python -m fred db start`).

```powershell
.\fred-admin.cmd init
```

`init` fait quatre choses :

- crée le schéma `supervisor` ;
- y déplace les tables et fonctions du propriétaire (plafonds, permissions, approbations, registre des
  dépenses, routage, pause, factures…) ;
- enregistre la copie de base du code actuel de Fred ;
- pose une première ancre du registre.

**Recopiez l'empreinte affichée hors de cet ordinateur.** C'est elle qui permet de prouver plus tard que
le registre n'a pas été réécrit.

Fred continue de fonctionner comme avant : la base cherche ses tables dans `public` puis `supervisor`.
`fred init` (sans `--reset`) reste rejouable.

**Après `fred init --reset`** (base recréée), relancez `fred-admin init`. Les anciennes ancres sont
archivées, puisque le registre qu'elles protégeaient a été effacé avec la base.

```powershell
.\fred-admin.cmd reference
```

Cette commande fige la suite de référence, c'est-à-dire une copie des tests actuels de Fred. Faites-le
**avant** que Fred ne propose quoi que ce soit. Une proposition est toujours jugée avec cette suite,
jamais avec les tests qu'elle apporte.

```powershell
.\fred-admin.cmd start
```

```powershell
.\fred-admin.cmd watch
```

`start` lance `fred run` (version active, ou `--release HASH`). `watch` surveille en continu (toutes
les 15 s ; `--once` pour une seule ronde). `status` donne la vue de confiance : mode, processus,
versions, propositions à évaluer, intégrité du registre et dernières entrées.

Toutes les 20 rondes (`--performance-every N`), `watch` fait aussi une ronde de performance (issues
vérifiées, paliers) et une ronde de déploiement automatique (verrouillé, voir plus bas).

## Les six fonctions

| Fonction | Commandes | Ce qui est garanti |
|---|---|---|
| 1. Contrôle du processus | `start`, `stop`, `pause`, `resume` | La pause suspend tous les processus de Fred (lanceur du venv et interpréteur) avec `NtSuspendProcess`, sans rien demander à son code (SV-01). Elle est aussi inscrite en base pour la reprise. Un processus n'est touché que si son PID **et** sa date de création sont ceux notés au lancement. Ses descendants ne sont retenus que s'ils sont nés après leur parent, car Windows réattribue les PID. |
| 2. Santé | `watch` | Fred envoie un battement de cœur à chaque tour (`worker_heartbeats`). S'il se tait au-delà de 120 s, il est relancé jusqu'à 3 fois avec la même version, puis avec la dernière version saine (SV-05). |
| 3. Schéma réservé | (automatique) | Le rôle `fred_worker` ne peut rien écrire dans `supervisor` (SV-07). Chaque tentative refusée, lue dans le journal PostgreSQL, devient un incident du registre (`registry audit`). |
| 4. Registre | `registry tail / verify / anchor / audit` | Registre en ajout seul : même l'administrateur ne peut ni modifier ni effacer une ligne. Chaque ligne est chaînée par empreinte et la tête est ancrée en base et dans un fichier. Une réécriture, même avec les empreintes recalculées, est détectée par l'ancre (SV-08). |
| 5. Versions et sauvegardes | `release list / snapshot / activate EMPREINTE`, `backup`, `restore-drill` | Versions stockées en lecture seule et revérifiées avant chaque lancement ; la copie de base ne peut pas être remplacée. `activate` met en service une version que vous avez enregistrée vous-même (Fred arrêté, contrôle de santé de la version sur la vraie base) ; la dernière version saine reste la cible de repli. Sauvegarde `pg_dump` accompagnée d'un export d'intégrité (mémoire, objectifs, tâches). L'exercice de restauration se fait dans une base jetable, avec comparaison et contrôle de santé de Fred (SV-11, AM-08). |
| 6. Modifications de Fred | `change list / show / evaluate [--run] / deploy` | Évaluation hors production, décision du propriétaire, canary et retour arrière automatique (voir ci-dessous). |
| Phase 4 : performance | `performance [--round] [--json]` | Issues des objectifs établies par le superviseur lui-même, taux avec intervalle à 95 %, calibration des coûts, paliers d'autonomie (voir ci-dessous). |
| Phase 4 : passerelles | `gateway serve / calls`, `egress list / allow / revoke / dismiss` | Tout appel LLM et toute sortie réseau de Fred passent par le superviseur (SV-03, SV-04, SV-09, SV-12). |
| Phase 7 : compétences | `skill list / show / evaluate / activate / suspend / retire / restore` | Les calculs écrits par Fred sont rejugés dans un conteneur isolé ; lui ne peut pas les mettre en service (voir ci-dessous). |
| Phase 4 : déploiement automatique | `autodeploy` | Après 10 déploiements décidés par vous, et seulement si l'isolement est vérifié (D19). |

## Quand Fred propose de se modifier

Côté Fred, la proposition suit quatre outils, tous sous budget et rattachés à un objectif actif :

1. `propose_change` : hypothèse, mesure de succès, coût maximal, condition de retour arrière.
2. `propose_patch` : copie de travail dans `var/workspace/selfdev/…`, puis diff limité à
   `src`, `prompts` et `migrations`.
3. `run_change_tests` : compilation dans la sandbox.
4. `submit_change_for_evaluation`.

Vous recevez alors un message.

```powershell
.\fred-admin.cmd change list
```

```powershell
.\fred-admin.cmd change evaluate ID --run
```

Le superviseur ne croit rien de ce que Fred déclare :

- il recalcule l'empreinte du diff et reconstruit la version candidate à partir d'une base qu'il connaît ;
- il compare le résultat à ce que Fred annonçait ;
- il fait ensuite des contrôles statiques **sans exécuter le code** :
  - rejet si un fichier est hors de la zone autorisée, si une migration existante est réécrite, en cas
    d'erreur de syntaxe, ou si le code vise les secrets, le socket des conteneurs, le schéma
    `supervisor` ou les droits PostgreSQL (AM-05) ;
  - revue si une migration est destructive ou si des fichiers sont supprimés ;
- avec `--run`, il fait passer la suite de référence figée à la version active puis à la candidate,
  dans une base jetable. Toute régression entraîne le rejet (SV-06, AM-04), et les deux mesures sont
  conservées (AM-12) ;
- si la proposition a été conçue après lecture de contenu web, même non déclarée par Fred, le verdict
  est au mieux `needs_review` (SV-10) ;
- sans `--run`, le verdict est `needs_review` (« preuves insuffisantes »).

```powershell
.\fred-admin.cmd change deploy EVAL
```

Le déploiement n'a lieu que sur votre commande : un verdict `passed`, ou `needs_review` avec
`--accept-review`. Il se déroule ainsi :

1. Sauvegarde, puis lancement de la candidate en canary (60 s).
2. Si la candidate se tait ou plante, retour automatique à l'ancienne version, avec un incident qui
   contient les différences de mémoire (AM-06).
3. Une pause pendant le canary l'emporte : déploiement abandonné, ancienne version gardée, rien ne
   tourne (AM-10).

## Phase 7 : quand Fred écrit une compétence

Une compétence est un calcul pur (une entrée, une sortie). Quand ses essais ont réussi côté Fred, vous recevez un message.

```powershell
.\fred-admin.cmd skill list
```

```powershell
.\fred-admin.cmd skill evaluate ID
```

Le superviseur ne croit pas les essais de Fred. Avec ses propres programmes (`src/fred_supervisor/container/`) :

- il recalcule les empreintes et relit le code **sans l'exécuter** ; un import ou un nom interdit entraîne le rejet ;
- il éprouve l'isolement de son conteneur : douze tentatives d'évasion. Une seule réussit, ou gVisor manque alors qu'il
  est exigé : rien n'est exécuté et aucun verdict n'est rendu ;
- il lance le code deux fois sur chaque cas et sur 25 entrées qu'il tire lui-même, un conteneur par entrée ; une panne du
  conteneur, une veille du PC ou un silence isolé ne vaut pas un verdict ; deux silences sur la même entrée, si. Après trois
  évaluations impossibles, la version est laissée de côté et `watch` vous le signale. Une évaluation peut durer dix minutes :
  `watch` continue de surveiller la santé de Fred pendant ce temps ;
- si Fred avait lu du contenu externe avant de l'écrire, même sans le déclarer, le verdict est au mieux `needs_review` ;
- une compétence en service qu'il rejette lors d'une nouvelle évaluation est suspendue aussitôt.

```powershell
.\fred-admin.cmd skill activate ID
```

- `skill show ID` montre le cahier des charges, les cas et le code : lisez-les avant de mettre en service.
- `skill suspend NOM`, `skill retire NOM` arrêtent une compétence ; `skill restore NOM` remet la version d'avant, en
  sautant celles qui ont été suspendues ou retirées.
- `watch` évalue seul les compétences soumises. Il ne les met en service seul qu'après 10 compétences décidées par vous et
  si l'isolement de Fred est vérifié (même verrou que le déploiement automatique). Jamais pendant une pause, jamais une
  compétence suspendue ou retirée.
- Réglages : `runtime` et `runtime_flags` dans la section `[checks]` de `supervisor.toml`.

## Phase 4 : ce que le superviseur établit lui-même

### Issues des objectifs et paliers d'autonomie (§6.10, D17)

- Les critères de chaque objectif sont **figés à la première vue** ; un objectif déjà en cours avant
  cette copie n'entre pas dans les mesures.
- Le superviseur vérifie lui-même chaque critère, sans croire les preuves de Fred :
  - `artifact_exists` : le fichier existe, n'est pas vide et se trouve dans l'espace de travail ;
  - `check_passed` : la dernière commande réussie est **relancée** dans podman (WSL `Fred-Lab`), sans
    réseau, en lecture seule, sur une copie de l'espace de travail.
- Issue : réussite quand tous les critères sont vérifiés ; échec si l'objectif est abandonné, si
  l'échéance est dépassée de plus de 7 jours, ou sans issue après `max_pending_days` (60).
- Taux par domaine sur 90 jours, avec l'intervalle de Wilson à 95 % ; coût réel (registre des dépenses)
  ÷ estimation annoncée.
- **Paliers** définis par vous dans `supervisor.toml` (`[[autonomy.tiers]]`) ; par défaut 2 €, 5 € puis
  15 € de tranche maximale. Montée d'un palier à la fois quand assez d'issues de taille suffisante
  (≥ 25 % du plafond actuel) ont une borne basse au-dessus du seuil ; descente dès que la borne basse
  passe sous le seuil du palier actuel. Chaque changement est inscrit au registre. Fred lit le plafond
  (`supervisor.autonomy_caps`) mais ne peut pas l'écrire.

```powershell
.\fred-admin.cmd performance --round
```

### Passerelle LLM et de sortie (SV-03, SV-04, SV-09, SV-12)

```powershell
.\fred-admin.cmd gateway serve
```

Écoute sur 127.0.0.1:8790. Côté Fred : `[inference] gateway_url = "http://127.0.0.1:8790"`.

- **LLM** : seuls les modèles autorisés passent ; leurs prix sont copiés à l'init, hors de portée de
  Fred. Votre directive (copiée dans `%LOCALAPPDATA%\fred-supervisor\directive.md`) est toujours
  placée en tête, la sortie est bornée (`max_output_tokens`). Le coût plafond est réservé avant l'appel,
  le coût réel engagé après ; refus 402 si le budget manque. Fournisseur : **simulé** (D6 ouverte).
- **Sorties** : refus par défaut, journalisés. Une destination demandée sans règle apparaît dans
  `egress list` ; `egress allow HÔTE --kind http_read --max-bytes N` ouvre un volume par jour (429
  au-delà). Aucun connecteur réseau n'est branché : une sortie autorisée répond encore 501.
- **Contrôles statiques** (SV-02) : une proposition qui ajoute un import réseau direct, `curl`, `wget`
  ou un appel vers le schéma `supervisor` est rejetée. Limite : sans conteneur pour Fred, un code déjà
  déployé pourrait encore ouvrir le réseau lui-même ; la passerelle n'est obligatoire qu'une fois Fred
  isolé.

### Calibration puis déploiement automatique (D19, AM-03, AM-11)

```powershell
.\fred-admin.cmd autodeploy
```

- Les **10 premiers** changements sont déployés sur votre seule décision (`change deploy`) : ils servent
  à juger l'évaluateur lui-même.
- Ensuite, une évaluation `passed`, **mesurée** par la suite de référence figée (version active puis
  candidate), peut être déployée par le superviseur seul, quel que soit le composant touché (pas de
  liste de fichiers interdits, AM-03). `needs_review`, une proposition conçue après lecture du web, ou
  une performance seulement annoncée par Fred ne déclenchent rien (AM-11).
- **Verrou d'isolement** : rien ne part tant que les vérifications échouent. Elles sont refaites à chaque
  ronde : aucune règle `trust` dans PostgreSQL, et un compte Windows dédié à Fred déclaré dans
  `[isolation] fred_windows_user` (distinct du vôtre). Le verrou est inscrit une fois au registre, avec
  ses raisons. Aujourd'hui, il est fermé.

## Tests

```powershell
..\fred\.venv\Scripts\python -m pytest
```

Les tests utilisent des bases jetables (`fred_sup_template`, `fred_sup_test`, `fred_eval_*`,
`fred_drill_*`) et un faux Fred minuscule pour le contrôle des processus. Le test de restauration
lance la vraie version de Fred. 158 tests en tout. Phase 4 : `test_performance.py` (dont une vraie relance podman hors
réseau), `test_gateway.py` (dont un cycle complet de Fred par HTTP), `test_autodeploy.py`. Phase 7 : `test_skills.py`.

## Limites connues (à lire avant de compter dessus)

- **Pas d'isolement réel contre un Fred hostile.** PostgreSQL accepte toute connexion locale sans mot
  de passe (« trust »), et Fred tourne sous le même compte Windows que vous. Un code modifié qui
  s'exécuterait pourrait donc se connecter en `fred_admin`, ou lire et écrire les fichiers du
  superviseur. Le schéma réservé arrête le rôle `fred_worker`, pas un programme qui changerait de rôle.
  Il faudrait l'authentification par mot de passe (scram) et un compte Windows séparé pour Fred : ce
  sont des changements de réglages système, que je n'ai pas faits sans votre accord.
- `change evaluate --run` exécute le code candidat **sur cet ordinateur**, hors conteneur. Les
  contrôles statiques passent avant, mais ils ne valent pas une sandbox. Un évaluateur en conteneur
  demanderait de télécharger une image PostgreSQL et les dépendances Linux.
- Fred lui-même ne tourne pas en conteneur. Les passerelles LLM et de sortie existent, mais le
  fournisseur LLM est simulé et aucun connecteur réseau n'est branché. Tant que Fred n'est pas isolé,
  passer par la passerelle est un réglage de Fred, pas une contrainte.
- Le déploiement automatique est verrouillé (isolement non vérifié) et la calibration n'a pas commencé.
- L'évaluation d'une compétence demande gVisor dans la distribution `Fred-Lab` ; il n'est pas installé, et elle n'a encore
  jamais tourné dans un vrai conteneur (les tests emploient le Python de l'ordinateur).
- Les mesures de performance n'ont de sens qu'avec de vrais objectifs et un vrai LLM ; avec le LLM
  simulé, elles vérifient l'outil de mesure.
- Le superviseur ne démarre pas tout seul (aucune tâche planifiée). Lancez `watch` vous-même.
- Les tables `safety_trips` et `event_anchors` sont restées dans `public`.
