"""Schéma de `data/carnet.db` et ses migrations.

La version du schéma est `PRAGMA user_version`. Chaque migration fait passer la base d'une
version à la suivante, dans une seule transaction : interrompue, elle n'a rien écrit.
Une copie de la base est faite avant toute migration (`data/sauvegardes/`).

Règles du schéma :
  · tables STRICT (une note est un entier, pas « 7.0 » ni « sept ») ;
  · clés étrangères actives : supprimer une œuvre, une liste ou un stream planifié emporte
    ce qui en dépend, et rien ne peut pointer vers une œuvre absente ;
  · contraintes CHECK sur les valeurs fermées (types d'œuvre, modes, drapeaux 0/1, dates).

Bloquant (sqlite3) : `preparer()` se lance dans un thread, avant la connexion aiosqlite.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("CRIT.Base")

MEDIA_TYPES = ("movie", "tv", "game", "album", "track", "book")
_TYPES_SQL = ", ".join(f"'{t}'" for t in MEDIA_TYPES)
DATE_SQL = "GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]'"

TABLES_V1 = (
    # -- œuvres et notes ------------------------------------------------------------------
    f"""CREATE TABLE media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL CHECK (source <> ''),
        source_id TEXT NOT NULL CHECK (source_id <> ''),
        media_type TEXT NOT NULL CHECK (media_type IN ({_TYPES_SQL})),
        title TEXT NOT NULL,
        subtitle TEXT NOT NULL DEFAULT '',
        year INTEGER,
        poster_url TEXT,
        url TEXT,
        overview TEXT NOT NULL DEFAULT '',
        genres TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(extra_json)),
        UNIQUE (source, source_id, media_type)
    ) STRICT""",
    f"""CREATE TABLE reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        rating INTEGER NOT NULL CHECK (rating BETWEEN 0 AND 10),
        comment TEXT NOT NULL DEFAULT '',
        experienced_at TEXT NOT NULL DEFAULT ''
            CHECK (experienced_at IN ('', 'ongoing') OR experienced_at {DATE_SQL}),
        spoiler INTEGER NOT NULL DEFAULT 0 CHECK (spoiler IN (0, 1)),
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        UNIQUE (user_id, media_id)
    ) STRICT""",
    """CREATE TABLE watchlist (
        user_id INTEGER NOT NULL,
        media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        added_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, media_id)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE favorites (
        user_id INTEGER NOT NULL,
        slot INTEGER NOT NULL CHECK (slot BETWEEN 1 AND 6),
        media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        PRIMARY KEY (user_id, slot),
        UNIQUE (user_id, media_id)
    ) STRICT, WITHOUT ROWID""",
    # -- membres --------------------------------------------------------------------------
    # Nom et avatar Discord, tenus à jour par le bot : l'API n'a pas accès à Discord.
    """CREATE TABLE users (
        user_id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        avatar_url TEXT,
        updated_at INTEGER NOT NULL
    ) STRICT""",
    # Qui, parmi les membres du carnet, est présent sur quel serveur.
    """CREATE TABLE members (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE profiles (
        user_id INTEGER PRIMARY KEY,
        xp INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
        daily_xp INTEGER NOT NULL DEFAULT 0,
        daily_date TEXT NOT NULL DEFAULT '',
        daily_awards INTEGER NOT NULL DEFAULT 0,
        last_level INTEGER NOT NULL DEFAULT 1
    ) STRICT""",
    f"""CREATE TABLE preferences (
        user_id INTEGER PRIMARY KEY,
        default_date TEXT NOT NULL DEFAULT 'empty' CHECK (default_date IN ('empty', 'today')),
        default_list_edit TEXT NOT NULL DEFAULT 'owner'
            CHECK (default_list_edit IN ('owner', 'members', 'public')),
        default_search_type TEXT NOT NULL DEFAULT 'all',
        announce_notes INTEGER NOT NULL DEFAULT 1 CHECK (announce_notes IN (0, 1)),
        stream_remind INTEGER NOT NULL DEFAULT 0 CHECK (stream_remind IN (0, 1, 2)),
        stream_voice_status INTEGER NOT NULL DEFAULT 1 CHECK (stream_voice_status IN (0, 1)),
        star_skin TEXT NOT NULL DEFAULT 'classique',
        bookmark_notify INTEGER NOT NULL DEFAULT 1 CHECK (bookmark_notify IN (0, 1))
    ) STRICT""",
    """CREATE TABLE unlocked_skins (
        user_id INTEGER NOT NULL,
        skin TEXT NOT NULL,
        PRIMARY KEY (user_id, skin)
    ) STRICT, WITHOUT ROWID""",
    # -- serveurs -------------------------------------------------------------------------
    """CREATE TABLE guilds (
        guild_id INTEGER PRIMARY KEY,
        comment_max INTEGER CHECK (comment_max IS NULL OR comment_max > 0)
    ) STRICT""",
    # Salon d'annonce par type d'œuvre ; 'all' pour tous les types sans salon propre.
    f"""CREATE TABLE announce_routes (
        guild_id INTEGER NOT NULL,
        route TEXT NOT NULL CHECK (route IN ('all', {_TYPES_SQL})),
        channel_id INTEGER NOT NULL CHECK (channel_id > 0),
        PRIMARY KEY (guild_id, route)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE shared_lists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        edit_mode TEXT NOT NULL DEFAULT 'owner' CHECK (edit_mode IN ('owner', 'members', 'public')),
        allowed_types TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL
    ) STRICT""",
    """CREATE TABLE shared_list_editors (
        list_id INTEGER NOT NULL REFERENCES shared_lists(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (list_id, user_id)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE shared_list_items (
        list_id INTEGER NOT NULL REFERENCES shared_lists(id) ON DELETE CASCADE,
        media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
        added_by INTEGER NOT NULL,
        added_at INTEGER NOT NULL,
        PRIMARY KEY (list_id, media_id)
    ) STRICT, WITHOUT ROWID""",
    # -- streams --------------------------------------------------------------------------
    """CREATE TABLE stream_links (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        hit_json TEXT NOT NULL CHECK (json_valid(hit_json)),
        source TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        post_channel_id INTEGER NOT NULL DEFAULT 0,
        voice_status INTEGER NOT NULL DEFAULT 0 CHECK (voice_status IN (0, 1)),
        PRIMARY KEY (guild_id, user_id)
    ) STRICT""",
    """CREATE TABLE stream_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        hit_json TEXT NOT NULL CHECK (json_valid(hit_json)),
        starts_at INTEGER NOT NULL,
        notified INTEGER NOT NULL DEFAULT 0 CHECK (notified IN (0, 1)),
        created_at INTEGER NOT NULL
    ) STRICT""",
    """CREATE TABLE stream_plan_interest (
        plan_id INTEGER NOT NULL REFERENCES stream_plans(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (plan_id, user_id)
    ) STRICT, WITHOUT ROWID""",
    # -- quêtes hebdomadaires -------------------------------------------------------------
    """CREATE TABLE quest_profile (
        user_id INTEGER PRIMARY KEY,
        week TEXT NOT NULL DEFAULT '',
        rerolled INTEGER NOT NULL DEFAULT 0 CHECK (rerolled IN (0, 1)),
        streak INTEGER NOT NULL DEFAULT 0,
        best_streak INTEGER NOT NULL DEFAULT 0,
        last_full_week TEXT NOT NULL DEFAULT '',
        quests_done INTEGER NOT NULL DEFAULT 0,
        theme_month TEXT NOT NULL DEFAULT '',
        theme_count INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL DEFAULT ''
    ) STRICT""",
    """CREATE TABLE quest_slots (
        user_id INTEGER NOT NULL,
        slot INTEGER NOT NULL CHECK (slot >= 0),
        quest_id TEXT NOT NULL,
        progress INTEGER NOT NULL DEFAULT 0,
        done_week TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (user_id, slot)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE quest_weeks (
        user_id INTEGER NOT NULL,
        week TEXT NOT NULL,
        month TEXT NOT NULL,
        completed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, week)
    ) STRICT, WITHOUT ROWID""",
    # -- accès à l'API --------------------------------------------------------------------
    # Seule l'empreinte SHA-256 du jeton est gardée. user_id NULL : clé de service (le bot).
    """CREATE TABLE api_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token_hash TEXT NOT NULL UNIQUE,
        user_id INTEGER,
        label TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        last_used_at INTEGER,
        revoked_at INTEGER
    ) STRICT""",
    # -- index ----------------------------------------------------------------------------
    "CREATE INDEX idx_reviews_media ON reviews(media_id)",
    "CREATE INDEX idx_reviews_user_updated ON reviews(user_id, updated_at)",
    "CREATE INDEX idx_watchlist_media ON watchlist(media_id)",
    "CREATE INDEX idx_members_user ON members(user_id)",
    "CREATE INDEX idx_shared_lists_guild ON shared_lists(guild_id)",
    "CREATE INDEX idx_shared_list_items_media ON shared_list_items(media_id)",
    "CREATE INDEX idx_stream_plans_due ON stream_plans(notified, starts_at)",
)


# ---------------------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------------------

def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _v1(conn: sqlite3.Connection) -> None:
    """Schéma propre. Reprend l'ancienne base (sans version) si elle existe."""
    anciennes = _tables(conn) - {"sqlite_sequence"}
    index = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")]
    for nom in index:  # sinon leurs noms resteraient pris par les anciennes tables
        conn.execute(f'DROP INDEX "{nom}"')
    for table in anciennes:
        conn.execute(f'ALTER TABLE "{table}" RENAME TO "ancien_{table}"')
    for statement in TABLES_V1:
        conn.execute(statement)
    if anciennes:
        _reprendre_ancienne_base(conn, anciennes)
        # Les compteurs AUTOINCREMENT continuent où ils en étaient : un identifiant n'est jamais réattribué.
        for nom, seq in conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name LIKE 'ancien_%'").fetchall():
            table = nom.removeprefix("ancien_")
            if conn.execute("SELECT 1 FROM sqlite_sequence WHERE name=?", (table,)).fetchone():
                conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq, ?) WHERE name=?", (seq, table))
            elif table in {"media", "reviews", "shared_lists", "stream_plans", "api_tokens"}:
                conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, seq))
        for table in anciennes:
            conn.execute(f'DROP TABLE "ancien_{table}"')


