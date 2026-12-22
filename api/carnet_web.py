"""Actions du carnet réservées à la session du site, sans dépendance au client Discord."""
import secrets
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from cogs.reviews.constants import (
    LIST_DESC_MAX, LIST_TITLE_MAX, MAX_FAVORITES, MAX_LIST_ITEMS, MAX_SHARED_LISTS,
)
from cogs.reviews.formatting import season_media, tv_season_list
from cogs.reviews.storage import media_fields
from core import Carnet
from . import modeles
from .auth import Acces, acces
from .modeles import TypeOeuvre

router = APIRouter(tags=["carnet"])


def session(porteur: Annotated[Acces, Depends(acces)]) -> int:
    if not porteur.web or porteur.user_id is None:
        raise HTTPException(403, "Connecte-toi sur le site pour modifier ton carnet.")
    return porteur.user_id


def carnet(request: Request) -> Carnet:
    return request.app.state.carnet


Auteur = Annotated[int, Depends(session)]
Base = Annotated[Carnet, Depends(carnet)]


async def oeuvre(c: Carnet, media_id: int):
    row = await c.media_row(media_id)
    if row is None:
        raise HTTPException(404, "Œuvre inconnue.")
    return row


async def avancer_quetes(c: Carnet, uid: int, genre: str, media) -> None:
    from .vie_web import Quetes  # vie_web dépend de ce module
    await Quetes(c).avancer(uid, genre, media)


@router.get("/moi/carnet/{media_id}")
async def etat(c: Base, uid: Auteur, media_id: int):
    note = await c.review_row(uid, media_id)
    return dict(signet=await c.is_on_watchlist(uid, media_id),
                favori=media_id in await c.favorite_ids(uid),
                note=note["rating"] if note else None)


@router.delete("/moi/notes/{media_id}", status_code=204)
async def supprimer_note(c: Base, uid: Auteur, media_id: int) -> None:
    await c.delete_review(uid, media_id)


@router.put("/moi/signets/{media_id}", status_code=204)
async def signer(c: Base, uid: Auteur, media_id: int) -> None:
    media = await oeuvre(c, media_id)
    if not await c.is_on_watchlist(uid, media_id):
        await c.add_watchlist(uid, media_id)
        await avancer_quetes(c, uid, "bookmark", media)


@router.delete("/moi/signets/{media_id}", status_code=204)
async def retirer_signet(c: Base, uid: Auteur, media_id: int) -> None:
    await c.remove_watchlist(uid, media_id)


@router.put("/moi/favoris/{media_id}", status_code=204)
async def ajouter_favori(c: Base, uid: Auteur, media_id: int) -> None:
    await oeuvre(c, media_id)
    await c.db.execute(
        """WITH RECURSIVE places(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM places WHERE n<?)
           INSERT OR IGNORE INTO favorites(user_id, slot, media_id)
           SELECT ?, n, ? FROM places
           WHERE n NOT IN (SELECT slot FROM favorites WHERE user_id=?)
           ORDER BY n LIMIT 1""", MAX_FAVORITES, uid, media_id, uid)
    if media_id not in await c.favorite_ids(uid):
        raise HTTPException(409, f"Ta galerie contient déjà {MAX_FAVORITES} favoris.")


@router.delete("/moi/favoris/{media_id}", status_code=204)
async def retirer_favori(c: Base, uid: Auteur, media_id: int) -> None:
    await c.db.execute("DELETE FROM favorites WHERE user_id=? AND media_id=?", uid, media_id)


