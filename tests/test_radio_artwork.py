import hashlib
import subprocess

import pytest

from applemusic_mcp.radio import artwork
from applemusic_mcp.radio.writer import AccountWriter
from tests.test_radio_webclient import Response, Session

PNG = b"\x89PNG\r\n\x1a\n" + b"cover-bytes"


@pytest.fixture(autouse=True)
def fake_tokens(monkeypatch):
    from applemusic_mcp import auth

    monkeypatch.setattr(auth, "resolve_web_token", lambda: "DEV")
    monkeypatch.setattr(auth, "get_user_token", lambda: "USER")


@pytest.fixture(autouse=True)
def own_radio_dir(tmp_path, monkeypatch):
    """The "Music.app did not answer" flag and the Music lock live in the radio
    folder; each test gets its own."""
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))


@pytest.fixture
def png(tmp_path):
    path = tmp_path / "cover.png"
    path.write_bytes(PNG)
    return path


class Writer:
    def __init__(self, *urls):
        self.urls, self.calls = list(urls), 0

    def playlist_state(self, playlist_id):
        self.calls += 1
        return {"artwork_url": self.urls.pop(0) if len(self.urls) > 1 else self.urls[0]}


def test_apply_skips_when_music_is_closed(png, monkeypatch):
    monkeypatch.setattr(
        artwork, "_run_script", lambda *a: pytest.fail("must not script a closed app")
    )
    assert artwork.apply("通勤电台｜x", png) == "MUSIC_NOT_RUNNING"


def test_apply_waits_for_the_renamed_playlist_to_reach_the_mac(png, monkeypatch):
    monkeypatch.setattr(artwork.local, "music_running", lambda: True)
    answers, seen = ["NOT_FOUND", "NOT_FOUND", "ATTEMPTED"], []
    monkeypatch.setattr(
        artwork, "_run_script", lambda script, *args: seen.append(args) or answers.pop(0)
    )
    monkeypatch.setattr(artwork.time, "sleep", lambda s: None)
    assert artwork.apply("通勤电台｜雨停之后", png, attempts=5) == "ATTEMPTED"
    assert seen[0] == ("通勤电台｜雨停之后", str(png)) and len(seen) == 3


@pytest.mark.parametrize("answer", ["AMBIGUOUS", "SCRIPT_FAILED", "NOT_FOUND"])
def test_apply_reports_why_it_did_not_try(png, monkeypatch, answer):
    monkeypatch.setattr(artwork.local, "music_running", lambda: True)
    monkeypatch.setattr(artwork, "_run_script", lambda script, *args: answer)
    monkeypatch.setattr(artwork.time, "sleep", lambda s: None)
    assert artwork.apply("x", png, attempts=2) == answer


def test_script_only_touches_artwork_of_one_exactly_named_playlist():
    assert "whose name is wanted" in artwork.SCRIPT and "«class PNGf»" in artwork.SCRIPT
    for forbidden in ("delete", "duplicate", "set name", "set description", "library playlist"):
        assert forbidden not in artwork.SCRIPT


def test_verify_compares_bytes_not_the_scripts_word(png, monkeypatch):
    monkeypatch.setattr(artwork.time, "sleep", lambda s: None)
    served = {
        "https://store-1.blobstore.apple.com/a/image?x=1": PNG,
        "https://store-1.blobstore.apple.com/b/image?x=1": b"some other picture",
    }
    monkeypatch.setattr(artwork, "_download", lambda url: served.get(url, b""))
    generated = "https://is1-ssl.mzstatic.com/image/thumb/gen/{w}x{h}AM.PDCXS11.jpg?c1=F29D9D"
    assert artwork.verify(
        Writer(generated, "https://store-1.blobstore.apple.com/a/image?x=1"), "p.x", png
    )
    assert not artwork.verify(
        Writer("https://store-1.blobstore.apple.com/b/image?x=1"), "p.x", png, attempts=2
    )
    assert not artwork.verify(
        Writer(generated), "p.x", png, attempts=2
    )  # still Apple's generated cover


