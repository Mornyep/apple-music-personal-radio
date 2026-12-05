"""How an edition went: per song, from what was observed while it was on air."""

import pytest

from applemusic_mcp.radio import brief, editions, pool, report
from applemusic_mcp.radio.store import Store
from tests.radio_helpers import NOW, add_track

PROGRAMS = {"commute": "通勤电台", "night": "深夜电台"}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "radio.sqlite3")


def on_air(store, theme, day, ids, published_at, status="published"):
    edition_id = editions.record(
        store, theme=theme, day=day, origin="dj", status="ready", title=f"{theme} {day}",
        description="…", track_ids=ids,
    )  # fmt: skip
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET status=?, published_at=? WHERE id=?",
            (status, published_at, edition_id),
        )
    return editions.get(store, edition_id)


def heard(db, kind, at, *, pid=None, cid=None, source="mac_delta", count=1, name=None, artist=None):
    db.execute(
        "INSERT INTO play_events(source, kind, persistent_id, catalog_id, name, artist, "
        "occurred_at, count) VALUES(?,?,?,?,?,?,?,?)",
        (source, kind, pid, cid, name, artist, at, count),
    )


def star(db, pid, at, value="1"):
    db.execute(
        "INSERT INTO flag_events(persistent_id, field, old_value, new_value, observed_at) "
        "VALUES(?, 'favorited', '0', ?, ?)",
        (pid, value, at),
    )


def library(store, count=8):
    with store.tx() as db:
        for i in range(1, count + 1):
            add_track(db, i)


def test_each_song_gets_what_happened_while_the_edition_was_on_air(store):
    library(store)
    with store.tx() as db:  # a local copy that is not linked to the catalog yet
        db.execute("DELETE FROM track_links WHERE persistent_id='P6'")
    first = on_air(
        store, "commute", "2026-11-10", ["1", "2", "3", "4", "5", "6"], "2026-11-09T22:00:00Z"
    )
    on_air(store, "commute", "2026-11-11", ["7"], "2026-11-10T22:00:00Z")  # the next one takes over
    with store.tx() as db:
        heard(db, "play", "2026-11-09T23:00:00Z", pid="P1")
        heard(
            db, "play", "2026-11-09T23:05:00Z", cid="1", source="recent"
        )  # the same play, seen twice
        heard(db, "play", "2026-11-10T08:00:00Z", pid="P1")
        heard(db, "skip", "2026-11-09T23:10:00Z", pid="P2")
        heard(db, "skip", "2026-11-09T23:20:00Z", pid="P3")
        heard(db, "play", "2026-11-10T01:00:00Z", pid="P3")  # skipped once, then listened to
        heard(db, "play", "2026-11-09T23:30:00Z", pid="P4")
        star(db, "P4", "2026-11-09T23:31:00Z")
        heard(db, "play", "2026-11-09T21:00:00Z", pid="P5")  # before it went on air
        heard(db, "skip", "2026-11-10T22:30:00Z", pid="P5")  # after the next edition took over
        heard(db, "play", "2026-11-10T02:00:00Z", pid="P6", name="Song 6", artist="Artist")
    found = report.results(store, first)
    assert found["on_air"] == {"from": "2026-11-09T22:00:00Z", "to": "2026-11-10T22:00:00Z"}
    assert {cid: t["result"] for cid, t in found["tracks"].items()} == {
        "1": "played",
        "2": "skipped",
        "3": "played",
        "4": "starred",
        "5": "not_played",
        "6": "played",
    }
    assert found["tracks"]["1"] == {"result": "played", "plays": 2, "skips": 0}
    assert found["summary"] == {
        "songs": 6,
        "starred": 1,
        "played": 3,
        "skipped": 1,
        "not_played": 1,
    }


def test_a_star_taken_back_and_an_edition_never_on_air(store):
    library(store, 2)
    edition = on_air(store, "night", "2026-11-10", ["1", "2"], "2026-11-10T12:00:00Z")
    with store.tx() as db:
        star(db, "P1", "2026-11-10T13:00:00Z")
        star(db, "P1", "2026-11-10T13:01:00Z", value="0")  # the last change decides
    found = report.results(store, edition)
    assert found["on_air"]["to"] is None  # still the one on its playlist
    assert found["tracks"]["1"]["result"] == "not_played"
    trial = editions.get(
        store,
        editions.record(
            store, theme="night", day="2026-11-11", origin="dj", status="trial", title="t",
            description="d", track_ids=["1"],
        ),
    )  # fmt: skip
    assert report.results(store, trial) is None
    assert (
        report.annotate(store, editions.detail(store, "night", "2026-11-11")).get("report") is None
    )
    shown = report.annotate(store, editions.detail(store, "night", "2026-11-10"))
    assert shown["report"]["songs"] == 2 and shown["tracks"][0]["result"] == "not_played"
    assert shown["tracks"][0]["name"] == "Song 1"  # what was there stays


def test_a_song_skipped_on_air_sits_out_until_it_is_played_again(store):
    library(store, 4)
    on_air(store, "commute", "2026-11-08", ["1", "2", "3"], "2026-11-07T22:00:00Z")
    on_air(store, "commute", "2026-11-09", ["2", "4"], "2026-11-08T22:00:00Z")
    with store.tx() as db:
        heard(db, "skip", "2026-11-07T23:00:00Z", pid="P1")
        heard(db, "skip", "2026-11-07T23:01:00Z", pid="P2")
        heard(db, "play", "2026-11-08T23:00:00Z", pid="P2")  # liked it the next day
        heard(db, "skip", "2026-10-01T00:00:00Z", pid="P3")  # long ago, nothing was on air
    assert report.resting(store, now="2026-11-10T00:00:00Z") == {"1"}
    assert report.resting(store, now="2026-12-10T00:00:00Z") == set()  # two weeks have passed


