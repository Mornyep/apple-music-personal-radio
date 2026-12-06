"""The methods that want a lot of history: content features, boosted trees, LinUCB,
time of day, the Markov chain, co-occurrence and nearest neighbours in a vector
space. Small made-up histories; what is tested is that each does what it says."""

import math
import random

import pytest

from applemusic_mcp.radio import cli
from applemusic_mcp.radio.store import Store
from applemusic_mcp.radio.taste import History, Song, registry
from applemusic_mcp.radio.taste.history import Event, Track, _genre, _year
from applemusic_mcp.radio.taste.methods import _features, boosted

NOW = "2026-12-01T08:30:00Z"
LONG_AGO = "2026-10-01T00:00:00Z"
RNG = random.Random


def library(genres=None, played=("A",), also=()):
    """Artists A, B, C with 30 songs each, seen long ago. Half the songs of a
    played artist were played six times long ago and once last week."""
    genres = genres or {"A": "Rock", "B": "Jazz", "C": "Jazz"}
    songs, tracks, events = [], [], []
    for artist in "ABC":
        for i in range(30):
            sid = f"{artist}{i}"
            songs.append(Song(sid, f"song {sid}", artist, None, genres[artist], 2010))
            tracks.append(Track(f"P{sid}", sid, first_seen=LONG_AGO, added=LONG_AGO))
            if artist in played and i % 2 == 0:
                events.append(Event(LONG_AGO, sid, "play", 6, "recent_played"))
                events.append(Event("2026-11-25T00:00:00Z", sid, "play", 1, "recent_played"))
    return History(songs, [*events, *also], tracks)


def song(sid, artist):
    return Song(sid, f"song {sid}", artist)


# ------------------------------------------------------------------ what a song is


def test_genre_and_year_are_read_from_either_source():
    assert _genre('["ロック", "ミュージック"]') == "ロック"
    assert _genre('["Music"]') is None and _genre("Anime") == "Anime"
    assert _genre("[broken") is None and _genre(None) is None and _genre("") is None
    assert _year("2006-02-15") == 2006 and _year(2016) == 2016
    assert _year(0) is None and _year(None) is None and _year("soon") is None


def test_a_candidate_gets_genre_and_year_from_the_history():
    facts = library().as_of(NOW).facts(song("A1", "A"))  # the candidate itself names neither
    assert facts.genre == "Rock" and facts.year == 2010
    unknown = library().as_of(NOW).facts(Song("X", "new", "Z"))
    assert unknown.genre is None and unknown.year is None


def test_the_wide_description_knows_the_genre():
    snapshot = library().as_of(NOW)
    describe = _features.Describer(snapshot, 5, 2.0, wide=True)
    rock = describe.row(snapshot.facts(Song("X", "new", "Z", None, "Rock", 2011)))
    jazz = describe.row(snapshot.facts(Song("Y", "new", "Z", None, "Jazz", 2011)))
    none = describe.row(snapshot.facts(Song("W", "new", "Z")))
    at = _features.WIDE.index
    assert len(rock) == len(_features.WIDE)
    assert rock[at("genre_liked_share")] > jazz[at("genre_liked_share")]
    assert (
        none[at("no_genre")] == 1.0 and none[at("no_year")] == 1.0 and rock[at("no_genre")] == 0.0
    )
    assert rock[at("artist_songs")] == 0.0  # an artist never seen: only the genre speaks


@pytest.mark.parametrize("name", ["logistic_content", "boosted_trees", "linucb"])
def test_the_fitted_methods_rank_by_what_was_played(name):
    snapshot = library().as_of(NOW)
    method = registry.get(name)
    songs = [song("A0", "A"), song("A1", "A"), song("B1", "B")]
    scores = method(snapshot, songs, RNG(0))
    assert all(math.isfinite(s) for s in scores)
    assert scores[0] > scores[2]  # played before > an artist never played
    assert scores == method(snapshot, songs, RNG(0))
    new_rock, new_jazz = (
        Song("X", "n", "Z", None, "Rock", 2010),
        Song("Y", "n", "Z", None, "Jazz", 2010),
    )
    by_genre = method(snapshot, [new_rock, new_jazz], RNG(0))
    assert by_genre[0] >= by_genre[1]  # unknown artists: the played genre is not ranked lower


