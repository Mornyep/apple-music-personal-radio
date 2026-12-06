import datetime as dt
import json
import logging
import re

import pytest

from applemusic_mcp.radio import local, websync
from applemusic_mcp.radio.store import Store, set_meta
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import add_track


class FakeClient:
    """Answers GETs from a route table: path -> body, callable(params) or WebError."""

    def __init__(self, routes, budget=1000):
        self.routes, self.budget, self.requests, self.calls = routes, budget, 0, []

    def get(self, path, params=None):
        if self.requests >= self.budget:
            raise WebError("BUDGET_EXHAUSTED")
        self.requests += 1
        self.calls.append((path, dict(params or {})))
        answer = self.routes[path]
        if callable(answer):
            answer = answer(dict(params or {}))
        if isinstance(answer, WebError):
            raise answer
        return answer


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        set_meta(db, "storefront", "jp")
    return s


def song(i, **attrs):
    base = {
        "name": f"Song {i}",
        "artistName": "Artist",
        "albumName": "Album",
        "durationInMillis": 200000,
        "isrc": f"ISRC{i}",
        "audioLocale": "ja",
        "genreNames": ["J-Pop"],
        "releaseDate": "2024-01-01",
    }
    base.update(attrs)
    return {"id": str(i), "type": "songs", "attributes": base}


# --- new_at_head -------------------------------------------------------------------


@pytest.mark.parametrize(
    "previous, current, expected",
    [
        ([], ["a", "b"], []),  # first poll is a baseline
        (["a", "b", "c"], ["a", "b", "c"], []),  # nothing played
        (["a", "b", "c"], ["x", "a", "b"], ["x"]),  # one new track, list truncated
        (["a", "b", "c"], ["y", "x", "a", "b", "c"], ["y", "x"]),
        (["a", "b", "c", "d"], ["c", "a", "b", "d"], ["c"]),  # an older track replayed
        (["a", "b", "c", "d"], ["x", "c", "a", "b"], ["x", "c"]),  # new track + a replay
        (["a", "b"], ["x", "y"], ["x", "y"]),  # nothing recognisable: all new
        (["a", "b", "c"], [], []),
    ],
)
def test_new_at_head(previous, current, expected):
    assert websync.new_at_head(previous, current) == expected


@pytest.mark.parametrize(
    "previous, current, expected",
    [
        (["a", "b", "c", "d"], ["a", "c", "d", "e"], []),  # one dropped out, one moved up into view
        (["a", "b", "c", "d"], ["a", "b", "c", "x"], []),  # the last one dropped out
        (["a", "b", "c"], ["a", "b", "c", "d"], []),  # the list grew at the bottom
        (["a", "b", "c", "b", "d"], ["a", "c", "b", "d", "e"], []),  # two entries of b merged
        (["a", "b", "c", "d", "e"], ["x", "a", "c", "d", "e"], ["x"]),  # a play, and b dropped out
        (["a", "b", "c", "d", "e"], ["d", "a", "b", "e"], ["d"]),  # a replay, and c dropped out
        (
            ["a", "b", "c", "d"],
            ["x", "a", "y", "z"],
            ["x", "a", "y", "z"],
        ),  # one old song is no anchor
        # b dropped out, and the older entry of x (just past the end) moved up into view
        (["a", "x", "b", "c", "d"], ["a", "x", "c", "d", "x"], []),
    ],
)
def test_new_at_head_anchors_on_any_stretch_of_the_previous_list(previous, current, expected):
    assert websync.new_at_head(previous, current) == expected


def test_an_older_entry_moving_into_view_is_not_part_of_the_anchor():
    previous = [f"p{i}" for i in range(30)]
    previous[5] = "x"  # x also sits just past the end of the list
    current = [s for s in previous if s != "p12"] + ["x"]
    found = websync.read_recent(previous, current, 3600)
    assert found == {"plays": [], "reading": "anchored"}


@pytest.mark.parametrize(
    "previous, current, expected",
    [
        (["a", "b", "c", "b", "d"], ["a", "c", "b", "d"], []),  # two b merged, the upper gone
        (["a", "b", "c", "b", "d"], ["a", "b", "c", "d"], []),  # two b merged, the lower gone
        (["a", "b", "c", "d", "e"], ["c", "a", "b", "c", "d"], ["c"]),  # replay, old entry stays
    ],
)
def test_new_at_head_takes_the_smallest_head_that_anchors(previous, current, expected):
    # Each of these also reads as a longer exact head, by swallowing a repeated id.
    assert websync.new_at_head(previous, current) == expected


def test_a_list_with_nothing_to_anchor_on_soon_after_a_poll_was_reshuffled():
    found = websync.read_recent(["a", "b"], ["x", "y"], websync.RECENT_GAP - 1)
    assert found == {"plays": [], "reading": "reshuffled"}


def test_a_list_with_nothing_to_anchor_on_after_a_long_gap_is_all_plays():
    found = websync.read_recent(["a", "b"], ["x", "y"], websync.RECENT_GAP)
    assert found == {"plays": ["x", "y"], "reading": "replaced"}


def test_read_recent_says_when_it_anchored_below_the_head():
    found = websync.read_recent(["a", "b", "c", "d"], ["x", "a", "c", "d"], 3600)
    assert found == {"plays": ["x"], "reading": "anchored"}


