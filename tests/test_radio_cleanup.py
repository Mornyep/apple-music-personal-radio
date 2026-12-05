"""The owner's clean-up rule for songs the radio brought into the library."""

import datetime as dt
import json

import pytest
import tomllib

from applemusic_mcp.radio import cleanup, config, editions, scene
from applemusic_mcp.radio.store import Store
from tests.radio_helpers import NOW, FakeAccount, add_track, catalog_song, set_storefront

T0 = dt.datetime(2026, 11, 20, 3, 0, tzinfo=dt.timezone.utc)
DAY = dt.timedelta(days=1)
# When the radio published (and so brought songs in): fixed before T0, as it was
# when these tests were written — the real clock passed T0 on 2026-11-20.
PUBLISHED_AT = "2026-11-12T00:00:00Z"


@pytest.fixture(autouse=True)
def published_before_t0(monkeypatch):
    monkeypatch.setattr(editions, "utcnow", lambda: PUBLISHED_AT)


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        for i in range(1, 41):
            add_track(db, i, plays=5 + i, last_played="2026-11-05T00:00:00Z")
        for cid, name in (("900", "Fresh One"), ("901", "Fresh Two"), ("902", "Fresh Three")):
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
                (cid, name, "New Band", NOW),
            )
    set_storefront(s)
    return s


class Account(FakeAccount):
    def __init__(self, library=()):
        super().__init__(library)
        self.starred, self.starred_in_library = set(), set()
        self.catalog = {str(i): catalog_song(i) for i in [*range(1, 41), 900, 901, 902]}

    def get(self, path, params=None):
        ids = str((params or {}).get("ids", "")).split(",")
        return {"data": [self.catalog[i] for i in ids if i in self.catalog]}


@pytest.fixture
def live(store, settings):
    account = Account(library=[str(i) for i in range(1, 41)])
    editions.ensure_playlists(store, account, settings)
    account.writes.clear()
    return account


def edition(store, ids, day="2026-11-10", title="一期"):
    return editions.record(
        store, theme="commute", day=day, origin="dj", status="ready", title=title,
        description="。", track_ids=list(ids), reasons={}, context={}, run_info={},
    )  # fmt: skip


def nobody_holds(songs):
    """Music.app answers: on this Mac, in none of the owner's playlists."""
    return {(s["name"], s["artist"]): [] for s in songs}


def removed(account):
    return [w[1] for w in account.writes if w[0] == "remove"]


def ledger(store):
    with store.read() as db:
        return {
            r["catalog_id"]: (r["decision"], r["reason"])
            for r in db.execute("SELECT catalog_id, decision, reason FROM radio_library_adds")
        }


def play(store, catalog_id, when):
    with store.tx() as db:
        db.execute(
            "INSERT INTO play_events(catalog_id, kind, count, occurred_at, source, time_exact) "
            "VALUES(?, 'play', 1, ?, 'recent', 1)",
            (catalog_id, when.strftime("%Y-%m-%dT%H:%M:%SZ")),
        )


def rotate(store, live, settings):
    """Yesterday's edition brought 900 and 901 in; today's edition no longer has them."""
    editions.publish(store, live, settings, edition(store, ("1", "2", "900", "901")))
    editions.publish(
        store, live, settings, edition(store, ("3", "4"), day="2026-11-11", title="下一期")
    )
    live.writes.clear()


def test_nothing_happens_while_the_show_still_carries_the_song(store, settings, live):
    editions.publish(store, live, settings, edition(store, ("1", "2", "900")))
    live.writes.clear()
    play(store, "900", T0)
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert out["waiting"][0]["why"] == "still_in_its_playlist" and removed(live) == []
    assert ledger(store) == {"900": (None, None)}


def test_heard_once_and_not_starred_gets_seven_more_days_too(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)  # 900 was listened to; 901 was not
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == [] and out["waiting"] == [
        {"id": "900", "name": "Fresh One", "artist": "New Band", "why": "heard_once"},
        {"id": "901", "name": "Fresh Two", "artist": "New Band", "why": "not_heard_yet"},
    ]
    almost = cleanup.run(store, live, settings, now=T0 + 6.9 * DAY, holder=nobody_holds)
    assert removed(live) == [] and len(almost["waiting"]) == 2
    done = cleanup.run(store, live, settings, now=T0 + 7 * DAY, holder=nobody_holds)
    assert sorted(removed(live)) == ["i.900", "i.901"] and done["waiting"] == []
    assert ledger(store) == {
        "900": ("removed", "not_played_again"),
        "901": ("removed", "unheard_7_days"),
    }
    assert "900" not in live.library and "901" not in live.library


