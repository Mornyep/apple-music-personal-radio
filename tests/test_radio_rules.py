import pytest

from applemusic_mcp.radio import feedback, rules
from applemusic_mcp.radio.store import Store
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import NOW, FakeClient, add_track, catalog_song, set_storefront

CATALOG = {
    "1": catalog_song(1),
    "2": catalog_song(2),
    "3": catalog_song(3, name="Blocked Song"),
    "4": catalog_song(4, artistName="Nope Band feat. Guest"),
    "5": catalog_song(5, playable=False),
    "6": catalog_song(6, name="Outside", durationInMillis=240000),
}


def client():
    def songs(params):
        return {"data": [CATALOG[i] for i in params["ids"].split(",") if i in CATALOG]}

    return FakeClient({"/v1/catalog/jp/songs": songs})


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        add_track(db, 1, plays=20)
        add_track(db, 2, plays=3, skips=9)  # usually skipped
        add_track(db, 3, "Blocked Song")
        add_track(db, 7, "Disliked", disliked=1)
    set_storefront(s)
    feedback.block(s, {"catalog_id": "3", "name": "Blocked Song", "artist": "Artist"})
    feedback.block(s, {"artist": "Nope Band"}, scope="artist")
    return s


def codes(items):
    return {i["code"]: i["ids"] for i in items}


def test_clean_draft_passes_and_reports_what_it_is(store):
    c = client()
    out = rules.check_draft(store, c, ["1", "6"], min_tracks=2, max_tracks=10, now=NOW)
    assert out["ok"] and out["errors"] == []
    assert [(t["id"], t["in_library"]) for t in out["tracks"]] == [("1", True), ("6", False)]
    assert out["total_minutes"] == 7.0 and c.requests == 1
    assert codes(out["warnings"]) == {"NOT_IN_LIBRARY": ["6"]}
    with store.read() as db:  # looked-up songs are remembered
        assert (
            db.execute("SELECT name FROM catalog_tracks WHERE catalog_id='6'").fetchone()[0]
            == "Outside"
        )


def test_bottom_lines_are_errors(store):
    draft = ["1", "1", "abc", "3", "4", "5", "999"]
    out = rules.check_draft(store, client(), draft, min_tracks=10, max_tracks=20, now=NOW)
    assert not out["ok"]
    assert codes(out["errors"]) == {
        "INVALID_ID": ["abc"],
        "DUPLICATE": ["1"],
        "COUNT": [],
        "UNAVAILABLE": ["999"],
        "UNPLAYABLE": ["5"],
        "BLOCKED": ["3", "4"],
    }
    assert "7 tracks given; this theme takes 10 to 20" in out["errors"][2]["detail"]


def test_everything_else_is_a_warning_not_a_rule(store):
    CATALOG["7"] = catalog_song(7, name="Disliked")
    out = rules.check_draft(
        store, client(), ["1", "2", "7"], min_tracks=1, max_tracks=5, recent_ids=["1", "2"], now=NOW
    )
    assert out["ok"]
    assert codes(out["warnings"]) == {"DISLIKED": ["7"], "SKIP_PRONE": ["2"], "REPEAT": ["1", "2"]}
    assert "2 of 3" in out["warnings"][2]["detail"]


def test_empty_draft_and_web_failure(store):
    out = rules.check_draft(store, client(), [], min_tracks=1, max_tracks=5, now=NOW)
    assert codes(out["errors"]) == {"COUNT": []} and out["tracks"] == []
    broken = FakeClient({"/v1/catalog/jp/songs": WebError("SESSION_EXPIRED")})
    with pytest.raises(WebError, match="SESSION_EXPIRED"):  # cannot verify -> cannot approve
        rules.check_draft(store, broken, ["1"], min_tracks=1, max_tracks=5, now=NOW)


