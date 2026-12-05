"""Mac-first MCP entry point with a deliberately bounded tool surface."""

import datetime as dt
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import sys
import time
from typing import Literal

from mcp.types import ToolAnnotations

from . import applescript as asc
from . import paths
from . import server as upstream
from .curation import Curation, CurationError
from .curation_api import AppleCurationAPI
from .radio import audio as radio_audio
from .radio import brief as radio_brief
from .radio import (
    cleanup,
    editions,
    feedback,
    focus,
    health,
    insights,
    pool,
    report,
    review,
    scene,
    websync,
)
from .radio import cli as radio_cli
from .radio import config as radio_config
from .radio.store import Store, set_meta
from .radio.webclient import WebClient, WebError
from .radio.writer import AccountWriter


def _remote_mode() -> bool:
    return os.getenv("APPLEMUSIC_RADIO_REMOTE", "") == "1"


def _build_server():
    """stdio by default. With APPLEMUSIC_RADIO_REMOTE=1 the same tools are served
    over HTTP on 127.0.0.1, and every request needs an OAuth token that was
    obtained with a pairing code (radio/remote.py, radio/remote_auth.py)."""
    if not _remote_mode():
        return upstream.FastMCP("Apple Music Assistant")
    from .radio import remote

    store = Store()
    extra = remote.options(radio_config.load(), store)
    server = upstream.FastMCP("Apple Music Assistant", **extra)
    remote.add_pairing_page(server, extra["auth_server_provider"], store)
    return server


mcp = _build_server()
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
LOCAL_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
LOCAL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


def service():
    return Curation(
        paths.data_dir() / "curation.sqlite3",
        AppleCurationAPI(os.getenv("APPLE_MUSIC_CURATION_RAIL", "official")),
        writes=os.getenv("APPLE_MUSIC_ENABLE_WRITES", "false").lower() == "true",
    )


def guarded(method, **kwargs):
    try:
        return getattr(service(), method)(**kwargs)
    except CurationError as exc:
        return {"status": "error", "code": str(exc)}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=READ)
def music_capabilities() -> dict:
    """Configuration only: does not claim login, automation permission, or live success."""
    return {
        "platform": "macOS",
        "native_available": asc.is_available(),
        "writes_enabled": os.getenv("APPLE_MUSIC_ENABLE_WRITES", "false").lower() == "true",
        "curation_rail": os.getenv("APPLE_MUSIC_CURATION_RAIL", "official"),
        "live_account_verified": False,
        "curation": "preview -> user approval -> create once -> exact ordered readback",
        "history_limit": "Recent items are not a complete timestamped listening history; "
        "music_insights reads the local database that accumulates one.",
        "privacy": "Credentials and audit stored locally; tool results reach the model in use.",
    }


@mcp.tool(annotations=READ)
def music_library(
    action: Literal[
        "search", "browse", "favorites", "recently_played", "recently_added"
    ] = "recently_played",
    query: str = "",
    limit: int = 25,
    offset: int = 0,
) -> str:
    """Read preference evidence. Missing data is unknown, not evidence of dislike."""
    if action not in {"search", "browse", "favorites", "recently_played", "recently_added"}:
        return "Error: read action required"
    if not 1 <= limit <= 100 or offset < 0:
        return "Error: limit 1..100 and nonnegative offset required"
    return upstream.library(action=action, query=query, limit=limit, offset=offset, format="json")


@mcp.tool(annotations=READ)
def music_catalog(
    action: Literal["search", "resolve", "song_details", "album_tracks"] = "search",
    query: str = "",
    tracks: str = "",
    isrcs: str = "",
    song_id: str = "",
    album: str = "",
    limit: int = 15,
) -> str:
    """Find songs, then resolve exact editions before planning; never write."""
    if action not in {"search", "resolve", "song_details", "album_tracks"} or not 1 <= limit <= 50:
        return "Error: unsupported read action or limit"
    if max(len(query), len(tracks), len(isrcs), len(song_id), len(album)) > 10000:
        return "Error: input too long"
    return upstream.catalog(
        action=action,
        query=query,
        tracks=tracks,
        isrcs=isrcs,
        song_id=song_id,
        album=album,
        limit=limit,
        max_tracks=25,
        format="json",
    )


