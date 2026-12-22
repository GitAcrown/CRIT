"""Ce que le bot sait déjà raconter, pour le site : bilans, quêtes, affinités, suggestions, diffusions, Wrapped."""
import json
import logging
import time
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException

from cogs.reviews.constants import (
    ALSO_LIKED_MIN, FOR_YOU_LIMIT, FOR_YOU_MAX_GAP, LIKE_RATING, PARIS_TZ, STREAM_LINK_MAX_AGE,
)
from cogs.reviews.formatting import hit_from_row
from cogs.reviews.progress import MIN_AFFINITY_OVERLAP, agreement_percent
from cogs.reviews.quests import (
    QUEST_XP, SEASON_WEEKS, SPECIAL_TITLES, THEME_XP, TITLE_BY_ID, QuestEvent, QuestMixin, current_theme,
)
from cogs.reviews.wrapped import member_wrapped, wrapped_year
from core import Carnet
from core.progression import level_for_xp, title_for_level

from . import modeles
from .carnet_web import Auteur, Base, styles_profils
from .modeles import TypeOeuvre

router = APIRouter(tags=["vie du carnet"])
logger = logging.getLogger("crit.api")


class Quetes(QuestMixin):
    """Les quêtes du bot, sans Discord : lues, et avancées par ce que le membre fait sur le site."""

    def __init__(self, c: Carnet):
        self.carnet, self.db = c, c.db

    async def get_user_prefs(self, _guild, uid: int):
        return SimpleNamespace(unlocked_skins=await self.carnet.unlocked_skins(uid))

    async def set_user_prefs(self, _guild, uid: int, *, unlocked_skins) -> None:
        await self.db.executemany("INSERT OR IGNORE INTO unlocked_skins (user_id, skin) VALUES (?, ?)",
                                  [(uid, motif) for motif in unlocked_skins])

    async def avancer(self, uid: int, genre: str, media, **faits) -> None:
        """Un geste du site compte comme le même sur Discord. Il est déjà enregistré : un raté ne l'annule pas."""
        try:
            await self.record_quest_event(uid, QuestEvent(genre, hit_from_row(media), **faits))
        except Exception:
            logger.exception("Quêtes du membre %s : geste « %s » non compté", uid, genre)


def activite(horodatages) -> dict[str, int]:
    """Notes par jour (heure de Paris) sur les 53 dernières semaines."""
    debut = datetime.now(PARIS_TZ).date() - timedelta(days=370)
    jours = Counter(datetime.fromtimestamp(int(t), PARIS_TZ).date() for t in horodatages)
    return {jour.isoformat(): n for jour, n in sorted(jours.items()) if jour >= debut}


def repartition(notes) -> list[int]:
    compte = Counter(int(n) for n in notes)
    return [compte[n] for n in range(11)]


@router.get("/public/bilan")
async def bilan(c: Base):
    """Les compteurs de l'accueil : tout ce qui est noté dans CRIT."""
    lignes = await c.db.fetchall("SELECT user_id, media_id, rating, comment != '' AS avis, created_at FROM reviews")
    types = await c.db.fetchall(
        "SELECT media_type, COUNT(*) AS n FROM media WHERE id IN (SELECT media_id FROM reviews) GROUP BY media_type")
    semaine = time.time() - 7 * 86400
    return dict(oeuvres=len({r["media_id"] for r in lignes}), notes=len(lignes),
                critiques=sum(r["avis"] for r in lignes), membres=len({r["user_id"] for r in lignes}),
                semaine=sum(r["created_at"] >= semaine for r in lignes),
                types={r["media_type"]: r["n"] for r in types},
                repartition=repartition(r["rating"] for r in lignes),
                activite=activite(r["created_at"] for r in lignes))


async def titre_special(c: Carnet, uid: int):
    row = await c.db.fetchone("SELECT title FROM quest_profile WHERE user_id=?", uid)
    titre = TITLE_BY_ID.get(str(row["title"])) if row else None
    return dict(id=titre.id, nom=titre.name) if titre else None


