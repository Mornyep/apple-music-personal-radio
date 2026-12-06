"""Songs from outside the library: the route they came by, whether they were heard
and whether they were kept; and the optional Last.fm route."""

import datetime as dt
import json
import random

import pytest

from applemusic_mcp.radio import cli, discovery, dj_server, editions, lastfm, pool, websync
from applemusic_mcp.radio.store import Store, set_meta
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import NOW, FakeClient, add_track, catalog_song, set_storefront

BASE = dt.datetime(2026, 11, 12, 6, 0)
KEY = "0123456789abcdef0123456789abcdef"


def stamp(hours: float) -> str:
    return (BASE + dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path))
    monkeypatch.delenv(lastfm.KEY_ENV, raising=False)
    store = Store(tmp_path / "radio.sqlite3")
    with store.tx() as db:
        set_meta(db, "local_baseline_at", NOW)
    return store


def outside(store, cid, name=None, artist="Stranger"):
    """A song the catalog knows and the library does not."""
    with store.tx() as db:
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, album, duration_ms, "
            "audio_locale, genres, fetched_at) VALUES(?,?,?,?,?,?,?,?)",
            (str(cid), name or f"Outside {cid}", artist, "Album", 180000, "ja", "[]", NOW),
        )


def played(store, cid, at, library=True):
    with store.tx() as db:
        if library:
            db.execute(
                "INSERT INTO play_events(source, kind, persistent_id, occurred_at, count) "
                "VALUES('mac_delta', 'play', ?, ?, 1)",
                (f"P{cid}", at),
            )
        else:
            db.execute(
                "INSERT INTO play_events(source, kind, catalog_id, name, artist, occurred_at, "
                "count) VALUES('recent_played', 'play', ?, ?, 'Stranger', ?, 1)",
                (str(cid), f"Outside {cid}", at),
            )


def aired(store, theme, day, ids, at, picked=None):
    info = {"offered": {"pool": "", "picked": picked, "source": "sent"}} if picked else None
    edition_id = editions.record(
        store, theme=theme, day=day, origin="dj", status="ready", title="t", description="…",
        track_ids=[str(i) for i in ids], run_info=info,
    )  # fmt: skip
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET status='published', published_at=? WHERE id=?", (at, edition_id)
        )
    return edition_id


def season(store):
    """One edition: library songs 101-104 with two songs from outside among them.
    501 (a similar artist's) is heard and played twice more afterwards; 502 (found
    through Last.fm) is passed over and never played."""
    with store.tx() as db:
        for cid in (101, 102, 103, 104):
            add_track(db, cid, plays=1 if cid != 103 else 0)
        add_track(db, 999)  # what the next edition plays
    outside(store, 501)
    outside(store, 502)
    first = aired(store, "commute", "2026-11-12", [101, 501, 102, 502, 104, 103], stamp(0),
                  "c ds c dl c c")  # fmt: skip
    aired(store, "commute", "2026-11-13", [999], stamp(24))
    for cid, hour in ((101, 1), (102, 2), (104, 3)):
        played(store, cid, stamp(hour))
    played(store, 501, stamp(1.5), library=False)
    played(store, 501, stamp(30), library=False)
    played(store, 501, stamp(40), library=False)
    return first


# ------------------------------------------------------------------ routes and outcomes


def test_an_edition_remembers_the_route_of_each_song():
    edition = {"track_ids": [1, 2, 3, 4], "run_info": {"offered": {"picked": "c ds search dl"}}}
    assert discovery.routes_of(edition) == {
        "2": "similar_artist", "3": "dj_search", "4": "lastfm_similar",
    }  # fmt: skip
    assert (
        discovery.routes_of({"track_ids": [1, 2], "run_info": {"offered": {"picked": "c"}}}) == {}
    )
    assert discovery.routes_of({"track_ids": [1], "run_info": None}) == {}
    assert discovery.ROUTE_OF_CODE[dj_server.SOURCE_CODES["lastfm_similar"]] == "lastfm_similar"


def test_heard_and_kept_are_counted_by_route(store):
    first = season(store)
    rows = {r["song"]: r for r in discovery.outcomes(store, now=stamp(24 + 31 * 24))}
    assert set(rows) == {"501", "502"}  # library songs are not discovery
    assert rows["501"] == {"edition": first, "song": "501", "route": "similar_artist",
                           "heard": 1, "kept": True, "settled": True}  # fmt: skip
    assert rows["502"]["route"] == "lastfm_similar"
    assert rows["502"]["heard"] == 0 and rows["502"]["kept"] is False
    report = discovery.summary(store, now=stamp(24 + 31 * 24))
    assert report["routes"]["similar_artist"]["kept"] == 1
    assert report["routes"]["lastfm_similar"]["kept"] == 0
    assert report["all"] == {
        "aired": 2, "answered": 2, "heard": 1, "heard_share": None, "settled": 2, "kept": 1,
        "kept_share": None, "kept_so_far": 1, "still_watched": 0,
    }  # fmt: skip