def test_songs_back_where_they_were_two_polls_ago_are_not_plays():
    before = ["a", "b", "c", "d", "e", "f"]
    previous = ["a", "d", "e", "f"]  # b and c dropped out for one poll
    current = ["x", "a", "b", "c", "d", "e"]  # one new play, and b and c are back
    found = websync.read_recent(previous, current, 3600, before)
    # a never left: only b and c came back, though a falls out of the head with them
    assert found == {"plays": ["x"], "reading": "head", "restored": 2}


def test_an_album_replayed_in_order_across_two_polls_is_still_played():
    before = ["d", "c", "b", "a", "x", "y"]  # after one full listen of a-d
    previous = ["b", "a", "d", "c", "x", "y"]  # halfway through the replay
    current = ["d", "c", "b", "a", "x", "y"]  # the replay done: back in the order of before
    found = websync.read_recent(previous, current, 3600, before)
    assert found == {"plays": ["d", "c"], "reading": "head"}


def test_a_single_song_coming_back_still_counts_as_a_play():
    # 11-19: the one song that came back had really been played again (the Mac heard it)
    before = ["a", "b", "c", "d"]
    previous = ["b", "c", "d", "e"]  # a dropped out, e moved up into view
    found = websync.read_recent(previous, ["x", "a", "b", "c"], 3600, before)
    assert found == {"plays": ["x", "a"], "reading": "head"}


def test_plays_between_the_last_two_polls_do_not_shorten_the_next_reading():
    found = websync.read_recent(["y", "a", "b"], ["x", "y", "a"], 3600, ["a", "b", "c"])
    assert found == {"plays": ["x"], "reading": "head"}


# --- recent ---------------------------------------------------------------------------


def poll_recent(store, monkeypatch, at, ids):
    monkeypatch.setattr(websync, "utcnow", lambda: at)
    routes = {"/v1/me/recent/played/tracks": {"data": [song(i) for i in ids]}}
    return websync.sync_recent(store, FakeClient(routes))


def recorded(store):
    with store.read() as db:
        return [r[0] for r in db.execute("SELECT catalog_id FROM play_events ORDER BY id")]


def test_recent_first_poll_is_baseline_then_events(store):
    routes = {"/v1/me/recent/played/tracks": {"data": [song(1), song(2)]}}
    first = websync.sync_recent(store, FakeClient(routes))
    assert first == {"tracks": 2, "new_at_head": 0, "baseline": True}
    routes["/v1/me/recent/played/tracks"] = {"data": [song(9), song(1), song(2)]}
    second = websync.sync_recent(store, FakeClient(routes))
    assert second["new_at_head"] == 1 and second["baseline"] is False
    with store.read() as db:
        events = [dict(r) for r in db.execute("SELECT * FROM play_events")]
        polls = db.execute("SELECT fetched_at FROM recent_polls ORDER BY id").fetchall()
        assert (
            db.execute("SELECT audio_locale FROM catalog_tracks WHERE catalog_id='9'").fetchone()[0]
            == "ja"
        )
    (event,) = events
    assert (event["source"], event["kind"], event["catalog_id"], event["time_exact"]) == (
        "recent_played",
        "play",
        "9",
        0,
    )
    assert event["name"] == "Song 9"
    assert (event["window_start"], event["window_end"]) == (polls[0][0], polls[1][0])


def test_recent_ignores_non_song_entries(store):
    routes = {
        "/v1/me/recent/played/tracks": {
            "data": [song(1), {"id": "x", "type": "music-videos"}, None]
        }
    }
    assert websync.sync_recent(store, FakeClient(routes))["tracks"] == 1


def test_recent_songs_dropping_out_of_the_middle_are_not_read_as_plays(store, monkeypatch):
    poll_recent(store, monkeypatch, "2026-12-03T17:12:00Z", range(1, 31))
    # 12-03: thirteen songs vanished from the middle and ten from beyond moved up
    later = [1, 2, 3, *range(17, 31), *range(31, 41)]
    found = poll_recent(store, monkeypatch, "2026-12-03T18:12:00Z", later)
    assert found == {"tracks": 27, "new_at_head": 0, "baseline": False, "reading": "anchored"}
    assert recorded(store) == []


def test_a_reshuffled_recent_list_records_nothing_and_becomes_the_baseline(
    store, monkeypatch, caplog
):
    poll_recent(store, monkeypatch, "2026-12-03T10:00:00Z", range(1, 31))
    with caplog.at_level(logging.WARNING, logger=websync.__name__):
        found = poll_recent(store, monkeypatch, "2026-12-03T11:00:00Z", range(101, 131))
    assert (found["reading"], found["new_at_head"]) == ("reshuffled", 0)
    assert "reshuffled" in caplog.text
    after = poll_recent(store, monkeypatch, "2026-12-03T12:00:00Z", [200, *range(101, 130)])
    assert after == {"tracks": 30, "new_at_head": 1, "baseline": False}
    assert recorded(store) == ["200"]


def test_a_recent_list_replaced_after_a_long_gap_is_all_plays_inside_the_gap(store, monkeypatch):
    poll_recent(store, monkeypatch, "2026-12-01T00:00:00Z", range(1, 31))
    found = poll_recent(store, monkeypatch, "2026-12-03T00:00:00Z", range(101, 131))
    assert (found["reading"], found["new_at_head"]) == ("replaced", 30)
    with store.read() as db:
        windows = set(db.execute("SELECT window_start, window_end FROM play_events").fetchall())
    assert {tuple(w) for w in windows} == {("2026-12-01T00:00:00Z", "2026-12-03T00:00:00Z")}


