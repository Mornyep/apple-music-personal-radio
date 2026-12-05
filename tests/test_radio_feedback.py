import pytest

from applemusic_mcp import safe_server as safe
from applemusic_mcp.radio import feedback
from applemusic_mcp.radio.store import Store
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import add_track, catalog_song, set_storefront


class FakeWriter:
    def __init__(self, library_before=True, library_after=True, fail=None):
        self.before, self.after, self.fail, self.calls = library_before, library_after, fail, []

    def in_library(self, catalog_id, storefront):
        self.calls.append(("in_library", catalog_id))
        return self.after if ("favorite", catalog_id) in self.calls else self.before

    def favorite(self, catalog_id):
        if self.fail:
            raise WebError(self.fail)
        self.calls.append(("favorite", catalog_id))

    def unfavorite(self, catalog_id):
        self.calls.append(("unfavorite", catalog_id))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    s = Store()
    with s.tx() as db:
        add_track(db, 1, "Hello World", "Band A", plays=30)
        add_track(db, 2, "Hello", "Band B", plays=5)
        add_track(db, 3, "Hello", "Band C", plays=9)
        add_track(db, 4, "Lily Grace(Original Game Soundtrack)", "鳴潮, Aurora Sky & Lucien X")
    set_storefront(s)
    return s


SONG = {"catalog_id": "1", "name": "Hello World", "artist": "Band A"}


def prefs(store):
    with store.read() as db:
        return [dict(r) for r in db.execute("SELECT * FROM preferences ORDER BY id")]


def test_keys_ignore_case_width_and_punctuation():
    assert feedback.track_key("Ｈｅｌｌｏ, World!", "BAND a") == feedback.track_key(
        "hello world", "Band A"
    )
    assert feedback.artist_key(" 鳴潮 ") == "a:鳴潮"


def test_find_by_id_name_and_ambiguity(store):
    assert feedback.find(store, catalog_id="1")["song"] == SONG
    assert feedback.find(store, catalog_id="999")["song"] == {
        "catalog_id": "999",
        "name": None,
        "artist": None,
    }
    assert feedback.find(store, catalog_id="abc")["status"] == "not_found"
    assert feedback.find(store, name="hello world")["song"]["catalog_id"] == "1"
    assert feedback.find(store, name="lily grace")["song"]["catalog_id"] == "4"
    ambiguous = feedback.find(store, name="Hello")
    assert ambiguous["status"] == "ambiguous"
    assert [c["artist"] for c in ambiguous["candidates"]][:2] == [
        "Band C",
        "Band B",
    ]  # exact, by plays
    assert feedback.find(store, name="Hello", artist="band b")["song"]["catalog_id"] == "2"
    assert feedback.find(store, name="nothing like this")["status"] == "not_found"
    assert feedback.find(store)["status"] == "not_found"


def test_love_writes_the_favourite_and_remembers_it(store):
    writer = FakeWriter()
    out = feedback.love(store, SONG, writer, "jp", note="great intro")
    assert (out["local"], out["apple"], out["added_to_library"]) == ("recorded", "favorited", False)
    assert ("favorite", "1") in writer.calls
    (row,) = prefs(store)
    assert (row["verdict"], row["scope"], row["apple_write"], row["note"]) == (
        "love",
        "track",
        "favorited",
        "great intro",
    )
    assert feedback.love(store, SONG, FakeWriter(), "jp")["local"] == "already_recorded"
    assert len(prefs(store)) == 1
    assert feedback.load(store)["loved_ids"] == {"1"}


def test_love_reports_when_the_song_got_added_to_the_library(store):
    out = feedback.love(store, SONG, FakeWriter(library_before=False, library_after=True), "jp")
    assert out["added_to_library"] is True
    out = feedback.love(store, {**SONG, "name": "Other"}, FakeWriter(False, False), "jp")
    assert out["added_to_library"] is False


def test_love_keeps_the_local_note_when_the_account_write_fails(store):
    out = feedback.love(store, SONG, FakeWriter(fail="SESSION_EXPIRED"), "jp")
    assert (out["local"], out["apple"]) == ("recorded", "failed:SESSION_EXPIRED")
    assert prefs(store)[0]["apple_write"] == "failed:SESSION_EXPIRED"
    feedback.love(store, SONG, FakeWriter(), "jp")  # a later success is recorded on the same row
    assert [p["apple_write"] for p in prefs(store)] == ["favorited"]


def test_love_without_writer_is_local_only(store):
    out = feedback.love(store, SONG)
    assert (out["local"], out["apple"]) == ("recorded", "skipped")


def test_unlove_revokes_and_unfavourites(store):
    feedback.love(store, SONG, FakeWriter(), "jp")
    writer = FakeWriter()
    out = feedback.unlove(store, SONG, writer)
    assert (out["local"], out["apple"]) == ("revoked", "unfavorited") and writer.calls == [
        ("unfavorite", "1")
    ]
    assert prefs(store)[0]["revoked_at"] and feedback.load(store)["loved_ids"] == set()
    assert feedback.unlove(store, SONG)["local"] == "nothing_to_revoke"


