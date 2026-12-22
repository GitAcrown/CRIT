"""Ce que l'API renvoie, et la conversion depuis les lignes de la base.

Les identifiants Discord (membres, serveurs) sont des chaînes : ils dépassent la précision
des nombres en JavaScript. Les dates sont des horodatages Unix en secondes, sauf `vu_le`
(AAAA-MM-JJ, la date choisie par le membre).
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core import COMMENT_MAX
from core.acces import LECTURE, Permission

from core.progression import level_for_xp, title_for_level

T = TypeVar("T")

TypeOeuvre = Literal["movie", "tv", "game", "album", "track", "book"]


class Oeuvre(BaseModel):
    id: int
    source: str = Field(description="Catalogue d'origine : tmdb, steam, spotify, openlibrary, googlebooks…")
    source_id: str
    type: TypeOeuvre
    titre: str
    sous_titre: str = Field(description="Réalisateur, auteur, artiste ou studio selon le type")
    annee: int | None
    affiche: str | None
    lien: str | None
    resume: str
    genres: list[str]
    details: dict[str, Any] = Field(description="Données propres au catalogue (durée, distribution, saisons…)")


def cle_profil(uid: int) -> str:
    import hashlib
    return hashlib.sha256(f"crit-profile:{uid}".encode()).hexdigest()[:20]


class Membre(BaseModel):
    profil: str = ""
    id: str
    nom: str | None = Field(description="Nom Discord, s'il est connu")
    avatar: str | None


class Note(BaseModel):
    oeuvre: Oeuvre
    note: int = Field(ge=0, le=10)
    commentaire: str
    spoiler: bool
    vu_le: str | None = Field(description="AAAA-MM-JJ ; absent si non précisé ou en cours")
    en_cours: bool
    creee_le: int
    modifiee_le: int


class AvisPublic(BaseModel):
    motif: str = 'classique'
    couleur: str = Field(description="Couleur du membre : choisie dans son profil, sinon attribuée")
    profil: str
    pseudo: str | None
    note: int
    commentaire: str
    spoiler: bool
    modifiee_le: int


class Critique(BaseModel):
    membre: Membre
    note: int
    commentaire: str
    spoiler: bool
    vu_le: str | None
    en_cours: bool
    modifiee_le: int


class Signet(BaseModel):
    oeuvre: Oeuvre
    ajoute_le: int


class StyleProfil(BaseModel):
    listes: list[int] = Field(default_factory=list, max_length=24)
    alias: str = Field("", max_length=32)
    bio: str = Field("", max_length=300)
    signature: str = Field("", max_length=80)
    couleur: str = Field("#f2efe6", pattern=r"^#[a-fA-F0-9]{6}$")
    symbole: str = Field("", max_length=6)
    banniere: int | None = Field(None, gt=0, le=2**53-1)
    forme: Literal["cercle", "carre", "losange"] = "carre"
    typo: Literal["pixel", "grotesque", "mono"] = "pixel"
    stats: bool = True
    favoris: bool = True


class Profil(BaseModel):
    style: StyleProfil = Field(default_factory=StyleProfil)
    membre: Membre
    xp: int
    niveau: int
    titre: str
    notes: int
    commentaires: int
    signets: int
    favoris: list[Oeuvre]


class EntreeCatalogue(BaseModel):
    oeuvre: Oeuvre
    moyenne: float
    nombre: int
    derniere_note: int


class FicheServeur(BaseModel):
    oeuvre: Oeuvre
    moyenne: float | None
    nombre: int
    critiques: list[Critique]


class ListeResume(BaseModel):
    id: int
    titre: str
    description: str
    proprietaire: Membre
    edition: Literal["owner", "members", "public"]
    types: list[TypeOeuvre] = Field(description="Types acceptés ; vide : tous")
    creee_le: int
    nombre: int


class ElementListe(BaseModel):
    oeuvre: Oeuvre
    ajoute_par: Membre
    ajoute_le: int


class Liste(ListeResume):
    editeurs: list[str] = Field(default_factory=list)
    oeuvres: list[ElementListe]


class Identite(BaseModel):
    fournisseur: str = Field(description="Moyen de connexion : discord (d'autres viendront)")
    identifiant: str
    liee_le: int


class Moi(BaseModel):
    type: Literal["service", "membre"]
    permissions: list[Permission]
    membre: Membre | None
    serveurs: list[str]
    noms_serveurs: dict[str, str] = Field(default_factory=dict)
    identites: list[Identite] = Field(description="Moyens de connexion rattachés au compte")


class Jeton(BaseModel):
    id: int
    permissions: list[Permission]
    nom: str
    cree_le: int
    utilise_le: int | None = Field(description="À 5 minutes près")
    actuel: bool = Field(description="Le jeton qui fait cette requête")


class DemandeDiffusion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["movie", "tv"]
    id: str = Field(pattern=r"^[0-9]{1,10}$", description="Identifiant TMDB de ce qui passe, ex. 603")
    titre: str = Field("", max_length=200, description="Le titre tel que l'application l'affiche")


class Diffusion(BaseModel):
    etat: Literal["aucune", "film", "fin"]
    en_attente: bool = Field(description="Le bot n'a pas encore fini de la traiter (il réessaie 10 min sans Go Live)")
    resultat: str | None = Field(None, description="lie · pas_en_live · introuvable · termine")
    titre: str | None = None
    serveur: str | None = None
    salon: str | None = None


class SaisieNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: int = Field(strict=True, ge=0, le=10)
    commentaire: str | None = Field(
        None, max_length=COMMENT_MAX,
        description=f"Absent : inchangé. Vide : effacé. {COMMENT_MAX} caractères au plus, comme sur Discord",
    )
    spoiler: bool | None = Field(None, strict=True, description="Le commentaire dévoile l'intrigue. Absent : inchangé")
    vu_le: str | None = Field(
        None, description="AAAA-MM-JJ (pas dans le futur), ou « en_cours » hors films et morceaux. Absent : inchangé",
    )
    annoncer: bool = Field(
        False, strict=True,
        description="Annonce la note sur Discord, comme une note donnée depuis le bot (si elle change)",
    )

    @field_validator("vu_le")
    @classmethod
    def _date(cls, valeur: str | None) -> str | None:
        if valeur in (None, "", "en_cours"):
            return valeur
        try:
            jour = date.fromisoformat(valeur)
        except ValueError:
            raise ValueError("date attendue au format AAAA-MM-JJ, ou « en_cours »") from None
        if len(valeur) != 10 or jour > date.today() + timedelta(days=1):  # un jour de marge : fuseaux
            raise ValueError("date invalide ou dans le futur")
        return valeur


class DemandeOeuvreTmdb(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["movie", "tv"]
    id: str = Field(pattern=r"^[0-9]{1,10}$", description="Identifiant TMDB, ex. 603")


class DemandeAppairage(BaseModel):
    permissions: tuple[Permission, ...] = Field(default=LECTURE, max_length=len(LECTURE) + 1)
    client: str = Field(min_length=1, max_length=60, description="Nom de l'application, ex. « Iocast · PC salon »")
    membre: str | None = Field(
        None,
        pattern=r"^\d{1,20}$",
        description="Identifiant Discord du membre : il reçoit alors la demande en message privé",
    )


class Appairage(BaseModel):
    permissions: list[Permission]
    code_appareil: str = Field(description="Secret de l'application : à garder pour retirer le jeton")
    code: str = Field(description="Code court à afficher et à approuver, ex. K7F-2QX")
    expire_le: int
    intervalle: int = Field(description="Secondes à attendre entre deux interrogations")
    message_prive: bool = Field(description="Le membre a été prévenu par message privé")
    instructions: str


class RetraitJeton(BaseModel):
    code_appareil: str = Field(min_length=10, max_length=100)


class EtatAppairage(BaseModel):
    etat: Literal["en_attente", "accepte"]
    jeton: str | None = Field(None, description="Présent une seule fois, quand l'état passe à « accepte »")
    membre: Membre | None = None


class Sante(BaseModel):
    ok: bool
    schema_base: int


class Page(BaseModel, Generic[T]):
    total: int
    elements: list[T]


# ---------------------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------------------

def oeuvre(row: Any, media_id: int | None = None) -> Oeuvre:
    try:
        details = json.loads(row["extra_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        details = {}
    return Oeuvre(
        id=int(media_id if media_id is not None else row["media_id"]),
        source=row["source"],
        source_id=str(row["source_id"]),
        type=row["media_type"],
        titre=row["title"],
        sous_titre=row["subtitle"] or "",
        annee=row["year"],
        affiche=row["poster_url"] or None,
        lien=row["url"] or None,
        resume=row["overview"] or "",
        genres=[g for g in (row["genres"] or "").split("|") if g],
        details=details if isinstance(details, dict) else {},
    )


def membre(user_id: int, users: dict[int, Any]) -> Membre:
    row = users.get(int(user_id))
    return Membre(profil=cle_profil(user_id), id=str(user_id), nom=row["name"] if row else None, avatar=row["avatar_url"] if row else None)


def _vu(row: Any) -> tuple[str | None, bool]:
    brut = str(row["experienced_at"] or "")
    if brut == "ongoing":
        return None, True
    return (brut or None), False


def note(row: Any) -> Note:
    vu_le, en_cours = _vu(row)
    return Note(
        oeuvre=oeuvre(row),
        note=int(row["rating"]),
        commentaire=row["comment"] or "",
        spoiler=bool(row["spoiler"]),
        vu_le=vu_le,
        en_cours=en_cours,
        creee_le=int(row["created_at"]),
        modifiee_le=int(row["updated_at"]),
    )


def critique(row: Any, users: dict[int, Any]) -> Critique:
    vu_le, en_cours = _vu(row)
    return Critique(
        membre=membre(int(row["user_id"]), users),
        note=int(row["rating"]),
        commentaire=row["comment"] or "",
        spoiler=bool(row["spoiler"]),
        vu_le=vu_le,
        en_cours=en_cours,
        modifiee_le=int(row["updated_at"]),
    )


def liste_resume(row: Any, users: dict[int, Any]) -> ListeResume:
    return ListeResume(
        id=int(row["id"]),
        titre=row["title"] or "Sans titre",
        description=row["description"] or "",
        proprietaire=membre(int(row["owner_id"]), users),
        edition=row["edit_mode"],
        types=[t for t in str(row["allowed_types"] or "").split(",") if t],
        creee_le=int(row["created_at"]),
        nombre=int(row["item_count"] or 0),
    )


def profil(user_id: int, users: dict[int, Any], xp: int, compteurs: Any, favoris: list[Oeuvre]) -> Profil:
    niveau = level_for_xp(xp)
    return Profil(
        membre=membre(user_id, users),
        xp=xp,
        niveau=niveau,
        titre=title_for_level(niveau),
        notes=int(compteurs["reviews"]),
        commentaires=int(compteurs["comments"]),
        signets=int(compteurs["bookmarks"]),
        favoris=favoris,
    )