def test_recent_songs_back_after_a_one_poll_glitch_are_not_plays(store, monkeypatch):
    full = list(range(1, 28))
    poll_recent(store, monkeypatch, "2026-11-17T11:34:00Z", full)
    # 11-17: the top fifteen went missing for one poll, then came back in place
    glitch = poll_recent(store, monkeypatch, "2026-11-17T12:34:00Z", full[15:])
    assert glitch["new_at_head"] == 0
    back = poll_recent(store, monkeypatch, "2026-11-17T13:35:00Z", full)
    assert back == {"tracks": 27, "new_at_head": 0, "baseline": False, "restored": 15}
    assert recorded(store) == []


# --- replay ---------------------------------------------------------------------------


def entry(kind, target_id, plays, **target_attrs):
    target = {"id": str(target_id), "type": kind + "s"}
    if target_attrs:
        target["attributes"] = target_attrs
    return {
        "id": f"x-{target_id}",
        "type": f"{kind}-period-summaries",
        "attributes": {
            "playCount": plays,
            "listenTimeInMinutes": plays * 3,
            "firstPlayed": "2026-01-22T16:26:40Z",
            "lastPlayed": "2026-10-17T07:37:40Z",
        },
        "relationships": {kind: {"data": [target]}},
    }


def summary(sid, period, year, month=None):
    views = {
        "top-songs": {"data": [entry("song", 101, 167), entry("song", 102, 149)]},
        "top-albums": {"data": [entry("album", 201, 70, name="Album A", artistName="Band")]},
        "top-artists": {"data": [entry("artist", 301, 61, name="Band")]},
    }
    attrs = {"period": period, "year": year}
    if month:
        attrs["month"] = month
    return {"data": [{"id": sid, "type": "music-summaries", "attributes": attrs, "views": views}]}


def replay_routes(years=(2026, 2025), months_2026=(9, 10), months_2025=(12,)):
    def search(params):
        if params["period"] == "year":
            return {"data": [{"id": f"year-{y}"} for y in years]}
        wanted = {"2026": months_2026, "2025": months_2025}[params["year"]]
        return {"data": [{"id": f"month-{params['year']}-{m}"} for m in wanted]}

    def summaries(params):
        sid = params["ids"]
        if sid == "year-2025":
            return WebError("HTTP_404")
        if sid.startswith("year-"):
            return summary(sid, "year", int(sid[5:]))
        _, year, month = sid.split("-")
        return summary(sid, "month", int(year), int(month))

    return {
        "/v1/me/music-summaries/search": search,
        "/v1/me/music-summaries": summaries,
        "/v1/catalog/jp/songs": lambda params: {
            "data": [song(i) for i in params["ids"].split(",")]
        },
    }


def test_replay_stores_year_songs_but_not_month_songs(store):
    client = FakeClient(replay_routes())
    out = websync.sync_replay(store, client)
    assert out["summaries"] == 3 and out["songs_resolved"] == 2 and out["years"] == [2026, 2025]
    with store.read() as db:
        kinds = {
            (r["summary_id"], r["kind"]): r["n"]
            for r in db.execute(
                "SELECT summary_id, kind, COUNT(*) AS n FROM replay_items GROUP BY summary_id, kind"
            )
        }
        named = db.execute(
            "SELECT name, artist, play_count, first_played FROM replay_items "
            "WHERE summary_id='year-2026' AND kind='song' AND rank=1"
        ).fetchone()
        month = db.execute(
            "SELECT period, year, month FROM replay_summaries WHERE summary_id='month-2026-10'"
        ).fetchone()
    assert kinds[("year-2026", "song")] == 2 and ("month-2026-10", "song") not in kinds
    assert kinds[("month-2026-10", "album")] == 1 and kinds[("month-2026-9", "artist")] == 1
    assert tuple(named) == ("Song 101", "Artist", 167, "2026-01-22T16:26:40Z")
    assert tuple(month) == ("month", 2026, 10)
    views = [p["views"] for path, p in client.calls if path == "/v1/me/music-summaries"]
    assert "top-songs,top-albums,top-artists" in views and "top-albums,top-artists" in views


def test_replay_daily_run_limits_older_summaries_and_skips_404(store):
    routes = replay_routes(months_2026=tuple(range(1, 11)))
    out = websync.sync_replay(store, FakeClient(routes))
    assert out["summaries"] == 6  # year + 2 latest months + 3 older months
    with store.read() as db:
        have = {r[0] for r in db.execute("SELECT summary_id FROM replay_summaries")}
    assert {"year-2026", "month-2026-10", "month-2026-9", "month-2026-8"} <= have
    assert "year-2025" not in have


def test_replay_backfill_fetches_everything_available(store):
    routes = replay_routes(months_2026=tuple(range(1, 11)))
    out = websync.sync_replay(store, FakeClient(routes), backfill=True)
    with store.read() as db:
        have = {r[0] for r in db.execute("SELECT summary_id FROM replay_summaries")}
    assert out["summaries"] == 12 and "month-2025-12" in have and "month-2026-1" in have


def test_replay_refresh_replaces_items(store):
    websync.sync_replay(store, FakeClient(replay_routes()))
    websync.sync_replay(store, FakeClient(replay_routes()))
    with store.read() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM replay_items WHERE summary_id='year-2026' AND kind='song'"
            ).fetchone()[0]
            == 2
        )


