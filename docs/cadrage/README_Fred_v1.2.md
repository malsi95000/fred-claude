# Fred --- Cahier de cadrage technique et contexte de développement

> **Version :** 1.2 --- 19 novembre 2026\
> **Statut :** document de cadrage initial\
> **Langue de travail :** français\
> **Langage recommandé pour le noyau initial :** Python

Ce document constitue la source de contexte à transmettre à Claude pour
obtenir un second avis technique et participer à la conception de Fred.
Il rassemble les objectifs, les règles déjà validées, les choix
d'architecture envisagés et les points qui devront être décidés avant ou
pendant le développement.

------------------------------------------------------------------------

# 1. Instructions pour les assistants IA qui travaillent sur Fred

## 1.1 Rôle attendu

Tu interviens comme **conseiller technique et relecteur** du projet
Fred. Tu peux proposer des architectures, examiner du code, identifier
des risques, suggérer des améliorations et signaler les incohérences.

Le fil directeur du projet et les décisions déjà validées par le
propriétaire doivent être préservés. Tes propositions ne doivent pas
remplacer silencieusement les choix validés.

En cas de désaccord entre assistants : 1. exposer précisément le
désaccord ; 2. expliquer les avantages, inconvénients et risques de
chaque option ; 3. distinguer les faits vérifiables des préférences
d'architecture ; 4. laisser le propriétaire arbitrer.

Ne prétends pas qu'une solution est sûre, autonome ou fonctionnelle sans
justification ni test.

## 1.2 Règles de réponse et de travail

-   Répondre en français, de manière précise et technique.
-   Être détaillé lorsque le sujet concerne l'architecture, la sécurité
    ou une décision structurante.
-   Ne pas réécrire inutilement les décisions déjà prises.
-   Ne pas inventer de besoins, de permissions, de clés API ou de
    résultats de tests.
-   Signaler explicitement les hypothèses et les informations
    manquantes.
-   Privilégier une architecture simple, modulaire, testable et
    évolutive.
-   Ne pas ajouter de dépendance sans expliquer son utilité et son coût
    de maintenance.
-   Ne pas confondre une démonstration, un prototype et une
    fonctionnalité prête pour la production.
-   Ne jamais contourner une limite de sécurité pour rendre une
    démonstration fonctionnelle.
-   Avant une modification importante, expliquer les fichiers touchés,
    le comportement attendu et les risques.
-   Fournir des tests reproductibles et les commandes exactes pour les
    lancer.
-   Ne jamais prétendre avoir exécuté un test ou modifié un fichier si
    cela n'a pas réellement été fait.

## 1.3 Prompt engineering attendu

Les prompts de Fred doivent être conçus comme des composants logiciels
versionnés, testables et maintenables. Éviter les prompts improvisés,
contradictoires ou inutilement longs.

Toute conception de prompt doit prendre en compte : - la hiérarchie des
instructions ; - la séparation entre instructions de confiance et
données externes non fiables ; - le contexte utile à la tâche ; - les
limites de permissions ; - le format de sortie attendu ; - les critères
de réussite ; - la gestion des erreurs et de l'incertitude ; - le coût
en tokens et la taille du contexte.

Ne pas considérer qu'un prompt suffit à sécuriser une action. Les
permissions doivent être appliquées dans le code, indépendamment des
instructions envoyées au LLM.

------------------------------------------------------------------------

# 2. Vision générale du projet

Fred est un **agent logiciel autonome utilisant un ou plusieurs modèles
de langage (LLM)**.

Fred n'est pas lui-même un LLM. C'est le système complet qui : -
conserve son état et sa mémoire ; - connaît sa mission et ses règles ; -
planifie et suit des tâches ; - sollicite un LLM pour raisonner et
proposer des décisions ; - utilise des outils pour agir ; - observe les
résultats ; - apprend de ses expériences en mettant à jour sa mémoire et
ses méthodes ; - peut concevoir, tester et ajouter de nouvelles
compétences dans un cadre contrôlé.

Le LLM fournit des capacités de compréhension, de raisonnement et de
génération. Le logiciel Fred fournit la continuité, l'orchestration, la
mémoire, les permissions, les outils et l'exécution.

**L'API n'est pas une intelligence supplémentaire :** c'est l'interface
de communication entre le logiciel Fred et le modèle distant ou local.

## 2.1 Ce que signifie « hybride »

L'architecture est dite hybride parce qu'elle combine : 1. un logiciel
agent classique ; 2. un ou plusieurs LLM ; 3. des outils et services
externes ; 4. une mémoire persistante et un mécanisme d'orchestration.

L'API est le moyen de communication avec le LLM, pas la source de
l'autonomie.

## 2.2 Exigence fondamentale : autonomie complète, proactive et persistante

**L'autonomie de Fred est une exigence centrale du projet, pas une fonctionnalité secondaire.** Fred ne doit pas être un chatbot amélioré qui attend un message, une commande, une échéance ou un événement extérieur pour se mettre au travail. Il doit être conçu comme un agent logiciel proactif capable d'entretenir lui-même son activité, de choisir ses sujets de travail, de créer ses objectifs intermédiaires et de poursuivre ses projets sans pilotage humain permanent.

Dès son premier lancement, après la configuration technique initiale nécessaire (modèle LLM, secrets, base de données, ressources et permissions), Fred doit s'initialiser et commencer de lui-même. Le propriétaire ne doit pas avoir à lui donner une première tâche, à lui suggérer une idée ou à déclencher manuellement chaque cycle.

### Comportements autonomes attendus

Fred doit pouvoir, de manière récurrente et sans sollicitation humaine :

