"""
=====================================================================
  PYDANTIC (v2) : LES BASES + EXEMPLES D'UTILISATION
=====================================================================

Pydantic est une bibliothèque Python de VALIDATION DE DONNÉES basée sur
les annotations de type (type hints).

    - Tu décris la forme de tes données avec une classe.
    - Pydantic vérifie, convertit (« coerce ») et documente ces données.
    - En cas de données invalides, il lève une ValidationError claire.

Installation :
    pip install pydantic
    pip install "pydantic[email]"      # pour EmailStr
    pip install pydantic-settings      # pour BaseSettings (config / .env)

Lancer ce fichier :
    python pydantic_bases.py
"""

from datetime import date, datetime
from enum import Enum
from typing import Annotated, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    computed_field,
    field_validator,
    model_validator,
    TypeAdapter,
)


def titre(texte: str) -> None:
    print("\n" + "=" * 60)
    print(texte)
    print("=" * 60)


# ---------------------------------------------------------------------
# 1. LE MODÈLE DE BASE : BaseModel
# ---------------------------------------------------------------------
# On hérite de BaseModel et on déclare les champs avec leurs types.
# Un champ sans valeur par défaut est OBLIGATOIRE.

class Utilisateur(BaseModel):
    id: int
    nom: str
    actif: bool = True               # valeur par défaut -> optionnel
    email: Optional[str] = None      # peut valoir None


def exemple_1_base():
    titre("1. BaseModel de base")

    u = Utilisateur(id=1, nom="Alice")
    print(u)                 # id=1 nom='Alice' actif=True email=None
    print(u.nom)             # accès aux attributs comme un objet normal

    # Conversion automatique (mode « lax ») : "42" -> 42, "yes" -> True
    u2 = Utilisateur(id="42", nom="Bob", actif="yes")
    print(u2.id, type(u2.id), u2.actif)


# ---------------------------------------------------------------------
# 2. LES ERREURS DE VALIDATION
# ---------------------------------------------------------------------

def exemple_2_erreurs():
    titre("2. ValidationError")

    try:
        Utilisateur(id="pas_un_nombre")   # id invalide + nom manquant
    except ValidationError as e:
        print("Nombre d'erreurs :", e.error_count())
        print(e)                          # message lisible
        for err in e.errors():            # liste de dicts exploitable
            print(" ->", err["loc"], err["type"], err["msg"])


# ---------------------------------------------------------------------
# 3. Field : CONTRAINTES, VALEURS PAR DÉFAUT, ALIAS, DESCRIPTION
# ---------------------------------------------------------------------

class Produit(BaseModel):
    nom: str = Field(min_length=2, max_length=50)
    prix: float = Field(gt=0, description="Prix en euros, strictement positif")
    stock: int = Field(default=0, ge=0)
    code: str = Field(pattern=r"^[A-Z]{3}-\d{3}$")             # regex
    tags: list[str] = Field(default_factory=list)               # liste vide par défaut
    ref_externe: str = Field(default="", alias="refExterne")    # nom côté JSON


def exemple_3_field():
    titre("3. Field et contraintes")

    p = Produit(nom="Clavier", prix=49.9, code="ABC-123", refExterne="X1")
    print(p)

    try:
        Produit(nom="A", prix=-5, code="abc", stock=-1)
    except ValidationError as e:
        for err in e.errors():
            print(" ->", err["loc"], ":", err["msg"])


# ---------------------------------------------------------------------
# 4. TYPES UTILES : Enum, Literal, Union, date, listes, dicts
# ---------------------------------------------------------------------

class Role(str, Enum):
    ADMIN = "admin"
    USER = "user"


class Compte(BaseModel):
    role: Role
    statut: Literal["ouvert", "ferme"]
    identifiant: Union[int, str]
    cree_le: datetime
    naissance: date
    scores: dict[str, int] = {}
    amis: list[int] = []


def exemple_4_types():
    titre("4. Types courants")

    c = Compte(
        role="admin",                       # str -> Role.ADMIN
        statut="ouvert",
        identifiant="abc",
        cree_le="2026-11-22T10:30:00",      # str ISO -> datetime
        naissance="1990-05-17",             # str ISO -> date
        scores={"maths": "18"},             # "18" -> 18
        amis=["1", 2, 3],
    )
    print(c)
    print(c.role is Role.ADMIN, type(c.cree_le))


# ---------------------------------------------------------------------
# 5. MODÈLES IMBRIQUÉS
# ---------------------------------------------------------------------

class Adresse(BaseModel):
    rue: str
    ville: str
    code_postal: str


class Client(BaseModel):
    nom: str
    adresse: Adresse                    # un modèle dans un modèle
    autres_adresses: list[Adresse] = []


