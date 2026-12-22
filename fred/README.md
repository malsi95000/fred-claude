# Fred — phases 1 à 7 : noyau sûr, action contrôlée, autonomie productive, apprentissage, délégation, causes, compétences

Ce dépôt implémente les phases 1 à 7 de la spécification `FRED_SPEC_TECHNIQUE_V2.5.md` (version 2.5.1).

C'est un noyau Python + PostgreSQL qui fait respecter les règles : budgets, permissions, approbations,
pause et journal. Il est piloté par un **LLM simulé** : aucun appel n'est payant et les prix sont fictifs.

La phase 3 ajoute :

- une sandbox réelle (podman sans réseau dans la distribution WSL `Fred-Lab`) ;
- un web simulé qui contamine le cycle ;
- des objectifs vérifiés par le noyau ;
- la bascule de fournisseur et les factures ;
- les propositions de modification de Fred lui-même.

Ces propositions sont jugées par un **superviseur séparé** (`..\fred-supervisor`, commande `fred-admin`).

La phase 4 ajoute l'apprentissage sur preuves (procédures promues par leurs applications vérifiées),
l'escalade de modèle bornée, la mesure de la mémoire, et, côté superviseur, l'évaluation de la
performance, les paliers d'autonomie et la passerelle LLM et de sortie.

La phase 5 ajoute la délégation : une tâche peut confier un travail borné à un sous-agent.

La phase 6 ajoute le raisonnement causal : Fred propose plusieurs causes, puis une expérience contrôlée en
sandbox les départage.

La phase 7 ajoute les compétences : Fred écrit un calcul réutilisable, la base juge ses essais, le superviseur le
réévalue, et il ne tourne que dans une sandbox dont l'isolement vient d'être prouvé. Le LLM reste simulé.

## Démarrage rapide (PowerShell, depuis ce dossier)

PostgreSQL 17 est installé sans droits administrateur dans `%LOCALAPPDATA%\fred-postgres`
(binaires officiels). Le serveur ne démarre pas tout seul : lancez-le avant de travailler.

```powershell
.\.venv\Scripts\python -m fred db start
```

```powershell
.\.venv\Scripts\python -m fred init
```

`init` applique les migrations manquantes (une base de phase 1 passe en phase 2 sans perte) ;
`init --reset` repart de zéro.

```powershell
.\.venv\Scripts\python -m fred run --until-idle
```

Au premier lancement, Fred crée deux pistes, un objectif évalué et deux tâches : il écrit
`var/workspace/notes/note-de-cadrage.md`, puis veut l'envoyer à un relecteur. L'envoi est un effet
externe : **la tâche attend votre décision**, les autres continuent.

```powershell
.\.venv\Scripts\python -m fred approvals
```

Vous voyez les arguments exacts de l'action (destinataire, objet, texte) et leur empreinte. Ensuite :

```powershell
.\.venv\Scripts\python -m fred approve ID
```

(ou `fred refuse ID`), puis relancez `fred run --until-idle` : le noyau exécute l'action approuvée
une seule fois. Le canal est simulé : le message est écrit dans `var/outgoing/`.

```powershell
.\.venv\Scripts\python -m fred status
```

## Interface web du propriétaire

Tout ce que font les commandes ci-dessous est aussi disponible dans une interface web :

```powershell
.\.venv\Scripts\python -m fred web --open
```

