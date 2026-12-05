import json

import pytest

from applemusic_mcp.radio import local
from applemusic_mcp.radio.store import Store

T0 = "2026-11-10T04:00:00Z"
T1 = "2026-11-10T04:05:00Z"
T2 = "2026-11-10T04:10:00Z"


def track(pid="AAAA", **over):
    row = dict(
        persistent_id=pid,
        database_id=1,
        name="Song " + pid,
        artist="Artist",
        album="Album",
        album_artist="Artist",
        genre="Pop",
        duration_s=200.0,
        year=2020,
        date_added="2024-01-01T00:00:00Z",
        cloud_status="subscription",
        track_class="sharedTrack",
        played_count=5,
        played_date="2026-11-01T00:00:00Z",
        skipped_count=1,
        skipped_date="2026-10-01T00:00:00Z",
        rating=0,
        rating_kind="computed",
        favorited=0,
        disliked=0,
    )
    row.update(over)
    return row


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "radio.sqlite3")


def events(store, kind=None):
    with store.read() as db:
        sql = "SELECT * FROM play_events" + (" WHERE kind=?" if kind else "") + " ORDER BY id"
        return [dict(r) for r in db.execute(sql, (kind,) if kind else ())]


def test_first_reading_is_a_baseline_without_events(store):
    out = local.apply_snapshot(store, [track("A"), track("B", played_count=40)], T0)
    assert out["status"] == "baseline" and out["play_events"] == 0 and out["new_tracks"] == 0
    assert events(store) == []
    assert store.get_meta("local_baseline_at") == T0


def test_single_play_gets_exact_timestamp_and_window(store):
    local.apply_snapshot(store, [track("A")], T0)
    out = local.apply_snapshot(
        store, [track("A", played_count=6, played_date="2026-11-10T04:03:10Z")], T1
    )
    assert out["status"] == "ok" and out["play_events"] == 1
    (e,) = events(store)
    assert (e["source"], e["kind"], e["count"], e["time_exact"]) == ("mac_delta", "play", 1, 1)
    assert e["occurred_at"] == "2026-11-10T04:03:10Z"
    assert (e["window_start"], e["window_end"]) == (T0, T1)
    assert e["name"] == "Song A"


def test_several_plays_in_one_window_are_one_inexact_event(store):
    local.apply_snapshot(store, [track("A")], T0)
    local.apply_snapshot(
        store, [track("A", played_count=8, played_date="2026-11-10T04:04:00Z")], T1
    )
    (e,) = events(store)
    assert (e["count"], e["time_exact"], e["occurred_at"]) == (3, 0, "2026-11-10T04:04:00Z")


def test_count_up_without_newer_date_uses_observation_time(store):
    local.apply_snapshot(store, [track("A")], T0)
    local.apply_snapshot(store, [track("A", played_count=6)], T1)  # played_date unchanged
    (e,) = events(store)
    assert (e["occurred_at"], e["time_exact"]) == (T1, 0)


def test_skip_is_recorded_separately_from_play(store):
    local.apply_snapshot(store, [track("A")], T0)
    out = local.apply_snapshot(
        store, [track("A", skipped_count=2, skipped_date="2026-11-10T04:01:00Z")], T1
    )
    assert (out["play_events"], out["skip_events"]) == (0, 1)
    (e,) = events(store, "skip")
    assert e["occurred_at"] == "2026-11-10T04:01:00Z" and e["time_exact"] == 1


def test_counter_going_down_creates_no_event_but_updates_state(store):
    local.apply_snapshot(store, [track("A")], T0)
    out = local.apply_snapshot(store, [track("A", played_count=2)], T1)
    assert out["play_events"] == 0 and events(store) == []
    with store.read() as db:
        assert db.execute("SELECT played_count FROM local_tracks").fetchone()[0] == 2


def test_unchanged_reading_writes_no_track_rows(store):
    local.apply_snapshot(store, [track("A")], T0)
    local.apply_snapshot(store, [track("A")], T1)
    with store.read() as db:
        assert db.execute("SELECT last_seen FROM local_tracks").fetchone()[0] == T0


def test_new_track_after_baseline_has_no_backdated_events(store):
    local.apply_snapshot(store, [track("A")], T0)
    out = local.apply_snapshot(store, [track("A"), track("B", played_count=30)], T1)
    assert out["new_tracks"] == 1 and events(store) == []


def test_new_track_played_inside_the_window_counts(store):
    local.apply_snapshot(store, [track("A")], T0)
    fresh = track(
        "B", played_count=2, played_date="2026-11-10T04:04:00Z", date_added="2026-11-10T04:01:00Z"
    )
    synced_old = track("C", played_count=9, played_date="2026-11-10T04:02:00Z")
    out = local.apply_snapshot(store, [track("A"), fresh, synced_old], T1)
    assert out["play_events"] == 2
    by_pid = {e["persistent_id"]: e for e in events(store)}
    assert (by_pid["B"]["count"], by_pid["B"]["time_exact"]) == (2, 0)  # added and played in-window
    assert (by_pid["C"]["count"], by_pid["C"]["time_exact"]) == (
        1,
        1,
    )  # only the latest play is known


def test_removed_then_returning_track(store):
    local.apply_snapshot(store, [track("A"), track("B")], T0)
    out = local.apply_snapshot(store, [track("A")], T1)
    assert out["removed_tracks"] == 1
    with store.read() as db:
        assert (
            db.execute("SELECT removed_at FROM local_tracks WHERE persistent_id='B'").fetchone()[0]
            == T1
        )
    local.apply_snapshot(
        store, [track("A"), track("B", played_count=6, played_date="2026-11-10T04:08:00Z")], T2
    )
    with store.read() as db:
        assert (
            db.execute("SELECT removed_at FROM local_tracks WHERE persistent_id='B'").fetchone()[0]
            is None
        )
    assert len(events(store)) == 1  # the play made while it was "away" still counts once