async def bilan_membre(c: Carnet, uid: int):
    lignes = await c.db.fetchall(
        """SELECT r.rating, r.comment != '' AS avis, r.created_at, m.media_type
           FROM reviews r JOIN media m ON m.id=r.media_id WHERE r.user_id=?""", uid)
    return dict(notes=len(lignes), critiques=sum(r["avis"] for r in lignes),
                moyenne=round(sum(r["rating"] for r in lignes) / len(lignes), 2) if lignes else None,
                types=dict(Counter(r["media_type"] for r in lignes).most_common()),
                repartition=repartition(r["rating"] for r in lignes),
                activite=activite(r["created_at"] for r in lignes))


@router.get("/catalogue/{media_id}/aussi")
async def aussi_aime(c: Base, media_id: int):
    """Œuvres aimées par ceux qui ont aimé celle-ci (deux membres au moins)."""
    rows = await c.db.fetchall(
        """SELECT r.media_id, AVG(r.rating) AS moyenne, COUNT(*) AS n FROM reviews r
           WHERE r.rating>=?1 AND r.media_id!=?2
             AND r.user_id IN (SELECT user_id FROM reviews WHERE media_id=?2 AND rating>=?1)
           GROUP BY r.media_id HAVING n>=?3 ORDER BY n DESC, moyenne DESC LIMIT 6""",
        LIKE_RATING, media_id, ALSO_LIKED_MIN)
    return [dict(oeuvre=modeles.oeuvre(await c.media_row(r["media_id"]), r["media_id"]),
                 moyenne=round(r["moyenne"], 2), nombre=r["n"]) for r in rows]


# -- quêtes et titres ---------------------------------------------------------------------

@router.get("/moi/quetes")
async def quetes(c: Base, uid: Auteur):
    q = Quetes(c)
    etat = await q.load_quests(uid)
    gagnes = await q.earned_titles(uid)
    theme = current_theme()
    return dict(
        quetes=[dict(place=s.slot, nom=s.quest.label, fait=s.progress, but=s.quest.target, finie=s.done)
                for s in etat.slots],
        xp=QUEST_XP, relance=not etat.rerolled, serie=etat.streak, record=etat.best_streak, total=etat.quests_done,
        saison=dict(fait=etat.month_weeks, but=SEASON_WEEKS),
        theme=dict(nom=theme.name, quete=theme.label, fait=etat.theme_count, xp=THEME_XP),
        titre=etat.title,
        titres=[dict(id=t.id, nom=t.name, indice=t.hint, gagne=t.id in gagnes) for t in SPECIAL_TITLES])


@router.post("/moi/quetes/{place}/relance")
async def relancer(c: Base, uid: Auteur, place: int):
    if await Quetes(c).reroll_quest(uid, place) is None:
        raise HTTPException(409, "Cette quête ne peut pas être relancée : une seule relance par semaine.")
    return await quetes(c, uid)


@router.put("/moi/titre", status_code=204)
async def porter_titre(c: Base, uid: Auteur, id: str = "") -> None:
    q = Quetes(c)
    if id and id not in await q.earned_titles(uid):
        raise HTTPException(403, "Titre pas encore gagné.")
    await q.set_special_title(uid, id)


# -- membres ------------------------------------------------------------------------------

VISIBLES = "SELECT b.user_id FROM members a JOIN members b ON b.guild_id=a.guild_id WHERE a.user_id=?"


