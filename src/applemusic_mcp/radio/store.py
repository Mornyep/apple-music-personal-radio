"""Local listening database: one SQLite file that merges the three data layers.

* web layer   — library songs, Replay summaries, recent-played polls,
                recommendations, heavy rotation (``websync``)
* Mac layer   — per-track counters read from Music.app and the play/skip events
                derived from their changes (``local``)
* import layer — rows from Apple's privacy export (``importer``)

This module owns the schema and the connection rules only. It never talks to the
network or to Music.app, and it never stores credentials.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

DB_NAME = "radio.sqlite3"

# One entry per schema version, applied in order. Never edit a published entry:
# append a new one instead.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

    -- Mac layer: current counters per Music.app track.
    CREATE TABLE local_tracks (
        persistent_id TEXT PRIMARY KEY,
        database_id   INTEGER,
        name TEXT, artist TEXT, album TEXT, album_artist TEXT, genre TEXT,
        duration_s REAL, year INTEGER, date_added TEXT,
        cloud_status TEXT, track_class TEXT,
        played_count  INTEGER NOT NULL DEFAULT 0, played_date  TEXT,
        skipped_count INTEGER NOT NULL DEFAULT 0, skipped_date TEXT,
        rating INTEGER NOT NULL DEFAULT 0, rating_kind TEXT,
        favorited INTEGER NOT NULL DEFAULT 0, disliked INTEGER NOT NULL DEFAULT 0,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, removed_at TEXT
    );
    CREATE TABLE collector_runs (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL, finished_at TEXT,
        status TEXT NOT NULL,
        track_count INTEGER, new_tracks INTEGER, removed_tracks INTEGER,
        play_events INTEGER, skip_events INTEGER, flag_events INTEGER,
        duration_ms INTEGER, detail TEXT
    );
    CREATE TABLE flag_events (
        id INTEGER PRIMARY KEY,
        persistent_id TEXT NOT NULL,
        field TEXT NOT NULL, old_value TEXT, new_value TEXT,
        observed_at TEXT NOT NULL
    );

    -- Every source's listening observations, tagged by source.
    CREATE TABLE play_events (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        kind   TEXT NOT NULL,
        persistent_id TEXT, catalog_id TEXT,
        name TEXT, artist TEXT, album TEXT,
        occurred_at TEXT NOT NULL,
        time_exact  INTEGER NOT NULL DEFAULT 0,
        window_start TEXT, window_end TEXT,
        count INTEGER NOT NULL DEFAULT 1,
        duration_ms INTEGER, end_reason TEXT,
        dedupe_key TEXT UNIQUE,
        extra TEXT
    );
    CREATE INDEX play_events_time ON play_events(occurred_at);
    CREATE INDEX play_events_pid  ON play_events(persistent_id);
    CREATE INDEX play_events_cat  ON play_events(catalog_id);

    -- Web layer.
    CREATE TABLE catalog_tracks (
        catalog_id TEXT PRIMARY KEY,
        name TEXT, artist TEXT, album TEXT, duration_ms INTEGER,
        isrc TEXT, audio_locale TEXT, genres TEXT, release_date TEXT,
        content_rating TEXT, fetched_at TEXT NOT NULL
    );
    CREATE TABLE library_songs (
        library_id TEXT PRIMARY KEY,
        catalog_id TEXT, purchased INTEGER NOT NULL DEFAULT 0,
        name TEXT, artist TEXT, album TEXT, duration_ms INTEGER,
        genres TEXT, release_date TEXT,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, removed_at TEXT
    );
    CREATE INDEX library_songs_cat ON library_songs(catalog_id);
    CREATE TABLE track_links (
        persistent_id TEXT PRIMARY KEY,
        library_id TEXT, catalog_id TEXT,
        method TEXT NOT NULL, confidence REAL NOT NULL, linked_at TEXT NOT NULL
    );
    CREATE INDEX track_links_cat ON track_links(catalog_id);
    CREATE TABLE replay_summaries (
        summary_id TEXT PRIMARY KEY,
        period TEXT NOT NULL, year INTEGER NOT NULL, month INTEGER,
        attributes TEXT, fetched_at TEXT NOT NULL
    );
    CREATE TABLE replay_items (
        summary_id TEXT NOT NULL, kind TEXT NOT NULL, rank INTEGER NOT NULL,
        item_id TEXT NOT NULL, name TEXT, artist TEXT,
        play_count INTEGER, listen_minutes INTEGER,
        first_played TEXT, last_played TEXT,
        PRIMARY KEY (summary_id, kind, item_id)
    );
    CREATE TABLE recent_polls (
        id INTEGER PRIMARY KEY, fetched_at TEXT NOT NULL, catalog_ids TEXT NOT NULL
    );
    CREATE TABLE recommendation_items (
        fetched_on TEXT NOT NULL, group_id TEXT NOT NULL, group_pos INTEGER NOT NULL,
        group_title TEXT, group_kind TEXT, next_update TEXT,
        position INTEGER NOT NULL, item_type TEXT, item_id TEXT NOT NULL,
        name TEXT, artist TEXT,
        PRIMARY KEY (fetched_on, group_id, item_id)
    );
    CREATE TABLE heavy_rotation (
        fetched_on TEXT NOT NULL, position INTEGER NOT NULL,
        item_type TEXT, item_id TEXT NOT NULL, name TEXT, artist TEXT,
        PRIMARY KEY (fetched_on, item_id)
    );
    CREATE TABLE sync_runs (
        id INTEGER PRIMARY KEY, task TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT,
        status TEXT NOT NULL, requests INTEGER NOT NULL DEFAULT 0, detail TEXT
    );
    CREATE INDEX sync_runs_task ON sync_runs(task, started_at);

    -- Import layer.
    CREATE TABLE import_files (
        sha256 TEXT PRIMARY KEY, filename TEXT, kind TEXT,
        imported_at TEXT NOT NULL, rows_total INTEGER, rows_imported INTEGER
    );
    """,
    """
    -- What the user told us: "love" raises a track, "block" keeps a track or an
    -- artist out of the radio. A row is never edited; taking it back sets revoked_at.
    CREATE TABLE preferences (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL,
        verdict TEXT NOT NULL,
        catalog_id TEXT, name TEXT, artist TEXT,
        match_key TEXT NOT NULL,
        note TEXT, apple_write TEXT,
        created_at TEXT NOT NULL, revoked_at TEXT
    );
    CREATE INDEX preferences_key ON preferences(match_key, verdict);

    -- Songs outside the library that Apple's recommendations point at.
    CREATE TABLE discovery_tracks (
        catalog_id TEXT PRIMARY KEY,
        source TEXT NOT NULL, source_ref TEXT, source_name TEXT,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
    );

    -- One row per track, local day and kind. The same play can be reported by
    -- several sources (Mac counters, the recent list, an export), so per day the
    -- largest count any single source saw is taken instead of their sum.
    CREATE VIEW daily_plays AS
    SELECT track_key, day, kind, MAX(n) AS n FROM (
        SELECT COALESCE(e.catalog_id, l.catalog_id, 'pid:' || e.persistent_id) AS track_key,
               date(e.occurred_at, 'localtime') AS day,
               e.kind AS kind, e.source AS source, SUM(e.count) AS n
        FROM play_events e LEFT JOIN track_links l ON l.persistent_id = e.persistent_id
        GROUP BY 1, 2, 3, 4
    ) GROUP BY track_key, day, kind;
    """,
    """
    -- The only playlists the radio may write to. Publishing looks a playlist up
    -- here by theme; a playlist id never comes from a model or from user input.
    CREATE TABLE managed_playlists (
        theme TEXT PRIMARY KEY,
        playlist_id TEXT NOT NULL UNIQUE,
        program TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    -- One row per edition a DJ (or the rule-based stand-in) produced.
    CREATE TABLE editions (
        id INTEGER PRIMARY KEY,
        theme TEXT NOT NULL, edition_date TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        origin TEXT NOT NULL,
        status TEXT NOT NULL,
        title TEXT, description TEXT,
        track_ids TEXT NOT NULL,
        reasons TEXT, context TEXT, run_info TEXT, snapshot TEXT,
        cover_path TEXT, cover_status TEXT,
        created_at TEXT NOT NULL, published_at TEXT,
        UNIQUE (theme, edition_date, revision)
    );

    -- Every attempt to produce an edition, so a failed run is retried once and
    -- then replaced by the stand-in instead of being retried forever.
    CREATE TABLE dj_runs (
        id INTEGER PRIMARY KEY,
        theme TEXT NOT NULL, edition_date TEXT NOT NULL,
        started_at TEXT NOT NULL, finished_at TEXT,
        outcome TEXT NOT NULL, detail TEXT
    );
    CREATE INDEX dj_runs_edition ON dj_runs(theme, edition_date);

    -- Songs that entered the library only because an edition contained them. This
    -- ledger is the ONLY set of library songs the radio may ever remove — by hand
    -- (radio_control) or by the owner's clean-up rule (radio/cleanup.py).
    CREATE TABLE radio_library_adds (
        catalog_id TEXT PRIMARY KEY,
        library_id TEXT, name TEXT, artist TEXT,
        theme TEXT NOT NULL, edition_id INTEGER NOT NULL,
        added_at TEXT NOT NULL, reviewed_at TEXT, decision TEXT
    );
    """,
    """
    -- What the listener is into or busy with right now: a collaboration they are
    -- taking part in, a series they are following, an exam today. It outranks
    -- general taste while it lasts and expires by itself.
    -- origin: user | listening | calendar | scout.  status: active | proposed |
    -- ended | dismissed ("proposed" entries wait for the user's yes).
    CREATE TABLE focus (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL, match_key TEXT NOT NULL,
        keywords TEXT NOT NULL DEFAULT '[]', note TEXT,
        origin TEXT NOT NULL, status TEXT NOT NULL,
        starts_on TEXT, until TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX focus_key ON focus(match_key, status);
    """,
    """
    -- Playlists made on the spot for a scene the listener described in a chat.
    -- Kept so the radio knows which playlists it created besides the managed ones;
    -- they are written once and never touched again.
    CREATE TABLE scene_playlists (
        playlist_id TEXT PRIMARY KEY,
        name TEXT NOT NULL, description TEXT, scene TEXT,
        track_ids TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    -- Remote access (OAuth for the HTTP entry). Authorization codes and tokens are
    -- random 256-bit values stored as SHA-256 hashes only, so a leaked file does not
    -- give anyone a usable token. Two things in it are not protected that way: a
    -- client secret (stored as issued; useless without a pairing code) and the hash
    -- of a pairing code (eight digits, so the hash can be reversed; it lives ten
    -- minutes). Anyone who can read this file can already write to it.
    CREATE TABLE oauth_clients (
        client_id TEXT PRIMARY KEY,
        info TEXT NOT NULL,
        created_at INTEGER NOT NULL, last_used_at INTEGER
    );
    -- An authorization request waiting for the pairing code to be typed in.
    CREATE TABLE oauth_pending (
        txn_hash TEXT PRIMARY KEY,
        client_id TEXT NOT NULL, params TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE TABLE oauth_codes (
        code_hash TEXT PRIMARY KEY,
        client_id TEXT NOT NULL, data TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    );
    -- kind: access | refresh. A family is one pairing; revoking it ends that pairing.
    CREATE TABLE oauth_tokens (
        token_hash TEXT PRIMARY KEY,
        kind TEXT NOT NULL, family TEXT NOT NULL, client_id TEXT NOT NULL,
        scopes TEXT NOT NULL, resource TEXT,
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
        rotated_at INTEGER, revoked_at INTEGER
    );
    CREATE INDEX oauth_tokens_family ON oauth_tokens(family);
    """,
    """
    -- A refresh token has at most one living successor: parent_hash says which
    -- refresh token a pair was issued for, superseded_at marks a pair that was
    -- replaced because its parent was exchanged again.
    ALTER TABLE oauth_tokens ADD COLUMN parent_hash TEXT;
    ALTER TABLE oauth_tokens ADD COLUMN superseded_at INTEGER;
    CREATE INDEX oauth_tokens_parent ON oauth_tokens(parent_hash);
    """,
    """
    -- A scene playlist gets a cover of its own: which palette and drawn motif it
    -- uses, where the picture is, and whether it reached the playlist.
    ALTER TABLE scene_playlists ADD COLUMN look TEXT;
    ALTER TABLE scene_playlists ADD COLUMN motif TEXT;
    ALTER TABLE scene_playlists ADD COLUMN cover_path TEXT;
    ALTER TABLE scene_playlists ADD COLUMN cover_status TEXT;
    """,
    """
    -- Automatic clean-up of songs the radio brought into the library (the owner's
    -- rule of 2026-11-10): released_at is when the playlist that brought a song in
    -- let go of it; reason says why it was kept or removed.
    ALTER TABLE radio_library_adds ADD COLUMN released_at TEXT;
    ALTER TABLE radio_library_adds ADD COLUMN reason TEXT;
    """,
    """
    -- Tempo and loudness of a recording, measured on Apple's preview clip by the
    -- separate analysis tool and brought in with ``apple-music-radio features
    -- import``. One row per ISRC; the radio works the same while this is empty.
    CREATE TABLE audio_features (
        isrc TEXT PRIMARY KEY,
        seconds REAL,           -- length of the clip that was analysed
        tempo REAL,             -- beats a minute, from the beat tracker
        tempo_second REAL,      -- the same from an independent second method
        steady REAL,            -- share of beat gaps within 10 % of the usual one
        meter INTEGER,          -- beats in a bar
        lufs REAL,              -- EBU R128 integrated loudness of the clip
        onset_rate REAL,        -- note onsets a second
        analysed_at TEXT NOT NULL,
        imported_at TEXT NOT NULL
    );
    """,
    """
    -- Every time a route outside the library named a song: the song by its title
    -- and artist key, the catalog id it was found under (NULL: looked up, not in
    -- the catalog), what it was similar to and how strongly. ``discovery_tracks``
    -- keeps one route per song; this keeps all of them, and spares the catalog a
    -- second lookup.
    CREATE TABLE discovery_routes (
        source TEXT NOT NULL,
        match_key TEXT NOT NULL,
        catalog_id TEXT,
        seed TEXT,
        score REAL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        PRIMARY KEY (source, match_key)
    );
    """,
]