def test_replay_without_any_year(store):
    routes = {"/v1/me/music-summaries/search": {"data": []}}
    assert websync.sync_replay(store, FakeClient(routes)) == {"summaries": 0, "items": 0}


# --- recommendations / heavy rotation -----------------------------------------------------


def test_recommendations_are_paged_by_offset_and_stored(store):
    def page(params):
        group = {
            "id": f"g{params['offset']}",
            "attributes": {
                "title": {"stringForDisplay": "For you"},
                "kind": "music-recommendations",
                "nextUpdateDate": "2026-11-11T00:00:00Z",
            },
            "relationships": {
                "contents": {
                    "data": [
                        {
                            "id": "pl.1",
                            "type": "playlists",
                            "attributes": {"name": "Mix", "curatorName": "Apple"},
                        },
                        {
                            "id": "al.1",
                            "type": "albums",
                            "attributes": {"name": "LP", "artistName": "Band"},
                        },
                    ]
                }
            },
        }
        return {"data": [group], "next": "/v1/me/recommendations?offset=10"}

    client = FakeClient({"/v1/me/recommendations": page})
    assert websync.sync_recommendations(store, client) == {"groups": 2, "items": 4}
    assert [p["offset"] for _, p in client.calls] == [0, 1]
    with store.read() as db:
        row = db.execute(
            "SELECT group_title, group_kind, item_type, name, artist FROM recommendation_items "
            "WHERE item_id='pl.1' AND group_id='g0'"
        ).fetchone()
    assert tuple(row) == ("For you", "music-recommendations", "playlists", "Mix", "Apple")


def test_heavy_rotation_replaces_todays_rows(store):
    routes = {
        "/v1/me/history/heavy-rotation": {
            "data": [
                {
                    "id": "l.1",
                    "type": "library-albums",
                    "attributes": {"name": "EP", "artistName": "Band"},
                }
            ]
        }
    }
    websync.sync_heavy_rotation(store, FakeClient(routes))
    assert websync.sync_heavy_rotation(store, FakeClient(routes)) == {"items": 1}
    with store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM heavy_rotation").fetchone()[0] == 1


# --- library and links ------------------------------------------------------------------------


def lib_song(i, catalog=True, **attrs):
    base = {
        "name": f"Song {i}",
        "artistName": "Artist",
        "albumName": "Album",
        "durationInMillis": 200000,
    }
    if catalog:
        base["playParams"] = {"id": f"i.{i}", "catalogId": str(1000 + i)}
    base.update(attrs)
    return {"id": f"i.{i}", "type": "library-songs", "attributes": base}


def library_routes(pages, total):
    def handler(params):
        index = params["offset"] // 100
        body = {"data": pages[index], "meta": {"total": total}}
        if index + 1 < len(pages):
            body["next"] = "/v1/me/library/songs?offset=x"
        return body

    return {"/v1/me/library/songs": handler}


def test_library_pages_by_offset_and_flags_removed_only_when_complete(store):
    page1 = [lib_song(i) for i in range(100)]
    page2 = [lib_song(i) for i in range(100, 130)]
    out = websync.sync_library(store, FakeClient(library_routes([page1, page2], 130)))
    assert (out["songs"], out["total"], out["removed"]) == (130, 130, 0)
    with store.tx() as db:  # make the stored rows look older than the next run
        db.execute("UPDATE library_songs SET last_seen='2026-01-01T00:00:00Z'")
    out = websync.sync_library(store, FakeClient(library_routes([page1], 100)))
    assert out["removed"] == 30
    with store.read() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM library_songs WHERE removed_at IS NULL").fetchone()[0]
            == 100
        )


def test_interrupted_library_run_keeps_pages_and_flags_nothing(store):
    page1 = [lib_song(i) for i in range(100)]
    websync.sync_library(store, FakeClient(library_routes([page1, [lib_song(100)]], 101)))
    with store.tx() as db:
        db.execute("UPDATE library_songs SET last_seen='2026-01-01T00:00:00Z'")
    client = FakeClient(library_routes([page1, [lib_song(100)]], 101), budget=1)
    out = websync.run_task(store, "library", client)
    assert out["status"] == "BUDGET_EXHAUSTED"
    with store.read() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM library_songs WHERE removed_at IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM library_songs WHERE last_seen > '2026-06-01'"
            ).fetchone()[0]
            == 100
        )


def test_library_song_without_play_params_and_purchased_flag(store):
    purchased = lib_song(2, playParams={"id": "i.2", "catalogId": "1002", "purchasedId": "1002"})
    websync.sync_library(
        store, FakeClient(library_routes([[lib_song(1, catalog=False), purchased]], 2))
    )
    with store.read() as db:
        rows = {
            r["library_id"]: (r["catalog_id"], r["purchased"])
            for r in db.execute("SELECT * FROM library_songs")
        }
    assert rows == {"i.1": (None, 0), "i.2": ("1002", 1)}


def local_track(pid, name, artist="Artist", album="Album", duration=200.0):
    row = dict(
        persistent_id=pid,
        database_id=1,
        name=name,
        artist=artist,
        album=album,
        album_artist=artist,
        genre="Pop",
        duration_s=duration,
        year=2020,
        date_added="2024-01-01T00:00:00Z",
        cloud_status="subscription",
        track_class="sharedTrack",
        played_count=1,
        played_date="2026-11-01T00:00:00Z",
        skipped_count=0,
        skipped_date=None,
        rating=0,
        rating_kind="computed",
        favorited=0,
        disliked=0,
    )
    return row


