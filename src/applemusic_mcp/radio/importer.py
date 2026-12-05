"""Import layer: Apple's privacy export (privacy.apple.com → Apple Media Services).

STATUS: written against the commonly documented column names, NOT yet checked
against a real export from this account. The importer is therefore header-driven
and reports what it recognised; run it with ``dry_run=True`` first when the real
file arrives and adjust the alias tables below if columns differ.

Two files are understood:

* ``Apple Music Play Activity.csv`` — one row per playback event with start time
  and play duration. Stored as source ``privacy_export`` with exact timestamps.
* ``Apple Music - Play History Daily Tracks.csv`` — one row per track per day
  with play/skip counts. Stored as source ``privacy_export_daily`` (day precision).

The two overlap, so they keep different source tags; a consumer must pick one.
Reading is local only: nothing is uploaded and the original file is never changed.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .store import Store, utcnow

# Canonical field -> accepted header spellings (compared case-insensitively,
# ignoring punctuation and spaces).
ACTIVITY_ALIASES = {
    "start": ["Event Start Timestamp", "Event Timestamp", "Play Start Timestamp"],
    "end": ["Event End Timestamp"],
    "received": ["Event Received Timestamp"],
    "name": ["Song Name", "Content Name", "Track Name", "Title"],
    "artist": ["Artist Name", "Artist"],
    "album": ["Album Name", "Container Album Name"],
    "play_ms": ["Play Duration Milliseconds", "Play Duration In Milliseconds"],
    "media_ms": ["Media Duration In Milliseconds", "Media Duration Milliseconds"],
    "end_reason": ["End Reason Type"],
    "event_type": ["Event Type"],
    "media_type": ["Media Type"],
    "catalog_id": ["Apple Music Track Identifier", "Track Identifier", "Song ID", "Store ID"],
}
DAILY_ALIASES = {
    "date": ["Date Played"],
    "description": ["Track Description"],
    "catalog_id": ["Track Identifier", "Apple Music Track Identifier"],
    "plays": ["Play Count"],
    "skips": ["Skip Count"],
    "play_ms": ["Play Duration Milliseconds"],
    "end_reason": ["End Reason Type"],
    "media_type": ["Media type", "Media Type"],
}
# A listen shorter than this is a skip, unless it covered at least half the track.
PLAY_THRESHOLD_MS = 30_000
BATCH = 2000


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (header or "").lower())


def _columns(headers: list, aliases: dict) -> dict:
    """Map canonical field names to the actual header present in this file."""
    present = {_key(h): h for h in headers if h}
    found = {}
    for field, names in aliases.items():
        for name in names:
            if _key(name) in present:
                found[field] = present[_key(name)]
                break
    return found


def detect(headers: list) -> Optional[str]:
    daily = _columns(headers, DAILY_ALIASES)
    if "date" in daily and ("plays" in daily or "skips" in daily):
        return "daily"
    activity = _columns(headers, ACTIVITY_ALIASES)
    if "start" in activity and "name" in activity:
        return "activity"
    return None


def parse_time(value: Optional[str]) -> Optional[str]:
    """Any of: ISO-8601 with ``Z`` or an offset, ``YYYY-MM-DD HH:MM:SS`` (taken as
    UTC), or epoch seconds/milliseconds. Returns UTC ``…Z`` or None."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        if re.fullmatch(r"\d{10,13}", text):
            seconds = int(text) / (1000 if len(text) > 10 else 1)
            moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T", 1))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


def _int(value) -> Optional[int]:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _digits(value) -> Optional[str]:
    text = str(value or "").strip()
    return text if re.fullmatch(r"\d{4,20}", text) else None


def _getter(raw: dict, cols: dict):
    """Read a canonical field from a CSV row; '' when the column is absent."""

    def get(field: str) -> str:
        return (raw.get(cols[field]) or "").strip() if field in cols else ""

    return get


def _activity_rows(reader: csv.DictReader, cols: dict, stats: dict) -> Iterator[tuple]:
    for raw in reader:
        stats["rows_total"] += 1
        get = _getter(raw, cols)
        if get("event_type") and get("event_type").upper() != "PLAY_END":
            stats["skipped_other_event"] += 1
            continue
        if get("media_type") and "VIDEO" in get("media_type").upper():
            stats["skipped_video"] += 1
            continue
        occurred = parse_time(get("start")) or parse_time(get("end")) or parse_time(get("received"))
        name = get("name")
        if not occurred or not name:
            stats["skipped_incomplete"] += 1
            continue
        play_ms, media_ms = _int(get("play_ms")), _int(get("media_ms"))
        if play_ms is not None and play_ms <= 0:
            stats["skipped_zero_length"] += 1
            continue
        kind = "play"
        if play_ms is not None and play_ms < PLAY_THRESHOLD_MS:
            if not media_ms or play_ms < media_ms / 2:
                kind = "skip"
        digest = hashlib.sha256(f"{occurred}|{name}|{get('artist')}|{play_ms}".encode()).hexdigest()
        yield (
            "privacy_export",
            kind,
            _digits(get("catalog_id")),
            name,
            get("artist") or None,
            get("album") or None,
            occurred,
            1,
            None,
            None,
            1,
            play_ms,
            get("end_reason") or None,
            "export:" + digest[:32],
        )


