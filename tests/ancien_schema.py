"""Schéma de la base avant les versions (jusqu'à décembre 2026), pour tester sa reprise."""

ANCIEN_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS guild_settings (
        guild_id INTEGER NOT NULL,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (guild_id, key)
    )""",
    """CREATE TABLE IF NOT EXISTS members (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        source_id TEXT NOT NULL,
        media_type TEXT NOT NULL,
        title TEXT NOT NULL,
        subtitle TEXT NOT NULL DEFAULT '',
        year INTEGER,
        poster_url TEXT,
        url TEXT,
        overview TEXT NOT NULL DEFAULT '',
        genres TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        UNIQUE(source, source_id, media_type)
    )""",
    """CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        media_id INTEGER NOT NULL,
        rating REAL NOT NULL,
        comment TEXT NOT NULL DEFAULT '',
        experienced_at TEXT NOT NULL DEFAULT '',
        spoiler INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        UNIQUE(user_id, media_id)
    )""",
    """CREATE TABLE IF NOT EXISTS profiles (
        user_id INTEGER PRIMARY KEY,
        xp INTEGER NOT NULL DEFAULT 0,
        daily_xp INTEGER NOT NULL DEFAULT 0,
        daily_date TEXT NOT NULL DEFAULT '',
        daily_awards INTEGER NOT NULL DEFAULT 0,
        last_level INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS favorites (
        user_id INTEGER NOT NULL,
        slot INTEGER NOT NULL,
        media_id INTEGER NOT NULL,
        PRIMARY KEY (user_id, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS watchlist (
        user_id INTEGER NOT NULL,
        media_id INTEGER NOT NULL,
        added_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, media_id)
    )""",
    """CREATE TABLE IF NOT EXISTS preferences (
        user_id INTEGER PRIMARY KEY,
        default_date TEXT NOT NULL DEFAULT 'empty',
        default_list_edit TEXT NOT NULL DEFAULT 'owner',
        default_search_type TEXT NOT NULL DEFAULT 'all',
        announce_notes INTEGER NOT NULL DEFAULT 1,
        stream_remind INTEGER NOT NULL DEFAULT 0,
        stream_voice_status INTEGER NOT NULL DEFAULT 1,
        star_skin TEXT NOT NULL DEFAULT 'classique',
        unlocked_skins TEXT NOT NULL DEFAULT '',
        bookmark_notify INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS shared_lists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        edit_mode TEXT NOT NULL DEFAULT 'owner',
        allowed_types TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS shared_list_editors (
        list_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (list_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS shared_list_items (
        list_id INTEGER NOT NULL,
        media_id INTEGER NOT NULL,
        added_by INTEGER NOT NULL,
        added_at INTEGER NOT NULL,
        PRIMARY KEY (list_id, media_id)
    )""",
    """CREATE TABLE IF NOT EXISTS stream_links (
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        hit_json TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        post_channel_id INTEGER NOT NULL DEFAULT 0,
        voice_status INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS stream_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        hit_json TEXT NOT NULL,
        starts_at INTEGER NOT NULL,
        notified INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS stream_plan_interest (
        plan_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (plan_id, user_id)
    )""",
    # Quêtes hebdomadaires : état par membre, 3 emplacements, semaines validées.
    """CREATE TABLE IF NOT EXISTS quest_profile (
        user_id INTEGER PRIMARY KEY,
        week TEXT NOT NULL DEFAULT '',
        rerolled INTEGER NOT NULL DEFAULT 0,
        streak INTEGER NOT NULL DEFAULT 0,
        best_streak INTEGER NOT NULL DEFAULT 0,
        last_full_week TEXT NOT NULL DEFAULT '',
        quests_done INTEGER NOT NULL DEFAULT 0,
        theme_month TEXT NOT NULL DEFAULT '',
        theme_count INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS quest_slots (
        user_id INTEGER NOT NULL,
        slot INTEGER NOT NULL,
        quest_id TEXT NOT NULL,
        progress INTEGER NOT NULL DEFAULT 0,
        done_week TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (user_id, slot)
    )""",
    """CREATE TABLE IF NOT EXISTS quest_weeks (
        user_id INTEGER NOT NULL,
        week TEXT NOT NULL,
        month TEXT NOT NULL,
        completed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, week)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_members_user ON members(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_reviews_media ON reviews(media_id)",
    "CREATE INDEX IF NOT EXISTS idx_watchlist_media ON watchlist(media_id)",
    "CREATE INDEX IF NOT EXISTS idx_shared_lists_guild ON shared_lists(guild_id)",
    "CREATE INDEX IF NOT EXISTS idx_stream_plans_due ON stream_plans(notified, starts_at)",
)
