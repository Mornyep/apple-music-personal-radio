"""Taste models: the history cut in time, the registry and the built-in methods."""

import random

import pytest

from applemusic_mcp.radio import pool
from applemusic_mcp.radio.store import Store, set_meta
from applemusic_mcp.radio.taste import History, Song, registry
from applemusic_mcp.radio.taste.history import Event, Love, StarChange, Track
from tests.radio_helpers import NOW, add_track

T = "2026-11-20T12:00:00Z"
BEFORE, AFTER = "2026-11-20T11:00:00Z", "2026-11-20T13:00:00Z"


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "radio.sqlite3")
    with store.tx() as db:
        set_meta(db, "local_baseline_at", NOW)
    return store


def play(db, cid, at, *, pid=None, source="mac_delta", count=1, kind="play", name=None,
         artist=None):  # fmt: skip
    db.execute(
        "INSERT INTO play_events(source, kind, persistent_id, catalog_id, name, artist, "
        "occurred_at, count) VALUES(?,?,?,?,?,?,?,?)",
        (source, kind, pid, cid, name, artist, at, count),
    )


# ------------------------------------------------------------------ the cut


def test_nothing_from_the_cut_on_is_visible(store):
    with store.tx() as db:
        add_track(db, 1, plays=10, favorited=1)  # 10 now, 3 of them after the cut
        for _ in range(3):
            play(db, None, AFTER, pid="P1")
        play(db, None, BEFORE, pid="P1")
        db.execute(  # the star came after the cut
            "INSERT INTO flag_events(persistent_id, field, old_value, new_value, observed_at) "
            "VALUES('P1', 'favorited', '0', '1', ?)",
            (AFTER,),
        )
    history = History.load(store)
    before = history.as_of(T).facts(Song("1"))
    assert before.plays == 7 and not before.loved and before.last_played == BEFORE
    assert all(e.at < T for e in history.as_of(T).events())
    later = history.as_of("2026-12-01T00:00:00Z").facts(Song("1"))
    assert later.plays == 10 and later.loved and later.last_played == AFTER


def test_a_counter_first_seen_after_the_cut_is_not_used(store):
    with store.tx() as db:
        add_track(db, 1, plays=50)  # first seen at NOW
    history = History.load(store)
    assert history.as_of("2026-11-01T00:00:00Z").facts(Song("1")).plays == 0
    assert history.as_of(T).facts(Song("1")).plays == 50


def test_plays_reported_by_two_sources_count_once_per_day(store):
    with store.tx() as db:
        play(db, "900", "2026-11-15T01:00:00Z", source="recent_played", name="Outside", artist="X")
        play(db, "900", "2026-11-15T02:00:00Z", source="privacy_export", name="Outside", artist="X")
        play(db, "900", "2026-11-16T02:00:00Z", source="privacy_export", name="Outside", artist="X")
    facts = History.load(store).as_of(T).facts(Song("900"))
    assert facts.plays == 2 and not facts.in_library


def test_a_love_counts_while_it_stands():
    history = History(
        songs=[Song("1", "A", "X")],
        loves=[Love("2026-11-10T00:00:00Z", "1", "t:a|x", revoked="2026-11-25T00:00:00Z")],
    )
    assert not history.as_of("2026-11-09T00:00:00Z").facts(Song("1")).loved
    assert history.as_of(T).facts(Song("1")).loved
    assert not history.as_of("2026-11-26T00:00:00Z").facts(Song("1")).loved


def test_star_changes_roll_back_to_the_cut():
    history = History(
        tracks=[Track("P1", "1", favorited=False, first_seen="2026-11-01T00:00:00Z")],
        stars=[
            StarChange("2026-11-10T00:00:00Z", "P1", False, True),
            StarChange("2026-11-25T00:00:00Z", "P1", True, False),
        ],
    )
    assert not history.as_of("2026-11-05T00:00:00Z").facts(Song("1")).loved
    assert history.as_of(T).facts(Song("1")).loved
    assert not history.as_of("2026-11-30T00:00:00Z").facts(Song("1")).loved


def test_one_song_under_two_ids_is_one_song():
    history = History(
        songs=[Song("1", "Same", "X"), Song("2", "Same", "X")],
        events=[Event("2026-11-10T00:00:00Z", "2", "play", source="recent_played")],
    )
    snap = history.as_of(T)
    assert snap.facts(Song("1", "Same", "X")).plays == 1
    assert len([f for f in snap.songs() if f.name == "Same"]) == 1


def test_never_played_is_what_pool_unheard_says_cut_at_the_moment(store):
    with store.tx() as db:
        add_track(db, 1, plays=4)  # played
        add_track(db, 2, plays=0)  # in the library, never played
        add_track(db, 3, name="Twin", plays=2)  # played under another id ...
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
            ("30", "Twin", "Artist", NOW),
        )
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
            ("40", "Heard Outside", "Other", NOW),
        )
        play(db, "40", BEFORE, source="recent_played", name="Heard Outside", artist="Other")
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
            ("50", "Never", "Other", NOW),
        )
        play(db, "50", "2026-11-20T12:00:01Z", kind="skip", source="recent_played")  # a skip
    songs = [
        {"id": "1", "name": "Song 1", "artist": "Artist"},
        {"id": "2", "name": "Song 2", "artist": "Artist"},
        {"id": "30", "name": "Twin", "artist": "Artist"},
        {"id": "40", "name": "Heard Outside", "artist": "Other"},
        {"id": "50", "name": "Never", "artist": "Other"},
    ]
    snap = History.load(store).as_of("2030-01-01T00:00:00Z")
    mine = [s["id"] for s in songs if not snap.facts(Song(s["id"], s["name"], s["artist"])).heard]
    assert mine == pool.unheard(store, songs) == ["2", "50"]
    # ... and before the play of 40, it was still new
    early = History.load(store).as_of("2026-11-20T10:00:00Z")
    assert not early.facts(Song("40", "Heard Outside", "Other")).heard