def test_the_dj_is_told_how_the_last_days_went(store):
    library(store, 5)
    on_air(store, "commute", "2026-11-09", ["1", "2"], "2026-11-08T22:00:00Z")
    on_air(store, "night", "2026-11-09", ["3", "4", "5"], "2026-11-09T12:30:00Z")
    with store.tx() as db:
        heard(db, "skip", "2026-11-08T23:00:00Z", pid="P1")
        heard(db, "play", "2026-11-09T13:00:00Z", pid="P3")
        star(db, "P3", "2026-11-09T13:01:00Z")
        heard(db, "play", "2026-11-09T13:05:00Z", pid="P4")
        for name, decision, reason in (
            ("Kept One", "kept", "starred"),
            ("Came Back", "kept", "played_again"),
            ("Gone One", "removed", "not_played_again"),
            ("Old Rule", "removed", "heard_not_starred"),  # a daily show's, under the old rule
            ("Said No", "removed", None),
            ("Playlist Went", "removed", "playlist_deleted"),  # says nothing about the song
            ("Never Heard", "removed", "unheard_7_days"),
        ):
            db.execute(
                "INSERT INTO radio_library_adds(catalog_id, name, artist, theme, edition_id, "
                "added_at, reviewed_at, decision, reason) VALUES(?,?,?,?,?,?,?,?,?)",
                (name, name, "Somebody", "night", 2, NOW, "2026-11-09T22:00:00Z", decision, reason),
            )
        db.execute(  # heard in a scene playlist that the listener then deleted
            "INSERT INTO radio_library_adds(catalog_id, name, artist, theme, edition_id, "
            "added_at, reviewed_at, decision, reason) VALUES('S', 'Scene Song', 'Somebody', "
            "'scene', 0, ?, '2026-11-09T22:00:00Z', 'removed', 'heard_not_starred')",
            (NOW,),
        )
    out = report.lately(store, PROGRAMS, now="2026-11-10T00:00:00Z")
    assert out["editions"] == [
        {"show": "深夜电台", "date": "2026-11-09", "songs": 3, "starred": 1, "played": 1,
         "skipped": 0, "not_played": 1},
        {"show": "通勤电台", "date": "2026-11-09", "songs": 2, "starred": 0, "played": 0,
         "skipped": 1, "not_played": 1},
    ]  # fmt: skip
    assert out["skipped"] == [
        {"name": "Song 1", "artist": "Artist", "show": "通勤电台", "date": "2026-11-09"}
    ]
    assert [s["name"] for s in out["starred"]] == ["Song 3"]
    assert {(s["name"], s["artist"], s["why"]) for s in out["new_songs"]["kept"]} == {
        ("Kept One", "Somebody", "点了星"),
        ("Came Back", "Somebody", "隔天又听了"),
    }
    assert {(s["name"], s["why"]) for s in out["new_songs"]["removed"]} == {
        ("Gone One", "听过，之后一周没再听，也没点星"),
        ("Scene Song", "听过，没点星"),
        ("Said No", "听众说不留"),
    }
    assert report.lately(store, PROGRAMS, now="2026-12-30T00:00:00Z")["editions"] == []


def test_brief_carries_the_results_and_the_pool_leaves_resting_songs_out(store, monkeypatch):
    monkeypatch.setattr(report, "utcnow", lambda: "2026-11-10T20:00:00Z")
    with store.tx() as db:
        for i in range(1, 31):
            add_track(db, i, plays=10 + i, last_played="2026-11-05T00:00:00Z")
    on_air(store, "commute", "2026-11-10", ["1", "2"], "2026-11-09T22:00:00Z")
    with store.tx() as db:
        heard(db, "skip", "2026-11-09T23:00:00Z", pid="P1")
        heard(db, "play", "2026-11-09T23:05:00Z", pid="P2")
    config = {
        "themes": {
            "commute": {
                "program": "通勤电台", "refresh": "07:00", "scene": "早上", "tracks": 5,
                "min_tracks": 3, "max_tracks": 8, "voice": "平常",
            }
        },
        "anniversaries": [],
    }  # fmt: skip
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    monkeypatch.setattr(brief, "calendar_for", lambda *a, **k: [])
    import datetime as dt

    out = brief.build(store, config, "commute", dt.date(2026, 11, 11), pool_size=28)
    last = out["recent_editions"][0]
    assert [(t["id"], t["result"]) for t in last["tracks"]] == [("1", "skipped"), ("2", "played")]
    assert last["report"]["skipped"] == 1
    assert out["listening_lately"]["skipped"][0]["name"] == "Song 1"
    assert "1" not in {t["id"] for t in out["pool"]["tracks"]}  # it sits out
    assert "1" in {t["id"] for t in pool.candidate_pool(store, size=30, seed="x")["tracks"]}


def listened(store, theme, day, songs, heard_first, published_at, first_id=1):
    """An edition of ``songs`` songs of which the first ``heard_first`` were played."""
    ids = [str(i) for i in range(first_id, first_id + songs)]
    edition = on_air(store, theme, day, ids, published_at)
    with store.tx() as db:
        for i in ids[:heard_first]:
            heard(db, "play", published_at, cid=i, source="recent")
    return edition


def test_how_far_the_listener_gets_needs_three_editions_that_are_over(store):
    library(store, 20)
    assert report.reach(store, "commute", 20, now="2026-11-14T00:00:00Z") is None
    listened(store, "commute", "2026-11-10", 20, 8, "2026-11-09T22:00:00Z")
    listened(store, "commute", "2026-11-11", 20, 12, "2026-11-10T22:00:00Z", first_id=21)
    listened(
        store, "commute", "2026-11-12", 20, 0, "2026-11-11T22:00:00Z", first_id=41
    )  # not that day
    listened(store, "commute", "2026-11-13", 20, 10, "2026-11-12T22:00:00Z", first_id=61)
    # the last one is still on its playlist, so only two are over and were listened to
    assert report.reach(store, "commute", 20, now="2026-11-14T00:00:00Z") is None
    listened(store, "commute", "2026-11-14", 20, 3, "2026-11-13T22:00:00Z", first_id=81)
    assert report.reach(store, "commute", 20, now="2026-11-14T00:00:00Z") == {
        "typical_heard": 10,  # the median of 8, 12 and 10
        "editions": 3,
        "of": "this_show",
    }
    # two weeks on, those editions no longer say how the listener listens now
    assert report.reach(store, "commute", 20, now="2026-12-01T00:00:00Z") is None


