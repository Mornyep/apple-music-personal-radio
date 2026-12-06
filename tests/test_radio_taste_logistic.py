"""The fitted taste method (``logistic``) and the earlier cut it learns from."""

import math
import random

import pytest

from applemusic_mcp.radio.taste import History, Song, registry
from applemusic_mcp.radio.taste.history import Event, Track
from applemusic_mcp.radio.taste.methods import logistic

NOW = "2026-12-01T00:00:00Z"
LONG_AGO = "2026-10-01T00:00:00Z"
IN_WINDOW = "2026-11-25T00:00:00Z"  # inside the two weeks before NOW


def history(played_artists=("A",), songs_per_artist=30, also=()):
    """Artists with ``songs_per_artist`` songs each, all seen long ago. Half the
    songs of a played artist are played inside the window; no other song is."""
    songs, tracks, events = [], [], []
    for artist in ("A", "B", "C"):
        for i in range(songs_per_artist):
            sid = f"{artist}{i}"
            songs.append(Song(sid, f"song {sid}", artist))
            tracks.append(Track(f"P{sid}", sid, plays=0, first_seen=LONG_AGO, added=LONG_AGO))
            if artist in played_artists and i % 2 == 0:
                events.append(Event(LONG_AGO, sid, "play", 6, "recent_played"))
                events.append(Event(IN_WINDOW, sid, "play", 1, "recent_played"))
    return History(songs, [*events, *also], tracks)


def test_a_snapshot_can_only_be_cut_earlier():
    snapshot = history().as_of(NOW)
    assert snapshot.earlier(LONG_AGO).as_of == LONG_AGO
    assert snapshot.earlier(NOW).as_of == NOW
    with pytest.raises(ValueError):
        snapshot.earlier("2026-12-02T00:00:00Z")
    with pytest.raises(ValueError):
        snapshot.earlier(None)


def test_the_fit_finds_a_plain_pattern():
    rng = random.Random(1)
    rows = [[rng.random(), rng.random()] for _ in range(400)]
    labels = [1.0 if r[0] > 0.5 else 0.0 for r in rows]
    model = logistic.fit(rows, labels, l2=0.1)
    assert model["weights"][0] > 5 * abs(model["weights"][1])
    assert logistic.predict(model, [0.9, 0.5]) > 0.9 > 0.1 > logistic.predict(model, [0.1, 0.5])


def test_a_feature_that_never_varies_gets_no_weight():
    rows = [[1.0, float(i % 2)] for i in range(40)]
    model = logistic.fit(rows, [r[1] for r in rows])
    assert model["weights"][0] == 0.0 and math.isfinite(model["bias"])
    assert math.isfinite(logistic.predict(model, [7.0, 1.0]))


def test_it_learns_from_the_window_and_ranks_by_it():
    snapshot = history().as_of(NOW)
    rows, labels = logistic.training_set(snapshot, random.Random(0), 14, 10, 5, 2.0)
    assert sum(labels) == 15 and len(labels) == 90 and len(rows[0]) == len(logistic.FEATURES)
    method = registry.get("logistic")
    liked, fresh, other = (
        Song("A0", "song A0", "A"),
        Song("A1", "song A1", "A"),
        Song("B1", "song B1", "B"),
    )
    scores = method(snapshot, [liked, fresh, other], random.Random(0))
    assert all(0 <= s <= 1 for s in scores)
    assert scores[0] > scores[1] > scores[2]  # played before > same artist > an artist never played


def test_a_song_the_history_never_saw_is_scored_by_its_artist():
    snapshot = history().as_of(NOW)
    method = registry.get("logistic")
    scores = method(
        snapshot, [Song("X", "new one", "A"), Song("Y", "new one", "C")], random.Random(0)
    )
    assert scores[0] > scores[1]


def test_the_same_call_gives_the_same_scores():
    snapshot = history().as_of(NOW)
    songs = [Song(f"{a}{i}", f"song {a}{i}", a) for a in "ABC" for i in range(5)]
    method = registry.get("logistic", negatives_per_positive=2)
    assert method(snapshot, songs, random.Random(3)) == method(snapshot, songs, random.Random(3))


def test_with_too_little_played_it_falls_back_to_the_artist_method():
    snapshot = history(played_artists=()).as_of(NOW)
    songs = [Song("A0", "song A0", "A"), Song("B1", "song B1", "B")]
    fitted = registry.get("logistic")(snapshot, songs, random.Random(0))
    assert fitted == registry.get("artist_beta")(snapshot, songs, random.Random(0))


def test_nothing_after_the_cut_reaches_the_fit():
    later = Event("2026-12-05T00:00:00Z", "B1", "play", 50, "recent_played")
    songs = [Song("A0", "song A0", "A"), Song("B1", "song B1", "B")]
    method = registry.get("logistic")
    plain = method(history().as_of(NOW), songs, random.Random(0))
    assert method(history(also=[later]).as_of(NOW), songs, random.Random(0)) == plain


def test_bad_options_are_refused():
    with pytest.raises(ValueError):
        registry.get("logistic", horizon_days=0)(history().as_of(NOW), [], random.Random(0))