def test_song_used_by_another_show_today_is_a_warning(store):
    out = rules.check_draft(
        store, client(), ["1", "6"], min_tracks=1, max_tracks=5, elsewhere_ids=["6", "99"], now=NOW
    )
    assert out["ok"] and codes(out["warnings"])["ALSO_TODAY"] == ["6"]


def many(count=10):
    """A catalog and a client for songs 101 … (all playable, none in the library)."""
    songs = {str(i): catalog_song(i) for i in range(101, 101 + count)}
    client = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [songs[i] for i in p["ids"].split(",")]}}
    )
    return list(songs), client


def test_songs_the_radio_just_aired_are_named_and_refused_only_above_the_owners_limit(store):
    cool = {"hours": 20.0, "times": 1, "cooling": True}
    rested = {"hours": 200.0, "times": 1, "cooling": False}
    exposure = {
        "ids": {"101": cool, "102": cool, "103": cool, "104": rested},
        "keys": {feedback.track_key("Song 105", "Artist"): cool},  # aired under another id
    }
    draft, _ = many()

    def check(limit, ids=draft):
        return rules.check_draft(
            store, many()[1], ids, min_tracks=5, max_tracks=20, now=NOW,
            exposure=exposure, repeat_limit=limit,
        )  # fmt: skip

    out = check(None)  # no limit set: a warning that says which songs
    assert out["ok"] and "RECENTLY_AIRED" not in codes(out["errors"])
    assert codes(out["warnings"])["RECENTLY_AIRED"] == ["101", "102", "103", "105"]
    assert check(0.4)["ok"]  # 4 of 10 is still within 40 %
    over = check(0.3)  # at most 3 of 10
    assert not over["ok"] and codes(over["errors"]) == {
        "RECENTLY_AIRED": ["101", "102", "103", "105"]
    }
    assert "at most 3" in over["errors"][0]["detail"]
    assert check(0.0, ["101", "102", "106", "107", "108"])["ok"]  # two such songs always pass
    assert not check(0.0, ["101", "102", "103", "107", "108"])["ok"]
    plain = rules.check_draft(store, many()[1], draft, min_tracks=5, max_tracks=20, now=NOW)
    assert "RECENTLY_AIRED" not in codes(plain["warnings"])


def test_a_song_the_radio_brought_in_is_not_new_a_second_time(store):
    with store.tx() as db:
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at) VALUES('101', 'i.101', 'Song 101', 'Artist', 'night', 1, ?)",
            (NOW,),
        )
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at, reviewed_at, decision) "
            "VALUES('103', 'i.103', 'Song 103', 'Artist', 'night', 1, ?, ?, 'removed')",
            (NOW, NOW),
        )
    out = rules.check_draft(
        store, many()[1], ["101", "102", "103"], min_tracks=1, max_tracks=9, now=NOW
    )
    assert codes(out["warnings"])["NOT_IN_LIBRARY"] == ["102", "103"]  # 103 was taken out again
    assert {t["id"]: t["in_library"] for t in out["tracks"]} == {
        "101": True,
        "102": False,
        "103": False,
    }
    # the library's song 1 ("Song 1" by "Artist") found again under another catalog id
    twin = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [catalog_song(555, name="Song 1")]}}
    )
    out = rules.check_draft(store, twin, ["555"], min_tracks=1, max_tracks=9, now=NOW)
    assert out["tracks"][0]["in_library"] is True and "NOT_IN_LIBRARY" not in codes(out["warnings"])


