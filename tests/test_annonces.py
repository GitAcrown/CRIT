"""Notes écrites par une application (Iocast…) : annoncées par le bot, avec leur provenance."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core import Carnet, Database
from cogs.reviews.providers import MediaHit
from cogs.reviews.reviews import Reviews
from cogs.reviews.ui.fiche import announce_footer_line

G1, G2, G3 = 111, 222, 333
ALICE = 1001


def test_ligne_du_bas():
    film = MediaHit("tmdb", "1", "movie", "Armageddon Time", "James Gray", 2022,
                    url="https://www.themoviedb.org/movie/1", genres=["Crime", "Drame", "Thriller"])
    sur_discord = announce_footer_line(film)
    assert sur_discord == "James Gray  ·  Crime, Drame, Thriller  ·  [TMDB](https://www.themoviedb.org/movie/1)"
    assert announce_footer_line(film, "IOCAST") == sur_discord + "  ·  **depuis IOCAST**"
    nu = MediaHit("tmdb", "2", "movie", "Sans rien", "", None)
    assert announce_footer_line(nu, "IOCAST") == "**depuis IOCAST**"


def test_annonce_sur_les_serveurs_du_membre(tmp_path):
    async def essai() -> None:
        base = await Database.ouvrir(tmp_path / "carnet.db")
        carnet = Carnet(base)
        try:
            await base.execute(
                """INSERT INTO media (id, source, source_id, media_type, title, subtitle, genres)
                   VALUES (1, 'tmdb', '1', 'movie', 'Armageddon Time', 'James Gray', 'Crime|Drame')"""
            )
            await base.execute(
                """INSERT INTO reviews (user_id, media_id, rating, comment, spoiler, created_at, updated_at)
                   VALUES (?, 1, 8, 'Beau.', 1, 0, 0)""", ALICE,
            )
            for guild_id in (G1, G2, G3):
                await carnet.remember_member(guild_id, ALICE)
            await carnet.queue_review_announce(ALICE, 1, client="IOCAST", updated=True)

            alice = SimpleNamespace(id=ALICE)
            guilds = {  # G2 : Alice est partie ; G3 : le bot n'y est plus
                G1: SimpleNamespace(id=G1, get_member={ALICE: alice}.get),
                G2: SimpleNamespace(id=G2, get_member={}.get),
            }
            annonces = []

            async def announce_review(guild, user, hit, rating, comment, **options):
                annonces.append((guild.id, user.id, hit.title, rating, comment, options))

            cog = SimpleNamespace(carnet=carnet, bot=SimpleNamespace(get_guild=guilds.get),
                                  announce_review=announce_review)
            for event in await carnet.take_review_announces():
                await Reviews._announce_app_review(cog, event)  # type: ignore[arg-type]
            assert annonces == [(G1, ALICE, "Armageddon Time", 8.0, "Beau.", {
                "updated": True, "experienced_at": "", "spoiler": True, "via": "IOCAST",
            })]
            assert await carnet.take_review_announces() == []

            # Bot arrêté plus d'une heure : l'annonce est abandonnée, pas postée en retard.
            await carnet.queue_review_announce(ALICE, 1, client="IOCAST", updated=True)
            await base.execute("UPDATE review_announces SET created_at=created_at-7200 WHERE handled_at IS NULL")
            assert await carnet.take_review_announces() == []
        finally:
            await base.close()

    asyncio.run(essai())