def test_link_tracks_matches_by_names_then_duration(store):
    songs = [
        lib_song(1, name="Hello World"),
        lib_song(
            2, name="Ｆｕｌｌ－Ｗｉｄｔｈ！", albumName="Other Album"
        ),  # different album, same length
        lib_song(3, name="Twice", catalog=False),
        lib_song(4, name="Twice"),  # same names, has a catalog id
        lib_song(5, name="Long One", albumName="Live", durationInMillis=400000),
    ]
    websync.sync_library(store, FakeClient(library_routes([songs], 5)))
    local.apply_snapshot(
        store,
        [
            local_track("P1", "hello  world"),
            local_track("P2", "Full-Width!"),
            local_track("P3", "Twice"),
            local_track("P4", "Long One", album="Studio"),  # album differs and so does the length
            local_track("P5", "Not In Cloud"),
        ],
        "2026-11-10T00:00:00Z",
    )
    counts = websync.link_tracks(store)
    assert counts == {"name_artist_album": 2, "name_artist_duration": 1, "unlinked": 2}
    with store.read() as db:
        links = {
            r["persistent_id"]: (r["library_id"], r["catalog_id"], r["method"], r["confidence"])
            for r in db.execute("SELECT * FROM track_links")
        }
    assert links["P1"] == ("i.1", "1001", "name_artist_album", 1.0)
    assert links["P2"] == ("i.2", "1002", "name_artist_duration", 0.8)
    assert links["P3"][:2] == ("i.4", "1004")
    assert "P4" not in links and "P5" not in links


# --- run_task and scheduling -------------------------------------------------------------------


def test_run_task_records_success(store):
    routes = {"/v1/me/history/heavy-rotation": {"data": []}}
    out = websync.run_task(store, "heavy_rotation", FakeClient(routes))
    assert out == {"task": "heavy_rotation", "status": "ok", "requests": 1, "items": 0}
    with store.read() as db:
        row = db.execute("SELECT task, status, requests FROM sync_runs").fetchone()
    assert tuple(row) == ("heavy_rotation", "ok", 1)
    assert store.get_meta("web_session") == "ok" and store.get_meta("web_last_ok")


def test_run_task_throttle_sets_backoff(store):
    out = websync.run_task(
        store, "recent", FakeClient({"/v1/me/recent/played/tracks": WebError("THROTTLED")})
    )
    assert out["status"] == "THROTTLED"
    backoff = store.get_meta("web_backoff_until")
    assert websync.due_tasks(store) == []
    assert websync.due_tasks(store, websync.stamp(websync.epoch(backoff) + 1800)) != []


def test_run_task_expired_session_is_remembered_and_probed_rarely(store):
    expired = FakeClient({"/v1/me/recent/played/tracks": WebError("SESSION_EXPIRED")})
    assert websync.run_task(store, "recent", expired)["status"] == "SESSION_EXPIRED"
    assert store.get_meta("web_session") == "SESSION_EXPIRED"
    assert websync.due_tasks(store) == []
    later = websync.stamp(websync.epoch(store.get_meta("web_session_since")) + 7 * 3600)
    assert websync.due_tasks(store, later) == ["recent"]
    ok = FakeClient({"/v1/me/recent/played/tracks": {"data": [song(1)]}})
    assert websync.run_task(store, "recent", ok)["status"] == "ok"
    assert store.get_meta("web_session") == "ok"


def test_run_task_internal_error_is_contained(store, monkeypatch):
    def broken(store, client):
        raise KeyError("secret-looking detail")

    monkeypatch.setitem(websync._RUNNERS, "heavy_rotation", broken)
    out = websync.run_task(store, "heavy_rotation", FakeClient({}))
    assert out["status"] == "INTERNAL_ERROR:KeyError"
    with store.read() as db:
        assert "secret-looking" not in json.dumps(
            [tuple(r) for r in db.execute("SELECT * FROM sync_runs")]
        )


def test_run_task_rejects_unknown_task(store):
    with pytest.raises(ValueError):
        websync.run_task(store, "delete_everything", FakeClient({}))


def test_due_tasks_follow_intervals_and_failure_spacing(store):
    usual = [t for t in websync.TASKS if t != "lastfm"]  # off until the owner adds a key
    assert websync.due_tasks(store, "2026-11-10T00:00:00Z") == usual
    with store.tx() as db:
        for task in websync.TASKS:
            db.execute(
                "INSERT INTO sync_runs(task, started_at, status) VALUES(?, '2026-11-10T00:00:00Z', 'ok')",
                (task,),
            )
    assert websync.due_tasks(store, "2026-11-10T00:30:00Z") == []
    assert websync.due_tasks(store, "2026-11-10T01:00:00Z") == ["recent"]
    assert websync.due_tasks(store, "2026-11-11T00:00:00Z") == [
        "recent",
        "replay",
        "recommendations",
        "heavy_rotation",
        "discovery",
        "enrich",
    ]
    assert "library" in websync.due_tasks(store, "2026-11-17T00:00:01Z")
    with store.tx() as db:  # a failed attempt a few minutes ago: wait before trying again
        db.execute(
            "INSERT INTO sync_runs(task, started_at, status) VALUES('recent', '2026-11-10T01:00:00Z', 'HTTP_500')"
        )
    assert websync.due_tasks(store, "2026-11-10T01:10:00Z") == []
    assert websync.due_tasks(store, "2026-11-10T01:31:00Z") == ["recent"]


