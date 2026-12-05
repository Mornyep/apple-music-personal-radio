"""Tempo and loudness of recordings: what the separate analysis tool measured on
Apple's preview clips, and the few facts a DJ gets from it.

The radio analyses no audio itself. ``import_file`` brings the tool's export (one
JSON object a line) into ``audio_features``; while that table is empty every song
is simply "not measured" and the radio behaves as it did before.

The thresholds are the ones behind the two lists the listener checked on
2026-11-11 (songs to walk to, calm songs), drawn from their 300 most-played songs.
"""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Optional

from .store import Store, utcnow

ISRC = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
AGREE = 0.04  # two tempi within 4 % are the same
STEADY = 0.9  # share of even beat gaps a song needs before anyone is asked to step to it
STRIDES = ((1.0, "每拍一步"), (0.5, "两拍一步"), (2.0, "一拍两步"))
PACE_LIMITS = (60, 200)  # steps a minute a scene may ask for
# Energy adds up loudness and note density, each measured against the listener's
# 300 most-played songs (their mean and spread on 2026-11-11).
LUFS, ONSETS = (-8.28, 2.93), (3.99, 0.90)
CALM_BELOW = -2.1  # the thirty calmest of those songs
LIVELY_LUFS = -9.8  # all but their quietest quarter
ENERGIES = ("calm", "lively")
# What a line of the export may say; a missing or null measurement is "not measured".
# The ranges only catch a broken file. Whether a tempo means anything is decided by
# ``tempo_agreement``: the beat tracker reports 18 a minute for a piece without a beat.
RANGES = {
    "seconds": (5, 600),
    "tempo": (5, 500),
    "tempo_second": (5, 500),
    "steady": (0, 1),
    "meter": (1, 12),
    "lufs": (-70, 0),
    "onset_rate": (0, 30),
}
FIELDS = tuple(RANGES)
FACT_MEANING = {
    "bpm": "beats a minute, measured on a 30-90 s preview of the song; given only when "
    "two independent methods found the same tempo",
    "energy": "from the same preview. calm = loudness and the number of notes a second, "
    "added up, come out low (usually quiet and sparse; a loud song with very few notes "
    "counts too); lively = not calm and loud; mid = neither",
    "pace": "only when the briefing asked for a pace: the steps a minute this song can "
    "be walked or run to, and `stride` says how (a step on every beat, on every other "
    "beat, or two steps to a beat)",
    "missing": "a song without these was not measured, or the measurement was not "
    "trusted. That means unknown, not unsuitable",
}


def _same(a, b) -> bool:
    return bool(a and b and a > 0 and b > 0 and max(a, b) / min(a, b) - 1 <= AGREE)


def tempo_agreement(row: dict) -> Optional[str]:
    """How the two tempo measurements relate: "same", "octave" (one is twice the
    other, which makes no difference to the pace one can step to), or None."""
    first, second = row.get("tempo"), row.get("tempo_second")
    if not first or not second:
        return None
    if _same(first, second):
        return "same"
    return "octave" if _same(first, 2 * second) or _same(2 * first, second) else None


def bpm(row: dict) -> Optional[int]:
    return round(row["tempo"]) if tempo_agreement(row) == "same" else None


def pace(row: dict, low: float, high: float) -> Optional[tuple]:
    """The steps a minute between ``low`` and ``high`` that fit this song's beat, and
    how to step. None unless the tempo is trusted and the beat is even enough."""
    if not tempo_agreement(row) or (row.get("steady") or 0) < STEADY:
        return None
    for factor, how in STRIDES:
        if low <= row["tempo"] * factor <= high:
            return round(row["tempo"] * factor), how
    return None


def energy(row: dict) -> Optional[str]:
    loudness, onsets = row.get("lufs"), row.get("onset_rate")
    if loudness is None or onsets is None:
        return None
    score = (loudness - LUFS[0]) / LUFS[1] + (onsets - ONSETS[0]) / ONSETS[1]
    if round(score, 2) <= CALM_BELOW:
        return "calm"
    return "lively" if loudness >= LIVELY_LUFS else "mid"


def facts(row: Optional[dict], pace_range=None) -> dict:
    """What a pool entry says about a song; only what is known."""
    out: dict = {}
    if not row:
        return out
    if bpm(row):
        out["bpm"] = bpm(row)
    if energy(row):
        out["energy"] = energy(row)
    stepped = pace(row, *pace_range) if pace_range else None
    if stepped:
        out["pace"], out["stride"] = stepped
    return out