def test_until_a_show_has_its_own_record_the_other_shows_stand_in(store):
    library(store, 20)
    listened(store, "commute", "2026-11-10", 20, 10, "2026-11-09T22:00:00Z")
    # (a play counts wherever it came from, so the two shows get songs of their own)
    listened(store, "lunch", "2026-11-10", 10, 5, "2026-11-10T02:30:00Z", first_id=101)
    listened(store, "commute", "2026-11-11", 20, 6, "2026-11-10T22:00:00Z", first_id=21)
    listened(store, "lunch", "2026-11-11", 10, 9, "2026-11-11T02:30:00Z", first_id=111)
    listened(store, "commute", "2026-11-12", 20, 1, "2026-11-11T22:00:00Z", first_id=41)  # on air
    # over and listened to: commute 10/20 and 6/20, lunch 5/10 — 21 of 50 songs
    assert report.reach(store, "night", 25, now="2026-11-12T00:00:00Z") == {
        "typical_heard": 10,  # 42 % of 25, rounded
        "editions": 3,
        "of": "all_shows",
    }
    assert report.reach(store, "commute", 20, now="2026-11-12T00:00:00Z")["of"] == "all_shows"


def test_the_length_of_an_edition_follows_how_much_gets_heard(store, monkeypatch):
    theme = {"tracks": 20, "min_tracks": 17, "max_tracks": 23}
    answers = {}
    monkeypatch.setattr(report, "reach", lambda store, key, tracks, now=None: answers.get(key))
    as_configured = {"target": 20, "range": [17, 23], "allowed": [17, 23]}
    plan = brief.track_plan(store, "commute", theme)
    assert plan == {**as_configured, "listening": None}
    answers["commute"] = {"typical_heard": 7, "editions": 4, "of": "all_shows"}
    plan = brief.track_plan(store, "commute", theme)
    assert {k: plan[k] for k in as_configured} == as_configured  # known, but not this show's own
    answers["commute"] = {"typical_heard": 8, "editions": 3, "of": "this_show"}
    plan = brief.track_plan(store, "commute", theme)
    assert (plan["target"], plan["range"], plan["allowed"]) == (11, [10, 14], [10, 23])
    answers["commute"] = {"typical_heard": 2, "editions": 3, "of": "this_show"}
    assert brief.track_plan(store, "commute", theme)["target"] == 10  # never below half
    answers["commute"] = {"typical_heard": 19, "editions": 5, "of": "this_show"}
    plan = brief.track_plan(store, "commute", theme)
    assert (plan["target"], plan["range"]) == (23, [20, 23])  # heard to the end: a little more
    short = {"tracks": 6, "min_tracks": 3, "max_tracks": 9}
    answers["commute"] = {"typical_heard": 1, "editions": 3, "of": "this_show"}
    plan = brief.track_plan(store, "commute", short)
    assert (plan["target"], plan["allowed"]) == (4, [3, 9])  # a short show keeps its own floor


def test_the_brief_says_how_far_the_listener_gets_only_when_that_is_known(store, monkeypatch):
    import datetime as dt

    with store.tx() as db:
        for i in range(1, 31):
            add_track(db, i, plays=10 + i, last_played="2026-11-05T00:00:00Z")
    config = {
        "themes": {
            "commute": {
                "program": "通勤电台", "refresh": "07:00", "scene": "早上", "tracks": 20,
                "min_tracks": 17, "max_tracks": 23, "voice": "平常",
            }
        },
        "anniversaries": [],
    }  # fmt: skip
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    monkeypatch.setattr(brief, "calendar_for", lambda *a, **k: [])
    out = brief.build(store, config, "commute", dt.date(2026, 11, 11), pool_size=28)
    assert "listening" not in out["edition"] and brief.REACH_ADVICE not in out["advice"]
    assert (out["edition"]["target_tracks"], out["edition"]["track_range"]) == (20, [17, 23])

    known = {"typical_heard": 8, "editions": 3, "of": "this_show"}
    monkeypatch.setattr(report, "reach", lambda *a, **k: known)
    out = brief.build(store, config, "commute", dt.date(2026, 11, 11), pool_size=28)
    assert (out["edition"]["target_tracks"], out["edition"]["track_range"]) == (11, [10, 14])
    told = out["edition"]["listening"]
    assert told["typical_heard"] == 8 and "这一档最近 3 期" in told["basis"]
    assert "已经按它调整" in told["meaning"] and brief.REACH_ADVICE in out["advice"]

    known = {"typical_heard": 7, "editions": 4, "of": "all_shows"}
    out = brief.build(store, config, "commute", dt.date(2026, 11, 11), pool_size=28)
    assert (
        out["edition"]["target_tracks"] == 20
        and "仍是原定" in out["edition"]["listening"]["meaning"]
    )
    assert "各档最近 4 期" in out["edition"]["listening"]["basis"]


# --- what the radio itself aired, in any show ------------------------------------------------


def aired_fixture(store):
    """Now is 2026-11-11T00:00Z. Songs 1–12 are library songs "Song n" by "Artist"."""
    library(store, 12)
    with store.tx() as db:  # the same recording as song 3, under another catalog id
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) "
            "VALUES('903', 'Song 3', 'Artist', ?)",
            (NOW,),
        )
    on_air(store, "night", "2026-10-20", ["6"], "2026-10-20T12:30:00Z")  # still on its playlist
    on_air(store, "special", "2026-10-25", ["7"], "2026-10-24T21:30:00Z")
    on_air(store, "special", "2026-10-30", ["8"], "2026-10-29T21:30:00Z")
    for day, published in (("01", "10-31"), ("02", "11-01"), ("03", "11-02")):  # three times
        on_air(store, "commute", f"2026-11-{day}", ["10"], f"2026-{published}T22:00:00Z")
    on_air(store, "commute", "2026-11-05", ["1", "2"], "2026-11-04T22:00:00Z")  # 146 h ago
    on_air(store, "lunch", "2026-11-08", ["2", "903"], "2026-11-08T02:30:00Z")  # 69.5 h ago
    on_air(store, "lunch", "2026-11-10", ["4"], "2026-11-10T02:30:00Z")  # on air
    on_air(store, "commute", "2026-11-10", ["2", "5"], "2026-11-09T22:00:00Z")  # on air


