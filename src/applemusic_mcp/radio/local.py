"""Mac layer: read Music.app's per-track counters and turn their changes into events.

Music.app keeps only running totals (played count, skipped count) and the time of
the *last* play/skip. Reading the whole library every few minutes and comparing
it with the previous reading is what produces a time-stamped listening log.

Read-only towards Music.app: this module never writes to the library.
"""

from __future__ import annotations

import json
import subprocess
import time
from typing import Callable, Optional

from .store import Store, iso, set_meta, utcnow

# JXA property name -> column name. One Apple event per property for the whole
# library (measured: ~0.5 s for 3,000 tracks), so a full read each run is cheap.
FIELDS = {
    "persistentID": "persistent_id",
    "databaseID": "database_id",
    "name": "name",
    "artist": "artist",
    "album": "album",
    "albumArtist": "album_artist",
    "genre": "genre",
    "duration": "duration_s",
    "year": "year",
    "dateAdded": "date_added",
    "cloudStatus": "cloud_status",
    "class": "track_class",
    "playedCount": "played_count",
    "playedDate": "played_date",
    "skippedCount": "skipped_count",
    "skippedDate": "skipped_date",
    "rating": "rating",
    "ratingKind": "rating_kind",
    "favorited": "favorited",
    "disliked": "disliked",
}
_DATES = {"date_added", "played_date", "skipped_date"}
_FLAGS = {"favorited", "disliked"}
_COUNTS = {"played_count", "skipped_count", "rating"}
COLUMNS = list(FIELDS.values())

# The id list is read twice (first and last); if the library changed in between,
# the per-property arrays may not line up and the reading is thrown away.
JXA_SCRIPT = (
    "function run(){const t=Application('Music').libraryPlaylists[0].tracks;const o={};"
    + "".join(f"o['{prop}']=t['{prop}']();" for prop in FIELDS)
    + "o['check']=t['persistentID']();return JSON.stringify(o);}"
)


class LocalError(Exception):
    """Controlled, text-only failure codes for the Mac layer."""


def music_running() -> bool:
    """True when Music.app is already running. Asked first so that a collection
    run never launches the app by itself."""
    try:
        return (
            subprocess.run(["pgrep", "-x", "Music"], capture_output=True, timeout=10).returncode
            == 0
        )
    except Exception:
        return False


def run_jxa(script: str, timeout: int = 60) -> str:
    """Run a JavaScript-for-Automation script and return its stdout."""
    try:
        result = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise LocalError("SCRIPT_TIMEOUT") from None
    except Exception:
        raise LocalError("SCRIPT_UNAVAILABLE") from None
    if result.returncode != 0:
        err = result.stderr or ""
        if "-1743" in err or "Not authorized" in err or "不允许" in err:
            raise LocalError("AUTOMATION_DENIED")
        if "-600" in err or "-609" in err or "isn’t running" in err or "isn't running" in err:
            raise LocalError("MUSIC_NOT_RUNNING")
        raise LocalError("SCRIPT_FAILED")
    return result.stdout


def read_library(runner: Optional[Callable[[str], str]] = None) -> list[dict]:
    """One consistent reading of every library track's counters and metadata."""
    # Looked up at call time so the test suite's guard on run_jxa always applies.
    output = (runner or run_jxa)(JXA_SCRIPT)
    try:
        raw = json.loads(output)
    except Exception:
        raise LocalError("UNREADABLE_OUTPUT") from None
    if not isinstance(raw, dict):
        raise LocalError("UNREADABLE_OUTPUT")
    ids = raw.get("persistentID")
    if not isinstance(ids, list) or raw.get("check") != ids:
        raise LocalError("LIBRARY_CHANGED_DURING_READ")
    if len(set(ids)) != len(ids):
        raise LocalError("DUPLICATE_TRACK_IDS")
    columns = {}
    for prop, column in FIELDS.items():
        values = raw.get(prop)
        if not isinstance(values, list) or len(values) != len(ids):
            raise LocalError("INCOMPLETE_READING")
        columns[column] = values
    rows = []
    for index in range(len(ids)):
        row = {}
        for column, values in columns.items():
            value = values[index]
            if column in _DATES:
                value = iso(value)
            elif column in _FLAGS:
                value = 1 if value else 0
            elif column in _COUNTS:
                value = int(value or 0)
            row[column] = value
        rows.append(row)
    return rows


def _record_run(db, started_at: str, status: str, t0: float, **numbers) -> None:
    db.execute(
        "INSERT INTO collector_runs(started_at, finished_at, status, track_count, new_tracks, "
        "removed_tracks, play_events, skip_events, flag_events, duration_ms, detail) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            started_at,
            utcnow(),
            status,
            numbers.get("track_count"),
            numbers.get("new_tracks"),
            numbers.get("removed_tracks"),
            numbers.get("play_events"),
            numbers.get("skip_events"),
            numbers.get("flag_events"),
            int((time.time() - t0) * 1000),
            numbers.get("detail"),
        ),
    )


def _event(db, kind, row, count, occurred_at, exact, window_start, now, total) -> int:
    cursor = db.execute(
        "INSERT OR IGNORE INTO play_events(source, kind, persistent_id, name, artist, album, "
        "occurred_at, time_exact, window_start, window_end, count, dedupe_key) "
        "VALUES('mac_delta',?,?,?,?,?,?,?,?,?,?,?)",
        (
            kind,
            row["persistent_id"],
            row["name"],
            row["artist"],
            row["album"],
            occurred_at,
            exact,
            window_start,
            now,
            count,
            f"mac:{row['persistent_id']}:{kind}:{total}",
        ),
    )
    return cursor.rowcount