def default_dir() -> Path:
    """Where the database lives. ``APPLEMUSIC_RADIO_DIR`` wins; otherwise it sits
    under ``Library/Application Support`` of ``APPLEMUSIC_MCP_HOME`` (so the test
    suite's throwaway home also isolates this database) or of the real home — on
    Windows, under ``%APPDATA%``."""
    env = os.environ.get("APPLEMUSIC_RADIO_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("APPLEMUSIC_MCP_HOME")
    if sys.platform == "win32" and not base and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "apple-music-radio"
    home = Path(base).expanduser() if base else Path.home()
    return home / "Library" / "Application Support" / "apple-music-radio"


def utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def iso(value: Optional[str]) -> Optional[str]:
    """Normalise an ISO-8601 UTC timestamp to whole seconds (``…T12:00:00Z``).
    Music.app hands back ``…T12:00:00.000Z``; Apple's API hands back ``…T12:00:00Z``.
    Anything unparseable is dropped rather than stored half-right."""
    if not value or not isinstance(value, str) or len(value) < 19:
        return None
    head = value[:19]
    try:
        time.strptime(head, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return head + "Z"


class Store:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else default_dir() / DB_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.is_symlink():
            raise RuntimeError("UNSAFE_DATABASE_PATH")
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        self._migrate()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction: commits on success, rolls back on any error."""
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        db = self.connect()
        try:
            yield db
        finally:
            db.close()

    def _migrate(self) -> None:
        db = self.connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                # A newer program has already been here. Migrations only ever ADD
                # tables and columns, so this older code can keep working with what
                # it knows. Refusing instead took the long-running remote server
                # down the moment a background job upgraded the database
                # (2026-11-10).
                return
            for index in range(version, len(MIGRATIONS)):
                db.execute("BEGIN IMMEDIATE")
                try:
                    # Another process may have taken this step between the read
                    # above and this lock; taking it twice would fail.
                    if db.execute("PRAGMA user_version").fetchone()[0] <= index:
                        for statement in _split(MIGRATIONS[index]):
                            db.execute(statement)
                        db.execute(f"PRAGMA user_version={index + 1}")
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
        finally:
            db.close()

    def version(self) -> int:
        with self.read() as db:
            return db.execute("PRAGMA user_version").fetchone()[0]

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self.read() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _split(script: str) -> list[str]:
    """Split a migration into statements. Comments are stripped first so a ``;``
    inside a comment cannot cut a statement in half."""
    lines = [line.split("--", 1)[0] for line in script.splitlines()]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
