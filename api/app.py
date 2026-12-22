"""API web de CRIT (FastAPI). Les écritures de notes sont réservées à leur auteur.

Le site sert le catalogue et les critiques publics. Documentation
interactive : /api/docs. Toutes les routes /api/v1 demandent un jeton
(`Authorization: Bearer crit_…`), sauf le catalogue public, /api/v1/sante et l'appairage (qui sert à en obtenir un).
"""

from __future__ import annotations

import hashlib
import os
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal

import aiohttp
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from cogs.reviews.constants import PARIS_TZ
from cogs.reviews.providers import MediaCatalog, TMDBClient
from core import Carnet, Database
from core import acces as acces_
from utils import fuzzy

from . import modeles as m
from . import carnet_web, discord_web, vie_web
from .auth import Acces, acces

TYPES = ("movie", "tv", "game", "album", "track", "book")


@asynccontextmanager
async def _vie(app: FastAPI) -> AsyncIterator[None]:
    db = await Database.ouvrir()
    app.state.db = db
    app.state.carnet = Carnet(db)
    # TMDB : pour ajouter au carnet une œuvre que personne n'a encore notée (Iocast).
    http = aiohttp.ClientSession(headers={"User-Agent": "CRIT-API/1.0"})
    app.state.catalog = MediaCatalog(
        http, tmdb_key=os.getenv("TMDB_API_KEY", ""), spotify_id=os.getenv("SPOTIFY_CLIENT_ID", ""),
        spotify_secret=os.getenv("SPOTIFY_CLIENT_SECRET", ""), google_books_key=os.getenv("GOOGLE_BOOKS_API_KEY", ""),
    )
    app.state.tmdb = app.state.catalog.tmdb
    app.state.resultats = {}
    try:
        yield
    finally:
        await http.close()
        await db.close()


app = FastAPI(
    title="CRIT",
    version="1",
    summary="Le carnet de critiques de CRIT : notes, signets, listes et catalogues des serveurs.",
    lifespan=_vie,
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)
v1 = APIRouter(prefix="/api/v1")


def carnet(request: Request) -> Carnet:
    return request.app.state.carnet


Porteur = Annotated[Acces, Depends(acces)]
LeCarnet = Annotated[Carnet, Depends(carnet)]
Limite = Annotated[int, Query(ge=1, le=200, description="Nombre d'éléments par page")]
Decalage = Annotated[int, Query(ge=0, description="Éléments à sauter")]


async def _membre_visible(porteur: Acces, c: Carnet, user_id: int) -> None:
    if not await porteur.peut_voir_membre(c, user_id):
        raise HTTPException(403, "Ce membre ne partage aucun serveur avec vous.")


async def _serveur_visible(porteur: Acces, c: Carnet, guild_id: int) -> None:
    if not await porteur.peut_voir_serveur(c, guild_id):
        raise HTTPException(403, "Vous n'êtes pas membre de ce serveur.")


def _type(valeur: str | None) -> str:
    if valeur in (None, "", "all"):
        return "all"
    if valeur not in TYPES:
        raise HTTPException(422, f"Type inconnu : {valeur}. Types : {', '.join(TYPES)}.")
    return valeur


# ---------------------------------------------------------------------------------------
# Général
# ---------------------------------------------------------------------------------------

@v1.get("/sante", tags=["général"])
async def sante(request: Request) -> m.Sante:
    """Le service répond et la base est lisible. Sans jeton."""
    return m.Sante(ok=True, schema_base=await request.app.state.db.version())


@v1.get("/moi", tags=["compte"])
async def moi(porteur: Porteur, c: LeCarnet) -> m.Moi:
    """Qui porte ce jeton, les serveurs qu'il peut voir et ses moyens de connexion."""
    porteur.exiger("profile:read")
    permissions = acces_.permissions_effectives(porteur.permissions)
    if porteur.service:
        return m.Moi(type="service", membre=None, serveurs=[], identites=[], permissions=permissions)
    user_id = porteur.user_id
    assert user_id is not None
    users = await c.users([user_id])
    return m.Moi(
        type="membre",
        permissions=permissions,
        membre=m.membre(user_id, users),
        serveurs=[str(g) for g in await c.guild_ids_of(user_id)],
        noms_serveurs=await c.guild_names_of(user_id),
        identites=[
            m.Identite(fournisseur=r["provider"], identifiant=r["subject"], liee_le=int(r["created_at"]))
            for r in await acces_.identites_de(c.db, user_id)
        ],
    )


@v1.get("/moi/jetons", tags=["compte"])
async def mes_jetons(porteur: Porteur, c: LeCarnet) -> list[m.Jeton]:
    """Les applications qui ont accès au compte (un jeton chacune)."""
    if porteur.service:
        raise HTTPException(400, "Une clé de service n'a pas de compte.")
    return [
        m.Jeton(
            id=int(r["id"]),
            permissions=acces_.permissions_effectives(r["permissions"]),
            nom=r["label"],
            cree_le=int(r["created_at"]),
            utilise_le=r["last_used_at"],
            actuel=int(r["id"]) == porteur.jeton_id,
        )
        for r in await acces_.jetons_de(c.db, porteur.user_id)  # type: ignore[arg-type]
        if porteur.web or porteur.permissions is None or int(r["id"]) == porteur.jeton_id
    ]