Elle s'ouvre sur **http://127.0.0.1:8770/** (autre port : `fred web --port 8771`). Arrêt : Ctrl+C dans
le terminal (le worker lancé depuis la page termine d'abord son cycle).

- **Tableau de bord** : décisions en attente, messages non lus, coûts LLM du mois et du jour, prochaine
  revue, finances détaillées, répartition des trois objectifs sur 30 jours, tâches par état, worker,
  journal chaîné et signaux d'alerte.
- **À décider** : chaque action en attente avec ses arguments exacts, son empreinte, le motif donné par
  Fred (affiché comme une donnée, pas comme une instruction) ; boutons Approuver / Refuser. Aussi les
  issues inconnues à trancher et les demandes de permission, plus l'historique des décisions.
- **Autonomie** (phase 3) :
  - déposer ou arrêter un objectif avec ses critères (contrôle sandbox, fichier) ;
  - exécutions de la sandbox (commande, sorties) et lectures web ;
  - adresses autorisées, factures avec leur rapprochement ;
  - propositions de modification de Fred, avec le verdict du superviseur (lecture seule).
- **Apprentissage** (phase 4, lecture seule) : procédures et leçons à l'essai avec leur bilan
  d'applications, faits et hypothèses à valider, dernière mesure de la mémoire, escalades et promotions,
  et une copie de ce que le superviseur a établi (paliers, appels de la passerelle, sorties demandées,
  verrou du déploiement automatique). La vue de confiance reste `fred-admin`.
- **Délégation** (phase 5, lecture seule) : mandats en cours et terminés, outils accordés ou refusés, coûts,
  résultat affirmé par chaque sous-agent, coût du jour par tâche racine, délégations refusées.
- **Causes** (phase 6, lecture seule) : problèmes constatés, causes concurrentes, expériences avec ce qui était
  prédit et ce qui a été observé, verdict rendu par la base.
- **Compétences** (phase 7) : cahier des charges, essais, avis du superviseur, usage, preuve d'isolement ; vous pouvez
  suspendre ou retirer une compétence. La mise en service se fait dans `fred-admin skill`.
- **Objectifs**, **Tâches** (détail : cycles, actions, artefacts, expérience), **Mémoire** (recherche par
  profil, validation d'un souvenir), **Expériences**, **Fichiers** (espace de travail et messages
  envoyés par le canal simulé), **Messages** de Fred, **Journal** (vérification de la chaîne, ancrage),
  **Permissions** (accorder, révoquer, refuser une demande), **Santé** (invariants).
- Barre du haut : lancer le worker jusqu'au repos ou en continu, l'arrêter, mettre Fred en pause ou le
  reprendre. Les décisions (approuver, refuser, trancher, accorder, révoquer, valider un souvenir,
mettre en pause, réarmer les disjoncteurs) demandent un second clic de confirmation.

Sécurité : le serveur n'écoute que sur 127.0.0.1, refuse tout autre nom d'hôte (protection contre le
« DNS rebinding »), exige un jeton aléatoire créé à chaque lancement pour chaque appel à l'API, et prend
son port en exclusivité (un autre programme ne peut pas écouter le même port en même temps). Aucun
script externe ; le texte venant de Fred n'est jamais interprété comme du HTML. La page se rafraîchit
toutes les 5 s, sauf pendant que vous écrivez ou confirmez quelque chose.

## Commandes

| Commande | Rôle |
|---|---|
| `db init / start / stop / status` | serveur PostgreSQL local de développement |
| `init [--reset]` | rôles, base, migrations, valeurs initiales |
| `run [--until-idle] [--once] [--max-cycles N]` | lance le worker avec le LLM simulé (`--fake demo` par défaut) |
| `status` | état, tâches, finances, décisions en attente, objectifs bloqués, répartition |
| `approvals` / `approve ID` / `refuse ID` | actions externes en attente ; usage unique, liée à l'empreinte |
| `unknown` / `resolve ID --outcome succeeded\|failed --note TEXTE` | issues inconnues (crash, délai) à trancher |
| `permission-requests` / `refuse-permission ID` | demandes de capacité faites par Fred |
| `grant CAPACITÉ --evidence TEXTE [--request ID]` / `revoke ID --reason TEXTE` | permissions |
| `memory list` / `memory trial` / `memory recall TEXTE [--profile P]` / `memory validate ID --evidence TEXTE` | mémoire ; `trial` : procédures à l'essai et leur bilan |
| `eval memory [--keep] [--out FICHIER]` | mesure avec et sans mémoire, mêmes cas, deux bases jetables (rapport dans `var/reports/`) |
| `experiences` | épisodes construits par le noyau à la fin des tâches |
| `mandates` | mandats confiés à des sous-agents, coût du jour par tâche racine |
| `causes` | causes recherchées, expériences et verdicts |
| `skills [list]` / `skills suspend NOM --reason T` / `skills retire NOM --reason T` | compétences écrites par Fred, preuve d'isolement, suspension ou retrait |
| `health` | contrôle des invariants (à lancer après un test de longue durée) |
| `pause [raison]` / `resume` / `clear-trip` | pause et disjoncteurs |
| `journal [--tail N] [--verify]` / `anchor [--to TEXTE]` | journal chaîné et ancres |
| `outbox [--read]` / `goals` / `tasks` | messages au propriétaire, listes |
| `web [--port N] [--open]` | interface web du propriétaire (http://127.0.0.1:8770/ par défaut) |
| `goal add TITRE [--check NOM] [--artifact CHEMIN] [--rationale T] [--priority N]` / `goal stop ID --reason T` | objectif déposé par vous, critères vérifiés par le noyau |
| `url list` / `url add URL [--note T]` / `url remove URL` | adresses que Fred peut lire sans les avoir trouvées en recherche |
| `invoice list` / `invoice add --provider P --start J --end J --amount M --reference R --evidence T` | factures des fournisseurs, rapprochées des coûts enregistrés |
| `sandbox` / `web-reads` | disponibilité de la sandbox et dernières exécutions ; recherches et lectures web |

Un identifiant peut être abrégé (au moins 6 caractères). Les commandes du propriétaire utilisent le rôle
`fred_admin` ; le worker, le rôle `fred_worker`, qui ne peut ni décider une approbation, ni créer une
demande hors des fonctions contrôlées, ni trancher une issue inconnue, ni modifier les réglages du
propriétaire, les permissions, les plafonds ou le registre des dépenses.

## Ce que la phase 2 ajoute

- **Approbations** : effet externe = approbation à chaque fois ; la tâche attend, la boucle continue.
  Après un refus, une demande comparable (même outil, même destinataire) est bloquée 7 jours ; au plus
  5 demandes ouvertes et 5 par jour ; expiration après 72 h. Tout est tenu par la base.
- **Exécutions idempotentes** : clé calculée par le noyau et transmise au canal ; la même demande
  retrouve son exécution au lieu d'en créer une seconde. Crash ou délai pendant un effet externe :
  état `unknown`, jamais de répétition automatique, alerte, et c'est vous qui tranchez.
- **Outils de fichiers** confinés à `var/workspace` (chemins relatifs, taille et volume bornés).
- **Mémoire** : faits, leçons et procédures citent leurs sources ; contradictions toujours présentées
  ensemble ; rappel plein texte sous budget de tokens, pondéré par profil ; expériences construites par
  le noyau sans LLM, leçons tirées en revue avec l'expérience pour source.
- **Tranches contraignantes** : l'enveloppe du cycle tient dans ce qui reste de la tranche ; tranche
  épuisée → objectif bloqué jusqu'à sa réévaluation en revue. Pas de « quitte ou double » après une
  tranche ratée ; une tranche « réussie » exige une preuve enregistrée par le noyau.
- **Trois objectifs permanents** : ordre de service selon les allocations décidées par Fred ;
  répartition mesurée sur 30 jours ; au-delà de 70 % ou pour un objectif délaissé, justification exigée
  en revue, sinon alerte.
- **Garde-fous contre l'emballement** : quotas journaliers d'objectifs, de tâches et de souvenirs ;
  alertes identiques regroupées ; réponses de pérennité obligatoirement sourcées.

## Ce que la phase 3 ajoute

- **Sandbox** (`sandbox_run`) : `podman run` dans `Fred-Lab`, image `python:3.13-slim` épinglée par
  empreinte.
  - Sans réseau, toutes capacités retirées, lecture seule hors de `/work`.
  - Mémoire, CPU, processus et taille des fichiers bornés ; délai maximal.
  - Les fichiers modifiés reviennent dans l'espace de travail.
  - Un contrôle nommé qui passe d'un échec à une réussite devient une preuve `check_passed`. Un contrôle
    qui réussit dès le départ ne prouve rien.
  - Relancer la même commande sur un espace inchangé est refusé.
- **Web** (`web_search`, `fetch_url`) : moteur et pages simulés (`tools/web_corpus.json`).
  - Seules sont lisibles les adresses trouvées en recherche dans la même tâche racine, ou celles que vous
    autorisez (`fred url add`).
  - Tout contenu lu **contamine le cycle** : plus d'effet externe, de délégation ni de dépense jusqu'à la
    fin du cycle. Une injection dans une page reste une donnée.
- **Objectifs vérifiés** : vous déposez un objectif avec un contrôle ou un fichier attendu. Fred le
  planifie, et le noyau constate lui-même le critère, sans LLM (preuve `criterion_met`).
  - Une vérification indépendante (profil `verification`, dossier neuf, un seul outil
    `submit_verdict`) juge les résultats ; une affirmation sans exécution ne compte pas.
  - Le démonstrateur passe de bout en bout avec la vraie sandbox.
- **Bascule de fournisseur** : modèle de secours dans la liste de routage ; un fournisseur en panne est
  évité pour le reste du cycle. Si aucun ne répond, la tâche est reportée sans pénalité et la panne
  devient un signal de pérennité.
- **Factures** : vous saisissez les factures avec leur justificatif. Un écart au-delà de la tolérance
  (10 % ou 0,50 €) devient un signal et une alerte, une seule fois par facture.
- **Propositions de modification** : `inspect_source` puis `propose_change` (hypothèse, mesure, coût
  maximal, condition de retour arrière), `propose_patch` (diff limité à `src`, `prompts` et
  `migrations`), `run_change_tests`, puis `submit_change_for_evaluation`.
  - Fred ne peut ni s'évaluer, ni se déployer. C'est le superviseur qui évalue, et vous qui décidez.
  - Une proposition conçue après lecture du web est marquée.
- **Battement de cœur** : chaque tour du worker est inscrit dans `worker_heartbeats` ; le superviseur
  s'en sert pour relancer une version muette.
- **`FRED_HOME`** : le code peut venir d'une version figée par le superviseur, tandis que la
  configuration et les données restent dans ce dossier.

## Ce que la phase 4 ajoute

- **Procédures apprises sur preuves** (§8.3) : Fred déclare qu'il applique une procédure
  (`apply_procedure`, avec ce qu'il en attend). À la fin de la tâche, le noyau tranche :
  - réussite seulement si une preuve du noyau (`check_passed`, `criterion_met`) est postérieure à la
    déclaration ; tâche échouée ou annulée : échec ; sinon, non concluant ;
  - promotion automatique après 2 réussites dans 2 tâches racines différentes, et deux fois plus de
    réussites que d'échecs ; réfutation quand 2 des 3 dernières applications échouent ;
  - faits et hypothèses : validation par vous seul. Un candidat écrit par un sous-agent reste visible
    dans sa seule tâche racine. La base est l'arbitre (`memory_set_status`), le refus est journalisé.
- **Escalade de modèle** (AT-25) : vers la cible fixée dans `[routing.escalation]`, une fois par tâche
  au plus. Déclencheurs vérifiables seulement : sortie invalide après la relance corrective, ou rejet par
  la vérification indépendante. Au-delà de `max_escalations_per_day` par profil : disjoncteur et alerte.
- **Mesure de la mémoire** (`fred eval memory`) : mêmes cas, deux bases jetables, avec et sans rappel.
  La réussite est le `criterion_met` du noyau, la règle de décision est écrite avant la mesure. Avec le
  LLM simulé, le rapport vérifie l'outil de mesure, pas le gain d'un vrai modèle (il le dit).
- **Plafond de tranche par domaine** : `check_stage` lit `supervisor.autonomy_caps`, tenu par le
  superviseur d'après des issues qu'il vérifie lui-même (paliers, décision D17).
- **Passerelle** (facultative) : avec `[inference] gateway_url`, tout appel LLM et toute lecture web
  passent par `fred-admin gateway serve`. Le superviseur réserve et engage le coût, place votre directive
  en tête, borne la sortie et journalise. Sans réglage : LLM simulé dans le processus, comme avant.

### Le superviseur

```powershell
..\fred-supervisor\fred-admin.cmd init
```

Voir `..\fred-supervisor\README.md`. `init` déplace les tables du propriétaire dans un schéma
`supervisor` où Fred ne peut rien écrire, puis enregistre la copie de base du code. Fred continue de
fonctionner tel quel.

**Après `fred init --reset`, relancez `fred-admin init`** : la base recréée n'a plus de schéma
`supervisor`.

**Passage en phase 4 d'une base existante** : `fred init` applique la migration 005 (utilisations des
souvenirs, règle de promotion, cibles d'escalade), puis `fred-admin init` ajoute les tables du
superviseur de phase 4 et complète `supervisor.toml`.

**Passage en phase 5 d'une base existante** : sauvegarde (`fred-admin backup`), `fred init` (migration 006,
table `mandates`), puis `fred-admin init`.

**Passage en phase 6 d'une base existante** : sauvegarde (`fred-admin backup`), `fred init` (migration 007,
tables `causal_*`), puis `fred-admin init`.

**Passage en phase 7 d'une base existante** : sauvegarde (`fred-admin backup`), `fred init` (migration 008, tables
`skill_*` et `isolation_checks`), puis `fred-admin init`. Les compétences ne servent qu'une fois gVisor installé (voir
« Ce que la phase 7 ajoute »).