# --- discovery and enrichment ----------------------------------------------------------------


def seed_recommendations(store, playlists=6, albums=6, artists=3):
    with store.tx() as db:
        for i in range(playlists):
            db.execute(
                "INSERT INTO recommendation_items VALUES('2026-11-10','g1',1,'For you','music-recommendations',"
                "NULL,?,'playlists',?,?,NULL)",
                (i + 1, f"pl.{i}", f"Mix {i}"),
            )
        for i in range(albums):
            db.execute(
                "INSERT INTO recommendation_items VALUES('2026-11-10','g2',2,'New','music-recommendations',"
                "NULL,?,'albums',?,?,NULL)",
                (i + 1, str(500 + i), f"LP {i}"),
            )
        db.execute("INSERT INTO replay_summaries VALUES('month-2026-10','month',2026,10,'{}','x')")
        for i in range(artists):
            db.execute(
                "INSERT INTO replay_items(summary_id, kind, rank, item_id, name) "
                "VALUES('month-2026-10','artist',?,?,?)",
                (i + 1, str(900 + i), f"Artist {i}"),
            )


def playable(i, **attrs):
    one = song(i, **attrs)
    one["attributes"]["playParams"] = {"id": one["id"]}
    return one


def test_discovery_can_still_expand_recommendations_when_asked(store):
    seed_recommendations(store)
    counter = iter(range(10_000, 20_000))

    class Routes(dict):
        def __getitem__(self, path):
            assert path.startswith("/v1/catalog/jp/")
            if path.endswith("/pl.1/tracks"):
                return WebError("HTTP_404")  # a vanished playlist is skipped, not fatal
            return {
                "data": [
                    playable(next(counter)),
                    song(next(counter)),
                    {"id": "x", "type": "music-videos"},
                ]
            }

    client = FakeClient(Routes())
    out = websync.sync_discovery(store, client, playlists=4, albums=4, seeds=0, releases=0)
    assert out["sources"] == 10 and client.requests == 10
    kinds = [p.split("/")[4] for p, _ in client.calls]
    assert (kinds.count("playlists"), kinds.count("albums"), kinds.count("artists")) == (4, 4, 2)
    assert all(p.endswith("/view/top-songs") for p, _ in client.calls if "/artists/" in p)
    with store.read() as db:
        rows = db.execute(
            "SELECT source, source_name, COUNT(*) AS n FROM discovery_tracks GROUP BY 1, 2"
        ).fetchall()
        total = db.execute("SELECT COUNT(*) FROM discovery_tracks").fetchone()[0]
        cached = db.execute("SELECT COUNT(*) FROM catalog_tracks").fetchone()[0]
    assert out["discovery_tracks"] == total == sum(r["n"] for r in rows)
    assert total in (9, 10)  # only playable songs; one source may have 404ed
    assert cached == total and {r["source"] for r in rows} == {
        "recommendation_playlist",
        "recommendation_album",
        "artist_top",
    }


def seed_heard(store, months=((2026, 10, ["900", "901"]), (2026, 9, ["901", "902"]))):
    with store.tx() as db:
        for year, month, ids in months:
            summary = f"month-{year}-{month}"
            db.execute(
                "INSERT OR IGNORE INTO replay_summaries VALUES(?,'month',?,?,'{}','x')",
                (summary, year, month),
            )
            for rank, artist_id in enumerate(ids, 1):
                db.execute(
                    "INSERT INTO replay_items(summary_id, kind, rank, item_id, name) "
                    "VALUES(?,'artist',?,?,?)",
                    (summary, rank, artist_id, f"Artist {artist_id}"),
                )


