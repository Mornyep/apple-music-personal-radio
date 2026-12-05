import time

import pytest

from applemusic_mcp import safe_server as safe
from applemusic_mcp.radio import feedback, pool
from applemusic_mcp.radio.store import Store
from tests.radio_helpers import NOW, add_track


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    return Store()


def by_id(tracks):
    return {t["catalog_id"]: t for t in tracks}


def test_skip_rate_needs_three_starts():
    assert pool.skip_rate(1, 1) == 0.0
    assert pool.skip_rate(1, 2) == pytest.approx(2 / 3)
    assert pool.skip_rate(9, 1) == pytest.approx(0.1)


def test_affinity_rewards_plays_and_marks_and_punishes_skipping():
    base = dict(plays=20, skips=0, recent_plays=0, favorited=False, loved=False)
    assert (
        pool.affinity({**base, "plays": 40})
        > pool.affinity(base)
        > pool.affinity({**base, "plays": 5})
    )
    assert pool.affinity({**base, "skips": 20}) < pool.affinity(base)
    assert pool.affinity({**base, "favorited": True}) > pool.affinity(base)
    assert pool.affinity({**base, "loved": True}) > pool.affinity(base)
    assert pool.affinity({**base, "recent_plays": 6}) > pool.affinity(base)
    assert pool.affinity({**base, "plays": 0}) == 0


def test_buckets(store):
    with store.tx() as db:
        add_track(db, 1, plays=12, last_played="2026-11-05T00:00:00Z")  # current
        add_track(db, 2, plays=12, last_played="2026-08-20T00:00:00Z")  # steady
        add_track(db, 3, plays=12, last_played="2025-12-01T00:00:00Z")  # rediscover
        add_track(
            db, 4, plays=1, last_played="2026-11-01T00:00:00Z", added="2026-10-20T00:00:00Z"
        )  # fresh
        add_track(db, 5, plays=0, last_played=None)  # other
        add_track(db, 6, plays=2, last_played="2026-11-09T00:00:00Z")  # other: too few plays
    buckets = {cid: t["bucket"] for cid, t in by_id(pool.library_tracks(store, NOW)).items()}
    assert buckets == {
        "1": "current",
        "2": "steady",
        "3": "rediscover",
        "4": "fresh",
        "5": "other",
        "6": "other",
    }


def test_copies_of_the_same_song_are_merged(store):
    with store.tx() as db:
        add_track(
            db,
            1,
            plays=11,
            skips=1,
            last_played="2024-04-21T00:00:00Z",
            cloud_status="purchased",
            pid="PA",
        )
        add_track(
            db,
            1,
            plays=4,
            skips=2,
            last_played="2026-11-01T00:00:00Z",
            favorited=1,
            pid="PB",
            added="2023-01-01T00:00:00Z",
        )
    (track,) = pool.library_tracks(store, NOW)
    assert (track["plays"], track["skips"], track["favorited"]) == (15, 3, True)
    assert (
        track["last_played"] == "2026-11-01T00:00:00Z" and track["added"] == "2023-01-01T00:00:00Z"
    )
    assert track["skip_rate"] == round(3 / 18, 2)