@router.get("/moi/membres")
async def mes_membres(c: Base, uid: Auteur):
    """Les membres de mes serveurs qui ont noté quelque chose, avec notre affinité."""
    lignes = await c.db.fetchall(
        f"""SELECT user_id, COUNT(*) AS n, SUM(comment != '') AS avis, AVG(rating) AS moyenne, MAX(updated_at) AS vu
            FROM reviews WHERE user_id=? OR user_id IN ({VISIBLES}) GROUP BY user_id""", uid, uid)
    communs: dict[int, list] = {}
    for r in await c.db.fetchall(
        f"""SELECT b.user_id, a.media_id, a.rating AS moi, b.rating AS autre, m.title
            FROM reviews a JOIN reviews b ON b.media_id=a.media_id AND b.user_id!=a.user_id
            JOIN media m ON m.id=a.media_id WHERE a.user_id=? AND b.user_id IN ({VISIBLES})""", uid, uid):
        communs.setdefault(r["user_id"], []).append(
            dict(id=r["media_id"], titre=r["title"], moi=r["moi"], autre=r["autre"]))

    def affinite(paires):
        if len(paires) < MIN_AFFINITY_OVERLAP:
            return None
        ecart = lambda p: abs(p["moi"] - p["autre"])
        return dict(pourcent=round(agreement_percent([(p["moi"], p["autre"]) for p in paires])), communs=len(paires),
                    accords=sorted((p for p in paires if ecart(p) <= 1), key=lambda p: (ecart(p), -p["moi"]))[:3],
                    desaccords=sorted((p for p in paires if ecart(p) >= 3), key=ecart, reverse=True)[:3])

    ids = [r["user_id"] for r in lignes]
    users, xp, styles = await c.users(ids), await c.xp_many(ids), await styles_profils(c, ids)
    membres = []
    for r in lignes:
        qui = r["user_id"]
        niveau = level_for_xp(xp.get(qui, 0))
        membres.append(dict(
            membre=modeles.membre(qui, users), moi=qui == uid, niveau=niveau, titre=title_for_level(niveau),
            titre_special=await titre_special(c, qui), notes=r["n"], critiques=r["avis"],
            moyenne=round(r["moyenne"], 2), derniere_note=r["vu"],
            style=styles[qui].model_dump(include={"couleur", "symbole", "alias"}),
            affinite=affinite(communs.get(qui, []))))
    return sorted(membres, key=lambda m: (-(m["affinite"] or {"pourcent": -1})["pourcent"], -m["notes"]))


@router.get("/moi/suggestions")
async def suggestions(c: Base, uid: Auteur, type: TypeOeuvre | None = None):
    """« Pour toi » : pas encore notées, aimées par des membres proches de mes goûts."""
    if not await c.likes_something(uid, LIKE_RATING):
        return dict(indice="Note quelques œuvres à 7 ou plus pour recevoir des suggestions.", elements=[])
    proches: set[int] = set()
    for serveur in await c.guild_ids_of(uid):
        proches.update(await c.peer_ids(serveur, uid, min_overlap=MIN_AFFINITY_OVERLAP, max_gap=FOR_YOU_MAX_GAP))
    rows = [] if len(proches) < ALSO_LIKED_MIN else await c.liked_by_rows(
        list(proches), uid, like_rating=LIKE_RATING, minimum=ALSO_LIKED_MIN, limit=FOR_YOU_LIMIT, media_type=type or "all")
    return dict(indice="" if rows else "Pas encore assez de goûts en commun pour te suggérer quelque chose.",
                elements=[dict(oeuvre=modeles.oeuvre(r), moyenne=round(r["avg_rating"], 2), nombre=r["people"]) for r in rows])


# -- diffusions ---------------------------------------------------------------------------