def test_known_songs_are_those_in_the_library_or_played_before_the_cut():
    history = History(
        songs=[Song("1", "A", "X"), Song("2", "B", "X"), Song("3", "C", "Y")],
        tracks=[Track("P1", "1", plays=3, first_seen="2026-11-01T00:00:00Z")],
        events=[
            Event("2026-11-10T00:00:00Z", "2", "play", source="recent_played"),
            Event("2026-11-30T00:00:00Z", "3", "play", source="recent_played"),
        ],
    )
    assert sorted(f.id for f in history.as_of(T).songs()) == ["1", "2"]


# ------------------------------------------------------------------ registry


@pytest.fixture
def scratch_method():
    added = []

    def add(name, fn):
        registry.register(name, fn)
        added.append(name)
        return fn

    yield add
    for name in added:
        registry._METHODS.pop(name, None)


def test_built_in_methods_are_registered_with_a_summary():
    names = registry.names()
    assert {"play_count", "artist_love_ratio", "artist_beta", "artist_beta_thompson"} <= set(names)
    assert all(m["summary"] for m in registry.describe())


def test_names_are_checked_and_taken_once(scratch_method):
    def method(snapshot, candidates, rng):
        """A test method."""
        return [0.0 for _ in candidates]

    scratch_method("test_only_method", method)
    assert registry.get("test_only_method") is method
    with pytest.raises(ValueError):
        registry.register("test_only_method", lambda s, c, r: [])
    for bad in ("Bad", "1abc", "has-dash", "x" * 41, ""):
        with pytest.raises(ValueError):
            registry.register(bad, method)
    with pytest.raises(registry.UnknownMethod):
        registry.get("no_such_method")


# ------------------------------------------------------------------ the methods


def library_history():
    """Artist X: 3 songs, 2 liked (one starred, one played 9 times). Artist Y: 2 songs, none liked."""
    first = "2026-11-01T00:00:00Z"
    return History(
        songs=[Song(str(i), f"S{i}", a) for i, a in
               [(1, "X"), (2, "X"), (3, "X"), (4, "Y"), (5, "Y")]],  # fmt: skip
        tracks=[
            Track("P1", "1", plays=1, favorited=True, first_seen=first),
            Track("P2", "2", plays=9, first_seen=first),
            Track("P3", "3", plays=1, first_seen=first),
            Track("P4", "4", plays=2, first_seen=first),
            Track("P5", "5", plays=0, first_seen=first),
        ],
    )


def test_play_count_is_plays_before_the_cut():
    snap = library_history().as_of(T)
    got = registry.get("play_count")(snap, [Song("2"), Song("4"), Song("99")], random.Random(1))
    assert got == [9.0, 2.0, 0.0]


def test_artist_love_ratio_leaves_the_song_itself_out():
    snap = library_history().as_of(T)
    got = registry.get("artist_love_ratio")(
        snap, [Song("1", "S1", "X"), Song("new", "Fresh", "X"), Song("z", "Q", "Nobody")],
        random.Random(1),
    )  # fmt: skip
    assert got == [0.5, 2 / 3, 0.0]  # S1 itself: of S2, S3 one is liked


def test_artist_beta_mean_with_a_fixed_prior_and_with_the_empirical_one():
    snap = library_history().as_of(T)
    method = registry.get("artist_beta", alpha=1, beta=1)
    got = method(snap, [Song("new", "Fresh", "X"), Song("n2", "Fresh", "Y")], random.Random(1))
    assert got == [pytest.approx(3 / 5), pytest.approx(1 / 4)]
    empirical = registry.get("artist_beta")(snap, [Song("n3", "F", "Nobody")], random.Random(1))
    assert empirical == [pytest.approx(2 / 5)]  # 2 of 5 songs liked, prior mean, no evidence


def test_artist_beta_thompson_is_a_seeded_draw():
    snap = library_history().as_of(T)
    songs = [Song("new", "Fresh", "X"), Song("n2", "Fresh", "Y")]
    a = registry.get("artist_beta_thompson")(snap, songs, random.Random("s"))
    b = registry.get("artist_beta", mode="thompson")(snap, songs, random.Random("s"))
    assert a == b and all(0 < v < 1 for v in a)
    assert a != registry.get("artist_beta_thompson")(snap, songs, random.Random("other"))
    with pytest.raises(ValueError):
        registry.get("artist_beta", mode="greedy")(snap, songs, random.Random(1))
    with pytest.raises(ValueError):
        registry.get("artist_beta", alpha=0, beta=1)(snap, songs, random.Random(1))


def test_methods_do_not_change_what_they_are_given():
    snap = library_history().as_of(T)
    songs = [Song("1", "S1", "X"), Song("4", "S4", "Y")]
    before = list(songs)
    for name in ("play_count", "artist_love_ratio", "artist_beta", "artist_beta_thompson"):
        registry.get(name)(snap, songs, random.Random(1))
    assert songs == before
