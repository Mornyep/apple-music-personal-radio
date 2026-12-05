"""Putting a cover on a managed playlist.

The web API cannot set playlist artwork (a PATCH with artwork is accepted and
ignored), but Music.app on the Mac can, and the picture then syncs to every
device. Verified on the live account 2026-11-10:

* ``set data of artwork 1 of <playlist> to <PNG data>`` works with PNG read as
  ``«class PNGf»`` — and ALWAYS reports "error 1", even when it worked. JPEG and
  the other spellings fail for real. So the script's result is ignored and
  success is established by reading the artwork back from the cloud and comparing
  it byte for byte with the file.

This is the only place that writes to Music.app, and it touches nothing but the
artwork of a playlist found by its exact, unique name.

Music.app has to be running for that. Inside ``with music_session(open_music=True)``
a closed Music.app is opened in the background (hidden, nothing played) the first
time a cover needs it, and quit again when the session ends — but only if this
session opened it, no other cover run is using it, nothing is playing or paused,
and it is not the app in front. Without a session, or with ``open_music=False``,
a closed Music.app is left closed and the cover waits (``MUSIC_NOT_RUNNING``).
The user asked for this on 2026-12-04 after every cover since 12-01 had missed a
closed Music.app.

A Music.app that does not answer (stuck behind a dialog, as on 2026-11-12, when
every further scripted call piled up behind it) is not scripted again for
QUIET_HOURS — not even to quit it — and the user is told once.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # Windows: there is no Music app to put a cover on either
    fcntl = None

import requests

from . import local
from .store import Store, default_dir, set_meta, utcnow

SCRIPT = """
on run argv
    set wanted to item 1 of argv
    set imagePath to item 2 of argv
    tell application "Music"
        set matches to (every user playlist whose name is wanted)
        if (count of matches) is 0 then return "NOT_FOUND"
        if (count of matches) > 1 then return "AMBIGUOUS"
        set pngBytes to (read (POSIX file imagePath) as «class PNGf»)
        try
            set data of artwork 1 of (item 1 of matches) to pngBytes
        end try
        return "ATTEMPTED"
    end tell
end run
"""
MAX_IMAGE_BYTES = 8_000_000
# Asked of a Music.app this session opened, before covers are tried on it: it
# answers once its library has loaded.
READY_SCRIPT = """
tell application "Music" to return (count of user playlists) as text
"""
# Quits Music.app only while nothing is playing or paused. Run only on an app this
# session opened itself, that answered, and that no other cover run is using.
QUIT_SCRIPT = """
tell application "Music"
    if player state is stopped then
        quit
        return "QUIT"
    end if
    return "LEFT_OPEN"