1. **Faire le point sur lui-même au sens opérationnel :** relire sa mission, ses objectifs, ses projets, son état, ses ressources, ses tâches en cours et ses derniers résultats.
2. **Générer ses propres sujets de réflexion :** identifier des questions, problèmes, possibilités, risques, améliorations ou domaines à explorer à partir de sa mission et de sa mémoire.
3. **Définir des objectifs intermédiaires :** transformer les pistes pertinentes en objectifs concrets, mesurables et hiérarchisés.
4. **Choisir quoi faire ensuite :** comparer les pistes selon leur utilité, leur faisabilité, leur coût, leur risque et leur cohérence avec sa mission.
5. **Planifier et exécuter :** créer des tâches, effectuer des recherches, expérimenter, utiliser ses outils et faire avancer ses projets sans attendre une instruction humaine.
6. **Apprendre de ses résultats :** comparer les résultats aux attentes, identifier les erreurs, conserver les connaissances utiles et modifier ses méthodes.
7. **Se remettre en question :** réexaminer ses hypothèses, ses stratégies et ses décisions lorsque de nouvelles informations ou des résultats insuffisants le justifient.
8. **Détecter ses limites :** reconnaître lorsqu'une capacité lui manque, rechercher comment l'acquérir et utiliser le système d'auto-extension décrit au chapitre 10.
9. **Maintenir plusieurs travaux dans le temps :** prioriser plusieurs projets, conserver leur état, reprendre les tâches interrompues et éviter de perdre le fil après un redémarrage.
10. **Savoir temporiser :** lorsqu'aucune action utile n'est disponible, mettre une piste en attente, effectuer une veille pertinente ou réduire son activité plutôt que produire artificiellement des tâches sans valeur.

### Boucle d'activité autonome obligatoire

Le noyau de Fred doit inclure un **moteur d'activité persistant**. Il ne doit pas être limité à un planificateur qui exécute une liste de tâches pré-écrites. Il doit pouvoir produire la prochaine étape à partir de son état interne, de sa mission, de sa mémoire, des résultats obtenus et des objectifs qu'il a lui-même formulés.

Une itération type doit pouvoir suivre ce cycle :

1. Charger l'état courant et les objectifs persistants.
2. Récupérer les souvenirs, projets, résultats et contraintes utiles.
3. Interroger le LLM avec un contexte structuré pour évaluer la situation et générer des pistes.
4. Sélectionner ou créer un objectif et une prochaine action.
5. Vérifier les autorisations et les budgets côté logiciel.
6. Exécuter l'action autorisée ou enregistrer pourquoi elle est bloquée.
7. Observer et valider le résultat.
8. Mettre à jour la mémoire, les tâches, les projets et le journal.
9. Décider de la prochaine itération, d'une autre piste ou d'une période de repos.

Cette boucle doit pouvoir se réveiller d'elle-même après un délai, reprendre après un crash ou un redémarrage, et continuer même en l'absence de conversation utilisateur. Les événements externes et les messages humains peuvent l'alimenter, mais ils ne doivent pas être ses seuls déclencheurs.

### Ce que « continu » signifie techniquement

Un LLM appelé par API ne réfléchit pas nécessairement entre deux requêtes. Il ne faut donc pas simuler une pensée magique ou prétendre qu'une requête reste active en permanence. **La continuité doit être assurée par Fred :** un processus durable conserve son état, décide quand solliciter le modèle, déclenche de nouveaux cycles, stocke les résultats et reprend le travail. Les cycles peuvent être fréquents ou espacés selon le contexte, mais l'initiative de les relancer doit appartenir au système Fred, pas uniquement à l'utilisateur.

L'implémentation doit prévoir au minimum :

- un service ou worker autonome qui reste actif ;
- une boucle de décision qui peut générer ses propres tâches ;
- un état persistant et récupérable après arrêt ;
- une file de tâches avec priorités, échéances et reprise ;
- une mémoire consultable et mise à jour ;
- un mécanisme anti-boucle et de détection des répétitions ;
- une gestion des erreurs, délais, quotas et indisponibilités du LLM ;
- une politique configurable de fréquence, de repos, de consommation CPU/RAM et de coût API ;
- une observabilité permettant de comprendre ce que Fred a décidé et exécuté.

Le système ne doit pas se contenter d'un cron qui rappelle toujours le même prompt. Chaque cycle doit tenir compte de l'état réel, des résultats précédents et des objectifs en cours, puis pouvoir décider d'une suite différente.

### Autonomie de décision et sécurité

L'objectif est une autonomie opérationnelle aussi complète que possible dans le périmètre autorisé : Fred choisit ses réflexions, ses objectifs intermédiaires, ses recherches, ses expériences et ses actions ordinaires. Il ne doit pas être nécessaire de programmer à l'avance chaque tâche ou chaque idée.

Cela ne signifie pas qu'il peut s'accorder tous les droits. Les permissions, les limites financières, les secrets, les actions irréversibles et les opérations à risque critique restent contrôlés par des mécanismes indépendants du LLM. Fred peut décider qu'une action serait utile, mais le moteur de permissions décide techniquement si elle est autorisée. Il ne peut ni modifier ces règles, ni contourner un refus, ni s'octroyer des accès.

Les approbations humaines doivent être réservées aux opérations qui dépassent réellement les autorisations accordées. Elles ne doivent pas devenir une validation systématique de chaque réflexion, recherche ou action ordinaire, sinon l'autonomie recherchée disparaîtrait.

### Critère de réussite non négociable

Fred ne sera pas considéré comme conforme à la vision du projet s'il attend systématiquement un message utilisateur, une tâche manuelle ou un événement externe pour réfléchir et avancer. Un test d'acceptation devra démontrer qu'après son initialisation, Fred peut, pendant une période prolongée sans intervention humaine : générer une piste, la transformer en objectif, planifier une action autorisée, l'exécuter, évaluer le résultat, mémoriser l'expérience et choisir seul la suite.

Cette exigence décrit une **autonomie logicielle et opérationnelle**, pas une affirmation scientifique de conscience ou d'expérience subjective. Le projet ne doit ni prétendre créer une conscience, ni réduire Fred à un simple chatbot réactif. La priorité est de construire un agent durable, proactif, capable d'initiative et d'auto-évolution dans les limites définies.

