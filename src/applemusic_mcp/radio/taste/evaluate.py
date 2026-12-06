"""Replay the editions that went on air and ask how well each method would have
ranked their songs.

For every edition that was on air and has been replaced since, each method scores
the edition's songs from the history as it stood when the edition was drafted
(``History.as_of(cut)``, ``cut`` = the edition's ``created_at``, or its
``published_at`` if that is earlier), and the scores are compared with what happened
while the edition was on air. Not ``published_at`` alone: publishing adds the
edition's new songs to the library first, so a history cut there already shows
them "in the library, never played" — which the briefing did not know, and which
gives away which songs the DJ picked.

Labels (``LABEL_RULE``, a cascade model)
    What happened to each song is ``report.results`` — the radio's own reading of
    "heard while on air". The listener is taken to go down a playlist in order and
    stop somewhere; only the stretch they went through says anything. That stretch
    is the edition's listening run (``report.listening_run``, the radio's own
    definition of "went through it in order"). Inside it, a song heard is a
    positive and a song passed over a negative. Before the run's first song and
    after its last the song is *missing*, not a negative: the listener may never
    have got there. An edition without a run gives no labels.

One play, one edition
    Editions of different shows are on air at the same time, and ``report.results``
    credits a play of a song to every edition that has it on its playlist then. So
    a song that was also on another edition's playlist while this one was on air
    (same id, or same title and artist) is left out of this edition — heard or not,
    so that what is left out does not depend on the outcome — and it does not count
    as heard when the listening run is worked out, so a play credited elsewhere
    cannot stretch the run either.

Which editions
    On air and replaced since; on air at least ``MIN_ON_AIR_HOURS`` and at most
    ``MAX_ON_AIR_DAYS`` (an edition that hung on its playlist for weeks, such as an
    occasions-only show's, says little about its songs); and published after the
    Mac collector's first reading (``local_baseline_at``), before which Music.app's
    counters cannot be rolled back.

Metric
    AUC within editions: of all (heard, passed over) pairs of songs in the same
    edition, the share where the heard one scored higher, ties counting half.
    Scores of different editions are never compared — they come from different
    moments. The 95 % interval is a percentile bootstrap over editions
    (``RESAMPLES`` draws of the editions with replacement; the same draws for every
    method). Two groups: ``all`` songs, and ``new`` — songs never played before the
    cut (``SongFacts.heard``). Only editions with both a positive and a negative
    in the group give pairs (``informative_editions``). A group with fewer than
    ``MIN_POSITIVES`` positives, ``MIN_NEGATIVES`` negatives, ``MIN_PAIRS`` pairs or
    ``MIN_EDITIONS`` informative editions is reported as ``insufficient_data`` with
    counts only. ``tied_share`` is the share of pairs a method scored the same; a
    method that ties every pair (``play_count`` on never-played songs) is reported
    as ``constant_scores`` instead of a meaningless 0.5.

The report holds numbers, method names and fixed words only: no song, artist,
playlist or edition, no id and no date — the dates only as the number of days the
editions span. It is meant to be pasted into a public discussion.
"""

from __future__ import annotations

import datetime as dt
import math
import random
import re
from dataclasses import dataclass, field
from typing import Optional

from .. import editions, feedback, report
from ..store import iso
from . import registry
from .history import History, Song

SCHEMA = "taste-eval/1"
LABEL_RULE = "cascade-listening-run/1"
MIN_ON_AIR_HOURS = 1
MAX_ON_AIR_DAYS = 7
MIN_POSITIVES = MIN_NEGATIVES = 10
MIN_EDITIONS = 5  # informative ones: with at least one (positive, negative) pair
MIN_PAIRS = 30
RESAMPLES = 2000
GROUPS = ("all", "new")
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_CODE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


@dataclass
class Case:
    """One edition that gives labels: its songs in order (each once) and, for the
    labelled ones, 1 (heard) or 0 (passed over)."""

    edition: int
    published_at: str
    cut: str  # what the history may show: up to (not including) this moment
    songs: list
    labels: dict = field(default_factory=dict)  # song id -> 0 / 1


def _time(stamp: str) -> dt.datetime:
    return dt.datetime.strptime(stamp, _FORMAT)


def _keys(song_id: str, names: dict) -> set:
    found = {song_id}
    if song_id in names and names[song_id][0]:
        found.add(feedback.track_key(*names[song_id]))
    return found