end tell
"""
OPEN_WAIT_SECONDS = 90
QUIT_WAIT_SECONDS = 20
QUIET_HOURS = 3
# A Music.app opened a moment ago still has to learn the playlists' new names from
# iCloud, so the first cover of such a session waits longer for its playlist.
COLD_NOT_FOUND_ATTEMPTS = 30

# Active sessions, innermost last.
_SESSIONS: list = []


def _run_script(script: str, *args: str) -> str:
    try:
        done = subprocess.run(
            ["osascript", "-", *args], input=script, capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        return "SCRIPT_TIMEOUT"
    return done.stdout.strip() if done.returncode == 0 else "SCRIPT_FAILED"


def _quiet_flag() -> Path:
    return default_dir() / "music-unresponsive"


def music_quiet() -> bool:
    """True for QUIET_HOURS after Music.app last failed to answer."""
    try:
        age = time.time() - _quiet_flag().stat().st_mtime
    except OSError:
        return False
    return age < QUIET_HOURS * 3600


def _mark_unresponsive() -> None:
    was_quiet = music_quiet()
    try:
        _quiet_flag().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _quiet_flag().touch()
    except OSError:
        return
    if not was_quiet:
        try:
            from . import health

            health.notify(
                health.TITLE,
                "「音乐」没有响应（可能停在一个对话框上），电台三小时内不再碰它。" "封面之后再补。",
            )
        except Exception:
            pass


def _open_hidden() -> bool:
    """Start Music.app in the background without bringing it forward."""
    try:
        done = subprocess.run(["open", "-g", "-j", "-a", "Music"], capture_output=True, timeout=30)
    except Exception:
        return False
    return done.returncode == 0


def _front_bundle_id() -> str:
    """Bundle id of the app in front, "" when it cannot be told. ``lsappinfo
    front`` names the front app's ASN; ``info`` then gives its record
    (``bundleID="com.apple.loginwindow"`` while the screen is locked)."""
    try:
        asn = subprocess.run(
            ["lsappinfo", "front"], capture_output=True, text=True, timeout=10
        ).stdout.strip()
        if not asn.startswith("ASN:"):
            return ""
        record = subprocess.run(
            ["lsappinfo", "info", "-only", "bundleid", asn],
            capture_output=True, text=True, timeout=10,
        ).stdout  # fmt: skip
    except Exception:
        return ""
    found = re.search(r'bundleID="([^"]+)"', record or "")
    return found.group(1) if found else ""


def _music_in_front() -> bool:
    """True when Music.app is the app in front — or when that cannot be told."""
    front = _front_bundle_id()
    return not front or front == "com.apple.Music"


def _wait_until_ready(deadline: float) -> bool:
    while time.monotonic() < deadline:
        if local.music_running():
            answer = _run_script(READY_SCRIPT)
            if answer.isdigit():
                return True
            if answer == "SCRIPT_TIMEOUT":
                return False  # it is there but does not answer: do not ask again
        time.sleep(3)
    return False


def _lock_path() -> Path:
    return default_dir() / "music.lock"


def _hold_shared(session: dict) -> None:
    """Register this run as using Music.app (a shared lock), so that another run
    that opened it does not quit it underneath. Waits briefly while a run holds
    the lock exclusively to quit it."""
    if session.get("lock") is not None or fcntl is None:
        return
    try:
        _lock_path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = open(_lock_path(), "a")
    except OSError:
        return
    deadline = time.monotonic() + 90
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            session["lock"] = handle
            return
        except OSError:
            if time.monotonic() > deadline:
                handle.close()
                return
            time.sleep(1)


def _ensure_running() -> str:
    """ "OK" once Music.app is running and may be scripted — opened in the
    background if the active session allows it (once per session). Otherwise
    MUSIC_NOT_RUNNING or MUSIC_UNRESPONSIVE."""
    if music_quiet():
        return "MUSIC_UNRESPONSIVE"
    session: Optional[dict] = _SESSIONS[-1] if _SESSIONS else None
    if session:
        _hold_shared(session)
    if local.music_running():
        return "OK"
    if not session or not session["open"] or session["opened"]:
        return "MUSIC_NOT_RUNNING"
    session["opened"] = True  # from here on, a running Music.app is ours to close
    if not _open_hidden() or not _wait_until_ready(time.monotonic() + OPEN_WAIT_SECONDS):
        session["failed"] = True
        _mark_unresponsive()
        return "MUSIC_UNRESPONSIVE"
    return "OK"


def _close_if_ours(session: dict) -> str:
    handle = session.pop("lock", None)
    try:
        if not session["opened"]:
            return "not_opened"
        if session["failed"] or music_quiet():
            return "left_unanswered"  # never script an app that does not answer
        if not local.music_running():
            return "already_closed"
        if handle is not None and fcntl is not None:
            try:  # another cover run still using it?
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return "in_use_elsewhere"
        if _music_in_front():
            return "left_open_in_front"
        answer = _run_script(QUIT_SCRIPT)
        if answer == "SCRIPT_TIMEOUT":
            _mark_unresponsive()
        elif answer == "QUIT":
            # "quit" returns before the app is gone. Anything that scripts Music.app
            # in that moment (the cleanup probe right after, found on the live Mac
            # 2026-12-04) sees it "running" and starts it again. Wait it out.
            deadline = time.monotonic() + QUIT_WAIT_SECONDS
            while local.music_running() and time.monotonic() < deadline:
                time.sleep(0.5)
        return answer.lower() or "script_failed"
    finally:
        if handle is not None:
            handle.close()


@contextlib.contextmanager
def music_session(open_music: bool = False):
    """Covers tried inside may open a closed Music.app (``open_music``); it is
    quit again at the end if this session opened it and it is idle. Yields the
    session record; its ``closed`` entry says what happened at the end."""
    session = {"open": bool(open_music), "opened": False, "failed": False, "found": False}
    _SESSIONS.append(session)
    try:
        yield session
    finally:
        _SESSIONS.remove(session)
        session["closed"] = _close_if_ours(session)


def _download(url: str) -> bytes:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (
        host.endswith(".apple.com") or host.endswith(".mzstatic.com")
    ):
        return b""
    response = requests.get(url, timeout=(5, 30), allow_redirects=False)  # a plain image, no tokens
    if response.status_code != 200 or len(response.content) > MAX_IMAGE_BYTES:
        return b""
    return response.content


def apply(playlist_name: str, png_path: Path, attempts: int = 9, wait: float = 10.0) -> str:
    """Ask Music.app to use the PNG as the playlist's artwork.

    A playlist renamed through the web API reaches the Mac some seconds later,
    so "not found" is retried for a while. Returns ATTEMPTED, MUSIC_NOT_RUNNING,
    MUSIC_UNRESPONSIVE, NOT_FOUND, AMBIGUOUS or SCRIPT_FAILED — ATTEMPTED is not
    yet success."""
    ready = _ensure_running()
    if ready != "OK":
        return ready
    session = _SESSIONS[-1] if _SESSIONS else None
    if session and session["opened"] and not session["found"]:
        attempts = max(attempts, COLD_NOT_FOUND_ATTEMPTS)
    outcome = "NOT_FOUND"
    for attempt in range(attempts):
        try:
            outcome = _run_script(SCRIPT, playlist_name, str(png_path)) or "SCRIPT_FAILED"
        except Exception:
            outcome = "SCRIPT_FAILED"
        if outcome == "SCRIPT_TIMEOUT":
            _mark_unresponsive()
            return "MUSIC_UNRESPONSIVE"
        if outcome != "NOT_FOUND" or attempt == attempts - 1:
            break
        time.sleep(wait)
    if session and outcome != "NOT_FOUND":
        session["found"] = True
    return outcome


def verify(writer, playlist_id: str, png_path: Path, attempts: int = 8, wait: float = 8.0) -> bool:
    """True once the playlist's cloud artwork is byte-identical to the file."""
    wanted = hashlib.sha256(Path(png_path).read_bytes()).hexdigest()
    for attempt in range(attempts):
        url = writer.playlist_state(playlist_id).get("artwork_url") or ""
        if "blobstore" in url:  # a custom picture; generated covers live on another host
            try:
                picture = _download(url.replace("{w}", "1200").replace("{h}", "1200"))
            except Exception:
                picture = b""
            if picture and hashlib.sha256(picture).hexdigest() == wanted:
                return True
        if attempt < attempts - 1:
            time.sleep(wait)
    return False


