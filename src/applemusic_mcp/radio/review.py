"""Weekly and monthly listening reviews, and the long timeline behind the dashboard.

Everything here reads the local database only: no network, no AppleScript, no
writes. The answers are plain data (JSON-serialisable) for a tool to show and for
a DJ to turn into words.

Honesty rules the numbers follow:

* Day-by-day events exist only from the day collection started (or the earliest
  imported day). A day before that is "unknown", never "nothing played", and
  every review says how much of its period is actually covered.
* "New" means proven new: added to the library inside the period, or first played
  inside the period by a track whose Music.app counter shows no play from before
  collection started. ``library_songs.first_seen`` is when the web sync first saw
  a song, not when it was added, so it is never used for this.
* Listening time is estimated from plays x track length and labelled as such.
* Replay months carry albums and artists only; songs exist per year.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections import defaultdict
from typing import Iterable, Optional, Union

from . import feedback, pool, websync
from .store import Store

KINDS = ("week", "month")
TOP = 10
CHUNK = 500
STATUS_LABELS = {
    "trial": "试播",
    "ready": "待发布",
    "published": "已发布",
    "published_unverified": "已发布（未核对）",
    "rolled_back": "已撤回",
    "failed": "失败",
}

DateLike = Union[dt.date, str, None]


# --- periods ------------------------------------------------------------------------


def _as_date(value: DateLike, today: dt.date) -> dt.date:
    if value is None:
        return today
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError as exc:
            raise ValueError(f"invalid anchor date: {value!r}") from exc
    raise ValueError(f"invalid anchor date: {value!r}")


def period_bounds(kind: str, anchor: DateLike = None) -> tuple:
    """``(start, end, label)`` of the week (Monday to Sunday) or calendar month
    that contains ``anchor``. ``end`` is exclusive: the first day after the period."""
    day = _as_date(anchor, dt.date.today())
    if kind == "week":
        start = day - dt.timedelta(days=day.weekday())
        end = start + dt.timedelta(days=7)
        last = end - dt.timedelta(days=1)
        head = f"{start.year}年{start.month}月{start.day}日"
        tail = f"{last.month}月{last.day}日"
        label = f"{head}–{last.year}年{tail}" if start.year != last.year else f"{head}–{tail}"
        return start, end, label
    if kind == "month":
        start = day.replace(day=1)
        end = dt.date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        return start, end, f"{start.year}年{start.month}月"
    raise ValueError(f"kind must be one of {KINDS}: {kind!r}")


def _previous(kind: str, start: dt.date) -> tuple:
    return period_bounds(kind, start - dt.timedelta(days=1))


# --- helpers ------------------------------------------------------------------------


def _local_date(stamp: Optional[str]) -> Optional[dt.date]:
    if not stamp:
        return None
    try:
        return dt.date.fromtimestamp(websync.epoch(stamp[:19] + "Z"))
    except (ValueError, OverflowError):
        return None


def _chunks(items: list) -> Iterable[list]:
    for index in range(0, len(items), CHUNK):
        yield items[index : index + CHUNK]


def _marks(items: list) -> str:
    return ",".join("?" for _ in items)


def _replay_id(period: str, year: int, month: Optional[int] = None) -> str:
    # Stored ids are not zero-padded: "month-2024-1", "year-2026".
    return f"year-{year}" if period == "year" else f"month-{year}-{month}"


def _resolve(db, keys: list) -> dict:
    """Names for ``daily_plays.track_key`` values. A key is a catalog id or
    ``pid:<persistent id>``; the catalog, the cloud library, Music.app and finally
    the events' own names are asked in that order."""
    info = {k: {"name": None, "artist": None, "album": None, "duration_ms": None} for k in keys}

    def fill(key, name, artist, album, duration_ms):
        entry = info.get(key)
        if entry is None:
            return
        for field, value in (
            ("name", name),
            ("artist", artist),
            ("album", album),
            ("duration_ms", duration_ms),
        ):
            if entry[field] is None and value not in (None, ""):
                entry[field] = value

    catalog = [k for k in keys if not k.startswith("pid:")]
    pids = [k[4:] for k in keys if k.startswith("pid:")]
    for part in _chunks(catalog):
        for r in db.execute(
            f"SELECT catalog_id, name, artist, album, duration_ms FROM catalog_tracks "
            f"WHERE catalog_id IN ({_marks(part)}) ORDER BY catalog_id",
            part,
        ):
            fill(r[0], r[1], r[2], r[3], r[4])
        for r in db.execute(
            f"SELECT catalog_id, name, artist, album, duration_ms FROM library_songs "
            f"WHERE catalog_id IN ({_marks(part)}) "
            f"ORDER BY catalog_id, removed_at IS NOT NULL, library_id",
            part,
        ):
            fill(r[0], r[1], r[2], r[3], r[4])
        for r in db.execute(
            f"SELECT l.catalog_id, t.name, t.artist, t.album, t.duration_s FROM track_links l "
            f"JOIN local_tracks t USING(persistent_id) WHERE l.catalog_id IN ({_marks(part)}) "
            f"ORDER BY l.catalog_id, t.removed_at IS NOT NULL, t.persistent_id",
            part,
        ):
            fill(r[0], r[1], r[2], r[3], round(r[4] * 1000) if r[4] else None)
    for part in _chunks(pids):
        for r in db.execute(
            f"SELECT persistent_id, name, artist, album, duration_s FROM local_tracks "
            f"WHERE persistent_id IN ({_marks(part)}) ORDER BY persistent_id",
            part,
        ):
            fill("pid:" + r[0], r[1], r[2], r[3], round(r[4] * 1000) if r[4] else None)
    missing = [k for k, v in info.items() if v["name"] is None]
    for part in _chunks(missing):
        for r in db.execute(
            "SELECT k, name, artist, album FROM ("
            "SELECT COALESCE(e.catalog_id, l.catalog_id, 'pid:' || e.persistent_id) AS k, "
            "e.name, e.artist, e.album, e.occurred_at, e.id FROM play_events e "
            "LEFT JOIN track_links l ON l.persistent_id = e.persistent_id) "
            f"WHERE k IN ({_marks(part)}) ORDER BY k, occurred_at DESC, id DESC",
            part,
        ):
            fill(r[0], r[1], r[2], r[3], None)
    for key, entry in info.items():
        entry["catalog_id"] = None if key.startswith("pid:") else key
    return info


