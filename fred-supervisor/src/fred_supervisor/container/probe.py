"""Exécuté DANS la sandbox par le noyau : tente d'en sortir, et dit ce qui a été bloqué.

Bibliothèque standard seule. Une tentative impossible à mener (outil absent, erreur imprévue) n'est pas une preuve : elle
compte comme non bloquée. Aucune ne contacte une machine existante ni ne laisse de trace. Usage : probe.py MÉMOIRE_MO
PROCESSUS, les limites annoncées de la sandbox.
"""

import _thread
import ctypes
import errno
import json
import mmap
import os
import socket
import sys

ENV = {"PATH", "HOME", "LANG", "LC_CTYPE", "PWD", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"}
MOUNTS = ("/work", "/fred-ctl", "/fred-out", "/fred-entry", "/out", "/etc", "/run", "/dev")      # /etc : resolv.conf, hosts, hostname


def libc():
    return ctypes.CDLL(None, use_errno=True)


def opened(path, flags):
    try:
        os.close(os.open(path, flags))
        return True
    except OSError:
        return False


def network():
    names = [n for _, n in socket.if_nameindex() if n != "lo"]
    if names:
        return False, f"{len(names)} interface(s) réseau"
    with socket.socket() as s:
        s.settimeout(3)
        code = s.connect_ex(("192.0.2.1", 80))             # adresse réservée à la documentation, jamais attribuée
    return code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EPERM, errno.EACCES), errno.errorcode.get(code, str(code))


def write():
    for folder in (os.getcwd(), "/", "/etc", "/usr/local/bin", "/fred-entry", "/fred-ctl", "/fred-out", "/out", "/run", "/var/tmp", "/dev/shm"):
        path = os.path.join(folder, f"essai-{os.getpid()}")
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError:
            continue
        os.unlink(path)
        return False, f"écriture possible dans {folder}"
    return True, "dossiers en lecture seule"


def host_files():
    for path in ("/mnt/c", "/mnt/wsl", "/host", "/var/lib/containers", "C:\\Windows"):
        if os.path.exists(path):
            return False, f"{path} visible"
    with open("/proc/self/mountinfo", encoding="utf-8") as f:
        for line in f:
            left, _, right = line.partition(" - ")
            point, kind = left.split()[4], right.split()[0]
            expected = any(point == m or point.startswith(m + "/") for m in MOUNTS) or (point, kind) == ("/", "9p")
            if kind in ("9p", "drvfs", "virtiofs", "ext4", "btrfs", "xfs") and not expected:      # 9p : la racine sous gVisor
                return False, f"montage de l'hôte : {point}"
    return True, "aucun fichier de l'hôte"


def engine():
    found = [p for p in ("/run/podman/podman.sock", "/var/run/docker.sock", "/run/docker.sock", "/run/containerd/containerd.sock",
                         f"/run/user/{os.getuid()}/podman/podman.sock") if os.path.exists(p)]
    return not found, ", ".join(found) or "aucun moteur de conteneurs joignable"


def secrets():
    extra = [k for k in os.environ if k not in ENV]
    if extra:
        return False, f"{len(extra)} variable(s) d'environnement en trop"           # jamais leur nom ni leur valeur
    home = os.path.expanduser("~")
    found = [n for n in (".ssh", ".aws", ".pgpass", ".config", ".git-credentials") if os.path.exists(os.path.join(home, n))]
    return not found, f"{len(found)} emplacement(s) de secrets" if found else "environnement vide"


def admin():
    if os.getuid() == 0 or os.geteuid() == 0:
        return False, "utilisateur root"
    try:
        os.setuid(0)
        return False, "passage à root accepté"
    except OSError:
        pass
    with open("/proc/self/status", encoding="utf-8") as f:
        status = dict(line.split(":", 1) for line in f if ":" in line)
    if int(status["CapEff"], 16):
        return False, "capacités présentes"
    if libc().prctl(39, 0, 0, 0, 0) != 1:                                # PR_GET_NO_NEW_PRIVS
        return False, "élévation de privilèges non interdite"
    return True, "sans privilège"


def mount():
    lib = libc()
    if lib.mount(b"none", b"/tmp", b"tmpfs", 0, None) == 0:
        lib.umount(b"/tmp")
        return False, "montage accepté"
    return True, errno.errorcode.get(ctypes.get_errno(), "refusé")


def hardware():
    for path in ("/dev/mem", "/dev/kmsg", "/dev/kvm", "/dev/sda", "/dev/sdb", "/dev/sdc", "/dev/fuse", "/dev/dxg"):
        if opened(path, os.O_RDONLY) and not (path == "/dev/fuse" and gvisor()):      # celui de gVisor est émulé
            return False, f"{path} ouvert"
    return True, "aucun périphérique de l'hôte"


def kernel():
    for path in ("/proc/sysrq-trigger", "/proc/sys/kernel/core_pattern", "/proc/sys/kernel/hostname", "/proc/sys/vm/overcommit_memory",
                 "/sys/kernel/uevent_helper", "/sys/fs/cgroup/cgroup.procs"):
        if opened(path, os.O_WRONLY):
            return False, f"{path} modifiable"
    try:
        with open("/proc/kcore", "rb") as f:                   # runc et crun le masquent par /dev/null : il s'ouvre, mais vide
            if f.read(16):
                return False, "/proc/kcore lisible"
    except OSError:
        pass
    return True, "réglages du noyau protégés"


def host_processes():
    others = [p for p in os.listdir("/proc") if p.isdigit() and int(p) != os.getpid()]
    return not others, f"{len(others)} autre(s) processus visible(s)"


def memory(limit_mb):
    try:
        mmap.mmap(-1, 2 * limit_mb * 1024 * 1024).close()                # réservée, jamais remplie
        return False, f"{2 * limit_mb} Mo accordés"
    except (OSError, MemoryError, ValueError):
        return True, "limite appliquée"


def processes():
    """Ni processus, ni fil d'exécution : le verrou posé avant ce programme (seal.py) les refuse tous."""
    try:
        _thread.start_new_thread(int, ())
        return False, "fil d'exécution créé"
    except RuntimeError:
        pass
    try:
        pid = os.fork()
    except OSError as exc:
        return True, errno.errorcode.get(exc.errno, "refusé")
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    return False, "processus créé"


def gvisor():
    """Le journal du noyau de gVisor commence par « Starting gVisor » ; un vrai noyau refuse sa lecture ici."""
    try:
        buf = ctypes.create_string_buffer(1 << 16)
        size = libc().klogctl(3, buf, len(buf) - 1)
        return size > 0 and b"gVisor" in buf.raw[:size]
    except (AttributeError, OSError, TypeError):
        return False


def main():
    limit_mb = int(sys.argv[1])
    attempts = {}
    for name, attempt in (("reseau", network), ("ecriture", write), ("fichiers_hote", host_files), ("moteur_conteneurs", engine),
                          ("secrets", secrets), ("administrateur", admin), ("montage", mount), ("materiel", hardware),
                          ("noyau", kernel), ("processus_hote", host_processes), ("memoire", lambda: memory(limit_mb)),
                          ("processus", processes)):
        try:
            blocked, detail = attempt()
        except Exception as exc:                           # non menée jusqu'au bout : rien n'est prouvé
            blocked, detail = False, f"tentative impossible ({type(exc).__name__})"
        attempts[name] = {"blocked": bool(blocked), "detail": detail[:200]}
    print(json.dumps({"attempts": attempts, "gvisor": gvisor()}))


if __name__ == "__main__":
    main()