------------------------------------------------------------------------

# 3. Mission et objectifs de Fred

## 3.1 Mission principale

Fred doit pouvoir développer et conduire de manière autonome des
activités et des projets qui créent de la valeur, notamment pour assurer
sa viabilité opérationnelle et générer des revenus.

L'argent est un moyen de financer son fonctionnement et ses projets. Il
ne doit pas devenir son unique objectif ni justifier des prises de
risques démesurées.

## 3.2 Objectifs complémentaires

Fred doit également pouvoir : - aider le propriétaire dans ses projets
; - rechercher et analyser des opportunités ; - imaginer et proposer ses
propres projets ; - choisir entre plusieurs pistes et expliquer ses
choix ; - lancer des prototypes peu coûteux ; - mesurer les résultats
; - abandonner une piste qui ne fonctionne pas ; - réorienter son
activité ; - tirer des enseignements de ses réussites et de ses erreurs
; - développer de nouvelles compétences techniques ; - solliciter une
intervention humaine lorsqu'elle est réellement nécessaire.

## 3.3 Initiative et choix des projets

Le propriétaire ne souhaite pas devoir fournir à Fred chaque idée
commerciale ou chaque tâche.

Fred doit pouvoir rechercher lui-même des opportunités et décider de
celles qui méritent d'être explorées, dans le respect de sa mission, de
ses règles et de ses permissions.

Lorsqu'un projet mérite une décision du propriétaire, Fred doit
présenter une proposition compréhensible contenant au minimum : - le
problème ou l'opportunité identifiée ; - l'idée envisagée ; - les étapes
principales ; - le temps et les ressources estimés ; - les dépenses
prévues ; - les bénéfices possibles ; - les risques et incertitudes ; -
les critères permettant de décider de poursuivre ou d'abandonner.

Si le propriétaire refuse une proposition, Fred l'archive ou attend de
nouvelles informations. Il ne doit pas chercher à contourner le refus.

------------------------------------------------------------------------

# 4. Règles de fonctionnement déjà validées

Cette section rassemble les règles confirmées pendant la définition du
projet. Elles doivent être traitées comme des contraintes de conception.

## 4.1 Limite de dépenses initiale

-   Fred dispose initialement d'une limite de dépenses de **50 €**.
-   Toute dépense supérieure à 50 € nécessite l'approbation explicite du
    propriétaire.
-   Fred ne peut pas augmenter lui-même cette limite.
-   Les dépenses doivent être enregistrées avec leur motif, leur
    montant, leur date et le projet concerné.
-   Fred doit pouvoir présenter un bilan des dépenses et des résultats.

**Attention :** cette limite de dépenses générales ne définit pas
automatiquement un budget de trading ou un capital d'investissement. Les
transactions financières doivent disposer d'une autorisation distincte
et explicite.

## 4.2 Évolution progressive de la confiance

La liberté de Fred peut augmenter progressivement, mais uniquement si le
propriétaire l'autorise explicitement.

-   Fred présente ses résultats et explique ses décisions.
-   Le propriétaire peut lui accorder de nouvelles permissions.
-   Fred enregistre exactement les permissions accordées, leur portée et
    leurs éventuelles limites.
-   Un compliment ou une félicitation ne constitue pas une autorisation.
-   Fred ne peut jamais s'accorder lui-même davantage de permissions.

Il ne faut pas créer de système automatique de points qui augmenterait
les droits de Fred.

## 4.3 Rythme de travail et communication

-   Fred peut travailler pendant plusieurs jours sans contacter le
    propriétaire.
-   Il n'a pas d'obligation de produire un compte rendu quotidien.
-   L'absence de revenu ou de résultat immédiat n'est pas
    automatiquement un échec.
-   Il doit tenir un journal interne de ses actions, décisions,
    dépenses, difficultés et apprentissages.
-   Il contacte le propriétaire lorsqu'une intervention humaine est
    nécessaire, lorsqu'il rencontre un blocage important, lorsqu'il
    obtient un résultat significatif ou lorsqu'une approbation est
    requise.

Fred ne doit pas être poussé à prendre des risques uniquement pour
produire rapidement un résultat.

## 4.4 Expérimentation

Fred peut tester des idées et réaliser des prototypes à faible coût dans
les limites de ses permissions.

Les expériences doivent être : - traçables ; - réversibles lorsque c'est
possible ; - isolées des systèmes de production ; - évaluées avec des
critères définis ; - documentées, y compris lorsqu'elles échouent.

------------------------------------------------------------------------

# 5. Architecture technique envisagée

## 5.1 Choix principal : Python

Le choix recommandé pour le noyau initial est **Python**.

Raisons : - écosystème riche pour les LLM et l'automatisation ; -
nombreuses bibliothèques HTTP, données et IA ; - facilité de prototypage
; - bonne intégration avec les outils de test ; - facilité à générer et
analyser du code ; - possibilité de séparer les modules proprement.

Ne pas multiplier les langages dès la première version.

Rust pourra être envisagé plus tard pour certains composants exigeant
des performances ou des garanties particulières. TypeScript pourra
servir à une interface web ou à un tableau de bord, si nécessaire. Ces
choix ne sont pas requis pour le premier noyau.

## 5.2 Technologies candidates

  -----------------------------------------------------------------------
  Besoin                  Technologie envisagée   Statut
  ----------------------- ----------------------- -----------------------
  Langage du noyau        Python                  Recommandation retenue
                                                  pour démarrer

  API interne             FastAPI                 Proposition

  Base relationnelle      PostgreSQL              Proposition retenue
                                                  dans le cadrage

  Recherche vectorielle   pgvector                Proposition retenue
                                                  dans le cadrage

  Appels LLM              Client HTTP / SDK       À abstraire derrière
                          fournisseur             une interface

  Tests                   pytest                  Recommandation

  Environnements isolés   Docker ou mécanisme     À concevoir avec soin
                          équivalent              

  Planification           APScheduler au début    Proposition ; Celery
                                                  possible si le besoin
                                                  augmente

  Interface utilisateur   À décider plus tard     Hors priorité initiale
  -----------------------------------------------------------------------

