"""Songs from outside the library: which way they came in, and what became of them.

Every song the radio airs that was not in the listener's library came by a *route*:
a new release by an artist they play (``latest_release``), a well-known song of
such an artist (``artist_top``) or of an artist the catalog lists as similar
(``similar_artist``), a song Last.fm's listeners play alongside one the listener
loves (``lastfm_similar``), or one the DJ thought of and looked up itself
(``dj_search``). The edition keeps which (``run_info["offered"]``, see
``dj.offer_log``); for editions made before that was kept, the route is whatever
the candidate table still says, or ``unknown``.

Two things are asked of every such song, once, at its first airing:

*heard* — while the edition was on air, on the stretch the listener went through
in order, was it played or passed over? The same label ``taste eval`` uses
(``taste.evaluate``); a song outside that stretch has no answer.

*kept* (``KEPT_RULE``) — did it stay? In the ``KEEP_DAYS`` after the edition left
its playlist the listener played it at least ``KEEP_PLAYS`` more times, or starred
or loved it. "Heard once" costs nothing; this is the one that says the song was to
their taste. It is only final once those days have passed (*settled*); before that
a song can be kept already but not yet given up on. A later edition playing the
song again counts as a play like any other — the history cannot tell who pressed
play.

``summary`` counts both per route. The report holds route names and numbers only:
no song, artist, edition or date.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Optional

from . import dj_server, editions, report
from .store import iso, utcnow
from .taste import evaluate
from .taste.history import History, Song

SCHEMA = "discovery-report/1"
KEPT_RULE = "replayed-or-loved/1"
KEEP_DAYS = 30
KEEP_PLAYS = 2
MIN_FOR_A_RATE = 5  # fewer answers than this and a share is not worth printing
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
ROUTE_OF_CODE = {
    **{code: source for source, code in dj_server.SOURCE_CODES.items()},
    "search": "dj_search",
    "d?": "unknown",
}


def routes_of(edition: dict) -> dict:
    """Catalog id -> route, for the songs of an edition that came from outside the
    library as far as the edition itself recorded. Empty for an edition that kept
    no record."""
    offered = (edition.get("run_info") or {}).get("offered") or {}
    picked = str(offered.get("picked") or "").split()
    ids = [str(x) for x in edition.get("track_ids") or []]
    if len(picked) != len(ids):
        return {}
    return {i: ROUTE_OF_CODE[code] for i, code in zip(ids, picked) if code in ROUTE_OF_CODE}


def _cut(edition: dict) -> Optional[str]:
    stamps = [s for s in (iso(edition.get("created_at")), iso(edition.get("published_at"))) if s]
    return min(stamps) if stamps else None


def _later(stamp: str, days: int) -> str:
    return (dt.datetime.strptime(stamp, _FORMAT) + dt.timedelta(days=days)).strftime(_FORMAT)


def outcomes(store, now: Optional[str] = None, history: Optional[History] = None) -> list:
    """One row per song first aired from outside the library, oldest first:
    ``{"edition", "song", "route", "heard", "kept", "settled"}``. ``heard`` is 1, 0
    or None (no answer); ``kept`` True, False or None (the edition is still on
    air). ``store`` is only read."""
    now = now or utcnow()
    history = history or History.load(store)
    with store.read() as db:
        ids = [
            r[0]
            for r in db.execute(
                "SELECT id FROM editions WHERE published_at IS NOT NULL AND status IN "
                f"({','.join('?' for _ in report.ON_AIR)}) ORDER BY published_at, id",
                report.ON_AIR,
            )
        ]
        still_listed = {
            str(r[0]): r[1] for r in db.execute("SELECT catalog_id, source FROM discovery_tracks")
        }
    labels = {case.edition: case.labels for case in evaluate.cases(store)[0]}
    rows, seen = [], set()
    for edition_id in ids:
        edition = editions.get(store, edition_id)
        times = report.on_air_times(store, edition) if edition else None
        cut = _cut(edition) if edition else None
        if not times or not cut:
            continue
        try:
            dt.datetime.strptime(cut, _FORMAT)
            off = iso(times[1]) if times[1] else None
            if off:
                dt.datetime.strptime(off, _FORMAT)
        except (TypeError, ValueError):
            continue
        recorded = routes_of(edition)
        before = history.as_of(cut)
        for catalog_id in dict.fromkeys(str(x) for x in edition["track_ids"]):
            song = history.songs.get(catalog_id, Song(catalog_id))
            facts = before.facts(song)
            if seen.intersection(facts.ids) or catalog_id in seen:
                continue
            if facts.in_library:
                continue
            seen.update(facts.ids)
            seen.add(catalog_id)
            route = recorded.get(catalog_id) or still_listed.get(catalog_id) or "unknown"
            if route not in ROUTE_OF_CODE.values():
                route = "unknown"
            kept = settled = None
            if off:
                end = min(_later(off, KEEP_DAYS), now)
                settled = _later(off, KEEP_DAYS) <= now
                after, left = history.as_of(end).facts(song), history.as_of(off).facts(song)
                kept = after.plays - left.plays >= KEEP_PLAYS or (after.loved and not facts.loved)
            rows.append(
                {
                    "edition": edition_id,
                    "song": catalog_id,
                    "route": route,
                    "heard": labels.get(edition_id, {}).get(catalog_id),
                    "kept": kept,
                    "settled": bool(settled),
                }
            )
    return rows


def _share(part: int, whole: int) -> Optional[float]:
    return round(part / whole, 3) if whole >= MIN_FOR_A_RATE else None


def summary(store, now: Optional[str] = None, history: Optional[History] = None) -> dict:
    """The report: per route, how many songs aired, were heard and were kept."""
    rows = outcomes(store, now, history)
    by_route: dict = defaultdict(list)
    for row in rows:
        by_route[row["route"]].append(row)

    def count(some: list) -> dict:
        answered = [r for r in some if r["heard"] is not None]
        settled = [r for r in some if r["settled"]]
        off_air = [r for r in some if r["kept"] is not None]
        heard, kept = sum(r["heard"] for r in answered), sum(1 for r in settled if r["kept"])
        return {
            "aired": len(some),
            "answered": len(answered),
            "heard": heard,
            "heard_share": _share(heard, len(answered)),
            "settled": len(settled),
            "kept": kept,
            "kept_share": _share(kept, len(settled)),
            "kept_so_far": sum(1 for r in off_air if r["kept"]),
            "still_watched": len(some) - len(settled),
        }

    return {
        "schema": SCHEMA,
        "heard": evaluate.LABEL_RULE,
        "kept": {"rule": KEPT_RULE, "days": KEEP_DAYS, "plays": KEEP_PLAYS},
        "min_for_a_share": MIN_FOR_A_RATE,
        "all": count(rows),
        "routes": {route: count(by_route[route]) for route in sorted(by_route)},
    }
