"""Exécuté DANS la sandbox : applique `run` de skill.py à chaque entrée, une réponse JSON par ligne.

Bibliothèque standard seule. Ce que la compétence affiche part sur la sortie d'erreur ; ce qu'elle rend est relu et
vérifié hors de la sandbox, comme une donnée quelconque.
"""

import json
import os
import sys
import types


def load():
    """Compile le texte que le contrôle statique a lu : un import suivrait la ligne « coding », donc un autre texte."""
    with open("skill.py", encoding="utf-8", newline="") as f:
        source = f.read()
    module = types.ModuleType("skill")
    sys.modules["skill"] = module
    exec(compile(source, "skill.py", "exec"), module.__dict__)
    return module.run


def main() -> None:
    out = os.fdopen(os.dup(1), "w", encoding="ascii", newline="\n")
    os.dup2(2, 1)
    with open("inputs.json", encoding="utf-8") as f:
        inputs = json.load(f)
    out.write("fred-skill\n")
    out.flush()
    failure, run = None, None
    try:
        run = load()
    except BaseException as exc:                       # un module qui s'arrête à l'import ne rend rien
        failure = f"chargement : {type(exc).__name__}: {exc}"
    for value in inputs:
        try:
            line = json.dumps({"error": failure} if failure else {"ok": run(value)}, allow_nan=False)
        except BaseException as exc:
            line = json.dumps({"error": f"{type(exc).__name__}: {exc}"[:500]})
        out.write(line + "\n")
        out.flush()


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    main()