## Ce que la phase 5 ajoute

- **Mandat** : l'outil `delegate` confie à un sous-agent un objectif, des critères d'acceptation, des outils, des
  entrées par référence, un budget, une échéance et un nombre d'appels. Le sous-agent est une tâche du même
  noyau, pas un processus à part. Il ne voit que son mandat : ni l'historique du parent, ni les objectifs, ni les
  finances.
- **Pouvoirs** : au plus ceux du parent. Un sous-agent ne délègue pas, ne déclenche aucun effet externe, ne
  demande pas de permission. Un outil que le parent n'a pas est retiré du mandat et signalé.
- **Budget hiérarchique** : l'enveloppe du mandat est prise sur celle du cycle parent, qui reste comptée en plein
  jusqu'à la fin du dernier mandat. L'inutilisé revient alors.
- **Limites tenues par la base** (`mandate_create`) : profondeur 1, 3 mandats actifs par tâche et 5 en tout,
  budget minimal, 20 mandats par jour et par profil (au-delà, alerte). Même objectif et mêmes entrées dans une
  même tâche racine : refusé pendant 24 h, sauf après un échec, et deux échecs suffisent.
- **Résultat** : remis au parent comme une donnée à vérifier, avec la liste des documents rendus, que
  `read_mandate_result` permet de lire. Il est remis à nouveau tant que le modèle n'a pas répondu après l'avoir vu.