def _library_facts(db, keys: list) -> dict:
    """Per key: earliest ``date_added`` in Music.app, and how many plays its
    lifetime counters hold from before collection started (``None`` if unknown)."""
    rows = []
    catalog = [k for k in keys if not k.startswith("pid:")]
    pids = [k[4:] for k in keys if k.startswith("pid:")]
    sql = (
        "SELECT {key} AS k, t.persistent_id, t.date_added, t.played_count, "
        "COALESCE((SELECT SUM(count) FROM play_events p WHERE p.persistent_id=t.persistent_id "
        "AND p.source='mac_delta' AND p.kind='play'), 0) AS observed "
        "FROM local_tracks t {join} WHERE {where} ORDER BY 1, t.persistent_id"
    )
    for part in _chunks(catalog):
        rows += db.execute(
            sql.format(
                key="l.catalog_id",
                join="JOIN track_links l USING(persistent_id)",
                where=f"l.catalog_id IN ({_marks(part)})",
            ),
            part,
        ).fetchall()
    for part in _chunks(pids):
        rows += db.execute(
            sql.format(
                key="'pid:' || t.persistent_id",
                join="",
                where=f"t.persistent_id IN ({_marks(part)})",
            ),
            part,
        ).fetchall()
    facts: dict = {}
    for r in rows:
        entry = facts.setdefault(r["k"], {"added": None, "before_collection": 0})
        added = _local_date(r["date_added"])
        if added and (entry["added"] is None or added < entry["added"]):
            entry["added"] = added
        entry["before_collection"] += max((r["played_count"] or 0) - r["observed"], 0)
    return facts


# --- coverage -----------------------------------------------------------------------


def _data_start(db) -> dict:
    baseline = db.execute("SELECT value FROM meta WHERE key='local_baseline_at'").fetchone()
    baseline = baseline[0] if baseline else None
    first = db.execute("SELECT MIN(day) FROM daily_plays").fetchone()[0]
    baseline_day = _local_date(baseline)
    first_day = dt.date.fromisoformat(first) if first else None
    days = [d for d in (baseline_day, first_day) if d]
    start = min(days) if days else None
    partial = baseline_day is not None and start == baseline_day
    started_at = None
    if partial and baseline:
        started_at = dt.datetime.fromtimestamp(websync.epoch(baseline[:19] + "Z")).strftime("%H:%M")
        partial = started_at != "00:00"
    return {
        "collecting_since": baseline,
        "first_event_day": first_day,
        "data_from": start,
        "first_day_partial": partial,
        "first_day_from": started_at if partial else None,
    }


