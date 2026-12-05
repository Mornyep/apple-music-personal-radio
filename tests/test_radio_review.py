import datetime as dt
import json
import os
import time
from itertools import count

import pytest

from applemusic_mcp.radio import editions, review
from applemusic_mcp.radio.store import Store, set_meta
from tests.radio_helpers import add_track

D = dt.date
_ids = count(1)


@pytest.fixture(autouse=True)
def tokyo():
    """daily_plays groups by SQLite 'localtime'; pin the zone so days are stable."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Tokyo"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "radio.sqlite3")


def play(db, at, *, pid=None, cid=None, n=1, kind="play", source="mac_delta", name=None):
    db.execute(
        "INSERT INTO play_events(source, kind, persistent_id, catalog_id, name, artist, "
        "occurred_at, time_exact, count, dedupe_key) VALUES(?,?,?,?,?,?,?,1,?,?)",
        (source, kind, pid, cid, name, "Event Artist" if name else None, at, n, next(_ids)),
    )


def baseline(db, stamp):
    set_meta(db, "local_baseline_at", stamp)


# --- periods ------------------------------------------------------------------------


def test_week_starts_on_monday_and_crosses_the_year():
    assert review.period_bounds("week", "2027-01-01") == (
        D(2026, 12, 28),
        D(2027, 1, 4),
        "2026年12月28日–2027年1月3日",
    )
    monday, sunday = D(2026, 11, 9), D(2026, 11, 15)
    assert review.period_bounds("week", monday)[:2] == (monday, D(2026, 11, 16))
    assert review.period_bounds("week", sunday)[0] == monday
    assert review.period_bounds("week", D(2026, 11, 16))[0] == D(2026, 11, 16)
    assert review.period_bounds("week", monday)[2] == "2026年11月9日–11月15日"


def test_month_bounds_including_december_and_leap_february():
    assert review.period_bounds("month", "2026-12-31") == (
        D(2026, 12, 1),
        D(2027, 1, 1),
        "2026年12月",
    )
    assert review.period_bounds("month", D(2028, 2, 29))[:2] == (D(2028, 2, 1), D(2028, 3, 1))
    with pytest.raises(ValueError):
        review.period_bounds("year", "2026-01-01")
    with pytest.raises(ValueError):
        review.period_bounds("week", "not-a-date")


# --- coverage -----------------------------------------------------------------------


def test_coverage_is_honest_about_days_before_collection(store):
    with store.tx() as db:
        baseline(db, "2026-11-10T04:29:02Z")  # 13:29 in Tokyo
        add_track(db, 1, plays=3)
        play(db, "2026-11-11T03:00:00Z", pid="P1")
    week = review.summary(store, "week", now="2026-11-12T03:00:00Z")
    cov = week["coverage"]
    assert cov["status"] == "partial" and not cov["complete"] and cov["in_progress"]
    assert cov["unknown_days_before_data"] == 1  # Monday 9th: unknown, not silent
    assert cov["first_day_partial"] and cov["observed_from"] == "2026-11-10"
    assert cov["observed_days"] == 3 and cov["data_from"] == "2026-11-10"
    assert "不代表没听歌" in cov["note"] and "13:29" in cov["note"]
    assert week["totals"]["plays"] == 1

    october = review.summary(store, "month", "2026-10-15", now="2026-11-12T03:00:00Z")
    assert october["coverage"]["status"] == "none" and october["coverage"]["observed_days"] == 0
    assert october["coverage"]["unknown_days_before_data"] == 31
    assert october["totals"]["plays"] == 0
    # the week before collection cannot be compared against
    cmp = week["comparison"]
    assert cmp["available"] is False and cmp["rising_artists"] is None
    assert cmp["totals_change"] is None and cmp["previous"]["coverage"]["status"] == "none"


def test_coverage_complete_for_a_finished_fully_collected_week(store):
    with store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")  # midnight of 2 Nov in Tokyo
    week = review.summary(store, "week", "2026-11-05", now="2026-11-12T03:00:00Z")
    assert week["coverage"]["status"] == "complete" and week["coverage"]["complete"]
    assert week["coverage"]["first_day_partial"] is False
    assert week["coverage"]["note"] == "这一期的逐日记录是完整的。"
    # the running week is never "complete", even when every day so far is covered
    current = review.summary(store, "week", now="2026-11-12T03:00:00Z")
    assert current["coverage"]["status"] == "partial" and current["coverage"]["in_progress"]
    future = review.summary(store, "week", "2026-11-20", now="2026-11-12T03:00:00Z")
    assert future["coverage"]["status"] == "none" and "还没开始" in future["coverage"]["note"]


def test_empty_database_does_not_fail(store):
    for kind in review.KINDS:
        out = review.summary(store, kind, now="2026-11-12T03:00:00Z")
        assert out["coverage"]["status"] == "none" and out["coverage"]["data_from"] is None
        assert out["top_songs"] == [] and out["new_favorites"] == []
        assert out["comparison"]["available"] is False
        json.dumps(out)
    tl = review.timeline(store, now="2026-11-12T03:00:00Z")
    assert tl["months"] == [] and tl["daily"] == [] and tl["artist_ranks"]["artists"] == []
    assert tl["languages"]["by_plays"] == []
    json.dumps(tl)
    assert review.edition_archive(store) == []


# --- rankings -----------------------------------------------------------------------


def test_top_songs_and_artists_with_names_from_every_source(store):
    with store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        add_track(db, 1, "Alpha", "Band A", plays=40)
        add_track(db, 2, "Beta", "Band B", plays=40)
        add_track(db, 3, "Gamma", "Band A", plays=40)
        # a Music.app track without a catalog link: key is "pid:LOCAL"
        db.execute(
            "INSERT INTO local_tracks(persistent_id, name, artist, duration_s, first_seen, "
            "last_seen) VALUES('LOCAL','Local Song','Local Band',120.0,?,?)",
            ("2026-11-01T00:00:00Z", "2026-11-01T00:00:00Z"),
        )
        for day in (10, 11, 12):
            play(db, f"2026-11-{day}T03:00:00Z", pid="P1", n=2)
        play(db, "2026-11-10T03:00:00Z", pid="P2", n=3)
        play(db, "2026-11-10T03:00:00Z", pid="P3")
        play(db, "2026-11-11T03:00:00Z", pid="LOCAL")
        # known only from the recent-played list: the event carries its name
        play(db, "2026-11-11T03:00:00Z", cid="999", source="recent_played", name="Guest Song")
        # the same play seen by two sources on one day counts once (largest source)
        play(db, "2026-11-10T04:00:00Z", cid="2", source="recent_played", n=2)
        play(db, "2026-11-01T03:00:00Z", pid="P1", n=9)  # previous week
    out = review.summary(store, "week", now="2026-11-12T03:00:00Z")
    top = [(s["name"], s["artist"], s["plays"], s["days"]) for s in out["top_songs"]]
    assert top == [
        ("Alpha", "Band A", 6, 3),
        ("Beta", "Band B", 3, 1),
        ("Gamma", "Band A", 1, 1),
        ("Guest Song", "Event Artist", 1, 1),
        ("Local Song", "Local Band", 1, 1),
    ]
    assert out["top_songs"][4]["track_key"] == "pid:LOCAL"
    assert out["top_songs"][4]["catalog_id"] is None
    assert out["top_artists"][:2] == [
        {"artist": "Band A", "plays": 7},
        {"artist": "Band B", "plays": 3},
    ]
    totals = out["totals"]
    assert totals["plays"] == 12 and totals["songs"] == 5 and totals["active_days"] == 3
    # 180 s each for library songs, 120 s for the local one, unknown for the guest
    assert totals["minutes_estimated"] == round((10 * 180 + 120) / 60)
    assert totals["duration_known_share"] == round(11 / 12, 3)


def test_new_favourites_need_proof(store):
    with store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        # added inside the week
        add_track(db, 1, "Fresh", plays=1, added="2026-11-10T01:00:00Z")
        # old song, but its counter shows every play happened since collection began
        add_track(db, 2, "First Love", plays=2, added="2024-01-01T00:00:00Z")
        # old favourite: lifetime counter is far above what collection saw
        add_track(db, 3, "Old Hit", plays=50, added="2024-01-01T00:00:00Z")
        # library_songs/local first_seen fall inside the week (sync time), date_added
        # does not: this must NOT be called new
        add_track(db, 4, "Synced", plays=30, added="2023-05-01T00:00:00Z")
        play(db, "2026-11-10T03:00:00Z", pid="P1")
        play(db, "2026-11-11T03:00:00Z", pid="P2", n=2)
        play(db, "2026-11-10T03:00:00Z", pid="P3", n=4)
        play(db, "2026-11-10T03:00:00Z", pid="P4", n=5)
    out = review.summary(store, "week", now="2026-11-12T03:00:00Z")
    new = {s["name"]: s for s in out["new_favorites"]}
    assert set(new) == {"Fresh", "First Love"}
    assert new["Fresh"]["why"] == ["added_in_period", "first_play_in_period"]
    assert new["Fresh"]["added"] == "2026-11-10"
    assert new["First Love"]["why"] == ["first_play_in_period"]
    assert [s["name"] for s in out["new_favorites"]] == ["First Love", "Fresh"]
    assert out["library_added"]["count"] == 1
    assert out["library_added"]["recent"][0]["name"] == "Fresh"


def test_comparison_with_the_previous_week(store):
    with store.tx() as db:
        baseline(db, "2026-09-30T15:00:00Z")
        add_track(db, 1, "X1", "Artist X", plays=99)
        add_track(db, 2, "Y1", "Artist Y", plays=99)
        add_track(db, 3, "Z1", "Artist Z", plays=99)
        play(db, "2026-11-03T03:00:00Z", pid="P1", n=5)
        play(db, "2026-11-04T03:00:00Z", pid="P3", n=2)
        play(db, "2026-11-10T03:00:00Z", pid="P1", n=1)
        play(db, "2026-11-11T03:00:00Z", pid="P2", n=4)
        play(db, "2026-11-11T03:00:00Z", pid="P3", n=2)
        play(db, "2026-11-12T03:00:00Z", pid="P2", kind="skip", n=3, source="mac_delta")
    out = review.summary(store, "week", "2026-11-12", now="2026-11-16T03:00:00Z")
    cmp = out["comparison"]
    assert cmp["available"] and cmp["fair"] and cmp["reason"] is None
    assert cmp["previous"]["label"] == "2026年11月2日–11月8日"
    assert cmp["totals_change"]["plays"] == 7 - 7 and cmp["totals_change"]["songs"] == 1
    assert cmp["rising_artists"] == [
        {"artist": "Artist Y", "plays": 4, "previous_plays": 0, "change": 4}
    ]
    assert cmp["falling_artists"][0]["artist"] == "Artist X"
    assert cmp["falling_artists"][0]["change"] == -4
    assert [d["artist"] for d in cmp["new_artists"]] == ["Artist Y"]
    assert all(d["artist"] != "Artist Z" for d in cmp["rising_artists"] + cmp["falling_artists"])
    assert [(s["name"], s["skips"], s["plays"]) for s in out["skips"]] == [("Y1", 3, 4)]
    assert out["totals"]["skips"] == 3

    running = review.summary(store, "week", "2026-11-12", now="2026-11-12T03:00:00Z")
    assert running["comparison"]["available"] and not running["comparison"]["fair"]


# --- radio and preferences ------------------------------------------------------------


def test_radio_editions_adds_and_preferences_in_the_period(store):
    with store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        db.execute(
            "INSERT INTO managed_playlists VALUES('lunch','p.1','午休电台','2026-11-01T00:00:00Z')"
        )
        add_track(db, 7, "Radio Find", "Someone", plays=2, added="2026-11-10T05:00:00Z")
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at) VALUES('7','i.7','Radio Find','Someone','lunch',2,?)",
            ("2026-11-10T05:00:00Z",),
        )
        play(db, "2026-11-11T03:00:00Z", pid="P7", n=2)
        db.execute(
            "INSERT INTO preferences(scope, verdict, catalog_id, name, artist, match_key, "
            "created_at, revoked_at) VALUES('track','love','7','Radio Find','Someone','t:x',?,"
            "NULL), ('artist','block',NULL,NULL,'Loud','a:loud',?,?),"
            "('track','love','8','Old','A','t:y','2026-10-01T00:00:00Z',NULL)",
            ("2026-11-11T00:00:00Z", "2026-11-11T01:00:00Z", "2026-11-11T02:00:00Z"),
        )
    common = dict(origin="dj", title="", description="", track_ids=["7"])
    editions.record(store, theme="lunch", day="2026-11-10", status="trial", **common)
    editions.record(
        store, theme="lunch", day="2026-11-10", status="published", **{**common, "title": "雨天"}
    )
    editions.record(store, theme="night", day="2026-11-03", status="trial", **common)
    out = review.summary(store, "week", now="2026-11-12T03:00:00Z")
    (edition,) = out["radio"]["editions"]
    assert (edition["program"], edition["title"], edition["status_label"]) == (
        "午休电台",
        "雨天",
        "已发布",
    )
    assert edition["revision"] == 2 and edition["revisions"] == 2 and edition["tracks"] == 1
    (added,) = out["radio"]["library_adds"]
    assert added["plays_since"] == 2 and added["plays_in_period"] == 2
    assert added["local_match"] == "linked"
    prefs = [(p["verdict"], p["scope"], p["revoked"]) for p in out["preferences"]]
    assert prefs == [("love", "track", False), ("block", "artist", True)]
    archive = review.edition_archive(store)
    assert [(e["date"], e["theme"]) for e in archive] == [
        ("2026-11-10", "lunch"),
        ("2026-11-03", "night"),
    ]


def test_radio_adds_without_a_link_are_matched_by_name_or_unknown(store):
    with store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        # Music.app has the song, but no track_links row yet: plays sit under "pid:U1"
        db.execute(
            "INSERT INTO local_tracks(persistent_id, name, artist, first_seen, last_seen) "
            "VALUES('U1','ＦＬＡＭＥ','Singer',?,?)",
            ("2026-11-10T07:00:00Z", "2026-11-10T07:00:00Z"),
        )
        play(db, "2026-11-11T03:00:00Z", pid="U1", n=3)
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at) VALUES('501','i.501','FLAME','Singer','lunch',1,?),"
            "('502','i.502','Nowhere','Nobody','lunch',1,?)",
            ("2026-11-10T07:00:00Z", "2026-11-10T07:00:00Z"),
        )
    adds = review.summary(store, "week", now="2026-11-12T03:00:00Z")["radio"]["library_adds"]
    by_id = {a["catalog_id"]: a for a in adds}
    assert by_id["501"]["local_match"] == "name"
    assert by_id["501"]["plays_since"] == 3 and by_id["501"]["plays_in_period"] == 3
    # no local copy at all: the count is unknown, never a made-up zero
    assert by_id["502"]["local_match"] == "none" and by_id["502"]["plays_since"] is None


# --- Replay ---------------------------------------------------------------------------


def _replay(db, sid, period, year, month, items, attrs=None):
    db.execute(
        "INSERT INTO replay_summaries VALUES(?,?,?,?,?,?)",
        (sid, period, year, month, json.dumps(attrs or {}), "2026-11-01T00:00:00Z"),
    )
    for kind, rank, item_id, name, artist, plays, first in items:
        db.execute(
            "INSERT INTO replay_items VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sid, kind, rank, item_id, name, artist, plays, plays * 3, first, first),
        )


@pytest.fixture
def replay_store(store):
    with store.tx() as db:
        _replay(
            db,
            "month-2026-9",
            "month",
            2026,
            9,
            [("artist", 1, "a1", "Old One", None, 50, None)]
            + [("artist", r, f"x{r}", f"Filler {r}", None, 50 - r, None) for r in range(2, 9)]
            + [("artist", 9, "a3", "Climber", None, 10, None)],
            {"listenTimeInMinutes": 900},
        )
        _replay(
            db,
            "month-2026-10",
            "month",
            2026,
            10,
            [
                ("artist", 1, "a2", "New Face", None, 61, "2026-10-08T00:00:00Z"),
                ("artist", 2, "a3", "Climber", None, 40, None),
                ("album", 1, "b1", "Record", "New Face", 30, None),
            ]
            + [("artist", r, f"x{r}", f"Filler {r}", None, 40 - r, None) for r in range(3, 9)]
            + [("artist", 9, "x2", "Filler 2", None, 20, None)],
            {"listenTimeInMinutes": 1200, "uniqueSongCount": 80},
        )
        _replay(
            db,
            "year-2026",
            "year",
            2026,
            None,
            [
                ("song", 1, "s1", "October Song", "New Face", 40, "2026-10-09T00:00:00Z"),
                ("song", 2, "s2", "January Song", "Old One", 30, "2026-01-02T00:00:00Z"),
            ],
        )
    return store


def test_month_review_falls_back_on_replay(replay_store):
    out = review.summary(replay_store, "month", "2026-10-15", now="2026-11-12T03:00:00Z")
    assert out["coverage"]["status"] == "none"
    rp = out["replay"]
    assert rp["available"] and rp["summary_id"] == "month-2026-10" and rp["minutes"] == 1200
    assert rp["source"] == "Apple Music Replay 月度汇总"
    assert [a["name"] for a in rp["top_artists"][:2]] == ["New Face", "Climber"]
    assert rp["top_albums"][0]["name"] == "Record"
    vs = rp["vs_previous_month"]
    assert [a["name"] for a in vs["entered_top10"]] == ["New Face"]
    assert vs["climbed"] == [{"name": "Climber", "rank": 2, "previous_rank": 9}]
    assert [a["name"] for a in vs["left_top10"]] == ["Old One"]
    assert [s["name"] for s in rp["year_songs_first_played_this_month"]] == ["October Song"]

    november = review.summary(replay_store, "month", now="2026-11-12T03:00:00Z")
    assert november["replay"]["available"] is False
    assert "replay" not in review.summary(replay_store, "week", now="2026-11-12T03:00:00Z")


def test_timeline(replay_store):
    with replay_store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        add_track(db, 1, plays=10, added="2026-09-30T16:00:00Z", locale="ja")  # 1 Oct Tokyo
        add_track(db, 2, plays=30, added="2026-10-20T00:00:00Z", locale="en-US")
        add_track(db, 3, plays=0, added="2026-11-02T00:00:00Z", locale=None)
        add_track(db, 4, plays=5, added="2026-11-03T00:00:00Z", pid="P4")
        db.execute("UPDATE catalog_tracks SET audio_locale=NULL WHERE catalog_id='3'")
        add_track(db, 5, plays=5, added="2026-11-03T00:00:00Z", pid="P4b")
        db.execute(
            "UPDATE local_tracks SET removed_at='2026-11-05T00:00:00Z' WHERE persistent_id='P4b'"
        )
        play(db, "2026-11-03T03:00:00Z", pid="P1", n=2)
        play(db, "2026-11-05T03:00:00Z", pid="P2", kind="skip")
    tl = review.timeline(replay_store, now="2026-11-12T03:00:00Z")
    assert [m["month"] for m in tl["months"]] == ["2026-09", "2026-10"]
    assert [y["year"] for y in tl["years"]] == [2026]
    assert tl["years"][0]["songs"][0]["name"] == "October Song"
    grid = tl["artist_ranks"]
    assert grid["months"] == ["2026-09", "2026-10"]
    rows = {a["name"]: a for a in grid["artists"]}
    assert rows["Old One"]["ranks"] == [1, None] and rows["New Face"]["ranks"] == [None, 1]
    assert grid["candidates"] == grid["shown"] == len(grid["artists"])
    assert "Climber" not in rows or rows["Climber"]["best_rank"] <= 5
    assert grid["artists"][0]["first_top10"] <= grid["artists"][-1]["first_top10"]
    (shift,) = tl["shifts"]
    assert shift["month"] == "2026-10" and shift["number_one"] == "New Face"
    assert [a["name"] for a in shift["entered"]] == ["New Face"]
    assert [a["name"] for a in shift["left"]] == ["Old One"]
    growth = [(g["month"], g["added"], g["total"]) for g in tl["library_growth"]]
    assert growth == [("2026-10", 2, 2), ("2026-11", 2, 4)]  # removed track not counted
    assert tl["library_growth"][0]["locales"] == {"en-US": 1, "ja": 1}
    assert tl["daily"] == [
        {"day": "2026-11-03", "plays": 2, "skips": 0},
        {"day": "2026-11-05", "plays": 0, "skips": 1},
    ]
    langs = tl["languages"]
    assert langs["by_plays"][0] == {"locale": "en-US", "count": 30, "share": 0.667}
    assert {x["locale"] for x in langs["by_songs"]} == {"ja", "en-US", "unknown"}
    assert tl["data_from"] == "2026-11-02"
    json.dumps(tl)


def test_summary_is_deterministic(replay_store):
    with replay_store.tx() as db:
        baseline(db, "2026-11-01T15:00:00Z")
        for cid in range(1, 6):
            add_track(db, cid, plays=20)
            play(db, "2026-11-10T03:00:00Z", pid=f"P{cid}", n=2)
    first = review.summary(replay_store, "month", now="2026-11-12T03:00:00Z")
    second = review.summary(replay_store, "month", now="2026-11-12T03:00:00Z")
    assert json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)
    assert [s["name"] for s in first["top_songs"]] == [f"Song {i}" for i in range(1, 6)]