@v1.delete("/moi/jetons/{jeton_id}", tags=["compte"], status_code=204)
async def revoquer_mon_jeton(porteur: Porteur, c: LeCarnet, jeton_id: int) -> None:
    """Coupe l'accès d'une application (le jeton courant compris : c'est une déconnexion)."""
    if not porteur.web and porteur.permissions is not None and jeton_id != porteur.jeton_id:
        raise HTTPException(404, "Aucun jeton accessible avec ce numéro.")
    if porteur.service or not await acces_.revoquer_jeton(c.db, jeton_id, user_id=porteur.user_id):
        raise HTTPException(404, "Aucun jeton actif de ce compte avec ce numéro.")


# ---------------------------------------------------------------------------------------
# Appairage d'une application (sans jeton : c'est ainsi qu'on en obtient un)
# ---------------------------------------------------------------------------------------

_demandes_par_ip: dict[str, list[float]] = {}
DEMANDES_PAR_IP = 5  # par tranche de 10 minutes


def _ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


@v1.post("/appairage", tags=["appairage"], status_code=201)
async def demander_appairage(request: Request, c: LeCarnet, demande: m.DemandeAppairage) -> m.Appairage:
    """Une application demande l'accès à un compte. Elle affiche `code`, que le membre approuve
    (sur Discord : `/appairer CODE`), puis interroge `POST /appairage/jeton` toutes les `intervalle`
    secondes avec `code_appareil`. Avec `membre`, la demande lui arrive aussi en message privé."""
    maintenant = time.time()
    recentes = [t for t in _demandes_par_ip.get(_ip(request), []) if maintenant - t < 600]
    if len(recentes) >= DEMANDES_PAR_IP:
        raise HTTPException(429, "Trop de demandes d'accès depuis cette adresse : réessayez dans quelques minutes.")
    _demandes_par_ip[_ip(request)] = [*recentes, maintenant]
    try:
        nouvelle = await acces_.demander_acces(
            c.db, demande.client, membre=int(demande.membre) if demande.membre else None,
            permissions=demande.permissions,
        )
    except acces_.DemandeRefusee as refus:
        statut, texte = {
            "trop_de_demandes": (429, "Trop de demandes en attente : réessayez dans quelques minutes."),
            "trop_tot": (429, "Une demande vient déjà d'être envoyée à ce membre : attendez une minute."),
            "membre_inconnu": (404, "Ce membre n'a pas de compte CRIT."),
        }.get(str(refus), (422, "Demande invalide."))
        raise HTTPException(statut, texte) from None
    return m.Appairage(
        permissions=list(dict.fromkeys(demande.permissions)),
        code_appareil=nouvelle.secret,
        code=nouvelle.code,
        expire_le=nouvelle.expire_le,
        intervalle=acces_.INTERVALLE_INTERROGATION,
        message_prive=demande.membre is not None,
        instructions=f"Sur Discord, tapez /appairer {nouvelle.code} (ou acceptez le message privé de CRIT).",
    )


@v1.post("/appairage/jeton", tags=["appairage"])
async def retirer_jeton(c: LeCarnet, retrait: m.RetraitJeton) -> m.EtatAppairage:
    """Réponse à une demande d'accès : en attente, ou acceptée avec le jeton (remis une seule fois).
    Refusée : 403 ; expirée : 410 ; inconnue ou déjà remise : 404."""
    etat, row, jeton = await acces_.retirer_jeton(c.db, retrait.code_appareil)
    if etat == "pending":
        return m.EtatAppairage(etat="en_attente")
    if etat == "delivered" and row is not None and jeton:
        user_id = int(row["user_id"])
        return m.EtatAppairage(etat="accepte", jeton=jeton, membre=m.membre(user_id, await c.users([user_id])))
    if etat == "denied":
        raise HTTPException(403, "Le membre a refusé l'accès.")
    if etat == "expired":
        raise HTTPException(410, "La demande a expiré : recommencez.")
    raise HTTPException(404, "Demande inconnue ou jeton déjà remis.")


# ---------------------------------------------------------------------------------------
# Notation
# ---------------------------------------------------------------------------------------

