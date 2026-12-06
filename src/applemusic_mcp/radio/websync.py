"""Web layer: copy what the account's web session can read into the local database.

What the web API really returns (checked against a live account, 2026-11-10):

* recent played tracks — an ordered list, 30 per request, **no timestamps**; a
  play is inferred when a track reaches the head of the list between two polls
* Replay — per year: top songs (100), albums (15), artists (20) with play counts
  and first/last played; per month: albums and artists only (the month's song
  view repeats the year's list, so it is not stored); one summary per request
* recommendations — groups of playlists / albums / stations, not single songs
* heavy rotation — a handful of albums
* library songs — 100 per request, with the catalog id of each song

Every task is read-only towards the account.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
import re
import time
import unicodedata
from collections import Counter, defaultdict
from typing import Callable, Optional

from .store import Store, iso, set_meta, utcnow
from .webclient import WebClient, WebError

logger = logging.getLogger(__name__)

TASKS = (
    "recent",
    "replay",
    "recommendations",
    "heavy_rotation",
    "library",
    "discovery",
    "enrich",
    "lastfm",
)
INTERVALS = {
    "recent": 3600,
    "replay": 86400,
    "recommendations": 86400,
    "heavy_rotation": 86400,
    "library": 7 * 86400,
    "discovery": 86400,
    "enrich": 86400,
    "lastfm": 86400,
}
BUDGETS = {
    "recent": 2,
    "replay": 14,
    "recommendations": 4,
    "heavy_rotation": 2,
    "library": 60,
    "discovery": 48,
    "enrich": 6,
    "lastfm": 32,
}
BACKFILL_BUDGET = 90
RETRY_AFTER_FAILURE = 1800  # do not repeat a failing task more often than this
SESSION_PROBE_INTERVAL = 6 * 3600  # while the session is expired, check this rarely
THROTTLE_BACKOFF = 3600  # the web path's limit is a rolling 60-minute window
# A recent list that cannot be read against a previous poll younger than this was
# reshuffled by the API, not pushed down by plays: replacing all of it takes 30 new
# plays, two hours of nonstop listening at the median 3.9 minutes, and the busiest
# stretches on record (the Mac's counters, 11-10 to 12-04) held 26 plays in three
# hours and 31 in six. Polls are hourly, so only a sleeping Mac makes a longer gap.
RECENT_GAP = 6 * 3600
# This many songs coming back where they stood two polls ago is the list being
# restored after a glitch, not plays. One song alone is as likely a replay: on
# 11-19 the one song that came back had really been played again (the Mac heard it).
RESTORED_MIN = 2


def epoch(stamp: str) -> float:
    return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))


def stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


# --- shared pieces -------------------------------------------------------------


def storefront(store: Store, client: WebClient) -> str:
    cached = store.get_meta("storefront")
    if cached:
        return cached
    data = client.get("/v1/me/storefront").get("data") or []
    code = data[0].get("id") if len(data) == 1 and isinstance(data[0], dict) else None
    if not isinstance(code, str) or not re.fullmatch(r"[a-z]{2}", code):
        raise WebError("STOREFRONT_UNAVAILABLE")
    with store.tx() as db:
        set_meta(db, "storefront", code)
    return code


def upsert_catalog(db, songs: list, now: str) -> int:
    """Store catalog ``songs`` resources that carry attributes. Returns how many."""
    stored = 0
    for song in songs:
        if not isinstance(song, dict) or song.get("type") != "songs":
            continue
        attrs = song.get("attributes")
        if not song.get("id") or not isinstance(attrs, dict):
            continue
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, album, duration_ms, isrc, "
            "audio_locale, genres, release_date, content_rating, fetched_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(catalog_id) DO UPDATE SET "
            "name=excluded.name, artist=excluded.artist, album=excluded.album, "
            "duration_ms=excluded.duration_ms, isrc=excluded.isrc, "
            "audio_locale=excluded.audio_locale, genres=excluded.genres, "
            "release_date=excluded.release_date, content_rating=excluded.content_rating, "
            "fetched_at=excluded.fetched_at",
            (
                str(song["id"]),
                attrs.get("name"),
                attrs.get("artistName"),
                attrs.get("albumName"),
                attrs.get("durationInMillis"),
                attrs.get("isrc"),
                attrs.get("audioLocale"),
                json.dumps(attrs.get("genreNames") or [], ensure_ascii=False),
                attrs.get("releaseDate"),
                attrs.get("contentRating"),
                now,
            ),
        )
        stored += 1
    return stored


def resolve_catalog(store: Store, client: WebClient, ids: list) -> int:
    """Fetch catalog details for ids not yet in ``catalog_tracks`` (100 per request)."""
    with store.read() as db:
        known = {r[0] for r in db.execute("SELECT catalog_id FROM catalog_tracks")}
    missing = [i for i in dict.fromkeys(str(x) for x in ids) if i.isdigit() and i not in known]
    if not missing:
        return 0
    region = storefront(store, client)
    stored = 0
    for start in range(0, len(missing), 100):
        chunk = missing[start : start + 100]
        body = client.get(f"/v1/catalog/{region}/songs", {"ids": ",".join(chunk)})
        with store.tx() as db:
            stored += upsert_catalog(db, body.get("data") or [], utcnow())
    return stored


# --- recent played -------------------------------------------------------------


def new_at_head(previous: list, current: list) -> list:
    """Tracks that reached the head of the recent list since the previous poll.

    The list is most-recent-first, so playing something moves it to the front and
    leaves the rest in order. The smallest head whose removal turns ``previous``
    into the rest of ``current`` is therefore exactly what was played. A first
    poll (no previous list) is a baseline: nothing.

    The web list does not always behave like that. Songs drop out of the middle
    (deleted, or two entries of one song merged into one: the same id often sits
    in the list twice), and songs that were just beyond the end of the previous
    list move up into view. Read strictly, such a list explains itself only with
    a head that takes in songs nobody heard (78% of the events between 11-19 and
    12-04), or with no head at all. So the head is the smallest one below which
    the list is anchored on the previous one (``_anchored``); only a list that
    cannot be anchored at all comes back whole, and ``read_recent`` decides what
    that means."""
    return _read_head(previous, current)[0]


def _read_head(previous: list, current: list) -> tuple:
    """``new_at_head`` plus how the list was read: "baseline", "head" (the rest is
    exactly the previous list), "anchored" (the rest is the previous list with
    songs gone) or "unrecognised" (nothing to anchor on; everything returned).

    An exact rest is always anchored too, so the first size that anchors is never
    larger than the strict reading's. The strict head is larger only when an id
    sits in a list twice: it takes in one copy together with the songs above it
    (two entries merged, or a replay that left its old entry in place)."""
    if not previous:
        return [], "baseline"
    if not current:
        return [], "head"
    for size in range(len(current)):
        head, rest = current[:size], current[size:]
        if _anchored(previous, rest):
            taken = set(head)
            exact = rest == [x for x in previous if x not in taken][: len(rest)]
            return head, "head" if exact else "anchored"
    return list(current), "unrecognised"


def _anchored(previous: list, rest: list) -> bool:
    """Whether ``rest`` reads as the previous list with some songs gone, followed by
    songs that were beyond its end.

    A play always goes to the top, so below the anchor nothing new can appear
    except at the bottom, where songs past the previous list's end come into view
    as others drop out. Those are unknown songs, or an older entry of a song the
    list already shows: one copy more than the previous list held. That bottom
    may not outweigh the part that matches: one old song with a long unknown run
    under it is more likely a single replay after a long gap than a surviving
    stretch of the old list.

    A known song at the bottom is also an older entry coming into view when it
    cannot follow the song above it: its last place in the previous list is above
    that song's first place. (A merge that drops the NEWER copy of a replayed song
    leaves the count unchanged and brings the old copy back at the bottom; read
    as a surviving stretch, that recorded the whole rest of the list as plays.)"""
    held = Counter(previous)
    first: dict = {}
    last: dict = {}
    for place, song in enumerate(previous):
        first.setdefault(song, place)
        last[song] = place

    def beyond_end(size: int) -> bool:
        song = rest[size - 1]
        if rest[:size].count(song) > held[song]:
            return True
        above = rest[size - 2] if size >= 2 else None
        return above in first and song in last and last[song] < first[above]

    cut = len(rest)
    while cut and beyond_end(cut):
        cut -= 1
    kept, beyond = rest[:cut], rest[cut:]
    if not kept or len(kept) < len(beyond):
        return False
    remaining = iter(previous)
    return all(song in remaining for song in kept)  # in order; repeated ids are fine


def read_recent(previous: list, current: list, gap: float, before: Optional[list] = None) -> dict:
    """What one poll of the recent list means. ``previous`` is the last stored poll,
    ``gap`` the seconds since it, ``before`` the poll before that, if any.

    Returns ``plays`` (the songs to record) and ``reading``: how the list was read
    (see ``_read_head``), or "reshuffled" when it could not be read against a
    recent poll (no plays: the API reordered the list, see ``RECENT_GAP``), or
    "replaced" when it could not be read after a long gap (every song is a play,
    as before). ``restored`` counts songs that dropped out of ``previous`` and
    came back where they stood in ``before``; they are not plays."""
    plays, reading = _read_head(previous, current)
    if reading == "unrecognised":
        if gap < RECENT_GAP:
            return {"plays": [], "reading": "reshuffled"}
        return {"plays": plays, "reading": "replaced"}
    found = {"plays": plays, "reading": reading}
    if before and plays:
        # A play since ``previous`` is new against ``before`` too, so the head read
        # against ``before`` holds the plays and what lies below it is back in its
        # old place. That is a restoration only if songs there had really gone
        # missing from ``previous``: an album replayed in order also puts the list
        # back the way it was two polls ago, with every song present throughout.
        heard = len(new_at_head(before, current))
        back = [song for song in plays[heard:] if song not in previous]
        if len(back) >= RESTORED_MIN:
            found.update(plays=plays[:heard], restored=len(back))
    return found


def sync_recent(store: Store, client: WebClient) -> dict:
    body = client.get("/v1/me/recent/played/tracks", {"limit": 30})
    songs = [
        s
        for s in body.get("data") or []
        if isinstance(s, dict) and s.get("type") == "songs" and s.get("id")
    ]
    ids = [str(s["id"]) for s in songs]
    attrs = {str(s["id"]): s.get("attributes") or {} for s in songs}
    now = utcnow()
    with store.tx() as db:
        upsert_catalog(db, songs, now)
        last_two = db.execute(
            "SELECT fetched_at, catalog_ids FROM recent_polls ORDER BY id DESC LIMIT 2"
        ).fetchall()
        previous = last_two[0] if last_two else None
        poll_id = db.execute(
            "INSERT INTO recent_polls(fetched_at, catalog_ids) VALUES(?,?)", (now, json.dumps(ids))
        ).lastrowid
        found = (
            read_recent(
                json.loads(previous["catalog_ids"]),
                ids,
                epoch(now) - epoch(previous["fetched_at"]),
                json.loads(last_two[1]["catalog_ids"]) if len(last_two) > 1 else None,
            )
            if previous
            else {"plays": [], "reading": "baseline"}
        )
        fresh = found["plays"]
        for catalog_id in fresh:
            a = attrs[catalog_id]
            db.execute(
                "INSERT OR IGNORE INTO play_events(source, kind, catalog_id, name, artist, album, "
                "occurred_at, time_exact, window_start, window_end, count, dedupe_key) "
                "VALUES('recent_played','play',?,?,?,?,?,0,?,?,1,?)",
                (
                    catalog_id,
                    a.get("name"),
                    a.get("artistName"),
                    a.get("albumName"),
                    now,
                    previous["fetched_at"],
                    now,
                    f"recent:{poll_id}:{catalog_id}",
                ),
            )
        # Keep a month of polls; the derived events stay.
        db.execute(
            "DELETE FROM recent_polls WHERE fetched_at < ?", (stamp(epoch(now) - 30 * 86400),)
        )
    result = {"tracks": len(ids), "new_at_head": len(fresh), "baseline": previous is None}
    # The ordinary readings say nothing new; the others are worth seeing in the run log.
    if found["reading"] not in ("baseline", "head"):
        result["reading"] = found["reading"]
        log = logger.warning if found["reading"] == "reshuffled" else logger.info
        log("recent list read as %s (poll %s, %d plays)", found["reading"], poll_id, len(fresh))
    if found.get("restored"):
        result["restored"] = found["restored"]
        logger.info(
            "recent list: %d songs came back after a poll (poll %s)", found["restored"], poll_id
        )
    return result


# --- Replay ----------------------------------------------------------------------

_VIEWS = (("top-songs", "song"), ("top-albums", "album"), ("top-artists", "artist"))


def _summary_ids(client: WebClient, period: str, year: Optional[int] = None) -> list:
    params = {"period": period, "fields[music-summaries]": "period,year,month"}
    if year is not None:
        params["year"] = str(year)  # the search wants ``year=``; ``filter[year]=`` is refused
    data = client.get("/v1/me/music-summaries/search", params).get("data") or []
    return [x["id"] for x in data if isinstance(x, dict) and isinstance(x.get("id"), str)]


def _store_summary(db, item: dict, now: str) -> list:
    """Store one summary and its ranked items. Returns the song ids it mentions."""
    attrs = item.get("attributes") or {}
    summary_id, period, year = item.get("id"), attrs.get("period"), attrs.get("year")
    if not isinstance(summary_id, str) or period not in ("year", "month"):
        return []
    if not isinstance(year, int):
        return []
    db.execute(
        "INSERT INTO replay_summaries(summary_id, period, year, month, attributes, fetched_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(summary_id) DO UPDATE SET attributes=excluded.attributes, "
        "fetched_at=excluded.fetched_at",
        (summary_id, period, year, attrs.get("month"), json.dumps(attrs, ensure_ascii=False), now),
    )
    db.execute("DELETE FROM replay_items WHERE summary_id=?", (summary_id,))
    song_ids = []
    for view, kind in _VIEWS:
        if period == "month" and kind == "song":
            continue  # the month's song view is the year's list again
        entries = ((item.get("views") or {}).get(view) or {}).get("data") or []
        for rank, entry in enumerate(entries, 1):
            related = ((entry.get("relationships") or {}).get(kind) or {}).get("data") or []
            target = related[0] if related and isinstance(related[0], dict) else None
            if not target or not target.get("id"):
                continue
            target_attrs = target.get("attributes") or {}
            entry_attrs = entry.get("attributes") or {}
            db.execute(
                "INSERT OR REPLACE INTO replay_items(summary_id, kind, rank, item_id, name, "
                "artist, play_count, listen_minutes, first_played, last_played) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    summary_id,
                    kind,
                    rank,
                    str(target["id"]),
                    target_attrs.get("name"),
                    target_attrs.get("artistName"),
                    entry_attrs.get("playCount"),
                    entry_attrs.get("listenTimeInMinutes"),
                    iso(entry_attrs.get("firstPlayed")),
                    iso(entry_attrs.get("lastPlayed")),
                ),
            )
            if kind == "song":
                song_ids.append(str(target["id"]))
    return song_ids


def _month_key(summary_id: str) -> tuple:
    match = re.fullmatch(r"month-(\d{4})-(\d{1,2})", summary_id)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def sync_replay(store: Store, client: WebClient, backfill: bool = False) -> dict:
    """Refresh the current year and its two latest months; fetch older summaries
    that are not stored yet — all of them with ``backfill``, otherwise three per run."""
    years = sorted(
        (int(i[5:]) for i in _summary_ids(client, "year") if re.fullmatch(r"year-\d{4}", i)),
        reverse=True,
    )
    if not years:
        return {"summaries": 0, "items": 0}
    current = years[0]
    months = {}
    for year in years if backfill else [current]:
        found = [i for i in _summary_ids(client, "month", year) if _month_key(i)[0] == year]
        months[year] = sorted(found, key=_month_key)
    always = [f"year-{current}", *months[current][-2:]]
    with store.read() as db:
        have = {r[0] for r in db.execute("SELECT summary_id FROM replay_summaries")}
    older = [
        sid
        for year in years
        for sid in [f"year-{year}", *reversed(months.get(year, []))]
        if sid not in have and sid not in always
    ]
    targets = always + (older if backfill else older[:3])
    summaries = items = 0
    song_ids: list = []
    for summary_id in targets:
        views = (
            "top-songs,top-albums,top-artists"
            if summary_id.startswith("year-")
            else ("top-albums,top-artists")
        )
        try:
            body = client.get("/v1/me/music-summaries", {"ids": summary_id, "views": views})
        except WebError as exc:
            if exc.code == "HTTP_404":
                continue
            raise
        now = utcnow()
        with store.tx() as db:
            for item in body.get("data") or []:
                if isinstance(item, dict) and item.get("id") == summary_id:
                    song_ids += _store_summary(db, item, now)
                    summaries += 1
            items = db.execute("SELECT COUNT(*) FROM replay_items").fetchone()[0]
    resolved = resolve_catalog(store, client, song_ids)
    with store.tx() as db:
        db.execute(
            "UPDATE replay_items SET "
            "name=(SELECT name FROM catalog_tracks c WHERE c.catalog_id=replay_items.item_id), "
            "artist=(SELECT artist FROM catalog_tracks c WHERE c.catalog_id=replay_items.item_id) "
            "WHERE kind='song' AND name IS NULL"
        )
    return {"summaries": summaries, "items": items, "songs_resolved": resolved, "years": years}


# --- recommendations and heavy rotation -------------------------------------------


def _named(resource: dict) -> tuple:
    attrs = resource.get("attributes") or {}
    return attrs.get("name"), attrs.get("artistName") or attrs.get("curatorName")


def sync_recommendations(store: Store, client: WebClient, pages: int = 2) -> dict:
    groups: list = []
    offset = 0
    for _ in range(pages):
        body = client.get("/v1/me/recommendations", {"limit": 10, "offset": offset})
        page = [g for g in body.get("data") or [] if isinstance(g, dict) and g.get("id")]
        groups += page
        if not body.get("next") or not page:
            break
        offset += len(page)
    now = utcnow()
    today = now[:10]
    items = 0
    with store.tx() as db:
        db.execute("DELETE FROM recommendation_items WHERE fetched_on=?", (today,))
        for group_pos, group in enumerate(groups, 1):
            attrs = group.get("attributes") or {}
            title = (attrs.get("title") or {}).get("stringForDisplay")
            contents = ((group.get("relationships") or {}).get("contents") or {}).get("data") or []
            for position, content in enumerate(contents, 1):
                if not isinstance(content, dict) or not content.get("id"):
                    continue
                name, artist = _named(content)
                db.execute(
                    "INSERT OR REPLACE INTO recommendation_items(fetched_on, group_id, group_pos, "
                    "group_title, group_kind, next_update, position, item_type, item_id, name, "
                    "artist) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        today,
                        str(group["id"]),
                        group_pos,
                        title,
                        attrs.get("kind"),
                        iso(attrs.get("nextUpdateDate")),
                        position,
                        content.get("type"),
                        str(content["id"]),
                        name,
                        artist,
                    ),
                )
                items += 1
        db.execute(
            "DELETE FROM recommendation_items WHERE fetched_on < ?",
            (stamp(epoch(now) - 60 * 86400)[:10],),
        )
    return {"groups": len(groups), "items": items}


def sync_heavy_rotation(store: Store, client: WebClient) -> dict:
    body = client.get("/v1/me/history/heavy-rotation", {"limit": 10})
    entries = [e for e in body.get("data") or [] if isinstance(e, dict) and e.get("id")]
    now = utcnow()
    today = now[:10]
    with store.tx() as db:
        db.execute("DELETE FROM heavy_rotation WHERE fetched_on=?", (today,))
        for position, entry in enumerate(entries, 1):
            name, artist = _named(entry)
            db.execute(
                "INSERT OR REPLACE INTO heavy_rotation(fetched_on, position, item_type, item_id, "
                "name, artist) VALUES(?,?,?,?,?,?)",
                (today, position, entry.get("type"), str(entry["id"]), name, artist),
            )
        db.execute(
            "DELETE FROM heavy_rotation WHERE fetched_on < ?",
            (stamp(epoch(now) - 180 * 86400)[:10],),
        )
    return {"items": len(entries)}


# --- library and linking ----------------------------------------------------------


def _store_library(db, songs: list, now: str) -> int:
    stored = 0
    for song in songs:
        if not isinstance(song, dict) or not song.get("id"):
            continue
        attrs = song.get("attributes") or {}
        play = attrs.get("playParams") or {}
        db.execute(
            "INSERT INTO library_songs(library_id, catalog_id, purchased, name, artist, album, "
            "duration_ms, genres, release_date, first_seen, last_seen) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(library_id) DO UPDATE SET catalog_id=excluded.catalog_id, "
            "purchased=excluded.purchased, name=excluded.name, artist=excluded.artist, "
            "album=excluded.album, duration_ms=excluded.duration_ms, genres=excluded.genres, "
            "release_date=excluded.release_date, last_seen=excluded.last_seen, removed_at=NULL",
            (
                str(song["id"]),
                str(play["catalogId"]) if play.get("catalogId") else None,
                1 if play.get("purchasedId") else 0,
                attrs.get("name"),
                attrs.get("artistName"),
                attrs.get("albumName"),
                attrs.get("durationInMillis"),
                json.dumps(attrs.get("genreNames") or [], ensure_ascii=False),
                attrs.get("releaseDate"),
                now,
                now,
            ),
        )
        stored += 1
    return stored


def sync_library(store: Store, client: WebClient) -> dict:
    """Page through the cloud library. Songs that disappeared are flagged only after
    a complete pass, so an interrupted run can never mark the library as emptied."""
    now = utcnow()
    offset = stored = 0
    total = None
    complete = False
    try:
        while True:
            body = client.get("/v1/me/library/songs", {"limit": 100, "offset": offset})
            page = body.get("data") or []
            reported = (body.get("meta") or {}).get("total")
            total = reported if isinstance(reported, int) else total
            with store.tx() as db:
                stored += _store_library(db, page, now)
            offset += len(page)
            if not page or not body.get("next"):
                complete = True
                break
    finally:
        removed = 0
        if complete and (total is None or offset >= total):
            with store.tx() as db:
                removed = db.execute(
                    "UPDATE library_songs SET removed_at=? "
                    "WHERE last_seen < ? AND removed_at IS NULL",
                    (now, now),
                ).rowcount
    links = link_tracks(store)
    return {"songs": stored, "total": total, "removed": removed, "links": links}


def _norm(text: Optional[str]) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def link_tracks(store: Store) -> dict:
    """Match Music.app tracks to cloud-library songs (and so to catalog ids).

    Music.app exposes no store id, so the join is on normalised title + artist +
    album, falling back to title + artist with a duration within two seconds."""
    now = utcnow()
    counts = {"name_artist_album": 0, "name_artist_duration": 0, "unlinked": 0}
    with store.tx() as db:
        by_full, by_pair = defaultdict(list), defaultdict(list)
        for song in db.execute(
            "SELECT library_id, catalog_id, name, artist, album, duration_ms FROM library_songs "
            "WHERE removed_at IS NULL"
        ):
            pair = (_norm(song["name"]), _norm(song["artist"]))
            by_pair[pair].append(song)
            by_full[(*pair, _norm(song["album"]))].append(song)
        db.execute("DELETE FROM track_links")
        tracks = db.execute(
            "SELECT persistent_id, name, artist, album, duration_s FROM local_tracks "
            "WHERE removed_at IS NULL"
        ).fetchall()
        for track in tracks:
            length = track["duration_s"] or 0

            def gap(song, length=length):
                return abs((song["duration_ms"] or 0) / 1000 - length)

            pair = (_norm(track["name"]), _norm(track["artist"]))
            method = "name_artist_album"
            candidates = by_full.get((*pair, _norm(track["album"])))
            if not candidates:
                method = "name_artist_duration"
                candidates = [s for s in by_pair.get(pair, []) if gap(s) <= 2]
            if not candidates or not pair[0]:
                counts["unlinked"] += 1
                continue
            # Prefer a song that carries a catalog id, then the closest duration.
            best = min(candidates, key=lambda s: (s["catalog_id"] is None, gap(s)))
            if method == "name_artist_album":
                confidence = 1.0 if gap(best) <= 2 else 0.9
            else:
                confidence = 0.8
            db.execute(
                "INSERT OR REPLACE INTO track_links(persistent_id, library_id, catalog_id, method, "
                "confidence, linked_at) VALUES(?,?,?,?,?,?)",
                (
                    track["persistent_id"],
                    best["library_id"],
                    best["catalog_id"],
                    method,
                    confidence,
                    now,
                ),
            )
            counts[method] += 1
    return counts


# --- discovery and enrichment --------------------------------------------------------


def _rotate(items: list, count: int, day: int) -> list:
    """A different window of ``items`` each day, so the same few are not expanded daily."""
    if len(items) <= count:
        return items
    start = (day * count) % len(items)
    return (items + items)[start : start + count]


RELEASE_DAYS = 60  # a release older than this is not news any more
HEARD_MONTHS, HEARD_PER_MONTH = 3, 15
FAVOURITES, LOOKUPS = 20, 5  # all-time favourites to start from; id lookups per run
_ID = re.compile(r"[A-Za-z0-9.\-]+")


def _short(text, limit: int = 60) -> str:
    """One short line: names come from the catalog and end up in front of the DJ."""
    return " ".join(str(text or "").split())[:limit]


def _released_lately(value, now: str) -> bool:
    try:
        released = dt.date.fromisoformat(str(value))
    except ValueError:  # a bare year or year-month says too little
        return False
    return 0 <= (dt.date.fromtimestamp(epoch(now)) - released).days <= RELEASE_DAYS


def _listed(client: WebClient, path: str, params: Optional[dict] = None) -> list:
    """The items of a catalog listing; a listing that does not exist is empty."""
    try:
        body = client.get(path, params or {})
    except WebError as exc:
        if exc.code == "HTTP_404":
            return []
        raise
    return [x for x in body.get("data") or [] if isinstance(x, dict) and x.get("id")]


def _artists_in(items: list) -> list:
    return [
        (str(a["id"]), _short((a.get("attributes") or {}).get("name")))
        for a in items
        if a.get("type") == "artists" and _ID.fullmatch(str(a["id"]))
    ]


def seed_artists(store: Store, client: WebClient, region: str) -> list:
    """The artists discovery starts from, as ``[(catalog id, name)]``: the most heard
    of the last Replay months, then the all-time favourites of the library.

    The library only knows a favourite by its credit line ("A, B & C"), so the
    catalog is asked once who is behind its most played song; the answer is kept
    (``discovery_artist_ids``), and only a few are asked per run."""
    with store.read() as db:
        found: dict = {}
        for month in db.execute(
            "SELECT summary_id FROM replay_summaries WHERE period='month' "
            "ORDER BY year DESC, month DESC LIMIT ?",
            (HEARD_MONTHS,),
        ).fetchall():
            for r in db.execute(
                "SELECT item_id, name FROM replay_items WHERE summary_id=? AND kind='artist' "
                "ORDER BY rank LIMIT ?",
                (month[0], HEARD_PER_MONTH),
            ):
                if _ID.fullmatch(str(r["item_id"] or "")) and _short(r["name"]):
                    found.setdefault(str(r["item_id"]), _short(r["name"]))
        favourites = db.execute(
            "SELECT t.artist, SUM(t.played_count) AS plays, "
            "(SELECT l.catalog_id FROM local_tracks t2 JOIN track_links l USING(persistent_id) "
            " WHERE t2.artist = t.artist AND t2.removed_at IS NULL AND l.catalog_id IS NOT NULL "
            " ORDER BY t2.played_count DESC LIMIT 1) AS song "
            "FROM local_tracks t WHERE t.removed_at IS NULL AND COALESCE(t.artist, '') != '' "
            "GROUP BY t.artist HAVING plays > 0 ORDER BY plays DESC LIMIT ?",
            (FAVOURITES,),
        ).fetchall()
    try:
        behind = json.loads(store.get_meta("discovery_artist_ids") or "{}")
    except ValueError:
        behind = {}
    asked = 0
    for row in favourites:
        credit, song = row["artist"], str(row["song"] or "")
        if credit not in behind and asked < LOOKUPS and _ID.fullmatch(song):
            asked += 1
            behind[credit] = _artists_in(
                _listed(client, f"/v1/catalog/{region}/songs/{song}/artists")
            )
        for artist_id, name in behind.get(credit) or []:
            if name:
                found.setdefault(str(artist_id), name)
    if asked:
        with store.tx() as db:
            set_meta(db, "discovery_artist_ids", json.dumps(behind, ensure_ascii=False))
    return list(found.items())


def credited(name: str):
    """A pattern that finds this artist in a credit line ("A, B & C")."""
    return re.compile(r"(?:^|, |& )" + re.escape(name) + r"(?:$|,| &)")


def together(lines: list, artists: list) -> list:
    """Sort ``(key, name)`` artists into groups of those who mostly appear together
    in the credit ``lines``: two belong together when at least two songs credit
    both, and that is at least half of the songs of the one credited less. Groups
    come in the order of their first member."""
    on = {}
    for key, name in artists:  # which credit lines name this artist
        credit = credited(name)
        on[key] = {n for n, line in enumerate(lines) if name in line and credit.search(line)}
    leader = {key: key for key, _ in artists}

    def top(key):
        while leader[key] != key:
            key = leader[key]
        return key

    keys = [key for key, _ in artists]
    for n, a in enumerate(keys):
        for b in keys[n + 1 :]:
            shared = len(on[a] & on[b])
            if shared >= 2 and shared * 2 >= min(len(on[a]), len(on[b])):
                leader[top(b)] = top(a)
    groups: dict = {}
    for key, name in artists:
        groups.setdefault(top(key), []).append((key, name))
    return list(groups.values())


def seed_groups(store: Store, artists: list) -> list:
    """Artists who mostly appear together count once: the characters of one series,
    the composers of one game. Otherwise they would take most of the turns, and
    the artists "similar" to a character are the other characters. Returns groups
    of ``(id, name)`` in the order of their first member (see ``together``)."""
    with store.read() as db:
        lines = [r[0] for r in db.execute("SELECT artist FROM catalog_tracks WHERE artist != ''")]
    return together(lines, artists)


def sync_discovery(
    store: Store,
    client: WebClient,
    playlists: int = 0,
    albums: int = 0,
    artists: int = 2,
    seeds: int = 4,
    similar: int = 2,
    releases: int = 8,
) -> dict:
    """Find songs outside the library, starting from the artists the listener plays
    (``seed_artists``, grouped by ``seed_groups``): their best-known songs, the songs
    of artists the catalog lists as similar to them, and what they have just
    released. A different part of them is looked at each day.

    Apple's personal recommendations can be expanded as well (``playlists``,
    ``albums``) but are off: the listener finds them poor. These are candidates
    only; nothing is added anywhere."""
    region = storefront(store, client)
    now = utcnow()
    day = int(epoch(now) // 86400)
    with store.read() as db:
        latest = db.execute("SELECT MAX(fetched_on) FROM recommendation_items").fetchone()[0]

        def recommended(kind):
            return [
                (r["item_id"], r["name"])
                for r in db.execute(
                    "SELECT item_id, MIN(name) AS name FROM recommendation_items "
                    "WHERE fetched_on=? AND item_type=? GROUP BY item_id "
                    "ORDER BY MIN(group_pos), MIN(position)",
                    (latest, kind),
                )
            ]

        rec_playlists, rec_albums = recommended("playlists"), recommended("albums")
    heard = seed_artists(store, client, region)
    groups = seed_groups(store, heard)

    def in_turn(group: list) -> list:
        """A group's members, starting with the one whose day it is."""
        return group[day % len(group) :] + group[: day % len(group)]

    artist = f"/v1/catalog/{region}/artists"
    plan = (
        [
            ("recommendation_playlist", f"/v1/catalog/{region}/playlists/{i}/tracks", i, n)
            for i, n in _rotate(rec_playlists, playlists, day)
        ]
        + [
            ("recommendation_album", f"/v1/catalog/{region}/albums/{i}/tracks", i, n)
            for i, n in _rotate(rec_albums, albums, day)
        ]
        + [
            ("artist_top", f"{artist}/{i}/view/top-songs", i, f"常听的{n}，这首还没收")
            for i, n in (in_turn(group)[0] for group in _rotate(groups, artists, day))
        ]
    )
    known = {i for i, _ in heard}
    for group in _rotate(groups, seeds, day + 1) if seeds and similar else []:
        others, seed_name = [], ""
        for seed, seed_name in in_turn(group)[:2]:  # a second member, if the first has nobody new
            near = _listed(client, f"{artist}/{seed}/view/similar-artists", {"limit": 20})
            others = [a for a in _artists_in(near) if a[0] not in known]
            if others:
                break
        for i, n in _rotate(others, similar, day):
            known.add(i)  # two of the listener's artists may share a neighbour: ask once
            plan.append(
                ("similar_artist", f"{artist}/{i}/view/top-songs", i, f"和{seed_name}相近的{n}")
            )
    seen_albums = set()
    for who, name in _rotate(heard, releases, day):  # last, so that "new" wins a tie
        for album in _listed(client, f"{artist}/{who}/view/latest-release")[:1]:
            attrs = album.get("attributes") or {}
            if (
                album.get("type") == "albums"
                and str(album["id"]) not in seen_albums
                and not attrs.get("isPrerelease")
                and _released_lately(attrs.get("releaseDate"), now)
            ):
                seen_albums.add(str(album["id"]))
                plan.append(
                    (
                        "latest_release",
                        f"/v1/catalog/{region}/albums/{album['id']}/tracks",
                        str(album["id"]),
                        f"{name}的新作《{_short(attrs.get('name'), 40)}》",
                    )
                )
    limits = {"artist_top": 20, "similar_artist": 10}
    stored, by_source = 0, {}
    for source, path, ref, name in plan:
        if not _ID.fullmatch(str(ref)):
            continue
        try:
            body = client.get(path, {"limit": limits.get(source, 100)})
        except WebError as exc:
            if exc.code == "HTTP_404":
                continue
            raise
        songs = [
            s
            for s in body.get("data") or []
            if isinstance(s, dict)
            and s.get("type") == "songs"
            and s.get("id")
            and (s.get("attributes") or {}).get("playParams")
        ]
        with store.tx() as db:
            upsert_catalog(db, songs, now)
            for song in songs:
                db.execute(
                    "INSERT INTO discovery_tracks(catalog_id, source, source_ref, source_name, "
                    "first_seen, last_seen) VALUES(?,?,?,?,?,?) ON CONFLICT(catalog_id) DO UPDATE "
                    "SET source=excluded.source, source_ref=excluded.source_ref, "
                    "source_name=excluded.source_name, last_seen=excluded.last_seen",
                    (str(song["id"]), source, str(ref), name, now, now),
                )
                stored += 1
        by_source[source] = by_source.get(source, 0) + len(songs)
    with store.tx() as db:
        db.execute(
            "DELETE FROM discovery_tracks WHERE last_seen < ?", (stamp(epoch(now) - 30 * 86400),)
        )
        total = db.execute("SELECT COUNT(*) FROM discovery_tracks").fetchone()[0]
    return {
        "sources": len(plan),
        "songs_seen": stored,
        "by_source": by_source,
        "artists": len(heard),
        "artist_groups": len(groups),
        "discovery_tracks": total,
    }