@mcp.tool(annotations=READ)
def music_discover(
    action: Literal["recommendations", "heavy_rotation", "charts"] = "recommendations",
    limit: int = 25,
) -> str:
    """Apple recommendations are source material; Codex explains its own song choices."""
    if action not in {"recommendations", "heavy_rotation", "charts"} or not 1 <= limit <= 50:
        return "Error: unsupported read action or limit"
    return upstream.discover(action=action, limit=limit, format="json")


@mcp.tool(annotations=READ)
def music_playlists(playlist: str = "", limit: int = 50, offset: int = 0) -> str:
    """List playlists, or page through one playlist. Read errors are not empty-library proof."""
    if not 1 <= limit <= 100 or offset < 0:
        return "Error: invalid pagination"
    return upstream.playlist(
        action="tracks" if playlist else "list",
        playlist=playlist,
        limit=limit,
        offset=offset,
        format="json",
    )


@mcp.tool(annotations=LOCAL_READ)
def music_insights(
    action: Literal[
        "overview", "top_tracks", "recent_plays", "replay", "taste", "pool"
    ] = "overview",
    period: str = "latest",
    days: int = 7,
    limit: int = 25,
) -> dict:
    """Read the local listening database: no network, no Music.app, never writes.

    overview: what has been collected and since when. top_tracks: Music.app lifetime
    play counters. recent_plays: timed play/skip observations from the last `days`
    (they exist only since collection started). replay: Apple's Replay summary for
    `period` — "latest", "year-2026" or "month-2026-10" (months carry albums and
    artists only). taste: a profile of the listener (artists, genres, languages,
    monthly trend, skipped songs, their own feedback). pool: `limit` candidate songs
    for a playlist, each with the facts behind it; blocked songs are already left
    out. Each answer states its basis; absence of data is not dislike.
    """
    if action not in {"overview", "top_tracks", "recent_plays", "replay", "taste", "pool"}:
        return {"status": "error", "code": "INVALID_ACTION"}
    if not 1 <= limit <= 100 or not 1 <= days <= 365:
        return {"status": "error", "code": "INVALID_RANGE"}
    if not isinstance(period, str) or not insights.PERIOD.fullmatch(period):
        return {"status": "error", "code": "INVALID_PERIOD"}
    try:
        store = Store()
        if action == "top_tracks":
            return insights.top_tracks(store, limit)
        if action == "recent_plays":
            return insights.recent_plays(store, days, limit)
        if action == "replay":
            return insights.replay(store, period, limit)
        if action == "taste":
            return pool.taste(store)
        if action == "pool":
            return pool.candidate_pool(store, size=limit)
        return insights.overview(store)
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=LOCAL_READ)
def radio_editions(
    action: Literal["list", "show", "library_adds"] = "list",
    theme: str = "",
    date: str = "",
    limit: int = 12,
) -> dict:
    """The daily radio's editions, read from the local database.

    list: recent editions of every show (or of one `theme`), with status —
    "trial" means it exists only locally and Apple Music was not changed. show: one
    edition in full: title, opening line, every song in order with the DJ's reason
    for it, the day's weather and occasions, and how the run went. For an edition
    that was on air, each song also has `result` — starred, played, skipped or
    not_played while it was on the playlist (a play from anywhere counts;
    not_played mostly means the listener did not get that far) — and `report`
    has the counts, and `run`: how far the listener went through it in order
    (`first` and `last` position heard, and `holes`, the positions in between that
    were not played), or null when no three songs were heard in order. `theme` is a
    show key such as commute / lunch / evening / night / special; without `date`
    (YYYY-MM-DD) the latest edition is shown. Use show to
    answer "why was this song picked today" or "how did yesterday's show go".
    library_adds: songs that are in the library only because
    a radio playlist contained them and that are not settled yet, with how often
    and on how many days each was played since it arrived; what was kept or removed
    lately and why; and the rule by which that happens automatically.
    """
    if action not in {"list", "show", "library_adds"} or not 1 <= limit <= 50:
        return {"status": "error", "code": "INVALID_INPUT"}
    if not re.fullmatch(r"[a-z0-9_]{0,24}", theme) or not re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})?", date
    ):
        return {"status": "error", "code": "INVALID_INPUT"}
    try:
        store = Store()
        settings = radio_config.load()
        shows = {k: v["program"] for k, v in settings["themes"].items()}
        if action == "library_adds":
            return {
                "status": "ok",
                "songs": editions.pending_library_review(store),
                "settled_recently": cleanup.settled_recently(store),
                "rule": "Automatic. When a daily show moves on, the songs it brought in get 7 "
                "more days: a starred song stays, and so does one the user played on two "
                "different days since it arrived (`days_played`); what is left after the 7 days "
                "is removed from the library, heard or not. When the user deletes a "
                "scene playlist, or takes a song out of one, the songs it brought in are removed "
                "from the library within minutes, heard or not, unless starred. A song in one "
                "of the user's own playlists is never removed.",
            }
        if action == "list":
            return {
                "mode": settings["mode"],
                "shows": shows,
                "editions": radio_cli.edition_lines(store, theme, limit),
            }
        if theme not in shows:
            return {"status": "error", "code": "UNKNOWN_THEME", "shows": shows}
        found = editions.detail(store, theme, date or None)
        if found is None:
            return {"status": "error", "code": "NO_EDITION", "shows": shows}
        return {"mode": settings["mode"], "program": shows[theme], **report.annotate(store, found)}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=LOCAL)