def test_the_radio_remembers_what_it_aired_in_any_show(store):
    aired_fixture(store)
    found = report.exposure(store, now="2026-11-11T00:00:00Z")
    look = lambda cid, name=None: pool.aired(found, cid, name, "Artist")  # noqa: E731
    assert look("1") == {"hours": 146.0, "times": 1, "cooling": False}  # long enough ago
    assert look("2") == {"hours": 0.0, "times": 3, "cooling": True}  # on a playlist right now
    assert look("903") == {"hours": 69.5, "times": 1, "cooling": True}  # within three days
    assert look("3", "Song 3") is look("903")  # known by title and artist under any id
    assert look("999", "Song 3") is look("903") and look("999", "Other") is None
    assert look("6") == {"hours": 0.0, "times": 0, "cooling": True}  # an old edition, still up
    assert look("7") is None and look("8")["cooling"]  # replaced long ago / the current special
    assert look("10")["times"] == 3 and look("10")["hours"] > 72 and look("10")["cooling"]  # worn
    assert pool.aired(None, "1") is None and pool.aired_facts(None) == {}
    assert pool.aired_facts(look("1")) == {"aired_days_ago": 6, "aired_14d": 1}
    assert pool.aired_facts(look("903")) == {"aired_days_ago": 2, "aired_14d": 1, "resting": True}
    # a show that is no longer in the configuration does not rest its last edition for ever
    kept = report.exposure(store, now="2026-11-11T00:00:00Z", shows=["commute", "lunch", "special"])
    assert "6" not in kept["ids"] and kept["ids"]["2"]["cooling"] and kept["ids"]["8"]["cooling"]
    with store.tx() as db:  # a row somebody mended by hand is passed over, not fatal
        db.execute(
            "UPDATE editions SET published_at='2026-11-08 02:30' WHERE edition_date='2026-11-08'"
        )
    mended = report.exposure(store, now="2026-11-11T00:00:00Z")
    assert "903" not in mended["ids"] and mended["ids"]["2"]["times"] == 2


def test_what_is_cooling_is_not_offered_again_and_sinks_in_a_search(store, monkeypatch):
    aired_fixture(store)
    monkeypatch.setattr(report, "utcnow", lambda: "2026-11-11T00:00:00Z")
    found = report.exposure(store)
    drawn = pool.candidate_pool(store, size=12, seed="s", now=NOW, exposure=found)
    ids = [t["id"] for t in drawn["tracks"]]
    # cooling: 2, 4, 5 (on air), 3 (aired as 903), 6 (still up), 8, 10 (worn) — 1, 7 and the rest stay
    assert sorted(ids, key=int) == ["1", "7", "9", "11", "12"]
    facts = {t["id"]: (t.get("aired_days_ago"), t.get("aired_14d")) for t in drawn["tracks"]}
    assert facts["1"] == (6, 1) and facts["7"] == (None, None)
    assert "aired_days_ago" in drawn["aired_meaning"]
    assert "aired_meaning" not in pool.candidate_pool(store, size=12, seed="s", now=NOW)
    hits = [t["id"] for t in pool.search_library(store, "Song", 12, now=NOW, exposure=found)]
    assert set(hits[:5]) == {"1", "7", "9", "11", "12"} and set(hits[5:]) == {
        "2", "3", "4", "5", "6", "8", "10",
    }  # fmt: skip
    plain = [t["id"] for t in pool.search_library(store, "Song", 12, now=NOW)]
    assert set(plain) == set(hits) and plain != hits

    # a briefing leaves them out whichever show aired them
    config = {
        "themes": {
            key: {"program": key, "refresh": "07:00", "scene": "", "tracks": 5, "min_tracks": 3,
                  "max_tracks": 8, "voice": ""}
            for key in ("commute", "lunch", "night", "special")
        },
        "anniversaries": [],
    }  # fmt: skip
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    monkeypatch.setattr(brief, "calendar_for", lambda *a, **k: [])
    import datetime as dt

    out = brief.build(store, config, "night", dt.date(2026, 11, 11), pool_size=12)
    assert {t["id"] for t in out["pool"]["tracks"]} == {"1", "7", "9", "11", "12"}
    assert out["brief_id"] == brief.brief_id("night", dt.date(2026, 11, 11))
    assert list(out)[-1] == "brief_id" and "brief_id" not in out["edition"]
    assert any("resting" in line for line in out["advice"])


def test_editions_from_before_the_reset_do_not_say_how_long_an_edition_should_be(store):
    from applemusic_mcp.radio.store import set_meta

    library(store, 20)
    listened(store, "commute", "2026-11-10", 20, 3, "2026-11-09T22:00:00Z")
    listened(store, "commute", "2026-11-11", 20, 3, "2026-11-10T22:00:00Z", first_id=21)
    listened(store, "commute", "2026-11-12", 20, 3, "2026-11-11T22:00:00Z", first_id=41)
    listened(store, "commute", "2026-11-13", 20, 9, "2026-11-12T22:00:00Z", first_id=61)
    listened(store, "commute", "2026-11-14", 20, 1, "2026-11-13T22:00:00Z", first_id=81)  # on air
    now = "2026-11-14T00:00:00Z"
    assert report.reach(store, "commute", 20, now=now)["typical_heard"] == 3
    with store.tx() as db:
        set_meta(db, "reach_since", "2026-11-12T00:00:00Z")
    assert report.reach(store, "commute", 20, now=now) is None  # one edition since: too few
    programs = {"commute": "通勤电台"}
    assert [e["date"] for e in report.lately(store, programs, now=now)["editions"]] == [
        "2026-11-14",
        "2026-11-13",
    ]  # ... and what the listener did with the earlier ones is not evidence either
    with store.tx() as db:
        set_meta(db, "reach_since", "2026-11-09T00:00:00Z")
    assert report.reach(store, "commute", 20, now=now)["editions"] == 4


