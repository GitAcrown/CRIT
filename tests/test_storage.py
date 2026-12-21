"""Le bot sur le cœur : les méthodes de StorageMixin tournent sur une vraie base, sans Discord."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core import Carnet, Database
from cogs.reviews.providers import MediaHit
from cogs.reviews.storage import StorageMixin

G1 = 111
ALICE, BOB = 1001, 1002


class FauxCog(StorageMixin):
    def __init__(self, base: Database):
        self.bot = SimpleNamespace(get_cog=lambda nom: None, get_user=lambda uid: None)
        self.base = base
        self.carnet = Carnet(base)
        self._prefs = {}
        self._known_members = set()


def _membre(uid: int, nom: str):
    return SimpleNamespace(id=uid, name=nom, global_name=nom, display_name=nom,
                           display_avatar=SimpleNamespace(url=f"https://cdn/{uid}.png"))


def test_parcours_du_bot(tmp_path):
    async def essai() -> None:
        base = await Database.ouvrir(tmp_path / "carnet.db")
        cog = FauxCog(base)
        membres = {ALICE: _membre(ALICE, "Alice"), BOB: _membre(BOB, "Bob")}
        guild = SimpleNamespace(id=G1, name="Serveur", chunked=True, get_member=membres.get)
        alice, bob = membres[ALICE], membres[BOB]
        matrix = MediaHit("tmdb", "603", "movie", "Matrix", "Wachowski", 1999, genres=["Action"], extra={"runtime": 136})
        portal = MediaHit("steam", "620", "game", "Portal 2", "Valve", 2011)
        try:
            # Notes
            created, award = await cog.upsert_review(guild, alice, matrix, 9.0, "  Culte.  ", "2026-09-03")
            assert created and award.gained > 0
            created, _ = await cog.upsert_review(guild, alice, matrix, 8, "Culte.", "", spoiler=True)
            assert not created
            await cog.upsert_review(guild, bob, matrix, 6, "", "ongoing")
            media_id = await cog.lookup_media_id(guild, matrix)
            assert await cog.get_review(guild, ALICE, media_id) == {
                "rating": 8.0, "comment": "Culte.", "updated_at": (await cog.carnet.review_row(ALICE, media_id))["updated_at"],
                "experienced_at": "", "spoiler": True,
            }
            assert await cog.media_stats(guild, media_id) == (7.0, 2)
            assert {int(r["user_id"]) for r in await cog.list_reviews(guild, media_id)} == {ALICE, BOB}
            journal = await cog.load_journal(guild, ALICE)
            assert [h.title for h, _ in journal] == ["Matrix"] and journal[0][0].extra == {"runtime": 136}
            assert await cog.rated_on_server(guild, matrix.identity)
            assert await cog.counts(guild) == (2, 1)
            assert [h.title for h, *_ in await cog.load_catalog(guild, query="matr")] == ["Matrix"]
            assert await cog.get_profile_xp(guild, ALICE) > 0
            assert set(await cog.get_titles(guild, [ALICE, BOB])) == {ALICE, BOB}

            # Signets : noter l'œuvre retire le signet
            await cog.add_watchlist(guild, BOB, portal)
            assert [h.title for h, _ in await cog.load_watchlist(guild, BOB)] == ["Portal 2"]
            await cog.upsert_review(guild, bob, portal, 10, "")
            assert await cog.load_watchlist(guild, BOB) == []

            # Préférences et skins
            prefs = await cog.set_user_prefs(guild, ALICE, default_date="today", unlocked_skins={"coeurs"})
            assert prefs.default_date == "today" and prefs.unlocked_skins == frozenset({"coeurs"})
            cog._prefs.clear()
            relu = await cog.get_user_prefs(guild, ALICE)
            assert relu.default_date == "today" and relu.unlocked_skins == frozenset({"coeurs"})
            await cog.star_skin_for(guild, ALICE)

            # Favoris
            await cog.set_favorites(ALICE, [media_id, media_id])
            assert await cog.load_favorite_ids(ALICE) == [media_id]

            # Listes communes
            liste = await cog.create_shared_list(guild, ALICE, " À voir ", "", "movie")
            assert liste["title"] == "À voir" and liste["edit_mode"] == "owner"
            assert await cog.add_shared_list_item(guild, liste["id"], ALICE, matrix) is None
            assert await cog.add_shared_list_item(guild, liste["id"], ALICE, matrix) == "Cette œuvre est déjà dans la liste."
            assert "n'accepte que" in (await cog.add_shared_list_item(guild, liste["id"], ALICE, portal) or "")
            await cog.update_shared_list(guild, liste["id"], edit_mode="members")
            await cog.set_shared_list_editors(guild, liste["id"], [BOB, BOB])
            assert await cog.load_shared_list_editors(guild, liste["id"]) == [BOB]
            assert [r["id"] for r in await cog.writable_shared_lists(guild, BOB)] == [liste["id"]]
            assert await cog.shared_lists_with_media(media_id, [liste["id"]]) == {liste["id"]}
            assert [h.title for h, _ in await cog.load_shared_list_items(guild, liste["id"])] == ["Matrix"]
            await cog.delete_shared_list(guild, liste["id"])
            assert await cog.load_shared_lists(guild) == []

            # Réglages du serveur
            await cog.set_announce_route(guild, "movie", 42)
            await cog.set_announce_route(guild, "all", 43)
            await cog.set_announce_route(guild, "podcast", 44)  # ignoré
            assert await cog.get_announce_route_ids(guild) == {"movie": 42, "all": 43}
            await cog.set_announce_route(guild, "movie", None)
            assert await cog.get_announce_route_ids(guild) == {"all": 43}

            # Recommandations et affinités (peu de données : listes vides, sans erreur)
            await cog.also_liked(guild, media_id, viewer_id=ALICE)
            await cog.also_liked_similar(guild, media_id)
            await cog.load_for_you(guild, ALICE)
            await cog.list_affinities(guild, ALICE)
            assert (await cog.get_affinity(guild, ALICE, BOB)).overlap == 1
            await cog.load_wrapped_rows(guild, ALICE)
            await cog.load_quests(ALICE)

            # Membres : la synchro garde les noms pour l'API
            await cog.sync_members(guild)
            noms = await cog.carnet.users([ALICE, BOB])
            assert {u: r["name"] for u, r in noms.items()} == {ALICE: "Alice", BOB: "Bob"}

            await cog.delete_review(guild, BOB, matrix)
            assert await cog.media_stats(guild, media_id) == (8.0, 1)
            await asyncio.sleep(0)  # laisse finir la notification des signets
        finally:
            await base.close()

    asyncio.run(essai())


def test_commentaire_limite_fixe(tmp_path):
    """280 caractères partout, sans réglage par serveur."""
    async def essai() -> None:
        base = await Database.ouvrir(tmp_path / "carnet.db")
        cog = FauxCog(base)
        guild = SimpleNamespace(id=G1, name="Serveur", chunked=True, get_member={}.get)
        film = MediaHit("tmdb", "550", "movie", "Fight Club", "David Fincher", 1999)
        try:
            await cog.upsert_review(guild, _membre(ALICE, "Alice"), film, 7, "x" * 400)
            media_id = await cog.lookup_media_id(guild, film)
            assert len((await cog.carnet.review_row(ALICE, media_id))["comment"]) == 280
        finally:
            await base.close()

    asyncio.run(essai())
