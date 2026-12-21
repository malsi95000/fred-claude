# Reprendre Fred sur un autre ordinateur

Ce guide part d'un PC Windows 11 neuf et arrive à l'état exact du premier ordinateur : même code, même base
(objectifs, tâches, journal chaîné, registre du superviseur), mêmes versions enregistrées. Comptez une heure,
dont la moitié pour la sandbox (étape 2), qui est facultative pour démarrer.

## Ce que contient ce dépôt

| Chemin | Contenu |
|---|---|
| `fred/` | l'agent : noyau Python + PostgreSQL, outils, mémoire, apprentissage, interface web ; voir `fred/README.md` |
| `fred-supervisor/` | le superviseur `fred-admin` ; voir `fred-supervisor/README.md` |
| `docs/fred-par-claude.md` | **tout ce qui a été fait, comment et pourquoi** (à lire en premier), avec `docs/architecture.png` |
| `docs/specification/` | la spécification de référence `FRED_SPEC_TECHNIQUE_V2.5.md` (v2.5.1) et, dans `historique/`, les versions 1 à 2.4 |
| `docs/cadrage/` | README de cadrage v1.2, mémoire de discussion, complément économique et proposition d'auto-modification (ChatGPT), dossier d'architecture (PDF) |
| `docs/reponses-claude/` | les revues et réponses de Claude à chaque étape de la conception |
| `transfert/` | l'état à restaurer : sauvegarde de la base du 21 décembre 2026, dossier du superviseur (réglages, directive, ancres, suite de référence, versions), rapports de Fred, et `restaurer.py` |
| `memoire.md` | la mémoire de Claude sur le projet, pour reprendre une session Claude Code là où elle s'est arrêtée |
| `enregistrer.py`, `enregistrer.cmd` | l'outil d'enregistrement du premier ordinateur (voir étape 9) |

Aucune clé ni aucun mot de passe : le LLM est simulé et PostgreSQL est en authentification « trust » locale.

## 1. Installer les outils de base

- **Git pour Windows**.
- **Python 3.14** depuis python.org, installation pour l'utilisateur, avec « Add to PATH ». La version 3.14.10
  était utilisée. Attention : la commande `python3` ouvre le Microsoft Store ; utilisez `py -3.14` ou le
  `python.exe` du venv.
- **PostgreSQL 17** sans installeur ni droits administrateur : téléchargez l'archive « binaries » Windows x64
  (version 17.12 utilisée) sur https://www.enterprisedb.com/download-postgresql-binaries et décompressez-la
  pour obtenir exactement `%LOCALAPPDATA%\fred-postgres\pgsql\bin\postgres.exe`.

## 2. La sandbox (WSL + podman), facultative pour démarrer

Fred exécute du code dans un conteneur podman, sans droits root, dans une distribution WSL nommée `Fred-Lab`.
L'état d'origine : Debian 13 (trixie), utilisateur par défaut `fred` (uid 1000, sous-identifiants
`100000:65536`), podman 5.4.2, systemd activé, `loginctl enable-linger` **non** fait (podman se rabat sur
cgroupfs, avec un avertissement sans gravité). Ces commandes reconstituent cet état ; elles n'ont pas été
rejouées telles quelles, vérifiez chaque étape.

```powershell
wsl --install Debian --name Fred-Lab
```

Au premier lancement, créez l'utilisateur `fred` (mot de passe de votre choix). Puis, dans Fred-Lab :

```bash
printf '[boot]\nsystemd=true\n' | sudo tee /etc/wsl.conf
sudo apt update && sudo apt install -y podman uidmap
podman pull docker.io/library/python@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d
```

Puis `wsl --terminate Fred-Lab` dans PowerShell pour que systemd soit pris en compte. L'image doit être celle
de cette empreinte exacte : Fred lance ses conteneurs avec `--pull=never`.

**Sans sandbox** : mettez `runner = "disabled"` dans la section `[sandbox]` de `fred\config\fred.toml`, et
lancez les tests avec `-m "not real_sandbox"`. Fred fonctionne, mais sans exécution de code ni preuve
`check_passed`, et le superviseur ne peut pas revérifier les contrôles.

## 3. Récupérer le dépôt

```powershell
cd $HOME\Desktop
```

```powershell
git clone https://github.com/malsi95000/fred-claude.git
```