def _copier(conn: sqlite3.Connection, anciennes: set[str], table: str, colonnes: str, select: str | None = None) -> None:
    if table not in anciennes:
        return
    conn.execute(f'INSERT INTO {table} ({colonnes}) SELECT {select or colonnes} FROM "ancien_{table}"')


def _reprendre_ancienne_base(conn: sqlite3.Connection, anciennes: set[str]) -> None:
    copier = lambda *a: _copier(conn, anciennes, *a)  # noqa: E731
    copier(
        "media",
        "id, source, source_id, media_type, title, subtitle, year, poster_url, url, overview, genres, extra_json",
        "id, source, source_id, media_type, title, COALESCE(subtitle, ''), year, NULLIF(poster_url, ''),"
        " NULLIF(url, ''), COALESCE(overview, ''), COALESCE(genres, ''),"
        " CASE WHEN json_valid(extra_json) THEN extra_json ELSE '{}' END",
    )
    copier(
        "reviews",
        "id, user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at",
        "id, user_id, media_id, CAST(MIN(10, MAX(0, ROUND(rating))) AS INTEGER), COALESCE(comment, ''),"
        f" CASE WHEN experienced_at IN ('', 'ongoing') OR experienced_at {DATE_SQL} THEN experienced_at ELSE '' END,"
        " spoiler != 0, created_at, MAX(updated_at, created_at)",
    )
    copier("watchlist", "user_id, media_id, added_at")
    # Un même favori deux fois : le premier emplacement gagne.
    if "favorites" in anciennes:
        conn.execute(
            """INSERT OR IGNORE INTO favorites (user_id, slot, media_id)
               SELECT user_id, slot, media_id FROM ancien_favorites WHERE slot BETWEEN 1 AND 6 ORDER BY slot"""
        )
    copier("members", "guild_id, user_id")
    copier("profiles", "user_id, xp, daily_xp, daily_date, daily_awards, last_level")
    copier(
        "preferences",
        "user_id, default_date, default_list_edit, default_search_type, announce_notes, stream_remind,"
        " stream_voice_status, star_skin, bookmark_notify",
    )
    if "preferences" in anciennes:
        for user_id, brut in conn.execute("SELECT user_id, unlocked_skins FROM ancien_preferences").fetchall():
            skins = {s.strip() for s in str(brut or "").split(",") if s.strip()}
            conn.executemany(
                "INSERT INTO unlocked_skins (user_id, skin) VALUES (?, ?)", [(user_id, s) for s in sorted(skins)]
            )
    if "guild_settings" in anciennes:
        _reprendre_reglages_serveurs(conn)
    copier("shared_lists", "id, guild_id, owner_id, title, description, edit_mode, allowed_types, created_at")
    copier("shared_list_editors", "list_id, user_id")
    copier("shared_list_items", "list_id, media_id, added_by, added_at")
    copier("stream_links", "guild_id, user_id, channel_id, hit_json, source, created_at, post_channel_id, voice_status")
    copier("stream_plans", "id, guild_id, user_id, hit_json, starts_at, notified, created_at")
    copier("stream_plan_interest", "plan_id, user_id")
    copier(
        "quest_profile",
        "user_id, week, rerolled, streak, best_streak, last_full_week, quests_done, theme_month, theme_count, title",
    )
    copier("quest_slots", "user_id, slot, quest_id, progress, done_week")
    copier("quest_weeks", "user_id, week, month, completed")