def sync_enrich(store: Store, client: WebClient, limit: int = 500) -> dict:
    """Fetch catalog details (language, ISRC, genres) for library songs that lack them."""
    with store.read() as db:
        missing = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT s.catalog_id FROM library_songs s WHERE s.removed_at IS NULL "
                "AND s.catalog_id IS NOT NULL AND NOT EXISTS "
                "(SELECT 1 FROM catalog_tracks c WHERE c.catalog_id = s.catalog_id) LIMIT ?",
                (limit,),
            )
        ]
    return {"missing": len(missing), "resolved": resolve_catalog(store, client, missing)}


def _lastfm_on() -> bool:
    from . import lastfm

    return lastfm.api_key() is not None


def _lastfm(store: Store, client: WebClient) -> dict:
    """Songs Last.fm lists as similar to the listener's favourites (``lastfm``).
    Does nothing unless the owner has put a Last.fm API key in place."""
    from . import lastfm

    return lastfm.sync(store, client)


# --- running and scheduling ---------------------------------------------------------

_RUNNERS: dict[str, Callable] = {
    "recent": sync_recent,
    "replay": sync_replay,
    "recommendations": sync_recommendations,
    "heavy_rotation": sync_heavy_rotation,
    "library": sync_library,
    "discovery": sync_discovery,
    "enrich": sync_enrich,
    "lastfm": lambda store, client, **options: _lastfm(store, client),
}