Le dépôt est privé : Git demandera de se connecter à GitHub la première fois. Tout se passe ensuite dans
`Desktop\fred-claude`, avec `fred\` et `fred-supervisor\` à l'intérieur (le superviseur trouve Fred dans
`..\fred`).

## 4. L'environnement Python

```powershell
cd $HOME\Desktop\fred-claude\fred
```

```powershell
py -3.14 -m venv .venv
```

```powershell
.\.venv\Scripts\python -m pip install -e .[dev]
```

Cela installe pydantic, psycopg et pytest, et rend Fred importable. Le superviseur n'a rien à installer : il
utilise ce même interpréteur (`fred-admin.cmd`).

## 5. La base de données

Toujours dans `fred-claude\fred` :

```powershell
.\.venv\Scripts\python -m fred db init
```

```powershell
.\.venv\Scripts\python -m fred db start
```

```powershell
.\.venv\Scripts\python -m fred init
```

`db init` crée le cluster (port 5433, « trust » sur localhost). Le serveur **ne démarre pas tout seul** :
après chaque redémarrage du PC, relancez `fred db start`. `fred init` crée les rôles `fred_admin` et
`fred_worker` et une base `fred` neuve.

## 6. Retrouver l'état du premier ordinateur

Deux possibilités.

**A. Reprendre l'état exact (recommandé)**, depuis `fred-claude` :

```powershell
cd $HOME\Desktop\fred-claude
```

```powershell
.\fred\.venv\Scripts\python.exe transfert\restaurer.py
```

Le script copie `transfert\fred-supervisor` vers `%LOCALAPPDATA%\fred-supervisor` (en corrigeant les chemins
de `supervisor.toml` pour ce PC), copie `transfert\fred-var` vers `fred\var`, puis remplace la base `fred`
neuve par la sauvegarde. Si le dossier du superviseur existe déjà, il n'y touche pas. Essai sans risque :
`--base fred_essai` restaure dans une autre base.

**B. Repartir à neuf** (base vide, nouveau registre) :

```powershell
cd $HOME\Desktop\fred-claude\fred-supervisor
```

```powershell
.\fred-admin.cmd init
```

```powershell
.\fred-admin.cmd reference
```

## 7. Vérifier

Depuis `fred-claude\fred` :

```powershell
.\.venv\Scripts\python -m fred health
```

```powershell
.\.venv\Scripts\python -m fred journal --verify
```

Depuis `fred-claude\fred-supervisor` :

```powershell
.\fred-admin.cmd registry verify
```

```powershell
.\fred-admin.cmd status
```

Attendu après la voie A : santé conforme, chaîne et ancres conformes, registre intègre, versions base
`a74697450512`, active `36b4e1cbcaa7`, last_healthy `a74697450512`, 6 objectifs et 3 tâches.

Les tests (quelques minutes chacun, jamais deux en même temps, PostgreSQL démarré) :

```powershell
cd $HOME\Desktop\fred-claude\fred; .\.venv\Scripts\python -m pytest
```

```powershell
cd $HOME\Desktop\fred-claude\fred-supervisor; ..\fred\.venv\Scripts\python -m pytest
```

Attendu : 162 tests côté Fred, 72 côté superviseur. Si presque tout est « s » (ignoré), PostgreSQL est
arrêté : `fred db start`.

## 8. Reprendre avec Claude

Ouvrez Claude Code dans `Desktop\fred-claude` et commencez par :

> Lis `memoire.md`, `REPRENDRE.md` et `docs/fred-par-claude.md`, puis recrée ta mémoire du projet à partir de
> `memoire.md`.

La mémoire de Claude est rangée par dossier de projet sur chaque ordinateur : elle ne suit pas toute seule.
`memoire.md` en est la copie au moment du dernier enregistrement.

Règles de travail à rappeler si besoin (elles sont aussi dans `memoire.md`) : tout en français ; finir
soi-même les étapes évidentes et réversibles ; demander avant les téléchargements, installations, réglages
système, commits et envois ; LLM toujours simulé tant que D6 n'est pas tranchée.

## 9. Enregistrer son travail ensuite

Sur le nouvel ordinateur, le dépôt est un dépôt Git ordinaire :

```powershell
git add -A
```

```powershell
git commit -m "Ce qui a changé"
```

```powershell
git push
```

`enregistrer.cmd` ne sert que sur le premier ordinateur, où le code vit dans `Bureau\fred` et
`Bureau\fred-supervisor`, à côté du dépôt et non dedans. Il y regénère aussi `memoire.md`.

## Points d'attention

- **Fins de ligne** : `transfert/` est stocké octet pour octet (`.gitattributes`), car les versions du
  superviseur sont vérifiées par empreinte. Ne le modifiez pas à la main.
- **Ancres du registre** : `transfert\fred-supervisor\registry-anchors.jsonl` contient les ancres n°5 et
  n°7. Elles prouvent que le registre restauré n'a pas été réécrit.
- **Ports** : PostgreSQL 5433, interface web 8770, passerelle du superviseur 8790.
- **Ce qui n'est pas dans le dépôt** : le projet séparé « fred-chatgpt », l'environnement `.venv`, les caches,
  et le cluster PostgreSQL lui-même (remplacé par la sauvegarde).
- **Isolement** : comme sur le premier PC, Fred tourne sous votre compte et PostgreSQL est en « trust ». Le
  déploiement automatique reste donc verrouillé (voir `docs/fred-par-claude.md`, « Limites actuelles »).
