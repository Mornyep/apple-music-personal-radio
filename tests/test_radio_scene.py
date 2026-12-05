import datetime as dt
import json
import sys

import pytest
import tomllib

from applemusic_mcp.radio import brief, config, editions, scene
from applemusic_mcp.radio.store import Store
from tests.radio_helpers import (
    FakeAccount,
    add_track,
    catalog_song,
    set_storefront,
)

DAY = dt.date(2026, 11, 10)
WHEN = dt.datetime(2026, 11, 10, 4, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        for i in range(1, 41):
            add_track(db, i, plays=5 + i, last_played="2026-11-05T00:00:00Z")
    set_storefront(s)
    return s


class Account(FakeAccount):
    """The in-memory account, which can also answer the catalog lookups of a check."""

    def __init__(self, library=(), catalog=()):
        super().__init__(library)
        self.catalog = {str(i): catalog_song(i) for i in catalog}

    def get(self, path, params=None):
        ids = str((params or {}).get("ids", "")).split(",")
        return {"data": [self.catalog[i] for i in ids if i in self.catalog]}


@pytest.fixture
def account():
    return Account(library=[str(i) for i in range(1, 41)], catalog=list(range(1, 41)) + [900, 901])


def make(store, account, settings, **over):
    args = {"title": "下雨天写东西", "description": "周二，外面在下雨。", "song_ids": ["1", "2", "3", "4", "900"],
            "scene": "下雨天在家写东西", "now": WHEN}  # fmt: skip
    return scene.create(store, account, settings, **{**args, **over})


def test_briefing_has_what_a_chat_dj_needs(store, settings, monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: {"description": "小雨"})
    out = brief.scene(store, settings, "下雨天在家写东西", DAY, minutes=60)
    assert out["scene"]["target_tracks"] == 15 and out["scene"]["track_range"] == [11, 21]
    assert out["day"]["weather"] == {"description": "小雨"} and "focus" in out["now"]
    assert out["pool"]["size"] > 10 and out["listener"]["top_artists"]
    assert any("治愈" in line for line in out["writing"]) and out["earlier_scene_playlists"] == []
    json.dumps(out, ensure_ascii=False)  # goes over the wire as JSON
    assert brief.scene(store, settings, "x", DAY, minutes=600)["scene"]["target_tracks"] == 40
    assert brief.scene(store, settings, "x", DAY, minutes=10)["scene"]["target_tracks"] == 8


def test_create_makes_one_new_playlist_and_touches_nothing_else(store, settings, account):
    mine = account.create_playlist("我自己的歌单")
    account.playlists[mine]["tracks"] = ["7"]
    editions.ensure_playlists(store, account, settings)
    before = json.loads(json.dumps(account.playlists))
    account.writes.clear()
    out = make(store, account, settings)
    assert out["status"] == "created" and out["verified"] and out["tracks"] == 5
    new = out["playlist_id"]
    assert new not in before and account.playlists[new]["tracks"] == ["1", "2", "3", "4", "900"]
    assert account.playlists[new]["name"] == "下雨天写东西"
    assert {k: v for k, v in account.playlists.items() if k != new} == before
    assert {w[1] for w in account.writes if w[0] != "create"} <= {new}
    assert out["added_to_library"] == [{"id": "900", "name": "Song 900", "artist": "Artist"}]
    (pending,) = editions.pending_library_review(store)
    assert (pending["catalog_id"], pending["theme"], pending["library_id"]) == (
        "900",
        "scene",
        "i.900",
    )
    (listed,) = scene.listing(store)
    assert (listed["name"], listed["tracks"], listed["status"]) == ("下雨天写东西", 5, "filled")
    assert brief.scene(store, settings, "x", DAY)["earlier_scene_playlists"] == ["下雨天写东西"]


def test_the_same_request_twice_makes_one_playlist(store, settings, account):
    first = make(store, account, settings)
    again = make(store, account, settings, now=WHEN + dt.timedelta(minutes=3))
    assert again["status"] == "already_created" and again["playlist_id"] == first["playlist_id"]
    assert again["state"] == "filled"
    assert len(account.playlists) == 1
    later = make(store, account, settings, now=WHEN + dt.timedelta(minutes=30))
    assert (
        later["status"] == "created" and len(account.playlists) == 2
    )  # asked for again, on purpose


@pytest.mark.parametrize(
    "over",
    [
        {"title": ""},
        {"title": "字" * 21},
        {"title": "午休电台｜今天"},
        {"title": "午休电台加班版"},
        {"description": "字" * 91},
        {"description": "两行\n文字"},
    ],
)
def test_wording_that_breaks_the_rules_creates_nothing(store, settings, account, over):
    out = make(store, account, settings, **over)
    assert out["status"] == "rejected" and out["problems"] and account.playlists == {}


def test_songs_that_fail_the_check_create_nothing(store, settings, account):
    for ids in (
        ["1", "1", "2", "3", "4"],
        ["1", "2", "3"],
        ["1", "2", "3", "4", "777"],
        ["1", "x", "2", "3", "4"],
    ):
        out = make(store, account, settings, song_ids=ids)
        assert out["status"] == "rejected" and out["errors"], ids
    assert account.playlists == {} and scene.listing(store) == []


def test_a_failure_while_filling_is_reported_and_leaves_a_trace(store, settings, account):
    account.fail_on = "replace"
    out = make(store, account, settings)
    assert out["status"] == "created_empty" and out["code"] == "HTTP_500"
    assert scene.listing(store)[0]["status"] == "created"
    assert editions.pending_library_review(store) == []


def test_scene_tools(store, settings, account, monkeypatch):
    from applemusic_mcp import safe_server as safe

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    monkeypatch.setattr(safe, "AccountWriter", lambda **kw: account)
    monkeypatch.setattr(safe, "WebClient", lambda **kw: account)
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    out = safe.radio_scene(action="brief", scene_text="  下雨天\n在家写东西 ")
    assert out["status"] == "ok" and out["scene"]["text"] == "下雨天 在家写东西"
    assert safe.radio_scene(action="brief")["code"] == "SCENE_REQUIRED"
    assert safe.radio_scene(action="brief", scene_text="x", minutes=5)["code"] == "INVALID_INPUT"
    assert safe.radio_scene(action="check")["code"] == "SONG_IDS_REQUIRED"
    assert safe.radio_scene(action="check", song_ids=["1", "2", "3", "4", "900"])["ok"] is True
    assert safe.radio_scene(action="check", song_ids=["i.1"])["code"] == "INVALID_INPUT"
    args = {
        "title": "下雨天写东西",
        "song_ids": ["1", "2", "3", "4", "900"],
        "scene_text": "下雨天",
    }
    monkeypatch.delenv("APPLE_MUSIC_ENABLE_WRITES", raising=False)
    assert safe.radio_scene_create(**args)["code"] == "WRITES_DISABLED" and account.playlists == {}
    monkeypatch.setenv("APPLE_MUSIC_ENABLE_WRITES", "true")
    covers = []
    monkeypatch.setattr(safe, "_spawn_scene_cover", covers.append)
    made = safe.radio_scene_create(**args, look="cool", motif="snow")
    assert made["status"] == "created" and covers == [made["playlist_id"]]
    with store.read() as db:
        row = db.execute("SELECT look, motif, cover_status FROM scene_playlists").fetchone()
    assert tuple(row) == ("cool", "snow", "pending")
    assert (
        safe.radio_scene_create(**{**args, "title": "另一张"}, look="neon")["code"]
        == "INVALID_INPUT"
    )
    # a cover job that cannot start does not undo the playlist
    monkeypatch.setattr(safe, "_spawn_scene_cover", lambda pid: 1 / 0)
    later = safe.radio_scene_create(**{**args, "title": "再来一张"})
    assert later["status"] == "created" and "retried" in later["cover"]
    assert safe.radio_scene_create(title="x", song_ids=[])["code"] == "INVALID_INPUT"
    names = [p["name"] for p in safe.radio_scene(action="list")["playlists"]]
    assert sorted(names) == sorted(["下雨天写东西", "再来一张"])


# --- playlists made by the older preview-and-approve tools ---------------------------------------

KITCHEN = [
    {"id": "1", "name": "Song 1", "artist": "Artist"},
    {"id": "2", "name": "Song 2", "artist": "Artist"},
    {"id": "900", "name": "Fresh One", "artist": "New Band"},
]


def test_a_playlist_made_by_the_older_tools_is_taken_in(store, settings, account):
    pid = account.create_playlist("厨房电台 · 今晚开火", "切菜、起锅。")
    account.replace_tracks(pid, ["1", "2", "900"])  # 900 was not in the library before
    account.writes.clear()
    args = {"playlist_id": pid, "name": "厨房电台 · 今晚开火", "description": "切菜、起锅。",
            "tracks": KITCHEN, "now": WHEN}  # fmt: skip
    out = scene.adopt(store, account, **args, already_there={"1", "2"})
    assert out["status"] == "adopted" and out["library_known"] is True
    assert out["added_to_library"] == [{"id": "900", "name": "Fresh One", "artist": "New Band"}]
    assert account.writes == []  # the playlist itself is not touched
    with store.read() as db:
        row = db.execute("SELECT * FROM scene_playlists").fetchone()
    assert (row["status"], row["cover_status"], row["track_ids"]) == (
        "filled",
        "pending",
        '["1", "2", "900"]',
    )
    assert scene.covers_waiting(store, WHEN) == [pid]  # so it gets its cover like any other
    waiting = editions.pending_library_review(store)
    assert [(w["catalog_id"], w["library_id"], w["theme"]) for w in waiting] == [
        ("900", "i.900", "scene")
    ]
    assert scene.style_for("厨房电台 · 今晚开火", "", "冬") == ("warm", None)

    # told twice: nothing changes
    assert scene.adopt(store, account, **args, already_there=set())["status"] == "already_known"
    assert len(editions.pending_library_review(store)) == 1
    assert (
        scene.adopt(store, account, **{**args, "playlist_id": "p.NOPE"}, already_there=set())[
            "status"
        ]
        == "not_found"
    )


def test_without_knowing_the_library_nothing_goes_on_the_ledger(store, settings, account):
    pid = account.create_playlist("周末大扫除", "")
    account.replace_tracks(pid, ["1", "2", "900"])
    out = scene.adopt(
        store, account, playlist_id=pid, name="周末大扫除", tracks=KITCHEN, already_there=None
    )
    assert out == {"status": "adopted", "added_to_library": [], "library_known": False}
    assert editions.pending_library_review(store) == []  # the ledger decides what may be removed
    assert scene.covers_waiting(store) == [pid]


class OlderTools:
    """The preview-and-approve tools over the in-memory account."""

    rail, account, made, read_error = "web", "hashed-account", None, False

    def __init__(self, fake):
        self.fake = fake

    def resolve(self, ids):
        return [{"id": x, "name": f"Song {x}", "artist": "Band"} for x in ids]

    def create(self, request):
        pid = self.fake.create_playlist(request["name"], request["description"])
        self.fake.replace_tracks(pid, request["song_ids"])
        self.made = request
        return pid

    def read(self, playlist_id):
        if self.read_error:
            raise RuntimeError("readback unavailable")
        return {**self.made, "complete": True}


@pytest.fixture
def older(store, account, monkeypatch, tmp_path):
    from applemusic_mcp import safe_server as safe
    from applemusic_mcp.curation import Curation

    backend = OlderTools(account)
    plans = Curation(tmp_path / "plans.db", backend, writes=True)
    monkeypatch.setattr(safe, "service", lambda: plans)
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    monkeypatch.setattr(safe, "AccountWriter", lambda **kw: account)
    covers = []
    monkeypatch.setattr(safe, "_spawn_scene_cover", covers.append)
    return safe, backend, covers


def notes(store):
    with store.read() as db:
        return [
            r["key"] for r in db.execute("SELECT key FROM meta WHERE key LIKE 'library_before:%'")
        ]


def test_the_older_apply_tool_hands_its_playlist_over(store, settings, account, older):
    safe, backend, covers = older
    preview = safe.music_plan_playlist(
        "厨房电台", "切菜。", ["1", "2", "900"], "kitchen-2026-11-10"
    )
    plan_id, token = preview["plan_id"], preview["approval_token"]
    assert safe.music_apply_playlist(plan_id, token)["code"] == "USER_APPROVAL_REQUIRED"
    assert account.playlists == {} and covers == [] and notes(store) == []

    done = safe.music_apply_playlist(plan_id, token, approved=True)
    assert done["status"] == "succeeded" and covers == [done["playlist_id"]]
    assert done["added_to_library"] == [{"id": "900", "name": "Song 900", "artist": "Band"}]
    assert "being made" in done["cover"]
    assert [w["catalog_id"] for w in editions.pending_library_review(store)] == ["900"]
    assert [p["name"] for p in scene.listing(store)] == ["厨房电台"]
    assert notes(store) == []  # the note has done its job

    # the same call again, and a look at the result: still one playlist, one cover job
    again = safe.music_apply_playlist(plan_id, token, approved=True)
    assert again["status"] == "succeeded" and "added_to_library" not in again
    assert "cover" not in safe.music_playlist_result(plan_id, "recheck")
    assert len(account.playlists) == 1 and len(covers) == 1
    assert len(editions.pending_library_review(store)) == 1


def test_the_older_apply_tool_still_works_when_the_library_cannot_be_asked(
    store, settings, account, older, monkeypatch
):
    safe, backend, covers = older
    monkeypatch.setattr(account, "in_library_ids", lambda ids, region: 1 / 0)
    preview = safe.music_plan_playlist(
        "厨房电台", "切菜。", ["1", "2", "900"], "kitchen-2026-11-11"
    )
    done = safe.music_apply_playlist(preview["plan_id"], preview["approval_token"], approved=True)
    assert done["status"] == "succeeded" and covers == [done["playlist_id"]]
    assert "added_to_library" not in done  # not known, so not claimed either way
    assert editions.pending_library_review(store) == []

    # ...and when even the hand-over fails, the result of the creation is what is returned
    monkeypatch.setattr(safe.scene, "adopt", lambda *a, **k: 1 / 0)
    preview = safe.music_plan_playlist("另一张", "", ["3", "4"], "kitchen-2026-11-12")
    done = safe.music_apply_playlist(preview["plan_id"], preview["approval_token"], approved=True)
    assert done["status"] == "succeeded" and "cover" not in done and len(covers) == 1


def test_a_playlist_confirmed_only_on_a_later_look_is_taken_in_then(
    store, settings, account, older
):
    """The apply answer was "unknown" (the playlist was made, reading it back
    failed); a recheck finds it. It must not end up without cover and ledger."""
    safe, backend, covers = older
    backend.read_error = True
    preview = safe.music_plan_playlist(
        "厨房电台", "切菜。", ["1", "2", "900"], "kitchen-2026-11-13"
    )
    plan_id = preview["plan_id"]
    done = safe.music_apply_playlist(plan_id, preview["approval_token"], approved=True)
    assert done["status"] == "unknown" and done["playlist_id"] and covers == []
    assert scene.listing(store) == [] and editions.pending_library_review(store) == []
    assert notes(store) == [f"library_before:{plan_id}"]  # what the library had is kept

    assert safe.music_playlist_result(plan_id, "status")["status"] == "unknown" and covers == []
    backend.read_error = False
    found = safe.music_playlist_result(plan_id, "recheck")
    assert found["status"] == "succeeded" and covers == [found["playlist_id"]]
    # 900 is in the library by now — it still counts as brought in by this playlist
    assert found["added_to_library"] == [{"id": "900", "name": "Song 900", "artist": "Band"}]
    assert [w["catalog_id"] for w in editions.pending_library_review(store)] == ["900"]
    assert notes(store) == []

    assert "cover" not in safe.music_playlist_result(plan_id, "status") and len(covers) == 1
    assert safe.music_playlist_result(plan_id, "cancel")["status"] == "succeeded"
    assert safe.music_playlist_result("no-such-plan", "recheck")["code"] == "PLAN_NOT_FOUND"


def test_notes_about_the_library_do_not_pile_up(store):
    scene.remember_library_before(store, "old", {"1"})
    with store.tx() as db:
        db.execute(
            "UPDATE meta SET value=? WHERE key='library_before:old'",
            (json.dumps({"at": "2026-01-01T00:00:00Z", "there": ["1"]}),),
        )
    scene.remember_library_before(store, "new", None)
    assert notes(store) == ["library_before:new"]
    assert scene.library_before(store, "new") == (True, None)
    assert scene.library_before(store, "old") == (False, None)
    scene.remember_library_before(store, "new", {"2", "1"})
    assert scene.library_before(store, "new") == (True, {"1", "2"})
    scene.forget_library_before(store, "new")
    assert notes(store) == []


# --- covers --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, text, season, expect",
    [
        ("冬の夜、ひとり", "冬季的歌单", "冬", ("cool", "snow")),
        ("圣诞夜的客厅", "", "冬", ("festive", "tree")),
        ("Christmas morning", "", "冬", ("festive", "tree")),
        ("下雨天写东西", "下雨天在家写东西", "秋", ("cool", None)),
        ("睡前二十分钟", "", "夏", ("night", None)),
        ("晨跑", "早上跑步", "春", ("fresh", None)),
        ("随便听听", "", "秋", ("warm", None)),
        ("随便听听", "", "", ("calm", None)),
    ],
)
def test_cover_style_follows_the_words_then_the_season(title, text, season, expect):
    assert scene.style_for(title, text, season) == expect