- **Contamination** : un document, un fichier, un souvenir ou une expérience produit après une lecture externe reste
  marqué, et contamine le cycle qui le relit, quel que soit l'agent. Une exécution en sandbox est marquée dès que
  l'espace de travail contient un tel fichier. Souvenirs et expériences externes n'apparaissent plus dans le rappel
  automatique : seul `recall_memory` les donne. Un fichier de moins de 32 octets n'est reconnu que sous le même nom.
- **Sandbox** : l'exécution est inscrite en base avant de lancer le programme. Un crash ou une sortie illisible ne
  fait donc disparaître ni l'exécution, ni la vérification qu'elle impose.
- **Mémoire** : ce qu'un sous-agent écrit est un candidat, visible seulement dans l'arbre de sa tâche racine.
- **Attente** : une tâche n'est pas reprise tant qu'un de ses mandats est actif. Échéance, arrêt de l'objectif ou
  crash : le noyau clôt le mandat et rend l'argent.
- **Vérification** : du code exécuté par un sous-agent déclenche la même vérification indépendante. Un cycle arrêté
  par une limite est vérifié aussi ; si la vérification ne peut pas avoir lieu, la tâche reste ouverte.
- **Rythme** : déléguer ne remet pas la stagnation à zéro ; trois cycles sans preuve de progrès mènent à la revue.
- Le modèle ne reçoit plus que les outils utilisables dans son type de tâche.