def test_kept_is_not_final_until_the_days_have_passed(store):
    season(store)
    early = {r["song"]: r for r in discovery.outcomes(store, now=stamp(35))}
    assert early["501"]["kept"] is False and not early["501"]["settled"]  # one replay so far
    soon = discovery.summary(store, now=stamp(48))
    assert soon["all"]["settled"] == 0 and soon["all"]["kept"] == 0
    assert soon["all"]["kept_so_far"] == 1 and soon["all"]["still_watched"] == 2


def test_an_edition_still_on_air_has_no_answer_yet_and_a_song_counts_once(store):
    season(store)
    outside(store, 503)
    aired(store, "night", "2026-11-14", [503, 501], stamp(50), "search ds")
    rows = discovery.outcomes(store, now=stamp(60))
    assert [r["song"] for r in rows] == ["501", "502", "503"]  # 501 only at its first airing
    assert rows[2]["route"] == "dj_search" and rows[2]["kept"] is None


def test_without_a_record_the_route_is_what_the_candidate_table_says_or_unknown(store):
    outside(store, 601)
    outside(store, 602)
    with store.tx() as db:
        db.execute(
            "INSERT INTO discovery_tracks VALUES('601', 'artist_top', 'x', 'n', ?, ?)", (NOW, NOW)
        )
    aired(store, "commute", "2026-11-12", [601, 602], stamp(0))
    assert [r["route"] for r in discovery.outcomes(store, now=stamp(5))] == [
        "artist_top",
        "unknown",
    ]