def exemple_5_imbrication():
    titre("5. Modèles imbriqués")

    data = {
        "nom": "Fred",
        "adresse": {"rue": "1 rue de Paris", "ville": "Lyon", "code_postal": "69000"},
        "autres_adresses": [
            {"rue": "2 av. Foch", "ville": "Nice", "code_postal": "06000"},
        ],
    }
    client = Client(**data)             # ou Client.model_validate(data)
    print(client.adresse.ville)
    print(client.autres_adresses[0])


# ---------------------------------------------------------------------
# 6. SÉRIALISATION : dict / JSON  (et l'inverse)
# ---------------------------------------------------------------------

def exemple_6_serialisation():
    titre("6. Sérialisation")

    u = Utilisateur(id=1, nom="Alice", email="alice@example.com")

    print(u.model_dump())                          # -> dict
    print(u.model_dump(exclude={"email"}))         # exclure des champs
    print(u.model_dump(include={"id", "nom"}))     # n'inclure que certains
    print(u.model_dump(exclude_none=True))         # ignorer les None
    print(u.model_dump_json(indent=2))             # -> str JSON

    # Inverse : depuis un dict ou une chaîne JSON
    u2 = Utilisateur.model_validate({"id": 2, "nom": "Bob"})
    u3 = Utilisateur.model_validate_json('{"id": 3, "nom": "Carol"}')
    print(u2, "|", u3)

    # Alias : sortir avec les noms d'alias
    p = Produit(nom="Souris", prix=19.9, code="SOU-001", refExterne="R9")
    print(p.model_dump(by_alias=True))


# ---------------------------------------------------------------------
# 7. VALIDATEURS PERSONNALISÉS
# ---------------------------------------------------------------------
# @field_validator  -> valide / transforme UN champ
# @model_validator  -> valide plusieurs champs ensemble

class Inscription(BaseModel):
    pseudo: str
    mot_de_passe: str
    confirmation: str
    age: int

    @field_validator("pseudo")
    @classmethod
    def pseudo_propre(cls, v: str) -> str:
        v = v.strip()
        if " " in v:
            raise ValueError("le pseudo ne doit pas contenir d'espace")
        return v.lower()                       # on peut transformer la valeur

    @field_validator("age")
    @classmethod
    def age_majeur(cls, v: int) -> int:
        if v < 18:
            raise ValueError("il faut être majeur")
        return v

    @model_validator(mode="after")
    def mots_de_passe_identiques(self):
        if self.mot_de_passe != self.confirmation:
            raise ValueError("les mots de passe ne correspondent pas")
        return self


def exemple_7_validateurs():
    titre("7. Validateurs personnalisés")

    ok = Inscription(pseudo="  FredDu69 ", mot_de_passe="abc", confirmation="abc", age=30)
    print(ok.pseudo)                           # 'freddu69'

    try:
        Inscription(pseudo="fred dupont", mot_de_passe="a", confirmation="b", age=15)
    except ValidationError as e:
        for err in e.errors():
            print(" ->", err["loc"], ":", err["msg"])

    try:
        Inscription(pseudo="fred", mot_de_passe="a", confirmation="b", age=20)
    except ValidationError as e:
        print(" ->", e.errors()[0]["msg"])


# ---------------------------------------------------------------------
# 8. CHAMPS CALCULÉS : @computed_field
# ---------------------------------------------------------------------

class Rectangle(BaseModel):
    largeur: float
    hauteur: float

    @computed_field
    @property
    def aire(self) -> float:
        return self.largeur * self.hauteur


def exemple_8_computed():
    titre("8. computed_field")

    r = Rectangle(largeur=3, hauteur=4)
    print(r.aire)            # 12.0
    print(r.model_dump())    # l'aire apparaît dans la sérialisation


# ---------------------------------------------------------------------
# 9. CONFIGURATION DU MODÈLE : ConfigDict
# ---------------------------------------------------------------------

class Strict(BaseModel):
    model_config = ConfigDict(
        strict=True,              # pas de conversion "42" -> 42
        extra="forbid",           # interdit les champs inconnus ("ignore" par défaut)
        frozen=True,              # objet immuable (et hashable)
        str_strip_whitespace=True,
    )
    x: int
    nom: str


class AvecAlias(BaseModel):
    model_config = ConfigDict(populate_by_name=True)  # accepte nom OU alias
    prenom: str = Field(alias="firstName")


def exemple_9_config():
    titre("9. ConfigDict")

    s = Strict(x=1, nom="  test  ")
    print(s)                                  # nom='test'

    for donnees in ({"x": "1", "nom": "a"}, {"x": 1, "nom": "a", "inconnu": 0}):
        try:
            Strict(**donnees)
        except ValidationError as e:
            print(" ->", e.errors()[0]["type"], ":", e.errors()[0]["msg"])

    try:
        s.x = 99                              # frozen -> interdit
    except ValidationError as e:
        print(" ->", e.errors()[0]["type"])

    print(AvecAlias(firstName="Jean"), AvecAlias(prenom="Paul"))