def _md(day: dt.date) -> str:
    return f"{day.month}月{day.day}日"


def _coverage(start: dt.date, end: dt.date, today: dt.date, data: dict) -> dict:
    data_from = data["data_from"]
    horizon = min(end, today + dt.timedelta(days=1))  # days after today have not happened
    period_days = (end - start).days
    in_progress = today < end
    if data_from is None or horizon <= start or data_from >= horizon:
        observed_from, observed = None, 0
        unknown_before = max((horizon - start).days, 0)
    else:
        observed_from = max(start, data_from)
        observed = (horizon - observed_from).days
        unknown_before = (observed_from - start).days
    first_partial = observed_from is not None and observed_from == data_from
    first_partial = first_partial and bool(data["first_day_partial"])
    if observed == 0:
        status = "none"
    elif unknown_before == 0 and not first_partial and not in_progress:
        status = "complete"
    else:
        status = "partial"
    notes = []
    if today < start:
        notes.append("这一期还没开始。")
    elif data_from is None:
        notes.append("还没有任何逐日播放记录：这一期的数字都是未知，不是没听歌。")
    elif data_from >= horizon:
        notes.append(f"逐日记录从{_md(data_from)}才开始，这一期完全没有逐日数据（不代表没听歌）。")
    elif unknown_before:
        notes.append(
            f"逐日记录从{_md(data_from)}才开始，本期前 {unknown_before} 天没有逐日数据"
            "（不代表没听歌）。"
        )
    if first_partial:
        notes.append(f"{_md(data_from)}只记录了 {data['first_day_from']} 之后的播放。")
    if start <= today < end:
        left = (end - today).days - 1
        notes.append(f"这一期还没结束，算到今天为止（还剩 {left} 天）。")
    return {
        "status": status,
        "complete": status == "complete",
        "in_progress": in_progress,
        "period_days": period_days,
        "observed_from": observed_from.isoformat() if observed_from else None,
        "observed_days": observed,
        "unknown_days_before_data": unknown_before,
        "first_day_partial": first_partial,
        "data_from": data_from.isoformat() if data_from else None,
        "first_event_day": data["first_event_day"].isoformat() if data["first_event_day"] else None,
        "collecting_since": data["collecting_since"],
        "note": "".join(notes) or "这一期的逐日记录是完整的。",
    }


# --- one period ---------------------------------------------------------------------


def _plays(db, start: dt.date, end: dt.date) -> dict:
    """Per track key: plays, skips and active days inside [start, end)."""
    out: dict = defaultdict(lambda: {"plays": 0, "skips": 0, "days": set()})
    for r in db.execute(
        "SELECT track_key, day, kind, n FROM daily_plays WHERE day >= ? AND day < ? "
        "ORDER BY track_key, day, kind",
        (start.isoformat(), end.isoformat()),
    ):
        entry = out[r["track_key"]]
        if r["kind"] == "play":
            entry["plays"] += r["n"]
            entry["days"].add(r["day"])
        elif r["kind"] == "skip":
            entry["skips"] += r["n"]
    return dict(out)


def _totals(per_track: dict, info: dict) -> dict:
    plays = sum(v["plays"] for v in per_track.values())
    known = sum(v["plays"] for k, v in per_track.items() if info[k]["duration_ms"])
    millis = sum(v["plays"] * (info[k]["duration_ms"] or 0) for k, v in per_track.items())
    days = set()
    for v in per_track.values():
        days |= v["days"]
    return {
        "plays": plays,
        "skips": sum(v["skips"] for v in per_track.values()),
        "songs": sum(1 for v in per_track.values() if v["plays"]),
        "active_days": len(days),
        "minutes_estimated": round(millis / 60000) if plays else 0,
        "minutes_basis": "播放次数 × 歌曲时长的估算，不是实际收听时长",
        "duration_known_share": round(known / plays, 3) if plays else None,
    }


def _artists(per_track: dict, info: dict) -> dict:
    counts: dict = defaultdict(int)
    for key, value in per_track.items():
        if value["plays"]:
            counts[info[key]["artist"] or "（未知歌手）"] += value["plays"]
    return dict(counts)


def _ranked_artists(counts: dict, limit: int = TOP) -> list:
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"artist": name, "plays": plays} for name, plays in ranked[:limit]]