def test_daily_plays_takes_the_largest_source_not_the_sum(store, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")  # days are local days; pin the zone for the test
    time.tzset()
    with store.tx() as db:
        add_track(db, 1)
        rows = [
            ("mac_delta", "P1", None, "2026-11-10T03:00:00Z", 1),
            ("recent_played", None, "1", "2026-11-10T03:30:00Z", 1),  # the same play, seen twice
            ("mac_delta", "P1", None, "2026-11-10T05:00:00Z", 1),
            ("recent_played", None, "1", "2026-11-08T03:00:00Z", 1),  # another day
            ("mac_delta", "PX", None, "2026-11-10T03:00:00Z", 2),  # a track without a link
        ]
        for i, (source, pid, cid, at, count) in enumerate(rows):
            db.execute(
                "INSERT INTO play_events(source, kind, persistent_id, catalog_id, occurred_at, count, "
                "dedupe_key) VALUES(?, 'play', ?, ?, ?, ?, ?)",
                (source, pid, cid, at, count, f"k{i}"),
            )
        days = {
            (r["track_key"], r["day"]): r["n"]
            for r in db.execute("SELECT * FROM daily_plays WHERE kind='play'")
        }
    assert days[("1", "2026-11-10")] == 2 and days[("1", "2026-11-08")] == 1
    assert days[("pid:PX", "2026-11-10")] == 2
    assert by_id(pool.library_tracks(store, "2026-11-10T12:00:00Z"))["1"]["recent_plays"] == 3


def seed_library(store, n=60):
    with store.tx() as db:
        for i in range(1, n + 1):
            last = ["2026-11-05T00:00:00Z", "2026-08-20T00:00:00Z", "2025-12-01T00:00:00Z"][i % 3]
            add_track(db, i, plays=5 + i, last_played=last)
        add_track(db, 900, "Disliked One", disliked=1, last_played="2026-11-05T00:00:00Z")
        add_track(
            db, 901, "Gone", cloud_status="no longer available", last_played="2026-11-05T00:00:00Z"
        )
        add_track(db, 902, "Blocked Song", last_played="2026-11-05T00:00:00Z")
        add_track(db, 903, "By Blocked Artist", "Nope Band", last_played="2026-11-05T00:00:00Z")
        for i in range(2000, 2030):  # recommendations outside the library, plus one already owned
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, album, audio_locale, genres, fetched_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (str(i), f"New {i}", "New Artist", f"LP {i % 15}", "en", '["Rock"]', NOW),
            )
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?,?,?,?,?,?)",
                (str(i), "similar_artist", "77", "Mix", NOW, NOW),
            )
        for i in range(2100, 2115):  # 2100-2102: only Apple's personal recommendations know them
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
                (str(i), f"Other {i}", "Other Artist", NOW),
            )
            source = ("recommendation_playlist", "pl.1", "For You")
            if i >= 2103:  # 2103-2114: new releases (four, untitled) by artists the listener plays
                source = ("latest_release", f"al{i % 4}", "New LP")
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?,?,?,?,?,?)", (str(i), *source, NOW, NOW)
            )
        db.execute(
            "INSERT INTO discovery_tracks VALUES('5','artist_top','9','Band',?,?)", (NOW, NOW)
        )
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES('3000','Nope Hit','Nope Band',?)",
            (NOW,),
        )
        db.execute(
            "INSERT INTO discovery_tracks VALUES('3000','artist_top','8','Nope Band',?,?)",
            (NOW, NOW),
        )
    feedback.block(store, {"catalog_id": "902", "name": "Blocked Song", "artist": "Artist"})
    feedback.block(store, {"artist": "Nope Band"}, scope="artist")


def test_pool_leaves_out_what_must_not_be_played(store):
    seed_library(store)
    out = pool.candidate_pool(
        store, size=100, seed="2026-11-10/morning", exclude=["1", "2"], now=NOW
    )
    ids = {t["id"] for t in out["tracks"]}
    assert not ids & {"900", "901", "902", "903", "3000", "1", "2"}
    assert len(ids) == len(out["tracks"])  # no duplicates
    discovery = [t for t in out["tracks"] if t["bucket"] == "discovery"]
    assert discovery and all(not t["in_library"] for t in discovery)
    # a quarter of the places go to new releases; what only Apple's recommendations offer is left out
    assert [t["source"] for t in discovery].count("New LP") == 5
    assert {t["source"] for t in discovery} == {"Mix", "New LP"}
    assert not ids & {"2100", "2101", "2102"}
    assert "5" not in {t["id"] for t in discovery}  # already in the library
    assert all(t["in_library"] for t in out["tracks"] if t["bucket"] != "discovery")
    assert out["buckets"]["discovery"] == 20 and set(out["bucket_meaning"]) == set(pool.MIX)
    library_entry = next(t for t in out["tracks"] if t["in_library"])
    assert {
        "plays",
        "skips",
        "played_days_ago",
        "added_days_ago",
        "favorited",
        "recent_plays",
    } <= set(library_entry)