def test_download_only_from_apple_image_hosts(monkeypatch):
    calls = []
    monkeypatch.setattr(
        artwork.requests, "get", lambda url, **kw: calls.append((url, kw)) or Response(200, None)
    )
    Response.content = b"img"
    assert artwork._download("https://store-033.blobstore.apple.com/x/image") == b"img"
    assert calls[0][1] == {"timeout": (5, 30), "allow_redirects": False}  # and no auth headers
    for bad in (
        "http://store-033.blobstore.apple.com/x",
        "https://evil.example/x.png",
        "https://apple.com.evil.io/x",
    ):
        assert artwork._download(bad) == b""
    assert len(calls) == 1
    del Response.content


def test_set_cover_outcomes(png, monkeypatch):
    monkeypatch.setattr(artwork, "apply", lambda name, path, **kw: "MUSIC_NOT_RUNNING")
    assert artwork.set_cover(None, "p.x", "n", png) == "music_not_running"
    monkeypatch.setattr(artwork, "apply", lambda name, path, **kw: "ATTEMPTED")
    monkeypatch.setattr(artwork, "verify", lambda writer, pid, path: True)
    assert artwork.set_cover(None, "p.x", "n", png) == "verified"
    monkeypatch.setattr(artwork, "verify", lambda writer, pid, path: False)
    assert artwork.set_cover(None, "p.x", "n", png) == "unverified"


def test_default_script_runner_is_guarded_in_tests(png):
    with pytest.raises(RuntimeError, match="Blocked real AppleScript"):
        artwork._run_script(artwork.SCRIPT, "x", str(png))


# --- the playlist operations of the writer, at HTTP level -----------------------------------------


def empty(status):
    response = Response(status=status)
    response.content = b""
    return response


def test_writer_playlist_operations_send_the_verified_requests():
    created = {"data": [{"id": "p.vMO553AsgYAK13q", "attributes": {"name": "通勤电台"}}]}
    session = Session(Response(201, created), empty(204), empty(204))
    writer = AccountWriter(session=session)
    assert writer.create_playlist("通勤电台", "note") == "p.vMO553AsgYAK13q"
    writer.replace_tracks("p.vMO553AsgYAK13q", ["1", "2"])
    writer.update_details("p.vMO553AsgYAK13q", "通勤电台｜雨停之后", "周二。")
    assert session.methods == ["POST", "PUT", "PATCH"]
    (u1, k1), (u2, k2), (u3, k3) = session.calls
    assert u1.endswith("/v1/me/library/playlists") and k1["json"]["attributes"]["isPublic"] is False
    assert u2.endswith("/v1/me/library/playlists/p.vMO553AsgYAK13q/tracks")
    assert k2["json"] == {"data": [{"id": "1", "type": "songs"}, {"id": "2", "type": "songs"}]}
    assert u3.endswith("/v1/me/library/playlists/p.vMO553AsgYAK13q")
    assert k3["json"] == {"attributes": {"name": "通勤电台｜雨停之后", "description": "周二。"}}


@pytest.mark.parametrize(
    "call",
    [
        lambda w: w.replace_tracks("p.../../other", ["1"]),
        lambda w: w.replace_tracks("l.albumid", ["1"]),
        lambda w: w.replace_tracks("p.vMO553AsgYAK13q", []),
        lambda w: w.replace_tracks("p.vMO553AsgYAK13q", ["1", "1"]),
        lambda w: w.replace_tracks("p.vMO553AsgYAK13q", ["i.library"]),
        lambda w: w.update_details("p.vMO553AsgYAK13q", "", "d"),
        lambda w: w.update_details("not-a-playlist", "n", "d"),
        lambda w: w.create_playlist("  "),
        lambda w: w.playlist_state("p.x"),
    ],
)
def test_writer_refuses_malformed_playlist_writes_before_sending(call):
    from applemusic_mcp.radio.webclient import WebError

    session = Session()
    with pytest.raises(WebError):
        call(AccountWriter(session=session))
    assert session.calls == []