def radio_focus(
    action: Literal["list", "add", "end", "confirm", "dismiss"] = "list",
    name: str = "",
    keywords: list[str] | None = None,
    note: str = "",
    until: str = "",
    focus_id: int = 0,
) -> dict:
    """What the listener is into or busy with right now — the radio gives it a
    few songs in every edition, ahead of general taste, until it ends.

    add: when the user says what they are currently doing or following (a
    collaboration event they take part in, a series, a trip, an exam today).
    `name` is the work or event; `keywords` are other names to search by (titles,
    abbreviations, theme-song or artist names); `until` is YYYY-MM-DD (default: a
    month; use today's date for a one-day thing). end: it is over. list: what is
    in effect, plus proposals waiting for the user. confirm / dismiss: answer a
    proposal (origin "scout"). Local only: Apple Music is not touched.
    """
    if action not in {"list", "add", "end", "confirm", "dismiss"}:
        return {"status": "error", "code": "INVALID_ACTION"}
    if len(name) > 200 or len(note) > 500 or len(keywords or []) > 20:
        return {"status": "error", "code": "INPUT_TOO_LONG"}
    try:
        store = Store()
        if action == "list":
            return {"status": "ok", "focus": focus.listing(store)}
        if action == "add":
            return focus.add(store, name, keywords=keywords or [], note=note, until=until or None)
        if not focus_id and not name.strip():
            return {"status": "error", "code": "NAME_OR_ID_REQUIRED"}
        handler = {"end": focus.end, "confirm": focus.confirm, "dismiss": focus.dismiss}[action]
        return handler(store, focus_id or None, name)
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=LOCAL_READ)
def radio_review(kind: Literal["week", "month"] = "week", date: str = "") -> dict:
    """Facts for a look back at a week (Monday to Sunday) or a month of listening:
    what was played most, new favourites, how it compares with the period before,
    what the radio aired and brought in, what the user said about songs. Read-only.

    Tell it to the user as the radio's DJ would — a short spoken summary, in the
    wording rules given under `writing` — and stay with these facts. `coverage`
    says how much of the period was actually recorded: day-by-day data starts when
    collection began, and days before that are unknown, not silent. `date`
    (YYYY-MM-DD) picks the period containing that day; default is the current one.
    `dashboard` is a page on this Mac with the long view (taste over the months).
    """
    if kind not in {"week", "month"} or not re.fullmatch(r"(\d{4}-\d{2}-\d{2})?", date):
        return {"status": "error", "code": "INVALID_INPUT"}
    try:
        store = Store()
        facts = review.summary(store, kind, date or None)
        page = radio_cli.refresh_dashboard(store)
        return {
            "status": "ok",
            **facts,
            "writing": radio_brief.SCENE_WRITING[:1] + radio_brief.SCENE_WRITING[3:],
            "dashboard": str(page) if page else None,
        }
    except ValueError:
        return {"status": "error", "code": "INVALID_INPUT"}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


def _scene_ids(song_ids) -> list | None:
    ids = [str(x) for x in song_ids or []]
    if len(ids) > 60 or any(not re.fullmatch(r"\d{1,20}", x) for x in ids):
        return None
    return ids


