import os
import sqlite3
import stat

import pytest

from applemusic_mcp.radio import store as store_mod
from applemusic_mcp.radio.store import Store, iso, set_meta


def test_default_dir_follows_test_home(monkeypatch, tmp_path):
    monkeypatch.delenv("APPLEMUSIC_RADIO_DIR", raising=False)
    monkeypatch.setenv("APPLEMUSIC_MCP_HOME", str(tmp_path))
    expected = tmp_path / "Library" / "Application Support" / "apple-music-radio"
    assert store_mod.default_dir() == expected


def test_default_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "elsewhere"))
    assert store_mod.default_dir() == tmp_path / "elsewhere"


def test_creates_private_database_and_schema(tmp_path):
    s = Store(tmp_path / "db" / "radio.sqlite3")
    assert stat.S_IMODE(os.stat(s.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(s.path.parent).st_mode) == 0o700
    assert s.version() == len(store_mod.MIGRATIONS)
    with s.read() as db:
        tables = {
            r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"local_tracks", "play_events", "library_songs", "replay_items", "sync_runs"} <= tables


def test_reopening_does_not_reapply_migrations(tmp_path):
    path = tmp_path / "radio.sqlite3"
    s = Store(path)
    with s.tx() as db:
        set_meta(db, "k", "v")
    again = Store(path)
    assert again.get_meta("k") == "v"
    assert again.version() == len(store_mod.MIGRATIONS)


def test_refuses_symlinked_database(tmp_path):
    real = tmp_path / "real.sqlite3"
    real.write_bytes(b"")
    link = tmp_path / "radio.sqlite3"
    link.symlink_to(real)
    with pytest.raises(RuntimeError, match="UNSAFE_DATABASE_PATH"):
        Store(link)


def test_older_code_keeps_working_on_a_database_from_newer_code(tmp_path):
    """Found live: a background job upgraded the database while the long-running
    remote server still ran the older code, and every tool call began to fail."""
    path = tmp_path / "radio.sqlite3"
    Store(path)
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE scene_playlists ADD COLUMN something_newer TEXT")  # additive, as always
    db.execute(f"PRAGMA user_version={len(store_mod.MIGRATIONS) + 1}")
    db.commit()
    db.close()
    older = Store(path)  # does not refuse, does not touch the version
    with older.tx() as db:
        db.execute(
            "INSERT INTO scene_playlists(playlist_id, name, track_ids, status, created_at) "
            "VALUES('p.abcdef1', 'n', '[]', 'created', '2026-11-10T00:00:00Z')"
        )
    with older.read() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(store_mod.MIGRATIONS) + 1
        assert db.execute("SELECT COUNT(*) FROM scene_playlists").fetchone()[0] == 1


def test_tx_rolls_back_on_error(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with pytest.raises(ValueError):
        with s.tx() as db:
            set_meta(db, "k", "v")
            raise ValueError("boom")
    assert s.get_meta("k") is None


def test_a_step_another_process_just_took_is_not_taken_again(tmp_path, monkeypatch):
    """Two processes open the database at once: both read the old version, one
    migrates, and the other must notice once it holds the lock."""
    path = tmp_path / "radio.sqlite3"
    Store(path)
    latest = len(store_mod.MIGRATIONS)

    class Stale:  # a connection whose first look at the version is one step behind
        def __init__(self, db):
            self.db, self.looked = db, False

        def execute(self, sql, *args):
            if sql == "PRAGMA user_version" and not self.looked:
                self.looked = True
                return _Row((latest - 1,))
            return self.db.execute(sql, *args)

        def close(self):
            self.db.close()

    class _Row:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    connect = Store.connect
    monkeypatch.setattr(Store, "connect", lambda self: Stale(connect(self)))
    Store(path)  # would fail with "table audio_features already exists"
    monkeypatch.undo()
    assert Store(path).version() == latest


def test_failed_migration_leaves_version_untouched(tmp_path, monkeypatch):
    path = tmp_path / "radio.sqlite3"
    Store(path)
    monkeypatch.setattr(
        store_mod,
        "MIGRATIONS",
        [*store_mod.MIGRATIONS, "CREATE TABLE ok_one (x); CREATE TABLE meta (y);"],
    )
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(store_mod.MIGRATIONS) - 1
    assert db.execute("SELECT name FROM sqlite_master WHERE name='ok_one'").fetchone() is None
    db.close()


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2025-03-31T11:43:21.000Z", "2025-03-31T11:43:21Z"),
        ("2026-10-17T07:37:40Z", "2026-10-17T07:37:40Z"),
        (None, None),
        ("", None),
        ("not a date at all!!", None),
        ("2026-13-40T99:99:99Z", None),
    ],
)
def test_iso_normalisation(value, expected):
    assert iso(value) == expected


def test_split_ignores_semicolons_in_comments():
    statements = store_mod._split(
        "CREATE TABLE a (x); -- note; with semicolon\nCREATE TABLE b (y);"
    )
    assert statements == ["CREATE TABLE a (x)", "CREATE TABLE b (y)"]