def test_playlist_state_reads_tracks_and_recognises_a_tombstone():
    from applemusic_mcp.radio.webclient import WebError

    live = {
        "data": [
            {
                "id": "p.vMO553AsgYAK13q",
                "attributes": {
                    "name": "通勤电台｜x",
                    "canEdit": True,
                    "description": {"standard": "周二。"},
                    "artwork": {"url": "https://store-1.blobstore.apple.com/a/image"},
                },
            }
        ]
    }
    page = {
        "data": [
            {
                "id": "i.A",
                "type": "library-songs",
                "attributes": {"playParams": {"catalogId": "11"}},
            },
            {"id": "i.B", "type": "library-songs", "attributes": {"playParams": {}}},
        ]
    }
    state = AccountWriter(session=Session(Response(200, live), Response(200, page))).playlist_state(
        "p.vMO553AsgYAK13q"
    )
    assert state["exists"] and state["can_edit"] and state["description"] == "周二。"
    assert state["track_ids"] == ["11", None] and state["library_ids"] == {"11": "i.A"}
    tombstone = {
        "data": [
            {
                "id": "p.vMO553AsgYAK13q",
                "attributes": {"canEdit": False, "lastModifiedDate": "1970-01-01T00:00:00Z"},
            }
        ]
    }
    session = Session(Response(200, tombstone))
    gone = AccountWriter(session=session).playlist_state("p.vMO553AsgYAK13q")
    assert gone["exists"] is False and gone["track_ids"] == [] and len(session.calls) == 1
    empty_tracks = AccountWriter(
        session=Session(Response(200, live), Response(404))
    ).playlist_state("p.vMO553AsgYAK13q")
    assert empty_tracks["exists"] and empty_tracks["track_ids"] == []
    with pytest.raises(WebError, match="HTTP_500"):
        AccountWriter(session=Session(Response(200, live), Response(500))).playlist_state(
            "p.vMO553AsgYAK13q"
        )


def test_in_library_ids_batches_and_reads_the_relationship():
    body = {
        "data": [
            {"id": "1", "relationships": {"library": {"data": [{"id": "i.1"}]}}},
            {"id": "2", "relationships": {"library": {"data": []}}},
        ]
    }
    session = Session(Response(200, body))
    assert AccountWriter(session=session).in_library_ids(["1", "2", "1"], "jp") == {"1"}
    assert session.calls[0][1]["params"] == {"ids": "1,2", "relate": "library"}
    assert hashlib.sha256(PNG).hexdigest()  # keeps the import honest


# --- opening a closed Music.app for a cover (2026-12-04) ----------------------------------------


class FakeMusic:
    """Music.app as the cover code sees it: running or not, in front or not."""

    def __init__(self, monkeypatch, running=False, in_front=False, opens=True, playing=False):
        self.running, self.in_front, self.opens, self.playing = running, in_front, opens, playing
        self.opened, self.scripts = 0, []
        self.quitting = 0
        monkeypatch.setattr(artwork.local, "music_running", self.is_running)
        monkeypatch.setattr(artwork, "_open_hidden", self.open_hidden)
        monkeypatch.setattr(artwork, "_music_in_front", lambda: self.in_front)
        monkeypatch.setattr(artwork, "_run_script", self.run_script)
        monkeypatch.setattr(artwork.time, "sleep", lambda s: None)

    def is_running(self):
        if self.quitting:
            self.quitting -= 1
            self.running = self.quitting > 0
        return self.running

    def open_hidden(self):
        self.opened += 1
        self.running = self.running or self.opens
        return self.opens

    def run_script(self, script, *args):
        self.scripts.append("ready" if script == artwork.READY_SCRIPT else
                            "quit" if script == artwork.QUIT_SCRIPT else "cover")  # fmt: skip
        if script == artwork.READY_SCRIPT:
            return "13"
        if script == artwork.QUIT_SCRIPT:
            if self.playing:
                return "LEFT_OPEN"
            self.quitting = 3  # gone only after a few looks, like the real app
            return "QUIT"
        return "ATTEMPTED"


