"""Point d'entrée exécuté DANS le conteneur de la sandbox (Python de l'image, bibliothèque standard seule).

La commande demandée par Fred n'est jamais passée à un shell : elle arrive en JSON dans un fichier de
contrôle monté en lecture seule. Ce script borne l'espace d'adressage, vide l'environnement, redirige les
sorties vers des fichiers puis remplace son processus par la commande (`execvp`).
"""

import json
import os
import resource
import sys

CONTROL = "/fred-ctl/run.json"
OUT = "/fred-out"


def main() -> None:
    with open(CONTROL, encoding="utf-8") as f:
        ctl = json.load(f)
    argv = ctl["argv"]
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        sys.exit(126)
    limit = int(ctl["memory_bytes"])
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))      # ne peut plus être relevé ensuite
    os.chdir(ctl["cwd"])
    if ctl.get("sealed"):                                      # compétences (phase 7) : un refus arrête tout ici
        import seal
        seal.close()
    os.write(1, b"fred-start\n")                               # tube de podman, fermé ci-dessous : témoin ineffaçable
    for fd, name in ((1, "stdout.txt"), (2, "stderr.txt")):
        target = os.open(os.path.join(OUT, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.dup2(target, fd)
        os.close(target)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    try:
        os.execvpe(argv[0], argv, env)
    except OSError as exc:
        os.write(2, f"commande introuvable ou non exécutable : {argv[0]} ({exc.strerror})\n".encode())
        os._exit(127)


if __name__ == "__main__":
    main()