Limite connue : le titre et les consignes d'une tâche, le titre d'un objectif et le résumé d'un cycle ne sont pas
marqués, même écrits après une lecture externe (la spécification limite la contamination au cycle). Un texte piégé
peut donc influencer un cycle suivant par ce chemin. Les envois externes demandent toujours votre approbation.

Écarts assumés avec la spécification : l'appel au modèle en cours à l'échéance va à son terme et son résultat est
gardé (il est déjà payé) ; une panne du fournisseur ne consomme pas les appels du mandat, mais reste engagée au
montant réservé, faute de connaître son coût.

Essai avec le LLM simulé : `fred goal add "Veille sur …" --artifact notes/veille.md`, `fred run --until-idle`,
puis `fred mandates`. Réglages : section `[delegation]` de `config/fred.toml`.

## Ce que la phase 6 ajoute

Une cause n'est établie que par une expérience contrôlée. Voir un symptôme disparaître après une correction ne
suffit pas.

- **Causes concurrentes** (`propose_causes`) : un problème et 2 à 4 causes plausibles, nommées H1, H2… Chacune est un
  souvenir de nature « hypothèse ». Une explication seule est refusée.
- **Expérience** (`run_experiment`) : une mesure (toujours la même commande), un témoin inchangé, et des variantes qui
  changent chacune un seul passage d'un fichier. Tout tourne sur des copies ; l'espace de travail ne change pas.
- **Prédictions d'abord** : pour chaque variante, chaque cause annonce si le symptôme disparaît ou persiste. La base
  inscrit et fige ces prédictions avant la première exécution.
- **Plans refusés** : une cause sans variante qui la mette seule à l'épreuve, une variante qui touche au fichier de mesure
  ou ne change qu'un commentaire, un résultat déjà observé depuis que le symptôme est mesuré. Le refus cite l'expérience
  qui l'a donné, et son verdict seulement si elle partait des mêmes fichiers.
- **Régression** : remettre le code d'avant la panne est admis, même si son résultat était connu. C'est signalé au
  vérificateur, et une autre variante au moins doit rester à découvrir.
- **Panne ou symptôme** : une variante qui plante ne compte pas comme « le symptôme persiste ». Le code qu'une trace Python
  recopie est ignoré, et une exception que le témoin n'a jamais levée rend la variante inutilisable.
- **Verdict rendu par la base** : le témoin garde le symptôme à chaque répétition et chaque variante donne un résultat
  net, sans contredire une exécution passée, sinon l'expérience ne dit rien. La cause retenue a tout prédit ; les autres
  sont écartées, pour cette mesure et ces fichiers seulement. Si aucune ne l'emporte (deux défauts réunis, par exemple),
  aucune n'est établie ni écartée.
- **Expérience non concluante** : Fred voit le motif, pas les résultats des autres variantes. Ses prédictions
  suivantes restent ainsi de vraies prédictions.
- **Mémoire** : une cause n'est validée ou écartée que par une expérience, ou par vous. Un fait ou une leçon qui
  affirme une cause sans expérience est enregistré comme hypothèse.
- **Vérification** : une tâche qui a cherché une cause, ou qui en affirme une dans son résultat, un document ou le résumé du
  cycle, est toujours vérifiée avant d'être close.