def test_a_session_opens_a_closed_music_app_once_and_quits_it_afterwards(png, monkeypatch):
    music = FakeMusic(monkeypatch)
    with artwork.music_session(open_music=True) as session:
        assert artwork.apply("通勤电台｜x", png) == "ATTEMPTED"
        assert artwork.apply("午休电台｜y", png) == "ATTEMPTED"
    assert music.opened == 1 and session["closed"] == "quit"
    assert not music.running and music.quitting == 0  # waited until it was really gone
    assert music.scripts == ["ready", "cover", "cover", "quit"]


def test_music_is_not_opened_without_a_session_or_when_not_allowed(png, monkeypatch):
    music = FakeMusic(monkeypatch)
    assert artwork.apply("通勤电台｜x", png) == "MUSIC_NOT_RUNNING"
    with artwork.music_session(open_music=False) as session:
        assert artwork.apply("通勤电台｜x", png) == "MUSIC_NOT_RUNNING"
    assert music.opened == 0 and music.scripts == [] and session["closed"] == "not_opened"


def test_a_session_that_found_music_open_leaves_it_open(png, monkeypatch):
    music = FakeMusic(monkeypatch, running=True)
    with artwork.music_session(open_music=True) as session:
        assert artwork.apply("通勤电台｜x", png) == "ATTEMPTED"
    assert music.opened == 0 and music.running and "quit" not in music.scripts
    assert session["closed"] == "not_opened"


@pytest.mark.parametrize(
    "case, expected", [("in_front", "left_open_in_front"), ("playing", "left_open")]
)
def test_music_the_user_turned_to_meanwhile_is_not_quit(png, monkeypatch, case, expected):
    music = FakeMusic(monkeypatch, **{case: True})
    with artwork.music_session(open_music=True) as session:
        artwork.apply("通勤电台｜x", png)
    assert session["closed"] == expected and music.running


def test_music_that_will_not_open_is_left_alone_for_a_while(png, monkeypatch):
    music = FakeMusic(monkeypatch, opens=False)
    told = []
    monkeypatch.setattr("applemusic_mcp.radio.health.notify", lambda *a: told.append(a))
    with artwork.music_session(open_music=True) as session:
        assert artwork.apply("通勤电台｜x", png) == "MUSIC_UNRESPONSIVE"
        assert artwork.apply("午休电台｜y", png) == "MUSIC_UNRESPONSIVE"
    assert music.opened == 1 and music.scripts == [] and session["closed"] == "left_unanswered"
    assert artwork.music_quiet() and len(told) == 1
    with artwork.music_session(open_music=True):  # the next run does not try again
        assert artwork.apply("通勤电台｜x", png) == "MUSIC_UNRESPONSIVE"
    assert music.opened == 1 and len(told) == 1


def test_a_music_app_that_does_not_answer_is_never_scripted_again(png, monkeypatch):
    music = FakeMusic(monkeypatch)
    monkeypatch.setattr("applemusic_mcp.radio.health.notify", lambda *a: None)
    answers = {artwork.READY_SCRIPT: "SCRIPT_TIMEOUT"}
    sent = []
    monkeypatch.setattr(
        artwork, "_run_script", lambda s, *a: sent.append(s) or answers.get(s, "ATTEMPTED")
    )
    with artwork.music_session(open_music=True) as session:
        assert artwork.apply("通勤电台｜x", png) == "MUSIC_UNRESPONSIVE"
    assert sent == [artwork.READY_SCRIPT]  # asked once; no cover, and above all no quit
    assert session["closed"] == "left_unanswered" and music.running
    sent.clear()
    assert artwork.apply("通勤电台｜x", png) == "MUSIC_UNRESPONSIVE" and sent == []