def fits(row: Optional[dict], pace_range=None, energy_level: Optional[str] = None) -> bool:
    """Whether a song is known to fit what a scene asked for. A song that was not
    measured never fits: the point of asking is to be sure."""
    if not row:
        return False
    if pace_range and not pace(row, *pace_range):
        return False
    return not energy_level or energy(row) == energy_level


def load(store: Store) -> dict:
    """Catalog id -> measurements, for every catalog song whose recording was measured."""
    with store.read() as db:
        return {
            r["catalog_id"]: dict(r)
            for r in db.execute(
                "SELECT c.catalog_id, a.* FROM catalog_tracks c "
                "JOIN audio_features a ON a.isrc = c.isrc"
            )
        }


def _clean(item) -> tuple:
    if not isinstance(item, dict):
        raise ValueError("not an object")
    isrc, analysed = item.get("isrc"), item.get("analysed_at")
    if not isinstance(isrc, str) or not ISRC.fullmatch(isrc):
        raise ValueError("isrc")
    # A stamp that sorts after every real one would keep later measurements out
    # for good, so it has to be a real moment that is not in the future.
    if not isinstance(analysed, str) or not STAMP.fullmatch(analysed) or analysed > utcnow():
        raise ValueError("analysed_at")
    try:
        time.strptime(analysed, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("analysed_at") from None
    values = []
    for field, (low, high) in RANGES.items():
        value = item.get(field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(field)
            if not low <= value <= high or not math.isfinite(value):
                raise ValueError(field)
            if field == "meter" and value != int(value):
                raise ValueError(field)
            value = int(value) if field == "meter" else float(value)
        values.append(value)
    return (isrc, *values, analysed)


def import_file(store: Store, path: Path) -> dict:
    """Bring the analysis tool's export into ``audio_features``. A line is taken
    whole or refused, and a refusal names the line and the field, never the
    content; a newer measurement of a recording replaces the older one. Nothing
    is written if the file cannot be read."""
    rows, refused = [], []
    with open(path, "rb") as handle:
        for number, raw in enumerate(handle, 1):
            if not raw.strip():
                continue
            try:
                rows.append(_clean(json.loads(raw.decode("utf-8"))))
            except (ValueError, TypeError, OverflowError, RecursionError) as error:
                # ValueError is also what bytes that are not UTF-8 or not JSON raise
                reason = str(error) if str(error) in (*FIELDS, "isrc", "analysed_at") else "json"
                refused.append({"line": number, "field": reason})
    now = utcnow()
    columns = ("isrc", *FIELDS, "analysed_at")
    with store.tx() as db:
        before = db.total_changes
        db.executemany(
            f"INSERT INTO audio_features({', '.join(columns)}, imported_at) "
            f"VALUES({', '.join('?' for _ in columns)}, ?) ON CONFLICT(isrc) DO UPDATE SET "
            + ", ".join(f"{c}=excluded.{c}" for c in (*columns[1:], "imported_at"))
            + " WHERE excluded.analysed_at >= audio_features.analysed_at",
            [(*row, now) for row in rows],
        )
        stored = db.total_changes - before
    return {
        "lines": len(rows) + len(refused),
        "accepted": len(rows),
        "stored": stored,  # less than accepted when the table already had a newer one
        "refused": len(refused),
        "refusals": refused[:10],
        **coverage(store),
    }


def coverage(store: Store) -> dict:
    """How much of the library is measured, and what the measurements allow."""
    with store.read() as db:
        recordings = db.execute("SELECT COUNT(*) FROM audio_features").fetchone()[0]
        library = {
            r[0]
            for r in db.execute(
                "SELECT l.catalog_id FROM local_tracks t JOIN track_links l USING(persistent_id) "
                "WHERE t.removed_at IS NULL AND l.catalog_id IS NOT NULL"
            )
        }
    measured = {cid: row for cid, row in load(store).items() if cid in library}
    levels = [energy(row) for row in measured.values()]
    return {
        "recordings": recordings,
        "library_songs": len(library),
        "measured": len(measured),
        "with_bpm": sum(1 for row in measured.values() if bpm(row)),
        "tempo_trusted": sum(1 for row in measured.values() if tempo_agreement(row)),
        "walking_pace": sum(1 for row in measured.values() if pace(row, 100, 135)),
        "energy": {name: levels.count(name) for name in ("calm", "mid", "lively")},
    }