def set_cover(writer, playlist_id: str, playlist_name: str, png_path: Path, **timing) -> str:
    """Apply and verify. Returns "verified", "unverified", or the reason it was not tried."""
    outcome = apply(
        playlist_name, png_path, **{k: v for k, v in timing.items() if k in ("attempts", "wait")}
    )
    if outcome != "ATTEMPTED":
        return outcome.lower()
    return "verified" if verify(writer, playlist_id, png_path) else "unverified"


# Retrying a cover that did not arrive: after each real attempt (one that found
# Music.app running) wait 15, 30, 60, 120, then 240 minutes; give up after
# RETRY_MAX attempts. "Music.app closed" is not an attempt and costs nothing.
RETRY_MAX = 8
RETRY_FIRST_WAIT = dt.timedelta(minutes=15)
RETRY_LONGEST_WAIT = dt.timedelta(hours=4)
_TRIES = "cover_tries:"


def _tries(store: Store, key: str) -> dict:
    try:
        found = json.loads(store.get_meta(_TRIES + key) or "{}")
    except ValueError:
        found = {}
    return {"n": int(found.get("n") or 0), "last": found.get("last")}


def retry_due(store: Store, key: str, now: dt.datetime) -> bool:
    """Whether the cover identified by ``key`` may be tried again now."""
    tries = _tries(store, key)
    if tries["n"] >= RETRY_MAX:
        return False
    if not tries["last"]:
        return True
    last = dt.datetime.fromisoformat(tries["last"].replace("Z", "+00:00"))
    wait = min(RETRY_FIRST_WAIT * (2 ** max(0, tries["n"] - 1)), RETRY_LONGEST_WAIT)
    return now - last >= wait


def note_try(store: Store, key: str, status: str) -> None:
    """Count a real attempt; forget the key once the cover is on."""
    if status in ("music_not_running", "music_unresponsive"):
        return
    count = _tries(store, key)["n"] + 1
    with store.tx() as db:
        if status == "verified":
            db.execute("DELETE FROM meta WHERE key=?", (_TRIES + key,))
        else:
            set_meta(db, _TRIES + key, json.dumps({"n": count, "last": utcnow()}))


def forget_tries(store: Store, prefix: str, keep: set) -> None:
    """Drop retry counters under ``prefix`` whose key is not in ``keep``."""
    with store.tx() as db:
        for row in db.execute(
            "SELECT key FROM meta WHERE key LIKE ?", (_TRIES + prefix + "%",)
        ).fetchall():
            if row["key"][len(_TRIES) :] not in keep:
                db.execute("DELETE FROM meta WHERE key=?", (row["key"],))
