"""Schéma : base neuve, reprise de l'ancienne base, contraintes."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from core import Database
from core.schema import VERSION, preparer

from .ancien_schema import ANCIEN_SCHEMA

G1, G2 = 1282288378213171297, 328632789836496897
U1, U2 = 172376505354158080, 165527189486305280


def _ancienne_base(chemin) -> None:
    conn = sqlite3.connect(chemin)
    for sql in ANCIEN_SCHEMA:
        conn.execute(sql)
    conn.executemany(
        """INSERT INTO media (id, source, source_id, media_type, title, subtitle, year, poster_url, url, extra_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "tmdb", "603", "movie", "Matrix", "Wachowski", 1999, "https://img/1.jpg", "", '{"runtime": 136}'),
            (2, "steam", "620", "game", "Portal 2", "Valve", 2011, None, "https://store/620", "pas du json"),
            (3, "tmdb", "999", "movie", "Supprimé", "", None, None, None, "{}"),
        ],
    )
    conn.execute("DELETE FROM media WHERE id=3")  # le compteur AUTOINCREMENT reste à 3
    conn.executemany(
        """INSERT INTO reviews (user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (U1, 1, 7.0, "Culte.", "2026-09-03", 0, 100, 200),
            (U2, 1, 3.4, "", "12/03/2024", 5, 150, 140),
            (U1, 2, 9.0, "", "ongoing", 1, 300, 300),
        ],
    )
    conn.execute("INSERT INTO watchlist (user_id, media_id, added_at) VALUES (?, ?, ?)", (U2, 2, 10))
    conn.executemany("INSERT INTO favorites (user_id, slot, media_id) VALUES (?, ?, ?)", [(U1, 1, 1), (U1, 2, 1)])
    conn.executemany("INSERT INTO members (guild_id, user_id) VALUES (?, ?)", [(G1, U1), (G1, U2), (G2, U1)])
    conn.execute("INSERT INTO profiles (user_id, xp) VALUES (?, ?)", (U1, 1402))
    conn.execute(
        "INSERT INTO preferences (user_id, default_date, unlocked_skins) VALUES (?, ?, ?)",
        (U1, "today", "coeurs,fleurs, coeurs"),
    )
    conn.executemany(
        "INSERT INTO guild_settings (guild_id, key, value) VALUES (?, ?, ?)",
        [
            (G1, "AnnounceChannelsByType", json.dumps({"movie": 11, "tv": 0, "inconnu": 12})),
            (G1, "MaxCommentLength", "280"),
            (G2, "AnnounceChannelID", "561605714322128927"),
            (G2, "MaxCommentLength", "0"),
        ],
    )
    conn.execute(
        """INSERT INTO shared_lists (id, guild_id, owner_id, title, edit_mode, allowed_types, created_at)
           VALUES (1, ?, ?, 'Trucs à streamer', 'public', 'movie,tv', 5)""",
        (G1, U1),
    )
    conn.execute("INSERT INTO shared_list_items (list_id, media_id, added_by, added_at) VALUES (1, 1, ?, 6)", (U2,))
    conn.execute("INSERT INTO meta (key, value) VALUES ('skins_grandfather_v1', '1')")
    conn.commit()
    conn.close()


def test_base_neuve(tmp_path):
    chemin = tmp_path / "carnet.db"
    assert preparer(chemin) == VERSION
    conn = sqlite3.connect(chemin)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"media", "reviews", "users", "guilds", "announce_routes", "unlocked_skins", "api_tokens"} <= tables
    assert "meta" not in tables and "guild_settings" not in tables
    assert not (tmp_path / "sauvegardes").exists()  # rien à sauvegarder


def test_reprise_ancienne_base(tmp_path):
    chemin = tmp_path / "carnet.db"
    _ancienne_base(chemin)
    assert preparer(chemin) == VERSION

    conn = sqlite3.connect(chemin)
    conn.row_factory = sqlite3.Row
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731

    assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION
    assert q("PRAGMA foreign_key_check") == []
    assert not {r[0] for r in q("SELECT name FROM sqlite_master WHERE name LIKE 'ancien_%'")}

    notes = {(r["user_id"], r["media_id"]): r for r in q("SELECT * FROM reviews")}
    assert notes[(U1, 1)]["rating"] == 7 and isinstance(notes[(U1, 1)]["rating"], int)
    assert notes[(U2, 1)]["rating"] == 3
    assert notes[(U1, 1)]["experienced_at"] == "2026-09-03"
    assert notes[(U2, 1)]["experienced_at"] == ""  # format inconnu
    assert notes[(U1, 2)]["experienced_at"] == "ongoing"
    assert notes[(U2, 1)]["spoiler"] == 1
    assert notes[(U2, 1)]["updated_at"] == 150  # jamais avant la création

    medias = {r["id"]: r for r in q("SELECT * FROM media")}
    assert medias[1]["url"] is None and medias[1]["extra_json"] == '{"runtime": 136}'
    assert medias[2]["extra_json"] == "{}"
    assert q("SELECT seq FROM sqlite_sequence WHERE name='media'")[0][0] == 3  # pas de réattribution

    assert [tuple(r) for r in q("SELECT slot, media_id FROM favorites WHERE user_id=?", U1)] == [(1, 1)]
    assert {r["skin"] for r in q("SELECT skin FROM unlocked_skins WHERE user_id=?", U1)} == {"coeurs", "fleurs"}
    assert q("SELECT default_date FROM preferences WHERE user_id=?", U1)[0][0] == "today"

    assert {r["guild_id"]: r["comment_max"] for r in q("SELECT * FROM guilds")} == {G1: 280, G2: None}
    routes = {(r["guild_id"], r["route"]): r["channel_id"] for r in q("SELECT * FROM announce_routes")}
    assert routes == {(G1, "movie"): 11, (G2, "all"): 561605714322128927}

    assert q("SELECT title FROM shared_lists")[0][0] == "Trucs à streamer"
    assert len(q("SELECT * FROM shared_list_items")) == 1
    assert len(q("SELECT * FROM members")) == 3
    # v2 : chaque membre Discord connu a son compte, d'identifiant égal à son identifiant Discord
    assert {(r["provider"], r["subject"], r["user_id"]) for r in q("SELECT * FROM identities")} == {
        ("discord", str(U1), U1), ("discord", str(U2), U2),
    }
    conn.close()

    sauvegardes = list((tmp_path / "sauvegardes").glob("carnet-v0-*.db"))
    assert len(sauvegardes) == 1
    ancienne = sqlite3.connect(sauvegardes[0])
    assert ancienne.execute("SELECT COUNT(*) FROM guild_settings").fetchone()[0] == 4
    ancienne.close()

    assert preparer(chemin) == VERSION  # rouvrir ne refait rien
    assert len(list((tmp_path / "sauvegardes").glob("*.db"))) == 1


def test_contraintes(tmp_path):
    async def essai() -> None:
        db = await Database.ouvrir(tmp_path / "carnet.db")
        try:
            media_id = await db.execute(
                "INSERT INTO media (source, source_id, media_type, title) VALUES ('tmdb', '1', 'movie', 'A')"
            )
            ok = "INSERT INTO reviews (user_id, media_id, rating, created_at, updated_at) VALUES (1, ?, ?, 0, 0)"
            await db.execute(ok, media_id, 8.0)  # 8.0 devient l'entier 8
            row = await db.fetchone("SELECT rating, typeof(rating) AS t FROM reviews")
            assert (row["rating"], row["t"]) == (8, "integer")
            for sql, args in [
                ("INSERT INTO reviews (user_id, media_id, rating, created_at, updated_at) VALUES (2, ?, 11, 0, 0)", (media_id,)),
                ("INSERT INTO reviews (user_id, media_id, rating, created_at, updated_at) VALUES (2, ?, 7.5, 0, 0)", (media_id,)),
                ("INSERT INTO reviews (user_id, media_id, rating, created_at, updated_at) VALUES (2, 999, 5, 0, 0)", ()),
                ("INSERT INTO media (source, source_id, media_type, title) VALUES ('tmdb', '2', 'film', 'B')", ()),
                ("INSERT INTO media (source, source_id, media_type, title, extra_json) VALUES ('t', '3', 'tv', 'C', '{')", ()),
                ("INSERT INTO preferences (user_id, default_date) VALUES (1, 'demain')", ()),
                ("INSERT INTO announce_routes (guild_id, route, channel_id) VALUES (1, 'podcast', 5)", ()),
            ]:
                with pytest.raises(sqlite3.IntegrityError):
                    await db.execute(sql, *args)
                await db.rollback()

            liste = await db.execute(
                "INSERT INTO shared_lists (guild_id, owner_id, title, created_at) VALUES (1, 1, 'L', 0)"
            )
            await db.execute(
                "INSERT INTO shared_list_items (list_id, media_id, added_by, added_at) VALUES (?, ?, 1, 0)",
                liste,
                media_id,
            )
            await db.execute("DELETE FROM shared_lists WHERE id=?", liste)
            assert await db.fetchone("SELECT 1 FROM shared_list_items") is None  # suppression en cascade
        finally:
            await db.close()

    asyncio.run(essai())


def test_base_plus_recente_refusee(tmp_path):
    chemin = tmp_path / "carnet.db"
    preparer(chemin)
    conn = sqlite3.connect(chemin)
    conn.execute(f"PRAGMA user_version={VERSION + 1}")
    conn.close()
    with pytest.raises(RuntimeError):
        preparer(chemin)
