"""Diffusion : une application (Iocast…) dit ce qui passe sur le Go Live du membre ; le bot le relaie
(statut du salon vocal, fiche dans son tchat) comme une régie HERTZ."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from cogs.hertz.hertz import Hertz
from cogs.reviews.providers import MediaHit
from core import Carnet, Database
from core.schema import preparer

from .test_acces import _decider, _sans_limite_ip  # noqa: F401  (fixture)
from .test_api import ALICE, client  # noqa: F401  (fixture)

G1, SALON = 111, 555
API = "/api/v1"


def test_routes_de_diffusion(client):
    route = f"{API}/moi/diffusion"
    lecture = {"Authorization": f"Bearer {client.jetons['alice']}"}  # sans reviews:write
    assert client.put(route, headers=lecture, json={"type": "movie", "id": "603"}).status_code == 403
    service = {"Authorization": f"Bearer {client.jetons['service']}"}
    assert client.get(route, headers=service).status_code == 403   # un jeton de service n'a pas de Go Live

    demande = client.post(f"{API}/appairage", json={"client": "IOCAST", "permissions": ["profile:read", "reviews:write"]}).json()
    assert _decider(client, demande["code"], ALICE, True) == "approved"
    jeton = client.post(f"{API}/appairage/jeton", json={"code_appareil": demande["code_appareil"]}).json()["jeton"]
    entete = {"Authorization": f"Bearer {jeton}"}

    assert client.get(route, headers=entete).json() == {
        "etat": "aucune", "en_attente": False, "resultat": None, "titre": None, "serveur": None, "salon": None}
    for faux in ({"type": "game", "id": "1"}, {"type": "movie", "id": "x"}, {"type": "movie", "id": "1", "autre": 1}):
        assert client.put(route, headers=entete, json=faux).status_code == 422
    r = client.put(route, headers=entete, json={"type": "movie", "id": "603", "titre": "  Matrix  "})
    assert r.status_code == 202 and r.json()["etat"] == "film" and r.json()["en_attente"] and r.json()["titre"] == "Matrix"
    r = client.delete(route, headers=entete)
    assert r.status_code == 202 and r.json()["etat"] == "fin" and r.json()["titre"] is None


def test_le_bot_relaie_au_salon_vocal(tmp_path):
    async def essai() -> None:
        preparer(tmp_path / "carnet.db")
        base = await Database.ouvrir(tmp_path / "carnet.db")
        carnet = Carnet(base)
        film = MediaHit("tmdb", "603", "movie", "Matrix", "Wachowski", 1999)
        liens, fiches, retraits = [], [], []
        salon = SimpleNamespace(id=SALON, name="Ciné")
        guild = SimpleNamespace(id=G1, name="Les amis", get_channel={SALON: salon}.get)
        membre = SimpleNamespace(id=ALICE, guild=guild, voice=SimpleNamespace(self_stream=True, channel=salon))

        async def lookup(source_id, kind):
            return [film] if source_id == "603" else []

        async def set_stream_link(g, uid, hit, **options):
            liens.append((g.id, uid, hit.title, options["channel_id"]))

        async def get_stream_link(g, uid):
            return liens[-1] if liens else None

        async def clear_stream_link(g, uid):
            retraits.append((g.id, uid))

        reviews = SimpleNamespace(carnet=carnet, catalog=SimpleNamespace(tmdb=SimpleNamespace(available=True, lookup=lookup)),
                                  set_stream_link=set_stream_link, get_stream_link=get_stream_link, clear_stream_link=clear_stream_link)
        bot = SimpleNamespace(guilds=[], get_cog={"Reviews": reviews}.get, get_guild={G1: guild}.get, config={})
        hertz = Hertz(bot)  # type: ignore[arg-type]

        async def poster(rv, g, uid, hit, s):
            fiches.append((g.id, hit.title, s))
            return None

        hertz._poster_fiche = poster  # type: ignore[method-assign]
        try:
            # pas encore de Go Live : la demande attend, le bot réessaiera
            await carnet.set_app_stream(ALICE, client="IOCAST", state="film", media_type="movie", source_id="603", title="Matrix")
            hertz._en_live = lambda uid: None  # type: ignore[method-assign]
            for d in await carnet.pending_app_streams():
                await hertz._diffusion_appli(reviews, carnet, d)
            r = await carnet.app_stream(ALICE)
            assert (r["result"], r["handled_at"]) == ("pas_en_live", None) and not liens
            assert hertz.connecte(ALICE)                     # pas de « tu streames quoi ? » pendant ce temps

            # le Go Live commence : titre en statut du salon, fiche dans son tchat
            hertz._en_live = lambda uid: membre  # type: ignore[method-assign]
            for d in await carnet.pending_app_streams():
                await hertz._diffusion_appli(reviews, carnet, d)
            r = await carnet.app_stream(ALICE)
            assert (r["result"], r["guild_name"], r["channel_name"]) == ("lie", "Les amis", "Ciné") and r["handled_at"]
            assert liens == [(G1, ALICE, "Matrix", SALON)] and fiches == [(G1, "Matrix", SALON)]

            # le même film renvoyé (Iocast relancé) : pas de deuxième fiche
            await carnet.set_app_stream(ALICE, client="IOCAST", state="film", media_type="movie", source_id="603")
            for d in await carnet.pending_app_streams():
                await hertz._diffusion_appli(reviews, carnet, d)
            assert len(fiches) == 1

            # un titre inconnu de TMDB
            await carnet.set_app_stream(ALICE, client="IOCAST", state="film", media_type="movie", source_id="999")
            for d in await carnet.pending_app_streams():
                await hertz._diffusion_appli(reviews, carnet, d)
            assert (await carnet.app_stream(ALICE))["result"] == "introuvable"

            # fin de la diffusion : le lien est retiré
            await carnet.set_app_stream(ALICE, client="IOCAST", state="fin")
            for d in await carnet.pending_app_streams():
                await hertz._diffusion_appli(reviews, carnet, d)
            assert (await carnet.app_stream(ALICE))["result"] == "termine"
            assert retraits == [(G1, ALICE)] and not hertz.en_cours and not hertz.connecte(ALICE)
            assert not await carnet.pending_app_streams()
        finally:
            await base.close()

    asyncio.run(essai())