# ---------------------------------------------------------------------
# 10. COPIE ET MODIFICATION
# ---------------------------------------------------------------------

def exemple_10_copie():
    titre("10. model_copy")

    u = Utilisateur(id=1, nom="Alice")
    u_modif = u.model_copy(update={"nom": "Alicia", "actif": False})
    print(u)
    print(u_modif)


# ---------------------------------------------------------------------
# 11. UNIONS DISCRIMINÉES (choisir le bon modèle selon un champ)
# ---------------------------------------------------------------------

class Chat(BaseModel):
    type: Literal["chat"]
    miaule: bool


class Chien(BaseModel):
    type: Literal["chien"]
    aboie: bool


class Maison(BaseModel):
    animal: Annotated[Union[Chat, Chien], Field(discriminator="type")]


def exemple_11_discriminated():
    titre("11. Unions discriminées")

    m1 = Maison(animal={"type": "chat", "miaule": True})
    m2 = Maison(animal={"type": "chien", "aboie": False})
    print(type(m1.animal).__name__, type(m2.animal).__name__)


# ---------------------------------------------------------------------
# 12. TypeAdapter : valider des types SANS créer de modèle
# ---------------------------------------------------------------------

def exemple_12_type_adapter():
    titre("12. TypeAdapter")

    liste_int = TypeAdapter(list[int])
    print(liste_int.validate_python(["1", 2, "3"]))      # [1, 2, 3]

    liste_users = TypeAdapter(list[Utilisateur])
    users = liste_users.validate_json('[{"id": 1, "nom": "A"}, {"id": 2, "nom": "B"}]')
    print(users)


# ---------------------------------------------------------------------
# 13. JSON SCHEMA (documentation automatique, utilisé par FastAPI)
# ---------------------------------------------------------------------

def exemple_13_schema():
    titre("13. JSON Schema")

    import json
    print(json.dumps(Produit.model_json_schema(), indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------
# 14. CAS RÉEL : valider la réponse d'une API
# ---------------------------------------------------------------------

class Commande(BaseModel):
    numero: int
    client: str
    montant: float = Field(ge=0)
    date_commande: date
    articles: list[str]


def exemple_14_cas_reel():
    titre("14. Cas réel : données JSON d'une API")

    reponse_api = """
    [
        {"numero": 1, "client": "Fred", "montant": "99.90",
         "date_commande": "2026-11-01", "articles": ["livre", "stylo"]},
        {"numero": "deux", "client": "Max", "montant": -3,
         "date_commande": "hier", "articles": []}
    ]
    """
    import json
    for brut in json.loads(reponse_api):
        try:
            cmd = Commande.model_validate(brut)
            print("OK     :", cmd)
        except ValidationError as e:
            champs = [".".join(map(str, err["loc"])) for err in e.errors()]
            print("REJETÉ :", champs)


# ---------------------------------------------------------------------
# 15. BONUS : configuration depuis variables d'environnement / .env
# ---------------------------------------------------------------------
# Nécessite : pip install pydantic-settings
#
#   from pydantic_settings import BaseSettings, SettingsConfigDict
#
#   class Settings(BaseSettings):
#       model_config = SettingsConfigDict(env_file=".env", env_prefix="APP_")
#       debug: bool = False
#       database_url: str
#       port: int = 8000
#
#   settings = Settings()   # lit APP_DEBUG, APP_DATABASE_URL, APP_PORT
#
# ---------------------------------------------------------------------
# AIDE-MÉMOIRE
# ---------------------------------------------------------------------
#   Modele(**data) / Modele.model_validate(dict)  -> créer + valider
#   Modele.model_validate_json(str)               -> depuis JSON
#   obj.model_dump() / obj.model_dump_json()      -> vers dict / JSON
#   obj.model_copy(update={...})                  -> copie modifiée
#   Modele.model_json_schema()                    -> JSON Schema
#   Field(gt, ge, lt, le, min_length, max_length, pattern, alias, default, default_factory)
#   @field_validator("champ") / @model_validator(mode="after")
#   @computed_field + @property
#   model_config = ConfigDict(strict, extra, frozen, populate_by_name, ...)
#   TypeAdapter(type).validate_python(...)        -> valider un type quelconque
# ---------------------------------------------------------------------


if __name__ == "__main__":
    exemple_1_base()
    exemple_2_erreurs()
    exemple_3_field()
    exemple_4_types()
    exemple_5_imbrication()
    exemple_6_serialisation()
    exemple_7_validateurs()
    exemple_8_computed()
    exemple_9_config()
    exemple_10_copie()
    exemple_11_discriminated()
    exemple_12_type_adapter()
    exemple_13_schema()
    exemple_14_cas_reel()