def test_a_draft_may_be_only_as_short_as_the_plan_asks(store, monkeypatch):
    theme = {"tracks": 20, "min_tracks": 17, "max_tracks": 23}
    known = {"typical_heard": 19, "editions": 5, "of": "this_show"}
    monkeypatch.setattr(report, "reach", lambda *a, **k: known)
    plan = brief.track_plan(store, "commute", theme)
    assert (plan["target"], plan["allowed"]) == (23, [17, 23])  # heard to the end: nothing gives
    known = {"typical_heard": 12, "editions": 5, "of": "this_show"}
    plan = brief.track_plan(store, "commute", theme)
    assert (plan["target"], plan["range"], plan["allowed"]) == (16, [13, 19], [13, 23])


# --- listening runs, holes, and what rests ---------------------------------------------------


def heard_at(*positions, result="played"):
    """``tracks`` as ``report.results`` gives them, for an edition of songs "1".."20"
    of which the ones at ``positions`` were heard."""
    tracks = {str(i): {"result": "not_played"} for i in range(1, 21)}
    for position in positions:
        tracks[str(position)] = {"result": result}
    return tracks


TWENTY = {"track_ids": [str(i) for i in range(1, 21)]}


def test_a_listening_run_is_the_longest_stretch_heard_in_order(store):
    run = report.listening_run(TWENTY, heard_at(1, 2, 3, 6, 14))
    assert run == {"first": 1, "last": 6, "songs": 4, "holes": [4, 5]}  # 14 is a stray play
    assert report.listening_run(TWENTY, heard_at(1, 2)) is None  # one or two songs prove nothing
    assert report.listening_run(TWENTY, heard_at(2, 7, 12)) is None  # five apart: not in order
    assert report.listening_run(TWENTY, heard_at(2, 6, 10))["holes"] == [3, 4, 5, 7, 8, 9]
    # of two stretches the longer one; of two as long, the earlier
    assert report.listening_run(TWENTY, heard_at(1, 2, 3, 10, 11, 12, 13))["first"] == 10
    assert report.listening_run(TWENTY, heard_at(1, 2, 3, 10, 11, 12))["last"] == 3
    starred = heard_at(4, 5, 6)
    starred["5"] = {"result": "starred"}
    starred["7"] = {"result": "skipped"}
    starred["8"] = {"result": "played"}
    assert report.listening_run(TWENTY, starred) == {
        "first": 4, "last": 8, "songs": 4, "holes": [7],  # a skip in the middle is a hole too
    }  # fmt: skip


def test_an_editions_report_shows_its_run_but_the_briefing_does_not_carry_it(store, monkeypatch):
    import datetime as dt

    library(store, 8)
    on_air(store, "commute", "2026-11-10", [str(i) for i in range(1, 9)], "2026-11-09T22:00:00Z")
    with store.tx() as db:
        for pid, at in (("P1", "23:00"), ("P2", "23:04"), ("P4", "23:12"), ("P5", "23:16")):
            heard(db, "play", f"2026-11-09T{at}:00Z", pid=pid)
    edition = editions.get(store, 1)
    found = report.results(store, edition)
    assert found["run"] == {"first": 1, "last": 5, "songs": 4, "holes": [3]}
    assert set(found["summary"]) == {"songs", "starred", "played", "skipped", "not_played"}
    shown = report.annotate(store, editions.detail(store, "commute", "2026-11-10"))
    assert shown["report"]["run"] == found["run"]
    assert shown["tracks"][2]["result"] == "not_played"  # a hole is not called anything else
    config = {
        "themes": {
            "commute": {
                "program": "通勤电台", "refresh": "07:00", "scene": "早上", "tracks": 5,
                "min_tracks": 3, "max_tracks": 8, "voice": "平常",
            }
        },
        "anniversaries": [],
    }  # fmt: skip
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    monkeypatch.setattr(brief, "calendar_for", lambda *a, **k: [])
    out = brief.build(store, config, "commute", dt.date(2026, 11, 11), pool_size=8)
    assert "run" not in out["recent_editions"][0]["report"]


def test_a_song_passed_over_inside_a_run_rests_until_it_is_played_again(store):
    library(store, 8)
    on_air(store, "commute", "2026-11-08", [str(i) for i in range(1, 9)], "2026-11-07T22:00:00Z")
    on_air(store, "commute", "2026-11-09", ["7"], "2026-11-08T22:00:00Z")
    with store.tx() as db:
        for pid in ("P1", "P2", "P4", "P5"):  # 3 was passed over, 6 and 8 never reached
            heard(db, "play", "2026-11-07T23:00:00Z", pid=pid)
        heard(db, "skip", "2026-11-07T23:30:00Z", pid="P6")
    now = "2026-11-10T00:00:00Z"
    assert report.resting(store, now=now) == {"3", "6"}
    assert report.results(store, editions.get(store, 1))["tracks"]["3"]["result"] == "not_played"
    with store.tx() as db:  # played from the library afterwards: the listener does not mind them
        heard(db, "play", "2026-11-09T12:00:00Z", pid="P3")
        heard(db, "play", "2026-11-09T12:05:00Z", cid="6", source="recent")
    assert report.resting(store, now=now) == set()
    assert report.resting(store, now="2026-11-09T11:00:00Z") == {"3", "6"}  # not yet, then