def test_discovery_starts_from_the_artists_the_listener_plays(store):
    """Their best-known songs, songs by artists the catalog calls similar, and what
    they have just released — and nothing from Apple's personal recommendations."""
    seed_recommendations(store, artists=0)  # recommendations exist, and are left alone
    seed_heard(store)  # 900, 901, 902 over two months, each once
    lately = (dt.date.today() - dt.timedelta(days=5)).isoformat()
    long_ago = (dt.date.today() - dt.timedelta(days=200)).isoformat()
    with store.tx() as db:  # a song the recommendations had pointed at earlier
        db.execute(
            "INSERT INTO discovery_tracks VALUES('7001','recommendation_playlist','pl.0','Mix 0',?,?)",
            (websync.utcnow(), websync.utcnow()),
        )

    def album(album_id, name, released, **more):
        attrs = {"name": name, "releaseDate": released, **more}
        return {"data": [{"id": album_id, "type": "albums", "attributes": attrs}]}

    class Routes(dict):
        def __getitem__(self, path):
            assert path.startswith("/v1/catalog/jp/")
            tail = path.split("/v1/catalog/jp/")[1]
            if tail.endswith("/view/similar-artists"):
                return {
                    "data": [
                        {"id": "901", "type": "artists", "attributes": {"name": "Artist 901"}},
                        {"id": "77", "type": "artists", "attributes": {"name": "Near\n  One"}},
                        {"id": "../me", "type": "artists", "attributes": {"name": "Evil"}},
                        {"id": "5", "type": "stations", "attributes": {"name": "Radio"}},
                    ]
                }
            if tail.endswith("/view/latest-release"):
                return {
                    "artists/900/view/latest-release": album("al1", "Fresh EP", lately),
                    "artists/901/view/latest-release": album("al2", "Old LP", long_ago),
                    "artists/902/view/latest-release": album(
                        "al3", "Not Out Yet", lately, isPrerelease=True
                    ),
                }[tail]
            if tail == "albums/al1/tracks":
                return {"data": [playable(7001), playable(7002)]}
            if tail == "artists/77/view/top-songs":
                return {"data": [playable(7100), song(7101)]}
            assert tail.endswith("/view/top-songs") and tail.split("/")[1] in ("900", "901", "902")
            return {"data": [playable(int(tail.split("/")[1]) * 10)]}

    client = FakeClient(Routes())
    out = websync.sync_discovery(store, client)
    paths = [p for p, _ in client.calls]
    assert not any("/playlists/" in p for p in paths)
    assert [p for p in paths if "/albums/" in p] == ["/v1/catalog/jp/albums/al1/tracks"]
    assert sum(p.endswith("/view/similar-artists") for p in paths) == 3
    assert sum(p.endswith("/view/latest-release") for p in paths) == 3
    assert not any("../me" in p or "/artists/5/" in p for p in paths)
    with store.read() as db:
        rows = {
            r["catalog_id"]: (r["source"], r["source_name"])
            for r in db.execute("SELECT catalog_id, source, source_name FROM discovery_tracks")
        }
    source, why = rows["7100"]  # which of the three artists led there depends on the day
    assert source == "similar_artist" and re.fullmatch(r"和Artist 90\d相近的Near One", why)
    assert sum("/artists/77/" in p for p in paths) == 1  # a shared neighbour is asked once
    assert "7101" not in rows  # not playable here
    assert rows["7002"] == ("latest_release", "Artist 900的新作《Fresh EP》")
    assert rows["7001"][0] == "latest_release"  # seen again, so it says where it comes from now
    assert {source for source, _ in rows.values()} == {
        "artist_top",
        "similar_artist",
        "latest_release",
    }
    assert out["by_source"]["latest_release"] == 2 and out["discovery_tracks"] == len(rows)


def artist_item(artist_id, name):
    return {"id": artist_id, "type": "artists", "attributes": {"name": name}}


def test_artists_who_always_appear_together_count_once(store):
    with store.tx() as db:
        for i in range(1, 5):  # four songs by the cast of one series
            add_track(db, i, artist="Mai(CV:A), Tomoe(CV:B) & Rio(CV:C)")
        add_track(db, 5, artist="Rio(CV:C)")
        for i in range(10, 16):
            add_track(db, i, artist="Band")
        for i in (16, 17):  # two duets among many songs do not make a pair
            add_track(db, i, artist="Band & Guest")
        for i in range(18, 22):
            add_track(db, i, artist="Guest")
        add_track(db, 22, artist="Bandits")  # a longer name is somebody else
        add_track(db, 23, artist="Bandits & Guest")
    artists = [
        ("1", "Mai(CV:A)"),
        ("2", "Band"),
        ("3", "Rio(CV:C)"),
        ("4", "Guest"),
        ("5", "Tomoe(CV:B)"),
        ("6", "Not In The Library"),
    ]
    assert websync.seed_groups(store, artists) == [
        [("1", "Mai(CV:A)"), ("3", "Rio(CV:C)"), ("5", "Tomoe(CV:B)")],
        [("2", "Band")],
        [("4", "Guest")],
        [("6", "Not In The Library")],
    ]


def test_all_time_favourites_join_the_artists_to_start_from(store):
    seed_heard(store, months=((2026, 10, ["900"]),))
    with store.tx() as db:
        add_track(db, 1, artist="Old Love", plays=300)
        add_track(db, 2, artist="Old Love", plays=10)
        add_track(db, 3, artist="Duo A & Duo B", plays=200)
        add_track(db, 4, artist="Gone From The Catalog", plays=100)
        add_track(db, 5, artist="Never Played", plays=0)
    client = FakeClient(
        {
            "/v1/catalog/jp/songs/1/artists": {"data": [artist_item("11", "Old Love")]},
            "/v1/catalog/jp/songs/3/artists": {
                "data": [
                    artist_item("21", "Duo A"),
                    artist_item("22", "Duo  B\n"),
                    artist_item("../x", "Evil"),
                    {"id": "9", "type": "stations", "attributes": {"name": "Radio"}},
                ]
            },
            "/v1/catalog/jp/songs/4/artists": WebError("HTTP_404"),
        }
    )
    first = websync.seed_artists(store, client, "jp")
    # the months' favourites first; then who is behind the most played song of each credit line
    assert first == [("900", "Artist 900"), ("11", "Old Love"), ("21", "Duo A"), ("22", "Duo B")]
    assert client.requests == 3  # nothing is asked about an artist who was never played
    again = FakeClient({})
    assert websync.seed_artists(store, again, "jp") == first and again.requests == 0  # remembered


def test_only_a_few_favourites_are_looked_up_per_run(store, monkeypatch):
    monkeypatch.setattr(websync, "LOOKUPS", 1)
    with store.tx() as db:
        add_track(db, 1, artist="One", plays=50)
        add_track(db, 2, artist="Two", plays=40)

    class Routes(dict):
        def __getitem__(self, path):
            song_id = path.split("/")[5]
            return {"data": [artist_item("7" + song_id, f"Name {song_id}")]}

    client = FakeClient(Routes())
    assert websync.seed_artists(store, client, "jp") == [("71", "Name 1")]
    assert websync.seed_artists(store, client, "jp") == [("71", "Name 1"), ("72", "Name 2")]
    assert client.requests == 2


