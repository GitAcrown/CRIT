"""Requêtes du carnet, sans Discord : tout ce que le bot et l'API lisent ou écrivent.

Les serveurs et les membres sont de simples identifiants. Les lignes renvoyées sont des
`aiosqlite.Row` (accès par nom de colonne) : à chaque client de les présenter.

Notes, XP, signets, favoris et préférences appartiennent au membre et le suivent partout.
Les vues « serveur » (catalogue, moyennes, critiques d'une œuvre, recommandations) ne
comptent que les membres présents sur ce serveur, via la table `members`.
"""

from __future__ import annotations

import json
import time
from typing import Any, Iterable

from .db import Database

# Longueur max. d'un commentaire, la même partout (Discord, Iocast, API). La colonne
# `guilds.comment_max` des anciennes versions n'est plus lue.
COMMENT_MAX = 280

MEDIA_COLUMNS = (
    "m.source, m.source_id, m.media_type, m.title, m.subtitle, m.year,"
    " m.poster_url, m.url, m.overview, m.genres, m.extra_json"
)
# Restreint une requête aux membres présents sur le serveur (paramètre : guild_id).
ON_SERVER = "JOIN members gm ON gm.user_id = {}.user_id AND gm.guild_id = ?"

PREF_COLUMNS = (
    "default_date", "default_list_edit", "default_search_type", "announce_notes", "stream_remind",
    "stream_voice_status", "star_skin", "bookmark_notify",
)


def _marks(values: Iterable[Any]) -> str:
    return ",".join("?" for _ in values)


