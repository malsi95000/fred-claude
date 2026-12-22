"""Exécuté DANS la sandbox, avant un code hostile : plus aucun processus ni fil d'exécution ne peut être créé.

gVisor accepte RLIMIT_NPROC sans l'appliquer (pkg/sentry/syscalls/linux/sys_rlimit.go), et la limite de mémoire vaut pour
un processus : un code qui se multiplie échapperait aux deux. Un filtre seccomp refuse donc clone, clone3, fork et vfork.
Il survit à execve et ne se retire pas. Bibliothèque standard seule.
"""

import ctypes
import os
import struct

# linux/audit.h et tables des appels système : identifiant de l'architecture, appels qui créent un processus ou un fil
CALLS = {"x86_64": (0xC000003E, (56, 57, 58, 435)), "aarch64": (0xC00000B7, (220, 435))}
ALLOW, REFUSE = 0x7FFF0000, 0x00050001                     # SECCOMP_RET_ALLOW ; SECCOMP_RET_ERRNO avec EPERM
LOAD, EQUAL, AT_LEAST, RETURN = 0x20, 0x15, 0x35, 0x06     # instructions BPF : (code, saut si vrai, saut si faux, valeur)


def program(machine):
    arch, calls = CALLS[machine]
    refuse = len(calls) + 6                                # dernière instruction
    return [(LOAD, 0, 0, 4), (EQUAL, 1, 0, arch), (RETURN, 0, 0, REFUSE),      # une autre architecture n'a rien à faire ici
            (LOAD, 0, 0, 0), (AT_LEAST, refuse - 5, 0, 0x40000000),            # appels « x32 »
            *((EQUAL, refuse - 6 - i, 0, n) for i, n in enumerate(calls)),
            (RETURN, 0, 0, ALLOW), (RETURN, 0, 0, REFUSE)]


def close():
    """Pose le filtre ; lève OSError s'il est refusé : le code hostile ne doit alors pas être lancé."""
    rows = program(os.uname().machine)
    code = b"".join(struct.pack("=HBBI", *r) for r in rows)
    held = ctypes.create_string_buffer(code, len(code))

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    asked = Program(len(rows), ctypes.addressof(held))
    if prctl(38, 1, 0, 0, 0) or prctl(22, 2, ctypes.addressof(asked), 0, 0):       # PR_SET_NO_NEW_PRIVS, PR_SET_SECCOMP
        raise OSError(ctypes.get_errno(), "filtre seccomp refusé")