class ParametresListe(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    titre: str = Field(min_length=1, max_length=LIST_TITLE_MAX)
    description: str = Field(default="", max_length=LIST_DESC_MAX)
    edition: Literal["owner", "members", "public"] = "owner"
    types: list[TypeOeuvre] = Field(default_factory=list, max_length=6)
    editeurs: list[int] = Field(default_factory=list, max_length=25)


async def verifier_serveur(c: Carnet, uid: int, serveur: int):
    if not await c.is_member(serveur, uid):
        raise HTTPException(403, "Serveur inaccessible.")


async def liste(c: Carnet, uid: int, serveur: int, numero: int, *, proprietaire=False):
    await verifier_serveur(c, uid, serveur)
    row = await c.list_row(serveur, numero)
    if row is None:
        raise HTTPException(404, "Liste introuvable.")
    if row["owner_id"] == uid:
        return row
    if not proprietaire:
        if row["edit_mode"] == "public":
            return row
        if row["edit_mode"] == "members" and uid in await c.list_editor_ids(numero):
            return row
    raise HTTPException(403, "Tu ne peux pas modifier cette liste.")


@router.post("/serveurs/{serveur}/listes")
async def creer_liste(c: Base, uid: Auteur, serveur: int, parametres: ParametresListe):
    await verifier_serveur(c, uid, serveur)
    return await enregistrer_liste(c, uid, serveur, parametres)


@router.put("/serveurs/{serveur}/listes/{numero}")
async def modifier_liste(c: Base, uid: Auteur, serveur: int, numero: int, parametres: ParametresListe):
    await liste(c, uid, serveur, numero, proprietaire=True)
    return await enregistrer_liste(c, uid, serveur, parametres, numero)


async def enregistrer_liste(c: Carnet, uid: int, serveur: int, parametres: ParametresListe, numero: int | None = None):
    membres = set(parametres.editeurs) if parametres.edition == "members" else set()
    if membres and not membres.issubset(await c.guild_member_ids(serveur)):
        raise HTTPException(422, "Choisis des membres de ce serveur.")
    valeurs = (parametres.titre, parametres.description, parametres.edition,
               ",".join(dict.fromkeys(parametres.types)))
    async with c.db.transaction():
        if numero is None:
            if await c.count_owned_lists(serveur, uid) >= MAX_SHARED_LISTS:
                raise HTTPException(409, "Nombre maximal de listes atteint.")
            numero = await c.db.execute(
                """INSERT INTO shared_lists(guild_id,owner_id,title,description,edit_mode,allowed_types,created_at)
                   VALUES (?,?,?,?,?,?,?)""", serveur, uid, *valeurs, int(time.time()), commit=False)
        else:
            await c.db.execute(
                "UPDATE shared_lists SET title=?,description=?,edit_mode=?,allowed_types=? WHERE id=?",
                *valeurs, numero, commit=False)
            await c.db.execute("DELETE FROM shared_list_editors WHERE list_id=?", numero, commit=False)
        await c.db.executemany("INSERT INTO shared_list_editors(list_id,user_id) VALUES (?,?)",
                               [(numero, membre) for membre in membres], commit=False)
    return {"id": numero}


@router.delete("/serveurs/{serveur}/listes/{numero}", status_code=204)
async def supprimer_liste(c: Base, uid: Auteur, serveur: int, numero: int) -> None:
    await liste(c, uid, serveur, numero, proprietaire=True)
    await c.delete_list(numero)


@router.put("/serveurs/{serveur}/listes/{numero}/oeuvres/{media_id}", status_code=204)
async def ajouter(c: Base, uid: Auteur, serveur: int, numero: int, media_id: int) -> None:
    row = await liste(c, uid, serveur, numero)
    media = await oeuvre(c, media_id)
    if row["allowed_types"] and media["media_type"] not in row["allowed_types"].split(","):
        raise HTTPException(422, "Ce type d’œuvre est exclu de la liste.")
    deja = await c.list_has_item(numero, media_id)
    await c.db.execute(
        """INSERT OR IGNORE INTO shared_list_items(list_id,media_id,added_by,added_at)
           SELECT ?,?,?,? WHERE (SELECT COUNT(*) FROM shared_list_items WHERE list_id=?) < ?""",
        numero, media_id, uid, int(time.time()), numero, MAX_LIST_ITEMS)
    if not await c.list_has_item(numero, media_id):
        raise HTTPException(409, "Liste complète.")
    if not deja:
        await avancer_quetes(c, uid, "list_add", media)


@router.delete("/serveurs/{serveur}/listes/{numero}/oeuvres/{media_id}", status_code=204)
async def retirer(c: Base, uid: Auteur, serveur: int, numero: int, media_id: int) -> None:
    await liste(c, uid, serveur, numero)
    await c.remove_list_item(numero, media_id)


@router.get("/recherche")
async def rechercher(request: Request, uid: Auteur, q: str, type: TypeOeuvre | None = None):
    if not 2 <= len(q.strip()) <= 200:
        raise HTTPException(422, "Saisis entre 2 et 200 caractères.")
    cache = request.app.state.resultats
    hits = await request.app.state.catalog.search(q.strip(), type or "all")
    maintenant = time.monotonic()
    for cle, (expiration, _, _) in list(cache.items()):
        if expiration < maintenant:
            del cache[cle]
    resultats = []
    for hit in hits[:20]:
        while len(cache) >= 500:
            del cache[next(iter(cache))]
        cle = secrets.token_urlsafe(16)
        cache[cle] = (maintenant + 600, uid, hit)
        resultats.append(dict(cle=cle, titre=hit.title, type=hit.media_type,
                              annee=hit.year, source=hit.source, auteur=hit.subtitle))
    return resultats


@router.post("/recherche/{cle}")
async def selection(request: Request, uid: Auteur, c: Base, cle: str, saison: int | None = None):
    entree = request.app.state.resultats.get(cle)
    if not entree or entree[0] < time.monotonic() or entree[1] != uid:
        raise HTTPException(404, "Recherche expirée. Relance la recherche.")
    hit = await request.app.state.catalog.enrich(entree[2])
    if saison is not None:
        if hit.media_type != "tv" or saison not in [s["n"] for s in tv_season_list(hit)]:
            raise HTTPException(422, "Saison inconnue.")
        hit = season_media(hit, saison)
    media_id = await c.upsert_media(**media_fields(hit))
    return modeles.oeuvre(await c.media_row(media_id))


# Les teintes d'IOCAST. Tant qu'un membre n'a rien choisi, sa clé publique lui en donne une.
TEINTES = ("#59ceff", "#ffbc24", "#ff78be", "#4af3ac", "#b49aff", "#ff975c", "#ceff19", "#ff717e")


async def styles_profils(c: Carnet, uids) -> dict[int, modeles.StyleProfil]:
    """Le profil de chacun de ces membres, avec sa couleur par défaut s'il n'a rien réglé."""
    uids = list(set(uids))
    styles = {uid: modeles.StyleProfil(couleur=TEINTES[int(modeles.cle_profil(uid), 16) % len(TEINTES)]) for uid in uids}
    if not uids or not await c.db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='profile_styles'"):
        return styles
    rows = await c.db.fetchall(
        f"SELECT user_id, style FROM profile_styles WHERE user_id IN ({','.join('?' * len(uids))})", *uids)
    return styles | {r["user_id"]: modeles.StyleProfil.model_validate_json(r["style"]) for r in rows}


async def style_profil(c: Carnet, uid: int) -> modeles.StyleProfil:
    return (await styles_profils(c, [uid]))[uid]


async def progression(c: Carnet, uid: int):
    from cogs.reviews.progress import STAR_SKINS, level_progress, skin_is_unlocked
    from core.progression import title_for_level
    level, into, need, xp = level_progress(await c.xp(uid))
    owned = {r["skin"] for r in await c.db.fetchall("SELECT skin FROM unlocked_skins WHERE user_id=?", uid)}
    prefs = await c.db.fetchone("SELECT star_skin FROM preferences WHERE user_id=?", uid)
    return dict(niveau=level, titre=title_for_level(level), xp=xp, actuel=into, palier=need,
                motif=prefs["star_skin"] if prefs else "classique",
                motifs=[dict(id=s.id, nom=s.name, description=s.description,
                             disponible=skin_is_unlocked(s, level, owned)) for s in STAR_SKINS])


@router.get("/moi/progression")
async def mes_motifs(uid: Auteur, c: Base):
    return await progression(c, uid)


@router.put("/moi/motif/{motif}")
async def choisir_motif(uid: Auteur, c: Base, motif: str):
    info = await progression(c, uid)
    if not any(s["id"] == motif and s["disponible"] for s in info["motifs"]):
        raise HTTPException(403, "Motif non débloqué.")
    await c.db.execute("""INSERT INTO preferences(user_id,star_skin) VALUES (?,?)
        ON CONFLICT(user_id) DO UPDATE SET star_skin=excluded.star_skin""", uid, motif)
    return {"motif": motif}


@router.put("/moi/profil")
async def personnaliser(uid: Auteur, c: Base, style: modeles.StyleProfil) -> modeles.StyleProfil:
    for lid in style.listes:
        if not 0 < lid < 2**53 or not await c.db.fetchone(
            "SELECT 1 FROM shared_lists WHERE id=? AND owner_id=?", lid, uid
        ):
            raise HTTPException(403, "Liste non disponible.")
    if style.banniere and not await c.db.fetchone(
        "SELECT 1 FROM reviews WHERE media_id=? LIMIT 1", style.banniere
    ):
        raise HTTPException(422, "Choisis une œuvre du catalogue public.")
    await c.db.execute("""CREATE TABLE IF NOT EXISTS profile_styles (
        user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
        style TEXT NOT NULL)""")
    await c.db.execute("""INSERT INTO profile_styles(user_id,style) VALUES (?,?)
        ON CONFLICT(user_id) DO UPDATE SET style=excluded.style""", uid, style.model_dump_json())
    return style