def test_the_djs_choice_of_look_and_motif_wins():
    assert scene.style_for("冬の夜、ひとり", "", "冬", look="warm", motif="none") == ("warm", None)
    assert scene.style_for("随便听听", "", "夏", look="festive", motif="tree") == (
        "festive",
        "tree",
    )
    assert scene.style_for("随便听听", "", "夏", look="neon", motif="ufo") == ("vivid", None)


@pytest.mark.skipif(sys.platform != "darwin", reason="cover rendering needs macOS Quartz/AppKit")
def test_a_scene_playlist_gets_its_cover(store, settings, account, monkeypatch, tmp_path):
    from applemusic_mcp.radio import artwork

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: {"description": "小雨"})
    made = make(store, account, settings, title="冬天的晚上", scene="冬季")
    pid = made["playlist_id"]
    assert "cover" in made and scene.covers_waiting(store, WHEN) == [pid]

    path = scene.render_cover(store, settings, pid)
    assert path.name == f"scene-{pid}.png" and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    with store.read() as db:
        row = db.execute("SELECT look, motif, cover_status FROM scene_playlists").fetchone()
    assert tuple(row) == ("cool", "snow", "rendered")

    applied = []
    monkeypatch.setattr(
        artwork, "set_cover", lambda w, p, name, file, **kw: applied.append((p, name)) or "verified"
    )
    assert scene.give_cover(store, settings, account, pid) == "verified"
    assert applied == [(pid, "冬天的晚上")] and scene.covers_waiting(store, WHEN) == []
    assert scene.listing(store)[0]["cover"] == "verified"

    monkeypatch.setattr(artwork, "set_cover", lambda *a, **kw: "music_not_running")
    assert scene.apply_cover(store, account, pid) == "music_not_running"
    assert scene.covers_waiting(store, WHEN) == [pid]  # tried again later
    assert scene.covers_waiting(store, WHEN + dt.timedelta(days=3)) == []  # but not for ever
    assert scene.give_cover(store, settings, account, "p.unknown") == "render_failed"


def test_briefing_explains_the_cover_choices(store, settings, monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    cover = brief.scene(store, settings, "圣诞", DAY)["cover"]
    assert set(cover["look"]) == set(scene.LOOKS)
    assert set(cover["motif"]) == {*scene.MOTIFS, "none"}