class Carnet:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------
    # Membres
    # ------------------------------------------------------------------

    async def remember_member(self, guild_id: int, user_id: int) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO members (guild_id, user_id) VALUES (?, ?)", guild_id, user_id, commit=False
        )
        await self.db.execute(
            "INSERT OR IGNORE INTO identities (provider, subject, user_id, created_at) VALUES ('discord', ?, ?, ?)",
            str(user_id),
            user_id,
            int(time.time()),
        )

    async def forget_member(self, guild_id: int, user_id: int) -> None:
        await self.db.execute("DELETE FROM members WHERE guild_id=? AND user_id=?", guild_id, user_id)

    async def has_carnet(self, user_id: int) -> bool:
        row = await self.db.fetchone(
            """SELECT 1 AS n FROM reviews WHERE user_id=?
               UNION ALL SELECT 1 FROM watchlist WHERE user_id=? LIMIT 1""",
            user_id,
            user_id,
        )
        return row is not None

    async def carnet_user_ids(self) -> list[int]:
        """Tous les membres qui ont un carnet (une note, un signet ou de l'XP)."""
        rows = await self.db.fetchall(
            "SELECT user_id FROM reviews UNION SELECT user_id FROM watchlist UNION SELECT user_id FROM profiles"
        )
        return [int(row["user_id"]) for row in rows]

    async def replace_guild_members(self, guild_id: int, user_ids: Iterable[int]) -> None:
        async with self.db.transaction():
            await self.db.execute("DELETE FROM members WHERE guild_id=?", guild_id, commit=False)
            await self.db.executemany(
                "INSERT INTO members (guild_id, user_id) VALUES (?, ?)",
                [(guild_id, user_id) for user_id in user_ids],
                commit=False,
            )

    async def guild_ids_of(self, user_id: int) -> list[int]:
        rows = await self.db.fetchall("SELECT guild_id FROM members WHERE user_id=?", user_id)
        return [int(row["guild_id"]) for row in rows]

    async def save_guild_name(self, guild_id: int, name: str) -> None:
        await self.db.execute(
            """INSERT INTO guilds (guild_id, name) VALUES (?, ?)
               ON CONFLICT(guild_id) DO UPDATE SET name=excluded.name
               WHERE guilds.name IS NOT excluded.name""",
            guild_id, name,
        )

    async def guild_names_of(self, user_id: int) -> dict[str, str]:
        rows = await self.db.fetchall(
            """SELECT g.guild_id, g.name FROM members m JOIN guilds g ON m.guild_id=g.guild_id
               WHERE m.user_id=? AND g.name IS NOT NULL""",
            user_id,
        )
        return {str(row["guild_id"]): row["name"] for row in rows}

    # -- annonces des notes écrites hors de Discord ------------------------------------------

    async def queue_review_announce(self, user_id: int, media_id: int, *, client: str, updated: bool) -> None:
        """Demande au bot d'annoncer une note écrite par une application (Iocast…)."""
        await self.db.execute(
            """INSERT INTO review_announces (user_id, media_id, client, updated, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            user_id, media_id, client, int(updated), int(time.time()),
        )

    async def take_review_announces(self) -> list[Any]:
        """Notes d'applications en attente, marquées prises aussitôt (une seule tentative).
        Le bot décide de l'annonce selon leur âge (`created_at`)."""
        rows = await self.db.fetchall(
            "SELECT * FROM review_announces WHERE handled_at IS NULL ORDER BY id"
        )
        if not rows:
            return []
        await self.db.execute(
            f"UPDATE review_announces SET handled_at=? WHERE id IN ({','.join('?' * len(rows))})",
            int(time.time()), *(int(r["id"]) for r in rows),
        )
        return rows

    # -- diffusions des applications (Iocast…) sur le Go Live du membre ----------------------

    async def set_app_stream(self, user_id: int, *, client: str, state: str, media_type: str | None = None,
                             source_id: str | None = None, title: str | None = None) -> int:
        """Ce que l'application diffuse maintenant (state 'film'), ou la fin ('fin'). Remplace la demande
        précédente du membre ; le bot la reprend. Renvoie l'horodatage de la demande (ms)."""
        demande = time.time_ns() // 1_000_000
        await self.db.execute(
            """INSERT INTO app_streams (user_id, client, state, media_type, source_id, title, requested_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET client=excluded.client, state=excluded.state,
                   media_type=excluded.media_type, source_id=excluded.source_id, title=excluded.title,
                   requested_at=excluded.requested_at, handled_at=NULL, result=NULL, guild_name=NULL, channel_name=NULL""",
            user_id, client, state, media_type, source_id, title, demande,
        )
        return demande

    async def app_stream(self, user_id: int) -> Any:
        return await self.db.fetchone("SELECT * FROM app_streams WHERE user_id=?", user_id)

    async def pending_app_streams(self) -> list[Any]:
        """Les demandes que le bot n'a pas encore menées à bout (il les reprend toutes les 5 s)."""
        return await self.db.fetchall("SELECT * FROM app_streams WHERE handled_at IS NULL ORDER BY requested_at")

    async def report_app_stream(self, user_id: int, requested_at: int, result: str, *, guild_name: str | None = None,
                                channel_name: str | None = None, done: bool = True) -> None:
        """Le résultat d'une demande, sans écraser une demande plus récente arrivée entre-temps."""
        await self.db.execute(
            """UPDATE app_streams SET result=?, guild_name=?, channel_name=?, handled_at=?
               WHERE user_id=? AND requested_at=?""",
            result, guild_name, channel_name, int(time.time()) if done else None, user_id, requested_at,
        )

    async def other_reviews_count(self, media_id: int, user_id: int) -> int:
        """Combien d'autres membres ont noté l'œuvre (0 : ce membre est le pionnier)."""
        row = await self.db.fetchone(
            "SELECT COUNT(*) AS n FROM reviews WHERE media_id=? AND user_id<>?", media_id, user_id
        )
        return int(row["n"]) if row else 0

    async def share_a_guild(self, left_id: int, right_id: int) -> bool:
        row = await self.db.fetchone(
            """SELECT 1 FROM members a JOIN members b ON a.guild_id = b.guild_id
               WHERE a.user_id=? AND b.user_id=? LIMIT 1""",
            left_id,
            right_id,
        )
        return row is not None

    async def is_member(self, guild_id: int, user_id: int) -> bool:
        row = await self.db.fetchone("SELECT 1 FROM members WHERE guild_id=? AND user_id=?", guild_id, user_id)
        return row is not None

    async def guild_member_ids(self, guild_id: int) -> list[int]:
        rows = await self.db.fetchall("SELECT user_id FROM members WHERE guild_id=? ORDER BY user_id", guild_id)
        return [int(row["user_id"]) for row in rows]

    async def save_users(self, users: Iterable[tuple[int, str, str | None]]) -> None:
        """Noms et avatars Discord (user_id, nom, url de l'avatar)."""
        now = int(time.time())
        liste = list(users)
        await self.db.executemany(
            """INSERT INTO users (user_id, name, avatar_url, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 name=excluded.name, avatar_url=excluded.avatar_url, updated_at=excluded.updated_at
               WHERE users.name IS NOT excluded.name OR users.avatar_url IS NOT excluded.avatar_url""",
            [(user_id, name, avatar, now) for user_id, name, avatar in liste],
            commit=False,
        )
        # Un membre Discord a un compte CRIT dont l'identifiant est le sien.
        await self.db.executemany(
            "INSERT OR IGNORE INTO identities (provider, subject, user_id, created_at) VALUES ('discord', ?, ?, ?)",
            [(str(user_id), user_id, now) for user_id, _name, _avatar in liste],
        )

    async def users(self, user_ids: Iterable[int]) -> dict[int, Any]:
        ids = list(dict.fromkeys(int(u) for u in user_ids))
        if not ids:
            return {}
        rows = await self.db.fetchall(f"SELECT * FROM users WHERE user_id IN ({_marks(ids)})", *ids)
        return {int(row["user_id"]): row for row in rows}

    # ------------------------------------------------------------------
    # Réglages du serveur
    # ------------------------------------------------------------------


    async def announce_routes(self, guild_id: int) -> dict[str, int]:
        rows = await self.db.fetchall("SELECT route, channel_id FROM announce_routes WHERE guild_id=?", guild_id)
        return {str(row["route"]): int(row["channel_id"]) for row in rows}

    async def set_announce_route(self, guild_id: int, route: str, channel_id: int | None) -> None:
        if channel_id:
            await self.db.execute(
                """INSERT INTO announce_routes (guild_id, route, channel_id) VALUES (?, ?, ?)
                   ON CONFLICT(guild_id, route) DO UPDATE SET channel_id=excluded.channel_id""",
                guild_id,
                route,
                int(channel_id),
            )
        else:
            await self.db.execute("DELETE FROM announce_routes WHERE guild_id=? AND route=?", guild_id, route)

    # ------------------------------------------------------------------
    # Préférences (par membre, communes à tous les serveurs)
    # ------------------------------------------------------------------

    async def prefs_row(self, user_id: int) -> Any | None:
        """Préférences, avec `unlocked_skins` en liste séparée par des virgules ; None si jamais réglées."""
        return await self.db.fetchone(
            """SELECT p.*, (SELECT group_concat(skin, ',') FROM unlocked_skins s WHERE s.user_id = ?) AS unlocked_skins
               FROM preferences p WHERE p.user_id=?""",
            user_id,
            user_id,
        )

    async def unlocked_skins(self, user_id: int) -> set[str]:
        rows = await self.db.fetchall("SELECT skin FROM unlocked_skins WHERE user_id=?", user_id)
        return {str(row["skin"]) for row in rows}

    async def save_prefs(self, user_id: int, values: dict[str, Any], skins: Iterable[str]) -> None:
        """Toutes les préférences (colonnes de PREF_COLUMNS) et la collection complète de skins."""
        async with self.db.transaction():
            await self.db.execute(
                f"""INSERT OR REPLACE INTO preferences (user_id, {", ".join(PREF_COLUMNS)})
                    VALUES (?, {_marks(PREF_COLUMNS)})""",
                user_id,
                *(values[column] for column in PREF_COLUMNS),
                commit=False,
            )
            await self.db.execute("DELETE FROM unlocked_skins WHERE user_id=?", user_id, commit=False)
            await self.db.executemany(
                "INSERT INTO unlocked_skins (user_id, skin) VALUES (?, ?)",
                [(user_id, skin) for skin in sorted(set(skins))],
                commit=False,
            )

    # ------------------------------------------------------------------
    # XP / profil
    # ------------------------------------------------------------------

    async def profile_row(self, user_id: int) -> Any | None:
        return await self.db.fetchone("SELECT * FROM profiles WHERE user_id=?", user_id)

    async def xp(self, user_id: int) -> int:
        row = await self.db.fetchone("SELECT xp FROM profiles WHERE user_id=?", user_id)
        return int(row["xp"]) if row else 0

    async def xp_many(self, user_ids: Iterable[int]) -> dict[int, int]:
        ids = list(dict.fromkeys(int(u) for u in user_ids))
        if not ids:
            return {}
        rows = await self.db.fetchall(f"SELECT user_id, xp FROM profiles WHERE user_id IN ({_marks(ids)})", *ids)
        return {int(row["user_id"]): int(row["xp"]) for row in rows}

    async def save_profile(
        self, user_id: int, *, xp: int, daily_xp: int, daily_date: str, daily_awards: int, last_level: int
    ) -> None:
        await self.db.execute(
            """INSERT INTO profiles (user_id, xp, daily_xp, daily_date, daily_awards, last_level)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 xp=excluded.xp, daily_xp=excluded.daily_xp, daily_date=excluded.daily_date,
                 daily_awards=excluded.daily_awards, last_level=excluded.last_level""",
            user_id,
            xp,
            daily_xp,
            daily_date,
            daily_awards,
            last_level,
        )

    async def review_counts(self, user_id: int) -> Any:
        """Nombre de notes, de commentaires et de signets du membre."""
        return await self.db.fetchone(
            """SELECT (SELECT COUNT(*) FROM reviews WHERE user_id=?) AS reviews,
                      (SELECT COUNT(*) FROM reviews WHERE user_id=? AND comment != '') AS comments,
                      (SELECT COUNT(*) FROM watchlist WHERE user_id=?) AS bookmarks""",
            user_id,
            user_id,
            user_id,
        )

    # ------------------------------------------------------------------
    # Affinités
    # ------------------------------------------------------------------

    async def affinity_rows(self, guild_id: int, user_id: int) -> list[Any]:
        """Œuvres notées à la fois par user_id et par chaque autre membre du serveur."""
        return await self.db.fetchall(
            f"""SELECT r2.user_id AS other_id, r1.rating AS left_rating, r2.rating AS right_rating,
                       m.title, m.year
                FROM reviews r1
                JOIN reviews r2 ON r1.media_id = r2.media_id AND r2.user_id != r1.user_id
                {ON_SERVER.format("r2")}
                JOIN media m ON m.id = r1.media_id
                WHERE r1.user_id=?""",
            guild_id,
            user_id,
        )

    async def pair_rows(self, left_id: int, right_id: int) -> list[Any]:
        return await self.db.fetchall(
            """SELECT r1.rating AS left_rating, r2.rating AS right_rating, m.title, m.year
               FROM reviews r1
               JOIN reviews r2 ON r1.media_id = r2.media_id AND r2.user_id=?
               JOIN media m ON m.id = r1.media_id
               WHERE r1.user_id=?""",
            right_id,
            left_id,
        )

    # ------------------------------------------------------------------
    # Signets et favoris
    # ------------------------------------------------------------------

    async def add_watchlist(self, user_id: int, media_id: int) -> None:
        await self.db.execute(
            """INSERT INTO watchlist (user_id, media_id, added_at) VALUES (?, ?, ?)
               ON CONFLICT(user_id, media_id) DO UPDATE SET added_at=excluded.added_at""",
            user_id,
            media_id,
            int(time.time()),
        )

    async def remove_watchlist(self, user_id: int, media_id: int, *, commit: bool = True) -> None:
        await self.db.execute(
            "DELETE FROM watchlist WHERE user_id=? AND media_id=?", user_id, media_id, commit=commit
        )

    async def is_on_watchlist(self, user_id: int, media_id: int) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 AS n FROM watchlist WHERE user_id=? AND media_id=?", user_id, media_id
        )
        return row is not None

    async def watchlist_rows(self, user_id: int) -> list[Any]:
        return await self.db.fetchall(
            f"""SELECT w.*, {MEDIA_COLUMNS}
                FROM watchlist w JOIN media m ON m.id = w.media_id
                WHERE w.user_id=?
                ORDER BY w.added_at DESC""",
            user_id,
        )

    async def watchers(self, guild_id: int, media_id: int, *, except_id: int) -> list[int]:
        """Membres du serveur qui ont l'œuvre en signet."""
        rows = await self.db.fetchall(
            f"""SELECT w.user_id FROM watchlist w {ON_SERVER.format("w")}
                WHERE w.media_id=? AND w.user_id!=?""",
            guild_id,
            media_id,
            except_id,
        )
        return [int(row["user_id"]) for row in rows]

    async def favorite_ids(self, user_id: int) -> list[int]:
        rows = await self.db.fetchall("SELECT media_id FROM favorites WHERE user_id=? ORDER BY slot", user_id)
        return [int(row["media_id"]) for row in rows]

    async def set_favorites(self, user_id: int, media_ids: list[int]) -> None:
        unique = list(dict.fromkeys(media_ids))[:6]
        async with self.db.transaction():
            await self.db.execute("DELETE FROM favorites WHERE user_id=?", user_id, commit=False)
            await self.db.executemany(
                "INSERT INTO favorites (user_id, slot, media_id) VALUES (?, ?, ?)",
                [(user_id, slot, media_id) for slot, media_id in enumerate(unique, start=1)],
                commit=False,
            )

    # ------------------------------------------------------------------
    # Listes communes (propres au serveur)
    # ------------------------------------------------------------------

    async def list_rows(self, guild_id: int) -> list[Any]:
        return await self.db.fetchall(
            """SELECT l.*, COUNT(i.media_id) AS item_count
               FROM shared_lists l
               LEFT JOIN shared_list_items i ON i.list_id = l.id
               WHERE l.guild_id=?
               GROUP BY l.id
               ORDER BY l.created_at DESC""",
            guild_id,
        )

    async def list_row(self, guild_id: int, list_id: int) -> Any | None:
        return await self.db.fetchone(
            """SELECT l.*, COUNT(i.media_id) AS item_count
               FROM shared_lists l
               LEFT JOIN shared_list_items i ON i.list_id = l.id
               WHERE l.id=? AND l.guild_id=?
               GROUP BY l.id""",
            list_id,
            guild_id,
        )

    async def count_owned_lists(self, guild_id: int, user_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT COUNT(*) AS n FROM shared_lists WHERE guild_id=? AND owner_id=?", guild_id, user_id
        )
        return int(row["n"]) if row else 0

    async def create_list(
        self, guild_id: int, owner_id: int, title: str, description: str, edit_mode: str, allowed_types: str
    ) -> int:
        return await self.db.execute(
            """INSERT INTO shared_lists (guild_id, owner_id, title, description, edit_mode, allowed_types, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            guild_id,
            owner_id,
            title,
            description,
            edit_mode,
            allowed_types,
            int(time.time()),
        )

    async def update_list(
        self, list_id: int, *, title: str, description: str, edit_mode: str, allowed_types: str
    ) -> None:
        await self.db.execute(
            "UPDATE shared_lists SET title=?, description=?, edit_mode=?, allowed_types=? WHERE id=?",
            title,
            description,
            edit_mode,
            allowed_types,
            list_id,
        )

    async def delete_list(self, list_id: int) -> None:
        """Les éditeurs et les œuvres de la liste partent avec (clés étrangères)."""
        await self.db.execute("DELETE FROM shared_lists WHERE id=?", list_id)

    async def list_editor_ids(self, list_id: int) -> list[int]:
        rows = await self.db.fetchall("SELECT user_id FROM shared_list_editors WHERE list_id=?", list_id)
        return [int(row["user_id"]) for row in rows]

    async def set_list_editors(self, list_id: int, user_ids: list[int]) -> None:
        async with self.db.transaction():
            await self.db.execute("DELETE FROM shared_list_editors WHERE list_id=?", list_id, commit=False)
            await self.db.executemany(
                "INSERT INTO shared_list_editors (list_id, user_id) VALUES (?, ?)",
                [(list_id, user_id) for user_id in user_ids],
                commit=False,
            )

    async def list_item_rows(self, list_id: int) -> list[Any]:
        return await self.db.fetchall(
            f"""SELECT i.*, {MEDIA_COLUMNS}
                FROM shared_list_items i JOIN media m ON m.id = i.media_id
                WHERE i.list_id=?
                ORDER BY i.added_at DESC""",
            list_id,
        )

    async def list_has_item(self, list_id: int, media_id: int) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 AS n FROM shared_list_items WHERE list_id=? AND media_id=?", list_id, media_id
        )
        return row is not None

    async def add_list_item(self, list_id: int, media_id: int, user_id: int) -> None:
        await self.db.execute(
            "INSERT INTO shared_list_items (list_id, media_id, added_by, added_at) VALUES (?, ?, ?, ?)",
            list_id,
            media_id,
            user_id,
            int(time.time()),
        )

    async def remove_list_item(self, list_id: int, media_id: int) -> None:
        await self.db.execute("DELETE FROM shared_list_items WHERE list_id=? AND media_id=?", list_id, media_id)

    async def lists_with_media(self, media_id: int, list_ids: list[int]) -> set[int]:
        if not media_id or not list_ids:
            return set()
        rows = await self.db.fetchall(
            f"SELECT list_id FROM shared_list_items WHERE media_id=? AND list_id IN ({_marks(list_ids)})",
            media_id,
            *list_ids,
        )
        return {int(row["list_id"]) for row in rows}

    # ------------------------------------------------------------------
    # Journal, catalogue du serveur et recommandations
    # ------------------------------------------------------------------

    async def journal_rows(
        self, user_id: int, media_type: str = "all", *, limit: int | None = None, offset: int = 0
    ) -> list[Any]:
        sql = f"""SELECT r.*, {MEDIA_COLUMNS}
                  FROM reviews r JOIN media m ON m.id = r.media_id
                  WHERE r.user_id=?"""
        args: list[Any] = [user_id]
        if media_type != "all":
            sql += " AND m.media_type=?"
            args.append(media_type)
        sql += " ORDER BY r.updated_at DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            args.extend([limit, offset])
        return await self.db.fetchall(sql, *args)

    async def count_journal(self, user_id: int, media_type: str = "all") -> int:
        if media_type == "all":
            row = await self.db.fetchone("SELECT COUNT(*) AS n FROM reviews WHERE user_id=?", user_id)
        else:
            row = await self.db.fetchone(
                """SELECT COUNT(*) AS n FROM reviews r JOIN media m ON m.id = r.media_id
                   WHERE r.user_id=? AND m.media_type=?""",
                user_id,
                media_type,
            )
        return int(row["n"]) if row else 0

    async def wrapped_rows(self, guild_id: int, user_id: int) -> list[Any]:
        """Critiques du membre et de tous les membres du serveur ; `on_server` distingue ces derniers."""
        return await self.db.fetchall(
            f"""SELECT r.*, {MEDIA_COLUMNS}, gm.user_id IS NOT NULL AS on_server
                FROM reviews r JOIN media m ON m.id = r.media_id
                LEFT JOIN members gm ON gm.user_id = r.user_id AND gm.guild_id = ?
                WHERE gm.user_id IS NOT NULL OR r.user_id = ?""",
            guild_id,
            user_id,
        )

    async def catalog_rows(
        self,
        guild_id: int,
        *,
        member_id: int | None = None,
        media_type: str = "all",
        min_rating: float | None = None,
    ) -> list[Any]:
        """Œuvres notées sur le serveur : moyenne (`avg_rating`), nombre (`n`), dernière note (`latest`)."""
        sql = f"""SELECT m.*, AVG(r.rating) AS avg_rating, COUNT(r.id) AS n,
                         MAX(r.updated_at) AS latest
                  FROM media m JOIN reviews r ON r.media_id = m.id
                  {ON_SERVER.format("r")}"""
        clauses: list[str] = []
        args: list[Any] = [guild_id]
        if member_id:
            clauses.append("r.user_id=?")
            args.append(member_id)
        if media_type != "all":
            clauses.append("m.media_type=?")
            args.append(media_type)
        if min_rating is not None:
            clauses.append("r.rating>=?")
            args.append(min_rating)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " GROUP BY m.id"
        return await self.db.fetchall(sql, *args)

    async def counts(self, guild_id: int) -> tuple[int, int]:
        """Notes et œuvres notées par les membres de ce serveur."""
        row = await self.db.fetchone(
            f"""SELECT COUNT(*) AS n, COUNT(DISTINCT r.media_id) AS media
                FROM reviews r {ON_SERVER.format("r")}""",
            guild_id,
        )
        return (int(row["n"]), int(row["media"])) if row else (0, 0)

    async def also_liked_rows(
        self, guild_id: int, media_id: int, *, like_rating: int, minimum: int, limit: int, viewer_id: int | None
    ) -> list[Any]:
        """Œuvres aussi notées haut par les membres du serveur qui ont aimé celle-ci."""
        likers = await self.db.fetchall(
            f"""SELECT r.user_id FROM reviews r {ON_SERVER.format("r")}
                WHERE r.media_id=? AND r.rating>=? AND r.user_id!=?""",
            guild_id,
            media_id,
            like_rating,
            viewer_id or 0,
        )
        ids = [int(row["user_id"]) for row in likers]
        if len(ids) < minimum:
            return []
        sql = f"""SELECT {MEDIA_COLUMNS},
                         AVG(r.rating) AS avg_rating, COUNT(DISTINCT r.user_id) AS people
                  FROM reviews r JOIN media m ON m.id = r.media_id
                  WHERE r.rating>=? AND r.media_id!=? AND r.user_id IN ({_marks(ids)})"""
        args: list[Any] = [like_rating, media_id, *ids]
        if viewer_id is not None:
            sql += " AND r.media_id NOT IN (SELECT media_id FROM reviews WHERE user_id=?)"
            args.append(viewer_id)
        sql += """ GROUP BY m.id HAVING COUNT(DISTINCT r.user_id)>=?
                   ORDER BY people DESC, avg_rating DESC LIMIT ?"""
        args.extend([minimum, limit])
        return await self.db.fetchall(sql, *args)

    async def similar_rows(self, guild_id: int, media_id: int) -> list[Any]:
        """Pour chaque membre du serveur qui a noté l'œuvre : ses notes des autres œuvres."""
        return await self.db.fetchall(
            f"""SELECT r1.rating AS left_rating, r2.rating AS right_rating,
                       m.id AS other_media, {MEDIA_COLUMNS}
                FROM reviews r1
                {ON_SERVER.format("r1")}
                JOIN reviews r2 ON r2.user_id = r1.user_id AND r2.media_id != r1.media_id
                JOIN media m ON m.id = r2.media_id
                WHERE r1.media_id=?""",
            guild_id,
            media_id,
        )

    async def likes_something(self, user_id: int, like_rating: int) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 AS n FROM reviews WHERE user_id=? AND rating>=? LIMIT 1", user_id, like_rating
        )
        return row is not None

    async def peer_ids(self, guild_id: int, user_id: int, *, min_overlap: int, max_gap: float) -> list[int]:
        """Membres du serveur aux goûts proches de user_id."""
        rows = await self.db.fetchall(
            f"""SELECT r2.user_id AS other_id
                FROM reviews r1
                JOIN reviews r2 ON r1.media_id = r2.media_id AND r2.user_id != r1.user_id
                {ON_SERVER.format("r2")}
                WHERE r1.user_id=?
                GROUP BY r2.user_id
                HAVING COUNT(*)>=? AND AVG(ABS(r1.rating - r2.rating))<=?""",
            guild_id,
            user_id,
            min_overlap,
            max_gap,
        )
        return [int(row["other_id"]) for row in rows]

    async def liked_by_rows(
        self, peer_ids: list[int], user_id: int, *, like_rating: int, minimum: int, limit: int, media_type: str
    ) -> list[Any]:
        """Œuvres aimées par ces membres et pas encore notées par user_id."""
        sql = f"""SELECT m.id AS media_id, {MEDIA_COLUMNS},
                         AVG(r.rating) AS avg_rating, COUNT(DISTINCT r.user_id) AS people
                  FROM reviews r JOIN media m ON m.id = r.media_id
                  WHERE r.rating>=? AND r.user_id IN ({_marks(peer_ids)})
                    AND r.media_id NOT IN (SELECT media_id FROM reviews WHERE user_id=?)"""
        args: list[Any] = [like_rating, *peer_ids, user_id]
        if media_type != "all":
            sql += " AND m.media_type=?"
            args.append(media_type)
        sql += """ GROUP BY m.id HAVING COUNT(DISTINCT r.user_id)>=?
                   ORDER BY people DESC, avg_rating DESC LIMIT ?"""
        args.extend([minimum, limit])
        return await self.db.fetchall(sql, *args)

    # ------------------------------------------------------------------
    # Œuvres
    # ------------------------------------------------------------------

    async def upsert_media(
        self,
        *,
        source: str,
        source_id: str,
        media_type: str,
        title: str,
        subtitle: str = "",
        year: int | None = None,
        poster_url: str | None = None,
        url: str | None = None,
        overview: str = "",
        genres: Iterable[str] = (),
        extra: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> int:
        await self.db.execute(
            """INSERT INTO media (source, source_id, media_type, title, subtitle, year, poster_url, url, overview, genres, extra_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source, source_id, media_type) DO UPDATE SET
                 title=excluded.title,
                 subtitle=excluded.subtitle,
                 year=excluded.year,
                 poster_url=excluded.poster_url,
                 url=excluded.url,
                 overview=excluded.overview,
                 genres=excluded.genres,
                 extra_json=excluded.extra_json""",
            source,
            str(source_id),
            media_type,
            title,
            subtitle or "",
            year,
            poster_url or None,
            url or None,
            overview or "",
            "|".join(g for g in genres if g),
            json.dumps(extra or {}, ensure_ascii=False),
            commit=commit,
        )
        media_id = await self.media_id(source, source_id, media_type)
        assert media_id is not None
        return media_id

    async def media_id(self, source: str, source_id: str, media_type: str) -> int | None:
        row = await self.db.fetchone(
            "SELECT id FROM media WHERE source=? AND source_id=? AND media_type=?",
            source,
            str(source_id),
            media_type,
        )
        return int(row["id"]) if row else None

    async def media_row(self, media_id: int) -> Any | None:
        return await self.db.fetchone("SELECT m.id AS media_id, m.* FROM media m WHERE m.id=?", media_id)

    async def find_media_rows(
        self, *, source: str | None = None, source_id: str | None = None, media_type: str | None = None
    ) -> list[Any]:
        clauses, args = [], []
        for column, value in (("source", source), ("source_id", source_id), ("media_type", media_type)):
            if value:
                clauses.append(f"m.{column}=?")
                args.append(str(value))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return await self.db.fetchall(f"SELECT m.id AS media_id, m.* FROM media m{where} ORDER BY m.id LIMIT 50", *args)

    # ------------------------------------------------------------------
    # Notes
    # ------------------------------------------------------------------

    async def rated_on_server(self, guild_id: int, source: str, source_id: str, media_type: str) -> bool:
        row = await self.db.fetchone(
            f"""SELECT 1 AS n FROM media m
                JOIN reviews r ON r.media_id = m.id
                {ON_SERVER.format("r")}
                WHERE m.source=? AND m.source_id=? AND m.media_type=?
                LIMIT 1""",
            guild_id,
            source,
            str(source_id),
            media_type,
        )
        return row is not None

    async def media_stats(self, guild_id: int, media_id: int) -> tuple[float | None, int]:
        """Moyenne et nombre de notes des membres du serveur."""
        row = await self.db.fetchone(
            f"""SELECT AVG(r.rating) AS avg_rating, COUNT(*) AS n
                FROM reviews r {ON_SERVER.format("r")}
                WHERE r.media_id=?""",
            guild_id,
            media_id,
        )
        if not row or not row["n"]:
            return None, 0
        return float(row["avg_rating"]), int(row["n"])

    async def review_rows(self, guild_id: int, media_id: int) -> list[Any]:
        """Critiques de l'œuvre par les membres du serveur, les plus récentes d'abord."""
        return await self.db.fetchall(
            f"""SELECT r.* FROM reviews r {ON_SERVER.format("r")}
                WHERE r.media_id=? ORDER BY r.updated_at DESC""",
            guild_id,
            media_id,
        )

    async def review_row(self, user_id: int, media_id: int) -> Any | None:
        return await self.db.fetchone("SELECT * FROM reviews WHERE user_id=? AND media_id=?", user_id, media_id)

    async def upsert_review(
        self,
        user_id: int,
        media_id: int,
        *,
        rating: int,
        comment: str,
        experienced_at: str,
        spoiler: bool,
        commit: bool = True,
    ) -> None:
        now = int(time.time())
        await self.db.execute(
            """INSERT INTO reviews (user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, media_id) DO UPDATE SET
                 rating=excluded.rating,
                 comment=excluded.comment,
                 experienced_at=excluded.experienced_at,
                 spoiler=excluded.spoiler,
                 updated_at=excluded.updated_at""",
            user_id,
            media_id,
            int(round(rating)),
            comment,
            experienced_at,
            int(bool(spoiler)),
            now,
            now,
            commit=commit,
        )

    async def delete_review(self, user_id: int, media_id: int) -> None:
        await self.db.execute("DELETE FROM reviews WHERE user_id=? AND media_id=?", user_id, media_id)