def run_task(store: Store, task: str, client: Optional[WebClient] = None, **options) -> dict:
    """Run one sync task and record how it went. Never raises for a web failure:
    the outcome is a status code in the result and in ``sync_runs``."""
    if task not in _RUNNERS:
        raise ValueError(f"unknown task: {task}")
    if client is None:
        budget = BACKFILL_BUDGET if options.get("backfill") else BUDGETS[task]
        client = WebClient(budget=budget, pause=0.25)
    started = utcnow()
    try:
        result = _RUNNERS[task](store, client, **options)
        status = "ok"
    except WebError as exc:
        result, status = {}, exc.code
    except Exception as exc:  # a bug or a database problem must not stop the other tasks
        logger.exception("sync task %s failed", task)
        result, status = {}, f"INTERNAL_ERROR:{type(exc).__name__}"
    finished = utcnow()
    with store.tx() as db:
        db.execute(
            "INSERT INTO sync_runs(task, started_at, finished_at, status, requests, detail) "
            "VALUES(?,?,?,?,?,?)",
            (
                task,
                started,
                finished,
                status,
                client.requests,
                json.dumps(result, ensure_ascii=False),
            ),
        )
        if status == "THROTTLED":
            set_meta(db, "web_backoff_until", stamp(epoch(finished) + THROTTLE_BACKOFF))
        if status in ("SESSION_EXPIRED", "LOGIN_REQUIRED"):
            set_meta(db, "web_session", status)
            set_meta(db, "web_session_since", finished)
        elif status == "ok":
            set_meta(db, "web_session", "ok")
            set_meta(db, "web_last_ok", finished)
    return {"task": task, "status": status, "requests": client.requests, **result}