def test_pool_is_repeatable_per_seed_and_varies_between_seeds(store):
    seed_library(store)
    one = [t["id"] for t in pool.candidate_pool(store, 40, "2026-11-10/morning", now=NOW)["tracks"]]
    again = [
        t["id"] for t in pool.candidate_pool(store, 40, "2026-11-10/morning", now=NOW)["tracks"]
    ]
    other = [
        t["id"] for t in pool.candidate_pool(store, 40, "2026-11-11/morning", now=NOW)["tracks"]
    ]
    assert one == again and one != other


def test_small_library_fills_what_it_can(store):
    with store.tx() as db:
        for i in range(1, 6):
            add_track(db, i, plays=10, last_played="2026-11-05T00:00:00Z")
    out = pool.candidate_pool(store, size=50, seed="s", now=NOW)
    assert out["size"] == 5 and out["buckets"] == {"current": 5}


def outside(db, cid, album, source="similar_artist", ref="77"):
    """A song outside the library, found through ``source``."""
    db.execute(
        "INSERT INTO catalog_tracks(catalog_id, name, artist, album, fetched_at) VALUES(?,?,?,?,?)",
        (str(cid), f"Outside {cid}", "Someone", album, NOW),
    )
    db.execute(
        "INSERT INTO discovery_tracks VALUES(?,?,?,?,?,?)",
        (str(cid), source, ref, f"from {source}", NOW, NOW),
    )


def big_library(db, n=100):
    for i in range(1, n + 1):
        last = ["2026-11-05T00:00:00Z", "2026-08-20T00:00:00Z", "2025-12-01T00:00:00Z"][i % 3]
        add_track(db, i, plays=5 + i, last_played=last)


def outside_in(out):
    return [t for t in out["tracks"] if t["bucket"] == "discovery"]