def test_a_group_takes_one_turn_and_a_second_member_is_tried(store, monkeypatch):
    today = "2026-11-10T03:00:00Z"
    monkeypatch.setattr(websync, "utcnow", lambda: today)
    seed_heard(store, months=((2026, 10, ["900", "901", "902"]),))
    with store.tx() as db:  # 900 and 901 always appear together; 902 is on its own
        for i in range(1, 4):
            add_track(db, i, artist="Artist 900 & Artist 901")
    day = int(websync.epoch(today) // 86400)
    first, second = ("900", "901") if day % 2 == 0 else ("901", "900")
    near = {
        first: [artist_item(second, f"Artist {second}")],  # only its partner: nobody new
        second: [artist_item("77", "Near")],
        "902": [artist_item("78", "Other")],
    }

    class Routes(dict):
        def __getitem__(self, path):
            if path == "/v1/catalog/jp/songs/1/artists":  # who is behind the library's favourite
                return {
                    "data": [artist_item("900", "Artist 900"), artist_item("901", "Artist 901")]
                }
            who, view = path.split("/v1/catalog/jp/artists/")[1].split("/view/")
            if view == "similar-artists":
                return {"data": near[who]}
            if view == "latest-release":
                return {"data": []}
            assert view == "top-songs"
            return {"data": [playable(int(who) * 10)]}

    client = FakeClient(Routes())
    out = websync.sync_discovery(store, client)
    paths = [p for p, _ in client.calls]
    asked = [p.split("/")[5] for p in paths if p.endswith("/view/similar-artists")]
    assert sorted(asked) == ["900", "901", "902"] and asked.index(first) < asked.index(second)
    top = {p.split("/")[5] for p in paths if p.endswith("/view/top-songs")}
    assert top == {first, "902", "77", "78"}  # the pair's own songs are asked for once
    with store.read() as db:
        why = db.execute(
            "SELECT source_name FROM discovery_tracks WHERE catalog_id='770'"
        ).fetchone()
    assert why[0] == f"和Artist {second}相近的Near"
    assert (out["artists"], out["artist_groups"]) == (3, 2)


def test_discovery_stops_when_its_request_budget_is_spent(store):
    seed_heard(store)
    client = FakeClient({}, budget=0)
    with pytest.raises(WebError) as failure:
        websync.sync_discovery(store, client)
    assert failure.value.code == "BUDGET_EXHAUSTED"


def test_discovery_rotation_changes_from_day_to_day():
    items = [(str(i), f"n{i}") for i in range(10)]
    windows = {tuple(i for i, _ in websync._rotate(items, 4, day)) for day in range(5)}
    assert len(windows) > 1 and all(len(w) == 4 for w in windows)
    assert websync._rotate(items[:3], 4, 7) == items[:3]


def test_discovery_rejects_odd_ids_without_requesting(store):
    with store.tx() as db:
        db.execute(
            "INSERT INTO recommendation_items VALUES('2026-11-10','g',1,'t','k',NULL,1,'playlists',"
            "'pl.1/../../me/library','Evil',NULL)"
        )
        db.execute("INSERT INTO replay_summaries VALUES('month-2026-10','month',2026,10,'{}','x')")
        db.execute(
            "INSERT INTO replay_items(summary_id, kind, rank, item_id, name) "
            "VALUES('month-2026-10','artist',1,'9/../../me','Evil Artist')"
        )
    client = FakeClient({})
    out = websync.sync_discovery(store, client, playlists=4)
    assert out["songs_seen"] == 0 and client.requests == 0


def test_enrich_fetches_details_only_for_library_songs_that_lack_them(store):
    with store.tx() as db:
        for i in (1, 2, 3):
            db.execute(
                "INSERT INTO library_songs(library_id, catalog_id, first_seen, last_seen) VALUES(?,?,'x','x')",
                (f"i.{i}", str(i)),
            )
        db.execute(
            "INSERT INTO library_songs(library_id, catalog_id, first_seen, last_seen) VALUES('i.9',NULL,'x','x')"
        )
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, fetched_at) VALUES('1','known','x')"
        )
    client = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [song(i) for i in p["ids"].split(",")]}}
    )
    assert websync.sync_enrich(store, client) == {"missing": 2, "resolved": 2}
    assert sorted(client.calls[0][1]["ids"].split(",")) == ["2", "3"]
    assert websync.sync_enrich(store, client) == {"missing": 0, "resolved": 0}
    assert client.requests == 1


def test_a_merge_that_drops_the_newer_copy_of_a_replayed_song_is_no_play():
    """Found in review (12-04): a song replayed so its old entry slid past the end,
    then the API merged the two and kept the OLD entry, which came back at the
    bottom. Nothing was played; it used to read as 29 plays."""
    old = [f"p{i}" for i in range(29)]
    poll0 = [*old, "x"]
    poll1 = ["x", *old]  # x replayed: one play
    poll2 = [*old, "x"]  # the newer x merged away, the old one back in view
    assert websync.read_recent(poll0, poll1, gap=3600)["plays"] == ["x"]
    assert websync.read_recent(poll1, poll2, gap=3600, before=poll0)["plays"] == []
    assert websync.read_recent(poll1, poll2, gap=3600, before=poll1)["plays"] == []