@v1.put("/moi/notes/{media_id}", tags=["compte"], status_code=204)
async def noter_oeuvre(porteur: Porteur, c: LeCarnet, media_id: int, saisie: m.SaisieNote) -> None:
    """Crée ou modifie sa note sur une œuvre. Le commentaire, la date et le spoiler absents de la
    saisie gardent leur valeur ; envoyés, ils la remplacent (un commentaire vide l'efface)."""
    porteur.exiger("reviews:write")
    media = await c.media_row(media_id)
    if media is None:
        raise HTTPException(404, "Œuvre inconnue.")
    vu_le = saisie.vu_le
    if vu_le == "en_cours":
        if media["media_type"] in ("movie", "track"):
            raise HTTPException(422, "« en_cours » ne vaut que pour une série, un jeu, un album ou un livre.")
        vu_le = "ongoing"
    commentaire = " ".join(saisie.commentaire.split()) if saisie.commentaire is not None else None
    spoiler = int(saisie.spoiler) if saisie.spoiler is not None else None
    avant = await c.review_row(porteur.user_id, media_id) if porteur.user_id is not None else None
    maintenant = int(time.time())
    # Dérive l'auteur du jeton et vérifie encore sa validité dans l'écriture elle-même.
    # ?1 note · ?2 commentaire · ?3 date · ?4 spoiler (NULL : inchangé) · ?5 maintenant · ?6 œuvre · ?7 jeton
    nombre = await c.db.modifier(
        """INSERT INTO reviews (user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at)
           SELECT t.user_id, m.id, ?1, COALESCE(?2, ''), COALESCE(?3, ''), COALESCE(?4, 0), ?5, ?5
           FROM api_tokens t JOIN media m ON m.id=?6
           WHERE t.id=?7 AND t.user_id IS NOT NULL AND t.revoked_at IS NULL
             AND instr(' ' || t.permissions || ' ', ' reviews:write ') > 0
           ON CONFLICT(user_id, media_id) DO UPDATE SET
               updated_at=CASE WHEN reviews.rating != ?1 OR reviews.comment != COALESCE(?2, reviews.comment)
                                    OR reviews.experienced_at != COALESCE(?3, reviews.experienced_at)
                                    OR reviews.spoiler != COALESCE(?4, reviews.spoiler)
                               THEN ?5 ELSE reviews.updated_at END,
               rating=?1,
               comment=COALESCE(?2, reviews.comment),
               experienced_at=COALESCE(?3, reviews.experienced_at),
               spoiler=COALESCE(?4, reviews.spoiler)""",
        saisie.note, commentaire, vu_le, spoiler, maintenant, media_id, porteur.jeton_id,
    )
    if not nombre:
        if await c.media_row(media_id) is None:
            raise HTTPException(404, "Œuvre inconnue.")
        raise HTTPException(401, "Jeton révoqué.", headers={"WWW-Authenticate": "Bearer"})
    en_signet = await c.is_on_watchlist(porteur.user_id, media_id)  # type: ignore[arg-type]
    # Comme sur Discord : noter une œuvre la retire des signets.
    await c.remove_watchlist(porteur.user_id, media_id)  # type: ignore[arg-type]
    change = avant is None or int(avant["rating"]) != saisie.note or (
        commentaire is not None and commentaire != avant["comment"]
    ) or (spoiler is not None and spoiler != int(avant["spoiler"]))
    if porteur.web:
        # Le site compte comme Discord pour les quêtes ; les applications (Iocast…), non.
        autres = await c.other_reviews_count(media_id, porteur.user_id)  # type: ignore[arg-type]
        await vie_web.Quetes(c).avancer(
            porteur.user_id, "review", media, created=avant is None, pioneer=autres == 0,  # type: ignore[arg-type]
            new_comment=bool(commentaire) and not (avant and avant["comment"]),
            from_bookmark=en_signet, others_rated=autres)
    if saisie.annoncer and change:
        jeton = await c.db.fetchone("SELECT label FROM api_tokens WHERE id=?", porteur.jeton_id)
        # « Iocast · PC salon » → « Iocast » : l'annonce nomme l'application, pas l'appareil.
        client = str(jeton["label"] if jeton else "").split(" · ")[0].strip() or "une application"
        await c.queue_review_announce(
            porteur.user_id, media_id, client=client, updated=avant is not None  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------------------
# Diffusion : ce qui passe sur le Go Live du membre
# ---------------------------------------------------------------------------------------

async def _client(c: Carnet, porteur: Acces) -> str:
    jeton = await c.db.fetchone("SELECT label FROM api_tokens WHERE id=?", porteur.jeton_id)
    return str(jeton["label"] if jeton else "").split(" · ")[0].strip() or "une application"


def _diffusion(r: Any) -> m.Diffusion:
    if r is None:
        return m.Diffusion(etat="aucune", en_attente=False)
    return m.Diffusion(etat=r["state"], en_attente=r["handled_at"] is None, resultat=r["result"], titre=r["title"],
                       serveur=r["guild_name"], salon=r["channel_name"])


def _membre(porteur: Acces) -> int:
    if porteur.user_id is None:
        raise HTTPException(403, "Réservé aux jetons d'un membre.")
    return porteur.user_id


@v1.put("/moi/diffusion", tags=["compte"], status_code=202)
async def diffuser(porteur: Porteur, c: LeCarnet, demande: m.DemandeDiffusion) -> m.Diffusion:
    """Le film ou l'épisode qui passe maintenant sur le Go Live du membre. Le bot met son titre en statut du
    salon vocal et poste sa fiche dans le tchat du salon ; sans Go Live, il réessaie pendant 10 minutes."""
    porteur.exiger("reviews:write")
    uid = _membre(porteur)
    await c.set_app_stream(uid, client=await _client(c, porteur), state="film", media_type=demande.type,
                           source_id=demande.id, title=" ".join(demande.titre.split()) or None)
    return _diffusion(await c.app_stream(uid))


@v1.delete("/moi/diffusion", tags=["compte"], status_code=202)
async def finir_diffusion(porteur: Porteur, c: LeCarnet) -> m.Diffusion:
    """Fin de la diffusion : le statut du salon est retiré, la fiche invite à noter."""
    porteur.exiger("reviews:write")
    uid = _membre(porteur)
    await c.set_app_stream(uid, client=await _client(c, porteur), state="fin")
    return _diffusion(await c.app_stream(uid))


@v1.get("/moi/diffusion", tags=["compte"])
async def etat_diffusion(porteur: Porteur, c: LeCarnet) -> m.Diffusion:
    """Où en est la dernière demande : liée à un salon, en attente du Go Live, introuvable…"""
    porteur.exiger("reviews:write")
    return _diffusion(await c.app_stream(_membre(porteur)))


# ---------------------------------------------------------------------------------------
# Œuvres
# ---------------------------------------------------------------------------------------

@v1.get("/oeuvres", tags=["œuvres"])
async def chercher_oeuvre(
    porteur: Porteur,
    c: LeCarnet,
    source: str,
    source_id: str,
    type: str | None = None,
) -> list[m.Oeuvre]:
    """Retrouve une œuvre du carnet par son identifiant de catalogue (ex. `source=tmdb&source_id=603&type=movie`)."""
    porteur.exiger("catalogue:read")
    rows = await c.find_media_rows(source=source, source_id=source_id, media_type=type and _type(type))
    return [m.oeuvre(row) for row in rows]


@v1.post("/oeuvres/tmdb", tags=["œuvres"])
async def oeuvre_tmdb(request: Request, porteur: Porteur, c: LeCarnet, demande: m.DemandeOeuvreTmdb) -> m.Oeuvre:
    """L'œuvre TMDB dans le carnet, ajoutée depuis TMDB si personne ne l'a encore notée : de quoi la noter
    tout de suite. Réservé aux jetons qui peuvent noter."""
    porteur.exiger("reviews:write")
    rows = await c.find_media_rows(source="tmdb", source_id=demande.id, media_type=demande.type)
    if rows:
        return m.oeuvre(rows[0])
    tmdb: TMDBClient = request.app.state.tmdb
    if not tmdb.available:
        raise HTTPException(503, "Catalogue TMDB indisponible.")
    hits = await tmdb.lookup(demande.id, demande.type)
    if not hits:
        raise HTTPException(404, "Œuvre introuvable sur TMDB.")
    hit = await tmdb.enrich(hits[0])
    media_id = await c.upsert_media(
        source=hit.source, source_id=hit.source_id, media_type=hit.media_type, title=hit.title,
        subtitle=hit.subtitle, year=hit.year, poster_url=hit.poster_url, url=hit.url,
        overview=hit.overview, genres=hit.genres, extra=hit.extra,
    )
    return m.oeuvre(await c.media_row(media_id))


@v1.get("/oeuvres/{media_id}", tags=["œuvres"])
async def oeuvre(porteur: Porteur, c: LeCarnet, media_id: int) -> m.Oeuvre:
    porteur.exiger("catalogue:read")
    row = await c.media_row(media_id)
    if row is None:
        raise HTTPException(404, "Œuvre inconnue.")
    return m.oeuvre(row)


# ---------------------------------------------------------------------------------------
# Membres
# ---------------------------------------------------------------------------------------

@v1.get("/membres/{user_id}", tags=["membres"])
async def profil(porteur: Porteur, c: LeCarnet, user_id: int) -> m.Profil:
    porteur.exiger("profile:read")
    await _membre_visible(porteur, c, user_id)
    favoris = []
    for media_id in await c.favorite_ids(user_id):
        row = await c.media_row(media_id)
        if row is not None:
            favoris.append(m.oeuvre(row))
    result = m.profil(user_id, await c.users([user_id]), await c.xp(user_id), await c.review_counts(user_id), favoris)
    result.style = await carnet_web.style_profil(c, user_id)
    return result


@v1.get("/membres/{user_id}/notes", tags=["membres"])
async def journal(
    porteur: Porteur,
    c: LeCarnet,
    user_id: int,
    type: str | None = None,
    limite: Limite = 50,
    decalage: Decalage = 0,
) -> m.Page[m.Note]:
    """Les notes du membre, des plus récemment modifiées aux plus anciennes."""
    porteur.exiger("reviews:read")
    await _membre_visible(porteur, c, user_id)
    media_type = _type(type)
    total = await c.count_journal(user_id, media_type)
    rows = await c.journal_rows(user_id, media_type, limit=limite, offset=decalage)
    return m.Page[m.Note](total=total, elements=[m.note(row) for row in rows])


@v1.get("/membres/{user_id}/notes/{media_id}", tags=["membres"])
async def note_du_membre(porteur: Porteur, c: LeCarnet, user_id: int, media_id: int) -> m.Note:
    porteur.exiger("reviews:read")
    await _membre_visible(porteur, c, user_id)
    review = await c.review_row(user_id, media_id)
    media = await c.media_row(media_id)
    if review is None or media is None:
        raise HTTPException(404, "Ce membre n'a pas noté cette œuvre.")
    row = {**dict(media), **dict(review)}
    return m.note(row)


@v1.get("/membres/{user_id}/signets", tags=["membres"])
async def signets(porteur: Porteur, c: LeCarnet, user_id: int) -> list[m.Signet]:
    porteur.exiger("signets:read")
    await _membre_visible(porteur, c, user_id)
    return [m.Signet(oeuvre=m.oeuvre(row), ajoute_le=int(row["added_at"])) for row in await c.watchlist_rows(user_id)]


# ---------------------------------------------------------------------------------------
# Serveurs
# ---------------------------------------------------------------------------------------

@v1.get("/serveurs/{guild_id}/membres", tags=["serveurs"])
async def membres_du_serveur(porteur: Porteur, c: LeCarnet, guild_id: int) -> list[m.Membre]:
    """Les membres du serveur qui ont un carnet."""
    porteur.exiger("servers:read")
    await _serveur_visible(porteur, c, guild_id)
    ids = await c.guild_member_ids(guild_id)
    users = await c.users(ids)
    return [m.membre(user_id, users) for user_id in ids]


@v1.get("/serveurs/{guild_id}/catalogue", tags=["serveurs"])
async def catalogue(
    porteur: Porteur,
    c: LeCarnet,
    guild_id: int,
    type: str | None = None,
    membre: int | None = Query(None, description="Seulement les œuvres notées par ce membre"),
    q: str | None = Query(None, min_length=1, max_length=100, description="Recherche approximative dans les titres"),
    tri: Literal["recent", "moyenne", "nombre"] = "recent",
    limite: Limite = 50,
    decalage: Decalage = 0,
) -> m.Page[m.EntreeCatalogue]:
    """Les œuvres notées par les membres du serveur, avec leur moyenne."""
    porteur.exiger("servers:read")
    await _serveur_visible(porteur, c, guild_id)
    rows = await c.catalog_rows(guild_id, member_id=membre, media_type=_type(type))
    return _page_catalogue(rows, q, tri, limite, decalage)


async def _fiches_publiques(c: LeCarnet, ids: list[int]):
    params = ",".join("?" for _ in ids)
    fiches = await c.db.fetchall(
        f"""SELECT id,source,source_id,media_type,title,subtitle,year,poster_url,url,
                   overview,genres,json_object('backdrop_url',json_extract(extra_json,'$.backdrop_url'),
                       'album',json_extract(extra_json,'$.album'),
                       'duration',json_extract(extra_json,'$.duration'),
                       'publisher',json_extract(extra_json,'$.publisher'),
                       'pages',json_extract(extra_json,'$.pages'),
                       'total_tracks',json_extract(extra_json,'$.total_tracks'),
                       'seasons',json_extract(extra_json,'$.seasons'),
                       'runtime',json_extract(extra_json,'$.runtime'),
                       'cast',json_extract(extra_json,'$.cast'),'trailer',json_extract(extra_json,'$.trailer'),
                       'seasons_count',json_extract(extra_json,'$.seasons_count')) AS extra_json FROM media WHERE id IN ({params})""", *ids,
    )
    return {row["id"]: row for row in fiches}


@v1.get("/public/oeuvres/{media_id}", tags=["public"])
async def fiche_publique(c: LeCarnet, media_id: int) -> m.Oeuvre:
    if not await c.db.fetchall("SELECT 1 FROM reviews WHERE media_id=? LIMIT 1", media_id):
        raise HTTPException(404, "Œuvre inconnue.")
    return m.oeuvre((await _fiches_publiques(c, [media_id]))[media_id], media_id)


class Publication(m.AvisPublic):
    oeuvre: m.Oeuvre


@v1.get("/profils/{cle}", tags=["public"])
async def page_auteur(c: LeCarnet, cle: str, decalage: Decalage = 0):
    users = await c.db.fetchall("SELECT user_id,name FROM users")
    user = next((u for u in users if m.cle_profil(u["user_id"]) == cle), None)
    if not user:
        raise HTTPException(404, "Profil introuvable.")
    uid = user["user_id"]
    style = await carnet_web.style_profil(c, uid)
    notes = await c.db.fetchall(
        """SELECT media_id,rating,comment,spoiler,updated_at FROM reviews
           WHERE user_id=? ORDER BY updated_at DESC,id DESC LIMIT 25 OFFSET ?""", uid, decalage)
    fav = await c.db.fetchall("SELECT media_id FROM favorites WHERE user_id=? ORDER BY slot", uid) if style.favoris else []
    lists = []
    ids = {r["media_id"] for r in [*notes, *fav]}
    for lid in dict.fromkeys(style.listes):
        row = await c.db.fetchone("SELECT title,description FROM shared_lists WHERE id=? AND owner_id=?", lid, uid)
        if row:
            entries = await c.db.fetchall("SELECT media_id FROM shared_list_items WHERE list_id=? ORDER BY added_at", lid)
            keys = [r["media_id"] for r in entries]
            ids.update(keys)
            lists.append(dict(titre=row["title"], description=row["description"], oeuvres=keys))
    works = await _fiches_publiques(c, list(ids)) if ids else {}
    def cards(keys):
        return [m.oeuvre(works[k], k) for k in keys if k in works]
    for item in lists:
        item["oeuvres"] = cards(item["oeuvres"])
    progress = await carnet_web.progression(c, uid)
    progress.pop("motifs")
    progress["titre_special"] = await vie_web.titre_special(c, uid)
    return dict(nom=user["name"], progression=progress if style.stats else None, style=style.model_dump(exclude={"listes"}),
                favoris=cards(r["media_id"] for r in fav), listes=lists, suite=len(notes)>24,
                bilan=await vie_web.bilan_membre(c, uid) if style.stats and not decalage else None,
                avis=[Publication(profil=cle, motif=progress["motif"], couleur=style.couleur, pseudo=user["name"], note=r["rating"], commentaire=r["comment"],
                                  spoiler=bool(r["spoiler"]), modifiee_le=r["updated_at"],
                                  oeuvre=m.oeuvre(works[r["media_id"]], r["media_id"]))
                      for r in notes[:24] if r["media_id"] in works])


@v1.get("/fil", tags=["public"])
async def fil(c: LeCarnet, limite: Limite = 12, decalage: Decalage = 0) -> list[Publication]:
    return await _publications(c, "trim(r.comment) <> '' ORDER BY r.updated_at DESC, r.id DESC LIMIT ? OFFSET ?", limite, decalage)


@v1.get("/public/jour/{jour}", tags=["public"])
async def jour_public(c: LeCarnet, jour: date, profil: str | None = None) -> list[Publication]:
    """Ce qui a été noté pour la première fois ce jour-là (heure de Paris), par tous ou par un membre."""
    debut = datetime.combine(jour, datetime.min.time(), PARIS_TZ)
    fin = datetime.combine(jour + timedelta(days=1), datetime.min.time(), PARIS_TZ)
    bornes = (int(debut.timestamp()), int(fin.timestamp()))
    ordre = "ORDER BY r.created_at DESC, r.id DESC LIMIT 200"
    if profil is None:
        return await _publications(c, "r.created_at>=? AND r.created_at<? " + ordre, *bornes)
    users = await c.db.fetchall("SELECT user_id FROM users")
    uid = next((u["user_id"] for u in users if m.cle_profil(u["user_id"]) == profil), None)
    if uid is None:
        raise HTTPException(404, "Profil introuvable.")
    return await _publications(c, "r.created_at>=? AND r.created_at<? AND r.user_id=? " + ordre, *bornes, uid)


async def _publications(c: Carnet, condition: str, *args: Any) -> list[Publication]:
    rows = await c.db.fetchall(
        f"""SELECT r.user_id, r.media_id, u.name, p.star_skin, r.rating, r.comment, r.spoiler, r.updated_at
            FROM reviews r LEFT JOIN users u ON u.user_id=r.user_id LEFT JOIN preferences p ON p.user_id=r.user_id
            WHERE {condition}""", *args)
    if not rows:
        return []
    works = await _fiches_publiques(c, list({r["media_id"] for r in rows}))
    styles = await carnet_web.styles_profils(c, (r["user_id"] for r in rows))
    return [Publication(oeuvre=m.oeuvre(works[r["media_id"]], r["media_id"]),
                        profil=m.cle_profil(r["user_id"]), motif=r["star_skin"] or "classique", pseudo=r["name"], note=r["rating"], commentaire=r["comment"],
                        couleur=styles[r["user_id"]].couleur,
                        spoiler=bool(r["spoiler"]), modifiee_le=r["updated_at"])
            for r in rows if r["media_id"] in works]


@v1.get("/catalogue", tags=["public"])
async def catalogue_public(
    c: LeCarnet, type: str | None = None,
    q: str | None = Query(None, min_length=1, max_length=100),
    tri: Literal["recent", "moyenne", "nombre"] = "recent",
    limite: Limite = 50, decalage: Decalage = 0,
) -> m.Page[m.EntreeCatalogue]:
    genre = _type(type)
    rows = await c.db.fetchall(
        """SELECT m.id, m.title, m.subtitle, m.year, AVG(r.rating) AS avg_rating,
                  COUNT(*) AS n, MAX(r.updated_at) AS latest
           FROM reviews r JOIN media m ON m.id=r.media_id
           WHERE (?='all' OR m.media_type=?) GROUP BY m.id""", genre, genre,
    )
    page, total = _selection(rows, q, tri, limite, decalage)
    ids = [row["id"] for row in page]
    oeuvres = {}
    if ids:
        oeuvres = await _fiches_publiques(c, ids)
    return _resultats([{**oeuvres[r["id"]], **r} for r in page if r["id"] in oeuvres], total)


def _page_catalogue(rows: list[Any], q: str | None, tri: str, limite: int, decalage: int) -> m.Page[m.EntreeCatalogue]:
    page, total = _selection(rows, q, tri, limite, decalage)
    return _resultats(page, total)


def _selection(rows, q, tri, limite, decalage):
    if q:
        rows = fuzzy.finder(q, rows, key=lambda r: f"{r['title']} {r['subtitle']} {r['year'] or ''}")
    if tri == "moyenne":
        rows = sorted(rows, key=lambda r: (-float(r["avg_rating"]), -int(r["n"])))
    elif tri == "nombre":
        rows = sorted(rows, key=lambda r: (-int(r["n"]), -float(r["avg_rating"])))
    elif not q:
        rows = sorted(rows, key=lambda r: -int(r["latest"] or 0))
    return rows[decalage : decalage + limite], len(rows)


def _resultats(page, total):
    return m.Page[m.EntreeCatalogue](
        total=total,
        elements=[
            m.EntreeCatalogue(
                oeuvre=m.oeuvre(r, media_id=int(r["id"])),
                moyenne=round(float(r["avg_rating"]), 2),
                nombre=int(r["n"]),
                derniere_note=int(r["latest"] or 0),
            )
            for r in page
        ],
    )


@v1.get("/catalogue/{media_id}", tags=["public"])
async def critiques_publiques(c: LeCarnet, media_id: int) -> list[m.AvisPublic]:
    rows = await c.db.fetchall(
        """SELECT r.user_id, u.name, p.star_skin, r.rating, r.comment, r.spoiler, r.updated_at
           FROM reviews r LEFT JOIN users u ON u.user_id=r.user_id LEFT JOIN preferences p ON p.user_id=r.user_id
           WHERE r.media_id=? ORDER BY r.updated_at DESC, r.id DESC""", media_id,
    )
    styles = await carnet_web.styles_profils(c, (r["user_id"] for r in rows))
    return [m.AvisPublic(couleur=styles[r["user_id"]].couleur, profil=m.cle_profil(r["user_id"]), motif=r["star_skin"] or "classique", pseudo=r["name"], note=r["rating"], commentaire=r["comment"],
                         spoiler=bool(r["spoiler"]), modifiee_le=r["updated_at"]) for r in rows]


class ListeVisible(m.ListeResume):
    serveur: str


@v1.get("/moi/listes", tags=["compte"])
async def listes_visibles(porteur: Porteur, c: LeCarnet) -> list[ListeVisible]:
    porteur.exiger("lists:read")
    rows = await c.db.fetchall(
        """SELECT l.*, COUNT(i.media_id) AS item_count FROM shared_lists l
           LEFT JOIN shared_list_items i ON i.list_id=l.id
           WHERE l.guild_id IN (SELECT guild_id FROM members WHERE user_id=?)
           GROUP BY l.id ORDER BY l.created_at DESC""", _membre(porteur),
    )
    users = await c.users(int(r["owner_id"]) for r in rows)
    return [ListeVisible(**m.liste_resume(r, users).model_dump(), serveur=str(r["guild_id"])) for r in rows]


@v1.get("/serveurs/{guild_id}/oeuvres/{media_id}", tags=["serveurs"])
async def fiche(porteur: Porteur, c: LeCarnet, guild_id: int, media_id: int) -> m.FicheServeur:
    """Une œuvre vue depuis le serveur : moyenne et critiques de ses membres."""
    porteur.exiger("servers:read")
    await _serveur_visible(porteur, c, guild_id)
    media = await c.media_row(media_id)
    if media is None:
        raise HTTPException(404, "Œuvre inconnue.")
    moyenne, nombre = await c.media_stats(guild_id, media_id)
    reviews = await c.review_rows(guild_id, media_id)
    users = await c.users(int(r["user_id"]) for r in reviews)
    return m.FicheServeur(
        oeuvre=m.oeuvre(media),
        moyenne=round(moyenne, 2) if moyenne is not None else None,
        nombre=nombre,
        critiques=[m.critique(r, users) for r in reviews],
    )


@v1.get("/serveurs/{guild_id}/listes", tags=["serveurs"])
async def listes(porteur: Porteur, c: LeCarnet, guild_id: int) -> list[m.ListeResume]:
    porteur.exiger("lists:read")
    await _serveur_visible(porteur, c, guild_id)
    rows = await c.list_rows(guild_id)
    users = await c.users(int(r["owner_id"]) for r in rows)
    return [m.liste_resume(r, users) for r in rows]


@v1.get("/serveurs/{guild_id}/listes/{list_id}", tags=["serveurs"])
async def liste(porteur: Porteur, c: LeCarnet, guild_id: int, list_id: int) -> m.Liste:
    porteur.exiger("lists:read")
    await _serveur_visible(porteur, c, guild_id)
    row = await c.list_row(guild_id, list_id)
    if row is None:
        raise HTTPException(404, "Liste inconnue sur ce serveur.")
    items = await c.list_item_rows(list_id)
    users = await c.users([int(row["owner_id"]), *(int(i["added_by"]) for i in items)])
    resume = m.liste_resume(row, users)
    return m.Liste(
        **resume.model_dump(),
        editeurs=[str(i) for i in await c.list_editor_ids(list_id)] if porteur.web else [],
        oeuvres=[
            m.ElementListe(
                oeuvre=m.oeuvre(i),
                ajoute_par=m.membre(int(i["added_by"]), users),
                ajoute_le=int(i["added_at"]),
            )
            for i in items
        ],
    )


v1.include_router(carnet_web.router)
v1.include_router(vie_web.router)
app.include_router(v1)
app.include_router(discord_web.router)

# ---------------------------------------------------------------------------------------
# Site : son propre dépôt, CRIT-WEB, à côté de celui-ci. Sans lui, l'API tourne seule.
# ---------------------------------------------------------------------------------------

WEB = Path(os.getenv("CRIT_WEB") or Path(__file__).resolve().parents[2] / "CRIT-WEB" / "site")


def _version() -> str:
    """Change dès qu'un fichier du site change, sans redémarrage."""
    etat = [(f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in sorted([WEB / "crit.css", *(WEB / "js").rglob("*.js")])]
    return hashlib.sha256(repr(etat).encode()).hexdigest()[:10]


# Nom et couleur de chaque type, ceux du site.
APERCUS = {
    "movie": ("Film", "#88beff"), "tv": ("Série", "#baa1ff"), "game": ("Jeu", "#b0df78"),
    "album": ("Album", "#ff975c"), "track": ("Morceau", "#ffa3e3"), "book": ("Livre", "#ffe282"),
}


def _page(titre: str = "CRIT", description: str = "Le carnet de critiques de la communauté.",
          image: str | None = None, *, large: bool = False, couleur: str | None = None) -> HTMLResponse:
    """La page unique du site, avec de quoi afficher un bel aperçu quand on colle son lien sur Discord.
    `large` : image en grand sous le texte, sinon en vignette. `couleur` : la barre de l'aperçu."""
    metas = [("og:site_name", "CRIT"), ("og:type", "website"), ("og:title", titre), ("og:description", description)]
    if image and image.startswith("https://"):
        metas += [("og:image", image)]
    html = "".join(f'<meta property="{cle}" content="{escape(valeur)}">' for cle, valeur in metas)
    html += f'<meta name="twitter:card" content="{"summary_large_image" if large else "summary"}">'
    page = (WEB / "index.html").read_text(encoding="utf-8")
    if couleur:
        page = page.replace('name="theme-color" content="#08090a"', f'name="theme-color" content="{escape(couleur)}"')
    # Cloudflare fait garder le code plusieurs heures aux navigateurs : son adresse change avec lui.
    version = _version()
    for fichier in ("/crit.css", "/js/app.js"):
        page = page.replace(f'"{fichier}"', f'"/v/{version}{fichier}"')
    return HTMLResponse(
        page.replace("<!--partage-->", html + f'<meta name="description" content="{escape(description)}">')
            .replace("<title>CRIT</title>", f"<title>{escape(titre)}</title>"),
        headers={
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' https:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-cache",
        })


async def page_site() -> HTMLResponse:
    return _page()


def _pour_apercu(request: Request, couleur: str) -> str | None:
    """Discord tire la barre de l'aperçu de `theme-color`, qui teinte aussi le navigateur des téléphones :
    seul son robot reçoit la couleur."""
    return couleur if "discordbot" in request.headers.get("user-agent", "").lower() else None


async def page_oeuvre(request: Request, c: LeCarnet, media_id: int) -> HTMLResponse:
    row = await c.db.fetchone(
        """SELECT m.title, m.subtitle, m.year, m.genres, m.media_type, m.poster_url, AVG(r.rating) AS moyenne, COUNT(*) AS n
           FROM media m JOIN reviews r ON r.media_id=m.id WHERE m.id=? GROUP BY m.id""", media_id)
    if row is None:
        return _page()
    avis = await c.db.fetchone(
        """SELECT r.rating, r.comment, u.name FROM reviews r LEFT JOIN users u ON u.user_id=r.user_id
           WHERE r.media_id=? AND r.comment != '' AND r.spoiler=0 ORDER BY r.updated_at DESC LIMIT 1""", media_id)
    nom, couleur = APERCUS[row["media_type"]]
    pleines = int(row["moyenne"] / 2 + 0.5)
    moyenne = f"{row['moyenne']:.1f}".replace(".", ",")
    genres = ", ".join([g for g in (row["genres"] or "").split("|") if g][:3])
    texte = (f"{'★' * pleines}{'☆' * (5 - pleines)}  {moyenne}/10, {row['n']} note{'s' if row['n'] > 1 else ''}\n"
             + " · ".join(p for p in (nom, row["subtitle"], genres) if p))
    if avis:
        texte += f"\n\n« {avis['comment']} »\n{avis['name'] or 'Membre CRIT'}, {avis['rating']}/10"
    # Une affiche debout va en vignette ; l'image d'un jeu, large, sous le texte.
    return _page(row["title"] + (f" ({row['year']})" if row["year"] else ""), texte, row["poster_url"],
                 large=row["media_type"] == "game", couleur=_pour_apercu(request, couleur))


async def page_membre(request: Request, c: LeCarnet, cle: str) -> HTMLResponse:
    for u in await c.db.fetchall("SELECT user_id, name FROM users"):
        if m.cle_profil(u["user_id"]) == cle:
            style = await carnet_web.style_profil(c, u["user_id"])
            n = await c.count_journal(u["user_id"])
            return _page(style.alias or u["name"] or "Membre CRIT", style.signature or f"{n} note{'s' if n > 1 else ''} sur CRIT.",
                         couleur=_pour_apercu(request, style.couleur))
    return _page()


class FichiersSite(StaticFiles):
    """Le code est servi sous /v/<version>/ et gardé un an ; les médias, un mois."""

    def get_path(self, scope) -> str:
        morceaux = Path(super().get_path(scope)).parts
        return str(Path(*morceaux[2:])) if morceaux[:1] == ("v",) and len(morceaux) > 2 else str(Path(*morceaux))

    def file_response(self, full_path, stat_result, scope, status_code=200):
        rep = super().file_response(full_path, stat_result, scope, status_code)
        cache = "no-cache"
        if "medias" in Path(full_path).parts:
            cache = "public, max-age=2592000"
        elif scope["path"].startswith(f"/v/{_version()}/"):
            cache = "public, max-age=31536000, immutable"
        rep.headers["Cache-Control"] = cache
        return rep


if (WEB / "index.html").is_file():
    for chemin in ("/", "/index.html", "/explorer", "/carnet", "/carnet/{vue}", "/membres", "/liste/{serveur}/{numero}"):
        app.add_api_route(chemin, page_site, include_in_schema=False)
    app.add_api_route("/oeuvre/{media_id}", page_oeuvre, include_in_schema=False)
    app.add_api_route("/membre/{cle}", page_membre, include_in_schema=False)
    # En dernier : ce montage prend tout ce que les routes précédentes n'ont pas pris.
    app.mount("/", FichiersSite(directory=WEB), name="site")