def test_an_occasions_only_edition_holds_only_explicit_skips_against_its_songs(store):
    library(store, 6)
    on_air(store, "special", "2026-11-03", [str(i) for i in range(1, 7)], "2026-11-02T21:30:00Z")
    with store.tx() as db:  # weeks on its playlist: songs of it played from the library count
        for pid, day in (("P1", "04"), ("P2", "09"), ("P4", "15")):
            heard(db, "play", f"2026-11-{day}T12:00:00Z", pid=pid)
        heard(db, "skip", "2026-11-03T12:00:00Z", pid="P5")
    now = "2026-11-16T00:00:00Z"
    assert report.resting(store, now=now) == {"3", "5"}
    themes = {"special": {"occasions_only": True}, "commute": {}}
    assert report.resting(store, now=now, shows=themes) == {"5"}


def test_how_far_the_listener_gets_is_how_far_their_runs_went(store):
    library(store, 20)
    days = (("10", "09"), ("11", "10"), ("12", "11"), ("13", "12"), ("14", "13"))
    for n, (day, before) in enumerate(days):
        on_air(
            store, "evening", f"2026-11-{day}", [str(100 * n + i) for i in range(1, 21)],
            f"2026-11-{before}T07:30:00Z",
        )  # fmt: skip
    plays = {
        0: (1, 2, 3, 5, 7, 9, 12),  # through to 12, with holes
        1: (4,),  # one song from the library: says nothing
        2: (2, 8, 15, 20),  # scattered: says nothing either
        3: (8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20),  # started late, to the end
        4: (1, 2, 3),  # still on its playlist
    }
    with store.tx() as db:
        for n, positions in plays.items():
            for p in positions:
                heard(db, "play", f"2026-11-{days[n][1]}T08:00:00Z", cid=str(100 * n + p),
                      source="recent")  # fmt: skip
    now = "2026-11-14T00:00:00Z"
    assert report.reach(store, "evening", 20, now=now) is None  # two runs that are over: too few
    on_air(store, "evening", "2026-11-09", [str(900 + i) for i in range(1, 21)],
           "2026-11-08T07:30:00Z")  # fmt: skip
    with store.tx() as db:
        for p in range(1, 7):
            heard(db, "play", "2026-11-08T08:00:00Z", cid=str(900 + p), source="recent")
    assert report.reach(store, "evening", 20, now=now) == {
        "typical_heard": 12,  # the median of 12, 20 and 6 — not of 7, 1, 4, 13 and 6 heard
        "editions": 3,
        "of": "this_show",
    }
    # all shows together: the same three runs, as a share of their editions
    assert report.reach(store, "night", 25, now=now) == {
        "typical_heard": 16,  # 38 of 60 songs, of 25
        "editions": 3,
        "of": "all_shows",
    }


# --- the airing record: specials, the listener's own plays, songs that do not land ----------

SHOWS = {
    "commute": {"program": "通勤电台"},
    "lunch": {"program": "午休电台"},
    "special": {"program": "特别放送", "occasions_only": True},
}


def test_a_special_rests_its_songs_for_a_few_days_not_until_the_next_occasion(store):
    library(store, 4)
    on_air(store, "special", "2026-11-15", ["1", "2"], "2026-11-14T21:30:00Z")
    on_air(store, "commute", "2026-11-14", ["3"], "2026-11-13T22:00:00Z")  # a daily show's, up
    two_days = report.exposure(store, now="2026-11-16T21:30:00Z", shows=SHOWS)
    assert two_days["ids"]["1"] == {"hours": 0.0, "times": 1, "cooling": True}
    later = report.exposure(store, now="2026-11-18T21:30:00Z", shows=SHOWS)
    assert later["ids"]["1"] == {"hours": 96.0, "times": 1, "cooling": False}  # ordinary rules
    assert later["ids"]["3"]["hours"] == 0.0 and later["ids"]["3"]["cooling"]  # as before
    weeks = report.exposure(store, now="2026-12-04T00:00:00Z", shows=SHOWS)
    assert "1" not in weeks["ids"] and weeks["ids"]["3"]["cooling"]
    # given only the names of the shows, nothing says which goes out on occasions only
    assert report.exposure(store, now="2026-12-04T00:00:00Z", shows=list(SHOWS))["ids"]["1"][
        "cooling"
    ]


def worn(store):
    """Song 1 aired in three editions, the last 4 days before 2026-11-14T00:00Z."""
    library(store, 4)
    for day, published in (("06", "05"), ("08", "07"), ("10", "09")):
        on_air(store, "commute", f"2026-11-{day}", ["1"], f"2026-11-{published}T22:00:00Z")
        on_air(store, "lunch", f"2026-11-{day}", ["2"], f"2026-11-{day}T02:30:00Z")
    on_air(store, "commute", "2026-11-11", ["3"], "2026-11-10T22:00:00Z")  # replaces the last
    on_air(store, "lunch", "2026-11-11", ["4"], "2026-11-11T02:30:00Z")


def test_a_song_the_listener_plays_on_their_own_is_not_worn_out_by_the_radio(store):
    worn(store)
    now = "2026-11-14T00:00:00Z"
    record = lambda: report.exposure(store, now=now, shows=SHOWS)["ids"]["1"]  # noqa: E731
    assert record() == {"hours": 98.0, "times": 3, "cooling": True}
    with store.tx() as db:
        heard(db, "play", "2026-11-07T23:00:00Z", pid="P1")  # while it was on air
        heard(db, "play", "2026-11-12T10:00:00Z", cid="1", source="recent_played")  # the hour only
        heard(db, "play", "2026-10-25T10:00:00Z", pid="P1")  # long before
    assert record()["cooling"]
    with store.tx() as db:
        heard(db, "play", "2026-11-12T10:00:00Z", pid="P1")  # on no playlist: their own choice
    assert record() == {"hours": 98.0, "times": 3, "cooling": False}
    # ... but a song that just aired still rests, whoever plays it
    with store.tx() as db:
        heard(db, "play", "2026-11-12T10:00:00Z", pid="P2")
    assert report.exposure(store, now="2026-11-12T12:00:00Z", shows=SHOWS)["ids"]["2"] == {
        "hours": 57.5, "times": 3, "cooling": True,
    }  # fmt: skip