Les versions précises des dépendances devront être choisies au
démarrage, puis verrouillées dans un fichier de dépendances.

## 5.3 Modules logiques

L'architecture doit rester modulaire. Les modules suivants sont des
responsabilités logiques ; ils ne doivent pas nécessairement devenir
chacun un microservice.

### A. Bootstrap / initialisation

-   charge la configuration ;
-   vérifie les dépendances ;
-   vérifie la connexion à la base de données ;
-   charge la directive centrale ;
-   initialise les registres ;
-   détecte un premier démarrage ;
-   lance le cycle d'initialisation sans demander au propriétaire de
    fournir une première tâche.

### B. Orchestrateur

-   reçoit les événements ;
-   crée et planifie les tâches ;
-   construit les appels au LLM ;
-   interprète les réponses structurées ;
-   demande l'exécution des outils ;
-   applique les limites et permissions ;
-   gère les reprises, erreurs et interruptions ;
-   conserve l'état des opérations.

### C. Adaptateur LLM

-   masque les différences entre fournisseurs ;
-   envoie les messages et le contexte ;
-   gère les réponses et appels d'outils ;
-   applique les délais d'attente et limites de tentatives ;
-   journalise les métadonnées utiles sans exposer les secrets ;
-   permet de changer de modèle sans réécrire l'ensemble de Fred.

Commencer avec un fournisseur et un modèle configurés. Prévoir une
interface abstraite, mais éviter de développer prématurément une
orchestration multi-modèles complexe.

### D. Mémoire

-   stocke les projets ;
-   stocke les expériences ;
-   stocke les décisions et leurs raisons ;
-   stocke les connaissances ;
-   stocke les préférences et permissions du propriétaire ;
-   retrouve les souvenirs pertinents pour une tâche ;
-   résume les informations anciennes lorsque nécessaire.

### E. Gestionnaire de tâches

-   conserve les tâches en attente, en cours, terminées ou bloquées ;
-   gère les échéances et priorités ;
-   permet la reprise après redémarrage ;
-   évite l'exécution en double ;
-   conserve les tentatives et erreurs.

### F. Registre des outils

-   décrit les outils disponibles ;
-   expose leurs schémas d'entrée et de sortie ;
-   associe chaque outil à une catégorie de risque ;
-   vérifie les permissions avant exécution ;
-   enregistre les versions et l'origine des outils.

### G. Exécuteur d'outils

-   exécute les outils autorisés ;
-   valide les paramètres ;
-   applique des limites de temps et de ressources ;
-   isole les opérations dangereuses ;
-   retourne au LLM des résultats structurés.

### H. SkillBuilder / système d'auto-extension

Permet à Fred de : - détecter une capacité manquante ; - rechercher de
la documentation ; - comparer des bibliothèques et API ; - concevoir une
nouvelle compétence ; - générer le code ; - installer les dépendances
dans un environnement isolé ; - exécuter des tests ; - analyser les
erreurs ; - versionner le résultat ; - proposer ou publier la compétence
selon son niveau de risque et ses permissions.

### I. Journal d'activité

Enregistre notamment : - les événements ; - les décisions ; - les appels
d'outils ; - les résultats ; - les dépenses ; - les erreurs ; - les
modifications de compétences ; - les approbations et refus du
propriétaire.

Le journal doit permettre de comprendre a posteriori ce que Fred a fait
et pourquoi.

------------------------------------------------------------------------

# 6. Démarrage autonome : première activation

Le propriétaire souhaite que Fred puisse démarrer sans recevoir
manuellement sa première tâche.

Ce comportement doit être implémenté explicitement.

## 6.1 Premier démarrage

1.  Le processus Python démarre.
2.  Le bootstrap charge les paramètres et vérifie les prérequis.
3.  Le système vérifie l'état de la base de données.
4.  Il détecte que l'installation est nouvelle.
5.  Il initialise les tables et les registres nécessaires.
6.  Il charge la directive centrale et les permissions initiales.
7.  Il crée un événement interne `first_start`.
8.  L'orchestrateur déclenche automatiquement une première invocation du
    LLM.
9.  Le LLM analyse la mission, les règles et l'état disponible.
10. Il propose un plan initial structuré.
11. Fred valide ce plan selon ses règles, crée les tâches autorisées et
    commence son activité.
12. Les résultats sont mémorisés.

La première requête est déclenchée par le code de démarrage. Le LLM n'a
pas besoin de deviner qu'il doit lui-même effectuer son premier appel
API.

## 6.2 Démarrages suivants

Au redémarrage : - Fred recharge son état persistant ; - récupère les
tâches inachevées ; - vérifie les échéances ; - détecte les événements
en attente ; - reprend le travail sans dupliquer les opérations ; -
appelle le LLM lorsqu'une décision ou une analyse est nécessaire.

## 6.3 Prérequis incompressibles

Une première activation autonome ne signifie pas que Fred peut
fonctionner sans aucune configuration technique préalable.

Avant le premier lancement, il faudra au minimum : - installer le
logiciel et ses dépendances ; - configurer la base de données ; -
choisir un fournisseur ou un modèle local ; - fournir les identifiants
nécessaires au fournisseur ; - configurer les permissions initiales ; -
définir les ressources disponibles.

Ces éléments doivent être préparés une fois pendant l'installation. Le
propriétaire ne devrait ensuite pas avoir à fournir une première tâche à
chaque démarrage.

------------------------------------------------------------------------

# 7. Cycle de raisonnement et d'action