def due_tasks(store: Store, now: Optional[str] = None) -> list:
    """Which tasks should run now. Empty while backing off after a 429; while the
    session is expired only one cheap probe is allowed every few hours."""
    now_s = epoch(now) if now else time.time()
    backoff = store.get_meta("web_backoff_until")
    if backoff and epoch(backoff) > now_s:
        return []
    with store.read() as db:
        last_ok = {
            r["task"]: epoch(r["at"])
            for r in db.execute(
                "SELECT task, MAX(started_at) AS at FROM sync_runs WHERE status='ok' GROUP BY task"
            )
        }
        last_try = {
            r["task"]: epoch(r["at"])
            for r in db.execute("SELECT task, MAX(started_at) AS at FROM sync_runs GROUP BY task")
        }
    if store.get_meta("web_session", "ok") != "ok":
        probed = last_try.get("recent")
        return ["recent"] if probed is None or now_s - probed >= SESSION_PROBE_INTERVAL else []
    due = []
    for task in TASKS:
        if task == "lastfm" and not _lastfm_on():  # the owner has not turned it on
            continue
        if task in last_ok and now_s - last_ok[task] < INTERVALS[task]:
            continue
        if task in last_try and now_s - last_try[task] < RETRY_AFTER_FAILURE:
            if last_try[task] != last_ok.get(task):
                continue
        due.append(task)
    return due