- **Contrôle attendu** : un contrôle réussi avant la dernière modification du code ne clôt plus la tâche, il faut le relancer.

Essai avec le LLM simulé (sandbox nécessaire) : `fred goal add "Trouver la cause du total faux de la facture, testée en
sandbox" --check tests`, `fred run --until-idle`, puis `fred causes`. Réglages : section `[causal]` et
`max_experiments_per_day` de `config/fred.toml`.

Limites connues : la base établit que changer tel passage fait disparaître tel symptôme ; le nom donné à la cause reste
l'interprétation du modèle, et une variante peut tricher : le vérificateur reçoit de quoi en juger. Le repérage des phrases
qui affirment une cause se fait sur les mots. Renommer le fichier de mesure en fait une autre mesure. Les questions sur un marché ou une activité n'ont pas
d'expérience possible ici : elles restent des hypothèses.

## Ce que la phase 7 ajoute

Une compétence est un **calcul pur** : une entrée JSON, une sortie JSON, ni réseau, ni fichier, ni heure, ni secret.

- **Cahier des charges d'abord** (`propose_skill`) : schémas d'entrée et de sortie, 3 à 20 cas avec leur résultat. La base
  les fige avant la première ligne de code. Des cas qui attendent tous le même résultat sont refusés.
- **Essais jugés par la base** (`build_skill`) : le code passe un contrôle statique, puis chaque entrée (les cas, et d'autres
  tirées au hasard) tourne deux fois, seule dans son conteneur, exactement comme à l'usage : le code ne peut pas
  reconnaître un essai pour s'y tenir bien. Il ne reçoit jamais les résultats attendus. Un résultat faux, hors du schéma ou
  qui change d'une fois à l'autre est un échec ; cinq échecs, et la version est abandonnée. Une panne de la sandbox, une
  mise en veille ou une série de plus de 240 s ne compte pas comme un échec (quinze au plus). Une entrée restée muette est
  relancée une fois ; muette deux fois, c'est un échec. Une réponse tient en 10000 caractères.
- **Arrêt immédiat** : pause, disjoncteur et permission sont relus avant chaque conteneur, pas seulement au début.
- **Un conteneur plus strict** : tout en lecture seule sauf `/tmp` et la sortie, de taille bornée, et un filtre du noyau (seccomp,
  `sandbox/seal.py`) posé avant le code, qui interdit de créer le moindre processus. S'il ne peut pas être posé, le code
  n'est pas lancé.
- **Isolement prouvé** : avant de servir, et au moins toutes les 24 h, un programme tente douze évasions (réseau, fichiers de
  l'ordinateur, moteur de conteneurs, secrets, droits d'administrateur, noyau, mémoire…). Une seule réussit, ou le
  compte rendu est incomplet : aucune compétence ne tourne, et vous êtes prévenu.
- **gVisor exigé** : un conteneur ordinaire partage le noyau de la distribution WSL. Avec gVisor, le code parle à un noyau
  de remplacement. C'est la règle par défaut ; vous seul pouvez l'assouplir (réglage `skill_isolation`).
- **Mise en service** : jamais par Fred. Le superviseur rejuge le code avec ses propres programmes et ses propres entrées ;
  vous décidez, ou lui seul après la calibration (voir `..\fred-supervisor\README.md`).
- **Usage surveillé** (`use_skill`) : entrée et sortie vérifiées à chaque fois. Trois échecs sur les cinq dernières
  utilisations, et la base suspend la compétence. Seul le propriétaire peut alors la remettre en service.
- **Contenu externe** : une compétence écrite après une lecture du web reste marquée, son texte et ses résultats aussi,
  et sa mise en service demande votre accord.

Essai avec le LLM simulé (sandbox et gVisor nécessaires) : `fred goal add "Créer une compétence qui écrit les durées
lisiblement"`, `fred run --until-idle`, `fred skills`. Réglages : section `[skills]` de `config/fred.toml`.

**Installer gVisor** (à faire avec votre accord, dans la distribution `Fred-Lab`) : programme `runsc` de
<https://gvisor.dev/docs/user_guide/install/>, placé dans `/usr/local/bin/runsc`. Des utilisateurs signalent que, sous WSL 2
sans droits d'administrateur, la plateforme par défaut échoue ; ajoutez alors `"platform=ptrace"` à `runtime_flags`, dans
`config/fred.toml` et dans `supervisor.toml`. Rien de cela n'a encore été essayé sur cet ordinateur.

Limites connues : le contrôle statique écarte ce qui n'est pas un calcul, mais il se contourne ; la barrière est la sandbox.
Douze tentatives bloquées ne prouvent pas qu'aucune autre ne passerait. Le filtre seccomp est vérifié instruction par
instruction, mais n'a encore jamais été posé dans un vrai conteneur ni sous gVisor : lancez d'abord les tests
`real_sandbox`. Un essai lance une trentaine de conteneurs, trois à la fois (réglage `parallel`).
Des cas mal choisis par Fred laissent passer un calcul faux : relisez-les avant de mettre en service.

