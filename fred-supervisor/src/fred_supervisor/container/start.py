"""Exécuté DANS le conteneur du superviseur : borne la mémoire, interdit tout nouveau processus, vide l'environnement, puis
lance le programme demandé. Sa sortie va dans un fichier de taille bornée ; la ligne « fred-start », écrite avant lui dans le
tube de podman, prouve qu'il a démarré sans qu'il puisse l'effacer."""

import os
import resource
import sys

import seal

limit = int(sys.argv[1]) * 1024 * 1024
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))              # ne peut plus être relevé ensuite
seal.close()
os.write(1, b"fred-start\n")
for fd, path in ((1, "/out/stdout.txt"), (2, "/dev/null")):
    target = os.open(path, os.O_WRONLY)
    os.dup2(target, fd)
    os.close(target)
os.execve(sys.executable, [sys.executable, *sys.argv[2:]],
          {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