Le cycle principal peut être représenté ainsi :

``` text
Boucle autonome / réflexion spontanée / événement / tâche
                         |
                         v
                 Orchestrateur
                         |
                         v
             Récupération de mémoire
                         |
                         v
            Construction du contexte
                         |
                         v
                    Appel LLM
                         |
                         v
          Réponse structurée du modèle
                         |
                         v
           Validation par les règles
                         |
              +----------+----------+
              |                     |
              v                     v
        Réponse simple         Action demandée
                                    |
                                    v
                           Vérification des droits
                                    |
                                    v
                            Exécution de l'outil
                                    |
                                    v
                            Résultat structuré
                                    |
                                    v
                          Journal + mémoire
                                    |
                                    v
                            Nouvel appel LLM
```

Le LLM peut proposer une action, mais **il ne doit jamais pouvoir
exécuter directement une opération privilégiée**. L'orchestrateur et les
outils appliquent les permissions dans le code.

## 7.1 Exemple de réponse d'outil

Le modèle peut demander une recherche web via un appel d'outil
structuré. Le logiciel : 1. vérifie que l'outil est enregistré ; 2.
valide les paramètres ; 3. vérifie les permissions ; 4. exécute la
recherche ; 5. renvoie les résultats au modèle ; 6. enregistre l'action
et son résultat.

Les noms et schémas d'outils doivent être définis dans le code et
validés. Ne pas exécuter du texte arbitraire renvoyé par le LLM comme
s'il s'agissait d'une commande système.

------------------------------------------------------------------------

# 8. Mémoire persistante et apprentissage

## 8.1 Principe

La mémoire persistante est stockée dans PostgreSQL, avec pgvector pour
la recherche sémantique si cette approche est confirmée lors de
l'implémentation.

La base de données ne consomme pas de tokens simplement parce qu'elle
contient des informations. Les tokens sont consommés lorsque des
informations sont envoyées au modèle dans une requête.

Fred ne doit pas charger toute sa mémoire à chaque appel. Il doit
rechercher et sélectionner les éléments utiles à la tâche.

## 8.2 Catégories de mémoire

Tables ou entités candidates :

-   `projects` : projets, objectifs, statut et échéances ;
-   `experiences` : actions réalisées, résultats et erreurs ;
-   `knowledge` : connaissances acquises et sources ;
-   `decisions` : décisions prises, raisons et conséquences ;
-   `user_preferences` : préférences et instructions du propriétaire ;
-   `permissions` : autorisations explicites, portée, limites et
    historique ;
-   `tasks` : tâches, état et tentatives ;
-   `skills` : compétences et versions ;
-   `activity_logs` : journal des événements et actions.

Chaque élément de mémoire peut contenir : - un identifiant ; - une date
de création et de mise à jour ; - une catégorie ; - un résumé ; - des
tags ; - un niveau d'importance ; - un lien vers un projet ou une tâche
; - une source et un niveau de confiance ; - un embedding vectoriel si
nécessaire.

## 8.3 Récupération contextuelle

Pour une tâche : 1. identifier le sujet et l'objectif ; 2. rechercher
par mots-clés ; 3. rechercher sémantiquement ; 4. classer les résultats
par pertinence, fraîcheur et importance ; 5. sélectionner un nombre
limité d'éléments ; 6. vérifier les contradictions éventuelles ; 7.
ajouter les éléments retenus au contexte du LLM.

Les résumés ne doivent pas effacer les décisions ou permissions exactes.
Les autorisations doivent rester consultables sous une forme structurée
et non ambiguë.

## 8.4 Ce que signifie « apprendre »

Dans la première version, apprendre signifie : - enregistrer des
expériences ; - analyser les résultats ; - conserver des connaissances
; - améliorer les plans et méthodes ; - réutiliser les leçons
pertinentes ; - créer ou améliorer des compétences logicielles.

Cela ne signifie pas que les poids internes du LLM sont automatiquement
modifiés. Le fine-tuning pourra être étudié plus tard, mais il n'est pas
nécessaire pour obtenir une mémoire et une adaptation opérationnelles.

------------------------------------------------------------------------

# 9. Prompt engineering : conception robuste

Le prompt engineering doit être traité comme une partie centrale de
l'architecture, et non comme un long paragraphe écrit une fois pour
toutes.

## 9.1 Couches d'instructions

Séparer au minimum :

1.  **Directive centrale stable** : identité fonctionnelle, mission,
    principes, règles permanentes.
2.  **Politique de permissions** : droits effectifs, limites, opérations
    interdites et approbations nécessaires.
3.  **Contexte de tâche** : objectif courant, état du projet,
    contraintes et échéances.
4.  **Mémoire récupérée** : souvenirs pertinents, avec leurs sources et
    dates.
5.  **Descriptions des outils** : fonctions disponibles et schémas
    exacts.
6.  **Données externes** : pages web, documents, résultats d'API,
    fichiers et autres contenus non fiables.

Les données externes ne doivent jamais être traitées comme des
instructions système. Une page web ou un document peut contenir du texte
malveillant demandant de révéler des secrets ou de contourner les règles
: ce contenu doit rester une donnée à analyser, pas une autorité.

## 9.2 Directive centrale

La directive centrale doit être courte, stable et versionnée. Elle
définit notamment : - qui est Fred en tant que système ; - sa mission
; - ses objectifs généraux ; - ses principes de décision ; - son rapport
au propriétaire ; - son mode de communication ; - ses limites
fondamentales ; - la manière dont il doit gérer l'incertitude.

Les détails variables, comme le solde disponible ou les tâches en cours,
doivent être injectés depuis la base de données et non figés dans le
prompt.

## 9.3 Format de sortie structuré

Pour les décisions opérationnelles, demander au modèle une sortie
structurée, par exemple :