def test_an_album_from_outside_the_library_gets_two_places_however_many_songs_it_has(store):
    # 2026-12-04: a fifteen-track game soundtrack took 6 or 7 of every show's 16 places
    ost = "交錯する星群れ 音楽特集Vol.4 (Original Game Soundtrack)"
    with store.tx() as db:
        big_library(db)
        for i in range(3000, 3015):
            outside(db, i, ost, "latest_release", "al9")
        for i in range(3100, 3112):  # six albums of two songs each, one spelled differently
            outside(db, i, f"Album {i % 6}" if i // 6 % 2 else f"ＡＬＢＵＭ {i % 6}")
    for seed in ("2026-12-04/commute", "2026-12-04/night", "x"):
        out = pool.candidate_pool(store, size=80, seed=seed, now=NOW)
        albums = [pool.album_key({**t, "catalog_id": t["id"]}) for t in outside_in(out)]
        assert max(albums.count(a) for a in albums) == 2
        assert sum(t["album"] == ost for t in outside_in(out)) == 2
        # 16 places, 14 songs that may take them: the two left over go to the library
        assert len(albums) == 14 and out["size"] == 80 and out["buckets"]["discovery"] == 14


def test_new_releases_take_a_quarter_of_the_outside_places_an_untitled_one_counting_as_one_album(
    store,
):
    with store.tx() as db:
        big_library(db)
        for i in range(4000, 4012):  # two new releases the catalog gave no title, six songs each
            outside(db, i, None, "latest_release", f"al{i % 2}")
        for i in range(4100, 4130):
            outside(db, i, f"Single {i}")
    out = pool.candidate_pool(store, size=80, seed="2026-12-04/lunch", now=NOW)
    with store.read() as db:
        release = {
            r[0]: r[1]
            for r in db.execute(
                "SELECT catalog_id, source_ref FROM discovery_tracks WHERE source='latest_release'"
            )
        }
    new = [release[t["id"]] for t in outside_in(out) if t["id"] in release]
    assert len(outside_in(out)) == 16 and sorted(new) == ["al0", "al0", "al1", "al1"]  # 16 // 4
    assert [t["id"] in release for t in outside_in(out)] == [True] * 4 + [False] * 12


def test_places_new_releases_leave_go_to_other_songs_from_outside(store):
    with store.tx() as db:
        big_library(db)
        outside(db, 5000, "One New Single", "latest_release", "al1")
        for i in range(5100, 5130):
            outside(db, i, f"Single {i}", "artist_top", "9")
    out = pool.candidate_pool(store, size=80, seed="s", now=NOW)
    assert len(outside_in(out)) == 16 and outside_in(out)[0]["id"] == "5000"


def test_which_album_a_song_from_outside_counts_for():
    song = {"catalog_id": "1", "source": "similar_artist", "source_ref": "77"}
    assert pool.album_key({**song, "album": "Ｔｈｅ Album!"}) == pool.album_key(
        {**song, "catalog_id": "2", "album": "the album"}
    )
    # a new release without a title is the release; anything else without one stands alone
    untitled = {**song, "source": "latest_release", "source_ref": "al1", "album": None}
    assert pool.album_key(untitled) == pool.album_key({**untitled, "catalog_id": "2"})
    assert pool.album_key(song) != pool.album_key({**song, "catalog_id": "2"})


def test_taste_profile(store):
    with store.tx() as db:
        add_track(db, 1, "A1", "Alpha", plays=60, locale="ja", genre="Anime")
        add_track(db, 2, "B1", "Beta", plays=30, locale="en", genre="Rock", favorited=1)
        add_track(db, 3, "C1", "Gamma", plays=10, skips=12, locale=None, genre="Rock")
        add_track(db, 4, "D1", "Delta", plays=0, last_played=None)
        for index, (month, artists) in enumerate(
            [
                (10, ["New Star", "Alpha"]),
                (9, ["Alpha", "Beta"]),
                (8, ["Alpha", "Beta"]),
                (7, ["Old Flame", "Alpha"]),
            ]
        ):
            sid = f"month-2026-{month}"
            db.execute(
                "INSERT INTO replay_summaries VALUES(?, 'month', 2026, ?, ?, ?)",
                (
                    sid,
                    month,
                    '{"listenTimeInMinutes": %d, "uniqueSongCount": 300}' % (2000 + index),
                    NOW,
                ),
            )
            for rank, name in enumerate(artists, 1):
                db.execute(
                    "INSERT INTO replay_items(summary_id, kind, rank, item_id, name) VALUES(?, 'artist', ?, ?, ?)",
                    (sid, rank, f"{month}-{rank}", name),
                )
    feedback.block(store, {"catalog_id": "9", "name": "X", "artist": "Y"})
    out = pool.taste(store, NOW)
    assert out["library"] == {"songs": 4, "lifetime_plays": 100, "favorited": 1, "never_played": 1}
    assert [a["name"] for a in out["top_artists"]] == ["Alpha", "Beta", "Gamma"]
    assert out["top_artists"][0]["share"] == 0.6
    assert [g["name"] for g in out["genres"]] == ["Anime", "Rock"]
    assert out["languages"]["coverage"] == 0.9 and out["languages"]["by_plays"][0]["name"] == "ja"
    assert [m["month"] for m in out["months"]] == ["2026-10", "2026-09", "2026-08", "2026-07"]
    assert out["months"][0]["minutes"] == 2000
    assert out["rising_artists"] == ["New Star"] and out["fading_artists"] == ["Old Flame"]
    assert [s["name"] for s in out["skip_prone"]] == ["C1"]
    assert len(out["feedback"]["blocked"]) == 1 and out["feedback"]["loved"] == []


def test_insights_tool_exposes_taste_and_pool(store):
    seed_library(store, n=20)
    assert safe.music_insights(action="taste")["library"]["songs"] == 24
    out = safe.music_insights(action="pool", limit=10)
    assert out["size"] == 10 and "902" not in {t["id"] for t in out["tracks"]}


def test_pool_gives_calendar_days_ago_so_nobody_does_date_arithmetic(store, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    with store.tx() as db:
        # 2026-11-08 18:33 JST, asked about on 2026-11-10 14:00 JST: the day before yesterday
        add_track(db, 1, plays=20, last_played="2026-11-08T09:33:00Z", added="2026-11-09T16:00:00Z")
        add_track(db, 2, plays=20, last_played="2026-11-09T15:30:00Z")  # already Nov 10 in Tokyo
    out = pool.candidate_pool(store, size=5, seed="s", now="2026-11-10T05:00:00Z")
    days = {t["id"]: (t["played_days_ago"], t["added_days_ago"]) for t in out["tracks"]}
    assert days["1"] == (2, 0) and days["2"][0] == 0


def test_library_song_gone_from_the_catalog_is_not_offered(store):
    with store.tx() as db:
        add_track(db, 1, plays=30, last_played="2026-11-05T00:00:00Z")
        add_track(db, 2, plays=30, last_played="2026-11-05T00:00:00Z")
        db.execute(
            "DELETE FROM catalog_tracks WHERE catalog_id='2'"
        )  # the catalog no longer lists it
    assert [t["id"] for t in pool.candidate_pool(store, 10, "s", now=NOW)["tracks"]] == ["1"]


def replay_month(db, month, artists):
    sid = f"month-2026-{month}"
    db.execute(
        "INSERT INTO replay_summaries VALUES(?, 'month', 2026, ?, '{}', ?)", (sid, month, NOW)
    )
    for rank, name in enumerate(artists, 1):
        db.execute(
            "INSERT INTO replay_items(summary_id, kind, rank, item_id, name) "
            "VALUES(?, 'artist', ?, ?, ?)",
            (sid, rank, f"{month}-{rank}", name),
        )


def test_a_series_counts_as_one_in_the_taste_profile(store):
    mai, rio, tomoe = "Mai (CV:A)", "Rio (CV:B)", "Tomoe (CV:C)"
    with store.tx() as db:
        # one series: three characters, on most songs together
        add_track(db, 1, "Opening", f"{mai}, {rio} & {tomoe}", plays=40, album="Series OST")
        add_track(db, 2, "Ending", f"{mai} & {rio}", plays=20, album="Series OST")
        add_track(db, 3, "Mai alone", mai, plays=10, album="Character Songs")
        add_track(db, 4, "A duet", f"{rio} & {tomoe}", plays=5, album="Character Songs")
        # two singers who shared a stage twice and are otherwise on their own
        add_track(db, 5, "Live 1", "Solo One & Solo Two", plays=2)
        add_track(db, 6, "Live 2", "Solo One & Solo Two", plays=2)
        for i in range(7, 12):
            add_track(db, i, artist="Solo One", plays=30)
        add_track(db, 12, artist="Solo Two", plays=50)
        add_track(db, 13, artist="Solo Two", plays=50)
        add_track(db, 14, artist="Band", plays=60)
        replay_month(db, 10, [mai, rio, "Band"])
        replay_month(db, 9, ["Band", tomoe])
        replay_month(db, 8, ["Band"])
        replay_month(db, 7, ["Band", "Solo One", "Solo Two"])
    out = pool.taste(store, NOW)
    series = f"{mai} 等 3 位"
    assert out["circles"] == [
        {
            "name": series,
            "members": [mai, rio, tomoe],  # the most played first
            "plays": 75,
            "albums": ["Series OST", "Character Songs"],
        }
    ]
    # the plain lists are as they were: one entry per credit line, one per character
    assert [(a["name"], a["plays"]) for a in out["top_artists"]][:3] == [
        ("Solo One", 150),
        ("Solo Two", 100),
        ("Band", 60),
    ]
    assert out["rising_artists"] == [mai, rio]
    as_one = out["by_circle"]
    assert [(a["name"], a["plays"]) for a in as_one["top_artists"]] == [
        ("Solo One", 150),
        ("Solo Two", 100),
        (series, 75),
        ("Band", 60),
        ("Solo One & Solo Two", 4),  # sang together twice: not a circle
    ]
    assert as_one["top_artists"][2]["members"] == [mai, rio, tomoe]
    assert as_one["months"][0]["top_artists"] == [series, "Band"]
    # the series was already there last month under another character's name
    assert as_one["rising_artists"] == [] and as_one["fading_artists"] == ["Solo One", "Solo Two"]

    from applemusic_mcp.radio import brief

    told = brief._listener(store, out)
    assert [a["name"] for a in told["top_artists"]][2] == series
    assert told["rising_artists"] == [] and told["recent_months"][0]["top_artists"][0] == series
    assert told["circles"]["list"][0]["members"] == [mai, rio, tomoe]


def test_without_circles_the_taste_profile_is_what_it_was(store):
    with store.tx() as db:
        add_track(db, 1, artist="Alpha", plays=10)
        add_track(db, 2, artist="Alpha & Beta", plays=5)
        replay_month(db, 10, ["Alpha", "Beta"])
    out = pool.taste(store, NOW)
    assert "circles" not in out and "by_circle" not in out

    from applemusic_mcp.radio import brief

    assert "circles" not in brief._listener(store, out)


# --- songs the listener has never played (2026-12-04) ------------------------------------------


def test_a_song_is_new_when_nothing_records_a_play_of_it(store):
    with store.tx() as db:
        add_track(db, 1, plays=12)  # a favourite
        add_track(db, 2, plays=0, last_played=None)  # the radio brought it in, never played
        add_track(db, 3, plays=0, last_played=None)  # never played on the Mac, but on the phone
        add_track(db, 4, plays=0, skips=3, last_played=None)  # only ever skipped
        add_track(db, 5, plays=4, cloud_status="removed")  # played, then deleted
        db.execute("UPDATE local_tracks SET removed_at=? WHERE persistent_id='P5'", (NOW,))
        # played, but not linked to the catalog: known by title and artist only
        db.execute(
            "INSERT INTO local_tracks(persistent_id, name, artist, played_count, first_seen, "
            "last_seen) VALUES('PX', 'Unlinked', 'Band', 2, ?, ?)",
            (NOW, NOW),
        )
        for cid, kind, pid in (("3", "play", None), ("4", "skip", None), (None, "play", "P9")):
            db.execute(
                "INSERT INTO play_events(source, kind, persistent_id, catalog_id, name, artist, "
                "occurred_at) VALUES('recent_played', ?, ?, ?, ?, ?, ?)",
                (kind, pid, cid, f"Song {cid}" if cid else "Heard Elsewhere", "Artist", NOW),
            )
    songs = [
        {"id": "1", "name": "Song 1", "artist": "Artist"},
        {"id": "2", "name": "Song 2", "artist": "Artist"},
        {"id": "3", "name": "Song 3", "artist": "Artist"},
        {"id": "4", "name": "Song 4", "artist": "Artist"},
        {"id": "5", "name": "Song 5", "artist": "Artist"},
        {"id": "71", "name": "Song 1", "artist": "ARTIST"},  # the favourite under another id
        {"id": "72", "name": "Unlinked", "artist": "Band"},
        {"id": "73", "name": "Heard Elsewhere", "artist": "Artist"},
        {"id": "74", "name": "Never Heard", "artist": "Artist"},
        {"id": "75", "name": None, "artist": None},
    ]
    assert pool.unheard(store, songs) == ["2", "4", "74", "75"]
    assert pool.unheard(store, []) == []


def test_an_edition_may_have_about_a_fifth_new_songs_but_two_to_four():
    share = 0.2
    assert [pool.new_limit(n, share) for n in (8, 10, 12, 13, 15, 20, 25, 40)] == [
        2, 2, 2, 3, 3, 4, 4, 4,
    ]  # fmt: skip
    assert pool.new_limit(20, 0) == 2 and pool.new_limit(10, 1) == 4
    assert pool.new_limit(15, 0.3) == 4 and pool.new_limit(25, 0.1) == 3  # 2.5 rounds up