def _counter_change(db, kind, row, old, window_start, now) -> int:
    """Turn a counter increase into one event row. Music.app reports the time of
    the latest play/skip only, so the timestamp is exact for a single step and an
    upper bound when several happened inside one window."""
    count_col, date_col = (
        ("played_count", "played_date") if kind == "play" else ("skipped_count", "skipped_date")
    )
    delta = row[count_col] - old[count_col]
    if delta <= 0:
        return 0
    reported = row[date_col]
    advanced = bool(reported) and (not old[date_col] or reported > old[date_col])
    occurred_at = reported if advanced else now
    exact = 1 if (advanced and delta == 1) else 0
    return _event(db, kind, row, delta, occurred_at, exact, window_start, now, row[count_col])


def apply_snapshot(store: Store, rows: list[dict], now: Optional[str] = None) -> dict:
    """Compare a library reading with the stored state; store events and the new state.

    The first reading is a baseline: it records totals and produces no events,
    because nothing is known about when earlier plays happened."""
    now = now or utcnow()
    t0 = time.time()
    summary = dict(
        status="ok",
        track_count=len(rows),
        new_tracks=0,
        removed_tracks=0,
        play_events=0,
        skip_events=0,
        flag_events=0,
    )
    placeholders = ",".join("?" for _ in COLUMNS)
    with store.tx() as db:
        known = {
            r["persistent_id"]: r
            for r in db.execute(f"SELECT {', '.join(COLUMNS)}, removed_at FROM local_tracks")
        }
        baseline = not known
        window_start = None
        row_meta = db.execute("SELECT value FROM meta WHERE key='local_last_ok'").fetchone()
        if row_meta:
            window_start = row_meta["value"]
        active = sum(1 for r in known.values() if r["removed_at"] is None)
        if active >= 100 and len(rows) < active / 2:
            # A half-loaded or mid-sync library must not flag half the tracks as removed.
            summary["status"] = "suspicious_snapshot"
            _record_run(
                db,
                now,
                "suspicious_snapshot",
                t0,
                track_count=len(rows),
                detail=f"previous active tracks: {active}",
            )
            return summary

        seen = set()
        for row in rows:
            pid = row["persistent_id"]
            seen.add(pid)
            old = known.get(pid)
            values = [row[c] for c in COLUMNS]
            if old is None:
                db.execute(
                    f"INSERT INTO local_tracks({', '.join(COLUMNS)}, first_seen, last_seen) "
                    f"VALUES({placeholders}, ?, ?)",
                    (*values, now, now),
                )
                if baseline:
                    continue
                summary["new_tracks"] += 1
                # A track that appeared since the last run and was already played
                # inside this window: that play is new information.
                played = row["played_date"]
                if row["played_count"] > 0 and played and window_start and played > window_start:
                    added_now = bool(row["date_added"]) and row["date_added"] > window_start
                    count = row["played_count"] if added_now else 1
                    summary["play_events"] += _event(
                        db,
                        "play",
                        row,
                        count,
                        played,
                        1 if count == 1 else 0,
                        window_start,
                        now,
                        row["played_count"],
                    )
                continue

            summary["play_events"] += _counter_change(db, "play", row, old, window_start, now)
            summary["skip_events"] += _counter_change(db, "skip", row, old, window_start, now)
            for field in ("rating", "favorited", "disliked"):
                if row[field] != old[field]:
                    db.execute(
                        "INSERT INTO flag_events(persistent_id, field, old_value, new_value, "
                        "observed_at) VALUES(?,?,?,?,?)",
                        (pid, field, str(old[field]), str(row[field]), now),
                    )
                    summary["flag_events"] += 1
            if old["removed_at"] is not None or any(row[c] != old[c] for c in COLUMNS):
                assignments = ", ".join(f"{c}=?" for c in COLUMNS)
                db.execute(
                    f"UPDATE local_tracks SET {assignments}, last_seen=?, removed_at=NULL "
                    "WHERE persistent_id=?",
                    (*values, now, pid),
                )

        for pid, old in known.items():
            if pid not in seen and old["removed_at"] is None:
                db.execute("UPDATE local_tracks SET removed_at=? WHERE persistent_id=?", (now, pid))
                summary["removed_tracks"] += 1

        set_meta(db, "local_last_ok", now)
        if baseline:
            set_meta(db, "local_baseline_at", now)
            summary["status"] = "baseline"
        _record_run(
            db, now, summary["status"], t0, **{k: v for k, v in summary.items() if k != "status"}
        )
    return summary


def collect(
    store: Store,
    *,
    running: Optional[Callable[[], bool]] = None,
    reader: Optional[Callable[[], list[dict]]] = None,
    now: Optional[str] = None,
) -> dict:
    """One collection run. Skips quietly when Music.app is not running."""
    now = now or utcnow()
    if not (running or music_running)():
        with store.tx() as db:
            set_meta(db, "local_last_skip", now)
        return {"status": "skipped_not_running"}
    t0 = time.time()
    try:
        rows = (reader or read_library)()
    except LocalError as exc:
        with store.tx() as db:
            _record_run(db, now, "error", t0, detail=str(exc))
        return {"status": "error", "code": str(exc)}
    return apply_snapshot(store, rows, now)