@router.get("/moi/diffusions")
async def diffusions(c: Base, uid: Auteur):
    """Ce qui passe en ce moment sur mes serveurs, et les séances prévues."""
    maintenant = int(time.time())
    directs = await c.db.fetchall(
        """SELECT * FROM stream_links WHERE created_at>? AND guild_id IN (SELECT guild_id FROM members WHERE user_id=?)
           ORDER BY created_at DESC""", maintenant - STREAM_LINK_MAX_AGE, uid)
    seances = await c.db.fetchall(
        """SELECT p.*, (SELECT COUNT(*) FROM stream_plan_interest i WHERE i.plan_id=p.id) AS interesses,
                  EXISTS(SELECT 1 FROM stream_plan_interest i WHERE i.plan_id=p.id AND i.user_id=?1) AS interesse
           FROM stream_plans p WHERE p.notified=0 AND p.starts_at>?2
             AND p.guild_id IN (SELECT guild_id FROM members WHERE user_id=?1) ORDER BY p.starts_at LIMIT 12""", uid, maintenant)
    users = await c.users(r["user_id"] for r in [*directs, *seances])
    noms = await c.guild_names_of(uid)

    async def carte(r):
        hit = json.loads(r["hit_json"])
        genre = str(hit.get("media_type") or "movie")
        return dict(titre=hit.get("title") or "Sans titre", type=genre, annee=hit.get("year"), affiche=hit.get("poster_url"),
                    oeuvre=await c.media_id(str(hit.get("source")), str(hit.get("source_id")), genre),
                    membre=modeles.membre(r["user_id"], users), serveur=noms.get(str(r["guild_id"])))

    return dict(directs=[await carte(r) | dict(depuis=r["created_at"]) for r in directs],
                seances=[await carte(r) | dict(id=r["id"], debut=r["starts_at"], interesses=r["interesses"],
                                               interesse=bool(r["interesse"]), moi=r["user_id"] == uid) for r in seances])


async def _seance(c: Carnet, uid: int, numero: int) -> None:
    row = await c.db.fetchone("SELECT guild_id, user_id, starts_at, notified FROM stream_plans WHERE id=?", numero)
    if row is None or not await c.is_member(row["guild_id"], uid):
        raise HTTPException(404, "Séance introuvable.")
    if row["user_id"] == uid or row["notified"] or row["starts_at"] <= time.time():
        raise HTTPException(409, "Cette séance n'accepte plus d'inscription.")


@router.put("/moi/seances/{numero}", status_code=204)
async def suivre_seance(c: Base, uid: Auteur, numero: int) -> None:
    await _seance(c, uid, numero)
    await c.db.execute("INSERT OR IGNORE INTO stream_plan_interest(plan_id,user_id) VALUES (?,?)", numero, uid)


@router.delete("/moi/seances/{numero}", status_code=204)
async def quitter_seance(c: Base, uid: Auteur, numero: int) -> None:
    await _seance(c, uid, numero)
    await c.db.execute("DELETE FROM stream_plan_interest WHERE plan_id=? AND user_id=?", numero, uid)


# -- Wrapped ------------------------------------------------------------------------------

@router.get("/moi/wrapped")
async def retrospective(c: Base, uid: Auteur, serveur: int | None = None):
    """La rétrospective de l'année, en décembre et janvier. Les comparaisons se font avec un serveur."""
    annee = wrapped_year()
    if annee is None:
        return dict(annee=None)
    serveurs = await c.guild_ids_of(uid)
    if serveur is not None and serveur not in serveurs:
        raise HTTPException(403, "Serveur inaccessible.")
    w = member_wrapped(await c.wrapped_rows(serveur or (serveurs[0] if serveurs else 0), uid), annee, uid)
    if not w.notes:
        return dict(annee=annee, notes=0)

    def carte(n):
        return dict(oeuvre=modeles.oeuvre(n.row, n.media_id), note=int(n.rating))

    def ecart(g):
        return carte(g.note) | dict(autres=round(g.others, 1)) if g else None

    users = await c.users([w.twin.user_id]) if w.twin else {}
    return dict(annee=annee, notes=len(w.notes), moyenne=round(w.average, 1), types=dict(w.by_type.most_common()),
                top=[carte(n) for n in w.top], mois=dict(mois=w.month[0], nombre=w.month[1]),
                genereuse=ecart(w.generous), severe=ecart(w.severe),
                jumeau=dict(membre=modeles.membre(w.twin.user_id, users), pourcent=round(w.twin.percent),
                            communs=w.twin.overlap) if w.twin else None)