def test_a_cover_script_that_hangs_quiets_the_radio(png, monkeypatch):
    FakeMusic(monkeypatch, running=True)
    monkeypatch.setattr("applemusic_mcp.radio.health.notify", lambda *a: None)
    monkeypatch.setattr(artwork, "_run_script", lambda s, *a: "SCRIPT_TIMEOUT")
    assert artwork.apply("通勤电台｜x", png) == "MUSIC_UNRESPONSIVE"
    assert artwork.music_quiet()


def test_music_another_cover_run_is_using_is_not_quit(png, monkeypatch):
    import fcntl

    music = FakeMusic(monkeypatch)
    with artwork.music_session(open_music=True) as session:
        assert artwork.apply("通勤电台｜x", png) == "ATTEMPTED"
        other = open(artwork._lock_path(), "a")  # e.g. a scene cover run started meanwhile
        fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
    other.close()
    assert session["closed"] == "in_use_elsewhere" and music.running


def test_a_music_app_just_opened_gets_longer_to_learn_the_new_names(png, monkeypatch):
    FakeMusic(monkeypatch)
    monkeypatch.setattr(artwork, "QUIT_WAIT_SECONDS", 0)  # this fake never goes away
    answers = ["NOT_FOUND"] * 20 + ["ATTEMPTED"]
    monkeypatch.setattr(
        artwork,
        "_run_script",
        lambda s, *a: {artwork.READY_SCRIPT: "13", artwork.QUIT_SCRIPT: "QUIT"}.get(s)
        or answers.pop(0),
    )
    with artwork.music_session(open_music=True):
        assert artwork.apply("通勤电台｜x", png) == "ATTEMPTED"  # 9 tries would not do
    assert answers == []


LSAPPINFO_FRONT = "ASN:0x0-0x1001:\n"
LSAPPINFO_INFO = '"loginwindow" ASN:0x0-0x1001: (in front) \n    bundleID="com.apple.loginwindow"\n'


@pytest.mark.parametrize(
    "front, info, expected",
    [
        (LSAPPINFO_FRONT, LSAPPINFO_INFO, False),
        (LSAPPINFO_FRONT, LSAPPINFO_INFO.replace("com.apple.loginwindow", "com.apple.Music"), True),
        ("", "", True),  # cannot tell: treat as in use
        (LSAPPINFO_FRONT, "", True),
    ],
)
def test_the_front_app_is_read_from_its_asn(monkeypatch, front, info, expected):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        out = front if argv == ["lsappinfo", "front"] else info
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(artwork.subprocess, "run", run)
    assert artwork._music_in_front() is expected
    if front:
        assert calls[1] == ["lsappinfo", "info", "-only", "bundleid", "ASN:0x0-0x1001:"]


def test_retry_spacing_grows_and_stops(tmp_path, monkeypatch):
    import datetime as dt

    from applemusic_mcp.radio.store import Store

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    store, key = Store(), "edition:7"
    clock = {"now": dt.datetime(2026, 12, 4, 0, 0, tzinfo=dt.timezone.utc)}
    monkeypatch.setattr(artwork, "utcnow", lambda: clock["now"].strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert artwork.retry_due(store, key, clock["now"])
    artwork.note_try(store, key, "music_not_running")  # Music closed: not an attempt
    assert artwork.retry_due(store, key, clock["now"])
    waits = []
    for _ in range(artwork.RETRY_MAX):
        assert artwork.retry_due(store, key, clock["now"])
        artwork.note_try(store, key, "not_found")
        start = clock["now"]
        while not artwork.retry_due(store, key, clock["now"]) and clock[
            "now"
        ] - start < dt.timedelta(
            days=1
        ):  # noqa: E501
            clock["now"] += dt.timedelta(minutes=5)
        waits.append(int((clock["now"] - start).total_seconds() // 60))
    assert waits[:5] == [15, 30, 60, 120, 240] and not artwork.retry_due(store, key, clock["now"])
    artwork.note_try(store, key, "verified")  # done: the counter goes
    assert artwork.retry_due(store, key, clock["now"])
    artwork.note_try(store, key, "not_found")
    artwork.forget_tries(store, "edition:", keep=set())
    assert store.get_meta("cover_tries:edition:7") is None