def _reprendre_reglages_serveurs(conn: sqlite3.Connection) -> None:
    """Ancienne table clé/valeur → colonnes de `guilds` et lignes de `announce_routes`."""
    reglages: dict[int, dict[str, str]] = {}
    for guild_id, cle, valeur in conn.execute("SELECT guild_id, key, value FROM ancien_guild_settings"):
        reglages.setdefault(int(guild_id), {})[str(cle)] = str(valeur)
    for guild_id, r in reglages.items():
        brut = r.get("MaxCommentLength", "")
        conn.execute(
            "INSERT INTO guilds (guild_id, comment_max) VALUES (?, ?)",
            (guild_id, int(brut) if brut.isdigit() and int(brut) > 0 else None),
        )
        routes: dict[str, int] = {}
        defaut = r.get("AnnounceChannelID", "")
        if defaut.isdigit() and int(defaut):
            routes["all"] = int(defaut)
        try:
            par_type = json.loads(r.get("AnnounceChannelsByType") or "{}")
        except json.JSONDecodeError:
            par_type = {}
        if isinstance(par_type, dict):
            for media_type, salon in par_type.items():
                if media_type in MEDIA_TYPES and str(salon).isdigit() and int(salon):
                    routes[media_type] = int(salon)
        conn.executemany(
            "INSERT INTO announce_routes (guild_id, route, channel_id) VALUES (?, ?, ?)",
            [(guild_id, route, salon) for route, salon in routes.items()],
        )