def cases(store) -> tuple:
    """The editions that give labels, and counts of what was left out and why."""
    with store.read() as db:
        ids = [
            r[0]
            for r in db.execute(
                f"SELECT id FROM editions WHERE status IN ({','.join('?' for _ in report.ON_AIR)}) "
                "AND published_at IS NOT NULL ORDER BY published_at, id",
                report.ON_AIR,
            )
        ]
    aired = []
    for edition_id in ids:
        edition = editions.get(store, edition_id)
        times = report.on_air_times(store, edition) if edition else None
        if not times:
            continue
        try:
            _time(times[0])
            if times[1]:
                _time(times[1])
        except (TypeError, ValueError):  # a row mended by hand: leave it out
            continue
        aired.append((edition, times[0], times[1]))
    every = {str(x) for edition, _, _ in aired for x in edition["track_ids"]}
    with store.read() as db:
        names = {
            str(r[0]): (r[1], r[2])
            for r in db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks WHERE catalog_id IN "
                f"({','.join('?' for _ in every) or chr(39) * 2})",
                sorted(every),
            )
        }
    keys = {
        edition["id"]: set().union(*(_keys(str(x), names) for x in edition["track_ids"]))
        for edition, _, _ in aired
    }
    baseline = store.get_meta("local_baseline_at")
    count = {k: 0 for k in ("on_air", "still_on_air", "too_short", "too_long",
                            "before_history", "without_listening_run", "used")}  # fmt: skip
    slots = {k: 0 for k in ("aired", "labelled", "missing", "concurrent", "repeated")}
    found_cases = []
    for edition, start, end in aired:
        count["on_air"] += 1
        if end is None:
            count["still_on_air"] += 1
            continue
        hours = (_time(end) - _time(start)).total_seconds() / 3600
        if hours < MIN_ON_AIR_HOURS:
            count["too_short"] += 1
            continue
        if hours > MAX_ON_AIR_DAYS * 24:
            count["too_long"] += 1
            continue
        if baseline and start < baseline:
            count["before_history"] += 1
            continue
        ids_in_order = [str(x) for x in edition["track_ids"]]
        slots["aired"] += len(ids_in_order)
        others = [
            keys[other["id"]]
            for other, o_start, o_end in aired
            if other["id"] != edition["id"] and o_start < end and start < (o_end or "~")
        ]
        concurrent = {
            cid for cid in ids_in_order if any(_keys(cid, names) & other for other in others)
        }
        found = report.results(store, edition)
        seen_as = {
            cid: ({**t, "result": "concurrent"} if cid in concurrent else t)
            for cid, t in found["tracks"].items()
        }
        run = report.listening_run(edition, seen_as)
        if run is None:
            count["without_listening_run"] += 1
            slots["missing"] += len(ids_in_order)
            continue
        count["used"] += 1
        drafted = iso(edition.get("created_at"))
        case = Case(edition["id"], start, min(filter(None, [drafted, start])), [])
        first, last = run["first"], run["last"]
        slots["missing"] += len(ids_in_order) - (last - first + 1)
        for position, cid in enumerate(ids_in_order, 1):
            if ids_in_order.index(cid) != position - 1:
                if first <= position <= last:
                    slots["repeated"] += 1
                continue
            case.songs.append(Song(cid, *names.get(cid, (None, None))))
            if not first <= position <= last:
                continue
            if cid in concurrent:
                slots["concurrent"] += 1
                continue
            case.labels[cid] = 1 if found["tracks"][cid]["result"] in report.HEARD else 0
            slots["labelled"] += 1
        found_cases.append(case)
    return found_cases, {"editions": count, "slots": slots}