def test_a_play_during_a_specials_first_days_is_on_air_and_after_them_the_listeners_own(store):
    worn(store)
    on_air(store, "special", "2026-11-01", ["1"], "2026-10-31T21:30:00Z")  # still up, weeks on
    with store.tx() as db:
        heard(db, "play", "2026-11-01T12:00:00Z", pid="P1")  # the special's first days
        # heard after its last airing, where the hour is all that is known: so the song
        # is landing, and only the play in the special's first days can make it worn
        heard(db, "play", "2026-11-10T00:00:00Z", cid="1", source="recent_played")
    now = "2026-11-14T00:00:00Z"
    assert report.exposure(store, now=now, shows=SHOWS)["ids"]["1"] == {
        "hours": 98.0, "times": 4, "cooling": True,
    }  # fmt: skip
    with store.tx() as db:
        heard(db, "play", "2026-11-12T10:00:00Z", pid="P1")
    assert not report.exposure(store, now=now, shows=SHOWS)["ids"]["1"]["cooling"]
    # without knowing the special goes out on occasions only, it is still on its playlist
    assert report.exposure(store, now=now, shows=list(SHOWS))["ids"]["1"]["hours"] == 0.0
    # ... and once the next occasion replaced it, it was on its playlist up to then:
    # the play on 11-12 was not the listener's own, and four airings wear a song out
    on_air(store, "special", "2026-11-13", ["4"], "2026-11-12T21:30:00Z")
    assert report.exposure(store, now=now, shows=list(SHOWS))["ids"]["1"] == {
        "hours": 98.0, "times": 4, "cooling": True,
    }  # fmt: skip
    assert not report.exposure(store, now=now, shows=SHOWS)["ids"]["1"]["cooling"]


def passed_over(store):
    """Three editions (11-01 commute, 11-06 lunch, 11-11 commute, each replaced later),
    each listened through from its first song to its seventh while it was on its
    playlist: songs 1, 2, 6 and 8 were passed over in each, song 5 came after where
    the listener stopped. Song 7 went out three times at night, where nobody listened.
    Song 6 is starred, and the listener said they love song 8."""
    library(store, 5)
    with store.tx() as db:
        for cid in (6, 7, 8):
            add_track(db, cid, favorited=int(cid == 6))
        db.execute(
            "INSERT INTO preferences(scope, verdict, catalog_id, name, artist, match_key, "
            "created_at) VALUES('track', 'love', NULL, 'Song 8', 'Artist', 't:song8|artist', "
            "'2026-10-01T00:00:00Z')"
        )
    for n, (day, show) in enumerate((("01", "commute"), ("06", "lunch"), ("11", "commute")), 1):
        fill = [f"{n}{i}" for i in range(1, 4)]  # heard: positions 1, 4 and 7
        on_air(
            store, show, f"2026-11-{day}", [fill[0], "1", "2", fill[1], "6", "8", fill[2], "5"],
            f"2026-11-{day}T00:00:00Z",
        )  # fmt: skip
        on_air(store, "night", f"2026-11-{day}", ["7"], f"2026-11-{day}T12:00:00Z")
        with store.tx() as db:
            for cid in fill:
                heard(db, "play", f"2026-11-{day}T01:00:00Z", cid=cid)
    on_air(store, "lunch", "2026-11-07", ["4"], "2026-11-07T00:00:00Z")
    on_air(store, "commute", "2026-11-12", ["4"], "2026-11-12T00:00:00Z")
    on_air(store, "night", "2026-11-12", ["4"], "2026-11-12T12:00:00Z")


def test_a_song_passed_over_again_and_again_rests_for_a_month(store):
    passed_over(store)
    with store.tx() as db:
        heard(db, "play", "2026-10-20T00:00:00Z", pid="P1")  # before it aired: no matter
        heard(db, "play", "2026-11-07T00:00:00Z", cid="2", source="recent_played")  # heard
    look = lambda now, cid="1": report.exposure(store, now=now, shows=SHOWS)[  # noqa: E731
        "ids"
    ].get(cid)
    # passed over three times in ten days and never heard: neither on a playlist, nor
    # in the last three days, nor three times in the last fourteen — and resting all the same
    assert look("2026-11-20T00:00:00Z") == {"hours": 216.0, "times": 2, "cooling": True}
    assert look("2026-11-30T00:00:00Z") == {"hours": 456.0, "times": 0, "cooling": True}
    assert look("2026-12-10T00:00:00Z") == {"hours": 696.0, "times": 0, "cooling": True}
    assert look("2026-12-12T00:00:00Z") is None  # a month after it last went on air
    # song 2 was heard between its airings: only the last went by unheard since
    assert look("2026-11-20T00:00:00Z", "2") == {"hours": 216.0, "times": 2, "cooling": False}
    assert look("2026-11-30T00:00:00Z", "2") is None
    with store.tx() as db:
        heard(db, "play", "2026-11-25T00:00:00Z", pid="P1")  # heard at last
    assert look("2026-11-30T00:00:00Z") is None
    assert look("2026-11-24T00:00:00Z")["cooling"]  # nothing after ``now`` counts


def test_only_a_song_the_listener_went_past_and_has_not_starred_is_not_landing(store):
    passed_over(store)
    look = lambda cid: report.exposure(  # noqa: E731
        store, now="2026-11-20T00:00:00Z", shows=SHOWS
    )["ids"][cid]
    assert look("1")["cooling"]  # passed over three times
    # after the song where the listener stopped: they never got to it
    assert look("5") == {"hours": 216.0, "times": 2, "cooling": False}
    # at night, where nobody listened: nothing was passed over
    assert look("7") == {"hours": 204.0, "times": 2, "cooling": False}
    # passed over three times, but starred, or loved: those land, whatever happened on air
    assert look("6") == {"hours": 216.0, "times": 2, "cooling": False}
    assert look("8") == {"hours": 216.0, "times": 2, "cooling": False}
    # ... though passed over the last time they were on air, they sit that out as any song
    assert {"6", "8"} <= report.resting(store, now="2026-11-20T00:00:00Z", shows=SHOWS)
    # the same editions as an occasions-only show's: a run through one proves nothing
    specials = {"commute": {"occasions_only": True}, "lunch": {"occasions_only": True}}
    found = report.exposure(store, now="2026-11-20T00:00:00Z", shows=specials)["ids"]
    assert not found["1"]["cooling"]