def test_songs_about_right_now_are_counted_over_all_entries_and_refused_above_the_limit(store):
    # since 2026-11-26 the median edition had six such songs: three or four per entry, and
    # one series had two entries (the user's, and its soundtrack inferred from listening)
    ost = "青春ブタ野郎はディアフレンドの夢を見ない Original Soundtrack"
    entries = [
        {"name": "青春ブタ野郎", "keywords": ["fox capture plan"]},
        {"name": ost, "keywords": ["fox capture plan"]},
    ]
    songs = {str(i): catalog_song(i) for i in range(201, 211)}
    for i in (201, 202, 203):
        songs[str(i)] = catalog_song(
            i, name=f"劇伴 {i}", artistName="fox capture plan", albumName=ost
        )
    songs["204"] = catalog_song(204, name="不可思議のカルテ", albumName="青春ブタ野郎 キャラソン")
    songs["205"] = catalog_song(205, name="青春ブタ野郎のテーマ")
    fake = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [songs[i] for i in p["ids"].split(",")]}}
    )

    def check(ids, limit=4, about=entries):
        return rules.check_draft(
            store, fake, ids, min_tracks=1, max_tracks=20, now=NOW,
            focus_entries=about, focus_limit=limit,
        )  # fmt: skip

    draft = [str(i) for i in range(201, 211)]
    over = check(draft)
    assert not over["ok"] and codes(over["errors"]) == {
        "FOCUS_LIMIT": ["201", "202", "203", "204", "205"]
    }
    detail = over["errors"][0]["detail"]
    assert "有 5 首" in detail and "「劇伴 201」" in detail and "「不可思議のカルテ」" in detail
    assert "每期最多 4 首" in detail and "换掉其中 1 首" in detail
    assert check(draft[1:])["ok"]  # four is within the limit
    assert check(draft, limit=5)["ok"]
    assert check(draft, limit=None)["ok"]  # no limit (a playlist made on the spot): not counted
    assert check(draft, about=[])["ok"]
    assert not check(draft[3:], limit=0)["ok"]  # zero: none at all


def test_more_new_songs_than_a_fifth_are_refused_and_a_new_opening_is_named(store):
    # the user's decision of 2026-12-04: new songs about a fifth of an edition, the
    # opening mostly familiar favourites, new songs spread through the middle
    with store.tx() as db:
        for i in range(301, 313):
            add_track(db, i, plays=8)
        add_track(db, 320, "Brought In", plays=0, last_played=None)  # added by the radio
    names = {"320": "Brought In", "340": "外の曲 340", "341": "外の曲 341", "342": "外の曲 342"}
    songs = {str(i): catalog_song(i) for i in range(301, 313)}
    for cid, name in names.items():
        songs[cid] = catalog_song(int(cid), name=name, artistName="Somebody")
    fake = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [songs[i] for i in p["ids"].split(",")]}}
    )

    def check(ids, share=0.2):
        return rules.check_draft(
            store, fake, ids, min_tracks=1, max_tracks=20, now=NOW, new_share=share
        )

    known = [str(i) for i in range(301, 313)]
    draft = known[:5] + ["320", "340", "341", "342"] + known[5:11]  # 15 songs, four new
    over = check(draft)
    assert not over["ok"] and codes(over["errors"]) == {"NEW_SONGS": ["320", "340", "341", "342"]}
    detail = over["errors"][0]["detail"]
    assert "新歌有 4 首" in detail and "「Brought In」" in detail and "「外の曲 340」" in detail
    assert "这一期 15 首，新歌最多 3 首" in detail and "换掉其中 1 首" in detail
    assert "NEW_IN_OPENING" not in codes(over["warnings"])
    fewer = known[:5] + ["320", "340", "341"] + known[5:12]  # three new of fifteen
    assert check(fewer)["ok"]
    assert check(draft, share=0.3)["ok"]  # 4.5 of 15: four
    assert check(draft, share=None)["ok"]  # not counted (a playlist made on the spot)
    # a new song among the first three is a warning, not an error
    opening = ["340"] + known[:10]
    out = check(opening)
    assert out["ok"] and codes(out["warnings"])["NEW_IN_OPENING"] == ["340"]
    assert (
        "「外の曲 340」"
        in [w for w in out["warnings"] if w["code"] == "NEW_IN_OPENING"][0]["detail"]
    )
    assert "NEW_IN_OPENING" not in codes(check(known[:3] + ["340"])["warnings"])