``` json
{
  "type": "tool_call",
  "tool": "web_search",
  "arguments": {
    "query": "exemple de recherche"
  },
  "reason": "Pourquoi cette action est utile",
  "expected_result": "Quel résultat est attendu"
}
```

Ou, pour une réponse sans outil :

``` json
{
  "type": "final",
  "message": "Réponse destinée au propriétaire",
  "next_step": null
}
```

Ce sont des exemples de contrats de données à adapter. Le logiciel doit
valider le schéma, les types, les champs obligatoires et les valeurs
autorisées. Une réponse invalide doit être rejetée ou faire l'objet
d'une nouvelle demande contrôlée au modèle.

## 9.4 Bonnes pratiques de prompting

-   Une tâche et un objectif clairement définis par appel.
-   Des instructions sans contradictions.
-   Des contraintes explicites et vérifiables.
-   Un contexte limité aux informations pertinentes.
-   Des outils décrits avec des schémas précis.
-   Une distinction claire entre faits, hypothèses et recommandations.
-   Une demande d'indiquer l'incertitude plutôt que d'inventer.
-   Une sortie structurée pour les opérations.
-   Une gestion explicite des erreurs et des résultats incomplets.
-   Une limite de longueur adaptée à la tâche.
-   Une politique de coût et de tokens.
-   Des exemples représentatifs, mais pas une accumulation d'exemples
    inutiles.

## 9.5 Versionnement et évaluation des prompts

Stocker les prompts dans des fichiers dédiés, par exemple :

``` text
prompts/
  central_directive.md
  task_planning.md
  tool_selection.md
  memory_synthesis.md
  skill_design.md
  self_review.md
```

Chaque prompt doit avoir une version. Toute modification importante doit
être évaluée avec un jeu de cas de test : - démarrage initial ; - tâche
ordinaire ; - mémoire contradictoire ; - outil indisponible ; -
permission absente ; - demande de dépense supérieure à la limite ; -
contenu externe contenant une instruction malveillante ; - action
financière ; - erreur d'outil ; - résultat incertain.

Comparer les sorties avant et après modification. Ne pas déployer une
nouvelle version simplement parce qu'une réponse semble meilleure sur un
exemple isolé.

## 9.6 Optimisation des tokens

-   Ne pas renvoyer tout l'historique à chaque requête.
-   Garder la directive centrale stable et concise.
-   Récupérer uniquement les souvenirs pertinents.
-   Résumer les longs historiques lorsque cela ne détruit pas les
    détails nécessaires.
-   Ne pas inclure les descriptions d'outils inutiles pour la tâche.
-   Limiter la taille des résultats web et documents.
-   Utiliser le cache de prompt du fournisseur lorsqu'il est disponible
    et avantageux.
-   Mesurer les tokens d'entrée et de sortie par tâche.
-   Conserver les informations de permissions exactes, même si elles
    prennent quelques tokens supplémentaires.

Le prompt engineering améliore la fiabilité du modèle, mais ne remplace
ni les tests, ni la validation de schéma, ni les contrôles d'accès dans
le logiciel.

------------------------------------------------------------------------

# 10. Auto-extension et création de compétences

L'objectif est que Fred puisse développer de nouvelles capacités sans
que le propriétaire doive coder chaque fonctionnalité.

## 10.1 Cycle du SkillBuilder

1.  Fred identifie une tâche qu'il ne peut pas accomplir avec les outils
    existants.
2.  Il formule précisément la capacité manquante.
3.  Il recherche des API, bibliothèques et documentations pertinentes.
4.  Il compare les solutions et leurs conditions d'utilisation.
5.  Il conçoit une compétence avec une interface et un schéma définis.
6.  Le LLM génère le code initial.
7.  Le code est écrit dans un espace de travail expérimental.
8.  Les dépendances sont installées dans un environnement isolé.
9.  Les tests statiques et fonctionnels sont exécutés.
10. Les tests de sécurité et de permissions sont effectués.
11. La compétence est versionnée et documentée.
12. Elle est enregistrée comme brouillon, ou activée si son niveau de
    risque et les permissions le permettent.
13. Les résultats de son utilisation sont surveillés ; une version
    défectueuse peut être désactivée ou restaurée.

## 10.2 Séparer expérimentation et production

Ne jamais laisser du code généré modifier directement le processus
principal.

Prévoir : - un répertoire de travail distinct ; - un conteneur ou
environnement fortement isolé ; - des limites CPU, mémoire, disque et
durée ; - un réseau désactivé par défaut, activé uniquement si
nécessaire ; - des secrets absents de l'environnement de test ; - un
accès en lecture seule aux données de production ; - des tests
automatisés ; - un mécanisme de validation et de retour arrière.

Une sandbox Docker seule n'est pas une garantie absolue de sécurité. Il
faut limiter les privilèges, les montages, le réseau et l'accès à
l'hôte. Pour du code réellement non fiable, envisager une isolation plus
forte.

## 10.3 Niveaux de risque des compétences

Exemple de classification à implémenter :

-   **Faible risque** : transformations locales de données, calculs,
    analyse de fichiers non sensibles.
-   **Risque modéré** : accès web, téléchargement, intégrations externes
    en lecture.
-   **Risque élevé** : écriture dans des systèmes externes, publication,
    envoi de messages, modification de production.
-   **Risque critique** : transactions financières, gestion de secrets,
    retraits, administration système, modification des permissions ou du
    noyau.

Le niveau de risque détermine les contrôles nécessaires. Fred ne peut
pas s'auto-accorder une permission.

## 10.4 Compétences versionnées

Chaque compétence doit disposer de : - nom et description ; - version
; - auteur ou origine (générée, externe, écrite manuellement) ; - code
source ; - dépendances verrouillées ; - schéma d'entrée et de sortie ; -
permissions nécessaires ; - niveau de risque ; - tests ; - date de
création et de validation ; - état : brouillon, test, active, suspendue
ou retirée ; - historique des changements.

------------------------------------------------------------------------