def _v2(conn: sqlite3.Connection) -> None:
    """Comptes et moyens de connexion ; demandes d'accès des applications (appairage par code).

    Un compte CRIT est un `user_id` : l'identifiant Discord pour les comptes venus de
    Discord (tous à ce jour), un petit entier (< DISCORD_MIN) pour un compte créé autrement.
    `identities` relie chaque moyen de connexion (Discord, plus tard d'autres) à un compte.
    """
    conn.execute(
        """CREATE TABLE identities (
            provider TEXT NOT NULL CHECK (provider <> ''),
            subject TEXT NOT NULL CHECK (subject <> ''),
            user_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (provider, subject)
        ) STRICT, WITHOUT ROWID"""
    )
    conn.execute("CREATE INDEX idx_identities_user ON identities(user_id)")
    # Tous les comptes connus viennent de Discord : leur identité Discord est leur user_id.
    conn.execute(
        """INSERT INTO identities (provider, subject, user_id, created_at)
           SELECT 'discord', CAST(user_id AS TEXT), user_id, CAST(strftime('%s', 'now') AS INTEGER) FROM (
               SELECT user_id FROM users UNION SELECT user_id FROM members UNION SELECT user_id FROM reviews
               UNION SELECT user_id FROM watchlist UNION SELECT user_id FROM profiles
               UNION SELECT user_id FROM preferences UNION SELECT owner_id FROM shared_lists
               UNION SELECT user_id FROM api_tokens WHERE user_id IS NOT NULL
           ) WHERE user_id >= ?""",
        (DISCORD_MIN,),
    )
    # Une application (Iocast…) demande l'accès à un compte ; le membre l'approuve avec le code
    # court, depuis Discord aujourd'hui, depuis le site demain. Le code secret de l'appareil
    # n'est gardé qu'en empreinte ; le jeton n'est créé qu'au moment où l'appareil le retire.
    conn.execute(
        """CREATE TABLE api_pairings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_hash TEXT NOT NULL UNIQUE,
            user_code TEXT NOT NULL UNIQUE,
            label TEXT NOT NULL CHECK (label <> ''),
            requested_user_id INTEGER,
            user_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'denied', 'delivered')),
            notified INTEGER NOT NULL DEFAULT 0 CHECK (notified IN (0, 1)),
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            decided_at INTEGER,
            token_id INTEGER REFERENCES api_tokens(id) ON DELETE SET NULL,
            CHECK (status = 'pending' OR user_id IS NOT NULL OR status = 'denied')
        ) STRICT"""
    )
    conn.execute("CREATE INDEX idx_api_pairings_notify ON api_pairings(status, notified)")