def _song(key: str, entry: dict, info: dict) -> dict:
    meta = info[key]
    return {
        "track_key": key,
        "catalog_id": meta["catalog_id"],
        "name": meta["name"],
        "artist": meta["artist"],
        "album": meta["album"],
        "plays": entry["plays"],
        "skips": entry["skips"],
        "days": len(entry["days"]),
    }


def _period(db, kind: str, start: dt.date, end: dt.date, today: dt.date, data: dict) -> dict:
    per_track = _plays(db, start, end)
    info = _resolve(db, sorted(per_track))
    return {
        "per_track": per_track,
        "info": info,
        "coverage": _coverage(start, end, today, data),
        "totals": _totals(per_track, info),
        "artists": _artists(per_track, info),
    }


def _new_favourites(db, current: dict, start: dt.date, end: dt.date) -> list:
    played = {k: v for k, v in current["per_track"].items() if v["plays"]}
    if not played:
        return []
    keys = sorted(played)
    facts = _library_facts(db, keys)
    first_days = {}
    for part in _chunks(keys):
        for r in db.execute(
            f"SELECT track_key, MIN(day) FROM daily_plays WHERE kind='play' "
            f"AND track_key IN ({_marks(part)}) GROUP BY track_key ORDER BY track_key",
            part,
        ):
            first_days[r[0]] = dt.date.fromisoformat(r[1])
    out = []
    for key in keys:
        fact = facts.get(key)
        why = []
        if fact and fact["added"] and start <= fact["added"] < end:
            why.append("added_in_period")
        first = first_days.get(key)
        if fact and first and start <= first < end and fact["before_collection"] == 0:
            why.append("first_play_in_period")
        if not why:
            continue
        song = _song(key, played[key], current["info"])
        song["why"] = why
        song["added"] = fact["added"].isoformat() if fact and fact["added"] else None
        song["first_play"] = first.isoformat() if first else None
        out.append(song)
    out.sort(key=lambda s: (-s["plays"], s["first_play"] or "", s["track_key"]))
    return out[:TOP]