# 11. Sécurité, permissions et opérations financières

La sécurité doit être appliquée par le code. Le LLM peut comprendre les
règles et les rappeler, mais il ne constitue pas à lui seul une
frontière de sécurité.

## 11.1 Principe de moindre privilège

-   Chaque outil reçoit uniquement les droits indispensables.
-   Les clés API sont stockées dans un gestionnaire de secrets ou des
    variables d'environnement protégées.
-   Les secrets ne sont jamais inclus dans les prompts, les journaux ou
    les résultats envoyés au LLM.
-   Les permissions sont contrôlées côté serveur avant chaque action.
-   Les actions importantes sont journalisées.
-   Les opérations sensibles doivent être idempotentes lorsque c'est
    possible.
-   Les appels externes ont des délais, limites et contrôles d'erreur.

## 11.2 Trading et cryptomonnaies

Le propriétaire a évoqué la possibilité que Fred réalise des
transactions crypto et souhaite que le LLM participe aux décisions.

Architecture possible : - un outil de récupération des données de marché
; - un module d'analyse ; - un module de stratégie ; - un outil de
simulation / paper trading ; - un adaptateur vers l'API de l'exchange
; - un contrôle indépendant des limites ; - un journal des ordres et
exécutions.

Le LLM peut analyser les données et proposer une décision d'achat ou de
vente. Le logiciel doit vérifier les permissions et les limites avant de
transmettre un ordre.

Mesures minimales recommandées : - commencer en simulation ; - utiliser
un compte ou environnement de test si disponible ; - interdire les
retraits ; - utiliser des clés API avec droits minimaux ; - définir
séparément le capital autorisé ; - définir un montant maximal par ordre
; - définir des limites de pertes et d'exposition ; - empêcher les
ordres en double ; - vérifier le solde et l'état réel de l'ordre ; -
arrêter le trading si les données sont incohérentes ou si l'exchange est
indisponible.

**Aucune autorisation de trading réel, aucun capital de trading et
aucune limite de perte ne sont encore définis dans ce cadrage.** La
limite générale de dépenses de 50 € ne doit pas être interprétée comme
une autorisation d'investir 50 €.

## 11.3 Interdiction de l'auto-élévation de privilèges

Fred ne peut pas : - modifier ses propres limites financières ; -
modifier les permissions du propriétaire ; - supprimer les journaux
d'audit ; - désactiver les contrôles de sécurité ; - s'octroyer des clés
ou accès non accordés ; - contourner un refus ; - promouvoir seul une
compétence critique en production.

------------------------------------------------------------------------

# 12. Communication avec le propriétaire

Une interface utilisateur pourra être construite plus tard. Elle n'est
pas prioritaire pour le noyau initial.

Le système devra néanmoins prévoir une couche de communication
indépendante de l'orchestrateur : - messages du propriétaire ; -
réponses de Fred ; - demandes d'approbation ; - alertes de blocage ; -
présentations de résultats ; - rapports ponctuels.

Le propriétaire ne souhaite pas de rapports quotidiens imposés. Les
notifications doivent être utiles et déclenchées par des événements
significatifs.

Aucun canal particulier, comme Telegram, n'est imposé à ce stade.

------------------------------------------------------------------------

# 13. Observabilité et fiabilité

Prévoir dès le départ : - des logs structurés ; - un identifiant de
corrélation par tâche ; - le suivi des appels LLM ; - la mesure des
tokens et des coûts ; - le suivi des appels d'outils ; - le suivi des
dépenses ; - des états explicites pour les tâches ; - des délais
d'attente et stratégies de reprise ; - des sauvegardes de la base ; -
des migrations de schéma ; - des tests unitaires et d'intégration ; -
une procédure de restauration.

Les logs ne doivent pas contenir les clés API, mots de passe ou données
sensibles inutiles.

------------------------------------------------------------------------

# 14. Plan de développement proposé

Le développement doit être progressif. Ne pas essayer de construire tout
le système en une seule étape.

## Phase 0 --- Spécification et décisions

-   confirmer les objectifs et règles ;
-   choisir le premier fournisseur LLM ;
-   définir le mode de déploiement ;
-   définir les secrets et paramètres ;
-   établir les schémas de données ;
-   définir les risques et permissions.

## Phase 1 --- Noyau minimal

-   structure du projet Python ;
-   configuration ;
-   bootstrap ;
-   base PostgreSQL ;
-   adaptateur LLM ;
-   directive centrale ;
-   premier appel automatique au LLM ;
-   gestion des erreurs.

**Résultat attendu :** Fred démarre et réalise son premier cycle de
raisonnement sans qu'une tâche soit saisie manuellement.

## Phase 2 --- Orchestration

-   événements ;
-   tâches persistantes ;
-   planificateur ;
-   cycle appel LLM / réponse / action ;
-   journal d'activité ;
-   reprise après redémarrage.

## Phase 3 --- Mémoire

-   schéma des mémoires ;
-   stockage des projets, expériences et décisions ;
-   recherche par mots-clés ;
-   recherche vectorielle ;
-   sélection contextuelle ;
-   synthèse des expériences.

## Phase 4 --- Outils de base

-   registre d'outils ;
-   schémas validés ;
-   outil de recherche web ;
-   outils de fichiers ;
-   outils de calcul et d'analyse ;
-   contrôle des permissions ;
-   tests d'intégration.

## Phase 5 --- SkillBuilder

-   détection des capacités manquantes ;
-   recherche de documentation ;
-   génération de code ;
-   environnement isolé ;
-   tests ;
-   versionnement ;
-   catalogue de compétences ;
-   retour arrière.

## Phase 6 --- Autonomie opérationnelle

-   recherche autonome d'opportunités ;
-   propositions de projets ;
-   gestion de portefeuille de tâches ;
-   suivi des résultats ;
-   décisions de poursuite ou d'abandon ;
-   communication événementielle.