## Tests

```powershell
.\.venv\Scripts\python -m pytest
```

581 tests sur une base dédiée `fred_test`, vidée avant chaque test (quelques minutes). Pour aller plus vite, lancez
plusieurs lots de fichiers en même temps, chacun avec sa base (variable `FRED_TEST_DB`). PostgreSQL doit
tourner (`fred db start`) : sinon presque tous les tests sont **ignorés** (« s »), pas réussis.
Onze d'entre eux portent sur l'interface web (jeton, hôte, en-têtes, décisions, worker, port exclusif,
pages Autonomie, Apprentissage, Délégation, Causes et Compétences). Les tests marqués `real_sandbox` lancent de vrais conteneurs : comptez une à deux
minutes de plus. Pour les exclure : `pytest -m "not real_sandbox"`.
Phase 1 : AT-02, 04, 05, 08, 12, 13, 15 à 19, 21 à 24, 31 à 35, 37, 41, 45 à 54, plus AT-55, 56, 58 et
les scénarios hostiles. Phase 2 : AT-03, 07, 09, 11, 14, 38, 39, 40 et 44 (adaptés au mémo), le jeu
fixe de requêtes de rappel, et une version comprimée du test d'endurance. Phase 3 :

- AT-01, AT-06, AT-10, AT-20, AT-36 et AT-42 ;
- l'isolement de la sandbox (réseau, droits, écriture, ressources) ;
- le démonstrateur (variantes A et B, vérification indépendante) ;
- AM-01, AM-02 et AM-07 côté Fred.

Phase 4 : promotion et réfutation sur preuves, visibilité des candidats de sous-agent, AT-25
(escalade et disjoncteur), mesure de la mémoire, passage par la passerelle, page Apprentissage.

Phase 5 (`test_delegation.py`) : AT-26 à AT-29, limites et budgets tenus par la base, échéance, crash du
sous-agent ou du parent, contexte isolé, contournements, parcours complet de démonstration. Défauts trouvés par deux
relectures, un test chacun : `test_delegation_guards.py` et `test_containment.py`.

Phase 6 (`test_causal.py`) : le critère de sortie (mêmes deux défauts, deux cas, la bonne cause à chaque fois),
l'absence de conclusion sans expérience, les plans refusés, les pannes, les contournements et les défauts trouvés par une
première relecture. `test_causal_traps.py` : ceux de la seconde.

Phase 7 (`test_skills.py`, `test_skills_life.py`, `test_skills_db.py`) : le critère de sortie (compétence écrite, essayée, mise en service, utilisée,
retirée), chaque tentative d'évasion qui bloque tout, les cahiers des charges trop faibles, les codes faux ou tricheurs,
la suspension automatique, le contenu externe, les coupures en cours d'essai, et l'évasion tentée dans la vraie sandbox
(`real_sandbox`, avec et sans gVisor). `test_skills_db.py` appelle les fonctions de la base à la place d'un noyau compromis,
et garde un test par défaut trouvé à la relecture.

Les tests du superviseur (SV-01 à 12 ; AM-02 à 06, 08, 10 à 12 ; paliers et calibration) sont dans
`..\fred-supervisor`.

**Test de 72 h de la phase 3** (à lancer vous-même) : `fred-admin start`, puis `fred-admin watch`
pendant 72 h, avec un objectif déposé (`fred goal add … --check …`). Vérifiez ensuite `fred health`,
`fred journal --verify` et `fred-admin registry verify`.

**Test de 24 h** (à lancer vous-même) : `fred run` dans un terminal pendant 24 h, en décidant les
approbations au fil de l'eau, puis `fred health` et `fred journal --verify`. Avec le LLM simulé, Fred
se met vite au repos : le test vérifie surtout que rien ne dérive (baux, revues, enveloppes, journal).

## Organisation