def _library_added(db, start: dt.date, end: dt.date) -> dict:
    rows = db.execute(
        "SELECT k, name, artist, added FROM ("
        "SELECT COALESCE(l.catalog_id, 'pid:' || t.persistent_id) AS k, MIN(t.name) AS name, "
        "MIN(t.artist) AS artist, MIN(t.date_added) AS added FROM local_tracks t "
        "LEFT JOIN track_links l USING(persistent_id) WHERE t.removed_at IS NULL "
        "AND t.date_added IS NOT NULL GROUP BY 1) "
        "WHERE date(added, 'localtime') >= ? AND date(added, 'localtime') < ? "
        "ORDER BY added DESC, k",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return {
        "count": len(rows),
        "basis": "Music.app 的加入日期（只算现在仍在资料库里的歌）",
        "recent": [
            {
                "track_key": r["k"],
                "name": r["name"],
                "artist": r["artist"],
                "added": _local_date(r["added"]).isoformat(),
            }
            for r in rows[:TOP]
        ],
    }


def _comparison(current: dict, previous: dict, prev_bounds: tuple) -> dict:
    p_start, p_end, p_label = prev_bounds
    base = {
        "label": p_label,
        "start": p_start.isoformat(),
        "end": p_end.isoformat(),
        "coverage": previous["coverage"],
        "totals": previous["totals"],
    }
    cur_status, prev_status = current["coverage"]["status"], previous["coverage"]["status"]
    if cur_status == "none" or prev_status == "none":
        return {
            "previous": base,
            "available": False,
            "fair": False,
            "reason": "上一期或这一期没有逐日数据，无法比较。",
            "totals_change": None,
            "rising_artists": None,
            "falling_artists": None,
            "new_artists": None,
        }
    fair = cur_status == "complete" and prev_status == "complete"
    names = set(current["artists"]) | set(previous["artists"])
    deltas = [
        {
            "artist": name,
            "plays": current["artists"].get(name, 0),
            "previous_plays": previous["artists"].get(name, 0),
            "change": current["artists"].get(name, 0) - previous["artists"].get(name, 0),
        }
        for name in sorted(names)
    ]
    rising = sorted(
        (d for d in deltas if d["change"] > 0), key=lambda d: (-d["change"], d["artist"])
    )
    falling = sorted(
        (d for d in deltas if d["change"] < 0), key=lambda d: (d["change"], d["artist"])
    )
    fields = ("plays", "songs", "active_days", "minutes_estimated", "skips")
    return {
        "previous": base,
        "available": True,
        "fair": fair,
        "reason": None if fair else "两期的覆盖程度不同（有一期不完整或还没结束），变化只能参考。",
        "totals_change": {f: current["totals"][f] - previous["totals"][f] for f in fields},
        "rising_artists": rising[:5],
        "falling_artists": falling[:5],
        "new_artists": [d for d in rising if d["previous_plays"] == 0][:5],
    }


def _replay_items(db, summary_id: str, kind: str, limit: int) -> list:
    return [
        {
            "rank": r["rank"],
            "id": r["item_id"],
            "name": r["name"],
            "artist": r["artist"],
            "plays": r["play_count"],
            "minutes": r["listen_minutes"],
            "first_played": r["first_played"],
            "last_played": r["last_played"],
        }
        for r in db.execute(
            "SELECT * FROM replay_items WHERE summary_id=? AND kind=? ORDER BY rank, item_id "
            "LIMIT ?",
            (summary_id, kind, limit),
        )
    ]


def _replay_month(db, start: dt.date, end: dt.date) -> dict:
    summary_id = _replay_id("month", start.year, start.month)
    row = db.execute("SELECT * FROM replay_summaries WHERE summary_id=?", (summary_id,)).fetchone()
    if row is None:
        return {
            "available": False,
            "source": "Apple Music Replay 月度汇总",
            "note": "这个月的 Replay 月度汇总还没有（Apple 通常在月底之后才生成）。",
        }
    attrs = json.loads(row["attributes"] or "{}")
    artists = _replay_items(db, summary_id, "artist", 20)
    prev_start = _previous("month", start)[0]
    prev_id = _replay_id("month", prev_start.year, prev_start.month)
    prev = {a["id"]: a for a in _replay_items(db, prev_id, "artist", 20)}
    vs_previous = None
    if prev:
        current = {a["id"]: a for a in artists}
        vs_previous = {
            "previous": prev_id,
            "entered_top10": [
                {"name": a["name"], "rank": a["rank"], "previous_rank": None}
                for a in artists[:10]
                if a["id"] not in prev
            ],
            "climbed": [
                {"name": a["name"], "rank": a["rank"], "previous_rank": prev[a["id"]]["rank"]}
                for a in artists[:10]
                if a["id"] in prev and prev[a["id"]]["rank"] - a["rank"] >= 3
            ],
            "left_top10": [
                {"name": a["name"], "rank": None, "previous_rank": a["rank"]}
                for a in sorted(prev.values(), key=lambda x: (x["rank"], x["id"]))[:10]
                if a["id"] not in current
            ],
        }
    year_id = _replay_id("year", start.year)
    first_this_month = [
        s
        for s in _replay_items(db, year_id, "song", 1000)
        if (lambda d: d is not None and start <= d < end)(_local_date(s["first_played"]))
    ][:TOP]
    return {
        "available": True,
        "source": "Apple Music Replay 月度汇总",
        "summary_id": summary_id,
        "fetched_at": row["fetched_at"],
        "minutes": attrs.get("listenTimeInMinutes"),
        "unique_songs": attrs.get("uniqueSongCount"),
        "unique_artists": attrs.get("uniqueArtistCount"),
        "unique_albums": attrs.get("uniqueAlbumCount"),
        "top_artists": artists[:TOP],
        "top_albums": _replay_items(db, summary_id, "album", TOP),
        "vs_previous_month": vs_previous,
        "year_songs_first_played_this_month": first_this_month,
        "note": "Replay 月度只有专辑榜和歌手榜；“本月首次播放”取自年度歌曲榜，"
        "意思是当年第一次播放，不一定是第一次听。",
    }


def _editions(db, start: dt.date, end: dt.date) -> list:
    programs = {r[0]: r[1] for r in db.execute("SELECT theme, program FROM managed_playlists")}
    rows = db.execute(
        "SELECT e.*, (SELECT COUNT(*) FROM editions x WHERE x.theme=e.theme "
        "AND x.edition_date=e.edition_date) AS revisions FROM editions e "
        "WHERE e.edition_date >= ? AND e.edition_date < ? AND e.revision = ("
        "SELECT MAX(revision) FROM editions WHERE theme=e.theme AND edition_date=e.edition_date) "
        "ORDER BY e.edition_date, e.theme",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return [_edition(r, programs) for r in rows]


def _edition(r, programs: dict) -> dict:
    tracks = json.loads(r["track_ids"] or "[]")
    return {
        "id": r["id"],
        "theme": r["theme"],
        "program": programs.get(r["theme"]) or r["theme"],
        "date": r["edition_date"],
        "revision": r["revision"],
        "revisions": r["revisions"],
        "status": r["status"],
        "status_label": STATUS_LABELS.get(r["status"], r["status"]),
        "title": r["title"],
        "tracks": len(tracks),
        "published_at": r["published_at"],
    }


def _radio_adds(db, start: dt.date, end: dt.date) -> list:
    """Songs the radio brought into the library during the period, and how often
    they were played afterwards. Music.app plays land under the catalog id only once
    the track is linked; an unlinked copy is matched by title and artist instead,
    and when no local copy is found the count is unknown (``None``), not zero."""
    rows = db.execute(
        "SELECT a.*, date(a.added_at, 'localtime') AS added_day, "
        "EXISTS(SELECT 1 FROM track_links l WHERE l.catalog_id=a.catalog_id) AS linked "
        "FROM radio_library_adds a WHERE date(a.added_at, 'localtime') >= ? "
        "AND date(a.added_at, 'localtime') < ? ORDER BY a.added_at, a.catalog_id",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    if not rows:
        return []
    unlinked: dict = defaultdict(list)
    for t in db.execute(
        "SELECT persistent_id, name, artist FROM local_tracks t WHERE removed_at IS NULL "
        "AND NOT EXISTS(SELECT 1 FROM track_links l WHERE l.persistent_id=t.persistent_id) "
        "ORDER BY persistent_id"
    ):
        unlinked[feedback.track_key(t["name"], t["artist"])].append("pid:" + t["persistent_id"])

    def plays(keys: list, since: str, until: Optional[str] = None) -> int:
        sql = (
            f"SELECT COALESCE(SUM(n), 0) FROM daily_plays WHERE kind='play' "
            f"AND track_key IN ({_marks(keys)}) AND day >= ?"
        )
        args = [*keys, since]
        if until:
            sql += " AND day < ?"
            args.append(until)
        return db.execute(sql, args).fetchone()[0]

    out = []
    for r in rows:
        by_name = unlinked.get(feedback.track_key(r["name"], r["artist"]), [])
        match = "linked" if r["linked"] else ("name" if by_name else "none")
        keys = [r["catalog_id"], *by_name]
        known = match != "none"
        out.append(
            {
                "catalog_id": r["catalog_id"],
                "name": r["name"],
                "artist": r["artist"],
                "theme": r["theme"],
                "added_at": r["added_at"],
                "decision": r["decision"],
                "local_match": match,
                "plays_since": plays(keys, r["added_day"]) if known else None,
                "plays_in_period": (
                    plays(keys, max(start.isoformat(), r["added_day"]), end.isoformat())
                    if known
                    else None
                ),
            }
        )
    return out


def _preferences(db, start: dt.date, end: dt.date) -> list:
    return [
        {
            "verdict": r["verdict"],
            "scope": r["scope"],
            "name": r["name"],
            "artist": r["artist"],
            "note": r["note"],
            "created_at": r["created_at"],
            "revoked": r["revoked_at"] is not None,
        }
        for r in db.execute(
            "SELECT * FROM preferences WHERE date(created_at, 'localtime') >= ? "
            "AND date(created_at, 'localtime') < ? ORDER BY created_at, id",
            (start.isoformat(), end.isoformat()),
        )
    ]


def summary(store: Store, kind: str, anchor: DateLike = None, now: Optional[str] = None) -> dict:
    """The facts of one week or month: coverage, totals, favourites, what is new,
    the change against the period before, skips and what the radio did."""
    now_s = websync.epoch(now) if now else time.time()
    today = dt.date.fromtimestamp(now_s)
    start, end, label = period_bounds(kind, _as_date(anchor, today))
    prev_bounds = _previous(kind, start)
    with store.read() as db:
        data = _data_start(db)
        current = _period(db, kind, start, end, today, data)
        previous = _period(db, kind, prev_bounds[0], prev_bounds[1], today, data)
        per_track, info = current["per_track"], current["info"]
        played = [k for k, v in per_track.items() if v["plays"]]
        top = sorted(played, key=lambda k: (-per_track[k]["plays"], -len(per_track[k]["days"]), k))
        skipped = sorted(
            (k for k, v in per_track.items() if v["skips"]),
            key=lambda k: (-per_track[k]["skips"], k),
        )
        result = {
            "kind": kind,
            "label": label,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "end_inclusive": (end - dt.timedelta(days=1)).isoformat(),
            "as_of": websync.stamp(now_s),
            "basis": "逐日播放记录（daily_plays：同一天同一首歌取各来源里最大的次数）",
            "coverage": current["coverage"],
            "totals": current["totals"],
            "top_songs": [_song(k, per_track[k], info) for k in top[:TOP]],
            "top_artists": _ranked_artists(current["artists"]),
            "new_favorites": _new_favourites(db, current, start, end),
            "new_favorites_basis": "本期加入资料库，或本期第一次播放且 Music.app 计数显示"
            "采集开始前从没播放过；拿不准的不算。",
            "library_added": _library_added(db, start, end),
            "comparison": _comparison(current, previous, prev_bounds),
            "skips": [_song(k, per_track[k], info) for k in skipped[:TOP]],
            "radio": {
                "editions": _editions(db, start, end),
                "library_adds": _radio_adds(db, start, end),
            },
            "preferences": _preferences(db, start, end),
        }
        if kind == "month":
            result["replay"] = _replay_month(db, start, end)
    return result


# --- the long view ------------------------------------------------------------------


def _artist_ranks(months: list, keep: int = 36) -> dict:
    """Rows for the "who was on top when" grid: every artist that reached the top
    five of some month, ordered by the month they first entered the top ten."""
    seen: dict = {}
    for index, month in enumerate(months):
        for artist in month["artists"]:
            entry = seen.setdefault(
                artist["id"],
                {"id": artist["id"], "name": artist["name"], "ranks": [None] * len(months)},
            )
            entry["ranks"][index] = artist["rank"]
            entry["name"] = artist["name"] or entry["name"]
    rows = []
    for entry in seen.values():
        ranks = [r for r in entry["ranks"] if r is not None]
        if not ranks or min(ranks) > 5:
            continue
        entry["best_rank"] = min(ranks)
        entry["months_in_top10"] = sum(1 for r in ranks if r <= 10)
        entry["first_top10"] = next(
            months[i]["month"] for i, r in enumerate(entry["ranks"]) if r is not None and r <= 10
        )
        rows.append(entry)
    candidates = len(rows)
    rows.sort(key=lambda e: (-e["months_in_top10"], e["best_rank"], e["id"]))
    rows = rows[:keep]
    rows.sort(key=lambda e: (e["first_top10"], e["best_rank"], e["id"]))
    return {
        "months": [m["month"] for m in months],
        "artists": rows,
        "shown": len(rows),
        "candidates": candidates,
    }


def _shifts(months: list) -> list:
    out = []
    for before, month in zip(months, months[1:]):
        prev_top20 = {a["id"] for a in before["artists"]}
        now_top20 = {a["id"] for a in month["artists"]}
        out.append(
            {
                "month": month["month"],
                "entered": [
                    {"name": a["name"], "rank": a["rank"]}
                    for a in month["artists"][:10]
                    if a["id"] not in prev_top20
                ],
                "left": [
                    {"name": a["name"], "previous_rank": a["rank"]}
                    for a in before["artists"][:10]
                    if a["id"] not in now_top20
                ],
                "number_one": month["artists"][0]["name"] if month["artists"] else None,
            }
        )
    return out


def _languages(store: Store, now: Optional[str]) -> dict:
    """Language mix by lifetime plays and by songs, judged the way ``pool.taste``
    judges it: the catalog's ``audio_locale`` of each library song."""
    plays, songs = defaultdict(int), defaultdict(int)
    for track in pool.library_tracks(store, now):
        locale = track["locale"] or "unknown"
        plays[locale] += track["plays"]
        songs[locale] += 1
    total_plays, total_songs = sum(plays.values()), sum(songs.values())

    def ranked(counter, total):
        return [
            {"locale": k, "count": v, "share": round(v / total, 3) if total else 0.0}
            for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    known = total_plays - plays.get("unknown", 0)
    return {
        "basis": "资料库歌曲的目录语言（audio_locale），与 pool.taste 相同；zxx 表示无人声/器乐",
        "by_plays": ranked(plays, total_plays),
        "by_songs": ranked(songs, total_songs),
        "coverage": round(known / total_plays, 3) if total_plays else 0.0,
    }


def timeline(store: Store, now: Optional[str] = None) -> dict:
    """The long view for the dashboard: Replay months and years, the artist grid,
    library growth by month added, day-by-day plays and the language mix."""
    with store.read() as db:
        months = []
        for row in db.execute(
            "SELECT * FROM replay_summaries WHERE period='month' ORDER BY year, month"
        ).fetchall():
            attrs = json.loads(row["attributes"] or "{}")
            months.append(
                {
                    "id": row["summary_id"],
                    "month": f"{row['year']}-{row['month']:02d}",
                    "minutes": attrs.get("listenTimeInMinutes"),
                    "unique_songs": attrs.get("uniqueSongCount"),
                    "unique_artists": attrs.get("uniqueArtistCount"),
                    "unique_albums": attrs.get("uniqueAlbumCount"),
                    "artists": _replay_items(db, row["summary_id"], "artist", 20),
                    "albums": _replay_items(db, row["summary_id"], "album", 15),
                }
            )
        years = [
            {
                "id": row["summary_id"],
                "year": row["year"],
                "songs": _replay_items(db, row["summary_id"], "song", 20),
                "artists": _replay_items(db, row["summary_id"], "artist", 10),
                "albums": _replay_items(db, row["summary_id"], "album", 10),
            }
            for row in db.execute(
                "SELECT * FROM replay_summaries WHERE period='year' ORDER BY year"
            ).fetchall()
        ]
        growth_rows = db.execute(
            "SELECT strftime('%Y-%m', added, 'localtime') AS month, COALESCE(locale, 'unknown') "
            "AS locale, COUNT(*) AS n FROM ("
            "SELECT COALESCE(l.catalog_id, 'pid:' || t.persistent_id) AS k, "
            "MIN(t.date_added) AS added, MIN(c.audio_locale) AS locale FROM local_tracks t "
            "LEFT JOIN track_links l USING(persistent_id) "
            "LEFT JOIN catalog_tracks c ON c.catalog_id = l.catalog_id "
            "WHERE t.removed_at IS NULL AND t.date_added IS NOT NULL GROUP BY 1) "
            "GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
        daily = [
            {"day": r["day"], "plays": r["plays"], "skips": r["skips"]}
            for r in db.execute(
                "SELECT day, SUM(CASE WHEN kind='play' THEN n ELSE 0 END) AS plays, "
                "SUM(CASE WHEN kind='skip' THEN n ELSE 0 END) AS skips FROM daily_plays "
                "GROUP BY day ORDER BY day"
            )
        ]
        data = _data_start(db)
    growth: dict = {}
    for r in growth_rows:
        entry = growth.setdefault(r["month"], {"month": r["month"], "added": 0, "locales": {}})
        entry["added"] += r["n"]
        entry["locales"][r["locale"]] = r["n"]
    running, library_growth = 0, []
    for month in sorted(growth):
        running += growth[month]["added"]
        library_growth.append({**growth[month], "total": running})
    return {
        "months": months,
        "years": years,
        "artist_ranks": _artist_ranks(months),
        "shifts": _shifts(months),
        "library_growth": library_growth,
        "library_growth_basis": "现在仍在资料库里的歌，按 Music.app 加入日期所在月份",
        "daily": daily,
        "daily_basis": "逐日播放记录，只从采集开始那天起才有",
        "data_from": data["data_from"].isoformat() if data["data_from"] else None,
        "collecting_since": data["collecting_since"],
        "languages": _languages(store, now),
        "sources": {
            "months": "Apple Music Replay 月度汇总（专辑榜、歌手榜）",
            "years": "Apple Music Replay 年度汇总（含歌曲榜）",
        },
    }


def edition_archive(store: Store, limit: int = 120) -> list:
    """Every edition (latest revision per show and day), newest first."""
    with store.read() as db:
        programs = {r[0]: r[1] for r in db.execute("SELECT theme, program FROM managed_playlists")}
        rows = db.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM editions x WHERE x.theme=e.theme "
            "AND x.edition_date=e.edition_date) AS revisions FROM editions e "
            "WHERE e.revision = (SELECT MAX(revision) FROM editions WHERE theme=e.theme "
            "AND edition_date=e.edition_date) ORDER BY e.edition_date DESC, e.theme LIMIT ?",
            (limit,),
        ).fetchall()
    return [_edition(r, programs) for r in rows]


__all__ = ["KINDS", "edition_archive", "period_bounds", "summary", "timeline"]