def test_block_covers_every_version_of_the_track_and_never_touches_apple(store):
    out = feedback.block(store, SONG, note="overplayed")
    assert (out["local"], out["apple"]) == ("blocked", "untouched")
    blocks = feedback.load(store)["blocks"]
    assert blocks.reason("1", "Hello World", "Band A") == "track"
    assert blocks.reason("777", "HELLO WORLD", "band a") == "track"  # another release of it
    assert blocks.reason("2", "Hello", "Band B") is None
    assert feedback.block(store, SONG)["local"] == "already_blocked"
    assert feedback.unblock(store, SONG)["local"] == "unblocked"
    assert feedback.load(store)["blocks"].reason("1", "Hello World", "Band A") is None
    assert feedback.unblock(store, SONG)["local"] == "nothing_to_unblock"


def test_artist_block_matches_credited_artists(store):
    assert feedback.block(store, {"artist": "鳴潮"}, scope="artist")["local"] == "blocked"
    blocks = feedback.load(store)["blocks"]
    assert blocks.reason("4", "Lily Grace", "鳴潮, Aurora Sky & Lucien X") == "artist"
    assert blocks.reason("1", "Hello World", "Band A") is None
    assert feedback.block(store, {"artist": "  "}, scope="artist")["code"] == "ARTIST_REQUIRED"
    assert feedback.unblock(store, {"artist": "鳴潮"}, scope="artist")["local"] == "unblocked"


def test_loving_a_blocked_track_lifts_the_block(store):
    feedback.block(store, SONG)
    feedback.love(store, SONG)
    assert feedback.load(store)["blocks"].reason("1", "Hello World", "Band A") is None
    assert [p["verdict"] for p in feedback.listing(store)] == ["love"]


# --- the tool ---------------------------------------------------------------------------


@pytest.fixture
def writers(monkeypatch):
    made = []

    def factory(budget=0):
        made.append(FakeWriter())
        return made[-1]

    monkeypatch.setattr(safe, "AccountWriter", factory)
    return made


def test_tool_love_needs_the_write_switch(store, writers, monkeypatch):
    monkeypatch.delenv("APPLE_MUSIC_ENABLE_WRITES", raising=False)
    out = safe.music_feedback(action="love", name="hello world")
    assert (out["status"], out["local"], out["apple"]) == ("ok", "recorded", "writes_disabled")
    assert writers == []
    monkeypatch.setenv("APPLE_MUSIC_ENABLE_WRITES", "true")
    out = safe.music_feedback(action="love", song_id="2")
    assert out["apple"] == "favorited" and ("favorite", "2") in writers[0].calls


def test_tool_block_is_local_and_listed(store, writers):
    out = safe.music_feedback(action="block", name="hello world", note="too often")
    assert (out["status"], out["local"], out["apple"]) == ("ok", "blocked", "untouched")
    out = safe.music_feedback(action="block", artist="鳴潮", scope="artist")
    assert out["scope"] == "artist" and writers == []
    listed = safe.music_feedback(action="list")["preferences"]
    assert {(p["scope"], p["verdict"]) for p in listed} == {("track", "block"), ("artist", "block")}
    assert (
        safe.music_feedback(action="unblock", artist="鳴潮", scope="artist")["local"] == "unblocked"
    )


def test_tool_does_not_guess_between_candidates(store, writers):
    out = safe.music_feedback(action="love", name="Hello")
    assert out["status"] == "ambiguous" and len(out["candidates"]) == 3
    assert prefs(store) == []
    assert safe.music_feedback(action="love", name="zzz")["code"] == "SONG_NOT_FOUND"


def test_tool_now_playing(store, writers, monkeypatch):
    monkeypatch.setattr(
        safe.asc,
        "get_current_track",
        lambda: (True, {"state": "playing", "name": "Hello World", "artist": "Band A"}),
    )
    out = safe.music_feedback(action="block", now_playing=True)
    assert out["song"]["catalog_id"] == "1"
    monkeypatch.setattr(safe.asc, "get_current_track", lambda: (True, {"state": "stopped"}))
    assert safe.music_feedback(action="block", now_playing=True)["code"] == "NOTHING_PLAYING"


def test_tool_fetches_the_name_of_an_unknown_catalog_id(store, writers, monkeypatch):
    class Client:
        requests = 0

        def __init__(self, budget=0):
            pass

        def get(self, path, params=None):
            assert path == "/v1/catalog/jp/songs" and params == {"ids": "555"}
            return {"data": [catalog_song(555, name="Brand New", artistName="New Band")]}

    monkeypatch.setattr(safe, "WebClient", Client)
    out = safe.music_feedback(action="block", song_id="555")
    assert out["song"] == {"catalog_id": "555", "name": "Brand New", "artist": "New Band"}


def test_tool_input_validation_and_error_containment(store, writers, monkeypatch):
    assert safe.music_feedback(action="erase")["code"] == "INVALID_ACTION"
    assert safe.music_feedback(action="love", scope="artist", artist="x")["code"] == "INVALID_SCOPE"
    assert safe.music_feedback(action="block", name="x" * 501)["code"] == "INPUT_TOO_LONG"
    assert safe.music_feedback(action="block", scope="artist")["code"] == "ARTIST_REQUIRED"
    monkeypatch.setattr(safe.feedback, "listing", lambda store: 1 / 0)
    assert safe.music_feedback(action="list") == {
        "status": "error",
        "code": "LOCAL_OPERATION_FAILED",
    }
