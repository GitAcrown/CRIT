"""Ce que l'API renvoie, et la conversion depuis les lignes de la base.

Les identifiants Discord (membres, serveurs) sont des chaînes : ils dépassent la précision
des nombres en JavaScript. Les dates sont des horodatages Unix en secondes, sauf `vu_le`
(AAAA-MM-JJ, la date choisie par le membre).
"""

from __future__ import annotations

import json
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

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


class Membre(BaseModel):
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


class Profil(BaseModel):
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
    oeuvres: list[ElementListe]


class Moi(BaseModel):
    type: Literal["service", "membre"]
    membre: Membre | None
    serveurs: list[str]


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
    return Membre(id=str(user_id), nom=row["name"] if row else None, avatar=row["avatar_url"] if row else None)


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