def test_the_report_names_nothing_and_the_command_only_reads(store, tmp_path, capsys):
    season(store)
    path = store.path
    del store
    out = tmp_path / "report.json"
    assert cli.main(["discovery", "report", "--db", str(path), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert json.loads(text) == json.loads(capsys.readouterr().out)
    assert "Outside" not in text and "Stranger" not in text and "501" not in text
    assert cli.main(["discovery", "report", "--db", str(tmp_path / "nope.sqlite3")]) == 1


# ------------------------------------------------------------------ Last.fm


def similar_body(*tracks):
    return {"similartracks": {"track": [
        {"name": n, "artist": {"name": a}, "match": str(m)} for n, a, m in tracks
    ]}}  # fmt: skip


def test_the_key_comes_from_the_file_or_the_environment(store, tmp_path, monkeypatch):
    assert lastfm.api_key() is None
    (tmp_path / lastfm.KEY_FILE).write_text(KEY + "\n", encoding="utf-8")
    assert lastfm.api_key() == KEY
    monkeypatch.setenv(lastfm.KEY_ENV, "f" * 32)
    assert lastfm.api_key() == "f" * 32
    monkeypatch.setenv(lastfm.KEY_ENV, "not a key!")
    assert lastfm.api_key() is None


def test_similar_reads_what_last_fm_answers_and_survives_anything_else():
    seen = {}

    def fetch(params):
        seen.update(params)
        return similar_body(("One", "A", 0.9), ("", "B", 0.5), ("Two", "C", "x"))

    assert lastfm.similar(KEY, "Seed", "Who", fetch) == [
        {"name": "One", "artist": "A", "match": 0.9}, {"name": "Two", "artist": "C", "match": 0.0},
    ]  # fmt: skip
    assert seen["track"] == "Seed" and seen["artist"] == "Who" and seen["api_key"] == KEY
    assert set(seen) == {"method", "track", "artist", "autocorrect", "limit", "api_key", "format"}
    assert lastfm.similar(KEY, "s", "a", lambda p: {"error": 6}) == []
    assert lastfm.similar(KEY, "s", "a", lambda p: [1]) == []

    def down(params):
        raise OSError("no network")

    assert lastfm.similar(KEY, "s", "a", down) == []


def test_without_a_key_nothing_is_asked_of_anybody(store):
    client = FakeClient()
    assert lastfm.sync(store, client, fetch=lambda p: pytest.fail("asked Last.fm")) == {
        "enabled": False
    }
    assert client.requests == 0
    ran = websync.run_task(store, "lastfm", client)
    assert ran["status"] == "ok" and ran["enabled"] is False and client.requests == 0


def lit(store, tmp_path):
    (tmp_path / lastfm.KEY_FILE).write_text(KEY, encoding="utf-8")
    set_storefront(store)
    with store.tx() as db:
        add_track(db, 1, name="Seed Song", artist="Seed Artist", favorited=1)
        add_track(db, 2, name="Owned Song", artist="Owned Artist", plays=1)


def search(params):
    found = {
        "New Song New Artist": [
            catalog_song(900, name="New Song", artistName="New Artist & Guest")
        ],
        "Elsewhere Somebody": [catalog_song(901, name="Something Else", artistName="Somebody")],
    }
    return {"results": {"songs": {"data": found.get(params["term"], [])}}}


def test_a_run_finds_candidates_and_remembers_what_it_looked_up(store, tmp_path):
    lit(store, tmp_path)
    fetch = lambda p: similar_body(  # noqa: E731
        ("Owned Song", "Owned Artist", 1.0), ("New Song", "New Artist", 0.8),
        ("Elsewhere", "Somebody", 0.4),
    )  # fmt: skip
    client = FakeClient({"/v1/catalog/jp/search": search})
    out = lastfm.sync(store, client, fetch=fetch)
    assert out == {"enabled": True, "seeds": 1, "similar": 3, "owned": 1, "known": 0, "found": 1,
                   "unmatched": 1, "candidates": 1}  # fmt: skip
    with store.read() as db:
        row = db.execute("SELECT source, source_ref, source_name FROM discovery_tracks").fetchone()
        routes = db.execute(
            "SELECT catalog_id, seed, score FROM discovery_routes ORDER BY score DESC"
        ).fetchall()
        assert db.execute("SELECT name FROM catalog_tracks WHERE catalog_id='900'").fetchone()
    assert tuple(row) == ("lastfm_similar", "1", "喜欢《Seed Song》的人也常听")
    assert [tuple(r) for r in routes] == [("900", "1", 0.8), (None, "1", 0.4)]
    assert all(term in ("New Song New Artist", "Elsewhere Somebody")
               for term in (c[1]["term"] for c in client.calls))  # fmt: skip
    again = lastfm.sync(store, client, fetch=fetch)  # nothing is looked up twice
    assert client.requests == 2 and again["known"] == 2 and again["candidates"] == 1


def test_another_routes_candidate_keeps_its_route(store, tmp_path):
    lit(store, tmp_path)
    with store.tx() as db:
        db.execute(
            "INSERT INTO discovery_tracks VALUES('900', 'similar_artist', 'x', 'n', ?, ?)",
            (NOW, NOW),
        )
    client = FakeClient({"/v1/catalog/jp/search": search})
    lastfm.sync(store, client, fetch=lambda p: similar_body(("New Song", "New Artist", 0.8)))
    with store.read() as db:
        assert db.execute("SELECT source FROM discovery_tracks").fetchone()[0] == "similar_artist"
        assert db.execute("SELECT catalog_id FROM discovery_routes").fetchone()[0] == "900"


def test_a_run_stops_quietly_when_the_catalog_budget_is_spent(store, tmp_path):
    lit(store, tmp_path)
    fetch = lambda p: similar_body(*[(f"S{i}", "X", 0.5) for i in range(4)])  # noqa: E731
    client = FakeClient({"/v1/catalog/jp/search": search}, budget=2)
    out = lastfm.sync(store, client, fetch=fetch)
    assert out["enabled"] and out["unmatched"] == 2 and client.requests == 2


def test_other_catalog_failures_are_not_swallowed(store, tmp_path):
    lit(store, tmp_path)
    client = FakeClient({"/v1/catalog/jp/search": WebError("HTTP_500")})
    with pytest.raises(WebError):
        lastfm.sync(store, client, fetch=lambda p: similar_body(("New Song", "New Artist", 1)))


def candidates(source, count, start=0):
    return [{"catalog_id": str(start + i), "source": source, "album": f"{source}{i}"}
            for i in range(count)]  # fmt: skip


def test_last_fm_candidates_get_a_share_of_the_outside_places():
    songs = candidates("similar_artist", 200) + candidates("lastfm_similar", 10, 1000)
    chosen = pool._discovery_sample(random.Random(1), songs, 16)
    assert len(chosen) == 16
    assert sum(1 for c in chosen if c["source"] == "lastfm_similar") >= 4
    assert len({c["catalog_id"] for c in chosen}) == 16


def test_without_last_fm_the_draw_is_what_it_was():
    songs = candidates("latest_release", 6) + candidates("similar_artist", 50, 100)
    rng = random.Random(7)
    expected, per = [], 0
    for song in rng.sample(songs[:6], 6)[: int(16 * pool.NEW_RELEASE_SHARE)]:
        expected.append(song)
    rest = songs[6:]
    for song in rng.sample(rest, len(rest)):
        if len(expected) < 16:
            expected.append(song)
    assert pool._discovery_sample(random.Random(7), songs, 16) == expected and per == 0


def test_the_task_is_only_due_once_there_is_a_key(store, tmp_path):
    assert "lastfm" not in websync.due_tasks(store, "2026-11-10T00:00:00Z")
    (tmp_path / lastfm.KEY_FILE).write_text(KEY, encoding="utf-8")
    assert "lastfm" in websync.due_tasks(store, "2026-11-10T00:00:00Z")