# Les identifiants Discord (snowflakes) dépassent tous 10^15 ; en dessous : comptes créés sans Discord.
DISCORD_MIN = 10**15

def _v3(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE api_tokens ADD COLUMN permissions TEXT")
    conn.execute("ALTER TABLE api_pairings ADD COLUMN permissions TEXT")


def _v4(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE guilds ADD COLUMN name TEXT")


def _v5(conn: sqlite3.Connection) -> None:
    # Notes écrites par une application (Iocast…) que le bot doit annoncer sur Discord.
    conn.execute(
        """CREATE TABLE review_announces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
            client TEXT NOT NULL,
            updated INTEGER NOT NULL CHECK (updated IN (0, 1)),
            created_at INTEGER NOT NULL,
            handled_at INTEGER
        ) STRICT"""
    )
    conn.execute("CREATE INDEX review_announces_pending ON review_announces (handled_at)")


def _v6(conn: sqlite3.Connection) -> None:
    # Ce qu'une application (Iocast…) diffuse sur le Go Live de son membre : une ligne par membre, la dernière
    # demande gagne. Le bot la relaie (statut du salon vocal, fiche dans son tchat) et y écrit le résultat.
    conn.execute(
        """CREATE TABLE app_streams (
            user_id INTEGER PRIMARY KEY,
            client TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('film', 'fin')),
            media_type TEXT,
            source_id TEXT,
            title TEXT,
            requested_at INTEGER NOT NULL,
            handled_at INTEGER,
            result TEXT,
            guild_name TEXT,
            channel_name TEXT
        ) STRICT"""
    )


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _v1,
    2: _v2,
    3: _v3,
    4: _v4,
    5: _v5,
    6: _v6,
}
VERSION = max(MIGRATIONS)


# ---------------------------------------------------------------------------------------
# Ouverture
# ---------------------------------------------------------------------------------------

def preparer(chemin: Path) -> int:
    """Crée la base ou la migre jusqu'à `VERSION`. Renvoie la version atteinte.

    Sûr si le bot et l'API démarrent ensemble : la migration se fait sous verrou
    d'écriture (BEGIN IMMEDIATE) et la version est relue une fois le verrou pris.
    """
    chemin.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(chemin, isolation_level=None, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > VERSION:
            raise RuntimeError(f"La base est en version {version}, ce code ne connaît que la {VERSION}.")
        if version == VERSION:
            return version
        if _tables(conn):
            _sauvegarder(conn, chemin, version)
        conn.execute("PRAGMA foreign_keys=OFF")  # le temps de reconstruire les tables
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for cible in range(version + 1, VERSION + 1):
                MIGRATIONS[cible](conn)
                log.info("Base migrée en version %s.", cible)
            erreurs = conn.execute("PRAGMA foreign_key_check").fetchall()
            if erreurs:
                raise RuntimeError(f"Références cassées après migration : {erreurs[:5]}")
            conn.execute(f"PRAGMA user_version={VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("VACUUM")
        return VERSION
    finally:
        conn.close()


def _sauvegarder(conn: sqlite3.Connection, chemin: Path, version: int) -> Path:
    dossier = chemin.parent / "sauvegardes"
    dossier.mkdir(parents=True, exist_ok=True)
    cible = dossier / f"{chemin.stem}-v{version}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    dest = sqlite3.connect(cible)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    log.info("Copie de la base avant migration : %s", cible)
    return cible
