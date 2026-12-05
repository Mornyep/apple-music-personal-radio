"""Read-only questions about the listening database, shaped for a model to read.

Every answer says what it is based on, because the three sources mean different
things: Music.app counters are lifetime totals, events exist only from the day
collection started, and Replay is Apple's own summary.
"""

from __future__ import annotations

import json
import re
import time
from typing import Optional

from . import websync
from .store import Store

PERIOD = re.compile(r"latest|year-\d{4}|month-\d{4}-\d{1,2}")


def overview(store: Store) -> dict:
    with store.read() as db:

        def one(sql, *args):
            row = db.execute(sql, args).fetchone()
            return row[0] if row else None

        events = {
            f"{r['source']}/{r['kind']}": r["total"]
            for r in db.execute(
                "SELECT source, kind, SUM(count) AS total FROM play_events GROUP BY source, kind"
            )
        }
        return {
            "local": {
                "tracks": one("SELECT COUNT(*) FROM local_tracks WHERE removed_at IS NULL"),
                "lifetime_plays": one("SELECT SUM(played_count) FROM local_tracks"),
                "lifetime_skips": one("SELECT SUM(skipped_count) FROM local_tracks"),
                "favorited": one("SELECT SUM(favorited) FROM local_tracks"),
                "collecting_since": one("SELECT value FROM meta WHERE key='local_baseline_at'"),
                "last_collected": one("SELECT value FROM meta WHERE key='local_last_ok'"),
            },
            "web": {
                "session": one("SELECT value FROM meta WHERE key='web_session'") or "unknown",
                "last_ok": one("SELECT value FROM meta WHERE key='web_last_ok'"),
                "library_songs": one("SELECT COUNT(*) FROM library_songs WHERE removed_at IS NULL"),
                "replay_periods": [
                    r[0]
                    for r in db.execute(
                        "SELECT summary_id FROM replay_summaries ORDER BY year DESC, "
                        "COALESCE(month, 13) DESC"
                    )
                ],
            },
            "events_by_source": events,
            "notes": [
                "Lifetime counters come from Music.app on this Mac and include plays synced "
                "from other devices.",
                "Timed events exist only since collecting_since; before that only totals and "
                "Replay summaries are known.",
                "The same play can appear under both mac_delta and recent_played.",
            ],
        }


def top_tracks(store: Store, limit: int = 25) -> dict:
    with store.read() as db:
        rows = db.execute(
            "SELECT t.name, t.artist, t.album, t.played_count, t.played_date, t.skipped_count, "
            "t.favorited, t.disliked, t.date_added, l.catalog_id FROM local_tracks t "
            "LEFT JOIN track_links l USING(persistent_id) "
            "WHERE t.removed_at IS NULL AND t.played_count > 0 "
            "ORDER BY t.played_count DESC, t.played_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
        as_of = db.execute("SELECT value FROM meta WHERE key='local_last_ok'").fetchone()
    return {
        "basis": "Music.app lifetime play counters (all devices, as synced to this Mac)",
        "as_of": as_of[0] if as_of else None,
        "tracks": [
            {
                "name": r["name"],
                "artist": r["artist"],
                "album": r["album"],
                "plays": r["played_count"],
                "last_played": r["played_date"],
                "skips": r["skipped_count"],
                "favorited": bool(r["favorited"]),
                "disliked": bool(r["disliked"]),
                "added": r["date_added"],
                "catalog_id": r["catalog_id"],
            }
            for r in rows
        ],
    }


def recent_plays(store: Store, days: int = 7, limit: int = 50, now: Optional[str] = None) -> dict:
    since = websync.stamp((websync.epoch(now) if now else time.time()) - days * 86400)
    with store.read() as db:
        rows = db.execute(
            "SELECT e.occurred_at, e.time_exact, e.source, e.kind, e.count, e.name, e.artist, "
            "e.album, COALESCE(e.catalog_id, l.catalog_id) AS catalog_id FROM play_events e "
            "LEFT JOIN track_links l ON l.persistent_id = e.persistent_id "
            "WHERE e.occurred_at >= ? ORDER BY e.occurred_at DESC, e.id DESC LIMIT ?",
            (since, limit),
        ).fetchall()
        started = db.execute("SELECT value FROM meta WHERE key='local_baseline_at'").fetchone()
    return {
        "basis": "timed observations; time_exact=false means 'at or before this time, inside "
        "the collection window'",
        "collecting_since": started[0] if started else None,
        "since": since,
        "events": [
            {
                "at": r["occurred_at"],
                "time_exact": bool(r["time_exact"]),
                "source": r["source"],
                "kind": r["kind"],
                "count": r["count"],
                "name": r["name"],
                "artist": r["artist"],
                "album": r["album"],
                "catalog_id": r["catalog_id"],
            }
            for r in rows
        ],
    }


def replay(store: Store, period: str = "latest", limit: int = 20) -> dict:
    with store.read() as db:
        if period == "latest":
            row = db.execute(
                "SELECT * FROM replay_summaries WHERE period='year' ORDER BY year DESC LIMIT 1"
            ).fetchone()
        else:
            row = db.execute(
                "SELECT * FROM replay_summaries WHERE summary_id=?", (period,)
            ).fetchone()
        available = [
            r[0]
            for r in db.execute(
                "SELECT summary_id FROM replay_summaries "
                "ORDER BY year DESC, COALESCE(month, 13) DESC"
            )
        ]
        if row is None:
            return {"status": "error", "code": "PERIOD_NOT_STORED", "available": available}
        items: dict = {}
        for kind in ("song", "album", "artist"):
            items[kind + "s"] = [
                {
                    "rank": r["rank"],
                    "name": r["name"],
                    "artist": r["artist"],
                    "plays": r["play_count"],
                    "minutes": r["listen_minutes"],
                    "first_played": r["first_played"],
                    "last_played": r["last_played"],
                    "id": r["item_id"],
                }
                for r in db.execute(
                    "SELECT * FROM replay_items WHERE summary_id=? AND kind=? "
                    "ORDER BY rank LIMIT ?",
                    (row["summary_id"], kind, limit),
                )
            ]
    result = {
        "basis": "Apple Music Replay (Apple's own summary)",
        "period": row["summary_id"],
        "fetched_at": row["fetched_at"],
        "attributes": json.loads(row["attributes"] or "{}"),
        **items,
        "available": available,
    }
    if row["period"] == "month":
        result["note"] = "Apple gives per-month albums and artists only; songs exist per year."
    return result