def test_a_song_the_owner_came_back_to_stays(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    play(store, "901", T0)
    play(store, "901", T0 + dt.timedelta(hours=2))  # twice, but in one sitting
    first = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert {r["why"] for r in first["waiting"]} == {"heard_once"} and first["kept"] == []
    play(store, "900", T0 + 2 * DAY)  # ... and 900 again two days later
    out = cleanup.run(store, live, settings, now=T0 + 2 * DAY, holder=nobody_holds)
    assert out["kept"] == [
        {"id": "900", "name": "Fresh One", "artist": "New Band", "why": "played_again"}
    ]
    assert [r["id"] for r in out["waiting"]] == ["901"] and removed(live) == []
    done = cleanup.run(store, live, settings, now=T0 + 8 * DAY, holder=nobody_holds)
    assert removed(live) == ["i.901"] and done["checked"] == 1
    assert ledger(store) == {
        "900": ("kept", "played_again"),
        "901": ("removed", "not_played_again"),
    }
    assert "900" in live.library


def test_coming_back_is_counted_from_the_day_the_song_arrived(store, settings, live):
    editions.publish(store, live, settings, edition(store, ("1", "2", "900")))
    play(store, "900", T0)  # while its show still has it ...
    editions.publish(
        store, live, settings, edition(store, ("3", "4"), day="2026-11-11", title="下一期")
    )
    live.writes.clear()
    play(store, "900", T0 + DAY)  # ... and once more after the show moved on
    out = cleanup.run(store, live, settings, now=T0 + DAY, holder=nobody_holds)
    assert [(r["id"], r["why"]) for r in out["kept"]] == [("900", "played_again")]


def test_a_star_keeps_the_song(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    live.starred = {"900"}  # starred on the catalog song ...
    live.starred_in_library = {"901"}  # ... or on the library copy: either counts
    out = cleanup.run(store, live, settings, now=T0 + 30 * DAY, holder=nobody_holds)
    assert sorted(r["id"] for r in out["kept"]) == ["900", "901"] and removed(live) == []
    assert ledger(store) == {"900": ("kept", "starred"), "901": ("kept", "starred")}


def test_a_star_this_mac_has_seen_keeps_the_song_too(store, settings, live):
    rotate(store, live, settings)
    with store.tx() as db:
        db.execute(
            "INSERT INTO local_tracks(persistent_id, name, artist, favorited, first_seen, last_seen) "
            "VALUES('PID900', 'Fresh One', 'New Band', 1, ?, ?)",
            (NOW, NOW),
        )
    play(store, "900", T0)
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert [r["id"] for r in out["kept"]] == ["900"] and removed(live) == []


def test_an_unheard_song_gets_seven_more_days(store, settings, live):
    rotate(store, live, settings)
    first = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert {r["why"] for r in first["waiting"]} == {"not_heard_yet"} and removed(live) == []
    almost = cleanup.run(store, live, settings, now=T0 + 6.9 * DAY, holder=nobody_holds)
    assert removed(live) == [] and len(almost["waiting"]) == 2
    done = cleanup.run(store, live, settings, now=T0 + 7 * DAY, holder=nobody_holds)
    assert sorted(removed(live)) == ["i.900", "i.901"]
    assert {r["why"] for r in done["removed"]} == {"unheard_7_days"}
    assert cleanup.run(store, live, settings, now=T0 + 8 * DAY, holder=nobody_holds)["checked"] == 0


def test_a_song_in_one_of_your_own_playlists_is_never_removed(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    play(store, "901", T0)

    def holder(songs):
        return {
            ("Fresh One", "New Band"): ["我自己的歌单"],
            ("Fresh Two", "New Band"): ["通勤电台｜下一期", "通勤电台"],  # only the radio's own
        }

    cleanup.run(store, live, settings, now=T0, holder=holder)  # their seven days start
    out = cleanup.run(store, live, settings, now=T0 + 7 * DAY, holder=holder)
    assert [(r["id"], r["why"]) for r in out["kept"]] == [("900", "in_your_playlist")]
    assert removed(live) == ["i.901"]
    assert ledger(store)["900"] == ("kept", "in_your_playlist")


def test_when_it_cannot_be_checked_nothing_is_removed(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    play(store, "901", T0)

    def music_closed(songs):
        raise cleanup.CleanupError("MUSIC_NOT_RUNNING")

    cleanup.run(store, live, settings, now=T0, holder=music_closed)  # their seven days start
    due = T0 + 7 * DAY
    out = cleanup.run(store, live, settings, now=due, holder=music_closed)
    assert removed(live) == [] and {r["why"] for r in out["postponed"]} == {"MUSIC_NOT_RUNNING"}

    def partly(songs):  # 900 has not reached this Mac yet; a playlist could not be read for 901
        return {("Fresh Two", "New Band"): ["?"]}

    out = cleanup.run(store, live, settings, now=due, holder=partly)
    assert removed(live) == []
    assert {r["id"]: r["why"] for r in out["postponed"]} == {
        "900": "not_on_this_mac_yet",
        "901": "playlist_unreadable",
    }
    live.fail_on = "favorite_read"  # the account cannot be asked about the star
    out = cleanup.run(store, live, settings, now=due, holder=nobody_holds)
    assert removed(live) == [] and {r["why"] for r in out["postponed"]} == {"HTTP_500"}
    assert ledger(store) == {"900": (None, None), "901": (None, None)}


def test_a_song_that_comes_back_on_air_starts_over(store, settings, live):
    rotate(store, live, settings)
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)  # released, unheard: waiting
    editions.publish(
        store, live, settings, edition(store, ("5", "900"), day="2026-11-12", title="又来")
    )
    live.writes.clear()
    out = cleanup.run(store, live, settings, now=T0 + 8 * DAY, holder=nobody_holds)
    assert removed(live) == ["i.901"]  # 901's seven days are over; 900 is on air again
    assert {
        "id": "900",
        "name": "Fresh One",
        "artist": "New Band",
        "why": "still_in_its_playlist",
    } in out["waiting"]
    with store.read() as db:
        row = db.execute(
            "SELECT released_at FROM radio_library_adds WHERE catalog_id='900'"
        ).fetchone()
    assert row["released_at"] is None


def test_scene_songs_wait_until_the_owner_deletes_the_playlist(store, settings, live):
    made = scene.create(
        store, live, settings, title="冬天的晚上", description="", scene="冬季",
        song_ids=["1", "2", "3", "4", "902"], now=T0 - 5 * DAY,
    )  # fmt: skip
    live.writes.clear()
    play(store, "902", T0)
    out = cleanup.run(store, live, settings, now=T0 + 60 * DAY, holder=nobody_holds)
    assert out["waiting"][0]["why"] == "still_in_its_playlist" and removed(live) == []

    del live.playlists[made["playlist_id"]]  # the owner deletes the playlist in Music
    out = cleanup.run(store, live, settings, now=T0 + 61 * DAY, holder=nobody_holds)
    assert removed(live) == ["i.902"] and ledger(store)["902"] == ("removed", "heard_not_starred")
    with store.read() as db:
        assert db.execute("SELECT status FROM scene_playlists").fetchone()["status"] == "deleted"


def winter(store, live, settings, title="冬天的晚上"):
    made = scene.create(
        store, live, settings, title=title, description="", scene="冬季",
        song_ids=["1", "2", "3", "4", "902"], now=T0 - 5 * DAY,
    )  # fmt: skip
    live.writes.clear()
    return made["playlist_id"]


def test_deleting_a_scene_playlist_takes_its_unheard_songs_at_once(store, settings, live):
    """Deleting the playlist is the owner saying "done with this" — no seven days."""
    pid = winter(store, live, settings)
    del live.playlists[pid]
    assert cleanup.run(store, live, settings, now=T0, holder=nobody_holds, dry_run=True)[
        "removed"
    ] == [{"id": "902", "name": "Song 902", "artist": "Artist", "why": "playlist_deleted"}]
    assert removed(live) == [] and ledger(store)["902"] == (None, None)  # a dry run

    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == ["i.902"] and out["waiting"] == []
    assert ledger(store)["902"] == ("removed", "playlist_deleted")


def test_a_deleted_scene_playlist_still_leaves_stars_and_your_own_playlists(store, settings, live):
    pid = winter(store, live, settings)
    del live.playlists[pid]
    out = cleanup.run(
        store, live, settings, now=T0,
        holder=lambda songs: {(s["name"], s["artist"]): ["我的歌单"] for s in songs},
    )  # fmt: skip
    assert removed(live) == [] and out["kept"][0]["why"] == "in_your_playlist"

    pid = winter(store, live, settings, title="另一张冬天")  # 902 is in the library: not re-added
    with store.tx() as db:
        db.execute("UPDATE radio_library_adds SET reviewed_at=NULL, decision=NULL, reason=NULL")
    del live.playlists[pid]
    live.starred.add("902")
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == [] and ledger(store)["902"] == ("kept", "starred")


def test_a_renamed_scene_playlist_is_still_its_playlist(store, settings, live):
    pid = winter(store, live, settings)
    live.playlists[pid]["name"] = "冬夜"  # renamed in Music by the owner
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert out["waiting"][0]["why"] == "still_in_its_playlist" and removed(live) == []
    with store.read() as db:
        assert db.execute("SELECT name, status FROM scene_playlists").fetchone()["name"] == "冬夜"


def test_a_song_taken_out_of_a_scene_playlist_goes_too(store, settings, live):
    """The playlist is kept, one song is taken out of it by hand: that song is let
    go like the songs of a deleted playlist, and the rest stay where they are."""
    made = scene.create(
        store, live, settings, title="冬天的晚上", description="", scene="冬季",
        song_ids=["1", "2", "3", "900", "902"], now=T0 - 5 * DAY,
    )  # fmt: skip
    pid = made["playlist_id"]
    live.writes.clear()
    live.playlists[pid]["tracks"].remove("902")  # the owner removes it in Music

    def synced(songs):  # this Mac agrees: 900 is still in the playlist, 902 is in none
        return {
            (s["name"], s["artist"]): ["冬天的晚上"] if s["name"] == "Song 900" else []
            for s in songs
        }

    def not_synced(songs):  # this Mac still shows both in the playlist
        return {(s["name"], s["artist"]): ["冬天的晚上"] for s in songs}

    out = cleanup.run(store, live, settings, now=T0, holder=not_synced)
    assert removed(live) == []  # the two sources disagree: wait
    assert {w["id"]: w["why"] for w in out["waiting"]} == {
        "900": "still_in_its_playlist",
        "902": "in_a_scene_playlist",
    }
    out = cleanup.run(store, live, settings, now=T0, holder=synced)
    assert removed(live) == ["i.902"]
    assert ledger(store)["902"] == ("removed", "taken_out_of_playlist")
    assert ledger(store)["900"] == (None, None) and "900" in live.library
    with store.read() as db:
        assert db.execute("SELECT status FROM scene_playlists").fetchone()["status"] == "filled"


def test_a_song_taken_out_but_starred_or_put_back_stays(store, settings, live):
    pid = winter(store, live, settings)
    live.playlists[pid]["tracks"].remove("902")
    live.starred.add("902")
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == [] and ledger(store)["902"] == ("kept", "starred")

    with store.tx() as db:  # the same again, but the owner puts it back before it is settled
        db.execute("UPDATE radio_library_adds SET reviewed_at=NULL, decision=NULL, reason=NULL")
    live.starred.clear()
    live.playlists[pid]["tracks"].append("902")
    out = cleanup.run(store, live, settings, now=T0 + DAY, holder=nobody_holds)
    assert removed(live) == [] and out["waiting"][0]["why"] == "still_in_its_playlist"
    with store.read() as db:
        assert db.execute("SELECT released_at FROM radio_library_adds").fetchone()[0] is None


def test_a_scene_song_that_a_daily_show_is_playing_is_not_pulled_from_under_it(
    store, settings, live
):
    pid = winter(store, live, settings)
    editions.publish(store, live, settings, edition(store, ("5", "6", "902")))
    live.writes.clear()
    del live.playlists[pid]  # the scene playlist is deleted while 902 is on air
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == [] and out["waiting"][0]["why"] == "still_in_its_playlist"
    editions.publish(
        store, live, settings, edition(store, ("7", "8"), day="2026-11-11", title="下一期")
    )
    live.writes.clear()
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    assert removed(live) == ["i.902"] and ledger(store)["902"] == ("removed", "playlist_deleted")


def test_a_change_to_a_scene_playlist_is_noticed_within_minutes(store, settings, live):
    asked = []

    def music(playlists):
        def runner(script, timeout):
            asked.append(script)
            return json.dumps({"playlists": playlists})

        return runner

    def changed(playlists):
        return cleanup.scene_playlists_changed(store, settings, music(playlists))

    # nothing to watch: Music.app is not even asked
    assert changed({}) is False and asked == []
    pid = winter(store, live, settings)
    full = {"冬天的晚上": ["A1", "A2", "A3"]}
    assert changed(full) is True  # the first look: nothing to compare with yet
    assert changed(full) is False and changed({"冬天的晚上": ["A3", "A2", "A1"]}) is False
    assert '"\\u51ac' in asked[-1] and "delete" not in asked[-1] and "make(" not in asked[-1]
    assert changed({"冬天的晚上": ["A1", "A2"]}) is True  # a song was taken out
    assert changed({"冬天的晚上": ["A1", "A2"]}) is False  # ...which is reported once
    assert changed({}) is True and changed({}) is True  # gone: reported until it is dealt with
    for unsure in (
        lambda s, t: json.dumps({"error": "MUSIC_NOT_RUNNING"}),
        lambda s, t: "not json",
        lambda s, t: 1 / 0,
    ):
        assert cleanup.scene_playlists_changed(store, settings, unsure) is False
    assert cleanup.scene_playlists_changed(store, settings) is False  # the test guard

    made = []

    def factory():
        made.append(1)
        return live

    assert cleanup.maybe_run(store, factory, settings, probe=lambda s, c: False) is not None
    assert len(made) == 1  # the regular run; from now on it is "too soon"
    assert cleanup.maybe_run(store, factory, settings, probe=lambda s, c: False) is None
    del live.playlists[pid]  # the owner deletes it; Music on this Mac no longer lists it
    swept = cleanup.maybe_run(store, factory, settings, probe=lambda s, c: True)
    assert swept is not None and len(made) == 2
    # a playlist that only looks gone (renamed, not synced yet) is not asked about every tick
    assert cleanup.maybe_run(store, factory, settings, probe=lambda s, c: True) is None
    assert len(made) == 2
    with store.read() as db:  # known to be deleted: nothing left to watch
        db_rows = db.execute("SELECT status FROM scene_playlists").fetchall()
    assert [r["status"] for r in db_rows] == ["deleted"] and changed({}) is False


def test_a_song_the_radio_brings_in_again_is_looked_at_again(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    cleanup.run(store, live, settings, now=T0 + 7 * DAY, holder=nobody_holds)
    assert ledger(store)["900"] == ("removed", "not_played_again") and "900" not in live.library

    editions.publish(
        store, live, settings, edition(store, ("5", "900"), day="2026-11-12", title="又一期")
    )
    assert ledger(store)["900"] == (None, None)  # back in the library, so back on the ledger
    assert "900" in [r["catalog_id"] for r in editions.pending_library_review(store)]


def test_a_daily_song_that_is_also_in_a_living_scene_playlist_waits(store, settings, live):
    rotate(store, live, settings)
    play(store, "900", T0)
    scene.create(
        store, live, settings, title="收藏起来的", description="", scene="",
        song_ids=["1", "2", "3", "4", "900"], now=T0,
    )  # fmt: skip
    live.writes.clear()

    def holder(songs):
        return {
            (s["name"], s["artist"]): ["收藏起来的"] if s["name"] == "Fresh One" else []
            for s in songs
        }

    cleanup.run(store, live, settings, now=T0, holder=holder)  # its seven days start
    out = cleanup.run(store, live, settings, now=T0 + 7 * DAY, holder=holder)
    assert removed(live) == ["i.901"]  # never heard, in no playlist
    assert {
        "id": "900",
        "name": "Fresh One",
        "artist": "New Band",
        "why": "in_a_scene_playlist",
    } in out["waiting"]


def test_only_songs_from_the_ledger_can_ever_be_removed(store, settings, live):
    rotate(store, live, settings)
    for cid in ("900", "901", "7"):  # 7 is the owner's own song, played a lot, never starred
        play(store, cid, T0)
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    cleanup.run(store, live, settings, now=T0 + 30 * DAY, holder=nobody_holds)
    with store.read() as db:
        brought_in = {f"i.{r[0]}" for r in db.execute("SELECT catalog_id FROM radio_library_adds")}
    assert set(removed(live)) == brought_in and "7" in live.library
    assert all(str(i) in live.library for i in range(1, 41))


def test_dry_run_changes_nothing_and_a_run_has_a_limit(store, settings, live, monkeypatch):
    rotate(store, live, settings)
    play(store, "900", T0)
    play(store, "901", T0)
    out = cleanup.run(store, live, settings, now=T0, holder=nobody_holds, dry_run=True)
    assert len(out["waiting"]) == 2 and removed(live) == []
    with store.read() as db:  # not even the start of their seven days was written down
        assert (
            db.execute(
                "SELECT COUNT(*) FROM radio_library_adds WHERE released_at IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
    cleanup.run(store, live, settings, now=T0, holder=nobody_holds)
    due = T0 + 7 * DAY
    out = cleanup.run(store, live, settings, now=due, holder=nobody_holds, dry_run=True)
    assert len(out["removed"]) == 2 and removed(live) == []
    assert ledger(store) == {"900": (None, None), "901": (None, None)}
    monkeypatch.setattr(cleanup, "MAX_REMOVALS", 1)
    out = cleanup.run(store, live, settings, now=due, holder=nobody_holds)
    assert len(removed(live)) == 1 and out["postponed"][0]["why"] == "limit_per_run"


def test_asking_music_for_playlists(monkeypatch):
    seen = []

    def runner(script, timeout):
        seen.append(script)
        return json.dumps({"result": [
            {"name": "A", "artist": "x", "found": True, "playlists": ["我的歌单", "?"]},
            {"name": "B", "artist": "y", "found": False, "playlists": []},
        ]})  # fmt: skip

    out = cleanup.playlists_holding(
        [{"name": "A", "artist": "x"}, {"name": "B", "artist": "y"}], runner
    )
    assert out == {("A", "x"): ["我的歌单", "?"]}  # B is not on this Mac: left out, so it waits
    assert '"name": "A"' in seen[0] and "make(" not in seen[0] and "delete" not in seen[0]
    assert cleanup.playlists_holding([], runner) == {}
    for bad in (
        lambda s, t: json.dumps({"error": "MUSIC_NOT_RUNNING"}),
        lambda s, t: "not json",
        lambda s, t: 1 / 0,
    ):
        with pytest.raises(cleanup.CleanupError):
            cleanup.playlists_holding([{"name": "A", "artist": "x"}], bad)
    with pytest.raises(cleanup.CleanupError):  # the test guard: no real Music.app from a test
        cleanup.playlists_holding([{"name": "A", "artist": "x"}])


def test_runs_every_few_hours_or_right_after_an_edition(store, settings, live):
    rotate(store, live, settings)
    made = []

    def factory():
        made.append(1)
        return live

    assert cleanup.maybe_run(store, factory, settings) is not None and len(made) == 1
    assert cleanup.maybe_run(store, factory, settings) is None and len(made) == 1  # too soon
    assert cleanup.maybe_run(store, factory, settings, force=True) is not None and len(made) == 2


def test_what_happened_can_be_looked_up(store, settings, live, monkeypatch):
    from applemusic_mcp import safe_server as safe

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    rotate(store, live, settings)
    play(store, "900", T0)
    play(store, "900", T0 + DAY)
    cleanup.run(store, live, settings, now=T0 + DAY, holder=nobody_holds)
    out = safe.radio_editions(action="library_adds")
    assert [(s["catalog_id"], s["plays_since"], s["days_played"]) for s in out["songs"]] == [
        ("901", None, None)  # not on this Mac, so nothing is known about it
    ]
    assert [(s["name"], s["decision"], s["reason"]) for s in out["settled_recently"]] == [
        ("Fresh One", "kept", "played_again")
    ]
    assert "starred" in out["rule"] and "two different days" in out["rule"]
