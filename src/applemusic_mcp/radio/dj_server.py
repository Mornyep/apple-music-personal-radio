"""The headless DJ's tool server: everything the DJ can do, and all of it read-only.

One server process serves one edition: the theme and date come from the
environment set by the wrapper, not from the model, so a run cannot wander off to
another show. There is no tool here that changes anything — the DJ hands in a
draft as its final answer and the wrapper decides what to do with it. (What the
tools do write is local bookkeeping: catalog details they looked up, and which
candidates a briefing offered — ``keep_offered``.)

What a tool returns has to FIT. The DJ's client hands a tool result on only up
to a limit (about 25,000 tokens); a longer one is replaced by an error, and the DJ
has no other way to read it. That is how the DJ came to work blind from
2026-11-12 to 2026-11-19: the briefing, pretty-printed, had grown to 60,000
characters. So every tool answers in compact text (``text``: lists of records
become one table), and the briefing is cut down to ``BRIEF_BUDGET`` if it ever
grows past it again (``fit``).
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
import re
from typing import Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import brief, config, feedback, focus, pool, report, rules, websync
from .store import Store, set_meta, utcnow
from .webclient import WebClient, WebError

mcp = FastMCP("Apple Music Radio DJ")
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
REQUEST_BUDGET = 40  # catalog requests one edition may spend
TOOLS = ("radio_brief", "radio_library", "radio_search", "radio_tracks", "radio_check")
# Characters of compact text a briefing may take. Measured 2026-11-19 with the real
# client (Claude Code 2.1.314) on a real briefing padded with more candidates:
# 30,000 / 36,000 / 42,000 / 48,000 characters arrived whole, 56,000 did not. A
# briefing is 22,000–26,000 today.
BRIEF_BUDGET = 36000
TABLES = (
    "记录的列表以表格给出：columns 是列名，rows 里每一行按同样的顺序是一条记录，"
    "null 表示没有这一项。"
)
_EXPAND = {
    "album": "/v1/catalog/{region}/albums/{id}/tracks",
    "playlist": "/v1/catalog/{region}/playlists/{id}/tracks",
    "artist": "/v1/catalog/{region}/artists/{id}/view/top-songs",
}
_state: dict = {}


def edition() -> tuple:
    """(store, config, theme key, day) for the edition this process serves."""
    theme = os.environ.get("APPLEMUSIC_RADIO_THEME", "")
    day = dt.date.fromisoformat(os.environ.get("APPLEMUSIC_RADIO_DATE", ""))
    settings = config.load()
    if theme not in settings["themes"]:
        raise ValueError("unknown theme")
    return Store(), settings, theme, day


def client() -> WebClient:
    if "client" not in _state:
        _state["client"] = WebClient(budget=REQUEST_BUDGET, pause=0.1)
    return _state["client"]


def _guard(work):
    try:
        return work()
    except WebError as exc:
        return {"status": "error", "code": exc.code}
    except Exception:
        return {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


def _tables(value):
    """The same data with every list of records as one table, so that a key is
    written once and not once per record."""
    if isinstance(value, dict):
        return {key: _tables(item) for key, item in value.items()}
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            columns = list(dict.fromkeys(key for item in value for key in item))
            return {
                "columns": columns,
                "rows": [[_tables(item.get(c)) for c in columns] for item in value],
            }
        return [_tables(item) for item in value]
    return value


def text(value) -> str:
    """What the DJ is actually sent: compact JSON, lists of records as tables."""
    return json.dumps(_tables(value), ensure_ascii=False, separators=(",", ":"), default=str)


LEFT_OUT = "简报太长，这么多首候选没有放进来；pool 之外，用 radio_library 和 radio_search 找歌。"


def fit(briefing: dict, budget: int = BRIEF_BUDGET) -> dict:
    """The briefing, with candidates taken out of the pool — evenly across its
    buckets — until its text fits the budget. ``pool.left_out`` says how many
    (``dj.produce`` keeps that number with the run and tells the owner): a
    briefing that had to be cut is a briefing somebody has to slim down."""
    tracks = (briefing.get("pool") or {}).get("tracks")
    if not isinstance(tracks, list) or len(text(briefing)) <= budget:
        return briefing
    kept, dropped = list(tracks), 0
    out = briefing
    while kept and len(text(out)) > budget:
        size = {}
        for entry in kept:
            size[entry.get("bucket")] = size.get(entry.get("bucket"), 0) + 1
        largest = max(size, key=size.get)
        last = max(n for n, entry in enumerate(kept) if entry.get("bucket") == largest)
        del kept[last]
        dropped += 1
        size[largest] -= 1
        pool_now = {
            **briefing["pool"],
            "size": len(kept),
            "buckets": {bucket: count for bucket, count in size.items() if count},
            "tracks": kept,
            "left_out": dropped,
            "left_out_meaning": LEFT_OUT,
        }
        out = {**briefing, "pool": pool_now}
    return out


CREDIT = 36  # characters of an artist credit that a briefing spells out


def _credit(artist):
    """A long credit line ("A, B, C & D") as its first name "等 n 位": a dozen voice
    actors per song, on a hundred songs, is a quarter of a briefing."""
    if not isinstance(artist, str) or len(artist) <= CREDIT:
        return artist
    names = re.split(r", | & ", artist)
    return f"{names[0]} 等 {len(names)} 位" if len(names) > 1 else artist[:CREDIT] + "…"


def _short_credits(songs: list) -> list:
    return [{**song, "artist": _credit(song.get("artist"))} for song in songs]


def briefing(store: Store, settings: dict, theme: str, day: dt.date) -> dict:
    """Exactly what ``radio_brief`` answers with (before it is turned into text):
    ``brief.build`` with long artist credits shortened, cut to the budget if need be."""
    built = brief.build(store, settings, theme, day)
    slim = {
        **built,
        "recent_editions": [
            {**edition, "tracks": _short_credits(edition["tracks"])}
            for edition in built["recent_editions"]
        ],
        # what the other shows already used today: titles are enough to steer clear
        "today_elsewhere": [
            {"id": song["id"], "name": song["name"]} for song in built["today_elsewhere"]
        ],
        "pool": {**built["pool"], "tracks": _short_credits(built["pool"]["tracks"])},
    }
    return fit({"tables": TABLES, **slim})


def served(**options):
    """Register a tool: the DJ gets its answer as compact text, while the function
    itself keeps returning plain data (which is what the tests look at)."""

    def register(fn):
        @functools.wraps(fn)
        def as_text(*args, **kwargs):
            return text(fn(*args, **kwargs))

        try:
            mcp.tool(structured_output=False, **options)(as_text)
        except TypeError:  # an older SDK without structured output sends text anyway
            mcp.tool(**options)(as_text)
        return fn

    return register


def exposure(store: Store, settings: dict) -> dict:
    """What the radio aired lately in any show; read once per run (and per database)."""
    key = ("exposure", str(store.path))
    if key not in _state:
        _state[key] = report.exposure(store, shows=settings["themes"])
    return _state[key]


def compact_songs(store: Store, songs: list, lately: Optional[dict] = None) -> list:
    """Catalog songs as the DJ sees them, with what is known locally about each:
    whether the library has the song (under this id or another), whether it is
    blocked, and — given ``lately`` (``exposure``) — when the radio last aired it."""
    songs = [
        s
        for s in songs
        if isinstance(s, dict) and s.get("type") == "songs" and s.get("id") and s.get("attributes")
    ]
    with store.tx() as db:
        websync.upsert_catalog(db, songs, utcnow())
        in_library = pool.library_ids(db)
        owned = pool.library_keys(db)
    blocks = feedback.load(store)["blocks"]
    out = []
    for song in songs:
        attrs = song["attributes"]
        record = pool.aired(lately, song["id"], attrs.get("name"), attrs.get("artistName"))
        out.append(
            {
                "id": str(song["id"]),
                "name": attrs.get("name"),
                "artist": attrs.get("artistName"),
                "album": attrs.get("albumName"),
                "locale": attrs.get("audioLocale"),
                "minutes": round((attrs.get("durationInMillis") or 0) / 60000, 1),
                "released": attrs.get("releaseDate"),
                "playable": bool(attrs.get("playParams")),
                "in_library": str(song["id"]) in in_library
                or feedback.track_key(attrs.get("name"), attrs.get("artistName")) in owned,
                "blocked": bool(
                    blocks.reason(song["id"], attrs.get("name"), attrs.get("artistName"))
                ),
                **pool.aired_facts(record),
            }
        )
    return out


# What the DJ was offered is kept with each edition it makes (``run_info["offered"]``),
# so that what it chose can later be weighed against what it had to choose from.
# Candidates are written as a code and their catalog id ("c1234", "dn5678"): library
# songs by bucket ...
BUCKET_CODES = {"current": "c", "steady": "s", "rediscover": "r", "fresh": "f", "other": "o"}
# ... and those from outside the library by where they were found ("d?": no longer known).
SOURCE_CODES = {
    "latest_release": "dn",
    "similar_artist": "ds",
    "artist_top": "dt",
    "lastfm_similar": "dl",
}


def offer_codes(store: Store, told: dict) -> dict:
    """The candidates of a briefing as it was sent (``briefing``, after ``fit``):
    catalog id -> code, in the order offered. Outside-the-library candidates name
    where they were found only in words, so the source is looked up here rather
    than added to what the DJ reads."""
    tracks = [t for t in (told.get("pool") or {}).get("tracks") or [] if t.get("id")]
    outside = [str(t["id"]) for t in tracks if t.get("bucket") == "discovery"]
    sources: dict = {}
    if outside:
        with store.read() as db:
            sources = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT catalog_id, source FROM discovery_tracks WHERE catalog_id IN "
                    f"({','.join('?' for _ in outside)})",
                    outside,
                )
            }
    codes: dict = {}
    for track in tracks:
        if track.get("bucket") == "discovery":
            code = SOURCE_CODES.get(sources.get(str(track["id"])), "d?")
        else:
            code = BUCKET_CODES.get(track.get("bucket"), "?")
        codes.setdefault(str(track["id"]), code)
    return codes


def _offered_key(theme: str, day: dt.date) -> str:
    return f"offered:{day.isoformat()}:{brief.brief_id(theme, day)}"


def keep_offered(store: Store, theme: str, day: dt.date, told: dict) -> None:
    """Note which candidates this briefing — the one the DJ is being sent — offered,
    under the edition's brief_id, for ``dj.produce`` to keep with the edition it
    accepts. The wrapper cannot rebuild it reliably: the pool moves with the clock
    (bucket edges are fractional days, cooling is counted in hours) and with every
    play the Mac records while the DJ works. Never at the cost of the briefing."""
    try:
        codes = offer_codes(store, told)
        with store.tx() as db:
            set_meta(db, _offered_key(theme, day), json.dumps(codes))
            db.execute(  # what no run came back for
                "DELETE FROM meta WHERE key LIKE 'offered:%' AND key < ?",
                (f"offered:{day - dt.timedelta(days=14)}",),
            )
    except Exception:
        pass


def take_offered(store: Store, theme: str, day: dt.date) -> Optional[dict]:
    """What ``keep_offered`` noted for this edition (None if nothing), and forget it."""
    try:
        key = _offered_key(theme, day)
        with store.tx() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            db.execute("DELETE FROM meta WHERE key=?", (key,))
        return json.loads(row[0]) if row else None
    except Exception:
        return None


@served(annotations=READ)
def radio_brief() -> dict:
    """Start here. Today's date, weather and occasions; the show, its voice and
    its rules; who the listener is; what this show played recently; and a pool of
    candidate songs with the facts behind each one. Lists of records come as
    tables: `columns` names the fields and every row of `rows` is one record.
    The briefing ends with `brief_id`; a result that stops before it is incomplete."""

    def work():
        store, settings, theme, day = edition()
        told = briefing(store, settings, theme, day)
        keep_offered(store, theme, day, told)
        return told

    return _guard(work)


@served(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
def radio_library(query: str, limit: int = 20) -> dict:
    """Search the listener's OWN library by song title, artist or album name
    (for example a series title to find its soundtrack). Most played first; songs
    with `resting` true — the radio aired them in the last days — come last and are
    not to be used. The result is a table (`columns`, `rows`)."""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 or not 1 <= limit <= 40:
        return {"status": "error", "code": "INVALID_INPUT"}

    def work():
        store, settings, _, _ = edition()
        lately = exposure(store, settings)
        return {"songs": pool.search_library(store, query, limit, exposure=lately)}

    return _guard(work)


@served(annotations=READ)
def radio_search(query: str, limit: int = 10) -> dict:
    """Search the Apple Music catalog for songs (title, artist, mood words …).
    A song with `resting` true was on the radio in the last days: do not use it.
    Table (`columns`, `rows`)."""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 or not 1 <= limit <= 15:
        return {"status": "error", "code": "INVALID_INPUT"}

    def work():
        store, settings, _, _ = edition()
        region = websync.storefront(store, client())
        body = client().get(
            f"/v1/catalog/{region}/search",
            {"term": query.strip(), "types": "songs", "limit": limit},
        )
        found = ((body.get("results") or {}).get("songs") or {}).get("data") or []
        return {"songs": compact_songs(store, found, exposure(store, settings))}

    return _guard(work)


@served(annotations=READ)
def radio_tracks(kind: str, item_id: str) -> dict:
    """List the songs of an album or playlist, or an artist's top songs.
    kind: "album" | "playlist" | "artist". Table (`columns`, `rows`)."""
    if kind not in _EXPAND or not re.fullmatch(r"[A-Za-z0-9.\-]{1,80}", str(item_id)):
        return {"status": "error", "code": "INVALID_INPUT"}

    def work():
        store, settings, _, _ = edition()
        region = websync.storefront(store, client())
        body = client().get(_EXPAND[kind].format(region=region, id=item_id), {"limit": 30})
        return {"songs": compact_songs(store, body.get("data") or [], exposure(store, settings))}

    return _guard(work)


@served(annotations=READ)
def radio_check(track_ids: list[str]) -> dict:
    """Check a draft before handing it in. `errors` must be empty; `warnings` are
    for you to weigh — but replace the songs a RECENTLY_AIRED warning names, and
    move the new songs NEW_IN_OPENING names out of the first three.
    Checks the same things the wrapper will check. Tables (`columns`, `rows`)."""
    if not isinstance(track_ids, list) or len(track_ids) > 100:
        return {"status": "error", "code": "INVALID_INPUT"}

    def work():
        store, settings, theme, day = edition()
        shortest, longest = brief.track_plan(store, theme, settings["themes"][theme])["allowed"]
        return rules.check_draft(
            store,
            client(),
            track_ids,
            min_tracks=shortest,
            max_tracks=longest,
            recent_ids=brief.recent_ids(store, theme, day),
            elsewhere_ids=brief.elsewhere_ids(store, settings, theme, day),
            exposure=exposure(store, settings),
            repeat_limit=settings.get("repeat_limit"),
            focus_entries=focus.active(store, day),
            focus_limit=settings.get("focus_limit"),
            new_share=settings.get("new_share"),
        )

    return _guard(work)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
