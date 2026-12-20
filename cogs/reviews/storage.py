"""Données du carnet côté Discord : relie les vues du bot au cœur sans Discord (`core.Carnet`).

Le SQL vit dans `core/carnet.py`, partagé avec l'API. Ici : caches, conversion des lignes en
`MediaHit`, règles du bot (XP, quêtes, limites) et tout ce qui parle à Discord (salons,
noms affichés, messages privés).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import random
import time
from typing import TYPE_CHECKING, Any

import discord

from core import Carnet, Database
from utils import fuzzy

from .constants import (
    ALSO_LIKED_LIMIT,
    ALSO_LIKED_MIN,
    ALSO_PUBLIC_GAP,
    ALSO_PUBLIC_PERCENT,
    ANNOUNCE_ROUTE_ALL,
    BAD_RATING,
    DEFAULT_COMMENT_MAX,
    FOR_YOU_LIMIT,
    FOR_YOU_MAX_GAP,
    LIKE_RATING,
    LIST_DESC_MAX,
    LIST_EDIT_MODES,
    LIST_TITLE_MAX,
    logger,
    MAX_COMMENT_MAX,
    MAX_LIST_ITEMS,
    MIN_COMMENT_MAX,
    NO_PINGS,
    TYPE_META,
)
from .quests import QuestEvent, QuestMixin
from .formatting import (
    experienced_from_row,
    format_list_types,
    format_people_fr,
    format_score,
    format_stars,
    hit_from_row,
    list_accepts_type,
    list_types_label,
    user_display,
    parse_list_types,
    row_spoiler,
)
from .prefs import (
    DATE_PREF_VALUES,
    is_october_horror,
    normalize_search_pref,
    normalize_stream_remind,
    prefs_from_row,
    row_field,
    UserPrefs,
)
from .progress import (
    Affinity,
    agreement_percent,
    apply_daily_limits,
    compute_review_xp,
    event_is_open,
    level_for_xp,
    MIN_AFFINITY_OVERLAP,
    parse_unlocked_skins,
    resolve_star_skin,
    STAR_SKINS,
    StarSkin,
    level_title_label,
    XpAward,
)
from .providers import MediaHit
from .streaming import resolve_guild_text_channel
from .ui.fiche import also_liked_line

if TYPE_CHECKING:
    from discord.ext import commands


def media_fields(hit: MediaHit) -> dict[str, Any]:
    """Champs de `Carnet.upsert_media` tirés d'une œuvre des catalogues."""
    return {
        "source": hit.source,
        "source_id": hit.source_id,
        "media_type": hit.media_type,
        "title": hit.title,
        "subtitle": hit.subtitle,
        "year": hit.year,
        "poster_url": hit.poster_url,
        "url": hit.url,
        "overview": hit.overview,
        "genres": hit.genres,
        "extra": hit.extra,
    }