@mcp.tool(annotations=READ)
def radio_scene(
    action: Literal["brief", "check", "list"] = "brief",
    scene_text: str = "",
    minutes: int = 45,
    song_ids: list[str] | None = None,
    pace_min: int = 0,
    pace_max: int = 0,
    energy: Literal["any", "calm", "lively"] = "any",
) -> dict:
    """Prepare a playlist for a scene the user just described ("rainy day, writing
    at home"). Read-only; radio_scene_create makes the playlist.

    brief: everything needed to pick the songs — today (weekday, weather,
    occasions), what the user is into right now, their taste, a pool of candidates
    from their own library with listening facts, and the rules for the wording.
    You are the DJ: choose and order the songs yourself (music_library and
    music_catalog find more). check: validate catalog song ids before creating —
    errors must be empty; warnings are yours to weigh. list: scene playlists made
    so far.

    For a brief, when the scene calls for it: pace_min and pace_max (steps a
    minute, both or neither; about 100-135 for a walk, 150-180 for a run) keep the
    pool to songs whose measured beat can be stepped to at that pace; energy
    "calm" keeps it to songs whose loudness and note density, added up, come out
    low (focus, bedtime), "lively" to loud songs that are not calm. Songs that
    were not measured are left out of a filtered pool.
    """
    ids = _scene_ids(song_ids)
    if action not in {"brief", "check", "list"} or ids is None or not 10 <= minutes <= 180:
        return {"status": "error", "code": "INVALID_INPUT"}
    pace = (pace_min, pace_max) if pace_min or pace_max else None
    low, high = radio_audio.PACE_LIMITS
    if pace and not low <= pace_min < pace_max <= high:
        return {"status": "error", "code": "INVALID_INPUT"}
    if energy not in {"any", *radio_audio.ENERGIES}:
        return {"status": "error", "code": "INVALID_INPUT"}
    text = re.sub(r"\s+", " ", scene_text).strip()
    if len(text) > 200:
        return {"status": "error", "code": "INVALID_INPUT"}
    try:
        store = Store()
        if action == "list":
            return {"status": "ok", "playlists": scene.listing(store)}
        if action == "check":
            if not ids:
                return {"status": "error", "code": "SONG_IDS_REQUIRED"}
            return {"status": "ok", **scene.check(store, WebClient(budget=6), ids)}
        if not text:
            return {"status": "error", "code": "SCENE_REQUIRED"}
        briefing = radio_brief.scene(
            store,
            radio_config.load(),
            text,
            dt.date.today(),
            minutes,
            pace=pace,
            energy=None if energy == "any" else energy,
        )
        return {"status": "ok", **briefing}
    except WebError as exc:
        return {"status": "error", "code": exc.code}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=WRITE)
def radio_scene_create(
    title: str,
    song_ids: list[str],
    description: str = "",
    scene_text: str = "",
    look: Literal["auto", "cool", "warm", "night", "fresh", "vivid", "calm", "festive"] = "auto",
    motif: Literal["auto", "none", "snow", "tree"] = "auto",
) -> dict:
    """Create ONE new Apple Music playlist for the scene, with these songs in this
    order. Needs APPLE_MUSIC_ENABLE_WRITES=true. No confirmation step: the user
    asked for scene playlists to be made directly.

    Call it once the user asked for the playlist and radio_scene check is clean.
    It only ever creates a new playlist; it cannot change an existing one. Songs
    that were not in the library enter it (reported as added_to_library — tell the
    user). Follow the briefing's wording rules for title and description. The
    playlist gets a cover drawn for it a minute or two later: `look` picks the
    palette and `motif` a drawn figure (snow for winter, a tree for Christmas) —
    see `cover` in the briefing; auto goes by the words of the title and scene. A
    result of already_created means an identical request was just fulfilled.
    """
    ids = _scene_ids(song_ids)
    if ids is None or not ids or len(title) > 60 or len(description) > 300:
        return {"status": "error", "code": "INVALID_INPUT"}
    if look not in ("auto", *scene.LOOKS) or motif not in ("auto", "none", *scene.MOTIFS):
        return {"status": "error", "code": "INVALID_INPUT"}
    if not _writes_enabled():
        return {"status": "error", "code": "WRITES_DISABLED"}
    try:
        store = Store()
        outcome = scene.create(
            store,
            AccountWriter(budget=12, pause=0.2),
            radio_config.load(),
            title=title,
            description=description,
            song_ids=ids,
            scene=re.sub(r"\s+", " ", scene_text).strip(),
            look="" if look == "auto" else look,
            motif="" if motif == "auto" else motif,
        )
        if outcome.get("status") == "created":
            try:  # the playlist exists either way; a cover that could not start is retried later
                _spawn_scene_cover(outcome["playlist_id"])
            except Exception:
                outcome["cover"] = "not started yet; it will be retried"
        return outcome
    except WebError as exc:
        return {"status": "error", "code": exc.code}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