def test_half_empty_reading_is_rejected(store):
    full = [track(f"T{i:04d}") for i in range(200)]
    local.apply_snapshot(store, full, T0)
    out = local.apply_snapshot(store, full[:50], T1)
    assert out["status"] == "suspicious_snapshot"
    with store.read() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM local_tracks WHERE removed_at IS NOT NULL").fetchone()[
                0
            ]
            == 0
        )
        assert (
            db.execute("SELECT status FROM collector_runs ORDER BY id DESC").fetchone()[0]
            == "suspicious_snapshot"
        )
    assert store.get_meta("local_last_ok") == T0  # the window is not advanced by a rejected reading


def test_flag_changes_are_logged(store):
    local.apply_snapshot(store, [track("A")], T0)
    out = local.apply_snapshot(store, [track("A", favorited=1, rating=80)], T1)
    assert out["flag_events"] == 2
    with store.read() as db:
        rows = {
            r["field"]: (r["old_value"], r["new_value"])
            for r in db.execute("SELECT * FROM flag_events")
        }
    assert rows == {"favorited": ("0", "1"), "rating": ("0", "80")}


def test_same_transition_is_not_stored_twice(store):
    local.apply_snapshot(store, [track("A")], T0)
    local.apply_snapshot(
        store, [track("A", played_count=6, played_date="2026-11-10T04:03:10Z")], T1
    )
    with store.tx() as db:  # simulate state lost after the event was written
        db.execute("UPDATE local_tracks SET played_count=5, played_date='2026-11-01T00:00:00Z'")
    out = local.apply_snapshot(
        store, [track("A", played_count=6, played_date="2026-11-10T04:03:10Z")], T2
    )
    assert out["play_events"] == 0 and len(events(store)) == 1


# --- reading -----------------------------------------------------------------


def jxa_payload(n=2, **over):
    data = {
        "persistentID": [f"P{i}" for i in range(n)],
        "databaseID": list(range(n)),
        "name": ["n"] * n,
        "artist": ["a"] * n,
        "album": ["al"] * n,
        "albumArtist": ["aa"] * n,
        "genre": ["g"] * n,
        "duration": [180.5] * n,
        "year": [2020] * n,
        "dateAdded": ["2024-08-20T08:36:54.000Z"] * n,
        "cloudStatus": ["subscription"] * n,
        "class": ["sharedTrack"] * n,
        "playedCount": [3] * n,
        "playedDate": ["2025-03-31T11:43:21.000Z", None][:n],
        "skippedCount": [0] * n,
        "skippedDate": [None] * n,
        "rating": [0] * n,
        "ratingKind": ["computed"] * n,
        "favorited": [True, False][:n],
        "disliked": [False] * n,
    }
    data["check"] = list(data["persistentID"])
    data.update(over)
    return json.dumps(data)


def test_read_library_normalises_values():
    rows = local.read_library(lambda script: jxa_payload())
    assert rows[0]["played_date"] == "2025-03-31T11:43:21Z" and rows[1]["played_date"] is None
    assert rows[0]["date_added"] == "2024-08-20T08:36:54Z"
    assert (rows[0]["favorited"], rows[1]["favorited"]) == (1, 0)
    assert rows[0]["track_class"] == "sharedTrack" and rows[0]["duration_s"] == 180.5


@pytest.mark.parametrize(
    "payload, code",
    [
        (jxa_payload(check=["P0", "PX"]), "LIBRARY_CHANGED_DURING_READ"),
        (jxa_payload(playedCount=[3]), "INCOMPLETE_READING"),
        (jxa_payload(persistentID=["P0", "P0"], check=["P0", "P0"]), "DUPLICATE_TRACK_IDS"),
        ("not json", "UNREADABLE_OUTPUT"),
    ],
)
def test_read_library_rejects_inconsistent_output(payload, code):
    with pytest.raises(local.LocalError, match=code):
        local.read_library(lambda script: payload)


def test_script_reads_every_field_and_never_writes():
    for prop in local.FIELDS:
        assert f"t['{prop}']()" in local.JXA_SCRIPT
    assert "=" not in local.JXA_SCRIPT.split("const o={};", 1)[1].replace("o['", "").replace(
        "']=t[", ""
    )


def test_collect_skips_without_touching_music_when_not_running(store):
    def must_not_read():
        raise AssertionError("library must not be read when Music.app is not running")

    out = local.collect(store, running=lambda: False, reader=must_not_read, now=T0)
    assert out == {"status": "skipped_not_running"}
    assert store.get_meta("local_last_skip") == T0
    with store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM collector_runs").fetchone()[0] == 0


def test_collect_records_reader_failure(store):
    def failing():
        raise local.LocalError("AUTOMATION_DENIED")

    out = local.collect(store, running=lambda: True, reader=failing, now=T0)
    assert out == {"status": "error", "code": "AUTOMATION_DENIED"}
    with store.read() as db:
        row = db.execute("SELECT status, detail FROM collector_runs").fetchone()
    assert (row["status"], row["detail"]) == ("error", "AUTOMATION_DENIED")


def test_default_runner_is_guarded_in_tests(store):
    # conftest replaces run_jxa and music_running; a plain collect() must not reach osascript.
    assert local.collect(store, now=T0) == {"status": "skipped_not_running"}
    with pytest.raises(RuntimeError, match="Blocked real AppleScript"):
        local.read_library()
