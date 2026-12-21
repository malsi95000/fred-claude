# fred-claude

Implémentation de Fred par Claude, d'après `FRED_SPEC_TECHNIQUE_V2.5.md` (version 2.5.1), phases 1 à 4.

**Pour reprendre sur un autre ordinateur : [REPRENDRE.md](REPRENDRE.md).**
**Pour comprendre tout ce qui a été fait, comment et pourquoi : [docs/fred-par-claude.md](docs/fred-par-claude.md).**

| Chemin | Contenu |
|---|---|
| `fred/` | L'agent : noyau Python + PostgreSQL, outils, mémoire, apprentissage, interface web du propriétaire. Voir `fred/README.md`. |
| `fred-supervisor/` | Le superviseur `fred-admin`, hors de la zone de Fred : contrôle du processus, registre, versions, sauvegardes, évaluation et déploiement des modifications, performance, passerelles. Voir `fred-supervisor/README.md`. |
| `docs/` | Le document complet de Claude, la spécification (version de référence et historique), le cadrage et les réponses de Claude pendant la conception. |
| `transfert/` | L'état à restaurer sur un autre ordinateur (sauvegarde de la base, dossier du superviseur) et `restaurer.py`. |
| `memoire.md` | La mémoire de Claude sur le projet. |

Le LLM est simulé : aucun appel payant, prix fictifs. Aucune clé ni aucun mot de passe n'est dans ce dépôt
(`.venv` et les caches sont exclus).

## Comment ce dépôt est tenu sur le premier ordinateur

Le code y vit dans `Bureau\fred` et `Bureau\fred-supervisor` : les chemins, l'environnement Python et les
réglages du superviseur en dépendent. Le dossier `Bureau\fred-claude` ne contient que l'historique Git, les
documents, `transfert/` et le script d'enregistrement : il ne recopie pas le code.

```powershell
.\enregistrer.cmd "Ce qui a changé"
```

Le script regénère `memoire.md`, construit le commit à partir des deux dossiers, puis l'envoie sur GitHub
(`--local` pour ne pas envoyer). `docs/` et `transfert/` sont des copies : à remettre à jour à la main si la
spécification change ou pour une sauvegarde plus récente.

Sur un autre ordinateur, après `git clone`, le dépôt est un dépôt Git ordinaire (voir `REPRENDRE.md`).