```text
config/fred.toml              budgets, limites, scheduler, politique, approbations, mémoire, prix simulés
prompts/central_directive.v1.md, mandate.v1.md (sous-agents)
migrations/001_schema.sql     phase 1 : tables, rôles, droits, journal chaîné, fonctions budgétaires
migrations/002_phase2.sql     phase 2 : réglages du propriétaire, demandes, règle des tranches
migrations/003_phase3.sql     phase 3 : exécutions sandbox, lectures web, critères, factures, adresses
migrations/004_selfmod.sql    phase 3 : propositions de modification, artefacts, battements de cœur
migrations/005_phase4.sql     phase 4 : utilisations des souvenirs, promotion sur preuves, cibles d'escalade
migrations/006_phase5.sql     phase 5 : mandats, création et clôture contrôlées
migrations/007_phase6.sql     phase 6 : causes concurrentes, expériences, prédictions figées, verdict
migrations/008_phase7.sql     phase 7 : compétences, essais, preuve d'isolement, mise en service, suspension
src/fred/
  cli.py, owner.py (actions du propriétaire, partagées par la CLI et le web),
  bootstrap.py, devdb.py, settings.py, db.py, journal.py, contracts.py
  web/        server (serveur local, API), static/ (page, styles, script)
  core/       tasks, scheduler, context, cycle, executions, approvals, guards, health,
              first_start, continuity, criteria, verification, worker
  sandbox/    runner (podman dans WSL, ou désactivée), entry (lancement dans le conteneur)
  policy/     engine (refus par défaut), budget (façade des fonctions de la base)
  economics/  snapshot, assessment, stages (tranches), balance (trois objectifs)
  memory/     sources, recall (rappel plein texte), experiences
  inference/  pricing, fake (LLM simulé : scripté et démonstration), gateway (client de la passerelle)
  learning/   promotion sur preuves, memory_eval (mesure avec et sans mémoire)
  delegation/ orchestrator (mandats, remise, clôture), results (schémas des résultats)
  causal/     moteur causal (plan, exécution sur des copies, lectures) ; la base mesure et tranche
  skills/     compétences : cycle de vie, driver et probe (exécutés dans la sandbox)
  tools/      base, registry (registre fermé), files (espace de travail), channel (canal simulé),
              sandbox (sandbox_run), web (recherche et lecture simulées), selfmod (propositions),
              delegation (delegate, read_mandate_result, submit_result),
              causal (propose_causes, run_experiment),
              skills (propose_skill, build_skill, use_skill, read_skill, retire_skill)
tests/
```

## Ce qui reste pour la suite

- Pas de vrai LLM : il faut d'abord choisir les fournisseurs (D6).
- Pas de vrai canal de messages : canal simulé par fichiers tant que D9 n'est pas tranchée.
- Pas de vrai web : la passerelle de sortie existe (refus par défaut, règles par destination), mais aucun
  connecteur réseau n'est branché ; il faut un fournisseur de recherche.
- Isolement : Fred tourne sous votre compte Windows, avec une base en « trust ». Le schéma
  `supervisor` arrête le rôle `fred_worker`, pas un programme modifié qui changerait de rôle.
  Pour durcir : authentification scram, compte Windows séparé, et Fred et l'évaluateur en conteneur.
  Ce sont des réglages système, à faire avec votre accord.
- Le déploiement automatique du superviseur est écrit mais **verrouillé** tant que l'isolement n'est
  pas vérifié (règle « trust », même compte Windows). Il exige aussi 10 déploiements décidés par vous
  (calibration, D19).
- Les mesures de la phase 4 (mémoire, paliers, calibration des coûts) ne disent rien d'un vrai modèle
  tant que le LLM est simulé.
- Les sous-agents simulés vérifient les règles, pas l'intérêt réel de déléguer.
- Compétences : gVisor n'est pas installé, donc aucune ne peut tourner pour l'instant hors des tests.
- Phases 8 et suivantes de la spécification.

## Écarts assumés par rapport à la spécification

- Migrations en SQL numérotées (`migrations/`) plutôt qu'Alembic.
- **Mandats** : un outil payant hors LLM (recherche) est réservé sur la tâche racine, pas dans l'enveloppe LLM du
  mandat ; il compte dans le coût du mandat.
- **AT-40 / AT-44** : le mémo V2.5.1 donne trois objectifs d'importance égale et laisse Fred choisir
  les parts. Pas de plafond sur la pérennité ; à la place : ordre de service équitable, rapport de
  répartition et justification exigée. Le seuil (70 % sur 30 jours) est provisoire : **décision D24 à
  trancher**.
- **D7** : la lecture de l'espace de travail (`effect:local_read`) est accordée d'office, comme le
  propose l'annexe B ; `fred revoke` la retire.
- **D9** : canal de messages simulé (fichiers JSON dans `var/outgoing/`), idempotent par clé.
- Table `artifacts` : les fichiers écrits par les tâches y sont aussi enregistrés (preuve et contrôle
  d'acceptation).
- Authentification « trust » limitée à localhost : réglage de développement, à durcir avant toute
  exploitation.

## Si vous recréez l'environnement virtuel

Le dossier `src` est rendu importable par un fichier `fred-src.pth` placé dans `.venv`. Après une
recréation de `.venv`, réinstallez les dépendances et remettez ce fichier, ou installez le projet :
`.\.venv\Scripts\python -m pip install -e .[dev]`.