class StorageMixin(QuestMixin):
    """Accès au carnet. Les vues passent la guilde pour les données propres au serveur."""

    bot: commands.Bot
    base: Database
    carnet: Carnet
    _comment_max: dict[int, int]
    _prefs: dict[int, UserPrefs]
    _known_members: set[tuple[int, int]]

    @property
    def db(self) -> Database:
        """Connexion brute, pour les requêtes propres au bot (quêtes, streams, import)."""
        return self.base

    # ------------------------------------------------------------------
    # Membres présents par serveur
    # ------------------------------------------------------------------

    async def remember_member(self, guild_id: int, user_id: int) -> None:
        key = (guild_id, user_id)
        if key in self._known_members:
            return
        await self.carnet.remember_member(guild_id, user_id)
        self._known_members.add(key)

    async def forget_member(self, guild_id: int, user_id: int) -> None:
        self._known_members.discard((guild_id, user_id))
        await self.carnet.forget_member(guild_id, user_id)

    async def has_carnet(self, user_id: int) -> bool:
        return await self.carnet.has_carnet(user_id)

    async def sync_members(self, guild: discord.Guild) -> None:
        """Aligne `members` sur la liste réelle du serveur pour tous les membres du carnet,
        et tient à jour leurs noms et avatars (lus par l'API)."""
        await self.carnet.save_guild_name(guild.id, guild.name)
        if not guild.chunked:
            return
        present: list[discord.Member] = []
        for user_id in await self.carnet.carnet_user_ids():
            member = guild.get_member(user_id)
            if member is not None:
                present.append(member)
        await self.carnet.replace_guild_members(guild.id, [m.id for m in present])
        await self.remember_users(present)
        self._known_members = {key for key in self._known_members if key[0] != guild.id}
        self._known_members.update((guild.id, m.id) for m in present)

    async def remember_users(self, users: list[discord.abc.User]) -> None:
        await self.carnet.save_users(
            (u.id, u.global_name or u.name, u.display_avatar.url if u.display_avatar else None) for u in users
        )

    # ------------------------------------------------------------------
    # Réglages du serveur
    # ------------------------------------------------------------------

    async def get_announce_route_ids(self, guild: discord.Guild) -> dict[str, int]:
        routes = await self.carnet.announce_routes(guild.id)
        return {route: channel for route, channel in routes.items() if route == ANNOUNCE_ROUTE_ALL or route in TYPE_META}

    async def get_announce_channels(self, guild: discord.Guild) -> dict[str, discord.TextChannel]:
        resolved: dict[str, discord.TextChannel] = {}
        for route, channel_id in (await self.get_announce_route_ids(guild)).items():
            channel = resolve_guild_text_channel(guild, channel_id)
            if channel is not None:
                resolved[route] = channel
        return resolved

    async def set_announce_route(
        self, guild: discord.Guild, route: str, channel_id: int | None
    ) -> None:
        if route != ANNOUNCE_ROUTE_ALL and route not in TYPE_META:
            return
        await self.carnet.set_announce_route(guild.id, route, channel_id)

    async def get_announce_channel(
        self, guild: discord.Guild, media_type: str | None = None
    ) -> discord.TextChannel | None:
        routes = await self.get_announce_route_ids(guild)
        channel_id = None
        if media_type and media_type in routes:
            channel_id = routes[media_type]
        elif ANNOUNCE_ROUTE_ALL in routes:
            channel_id = routes[ANNOUNCE_ROUTE_ALL]
        return resolve_guild_text_channel(guild, channel_id)

    def cached_comment_max(self, guild: discord.Guild) -> int:
        return self._comment_max.get(guild.id, DEFAULT_COMMENT_MAX)

    async def get_comment_max(self, guild: discord.Guild) -> int:
        cached = self._comment_max.get(guild.id)
        if cached is not None:
            return cached
        value = await self.carnet.comment_max(guild.id) or DEFAULT_COMMENT_MAX
        value = max(MIN_COMMENT_MAX, min(MAX_COMMENT_MAX, value))
        self._comment_max[guild.id] = value
        return value

    async def set_comment_max(self, guild: discord.Guild, value: int) -> None:
        value = max(MIN_COMMENT_MAX, min(MAX_COMMENT_MAX, int(value)))
        await self.carnet.set_comment_max(guild.id, value)
        self._comment_max[guild.id] = value

    # ------------------------------------------------------------------
    # Préférences (par membre, communes à tous les serveurs)
    # ------------------------------------------------------------------

    async def get_user_prefs(self, guild: discord.Guild | None, user_id: int) -> UserPrefs:
        cached = self._prefs.get(user_id)
        if cached is not None:
            return cached
        row = await self.carnet.prefs_row(user_id)
        if row is None:
            # Jamais réglées : des skins peuvent tout de même avoir été gagnés.
            prefs = replace(UserPrefs(), unlocked_skins=parse_unlocked_skins(await self.carnet.unlocked_skins(user_id)))
        else:
            prefs = prefs_from_row(row)
        self._prefs[user_id] = prefs
        return prefs

    async def set_user_prefs(self, guild: discord.Guild | None, user_id: int, **updates: Any) -> UserPrefs:
        current = await self.get_user_prefs(guild, user_id)
        cleaned: dict[str, Any] = {}
        if "default_date" in updates:
            value = updates["default_date"]
            cleaned["default_date"] = value if value in DATE_PREF_VALUES else current.default_date
        if "default_list_edit" in updates:
            value = updates["default_list_edit"]
            cleaned["default_list_edit"] = value if value in LIST_EDIT_MODES else current.default_list_edit
        if "default_search_type" in updates:
            cleaned["default_search_type"] = normalize_search_pref(updates["default_search_type"])
        for flag in ("announce_notes", "stream_voice_status", "bookmark_notify"):
            if flag in updates:
                cleaned[flag] = bool(updates[flag])
        if "stream_remind" in updates:
            cleaned["stream_remind"] = normalize_stream_remind(updates["stream_remind"])
        if "star_skin" in updates:
            cleaned["star_skin"] = resolve_star_skin(
                updates["star_skin"],
                owned=current.unlocked_skins,
            ).id
        if "unlocked_skins" in updates:
            cleaned["unlocked_skins"] = parse_unlocked_skins(updates["unlocked_skins"])
        prefs = replace(current, **cleaned) if cleaned else current
        await self.carnet.save_prefs(
            user_id,
            {
                "default_date": prefs.default_date,
                "default_list_edit": prefs.default_list_edit,
                "default_search_type": prefs.default_search_type,
                "announce_notes": int(prefs.announce_notes),
                "stream_remind": int(prefs.stream_remind),
                "stream_voice_status": int(prefs.stream_voice_status),
                "star_skin": prefs.star_skin,
                "bookmark_notify": int(prefs.bookmark_notify),
            },
            prefs.unlocked_skins,
        )
        self._prefs[user_id] = prefs
        return prefs

    async def star_skin_for(self, guild: discord.Guild | None, user_id: int) -> StarSkin:
        prefs = await self.get_user_prefs(guild, user_id)
        level = level_for_xp(await self.get_profile_xp(guild, user_id))
        return resolve_star_skin(prefs.star_skin, level=level, owned=prefs.unlocked_skins)

    async def grant_event_collections(
        self,
        guild: discord.Guild,
        user_id: int,
        hit: MediaHit,
    ) -> list[StarSkin]:
        """Débloque les collections d'événement encore gagnables pour cette note."""
        prefs = await self.get_user_prefs(guild, user_id)
        owned = set(prefs.unlocked_skins)
        earned: list[StarSkin] = []
        for skin in STAR_SKINS:
            if not skin.event or skin.id in owned or not event_is_open(skin.event):
                continue
            if skin.event == "october_horror" and is_october_horror(hit):
                owned.add(skin.id)
                earned.append(skin)
        if not earned:
            return []
        await self.set_user_prefs(guild, user_id, unlocked_skins=owned)
        return earned

    async def _resolve_search_type(
        self,
        guild: discord.Guild,
        user_id: int,
        explicit: str | None,
    ) -> str:
        if explicit in TYPE_META or explicit == "all":
            return explicit
        prefs = await self.get_user_prefs(guild, user_id)
        return normalize_search_pref(prefs.default_search_type)

    async def counts(self, guild: discord.Guild) -> tuple[int, int]:
        """Notes et œuvres notées par les membres de ce serveur."""
        return await self.carnet.counts(guild.id)

    # ------------------------------------------------------------------
    # XP / affinités
    # ------------------------------------------------------------------

    async def get_profile_xp(self, guild: discord.Guild | None, user_id: int) -> int:
        return await self.carnet.xp(user_id)

    async def get_titles(self, guild: discord.Guild | None, user_ids: list[int]) -> dict[int, str]:
        unique = list({int(user_id) for user_id in user_ids})
        if not unique:
            return {}
        xp_by_user = await self.carnet.xp_many(unique)
        special = await self.special_titles_for(unique)
        return {
            user_id: special.get(user_id) or level_title_label(level_for_xp(xp_by_user.get(user_id, 0)))
            for user_id in unique
        }

    async def grant_review_xp(
        self,
        guild: discord.Guild | None,
        user_id: int,
        *,
        created: bool,
        pioneer: bool,
        new_comment: bool,
    ) -> XpAward:
        today = time.strftime("%Y-%m-%d")
        row = await self.carnet.profile_row(user_id)
        if row is None:
            xp = daily_xp = daily_awards = 0
            daily_date = ""
            last_level = 1
        else:
            xp = int(row["xp"])
            daily_xp = int(row["daily_xp"])
            daily_date = row["daily_date"] or ""
            daily_awards = int(row["daily_awards"])
            last_level = int(row["last_level"])
        if daily_date != today:
            daily_xp = 0
            daily_awards = 0
            daily_date = today
        base = compute_review_xp(created=created, pioneer=pioneer, new_comment=new_comment)
        gained, capped = apply_daily_limits(base, awards_today=daily_awards, daily_xp=daily_xp)
        xp += gained
        daily_xp += gained
        if gained:
            daily_awards += 1
        new_level = level_for_xp(xp)
        await self.carnet.save_profile(
            user_id,
            xp=xp,
            daily_xp=daily_xp,
            daily_date=daily_date,
            daily_awards=daily_awards,
            last_level=new_level,
        )
        return XpAward(
            gained=gained,
            total=xp,
            daily=daily_xp,
            level=new_level,
            previous_level=last_level,
            capped=capped,
        )

    def social_line_for_reviews(
        self,
        guild: discord.Guild,
        reviews: list[Any],
        *,
        viewer_id: int | None,
    ) -> str:
        if not reviews:
            return ""

        scored: list[tuple[int, float]] = []
        for row in reviews:
            user_id = int(row["user_id"])
            if viewer_id is not None and user_id == viewer_id:
                continue
            scored.append((user_id, float(row["rating"])))
        if not scored:
            return ""

        good = [(user_id, rating) for user_id, rating in scored if rating >= LIKE_RATING]
        bad = [(user_id, rating) for user_id, rating in scored if rating <= BAD_RATING]
        total = len(scored)
        if len(good) * 2 > total:
            camp = good
            liked = True
        elif len(bad) * 2 > total:
            camp = bad
            liked = False
        else:
            return ""

        camp.sort(key=lambda item: item[1], reverse=liked)
        user_ids = [user_id for user_id, _rating in camp]
        scores = {rating for _user_id, rating in camp}
        if len(scores) == 1:
            verb = "a mis" if len(user_ids) == 1 else "ont mis"
            tail = f" {format_score(next(iter(scores)))}"
        elif liked:
            verb = "a aimé" if len(user_ids) == 1 else "ont aimé"
            tail = ""
        else:
            verb = "n'a pas aimé" if len(user_ids) == 1 else "n'ont pas aimé"
            tail = ""
        shown = user_ids[:3]
        extra = max(0, len(user_ids) - 3)
        # Noms en gras plutôt que des mentions : plus lisible qu'une rangée de pastilles.
        names = [f"**{user_display(guild, self.bot, uid)[0]}**" for uid in shown]
        people = format_people_fr(names, extra)
        return f"{people} {verb}{tail}"

    @staticmethod
    def _affinity(user_id: int, pairs: list[tuple[str, float, float]]) -> Affinity:
        ranked = sorted(pairs, key=lambda item: abs(item[1] - item[2]))
        return Affinity(
            user_id=user_id,
            overlap=len(pairs),
            percent=agreement_percent([(left, right) for _title, left, right in pairs]),
            agreements=[(title, left, right) for title, left, right in ranked[:3] if abs(left - right) <= 1],
            disagreements=[
                (title, left, right) for title, left, right in reversed(ranked[-3:]) if abs(left - right) >= 1
            ],
        )

    async def list_affinities(self, guild: discord.Guild, user_id: int) -> list[Affinity]:
        grouped: dict[int, list[tuple[str, float, float]]] = {}
        for row in await self.carnet.affinity_rows(guild.id, user_id):
            title = row["title"] + (f" ({row['year']})" if row["year"] else "")
            grouped.setdefault(int(row["other_id"]), []).append(
                (title, float(row["left_rating"]), float(row["right_rating"]))
            )
        affinities = [
            self._affinity(other_id, pairs)
            for other_id, pairs in grouped.items()
            if len(pairs) >= MIN_AFFINITY_OVERLAP
        ]
        affinities.sort(key=lambda item: (-item.percent, -item.overlap))
        return affinities

    async def get_affinity(self, guild: discord.Guild, left_id: int, right_id: int) -> Affinity | None:
        rows = await self.carnet.pair_rows(left_id, right_id)
        if not rows:
            return None
        pairs = [
            (
                row["title"] + (f" ({row['year']})" if row["year"] else ""),
                float(row["left_rating"]),
                float(row["right_rating"]),
            )
            for row in rows
        ]
        return self._affinity(right_id, pairs)

    # ------------------------------------------------------------------
    # Signets
    # ------------------------------------------------------------------

    async def add_watchlist(self, guild: discord.Guild | None, user_id: int, hit: MediaHit) -> None:
        media_id = await self.upsert_media(guild, hit)
        if not await self.carnet.is_on_watchlist(user_id, media_id):
            await self.record_quest_event(user_id, QuestEvent("bookmark", hit))
        await self.carnet.add_watchlist(user_id, media_id)

    async def remove_watchlist(self, guild: discord.Guild | None, user_id: int, media_id: int) -> None:
        await self.carnet.remove_watchlist(user_id, media_id)

    async def is_on_watchlist(self, guild: discord.Guild | None, user_id: int, media_id: int) -> bool:
        return await self.carnet.is_on_watchlist(user_id, media_id)

    async def load_watchlist(
        self, guild: discord.Guild | None, user_id: int
    ) -> list[tuple[MediaHit, Any]]:
        return [(hit_from_row(row), row) for row in await self.carnet.watchlist_rows(user_id)]

    # ------------------------------------------------------------------
    # Listes communes (propres au serveur)
    # ------------------------------------------------------------------

    def can_edit_shared_list(self, record: dict[str, Any], user_id: int, editor_ids: list[int]) -> bool:
        if int(record["owner_id"]) == user_id:
            return True
        mode = record.get("edit_mode") or "owner"
        if mode == "public":
            return True
        return mode == "members" and user_id in editor_ids

    async def writable_shared_lists(self, guild: discord.Guild, user_id: int) -> list[dict[str, Any]]:
        lists = await self.load_shared_lists(guild)
        writable: list[dict[str, Any]] = []
        for record in lists:
            editors: list[int] = []
            if record.get("edit_mode") == "members" and int(record["owner_id"]) != user_id:
                editors = await self.load_shared_list_editors(guild, record["id"])
            if self.can_edit_shared_list(record, user_id, editors):
                writable.append(record)
        return writable

    def _shared_list_from_row(self, row: Any, *, item_count: int | None = None) -> dict[str, Any]:
        count = item_count
        if count is None:
            try:
                count = int(row["item_count"] or 0)
            except (KeyError, IndexError, TypeError):
                count = 0
        return {
            "id": int(row["id"]),
            "owner_id": int(row["owner_id"]),
            "title": row["title"] or "Sans titre",
            "description": row["description"] or "",
            "edit_mode": row["edit_mode"] if row["edit_mode"] in LIST_EDIT_MODES else "owner",
            "allowed_types": format_list_types(parse_list_types(row_field(row, "allowed_types", ""))),
            "created_at": int(row["created_at"] or 0),
            "item_count": count,
        }

    async def load_shared_lists(self, guild: discord.Guild) -> list[dict[str, Any]]:
        return [self._shared_list_from_row(row) for row in await self.carnet.list_rows(guild.id)]

    async def get_shared_list(self, guild: discord.Guild, list_id: int) -> dict[str, Any] | None:
        row = await self.carnet.list_row(guild.id, list_id)
        return self._shared_list_from_row(row) if row else None

    async def count_owned_lists(self, guild: discord.Guild, user_id: int) -> int:
        return await self.carnet.count_owned_lists(guild.id, user_id)

    async def create_shared_list(
        self,
        guild: discord.Guild,
        user_id: int,
        title: str,
        description: str,
        allowed_types: str = "",
    ) -> dict[str, Any]:
        prefs = await self.get_user_prefs(guild, user_id)
        edit_mode = prefs.default_list_edit if prefs.default_list_edit in LIST_EDIT_MODES else "owner"
        list_id = await self.carnet.create_list(
            guild.id,
            user_id,
            title.strip()[:LIST_TITLE_MAX],
            description.strip()[:LIST_DESC_MAX],
            edit_mode,
            format_list_types(parse_list_types(allowed_types)),
        )
        created = await self.get_shared_list(guild, list_id)
        assert created is not None
        return created

    async def update_shared_list(
        self,
        guild: discord.Guild,
        list_id: int,
        *,
        title: str | None = None,
        description: str | None = None,
        edit_mode: str | None = None,
        allowed_types: str | None = None,
    ) -> None:
        record = await self.get_shared_list(guild, list_id)
        if record is None:
            return
        await self.carnet.update_list(
            list_id,
            title=(title.strip()[:LIST_TITLE_MAX] if title is not None else record["title"]),
            description=(description.strip()[:LIST_DESC_MAX] if description is not None else record["description"]),
            edit_mode=(edit_mode if edit_mode in LIST_EDIT_MODES else record["edit_mode"]),
            allowed_types=(
                format_list_types(parse_list_types(allowed_types))
                if allowed_types is not None
                else record.get("allowed_types") or ""
            ),
        )

    async def delete_shared_list(self, guild: discord.Guild, list_id: int) -> None:
        if await self.get_shared_list(guild, list_id) is None:
            return
        await self.carnet.delete_list(list_id)

    async def load_shared_list_editors(self, guild: discord.Guild, list_id: int) -> list[int]:
        return await self.carnet.list_editor_ids(list_id)

    async def set_shared_list_editors(
        self, guild: discord.Guild, list_id: int, user_ids: list[int]
    ) -> None:
        await self.carnet.set_list_editors(list_id, list(dict.fromkeys(user_ids))[:25])

    async def load_shared_list_items(
        self, guild: discord.Guild, list_id: int
    ) -> list[tuple[MediaHit, Any]]:
        return [(hit_from_row(row), row) for row in await self.carnet.list_item_rows(list_id)]

    async def add_shared_list_item(
        self, guild: discord.Guild, list_id: int, user_id: int, hit: MediaHit
    ) -> str | None:
        record = await self.get_shared_list(guild, list_id)
        if record is None:
            return "Cette liste n'existe plus."
        if not list_accepts_type(record.get("allowed_types"), hit.media_type):
            return f"Cette liste n'accepte que {list_types_label(record.get('allowed_types'))}."
        if record["item_count"] >= MAX_LIST_ITEMS:
            return f"Cette liste est pleine ({MAX_LIST_ITEMS} œuvres)."
        media_id = await self.upsert_media(guild, hit)
        if await self.carnet.list_has_item(list_id, media_id):
            return "Cette œuvre est déjà dans la liste."
        await self.carnet.add_list_item(list_id, media_id, user_id)
        await self.record_quest_event(user_id, QuestEvent("list_add", hit))
        return None

    async def load_favorite_ids(self, user_id: int) -> list[int]:
        """Œuvres préférées du carnet, dans l'ordre choisi."""
        return await self.carnet.favorite_ids(user_id)

    async def set_favorites(self, user_id: int, media_ids: list[int]) -> None:
        await self.carnet.set_favorites(user_id, media_ids)

    async def shared_lists_with_media(self, media_id: int, list_ids: list[int]) -> set[int]:
        """Parmi `list_ids`, celles qui contiennent déjà l'œuvre."""
        return await self.carnet.lists_with_media(media_id, list_ids)

    async def remove_shared_list_item(
        self, guild: discord.Guild, list_id: int, media_id: int
    ) -> None:
        await self.carnet.remove_list_item(list_id, media_id)

    # ------------------------------------------------------------------
    # Journal, catalogue du serveur et recommandations
    # ------------------------------------------------------------------

    async def load_journal(
        self, guild: discord.Guild | None, user_id: int, media_type: str = "all"
    ) -> list[tuple[MediaHit, Any]]:
        return [(hit_from_row(row), row) for row in await self.carnet.journal_rows(user_id, media_type)]

    async def load_wrapped_rows(self, guild: discord.Guild, user_id: int) -> list[Any]:
        """Critiques du membre et de tous les membres du serveur ; `on_server` distingue ces derniers."""
        return await self.carnet.wrapped_rows(guild.id, user_id)

    async def load_catalog(
        self,
        guild: discord.Guild,
        *,
        query: str | None = None,
        member_id: int | None = None,
        media_type: str = "all",
        min_rating: float | None = None,
    ) -> list[tuple[MediaHit, float, int, int]]:
        rows = await self.carnet.catalog_rows(
            guild.id, member_id=member_id, media_type=media_type, min_rating=min_rating
        )
        items = [
            (hit_from_row(row), float(row["avg_rating"]), int(row["n"]), int(row["latest"] or 0))
            for row in rows
        ]
        if query:
            items = fuzzy.finder(
                query,
                items,
                key=lambda item: f"{item[0].title} {item[0].subtitle} {item[0].year or ''}",
            )
        return items

    async def also_liked(
        self,
        guild: discord.Guild,
        media_id: int | None,
        *,
        viewer_id: int | None = None,
    ) -> list[tuple[MediaHit, float, int]]:
        """Œuvres aussi notées haut par les membres du serveur qui ont aimé celle-ci."""
        if not media_id:
            return []
        rows = await self.carnet.also_liked_rows(
            guild.id,
            media_id,
            like_rating=LIKE_RATING,
            minimum=ALSO_LIKED_MIN,
            limit=ALSO_LIKED_LIMIT,
            viewer_id=viewer_id,
        )
        return [(hit_from_row(row), float(row["avg_rating"]), int(row["people"])) for row in rows]

    async def also_liked_similar(
        self,
        guild: discord.Guild,
        media_id: int | None,
    ) -> list[tuple[MediaHit, float, int]]:
        """Œuvres notées pareil, par une large part de ceux qui ont noté les deux."""
        if not media_id:
            return []
        grouped: dict[int, list[tuple[float, float]]] = {}
        sample: dict[int, Any] = {}
        for row in await self.carnet.similar_rows(guild.id, media_id):
            other_id = int(row["other_media"])
            grouped.setdefault(other_id, []).append((float(row["left_rating"]), float(row["right_rating"])))
            sample[other_id] = row
        ranked: list[tuple[int, float, int, Any]] = []
        for other_id, pairs in grouped.items():
            if len(pairs) < ALSO_LIKED_MIN:
                continue
            similar = sum(
                1
                for left, right in pairs
                if abs(left - right) <= ALSO_PUBLIC_GAP and left >= LIKE_RATING and right >= LIKE_RATING
            )
            if similar * 100 < ALSO_PUBLIC_PERCENT * len(pairs):
                continue
            ranked.append((similar, similar / len(pairs), other_id, sample[other_id]))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [
            (hit_from_row(row), agreement_percent(grouped[other_id]), similar)
            for similar, _ratio, other_id, row in ranked[:ALSO_LIKED_LIMIT]
        ]

    async def public_fiche_line(
        self,
        guild: discord.Guild,
        hit: MediaHit,
        reviews: list[Any],
        media_id: int | None,
    ) -> str:
        social = self.social_line_for_reviews(guild, reviews, viewer_id=None)
        liked = await self.also_liked_similar(guild, media_id)
        options = [line for line in (social, also_liked_line(hit, liked)) if line]
        if not options:
            return ""
        return random.choice(options)

    async def load_for_you(
        self,
        guild: discord.Guild,
        user_id: int,
        *,
        media_type: str = "all",
    ) -> tuple[list[tuple[MediaHit, float, int]], str]:
        """Œuvres non notées, aimées par des membres du serveur proches du goût de user_id."""
        empty = "*Pas encore assez de goûts en commun pour recommander quelque chose.*"
        if not await self.carnet.likes_something(user_id, LIKE_RATING):
            return [], "*Note quelques œuvres à 7 ou plus pour avoir des recommandations.*"
        peer_ids = await self.carnet.peer_ids(
            guild.id, user_id, min_overlap=MIN_AFFINITY_OVERLAP, max_gap=FOR_YOU_MAX_GAP
        )
        if len(peer_ids) < ALSO_LIKED_MIN:
            return [], empty
        rows = await self.carnet.liked_by_rows(
            peer_ids,
            user_id,
            like_rating=LIKE_RATING,
            minimum=ALSO_LIKED_MIN,
            limit=FOR_YOU_LIMIT,
            media_type=media_type,
        )
        items = [(hit_from_row(row), float(row["avg_rating"]), int(row["people"])) for row in rows]
        if not items:
            return [], empty
        return items, ""

    # ------------------------------------------------------------------
    # Persistance médias / critiques
    # ------------------------------------------------------------------

    async def upsert_media(self, guild: discord.Guild | None, hit: MediaHit) -> int:
        return await self.carnet.upsert_media(**media_fields(hit))

    async def lookup_media_id(self, guild: discord.Guild | None, hit: MediaHit) -> int | None:
        return await self.carnet.media_id(hit.source, hit.source_id, hit.media_type)

    async def rated_on_server(self, guild: discord.Guild, identity: tuple[str, str, str]) -> bool:
        """L'œuvre (source, source_id, media_type) a au moins une note d'un membre du serveur."""
        return await self.carnet.rated_on_server(guild.id, *identity)

    async def media_stats(self, guild: discord.Guild, media_id: int | None) -> tuple[float | None, int]:
        """Moyenne et nombre de notes des membres du serveur."""
        if not media_id:
            return None, 0
        return await self.carnet.media_stats(guild.id, media_id)

    async def list_reviews(self, guild: discord.Guild, media_id: int) -> list[Any]:
        """Critiques de l'œuvre par les membres du serveur, les plus récentes d'abord."""
        return await self.carnet.review_rows(guild.id, media_id)

    async def get_review(self, guild: discord.Guild | None, user_id: int, media_id: int) -> dict | None:
        row = await self.carnet.review_row(user_id, media_id)
        if row is None:
            return None
        return {
            "rating": float(row["rating"]),
            "comment": row["comment"] or "",
            "updated_at": row["updated_at"],
            "experienced_at": experienced_from_row(row),
            "spoiler": row_spoiler(row),
        }

    async def upsert_review(
        self,
        guild: discord.Guild,
        user: discord.abc.User,
        hit: MediaHit,
        rating: float,
        comment: str,
        experienced_at: str = "",
        spoiler: bool = False,
    ) -> tuple[bool, XpAward]:
        max_len = await self.get_comment_max(guild)
        comment = comment.strip()[:max_len]
        media_id = await self.upsert_media(guild, hit)
        await self.remember_member(guild.id, user.id)
        existing = await self.get_review(guild, user.id, media_id)
        # Pionnier : premier du serveur à noter l'œuvre.
        _avg, count = await self.media_stats(guild, media_id)
        pioneer = count == 0
        new_comment = bool(comment) and (not existing or not existing["comment"])
        created = existing is None
        from_bookmark = await self.carnet.is_on_watchlist(user.id, media_id)
        await self.carnet.upsert_review(
            user.id,
            media_id,
            rating=int(round(rating)),
            comment=comment,
            experienced_at=experienced_at,
            spoiler=spoiler,
            commit=False,
        )
        await self.carnet.remove_watchlist(user.id, media_id)  # valide aussi la note
        award = await self.grant_review_xp(
            guild,
            user.id,
            created=created,
            pioneer=pioneer,
            new_comment=new_comment,
        )
        outcome = await self.record_quest_event(user.id, QuestEvent(
            "review", hit, created=created, pioneer=pioneer, new_comment=new_comment,
            from_bookmark=from_bookmark, others_rated=count,
        ))
        if outcome.xp:
            award.gained += outcome.xp
            award.total += outcome.xp
            award.level = level_for_xp(award.total)
        award.quest_lines = outcome.lines
        award.quest_skins = outcome.skins
        if created:
            asyncio.create_task(
                self.notify_bookmark_watchers(guild, user, hit, rating),
                name="crit-bookmark-notify",
            )
        self._notify_hertz(guild, hit, user, rating)
        return created, award

    def _notify_hertz(self, guild: discord.Guild | None, hit: MediaHit, user: Any, rating: float | None) -> None:
        """Film diffusé par une régie HERTZ : sa note du serveur se met à jour à l'écran."""
        hertz = self.bot.get_cog("Hertz")  # type: ignore[attr-defined]
        if hertz is not None and guild is not None:
            asyncio.create_task(hertz.note_changee(guild, hit, user, rating), name="crit-hertz-note")

    async def notify_bookmark_watchers(
        self,
        guild: discord.Guild,
        user: discord.abc.User,
        hit: MediaHit,
        rating: float,
    ) -> None:
        """MP les membres du serveur qui ont cette œuvre en signet."""
        try:
            media_id = await self.lookup_media_id(guild, hit)
            if not media_id:
                return
            watchers = await self.carnet.watchers(guild.id, media_id, except_id=user.id)
            skin = await self.star_skin_for(guild, user.id)
            year = f" ({hit.year})" if hit.year else ""
            text = (
                f"**Signet ·** {user.display_name} a noté **{hit.title}**{year} "
                f"sur **{guild.name}**.\n"
                f"{format_stars(rating, skin)}  **{format_score(rating)}**"
            )
            for user_id in watchers:
                prefs = await self.get_user_prefs(guild, user_id)
                if not prefs.bookmark_notify:
                    continue
                member = guild.get_member(user_id)
                if member is None:
                    try:
                        member = await guild.fetch_member(user_id)
                    except discord.HTTPException:
                        continue
                try:
                    await member.send(text, allowed_mentions=NO_PINGS)
                except discord.HTTPException:
                    logger.info("MP signet impossible pour %s", user_id)
        except Exception:
            logger.exception("Notification de signet impossible")

    async def delete_review(self, guild: discord.Guild | None, user_id: int, hit: MediaHit) -> None:
        media_id = await self.lookup_media_id(guild, hit)
        if media_id:
            await self.carnet.delete_review(user_id, media_id)
            self._notify_hertz(guild, hit, user_id, None)
