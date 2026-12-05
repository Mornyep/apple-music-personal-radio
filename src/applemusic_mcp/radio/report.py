"""How an edition went: what the listener did with each of its songs while it was
on its playlist — starred, played, skipped, or not played at all.

Nothing is stored. An edition's time on air runs from its publication to the next
publication on the same playlist; what was observed in that time (Music.app's
counters moving, the recently-played list, stars) is read again whenever somebody
asks, so a play that arrives late from the phone still counts.

A play in that time need not have come from the playlist itself: the same song
played from the library counts too. That is fine for what this is for — telling
the DJ what the listener took to and what they passed over. And "not played" says
little: the listener may simply not have got that far.

Except inside a listening run (``listening_run``): where the listener went through
an edition in order, a song in the middle that was not played was passed over — a
"hole". Holes are far more common than explicit skips, so they rest a song like a
skip does (``resting``); they are not reported to the DJ as a judgement on the song.
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
from typing import Optional

from . import editions, feedback, pool
from .store import Store, utcnow

ON_AIR = ("published", "published_unverified")
REST_DAYS = 14  # a song skipped (or passed over in a run) on air sits out this long
LATELY_DAYS = 7
HEARD = ("played", "starred")  # results that mean the listener heard the song
# A listening run (``listening_run``): at least RUN_MIN songs of an edition played
# while it was on air, in playlist order with no more than RUN_GAP positions from one
# to the next. Three in order is the shortest stretch that reads as "went through the
# playlist" rather than a song or two picked from the library; a gap of four still
# lets a few unreported plays (the phone's counts reach the Mac late, or not at all)
# sit inside one run. In the 2026-11 data the songs inside runs were heard 88 % of
# the time, so a song passed over there was passed over.
RUN_GAP, RUN_MIN = 4, 3
# "How far does the listener get": from editions of the last REACH_DAYS that have
# been replaced since and have a listening run, each counting as far as its run
# went; a show's own last REACH_EDITIONS when there are at least REACH_MIN of them,
# otherwise all shows together. Editions from before the meta value ``reach_since``
# do not count (see ``reach``).
REACH_DAYS, REACH_EDITIONS, REACH_MIN = 14, 5, 3
# What the radio aired itself, in any show: looked back EXPOSURE_DAYS. A song is
# "cooling" — not offered again, flagged when found by a search — while it is on a
# playlist, for COOL_HOURS after it last went on air, or when it went on air
# WORN_TIMES or more in those days (unless the listener played it of their own
# accord in that time, see ``exposure``).
EXPOSURE_DAYS, COOL_HOURS, WORN_TIMES = 14, 72, 3
# A show that goes out only on occasions keeps its last edition on its playlist
# until the next occasion — weeks. Its songs count as "on a playlist" only for this
# many days after it went out; after that the ordinary rules apply. (The special of
# 2026-11-15 rested its 19 songs, five of them songs the listener plays most, for
# three weeks.)
SPECIAL_HANG_DAYS = 3
# A song the listener went past without hearing it — a hole in an edition's listening
# run (``listening_run``) — in NOT_LANDING_AIRINGS editions within NOT_LANDING_DAYS, and
# not played anywhere since the first of them, is not landing: it rests until
# NOT_LANDING_DAYS after the last of them, or until it is played. Only such airings
# count. One after where the listener stopped, in an edition nobody went through, or in
# an occasions-only show's (see ``resting``) says nothing about the song: in 2026-11 most
# songs aired again and again unheard were aired where nobody listened, among them songs
# the listener starred and plays often. A song the listener starred or said they love
# never rests for this.
NOT_LANDING_AIRINGS, NOT_LANDING_DAYS = 3, 30
# Where a play counts as the listener's own (``exposure``): Music.app's counters,
# which carry the time of the play. The recently-played list is left out: it knows
# the time only to the hour, and when the list shifts it reports old plays as new
# ones (most of its events since 2026-11-19 were such), so it cannot say whether a
# song was on air when it was played.
OWN_PLAY_SOURCES = ("mac_delta",)
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Why a song the radio brought in left the library again, in words for the DJ. A
# song that went because its whole playlist was deleted, or that was never heard,
# says nothing about taste and is not mentioned. Nor is a daily show's song that
# went as "heard, not starred": until 2026-11-12 that happened the moment the show
# moved on, to every song the listener had heard, so it says nothing either.
_LEFT = {
    "not_played_again": "听过，之后一周没再听，也没点星",
    "heard_not_starred": "听过，没点星",
    "taken_out_of_playlist": "被听众从歌单里拿掉",
    None: "听众说不留",
}
# ... and why one stayed.
_STAYED = {
    "starred": "点了星",
    "played_again": "隔天又听了",
    "in_your_playlist": "被听众放进了自己的歌单",
    None: "听众说留下",
}


def _ago(now: Optional[str], days: int) -> str:
    then = dt.datetime.strptime(now or utcnow(), _FORMAT) - dt.timedelta(days=days)
    return then.strftime(_FORMAT)


def _occasions_only(shows) -> set:
    """The shows that go out only on occasions, when ``shows`` is the configured
    themes (``config["themes"]``); none when it is just a list of keys."""
    if not isinstance(shows, dict):
        return set()
    return {
        key for key, spec in shows.items() if isinstance(spec, dict) and spec.get("occasions_only")
    }


def on_air_times(store: Store, edition: dict) -> Optional[tuple]:
    """``(from, to)``; ``to`` is None while the edition is still the one on its
    playlist. None for an edition that never reached Apple Music."""
    start = edition.get("published_at")
    if not start or edition.get("status") not in ON_AIR:
        return None
    with store.read() as db:
        following = db.execute(
            "SELECT MIN(published_at) FROM editions WHERE theme=? AND id != ? "
            f"AND published_at > ? AND status IN ({','.join('?' for _ in ON_AIR)})",
            (edition["theme"], edition["id"], start, *ON_AIR),
        ).fetchone()[0]
    return start, following


def results(store: Store, edition: dict) -> Optional[dict]:
    """Per song: ``result`` (starred / played / skipped / not_played), ``plays`` and
    ``skips``; plus the counts and the time on air. None if it was never on air.

    Several sources can report the same play (the Mac's counters, the recently
    played list), so per song the largest count any one source saw is taken."""
    times = on_air_times(store, edition)
    if times is None:
        return None
    start, end = times
    ids = [str(x) for x in edition["track_ids"]]
    seen = {cid: {"play": {}, "skip": {}} for cid in ids}
    starred: dict = {}
    marks = ",".join("?" for _ in ids) or "''"
    with store.read() as db:
        by_name = {
            feedback.track_key(r["name"], r["artist"]): r["catalog_id"]
            for r in db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks "
                f"WHERE catalog_id IN ({marks})",
                ids,
            )
            if r["name"]
        }

        def song(catalog_id, name, artist):
            """Which song of the edition this is about, if any. A local track that
            is not linked to the catalog yet is recognised by title and artist."""
            if catalog_id in seen:
                return catalog_id
            return by_name.get(feedback.track_key(name, artist)) if name else None

        for e in db.execute(
            "SELECT e.kind, e.source, e.count, e.name, e.artist, "
            "COALESCE(e.catalog_id, l.catalog_id) AS catalog_id FROM play_events e "
            "LEFT JOIN track_links l ON l.persistent_id = e.persistent_id "
            "WHERE e.kind IN ('play', 'skip') AND e.occurred_at >= ? "
            "AND (? IS NULL OR e.occurred_at < ?)",
            (start, end, end),
        ):
            cid = song(e["catalog_id"], e["name"], e["artist"])
            if cid:
                tally = seen[cid][e["kind"]]
                tally[e["source"]] = tally.get(e["source"], 0) + (e["count"] or 1)
        for f in db.execute(
            "SELECT f.new_value, l.catalog_id, t.name, t.artist FROM flag_events f "
            "LEFT JOIN track_links l ON l.persistent_id = f.persistent_id "
            "LEFT JOIN local_tracks t ON t.persistent_id = f.persistent_id "
            "WHERE f.field='favorited' AND f.observed_at >= ? "
            "AND (? IS NULL OR f.observed_at < ?) ORDER BY f.observed_at, f.id",
            (start, end, end),
        ):
            cid = song(f["catalog_id"], f["name"], f["artist"])
            if cid:  # the last change in that time decides
                starred[cid] = str(f["new_value"]) in ("1", "True", "true")
        for p in db.execute(
            "SELECT catalog_id, name, artist FROM preferences WHERE verdict='love' "
            "AND scope='track' AND revoked_at IS NULL AND created_at >= ? "
            "AND (? IS NULL OR created_at < ?)",
            (start, end, end),
        ):
            cid = song(p["catalog_id"], p["name"], p["artist"])
            if cid:
                starred[cid] = True
    tracks, summary = {}, {"songs": len(ids), "starred": 0, "played": 0, "skipped": 0}
    for cid in ids:
        plays = max(seen[cid]["play"].values(), default=0)
        skips = max(seen[cid]["skip"].values(), default=0)
        result = (
            "starred"
            if starred.get(cid)
            else "played" if plays else "skipped" if skips else "not_played"
        )
        tracks[cid] = {"result": result, "plays": plays, "skips": skips}
    for outcome in ("starred", "played", "skipped", "not_played"):
        summary[outcome] = sum(1 for t in tracks.values() if t["result"] == outcome)
    return {
        "on_air": {"from": start, "to": end},
        "tracks": tracks,
        "summary": summary,
        "run": listening_run(edition, tracks),
    }


def listening_run(edition: dict, tracks: dict) -> Optional[dict]:
    """How far the listener went through an edition in order: the longest chain of
    its songs heard while it was on air (``tracks`` as ``results`` gives them),
    taken in playlist order, each no more than RUN_GAP positions after the one
    before — or None when no chain has RUN_MIN songs. A play or two from the
    library says nothing about the playlist; a chain does.

    ``first`` and ``last`` are positions (from 1), ``songs`` how many in the chain
    were heard, ``holes`` the positions between ``first`` and ``last`` that were not:
    the listener got past them without hearing them. Of equally long chains the
    earlier one is taken."""
    ids = [str(x) for x in edition["track_ids"]]
    heard = lambda cid: (tracks.get(cid) or {}).get("result") in HEARD  # noqa: E731
    best: list = []
    chain: list = []
    for position, cid in enumerate(ids, 1):
        if not heard(cid) or ids.index(cid) != position - 1:  # a repeat is not heard twice
            continue
        if chain and position - chain[-1] > RUN_GAP:
            chain = []
        chain.append(position)
        if len(chain) > len(best):
            best = list(chain)
    if len(best) < RUN_MIN:
        return None
    first, last = best[0], best[-1]
    return {
        "first": first,
        "last": last,
        "songs": len(best),
        "holes": [p for p in range(first, last + 1) if not heard(ids[p - 1])],
    }


def annotate(store: Store, shown: dict) -> dict:
    """Add the results to an edition as ``editions.detail`` describes it."""
    edition = editions.get(store, shown["id"])
    found = results(store, edition) if edition else None
    if not found:
        return shown
    return {
        **shown,
        "tracks": [{**t, **found["tracks"].get(str(t["id"]), {})} for t in shown["tracks"]],
        "report": {**found["summary"], "on_air": found["on_air"], "run": found["run"]},
    }


def _on_air_since(store: Store, since: str) -> list:
    with store.read() as db:
        ids = [
            r[0]
            for r in db.execute(
                f"SELECT id FROM editions WHERE status IN ({','.join('?' for _ in ON_AIR)}) "
                "AND published_at >= ? ORDER BY published_at DESC, id DESC",
                (*ON_AIR, since),
            )
        ]
    return [e for e in (editions.get(store, i) for i in ids) if e]


def resting(store: Store, now: Optional[str] = None, days: int = REST_DAYS, shows=None) -> set:
    """Songs that sit out for a while: skipped the last time they were on air, or
    passed over inside a listening run then (a hole, ``listening_run``) — and not
    played anywhere since.

    ``shows`` (the configured themes) names the shows that go out only on occasions:
    their editions stay up for weeks, and a song of theirs played from the library
    in that time counts as played on air, so a run through one proves nothing and
    its holes are not held against anything. An explicit skip still is."""
    special = _occasions_only(shows)
    latest: dict = {}  # per song: passed over the last time it was on air?, and since when
    for edition in _on_air_since(store, _ago(now, days)):
        found = results(store, edition)
        if not found:
            continue
        ids = [str(x) for x in edition["track_ids"]]
        run = found["run"] if edition["theme"] not in special else None
        holes = {ids[p - 1] for p in run["holes"]} if run else set()
        for cid, track in found["tracks"].items():
            passed = track["result"] == "skipped" or cid in holes
            latest.setdefault(cid, (passed, found["on_air"]["from"]))
    passed = {cid: since for cid, (out, since) in latest.items() if out}
    return set(passed) - _played_since(store, passed, now)


def _played_since(store: Store, since: dict, now: Optional[str] = None) -> set:
    """Of ``since`` ({catalog id: time}), the songs played anywhere from that time on
    (up to ``now``) — under that id, or by title and artist as ``results`` matches."""
    if not since:
        return set()
    marks = ",".join("?" for _ in since)
    with store.read() as db:
        by_name = {
            feedback.track_key(r["name"], r["artist"]): r["catalog_id"]
            for r in db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks "
                f"WHERE catalog_id IN ({marks})",
                list(since),
            )
            if r["name"]
        }
        plays = db.execute(
            "SELECT e.occurred_at, e.name, e.artist, "
            "COALESCE(e.catalog_id, l.catalog_id) AS catalog_id FROM play_events e "
            "LEFT JOIN track_links l ON l.persistent_id = e.persistent_id "
            "WHERE e.kind = 'play' AND e.occurred_at >= ? AND (? IS NULL OR e.occurred_at <= ?)",
            (min(since.values()), now, now),
        ).fetchall()
    found = set()
    for p in plays:
        cid = p["catalog_id"] if p["catalog_id"] in since else None
        cid = cid or (
            by_name.get(feedback.track_key(p["name"], p["artist"])) if p["name"] else None
        )
        if cid and p["occurred_at"] >= since[cid]:
            found.add(cid)
    return found


def reach(store: Store, theme_key: str, tracks: int, now: Optional[str] = None) -> Optional[dict]:
    """How far into an edition the listener usually gets, or None while too little
    is known.

    Only editions that are over count (the one on its playlist now may still be
    listened to), and only those with a listening run (``listening_run``), each as
    far as its run went. An edition without one says nothing either way: a day
    without the radio, or a song or two played from the library — before
    2026-12, such stray plays (and plays credited to the wrong edition) cut the
    evening show from 20 songs to 10. With enough editions of this show (``of`` is
    ``this_show``) it is their median. Before that, all shows together say what
    share of an edition gets heard, and that share of this show's ``tracks`` is
    given (``of`` is ``all_shows``) — good enough to know where the front of an
    edition ends, not to change its length by."""
    # Editions made before this moment are left out: from 2026-11-12 to 2026-11-19
    # the DJ could not read its briefing and repeated the same songs, so what was
    # heard of those editions says nothing about how long an edition should be.
    since = max(_ago(now, REACH_DAYS), store.get_meta("reach_since") or "")
    over = []  # newest first: (show, songs, how far the run went)
    for edition in _on_air_since(store, since):
        found = results(store, edition)
        if found["on_air"]["to"] and found["run"]:
            over.append((edition["theme"], found["summary"]["songs"], found["run"]["last"]))
    own = [heard for theme, _, heard in over if theme == theme_key][:REACH_EDITIONS]
    if len(own) >= REACH_MIN:
        return {
            "typical_heard": round(statistics.median(own)),
            "editions": len(own),
            "of": "this_show",
        }
    over = over[: 2 * REACH_EDITIONS]
    if len(over) < REACH_MIN:
        return None
    share = sum(heard for _, _, heard in over) / sum(songs for _, songs, _ in over)
    return {
        "typical_heard": max(1, round(share * tracks)),
        "editions": len(over),
        "of": "all_shows",
    }


def lately(
    store: Store, programs: dict, now: Optional[str] = None, days: int = LATELY_DAYS
) -> dict:
    """For the DJ: how the last days' editions went, which songs were skipped or
    starred on air, and what became of the songs the radio brought into the library."""
    # as in ``reach``: what happened to editions from before ``reach_since`` is not evidence
    since = max(_ago(now, days), store.get_meta("reach_since") or "")
    shows, marked = [], {"skipped": {}, "starred": {}}
    for edition in _on_air_since(store, since):
        found = results(store, edition)
        show = programs.get(edition["theme"], edition["theme"])
        shows.append({"show": show, "date": edition["edition_date"], **found["summary"]})
        for cid, track in found["tracks"].items():
            if track["result"] in marked:
                marked[track["result"]].setdefault(cid, (show, edition["edition_date"]))
    wanted = [cid for group in marked.values() for cid in group]
    with store.read() as db:
        names = {
            r["catalog_id"]: (r["name"], r["artist"])
            for r in db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks WHERE catalog_id IN "
                f"({','.join('?' for _ in wanted) or chr(39) * 2})",
                wanted,
            )
        }
        settled = [
            r
            for r in db.execute(
                "SELECT name, artist, theme, decision, reason FROM radio_library_adds "
                "WHERE reviewed_at >= ? ORDER BY reviewed_at DESC LIMIT 30",
                (_ago(now, REST_DAYS),),
            )
            if not (r["reason"] == "heard_not_starred" and r["theme"] in programs)
        ]

    def listed(group: dict) -> list:
        return [
            {
                "name": names.get(cid, (None, None))[0],
                "artist": names.get(cid, (None, None))[1],
                "show": show,
                "date": date,
            }
            for cid, (show, date) in list(group.items())[:12]
        ]

    kept = [
        {"name": r["name"], "artist": r["artist"], "why": _STAYED.get(r["reason"], "留下了")}
        for r in settled
        if r["decision"] == "kept"
    ]
    removed = [
        {"name": r["name"], "artist": r["artist"], "why": _LEFT[r["reason"]]}
        for r in settled
        if r["decision"] == "removed" and r["reason"] in _LEFT
    ]

    return {
        "meaning": "最近几天各档节目挂在歌单上的期间，听众对其中歌曲的反应。"
        "skipped 是被跳过且没再听的，starred 是点了星的；not_played 多半只是没播到，不说明什么。"
        "new_songs 是电台带进资料库的歌后来留下了（kept）还是被移除了（removed），各附原因。",
        "editions": shows[:9],
        "skipped": listed(marked["skipped"]),
        "starred": listed(marked["starred"]),
        "new_songs": {"kept": kept[:10], "removed": removed[:10]},
    }


def exposure(
    store: Store, now: Optional[str] = None, days: int = EXPOSURE_DAYS, shows=None
) -> dict:
    """What the radio itself put on air lately — in ANY show, heard or not.

    Returns ``{"ids": {catalog id: record}, "keys": {title+artist key: record},
    "versions": {version key: record}}``. A record has ``hours`` (since the song
    last went on air; 0 while an edition that has it is still on its playlist),
    ``times`` (editions with it in the last ``days``) and ``cooling``. The same
    recording can sit in the catalog under several ids, so a song is also known by
    its title and artist (``feedback.track_key``); and its band, piano or live
    version is the same song here (``pool.airing_key``). This is the radio's own
    memory: Music.app's "last played" only moves when the listener actually hears
    a song. Nothing after ``now`` counts.

    A song is ``cooling`` while it is on a playlist, for COOL_HOURS after it last
    went on air, when it went on air WORN_TIMES or more in ``days`` — unless the
    listener also played it of their own accord in that time, at a moment it was
    on no playlist (OWN_PLAY_SOURCES) — or while it is not landing: passed over in
    listening runs again and again, and not starred (NOT_LANDING_AIRINGS). ``shows``
    (theme keys) limits "still on its playlist" to shows that exist: the last edition
    of a show that was removed from the configuration does not rest its songs for
    ever. When ``shows`` is the configured themes, the edition of a show that goes out
    only on occasions is on its playlist for SPECIAL_HANG_DAYS only, and is not looked
    at for songs passed over."""
    stamp = now or utcnow()
    moment = dt.datetime.strptime(stamp, _FORMAT)
    lately_from = _ago(stamp, days)
    special = _occasions_only(shows)
    # far enough back for a song that is still resting from not landing
    lookback = _ago(stamp, 2 * NOT_LANDING_DAYS)
    spans = _spans(store, moment, shows, since=lookback)
    songs = {cid for span in spans for cid in span["ids"]}
    with store.read() as db:
        names = {
            r["catalog_id"]: (r["name"], r["artist"])
            for r in db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks WHERE catalog_id IN "
                f"({','.join('?' for _ in songs) or chr(39) * 2}) AND name IS NOT NULL",
                list(songs),
            )
        }
        plays = db.execute(
            "SELECT e.source, e.occurred_at, e.name, e.artist, "
            "COALESCE(e.catalog_id, l.catalog_id) AS catalog_id FROM play_events e "
            "LEFT JOIN track_links l ON l.persistent_id = e.persistent_id "
            "WHERE e.kind = 'play' AND e.occurred_at >= ? AND e.occurred_at <= ?",
            (lookback, stamp),
        ).fetchall()
        starred_ids, starred = _starred(db)
    # one song under several ids, or in several versions, has one history
    group = {cid: pool.airing_key(*names[cid]) if cid in names else f"id:{cid}" for cid in songs}
    starred |= {group[cid] for cid in songs if cid in starred_ids}
    passed: dict = {}  # per edition: the songs passed over in its listening run

    def passed_over(span: dict) -> set:
        if span["id"] not in passed:
            edition = None if span["theme"] in special else editions.get(store, span["id"])
            found = results(store, edition) if edition else None
            run = found["run"] if found else None
            ids = [str(x) for x in edition["track_ids"]] if run else []
            passed[span["id"]] = {ids[p - 1] for p in run["holes"]} if run else set()
        return passed[span["id"]]

    history: dict = {}
    for span in spans:
        for cid in span["ids"]:
            song = history.setdefault(
                group[cid], {"hours": None, "lately": set(), "aired": {}, "plays": []}
            )
            song["aired"][span["id"]] = span
            if span["hanging"] or span["from"] >= lately_from:
                hours = 0.0 if span["hanging"] else _hours(moment, span["from"])
                song["hours"] = hours if song["hours"] is None else min(song["hours"], hours)
            if span["from"] >= lately_from:
                song["lately"].add(span["id"])
    for p in plays:
        key = group.get(p["catalog_id"]) or (
            pool.airing_key(p["name"], p["artist"]) if p["name"] else None
        )
        if key in history:
            history[key]["plays"].append(p)
    records: dict = {}
    for key, song in history.items():
        aired = sorted(span["from"] for span in song["aired"].values())
        heard = max((p["occurred_at"] for p in song["plays"]), default="")
        # every airing first, which is cheap and rules out most songs; then only the
        # airings since it was last heard where the listener went past it (an edition's
        # results are worked out only for these, once each)
        not_landing = (
            key not in starred
            and _not_landing(aired, heard, moment)
            and _not_landing(
                sorted(
                    span["from"]
                    for span in song["aired"].values()
                    if span["from"] > heard and any(group[cid] == key for cid in passed_over(span))
                ),
                heard,
                moment,
            )
        )
        if song["hours"] is None and not not_landing:
            continue  # nothing lately, and not resting for anything older
        own = any(  # played by the listener at a moment it was on no playlist
            p["source"] in OWN_PLAY_SOURCES
            and p["occurred_at"] >= lately_from
            and not any(
                span["from"] <= p["occurred_at"] < (span["to"] or "~")
                for span in song["aired"].values()
            )
            for p in song["plays"]
        )
        hours = song["hours"] if song["hours"] is not None else _hours(moment, aired[-1])
        times = len(song["lately"])
        records[key] = {
            "hours": hours,
            "times": times,
            "cooling": hours < COOL_HOURS or (times >= WORN_TIMES and not own) or not_landing,
        }
    by_id, by_key, by_version = {}, {}, {}
    for cid, key in group.items():
        if key in records:
            by_id[cid] = records[key]
            if cid in names:
                by_key[feedback.track_key(*names[cid])] = records[key]
                by_version[key] = records[key]
    return {"ids": by_id, "keys": by_key, "versions": by_version}


def _hours(moment: dt.datetime, since: str) -> float:
    return max(0.0, (moment - dt.datetime.strptime(since, _FORMAT)).total_seconds() / 3600)


def _spans(store: Store, moment: dt.datetime, shows=None, since: str = "") -> list:
    """The editions that went on air from ``since`` up to ``moment``, and any older
    one still hanging on its playlist, with when each was on its playlist:
    ``from``, ``to`` (None while it still is) and whether it is ``hanging`` there at
    ``moment``, as ``exposure`` describes it. Newest first."""
    special = _occasions_only(shows)
    stamp = moment.strftime(_FORMAT)
    with store.read() as db:
        rows = db.execute(
            "SELECT id, theme, track_ids, published_at FROM editions WHERE status IN "
            f"({','.join('?' for _ in ON_AIR)}) AND published_at <= ? "
            "ORDER BY published_at DESC, id DESC",
            (*ON_AIR, stamp),
        ).fetchall()
    spans, following = [], {}  # per show: when the edition after this one went out
    for r in rows:
        start = r["published_at"]
        try:
            dt.datetime.strptime(start, _FORMAT)
        except (TypeError, ValueError):  # a row somebody mended by hand: no reason to fail
            continue
        end = following.get(r["theme"])
        following[r["theme"]] = start
        if r["theme"] in special:  # on its playlist for a few days only, as far as resting goes
            until = dt.datetime.strptime(start, _FORMAT) + dt.timedelta(days=SPECIAL_HANG_DAYS)
            end = min(end or "~", until.strftime(_FORMAT))
        hanging = (end is None or end > stamp) and (shows is None or r["theme"] in shows)
        if start >= since or hanging:
            spans.append(
                {
                    "id": r["id"],
                    "theme": r["theme"],
                    "ids": list(dict.fromkeys(map(str, json.loads(r["track_ids"] or "[]")))),
                    "from": start,
                    "to": end,
                    "hanging": hanging,
                }
            )
    return spans


def _starred(db) -> tuple:
    """The songs the listener starred in Music.app or said they love: their catalog
    ids, and their ``pool.airing_key``s."""
    ids, keys = set(), set()
    for r in db.execute(
        "SELECT l.catalog_id, t.name, t.artist FROM local_tracks t "
        "LEFT JOIN track_links l USING(persistent_id) "
        "WHERE t.favorited = 1 AND t.removed_at IS NULL "
        "UNION ALL SELECT catalog_id, name, artist FROM preferences "
        "WHERE verdict = 'love' AND scope = 'track' AND revoked_at IS NULL"
    ):
        if r["catalog_id"]:
            ids.add(str(r["catalog_id"]))
        if r["name"]:
            keys.add(pool.airing_key(r["name"], r["artist"]))
    return ids, keys


def _not_landing(aired: list, heard: str, moment: dt.datetime) -> bool:
    """Whether a song that went on air at ``aired`` (sorted) — passed over there, as
    ``exposure`` counts it — and was last played at ``heard`` ("" for never) is not
    landing at ``moment``: NOT_LANDING_AIRINGS of those airings within NOT_LANDING_DAYS,
    none of them heard — no play anywhere since the first of them — and the last of
    them no more than NOT_LANDING_DAYS ago."""
    landing = dt.timedelta(days=NOT_LANDING_DAYS)
    unheard = [dt.datetime.strptime(a, _FORMAT) for a in aired if a > heard]
    span = NOT_LANDING_AIRINGS - 1
    return any(
        unheard[n + span] - unheard[n] <= landing and moment - unheard[n + span] <= landing
        for n in range(len(unheard) - span)
    )