@pytest.mark.parametrize(
    "title, base",
    [
        ("君の知らない物語 (Piano ver.)", "君の知らない物語"),
        ("残響散歌 -TV size-", "残響散歌"),
        ("紅蓮華 (Instrumental)", "紅蓮華"),
        ("ひとりごつ～バンドVer.～", "ひとりごつ"),
        ("ノイズ(閻魔あいver.)", "ノイズ"),
        ("First Love (Remastered 2014)", "First Love"),
        ("SAKURAドロップス (2024 Mix)", "SAKURAドロップス"),
        ("One More Wish - English Ver.", "One More Wish"),
        ("ワールドイズマイン (Anime ver.) [CPK! Remix]", "ワールドイズマイン"),
        ("心臓を捧げよ! (TVサイズ)", "心臓を捧げよ!"),
        ("いつもこの場所で (オフボーカル)", "いつもこの場所で"),
        ("天体観測 [Live]", "天体観測"),
        ("星が瞬くこんな夜に 〜ゲームVer.〜", "星が瞬くこんな夜に"),
        ("Turn The World Upside Down Band Ver.", "Turn The World Upside Down"),
        ("不可思議のカルテ short ver.", "不可思議のカルテ"),
        ("あいらびゅ♡ しおver.", "あいらびゅ♡"),
        ("天天天国地獄国 Instrumental", "天天天国地獄国"),
        # one word in katakana: "piano version", "karaoke version", "long version" ...
        ("紅蓮華 (ピアノバージョン)", "紅蓮華"),
        ("Holy of Holies~罪を赦す者~ (カラオケバージョン)", "Holy of Holies~罪を赦す者~"),
        ("Little Soldier(実況パワフルプロ野球8主題歌 ロングバージョン)", "Little Soldier"),
        ("紅蓮華 (ライブバージョン)", "紅蓮華"),
        ("紅蓮華 (アコースティックバージョン)", "紅蓮華"),
        ("GO!!!(20周年アニバーサリーバージョン)", "GO!!!"),
        ("夜に駆ける (ヴァージョン2)", "夜に駆ける"),
        # not a version: kept whole
        ("夜に駆ける (バージョンアップ)", None),
        ("Signal (コンバージョン)", None),
        ("Mirror (インバージョン)", None),
        ("Road (ダイバージョン)", None),
        ("脈拍 (エクササイズ)", None),
        ("夜に駆ける (feat. 宵崎奏 & 初音ミク)", None),
        ("秒針を噛む - From THE FIRST TAKE", None),
        ("夕星-ゆうづつ-", None),
        ("Forever Silver (Over the Rainbow)", None),
        ("空の箱 (TVアニメ「ガールズバンドクライ」挿入歌)", None),
        ("ハッピーシンセサイザ (Cover)", None),
        ("(Instrumental)", None),
        ("群青讃歌「劇場版プロジェクトセカイ」ver.", None),  # nothing would be left of it
        ("天天天国地獄国 Extended Mix", None),  # a bare "Mix" may be the song's own name
        ("Long Live", None),
    ],
)
def test_a_version_of_a_song_is_known_by_the_songs_own_title(title, base):
    from applemusic_mcp.radio import feedback

    assert pool.airing_key(title, "歌手") == feedback.track_key(base or title, "歌手")


def test_the_band_piano_and_live_takes_of_a_song_share_one_airing_record(store):
    library(store, 2)
    with store.tx() as db:
        for cid, name in (("51", "Turn The World Upside Down"),
                          ("52", "Turn The World Upside Down Piano Ver."),
                          ("53", "Turn The World Upside Down (Live)"),
                          ("54", "Turn The World Upside Down Band Ver.")):  # fmt: skip
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) "
                "VALUES(?, ?, '霧島透子', ?)",
                (cid, name, NOW),
            )
    on_air(store, "commute", "2026-11-05", ["51", "1"], "2026-11-04T22:00:00Z")
    on_air(store, "lunch", "2026-11-07", ["52"], "2026-11-07T02:30:00Z")
    on_air(store, "lunch", "2026-11-08", ["2"], "2026-11-08T02:30:00Z")
    on_air(store, "commute", "2026-11-09", ["53", "2"], "2026-11-08T22:00:00Z")
    on_air(store, "commute", "2026-11-10", ["2"], "2026-11-09T22:00:00Z")
    with store.tx() as db:  # heard once, the first time: so not "not landing", only worn
        heard(db, "play", "2026-11-05T10:00:00Z", cid="51")
    found = report.exposure(store, now="2026-11-14T00:00:00Z", shows=SHOWS)
    assert found["ids"]["51"] is found["ids"]["52"] is found["ids"]["53"]
    assert found["ids"]["51"] == {"hours": 122.0, "times": 3, "cooling": True}  # worn, together
    assert found["ids"]["1"]["times"] == 1 and not found["ids"]["1"]["cooling"]
    # a take that never aired, found by a search, is the same song
    band = pool.aired(found, "54", "Turn The World Upside Down Band Ver.", "霧島透子")
    assert band is found["ids"]["51"]
    assert pool.aired(found, "55", "Turn The World Upside Down", "Somebody Else") is None
    # ... while the key the library is matched by still tells the takes apart
    from applemusic_mcp.radio import feedback

    assert feedback.track_key("Turn The World Upside Down Piano Ver.", "霧島透子") != (
        feedback.track_key("Turn The World Upside Down", "霧島透子")
    )