def _daily_rows(reader: csv.DictReader, cols: dict, stats: dict) -> Iterator[tuple]:
    for raw in reader:
        stats["rows_total"] += 1
        get = _getter(raw, cols)
        if get("media_type") and "VIDEO" in get("media_type").upper():
            stats["skipped_video"] += 1
            continue
        day = re.sub(r"\D", "", get("date"))
        if not re.fullmatch(r"\d{8}", day):
            stats["skipped_incomplete"] += 1
            continue
        try:
            datetime(int(day[:4]), int(day[4:6]), int(day[6:]))
        except ValueError:
            stats["skipped_incomplete"] += 1
            continue
        date = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        description = get("description")
        artist, _, title = description.partition(" - ")
        name, artist = (title, artist) if title else (description, "")
        catalog_id = _digits(get("catalog_id"))
        if not name and not catalog_id:
            stats["skipped_incomplete"] += 1
            continue
        identity = catalog_id or description
        for kind, field in (("play", "plays"), ("skip", "skips")):
            count = _int(get(field)) or 0
            if count <= 0:
                continue
            digest = hashlib.sha256(f"{date}|{identity}|{kind}".encode()).hexdigest()
            yield (
                "privacy_export_daily",
                kind,
                catalog_id,
                name or None,
                artist or None,
                None,
                f"{date}T12:00:00Z",
                0,
                f"{date}T00:00:00Z",
                f"{date}T23:59:59Z",
                count,
                _int(get("play_ms")) if kind == "play" else None,
                get("end_reason") or None,
                "export-daily:" + digest[:32],
            )


_INSERT = (
    "INSERT OR IGNORE INTO play_events(source, kind, catalog_id, name, artist, album, occurred_at, "
    "time_exact, window_start, window_end, count, duration_ms, end_reason, dedupe_key) "
    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _import_stream(store: Store, binary, label: str, digest: str, dry_run: bool) -> dict:
    text = io.TextIOWrapper(binary, encoding="utf-8-sig", newline="")
    reader = csv.DictReader(text)
    headers = list(reader.fieldnames or [])
    kind = detect(headers)
    report = {"file": label, "kind": kind, "dry_run": dry_run}
    if kind is None:
        report.update(status="unrecognised", headers=headers[:40])
        return report
    aliases = ACTIVITY_ALIASES if kind == "activity" else DAILY_ALIASES
    cols = _columns(headers, aliases)
    used = set(cols.values())
    stats = dict(
        rows_total=0,
        skipped_other_event=0,
        skipped_video=0,
        skipped_incomplete=0,
        skipped_zero_length=0,
    )
    rows = (_activity_rows if kind == "activity" else _daily_rows)(reader, cols, stats)
    report.update(
        recognised=cols,
        missing=[f for f in aliases if f not in cols],
        unused_headers=[h for h in headers if h not in used][:60],
    )
    with store.read() as db:
        already = db.execute("SELECT 1 FROM import_files WHERE sha256=?", (digest,)).fetchone()
    if already and not dry_run:
        report.update(status="already_imported", **stats)
        return report
    prepared = inserted = 0
    first = last = None
    batch: list = []

    def flush():
        nonlocal inserted
        if batch and not dry_run:
            with store.tx() as db:
                before = db.total_changes
                db.executemany(_INSERT, batch)
                inserted += db.total_changes - before
        batch.clear()

    for row in rows:
        prepared += 1
        first = row[6] if first is None or row[6] < first else first
        last = row[6] if last is None or row[6] > last else last
        batch.append(row)
        if len(batch) >= BATCH:
            flush()
    flush()
    if not dry_run:
        with store.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO import_files(sha256, filename, kind, imported_at, "
                "rows_total, rows_imported) VALUES(?,?,?,?,?,?)",
                (digest, label, kind, utcnow(), stats["rows_total"], inserted),
            )
    report.update(
        status="ok",
        rows_prepared=prepared,
        rows_imported=inserted,
        first_event=first,
        last_event=last,
        **stats,
    )
    return report


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def import_history(store: Store, path, dry_run: bool = False) -> dict:
    """Import a CSV, every CSV in a folder (recursively), or the CSVs inside a zip.

    Files that are not recognised are reported and left alone. A file that was
    already imported (same content hash) is skipped; overlapping rows from a
    different file are ignored row by row."""
    source = Path(path).expanduser()
    reports: list = []
    if not source.exists():
        return {"status": "not_found", "files": []}
    if source.is_dir():
        targets = sorted(p for p in source.rglob("*.csv") if p.is_file())
        for target in targets:
            with open(target, "rb") as handle:
                reports.append(_import_stream(store, handle, target.name, _sha256(target), dry_run))
    elif source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            nested = [n for n in archive.namelist() if n.lower().endswith(".zip")]
            for name in sorted(n for n in archive.namelist() if n.lower().endswith(".csv")):
                info = archive.getinfo(name)
                digest = hashlib.sha256(f"{info.CRC}:{info.file_size}:{name}".encode()).hexdigest()
                with archive.open(name) as handle:
                    reports.append(_import_stream(store, handle, Path(name).name, digest, dry_run))
        if nested and not reports:
            return {"status": "nested_zip", "unzip_first": nested[:10], "files": []}
    else:
        with open(source, "rb") as handle:
            reports.append(_import_stream(store, handle, source.name, _sha256(source), dry_run))
    recognised = [r for r in reports if r.get("kind")]
    return {
        "status": "ok" if recognised else "nothing_recognised",
        "files": recognised,
        "ignored_files": [r["file"] for r in reports if not r.get("kind")],
    }