@pytest.mark.parametrize("name", ["logistic_content", "boosted_trees", "linucb"])
def test_the_fitted_methods_fall_back_when_nothing_was_played(name):
    snapshot = library(played=()).as_of(NOW)
    songs = [song("A0", "A"), song("B1", "B")]
    assert registry.get(name)(snapshot, songs, RNG(0)) == registry.get("artist_beta")(
        snapshot, songs, RNG(0)
    )


def test_trees_find_what_a_sum_cannot():
    rng = RNG(1)
    rows = [[rng.random(), rng.random()] for _ in range(600)]
    labels = [1.0 if (r[0] > 0.5) != (r[1] > 0.5) else 0.0 for r in rows]  # one or the other
    model = boosted.fit(rows, labels, trees=60, depth=2, rate=0.3)
    assert boosted.predict(model, [0.9, 0.1]) > 0.8 and boosted.predict(model, [0.1, 0.9]) > 0.8
    assert boosted.predict(model, [0.9, 0.9]) < 0.2 and boosted.predict(model, [0.1, 0.1]) < 0.2


def test_trees_with_nothing_to_split_stay_at_the_base_rate():
    model = boosted.fit([[1.0]] * 20, [1.0] * 5 + [0.0] * 15)
    assert model["trees"] == [] and boosted.predict(model, [1.0]) == pytest.approx(0.25)


def test_linucb_adds_a_bonus_for_being_unsure():
    snapshot = library().as_of(NOW)
    usual, odd = song("A1", "A"), Song("X", "n", "Z", None, "Polka", 1950)
    plain = registry.get("linucb", alpha=0)(snapshot, [usual, odd], RNG(0))
    bold = registry.get("linucb", alpha=2)(snapshot, [usual, odd], RNG(0))
    bonus = [b - p for b, p in zip(bold, plain)]
    assert bonus[0] > 0 and bonus[1] > bonus[0]  # the song unlike anything seen gets more


@pytest.mark.parametrize(
    "name, options",
    [
        ("boosted_trees", {"trees": 0}),
        ("linucb", {"alpha": -1}),
        ("time_of_day", {"hours": 13}),
        ("markov", {"gap_minutes": 0}),
        ("cooccurrence_cf", {"recent_days": 0}),
        ("embedding_knn", {"k": 0}),
        ("embedding_knn", {"vectors": [1, 2]}),
    ],
)
def test_bad_options_are_refused(name, options):
    with pytest.raises(ValueError):
        registry.get(name, **options)(library().as_of(NOW), [song("A0", "A")], RNG(0))


# ------------------------------------------------------------------ context and sequence


def plays(*rows):
    """A history from ``(time, song id, artist)`` plays."""
    songs = {sid: Song(sid, f"song {sid}", artist) for _, sid, artist in rows}
    return History(
        songs.values(), [Event(at, sid, "play", 1, "recent_played") for at, sid, _ in rows]
    )


def test_time_of_day_prefers_the_artist_of_this_hour():
    rows = []
    for day in range(10, 20):
        rows += [
            (f"2026-11-{day}T08:00:00Z", "m1", "Morning"),
            (f"2026-11-{day}T20:00:00Z", "e1", "Evening"),
        ]
    snapshot = plays(*rows).as_of(NOW)  # 08:30
    morning, evening, unknown = registry.get("time_of_day")(
        snapshot, [song("m2", "Morning"), song("e2", "Evening"), song("x", "Nobody")], RNG(0)
    )
    assert morning > unknown > evening and unknown == pytest.approx(0.5)


def test_time_of_day_goes_round_the_clock():
    rows = [(f"2026-11-{day}T23:30:00Z", "n1", "Night") for day in range(10, 20)]
    rows += [(f"2026-11-{day}T12:00:00Z", "d1", "Noon") for day in range(10, 20)]
    snapshot = plays(*rows).as_of("2026-12-01T01:00:00Z")
    night, noon = registry.get("time_of_day")(
        snapshot, [song("n2", "Night"), song("d2", "Noon")], RNG(0)
    )
    assert night > noon