def _code(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if _CODE.fullmatch(name) else "Error"


def _scores(method, snapshot, songs, rng) -> list:
    """Run one method and check what it gives back: one finite number per song."""
    got = list(method(snapshot, list(songs), rng))
    if len(got) != len(songs):
        raise ValueError("WRONG_NUMBER_OF_SCORES")
    out = []
    for value in got:
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not number or not math.isfinite(value):
            raise ValueError("SCORE_NOT_A_FINITE_NUMBER")
        out.append(float(value))
    return out


def _pairs(scores: dict, labels: dict) -> tuple:
    """(wins, pairs, ties) over the (positive, negative) pairs of one edition; a tie
    is half a win."""
    positive = [scores[s] for s, y in labels.items() if y]
    negative = [scores[s] for s, y in labels.items() if not y]
    ties = sum(1 for a in positive for b in negative if a == b)
    wins = sum(1 for a in positive for b in negative if a > b) + 0.5 * ties
    return wins, len(positive) * len(negative), ties


def _percentile(ordered: list, q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default)."""
    at = (len(ordered) - 1) * q
    low = math.floor(at)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def evaluate(
    store,
    methods: Optional[list] = None,
    seed: str = "taste-eval",
    resamples: int = RESAMPLES,
    history: Optional[History] = None,
    options: Optional[dict] = None,
) -> dict:
    """The report (see the module text). ``methods``: registered names, all of them
    when None. ``options``: keyword arguments for a method, by its name (such as
    ``{"embedding_knn": {"vectors": {...}}}``). ``store`` is only read."""
    methods = list(dict.fromkeys(methods or registry.names()))
    for name in methods:
        registry.get(name)  # an unknown name fails before any work is done
    found, counts = cases(store)
    history = history or History.load(store)
    errors: dict = {}
    # per group, per edition: {"labels": {...}, "scores": {method: {song: score}}}
    rows: dict = {g: [] for g in GROUPS}
    for case in found:
        snapshot = history.as_of(case.cut)
        new = {s.id for s in case.songs if s.id in case.labels and not snapshot.facts(s).heard}
        scored: dict = {}
        for name in methods:
            if name in errors:
                continue
            rng = random.Random(f"{seed}/{name}/{case.edition}")
            try:
                method = registry.get(name, **(options or {}).get(name, {}))
                values = _scores(method, snapshot, case.songs, rng)
            except Exception as exc:  # one method failing does not stop the others
                errors[name] = _code(exc)
                continue
            scored[name] = {s.id: v for s, v in zip(case.songs, values)}
        for group in GROUPS:
            labels = {s: y for s, y in case.labels.items() if group == "all" or s in new}
            if labels:
                rows[group].append(
                    {"labels": labels, "scores": scored, "published_at": case.published_at}
                )
    report_groups = {}
    for group in GROUPS:
        report_groups[group] = _group(rows[group], methods, errors, f"{seed}/{group}", resamples)
    return {
        "schema": SCHEMA,
        "label": LABEL_RULE,
        "metric": "auc_within_edition",
        "interval": {
            "level": 0.95,
            "method": "percentile_bootstrap_over_editions",
            "resamples": resamples,
        },
        "thresholds": {
            "min_positives": MIN_POSITIVES,
            "min_negatives": MIN_NEGATIVES,
            "min_informative_editions": MIN_EDITIONS,
            "min_pairs": MIN_PAIRS,
            "min_on_air_hours": MIN_ON_AIR_HOURS,
            "max_on_air_days": MAX_ON_AIR_DAYS,
        },
        **counts,
        "groups": report_groups,
    }


def _group(rows: list, methods: list, errors: dict, seed: str, resamples: int) -> dict:
    positives = sum(sum(r["labels"].values()) for r in rows)
    samples = sum(len(r["labels"]) for r in rows)
    stamps = sorted(r["published_at"] for r in rows)
    sizes = [(sum(r["labels"].values()), len(r["labels"])) for r in rows]
    pairs = sum(p * (n - p) for p, n in sizes)
    informative = sum(1 for p, n in sizes if 0 < p < n)
    out = {
        "samples": samples,
        "positives": positives,
        "negatives": samples - positives,
        "editions": len(rows),
        "informative_editions": informative,
        "pairs": pairs,
        "span_days": (
            round((_time(stamps[-1]) - _time(stamps[0])).total_seconds() / 86400) if stamps else 0
        ),
    }
    enough = (
        positives >= MIN_POSITIVES
        and samples - positives >= MIN_NEGATIVES
        and informative >= MIN_EDITIONS
        and pairs >= MIN_PAIRS
    )
    out["status"] = "ok" if enough else "insufficient_data"
    rng = random.Random(f"{seed}/bootstrap")
    draws = [[rng.randrange(len(rows)) for _ in rows] for _ in range(resamples)] if enough else []
    per_method = {}
    for name in methods:
        if name in errors:
            per_method[name] = {"status": "error", "error": errors[name]}
            continue
        if not enough:
            per_method[name] = {"auc": None, "ci95": None}
            continue
        per_edition = [_pairs(r["scores"][name], r["labels"]) for r in rows]
        tied = sum(t for _, _, t in per_edition) / pairs
        if tied == 1:
            per_method[name] = {
                "status": "constant_scores", "auc": None, "ci95": None, "tied_share": 1.0,
            }  # fmt: skip
            continue
        point = sum(w for w, _, _ in per_edition) / pairs
        values = []
        for draw in draws:
            w = sum(per_edition[i][0] for i in draw)
            p = sum(per_edition[i][1] for i in draw)
            if p:
                values.append(w / p)
        values.sort()
        ci = (
            [round(_percentile(values, 0.025), 3), round(_percentile(values, 0.975), 3)]
            if len(values) >= resamples / 2
            else None
        )
        per_method[name] = {"auc": round(point, 3), "ci95": ci, "tied_share": round(tied, 3)}
    out["methods"] = per_method
    return out