def _spawn_cli(*args: str) -> None:
    subprocess.Popen(
        [sys.executable, "-m", "applemusic_mcp.radio.cli", *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip


def _spawn_edition(theme: str) -> None:
    """Start one edition in the background; it takes about a minute."""
    _spawn_cli("edition", theme)


def _spawn_scene_cover(playlist_id: str) -> None:
    """Draw and upload a scene playlist's cover in the background: the new playlist
    has to reach Music.app on this Mac first, which can take a minute."""
    _spawn_cli("scene-cover", playlist_id)


CONFIRM_WINDOW = 600  # a preview can be confirmed for ten to twenty minutes


def _confirm_token(store: Store, action: str, payload: str, window: int | None = None) -> str:
    """Ties a confirmation to exactly what was previewed, for a short time. It
    cannot prove that a person said yes; it makes sure that what runs is what was
    shown, recently."""
    salt = store.get_meta("control_salt")
    if not salt:
        salt = secrets.token_hex(16)
        with store.tx() as db:
            set_meta(db, "control_salt", salt)
    window = int(time.time() // CONFIRM_WINDOW) if window is None else window
    return hashlib.sha256(f"{salt}|{action}|{payload}|{window}".encode()).hexdigest()[:16]


def _confirmed(store: Store, action: str, payload: str, given: str) -> bool:
    current = int(time.time() // CONFIRM_WINDOW)
    return bool(given) and any(
        hmac.compare_digest(_confirm_token(store, action, payload, window), given)
        for window in (current, current - 1)
    )


def _announce_remote(message: str) -> None:
    """A destructive action asked for through the remote entry shows up on the
    Mac's screen: the two-step confirmation happens in a chat this Mac cannot see."""
    if _remote_mode():
        health.notify("Apple Music 电台 · 远程操作", message)


def _on_air_with(store: Store, settings: dict, song_ids: list) -> dict:
    """Shows whose current playlist contains the songs: removing a library song
    also takes it out of every playlist (seen on the live account, 2026-11-10)."""
    found: dict = {}
    for theme, spec in settings["themes"].items():
        current = editions.on_air(store, theme)
        hits = [x for x in song_ids if current and x in {str(t) for t in current["track_ids"]}]
        if hits:
            found[spec["program"]] = hits
    return found


@mcp.tool(annotations=DESTRUCTIVE)
def radio_control(
    action: Literal["redo", "rollback", "library_keep", "library_remove"],
    theme: str = "",
    song_ids: list[str] | None = None,
    confirm_token: str = "",
) -> dict:
    """Steer the daily radio. Use only for what the user asked.

    redo: make a new edition of `theme` for today, in the background (look at it
    with radio_editions after about a minute); in live mode it replaces that
    show's playlist. rollback: put the show's playlist back to what it was before
    its latest edition (live mode only). library_keep / library_remove: settle
    songs from radio_editions(action="library_adds") by catalog id; nothing
    outside that list can be touched.

    rollback and library_remove take two calls. The first changes nothing and
    returns a preview with a confirm_token. Show the preview to the user, and call
    again with that token only after they said yes to exactly that.
    """
    actions = {"redo", "rollback", "library_keep", "library_remove"}
    if action not in actions or not re.fullmatch(r"[a-z0-9_]{0,24}", theme):
        return {"status": "error", "code": "INVALID_INPUT"}
    ids = list(dict.fromkeys(str(x) for x in song_ids or []))
    if len(ids) > 100 or any(not re.fullmatch(r"\d{1,20}", x) for x in ids):
        return {"status": "error", "code": "INVALID_INPUT"}
    if not re.fullmatch(r"[0-9a-f]{0,16}", confirm_token):
        return {"status": "error", "code": "INVALID_INPUT"}
    try:
        store = Store()
        settings = radio_config.load()
        if action == "library_keep":
            if not ids:
                return {"status": "error", "code": "SONG_IDS_REQUIRED"}
            return {"status": "ok", **editions.review_decide(store, None, ids, "keep")}
        if action == "library_remove":
            if not ids:
                return {"status": "error", "code": "SONG_IDS_REQUIRED"}
            if not _writes_enabled():
                return {"status": "error", "code": "WRITES_DISABLED"}
            pending = {s["catalog_id"]: s for s in editions.pending_library_review(store)}
            chosen = [x for x in ids if x in pending]
            outside = [x for x in ids if x not in pending]
            if not chosen:
                return {"status": "error", "code": "NOT_IN_REVIEW_LIST", "not_in_list": outside}
            payload = ",".join(sorted(chosen))
            if not _confirmed(store, action, payload, confirm_token):
                token = _confirm_token(store, action, payload)
                return {
                    "status": "needs_confirmation",
                    "will_remove_from_library": [
                        {k: pending[x][k] for k in ("catalog_id", "name", "artist", "plays_since")}
                        for x in chosen
                    ],
                    "not_in_list": outside,
                    "also_leaves_playlists": _on_air_with(store, settings, chosen),
                    "note": "a song removed from the library also disappears from every "
                    "playlist that contains it",
                    "confirm_token": token,
                }
            writer = AccountWriter(budget=len(chosen) + 2, pause=0.2)
            outcome = editions.review_decide(store, writer, chosen, "remove")
            _announce_remote(f"已从资料库移除 {len(outcome['done'])} 首电台带进来的歌")
            return {"status": "ok", **outcome}
        if theme not in settings["themes"]:
            return {"status": "error", "code": "UNKNOWN_THEME", "shows": sorted(settings["themes"])}
        live = settings["mode"] == "live"
        if action == "redo":
            if live and not _writes_enabled():
                return {"status": "error", "code": "WRITES_DISABLED"}
            if radio_cli.lock_held("dj"):
                return {"status": "busy", "note": "an edition is being made right now"}
            _spawn_edition(theme)
            return {"status": "started", "mode": settings["mode"], "look_with": "radio_editions"}
        if not live or not _writes_enabled():
            return {"status": "error", "code": "NOT_LIVE"}
        preview = editions.rollback_preview(store, theme)
        payload = f"{theme}|{preview['edition_id']}"
        if not _confirmed(store, action, payload, confirm_token):
            token = _confirm_token(store, action, payload)
            return {"status": "needs_confirmation", **preview, "confirm_token": token}
        writer = AccountWriter(budget=20, pause=0.2)
        done = editions.rollback(store, writer, settings, theme, preview["edition_id"])
        _announce_remote(f"{settings['themes'][theme]['program']}已回退到上一期")
        return {"status": "ok", **done}
    except editions.EditionError as exc:
        return {"status": "error", "code": exc.code}
    except WebError as exc:
        return {"status": "error", "code": exc.code}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


def _writes_enabled() -> bool:
    return os.getenv("APPLE_MUSIC_ENABLE_WRITES", "false").lower() == "true"


@mcp.tool(annotations=WRITE)
def music_feedback(
    action: Literal["love", "unlove", "block", "unblock", "list"],
    song_id: str = "",
    name: str = "",
    artist: str = "",
    scope: Literal["track", "artist"] = "track",
    now_playing: bool = False,
    note: str = "",
) -> dict:
    """Record what the user said about a song. Use only when the user said it.

    love: remembered locally and marked as a favourite in Apple Music (the star).
    block: kept out of the radio from now on — local only, Apple Music is not
    touched; scope="artist" blocks everything by that artist. unlove / unblock take
    a statement back. list: everything currently in effect.

    Identify the song by song_id (catalog id), by name (+ artist), or with
    now_playing=true for what Music.app is playing on this Mac. An ambiguous name
    returns candidates instead of guessing. Tell the user what was done and that
    it can be undone. No confirmation step: the user asked for these to be direct.
    """
    if action not in {"love", "unlove", "block", "unblock", "list"}:
        return {"status": "error", "code": "INVALID_ACTION"}
    if scope not in {"track", "artist"} or (scope == "artist" and action in {"love", "unlove"}):
        return {"status": "error", "code": "INVALID_SCOPE"}
    if max(len(song_id), len(name), len(artist), len(note)) > 500:
        return {"status": "error", "code": "INPUT_TOO_LONG"}
    try:
        store = Store()
        if action == "list":
            return {"status": "ok", "preferences": feedback.listing(store)}
        if now_playing:
            ok, current = asc.get_current_track()
            if not ok or not isinstance(current, dict) or not current.get("name"):
                return {"status": "error", "code": "NOTHING_PLAYING"}
            name, artist = current["name"], current.get("artist", "")
        if scope == "artist":
            if not artist.strip():
                return {"status": "error", "code": "ARTIST_REQUIRED"}
            song = {"catalog_id": None, "name": None, "artist": artist.strip()}
        else:
            found = feedback.find(store, catalog_id=song_id.strip(), name=name, artist=artist)
            if found["status"] == "found" and not found["song"].get("name") and song_id:
                # a catalog id we have never seen: fetch its name so other versions match too
                websync.resolve_catalog(store, WebClient(budget=3), [song_id.strip()])
                found = feedback.find(store, catalog_id=song_id.strip())
            if found["status"] == "ambiguous":
                return {"status": "ambiguous", "candidates": found["candidates"]}
            if found["status"] != "found":
                return {
                    "status": "error",
                    "code": "SONG_NOT_FOUND",
                    "hint": "find the catalog id with music_catalog, then pass song_id",
                }
            song = found["song"]
        if action == "block":
            return {"status": "ok", **feedback.block(store, song, scope, note)}
        if action == "unblock":
            return {"status": "ok", **feedback.unblock(store, song, scope)}
        writer = AccountWriter(budget=6) if _writes_enabled() and song.get("catalog_id") else None
        if action == "love":
            region = websync.storefront(store, writer) if writer else ""
            result = feedback.love(store, song, writer, region, note)
        else:
            result = feedback.unlove(store, song, writer)
        if writer is None:
            result["apple"] = "writes_disabled" if not _writes_enabled() else "no_catalog_id"
        return {"status": "ok", **result}
    except WebError as exc:
        return {"status": "error", "code": exc.code}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


@mcp.tool(annotations=LOCAL)
def music_plan_playlist(
    name: str, description: str, song_ids: list[str], idempotency_key: str
) -> dict:
    """Save a ten-minute preview with resolved song editions. Does not write Apple Music.

    For a playlist for a scene, mood, season or occasion ("rainy day", "winter
    evening", "something for the drive") use radio_scene and radio_scene_create
    instead: they follow the user's wording rules, draw a cover for the playlist
    and keep track of songs that enter the library. Use this tool when the user
    wants to approve an exact preview before anything is created.

    Show name, description, all tracks and sequence to the user. Obtain explicit
    approval for this preview before applying. Preserve the key across retries.
    """
    return guarded("plan", name=name, description=description, ids=song_ids, key=idempotency_key)


@mcp.tool(annotations=WRITE)
def music_apply_playlist(plan_id: str, approval_token: str, approved: bool = False) -> dict:
    """Apply only after user approval. Requires APPLE_MUSIC_ENABLE_WRITES=true.

    Never use a new key to recover unknown/applying/partial results. This token
    binds the preview; the tool cannot independently prove human consent.

    The new playlist is then looked after like a scene playlist: a cover is drawn
    for it within a minute or two, and songs that were not in the library before
    are reported as added_to_library — tell the user.
    """
    if approved is True:
        _before_apply(plan_id)
    result = guarded("apply", plan_id=plan_id, approval_token=approval_token, approved=approved)
    return _look_after(plan_id, result)


def _before_apply(plan_id: str) -> None:
    """For a plan that is about to create its playlist: note which of its songs the
    library already has, so that the songs the playlist brings in can be told
    apart afterwards. When the library cannot be asked that is noted too — then
    no song is put on the ledger. Does nothing for a plan that is not pending."""
    try:
        plan = service().status(plan_id)
        if plan["status"] != "pending":
            return
        ids = [str(t["id"]) for t in plan["preview"]["tracks"] if isinstance(t, dict)]
        store = Store()
    except Exception:
        return
    try:
        writer = AccountWriter(budget=4, pause=0.2)
        there = writer.in_library_ids(ids, websync.storefront(store, writer))
    except Exception:
        there = None
    try:
        scene.remember_library_before(store, plan_id, there)
    except Exception:
        pass


def _look_after(plan_id: str, result: dict) -> dict:
    """Hand a playlist these tools are seen to have created over to the radio, once:
    it gets a cover, and the songs it brought into the library go on the ledger.
    That can be the apply call itself or a later status / recheck, when the first
    answer was "unknown". Best effort — the playlist exists whether or not this
    works, and a hand-over that failed is tried again on the next look."""
    if result.get("status") not in {"succeeded", "partial_success"}:
        return result
    try:
        store = Store()
        noted, already_there = scene.library_before(store, plan_id)
        if not noted or not result.get("playlist_id"):
            return result
        preview = result["preview"]
        taken = scene.adopt(
            store,
            AccountWriter(budget=6, pause=0.2),
            playlist_id=result["playlist_id"],
            name=preview["request"]["name"],
            description=preview["request"].get("description") or "",
            tracks=[t for t in preview["tracks"] if isinstance(t, dict) and t.get("id")],
            already_there=already_there,
        )
        if taken.get("status") == "not_found":
            return result  # not visible yet: the note stays for the next look
        scene.forget_library_before(store, plan_id)
        if taken.get("status") != "adopted":
            return result
        extra = {"cover": "being made (appears on the playlist within a minute or two)"}
        if taken["library_known"]:
            extra["added_to_library"] = taken["added_to_library"]
        try:
            _spawn_scene_cover(result["playlist_id"])
        except Exception:
            extra["cover"] = "not started yet; it will be retried"
        return {**result, **extra}
    except Exception:
        return result


@mcp.tool(annotations=LOCAL)
def music_playlist_result(
    plan_id: str, action: Literal["status", "recheck", "cancel"] = "status"
) -> dict:
    """Inspect outcome, re-read a known result without writing Apple, or cancel a preview.

    A playlist that turns out to have been created after all (the apply answer was
    "unknown") is then looked after like any other: cover, and added_to_library.
    """
    if action not in {"status", "recheck", "cancel"}:
        return {"status": "error", "code": "INVALID_ACTION"}
    result = guarded(action, plan_id=plan_id)
    return result if action == "cancel" else _look_after(plan_id, result)


@mcp.tool(annotations=LOCAL)
def music_playback(
    action: Literal[
        "now_playing", "play", "pause", "stop", "next", "previous", "playlist", "track"
    ] = "now_playing",
    name: str = "",
    artist: str = "",
) -> dict:
    """Control local Music.app without library writes. Song/playlist must be in the local library.

    Playback commands may change audible output; use when requested. A native
    command returning success is not independent audible-playback verification.
    """
    commands = {
        "now_playing": asc.get_current_track,
        "play": asc.play,
        "pause": asc.pause,
        "stop": asc.stop,
        "next": asc.next_track,
        "previous": asc.previous_track,
    }
    if len(name) > 500 or len(artist) > 500:
        return {"status": "error", "code": "INPUT_TOO_LONG"}
    if action in commands:
        ok, result = commands[action]()
    elif action == "playlist" and name:
        ok, result = asc.play_playlist(name)
    elif action == "track" and name:
        ok, result = asc.play_track(name, artist or None)
    else:
        return {"status": "error", "code": "INVALID_PLAYBACK_ACTION"}
    return {
        "status": "command_returned" if ok else "error",
        "result": result,
        "via": "Music.app",
        "audible_playback_verified": False,
    }


@mcp.prompt()
def curate_music(occasion: str = "今晚散步", minutes: int = 45) -> str:
    return (
        f"为用户策划适合 {occasion}、约 {minutes} 分钟的 Apple Music 歌单。"
        "先读取有限的最近播放、收藏和 Apple 推荐；明确说明数据缺口，不能虚构听歌时间线。"
        "结合用户本次偏好选歌，解释整体顺序，不把全部私人记录复述出来。"
        "用曲库解析确认歌曲版本、艺人、时长和可用地区。最多50首，避免重复。"
        "调用 music_plan_playlist，展示完整预览和实际总时长，让用户确认后才 apply。"
        "严格按返回状态报告；unknown/partial_success 时只查询或 recheck，不重新建单。"
        "播放只在用户要求时进行，先等新歌单同步到 Mac 的 Music.app。"
    )


def main():
    if _remote_mode():
        from .radio import remote

        remote.serve(mcp)  # refuses to start unless this server was built with OAuth
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
