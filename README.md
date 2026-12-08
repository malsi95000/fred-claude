# fred-claude

Implémentation de Fred par Claude, d'après `FRED_SPEC_TECHNIQUE_V2.5.md` (version 2.5.1), phases 1 à 4.

| Dossier | Contenu |
|---|---|
| `fred/` | L'agent : noyau Python + PostgreSQL, outils, mémoire, apprentissage, interface web du propriétaire. Voir `fred/README.md`. |
| `fred-supervisor/` | Le superviseur `fred-admin`, hors de la zone de Fred : contrôle du processus, registre, versions, sauvegardes, évaluation et déploiement des modifications, performance, passerelles. Voir `fred-supervisor/README.md`. |

Le LLM est simulé : aucun appel payant, prix fictifs. Aucune clé ni donnée de Fred n'est dans ce dépôt
(`.venv`, `var/` et les caches sont exclus).

## Comment ce dépôt est tenu

Sur l'ordinateur du propriétaire, le code vit dans `Bureau\fred` et `Bureau\fred-supervisor` : les chemins,
l'environnement Python et les réglages du superviseur en dépendent. Le dossier `Bureau\fred-claude` ne
contient que l'historique Git, ce fichier et le script d'enregistrement : il ne recopie pas le code.

Pour enregistrer l'état actuel des deux dossiers :

```powershell
.\enregistrer.cmd "Ce qui a changé" --local
```

Le dépôt est local : aucun dépôt distant n'est configuré. Si vous en ajoutez un (`git remote add origin …`),
la même commande sans `--local` y envoie aussi le commit.

## Repartir d'une copie du dépôt

Après un `git clone` de ce dépôt, gardez `fred` et `fred-supervisor` côte à côte (le superviseur trouve
Fred dans `..\fred`), puis suivez « Démarrage rapide » dans `fred/README.md` : création du venv,
installation, PostgreSQL local, `fred init`.