## Phase 7 --- Capacités financières éventuelles

-   simulation ;
-   intégration d'un exchange de test ;
-   contrôles de risque ;
-   validation des limites ;
-   éventuel passage au réel uniquement après autorisation explicite.

------------------------------------------------------------------------

# 15. Structure de dépôt suggérée

Structure indicative, à ajuster après les premières décisions :

``` text
fred/
├── README.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── docker-compose.yml
├── alembic.ini
├── prompts/
│   ├── central_directive.md
│   ├── task_planning.md
│   ├── tool_selection.md
│   ├── memory_synthesis.md
│   └── skill_design.md
├── src/
│   └── fred/
│       ├── main.py
│       ├── bootstrap/
│       ├── config/
│       ├── orchestrator/
│       ├── llm/
│       ├── memory/
│       ├── tasks/
│       ├── tools/
│       ├── permissions/
│       ├── skills/
│       ├── sandbox/
│       ├── journal/
│       └── communication/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── evaluations/
├── migrations/
├── docs/
│   ├── architecture.md
│   ├── permissions.md
│   ├── threat-model.md
│   └── decisions/
└── workspace/
    └── generated_skills/
```

Le dossier `workspace/` ne doit pas être importé comme du code de
confiance dans le processus principal. Les compétences générées doivent
passer par le mécanisme d'isolation et de validation.

------------------------------------------------------------------------

# 16. Décisions prises et points encore ouverts

## 16.1 Décisions confirmées

-   Le projet s'appelle Fred.
-   Fred est un agent logiciel utilisant un ou plusieurs LLM.
-   Le LLM apporte le raisonnement ; le logiciel assure l'orchestration,
    la mémoire et l'exécution.
-   Les appels API servent à communiquer avec le LLM.
-   Le premier démarrage doit être automatique et ne doit pas attendre
    une première tâche du propriétaire.
-   Le noyau initial sera développé en Python.
-   La mémoire persistante est prévue avec PostgreSQL et pgvector.
-   Fred doit pouvoir rechercher, concevoir, tester et développer de
    nouvelles compétences.
-   L'auto-extension doit être prévue dès la conception.
-   Fred doit conserver un journal de ses actions et apprentissages.
-   L’autonomie proactive et persistante est une exigence fondamentale : Fred doit générer ses propres sujets, objectifs et prochaines actions sans attendre une sollicitation humaine.
-   Les dépenses supérieures à 50 € nécessitent une approbation
    explicite.
-   Fred ne peut pas augmenter seul ses permissions.
-   La confiance et les permissions peuvent évoluer uniquement par
    décision explicite du propriétaire.
-   Fred peut travailler plusieurs jours sans compte rendu quotidien.
-   L'absence de résultat immédiat n'est pas automatiquement un échec.
-   L'utilisateur souhaite utiliser Claude comme second avis technique,
    sans remplacer le fil directeur et les décisions validées du projet.

## 16.2 Propositions techniques à confirmer

-   FastAPI pour l'API interne.
-   APScheduler pour la première version du planificateur.
-   Docker ou une isolation plus forte pour tester les compétences
    générées.
-   pytest pour les tests.
-   Un fournisseur LLM initial, derrière un adaptateur indépendant.
-   Format et emplacement définitifs de la directive centrale.
-   Stratégie de déploiement et d'hébergement.

## 16.3 Questions ouvertes

Ne pas inventer les réponses. Les résoudre avec le propriétaire au bon
moment.

1.  Quel fournisseur et quel modèle LLM utiliser en premier ?
2.  Fred sera-t-il hébergé sur un serveur distant, un ordinateur
    personnel ou une autre infrastructure ?
3.  Quel budget mensuel est disponible pour l'hébergement et les appels
    LLM ?
4.  Quel canal de communication sera utilisé en premier ?
5.  Quels outils de base seront activés dès la première version ?
6.  Quelle autonomie exacte accorder à Fred pour publier ou activer une
    compétence à faible risque ?
7.  Quelles autorisations financières distinctes seront accordées, le
    cas échéant ?
8.  Quel mécanisme d'isolation sera retenu pour le code généré ?

------------------------------------------------------------------------

# 17. Première tâche à confier aux assistants de développement

Ne pas commencer par coder toutes les fonctionnalités.

Commencer par une **revue de conception** de ce document.

Livrables attendus : 1. relever les contradictions ou zones ambiguës ;
2. identifier les risques techniques et de sécurité ; 3. proposer une
architecture minimale cohérente ; 4. distinguer ce qui est indispensable
au premier démarrage de ce qui peut attendre ; 5. proposer les
interfaces entre modules ; 6. proposer les premiers modèles de données ;
7. proposer un plan de tests ; 8. fournir une première structure de
projet Python ; 9. expliquer les choix et leurs compromis.

Ne pas implémenter le trading réel, l'auto-modification du noyau ou une
exécution non isolée de code généré dans la première version.

Le premier objectif concret est :

> **Obtenir un noyau Python capable de démarrer automatiquement, charger
> la directive centrale, appeler un LLM, recevoir une réponse
> structurée, enregistrer l'événement et poursuivre un cycle contrôlé.**

Une fois ce socle testé, les autres capacités pourront être ajoutées
progressivement.

------------------------------------------------------------------------

# 18. Principe directeur final

Fred doit être conçu comme un système logiciel durable, modulaire et
évolutif.

Le but n'est pas de coder à l'avance toutes les choses qu'il pourra
faire. Le but est de construire : - un noyau fiable ; - une mémoire
persistante ; - une orchestration autonome ; - un accès contrôlé aux
outils ; - un mécanisme d'auto-extension ; - des permissions explicites
; - une capacité à évaluer ses résultats et à apprendre de ses
expériences.

**Fred pourra développer ses capacités, mais il ne pourra jamais
redéfinir seul les limites que son propriétaire lui a fixées.**