def test_markov_scores_what_followed_the_last_artist():
    rows = []
    for day in range(10, 20):
        rows += [(f"2026-11-{day}T10:00:00Z", "a1", "A"), (f"2026-11-{day}T10:05:00Z", "b1", "B")]
        rows += [(f"2026-11-{day}T15:00:00Z", "c1", "C")]  # on its own: follows nothing
    rows.append(("2026-12-01T08:00:00Z", "a1", "A"))  # played last, half an hour before NOW
    snapshot = plays(*rows).as_of(NOW)
    after_a, alone, never = registry.get("markov")(
        snapshot, [song("b2", "B"), song("c2", "C"), song("x", "Nobody")], RNG(0)
    )
    assert after_a > alone > never == 0.0


def test_markov_without_a_recent_play_is_the_share_of_plays():
    rows = [("2026-11-10T10:00:00Z", "a1", "A"), ("2026-11-10T10:05:00Z", "b1", "B")]
    rows += [(f"2026-11-11T1{i}:00:00Z", "a1", "A") for i in range(4)]
    snapshot = plays(*rows).as_of(NOW)  # the last play was weeks ago
    a, b = registry.get("markov")(snapshot, [song("a2", "A"), song("b2", "B")], RNG(0))
    assert a == pytest.approx(5 / 6) and b == pytest.approx(1 / 6)


# ------------------------------------------------------------------ what a song is close to


def test_cooccurrence_scores_artists_of_the_same_days():
    rows = []
    for day in range(20, 26):  # A and B share their days; C has others; all recent
        rows += [(f"2026-11-{day}T10:00:00Z", "a1", "A"), (f"2026-11-{day}T11:00:00Z", "b1", "B")]
    rows += [(f"2026-11-{day}T10:00:00Z", "c1", "C") for day in range(26, 30)]
    snapshot = plays(*rows).as_of(NOW)
    b, c, never = registry.get("cooccurrence_cf")(
        snapshot, [song("b2", "B"), song("c2", "C"), song("x", "Nobody")], RNG(0)
    )
    assert b > c == 0.0 and never == 0.0


def test_embedding_knn_scores_by_the_nearest_liked_songs():
    songs = [Song(s, f"song {s}", "A") for s in ("fav1", "fav2", "meh")]
    events = [Event(LONG_AGO, s, "play", 9, "recent_played") for s in ("fav1", "fav2")]
    snapshot = History(songs, events).as_of(NOW)
    vectors = {"fav1": [1, 0], "fav2": [0.9, 0.1], "near": [1, 0.1], "far": [0, 1], "bad": "x"}
    method = registry.get("embedding_knn", vectors=vectors)
    near, far, none, bad = method(
        snapshot,
        [song("near", "Z"), song("far", "Z"), song("nothing", "Z"), song("bad", "Z")],
        RNG(0),
    )
    assert near > 0.9 > 0.2 > far > 0 and none == 0.0 and bad == 0.0
    own = method(snapshot, [song("fav1", "A")], RNG(0))[0]
    assert own == pytest.approx(0.9 / math.hypot(0.9, 0.1))  # itself left out: only fav2 counts


def test_embedding_knn_without_vectors_says_nothing():
    snapshot = library().as_of(NOW)
    assert registry.get("embedding_knn")(snapshot, [song("A0", "A"), song("B0", "B")], RNG(0)) == [
        0,
        0,
    ]


def test_the_vectors_file_must_be_a_json_object(tmp_path, capsys):
    path = Store(tmp_path / "radio.sqlite3").path
    for text in ("[1, 2]", "not json"):
        bad = tmp_path / "vectors.json"
        bad.write_text(text, encoding="utf-8")
        assert cli.main(["taste", "eval", "--db", str(path), "--vectors", str(bad)]) == 2
        assert "VECTORS_UNREADABLE" in capsys.readouterr().out
    good = tmp_path / "good.json"
    good.write_text('{"1": [0.5, 0.5]}', encoding="utf-8")
    assert (
        cli.main(["taste", "eval", "--db", str(path), "--vectors", str(good), "--resamples", "5"])
        == 0
    )
    assert cli.main(["taste", "eval", "--db", str(path), "--vectors", str(tmp_path / "none")]) == 2
