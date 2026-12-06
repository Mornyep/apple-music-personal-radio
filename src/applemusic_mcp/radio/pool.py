"""Taste profile and candidate pool: the material a DJ picks from.

Nothing here decides an edition. The pool is a scored, varied shortlist with the
facts behind every entry (plays, skips, last played, where it came from), and the
profile is a compact description of the listener. Both read the local database
only.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import re
import time
import unicodedata
from collections import defaultdict
from typing import Optional

from . import audio, feedback, websync
from .store import Store

UNAVAILABLE = {"no longer available", "error", "removed"}
# Share of the pool per bucket; a bucket that runs short hands its places on.
MIX = {"current": 0.30, "steady": 0.20, "rediscover": 0.20, "fresh": 0.10, "discovery": 0.20}
FRESH_DAYS, CURRENT_DAYS, STEADY_DAYS = 45, 30, 120
SKIP_PRONE_MIN_SKIPS, SKIP_PRONE_RATE = 3, 0.5
# A group of artists is one "circle" in the taste profile when at least this share
# of its plays comes from songs that credit two or more of its members.
CIRCLE_SHARE = 0.5
# Where a song from outside the library may come from. Songs that only Apple's
# personal recommendations pointed at are not offered: the listener finds them poor.
DISCOVERY_SOURCES = ("latest_release", "similar_artist", "artist_top", "lastfm_similar")
# Share of the outside-the-library places kept for songs found through Last.fm, when
# the owner has turned that on (``lastfm``). They are few next to the catalog's
# own lists and would hardly ever be drawn otherwise; with none, nothing changes.
LASTFM_SHARE = 0.25
# Songs from outside the library that one album may put into a pool. Drawn track by
# track, a fifteen-track game soundtrack took 6 or 7 of every show's 16 places on
# 2026-12-04; at two, the 16 places are shared by at least eight albums.
ALBUM_CAP = 2
# Share of the outside-the-library places new releases may take (it was half). From
# 2026-11-19 to 12-04 new releases filled 18 places on air and none of them was heard.
NEW_RELEASE_SHARE = 0.25


AIRED_MEANING = (
    "aired_days_ago / aired_14d：电台自己（任何一档）上一次放这首歌是几天前、近 14 天放了几次，"
    "和听众有没有听到无关（played_days_ago 才是听众上次听它的时间）；没有这两项就是近 14 天没放过。"
    "resting 为 true 的歌正在歇着——还挂在某一档的歌单上、近三天放过、14 天里放了三次以上"
    "（听众自己另外在听的除外）、或一个月里三次在听众顺着听时被略过（点过星的除外）——"
    "不要用。不带 resting 的，这两项只是参考。"
)
# What marks the end of a title as a version of a song rather than another song:
# "(Piano ver.)", "[Live]", " - Instrumental", "-TV size-", "～バンドVer.～", "(2024 Mix)",
# "(Remastered 2014)", "(Off vocal ver.)", "(Game Size Ver)". Only a suffix in brackets,
# between dashes or tildes, or after " - " is looked at (``_SUFFIX``), and only when it
# holds one of these words — whole words in Latin letters, so "Forever" or "Silver" is
# not "ver"; in katakana not part of a longer word, so 「ガールズバンドクライ」 is not
# "バンド". Except バージョン / ヴァージョン, which Japanese titles mostly write as one
# word with the kind of version — 「ピアノバージョン」「カラオケバージョン」
# 「20周年アニバーサリーバージョン」: they may end a longer word, only not コンバージョン,
# インバージョン or ダイバージョン. Kept short on purpose: "(feat. …)", "(Cover)",
# "(Re-Recording)" or "(Movie edit.)" may be a song of its own and stay part of the title.
VERSION_WORDS = re.compile(
    r"(?<![a-z])(?:ver|version|live|piano|band|acoustic|instrumental|inst|size|"
    r"short|mix|remix|remaster|remastered|off ?vocal|karaoke)(?![a-z])"
    r"|(?<![\u30a1-\u30fa\u30fc])(?:ライブ|ライヴ|ピアノ|バンド|アコースティック|"
    r"インスト|インストゥルメンタル|サイズ|ショート|ミックス|リミックス|リマスター|オフボーカル|"
    r"オフヴォーカル|カラオケ)(?![\u30a1-\u30fa\u30fc])"
    r"|(?<!コン)(?<!イン)(?<!ダイ)(?:バージョン|ヴァージョン)(?![\u30a1-\u30fa\u30fc])"
)
_SUFFIX = re.compile(  # the last bracketed, dashed or tilded part of a (casefolded) title
    r"(?:\(([^()]*)\)|\[([^\[\]]*)\]|【([^【】]*)】|\s[-–—]\s+([^-–—()\[\]]+)"
    r"|[-~〜]([^-~〜()\[\]]+)[-~〜])\s*$"
)
# ... and without brackets, only this: one word and "ver." or "version" at the very end
# ("Turn The World Upside Down Band Ver.", "あいらびゅ♡ しおver."), or a word that cannot
# be part of a song's own name ("天天天国地獄国 Instrumental"). Not a bare "Live" or
# "Mix": "Long Live", "Remix" may be what the song is called.
_BARE = re.compile(
    r"\s+(?:\S*?\s*(?<![a-z])(?:ver\.?|version)|instrumental|inst\.?|off ?vocal|karaoke|"
    r"tv ?size|tv ?サイズ|インスト|インストゥルメンタル|オフボーカル|オフヴォーカル|カラオケ)\s*$"
)


def airing_key(name: Optional[str], artist: Optional[str]) -> str:
    """The key the radio's airing record (``report.exposure``) knows a song by
    besides its id: title and artist as ``feedback.track_key``, with any version
    suffix (``VERSION_WORDS``) taken off the title — so the band, piano and live
    takes of one song share one history. Not for anything else: the library is
    matched by ``feedback.track_key``, where a piano version is another recording."""
    title = unicodedata.normalize("NFKC", name or "").casefold().strip()
    while True:
        found = _SUFFIX.search(title)
        if found and VERSION_WORDS.search(next(g for g in found.groups() if g is not None)):
            cut = found.start()
        else:
            found = _BARE.search(title)
            if not found:
                break
            cut = found.start()
        shorter = title[:cut].rstrip()
        if not feedback.norm(shorter):  # never strip a title down to nothing
            break
        title = shorter
    return feedback.track_key(title, artist)


def aired(found: Optional[dict], catalog_id, name=None, artist=None) -> Optional[dict]:
    """One song's record in ``report.exposure`` — what the radio itself aired
    lately — looked up by id, or else by title and artist (one recording can sit
    in the catalog under several ids), or else as a version of a song that was
    aired (``airing_key``)."""
    if not found:
        return None
    record = found["ids"].get(str(catalog_id))
    if record is None and name:
        record = found["keys"].get(feedback.track_key(name, artist))
        if record is None and found.get("versions"):
            record = found["versions"].get(airing_key(name, artist))
    return record


def aired_facts(record: Optional[dict]) -> dict:
    """That record as facts on a candidate; nothing for a song that was not aired.
    ``resting`` marks the ones that are cooling — the only ones not to be used."""
    if not record:
        return {}
    facts = {"aired_days_ago": int(record["hours"] // 24), "aired_14d": record["times"]}
    return {**facts, "resting": True} if record["cooling"] else facts


def library_ids(db) -> set:
    """Catalog ids the library holds, as far as this Mac knows: the cloud library
    (synced only once a week), Music.app's own tracks, and what the radio itself
    brought in and has not removed again. Without the last two a song the radio
    added yesterday still read as "not in the library yet" — and was added, and
    announced as new, again and again."""
    found: set = set()
    for sql in (
        "SELECT catalog_id FROM library_songs WHERE removed_at IS NULL AND catalog_id IS NOT NULL",
        "SELECT l.catalog_id FROM track_links l JOIN local_tracks t USING(persistent_id) "
        "WHERE t.removed_at IS NULL AND l.catalog_id IS NOT NULL",
        "SELECT catalog_id FROM radio_library_adds WHERE COALESCE(decision, '') != 'removed'",
    ):
        found |= {str(r[0]) for r in db.execute(sql)}
    return found


def library_keys(db) -> set:
    """The library's songs by title and artist: the same recording is often in the
    catalog under several ids, and a search that returns another of them has not
    found a new song."""
    return {
        feedback.track_key(r["name"], r["artist"])
        for r in db.execute(
            "SELECT name, artist FROM local_tracks WHERE removed_at IS NULL AND name IS NOT NULL "
            "UNION SELECT name, artist FROM library_songs WHERE removed_at IS NULL "
            "AND name IS NOT NULL UNION SELECT name, artist FROM radio_library_adds "
            "WHERE COALESCE(decision, '') != 'removed' AND name IS NOT NULL"
        )
    }


# Songs the listener has never played that one edition may have: about ``share``
# of it (config ``new_share``), but never fewer than NEW_MIN or more than NEW_MAX.
NEW_MIN, NEW_MAX = 2, 4


def new_limit(tracks: int, share: float) -> int:
    """How many never-played songs (``unheard``) an edition of ``tracks`` songs may
    have — by the length of a draft when it is checked, by ``target_tracks`` in the
    briefing."""
    return min(NEW_MAX, max(NEW_MIN, math.floor(share * tracks + 0.5)))


def new_picks(tracks: list, count: int, seed: str) -> Optional[dict]:
    """Fill ``count`` of the edition's new-song slots by lot, among the candidates
    marked ``new``: a uniform draw without replacement, seeded by show and day, so
    every candidate's chance of being picked is known (``count / n``). Nothing yet
    predicts which new songs get heard better than chance (study 2026-12-04), so a
    clean lottery is what makes a later comparison fair. Returns None when there
    is nothing to draw."""
    pool_ids = list(dict.fromkeys(str(t["id"]) for t in tracks if t.get("new") and t.get("id")))
    if count <= 0 or not pool_ids:
        return None
    k = min(count, len(pool_ids))
    picks = random.Random(f"newpicks/{seed}").sample(sorted(pool_ids), k)
    return {
        "picks": picks,
        "p": round(k / len(pool_ids), 4),
        "n": len(pool_ids),
        "method": "uniform/v1",
    }


def _note_heard(row, ids: set, keys: set) -> None:
    name, artist, catalog_id = row
    if name:
        keys.add(feedback.track_key(name, artist))
    if catalog_id:
        ids.add(str(catalog_id))


def unheard(store: Store, songs) -> list:
    """The catalog ids of ``songs`` (dicts with ``id``, ``name``, ``artist``) that
    are NEW to the listener: nothing on this Mac records a play of them. A song is
    heard if a library track of it has a play count (Music.app's counter, which
    covers the listener's other devices, removed tracks included), or if there is
    a play of it in ``play_events`` or ``daily_plays`` — under its catalog id, the
    local track linked to it, or the same title and artist under another id. Skips
    are not plays. So songs from outside the library and songs the radio brought in
    that were never played are new. One definition for the check of a draft
    (``rules.check_draft``), the briefing and the stand-in."""
    songs = [s for s in songs if s.get("id")]
    if not songs:
        return []
    ids: set = set()
    keys: set = set()
    with store.read() as db:
        for row in db.execute(
            "SELECT t.name, t.artist, l.catalog_id FROM local_tracks t "
            "LEFT JOIN track_links l USING(persistent_id) WHERE t.played_count > 0"
        ):
            _note_heard(row, ids, keys)
        for row in db.execute(
            "SELECT e.name, e.artist, COALESCE(e.catalog_id, l.catalog_id) FROM play_events e "
            "LEFT JOIN track_links l USING(persistent_id) WHERE e.kind='play' AND e.count > 0"
        ):
            _note_heard(row, ids, keys)
        marks = ",".join("?" for _ in songs)
        ids |= {
            r[0]
            for r in db.execute(
                f"SELECT DISTINCT track_key FROM daily_plays WHERE kind='play' AND n > 0 "
                f"AND track_key IN ({marks})",
                [str(s["id"]) for s in songs],
            )
        }
    return [
        str(s["id"])
        for s in songs
        if str(s["id"]) not in ids
        and not (s.get("name") and feedback.track_key(s.get("name"), s.get("artist")) in keys)
    ]


def _days_since(now_s: float, stamp: Optional[str]) -> Optional[float]:
    return (now_s - websync.epoch(stamp)) / 86400 if stamp else None


def _calendar_days_ago(now_s: float, stamp: Optional[str]) -> Optional[int]:
    """Whole local calendar days between ``stamp`` and now: 0 = today, 1 = yesterday."""
    if not stamp:
        return None
    then = dt.date.fromtimestamp(websync.epoch(stamp))
    return (dt.date.fromtimestamp(now_s) - then).days


def skip_rate(plays: int, skips: int) -> float:
    """Share of starts that ended in a skip; 0 until there are at least three starts."""
    starts = plays + skips
    return skips / starts if starts >= 3 else 0.0


def library_tracks(store: Store, now: Optional[str] = None) -> list:
    """One entry per catalog song in the library. Several Music.app tracks can be
    the same song (a purchased and a subscription copy); their counters are merged."""
    now_s = websync.epoch(now) if now else time.time()
    since = time.strftime("%Y-%m-%d", time.localtime(now_s - 30 * 86400))
    with store.read() as db:
        recent = {
            r["track_key"]: r["n"]
            for r in db.execute(
                "SELECT track_key, SUM(n) AS n FROM daily_plays WHERE kind='play' AND day >= ? "
                "GROUP BY track_key",
                (since,),
            )
        }
        rows = db.execute(
            "SELECT l.catalog_id, t.name, t.artist, t.album, t.genre, t.duration_s, t.date_added, "
            "t.played_count, t.played_date, t.skipped_count, t.skipped_date, t.favorited, "
            "t.disliked, t.cloud_status, c.audio_locale, c.catalog_id AS in_catalog "
            "FROM local_tracks t "
            "JOIN track_links l USING(persistent_id) "
            "LEFT JOIN catalog_tracks c ON c.catalog_id = l.catalog_id "
            "WHERE t.removed_at IS NULL AND l.catalog_id IS NOT NULL"
        ).fetchall()
    prefs = feedback.load(store)
    merged: dict = {}
    for r in rows:
        entry = merged.get(r["catalog_id"])
        if entry is None:
            entry = merged[r["catalog_id"]] = {
                "catalog_id": r["catalog_id"],
                "name": r["name"],
                "artist": r["artist"],
                "album": r["album"],
                "genre": r["genre"],
                "duration_s": r["duration_s"],
                "locale": r["audio_locale"],
                "added": r["date_added"],
                "plays": 0,
                "skips": 0,
                "last_played": None,
                "last_skipped": None,
                "favorited": False,
                "disliked": False,
                "available": False,
            }
        entry["plays"] += r["played_count"]
        entry["skips"] += r["skipped_count"]
        entry["last_played"] = max(
            filter(None, [entry["last_played"], r["played_date"]]), default=None
        )
        entry["last_skipped"] = max(
            filter(None, [entry["last_skipped"], r["skipped_date"]]), default=None
        )
        entry["added"] = min(filter(None, [entry["added"], r["date_added"]]), default=None)
        entry["favorited"] = entry["favorited"] or bool(r["favorited"])
        entry["disliked"] = entry["disliked"] or bool(r["disliked"])
        # Playable only if Music.app still has it AND the catalog still lists it (a
        # library entry can outlive its catalog song, and such an id cannot be added).
        entry["available"] = entry["available"] or (
            r["cloud_status"] not in UNAVAILABLE and r["in_catalog"] is not None
        )
    for entry in merged.values():
        key = feedback.track_key(entry["name"], entry["artist"])
        entry["recent_plays"] = recent.get(entry["catalog_id"], 0)
        entry["loved"] = entry["catalog_id"] in prefs["loved_ids"] or key in prefs["loved_keys"]
        entry["blocked"] = prefs["blocks"].reason(
            entry["catalog_id"], entry["name"], entry["artist"]
        )
        entry["skip_rate"] = round(skip_rate(entry["plays"], entry["skips"]), 2)
        entry["days_since_played"] = _days_since(now_s, entry["last_played"])
        entry["days_since_added"] = _days_since(now_s, entry["added"])
        # Calendar days in the Mac's own time zone, so nobody has to do date arithmetic.
        entry["played_days_ago"] = _calendar_days_ago(now_s, entry["last_played"])
        entry["added_days_ago"] = _calendar_days_ago(now_s, entry["added"])
        entry["affinity"] = round(affinity(entry), 3)
        entry["bucket"] = bucket(entry)
    return list(merged.values())


def affinity(track: dict) -> float:
    """How much the listener likes a track, from what they did with it.

    Lifetime plays count logarithmically (the 100th play says less than the 5th),
    recent plays and explicit marks add to it, and a habit of skipping takes away
    up to 60 %."""
    score = math.log1p(track["plays"]) * (1 - 0.6 * skip_rate(track["plays"], track["skips"]))
    score += 0.5 * math.log1p(track.get("recent_plays") or 0)
    score += 1.0 if track.get("favorited") else 0.0
    score += 0.8 if track.get("loved") else 0.0
    return score


def bucket(track: dict) -> str:
    since_play, since_add = track["days_since_played"], track["days_since_added"]
    if since_add is not None and since_add <= FRESH_DAYS and track["plays"] <= 2:
        return "fresh"
    if track["plays"] >= 3 and since_play is not None and since_play <= CURRENT_DAYS:
        return "current"
    if track["plays"] >= 5 and since_play is not None and since_play <= STEADY_DAYS:
        return "steady"
    if track["plays"] >= 5:
        return "rediscover"
    return "other"


def album_key(song: dict) -> str:
    """The album an outside-the-library candidate belongs to, for ``ALBUM_CAP``: its
    album title (not title and artist — a soundtrack credits a different composer on
    every other track), or for a new release without a title the release itself. A
    song with neither counts as an album of its own."""
    title = feedback.norm(song.get("album"))
    if title:
        return f"album:{title}"
    if song.get("source") == "latest_release" and song.get("source_ref"):
        return f"release:{song['source_ref']}"
    return f"song:{song['catalog_id']}"


def _discovery_sample(rng: random.Random, songs: list, want: int) -> list:
    """Outside-the-library places: new releases first, up to ``NEW_RELEASE_SHARE`` of
    them, then the other sources for the rest — at random within each, and never
    more than ``ALBUM_CAP`` songs of one album. Places no song can take are left
    for the library (``candidate_pool`` hands them on)."""
    chosen: list = []
    per_album: dict = defaultdict(int)

    def take(candidates: list, up_to: int) -> None:
        for song in rng.sample(candidates, len(candidates)):
            if len(chosen) >= up_to:
                return
            key = album_key(song)
            if per_album[key] < ALBUM_CAP:
                per_album[key] += 1
                chosen.append(song)

    take([d for d in songs if d["source"] == "latest_release"], int(want * NEW_RELEASE_SHARE))
    heard_elsewhere = [d for d in songs if d["source"] == "lastfm_similar"]
    if heard_elsewhere:
        take(heard_elsewhere, len(chosen) + int(want * LASTFM_SHARE))
    taken = {d["catalog_id"] for d in chosen}
    take(
        [d for d in songs if d["source"] != "latest_release" and d["catalog_id"] not in taken],
        want,
    )
    return chosen


def _weighted_sample(rng: random.Random, items: list, weight, count: int) -> list:
    """Sample without replacement, likelier for higher weights (Efraimidis–Spirakis)."""
    keyed = [(rng.random() ** (1.0 / max(weight(item), 1e-6)), item) for item in items]
    keyed.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in keyed[:count]]


def _entry(
    track: dict,
    bucket_name: str,
    in_library: bool,
    source: Optional[str] = None,
    pace=None,
    exposure: Optional[dict] = None,
) -> dict:
    out = {
        "id": track["catalog_id"],
        "name": track["name"],
        "artist": track["artist"],
        "album": track.get("album"),
        "bucket": bucket_name,
        "in_library": in_library,
        "locale": track.get("locale"),
        "genre": track.get("genre"),
    }
    if in_library:
        out.update(
            plays=track["plays"],
            skips=track["skips"],
            recent_plays=track["recent_plays"],
            played_days_ago=track["played_days_ago"],
            added_days_ago=track["added_days_ago"],
            favorited=track["favorited"] or track["loved"],
        )
    else:
        out["source"] = source
    out.update(audio.facts(track.get("audio"), pace))
    out.update(aired_facts(aired(exposure, track["catalog_id"], track["name"], track["artist"])))
    return out


def candidate_pool(
    store: Store,
    size: int = 100,
    seed: str = "",
    exclude=(),
    now: Optional[str] = None,
    pace=None,
    energy: Optional[str] = None,
    exposure: Optional[dict] = None,
) -> dict:
    """A varied shortlist. ``seed`` (for example date + theme) makes the draw
    repeatable for one edition and different for the next; ``exclude`` removes
    catalog ids, for example what the same theme played in the last few days.
    ``pace`` (lowest and highest steps a minute) and ``energy`` ("calm" or "lively")
    keep the pool to songs measured to fit; without them nothing is filtered.
    ``exposure`` (``report.exposure``) is what the radio aired lately in any show:
    songs that are cooling are left out — under whichever id they are listed —
    and the others carry when they were last on air."""
    rng = random.Random(seed or time.strftime("%Y-%m-%d"))
    excluded = {str(x) for x in exclude}
    everything = library_tracks(store, now)
    measured = audio.load(store)  # empty until measurements are imported
    for track in everything:
        track["audio"] = measured.get(track["catalog_id"])

    def cooling(song: dict) -> bool:
        record = aired(exposure, song["catalog_id"], song["name"], song["artist"])
        return bool(record and record["cooling"])

    tracks = [
        t
        for t in everything
        if t["available"]
        and not t["disliked"]
        and not t["blocked"]
        and t["catalog_id"] not in excluded
        and not cooling(t)
    ]
    playable = len(tracks)
    if pace or energy:
        tracks = [t for t in tracks if audio.fits(t["audio"], pace, energy)]
    in_library = {t["catalog_id"] for t in everything}
    owned = {feedback.track_key(t["name"], t["artist"]) for t in everything if t["available"]}
    by_bucket = defaultdict(list)
    for track in tracks:
        by_bucket[track["bucket"]].append(track)
    blocks = feedback.load(store)["blocks"]
    with store.read() as db:
        in_library |= library_ids(db)
        discovery = [
            dict(r)
            for r in db.execute(
                "SELECT d.catalog_id, d.source, d.source_ref, d.source_name, c.name, "
                "c.artist, c.album, c.audio_locale AS locale, c.genres FROM discovery_tracks d "
                "JOIN catalog_tracks c USING(catalog_id)"
            )
        ]
    discovery = [
        d
        for d in discovery
        if d["source"] in DISCOVERY_SOURCES
        and d["catalog_id"] not in in_library
        and feedback.track_key(d["name"], d["artist"]) not in owned  # same song, another id
        and d["catalog_id"] not in excluded
        and not blocks.reason(d["catalog_id"], d["name"], d["artist"])
        and not cooling(d)
    ]
    for item in discovery:
        genres = json.loads(item.pop("genres") or "[]")
        item["genre"] = genres[0] if genres else None
        item["audio"] = measured.get(item["catalog_id"])
    if pace or energy:
        discovery = [d for d in discovery if audio.fits(d["audio"], pace, energy)]

    picked: list = []
    for name, share in MIX.items():
        want = round(size * share)
        if name == "discovery":
            chosen = _discovery_sample(rng, discovery, want)
            picked += [
                _entry(d, name, False, d["source_name"] or d["source"], pace, exposure)
                for d in chosen
            ]
        else:
            chosen = _weighted_sample(rng, by_bucket[name], lambda t: t["affinity"] + 0.05, want)
            picked += [_entry(t, name, True, pace=pace, exposure=exposure) for t in chosen]
    if len(picked) < size:  # hand unused places to the best remaining library tracks
        taken = {p["id"] for p in picked}
        rest = sorted(
            (t for t in tracks if t["catalog_id"] not in taken), key=lambda t: -t["affinity"]
        )
        picked += [
            _entry(t, t["bucket"], True, pace=pace, exposure=exposure)
            for t in rest[: size - len(picked)]
        ]
    counts = defaultdict(int)
    for entry in picked:
        counts[entry["bucket"]] += 1
    out: dict = {}
    if pace or energy:  # every song below was measured to fit; say how many there were
        out["filter"] = {
            **({"pace": list(pace)} if pace else {}),
            **({"energy": energy} if energy else {}),
            "library_songs_that_fit": len(tracks),
            "of_playable_library_songs": playable,
        }
    if any(key in entry for entry in picked for key in ("bpm", "energy", "pace")):
        out["fact_meaning"] = audio.FACT_MEANING
    if any("aired_days_ago" in entry for entry in picked):
        out["aired_meaning"] = AIRED_MEANING
    return {
        "size": len(picked),
        "seed": seed,
        **out,
        "buckets": dict(counts),
        "bucket_meaning": {
            "current": f"played in the last {CURRENT_DAYS} days",
            "steady": f"an established favourite, played in the last {STEADY_DAYS} days",
            "rediscover": f"played often, not for more than {STEADY_DAYS} days",
            "fresh": f"added in the last {FRESH_DAYS} days, hardly played yet",
            "discovery": "not in the library: a new release by an artist the listener "
            "plays, a song by an artist close to one of them, or one of their best-known "
            "songs the listener does not have; `source` says which",
        },
        "tracks": picked,
    }


def search_library(
    store: Store,
    query: str,
    limit: int = 20,
    now: Optional[str] = None,
    exposure: Optional[dict] = None,
) -> list:
    """Songs in the listener's library whose title, artist or album contains the
    query (case, width and punctuation ignored). Blocked, disliked and unplayable
    songs are left out; the most played come first — but, given ``exposure``
    (``report.exposure``), songs the radio is resting come after all the others: a
    search that always led with the same favourites is how five shows came to air
    the same forty songs for a week."""
    wanted = feedback.norm(query)
    if not wanted:
        return []
    hits = [
        t
        for t in library_tracks(store, now)
        if t["available"]
        and not t["blocked"]
        and not t["disliked"]
        and any(wanted in feedback.norm(t[field]) for field in ("name", "artist", "album"))
    ]

    def cooling(track: dict) -> bool:
        record = aired(exposure, track["catalog_id"], track["name"], track["artist"])
        return bool(record and record["cooling"])

    hits.sort(key=lambda t: (cooling(t), -t["plays"], t["name"] or ""))
    measured = audio.load(store)
    for track in hits[:limit]:
        track["audio"] = measured.get(track["catalog_id"])
    return [_entry(t, t["bucket"], True, exposure=exposure) for t in hits[:limit]]


def circles(store: Store, tracks: list) -> list:
    """Artists the listener hears as one thing: the characters of one series, the
    composers of one game. Apple credits each of them as an artist of their own, so
    a favourite series shows up as a dozen minor artists — or, in a month's top
    list, as a dozen "new" ones.

    A circle is a group of artists who mostly appear together (``websync.together``,
    over the artists Apple's Replay names) and whose plays come mostly from songs
    that credit several of them. That second test keeps apart two artists who
    merely sang together a few times. Each circle has a ``name`` (its most played
    member "等 n 位"), its ``members`` with the most played first, the ``plays`` of
    its songs, the two most played ``albums`` — which usually say what the series
    is — and ``credits``, the credit lines of its songs. Most played circle first."""
    with store.read() as db:
        lines = [r[0] for r in db.execute("SELECT artist FROM catalog_tracks WHERE artist != ''")]
        names = sorted(
            r[0]
            for r in db.execute(
                "SELECT DISTINCT name FROM replay_items WHERE kind='artist' AND name != ''"
            )
        )
    found = []
    for group in websync.together(lines, [(name, name) for name in names]):
        if len(group) < 2:
            continue
        credit = {name: websync.credited(name) for name, _ in group}
        plays, albums = defaultdict(int), defaultdict(int)
        total = shared = 0
        credits = set()
        for track in tracks:
            line = track["artist"] or ""
            named = [n for n in credit if n in line and credit[n].search(line)]
            if not named:
                continue
            credits.add(line)
            total += track["plays"]
            shared += track["plays"] if len(named) > 1 else 0
            albums[track["album"] or ""] += track["plays"]
            for name in named:
                plays[name] += track["plays"]
        if not total or shared < CIRCLE_SHARE * total:
            continue
        members = sorted(credit, key=lambda n: (-plays[n], n))
        found.append(
            {
                "name": f"{members[0]} 等 {len(members)} 位",
                "members": members,
                "plays": total,
                "albums": [a for a, _ in sorted(albums.items(), key=lambda kv: -kv[1])[:2] if a],
                "credits": credits,
            }
        )
    return sorted(found, key=lambda c: (-c["plays"], c["name"]))


def _trend(monthly: list) -> tuple:
    """Artists new to the latest month's top list, and those gone from it."""
    if len(monthly) < 4:
        return [], []
    latest, previous = monthly[0]["top_artists"], monthly[1]["top_artists"]
    earlier = {a for m in monthly[1:4] for a in m["top_artists"]}
    rising = [a for a in latest[:10] if a not in earlier]
    fading = [a for a in monthly[3]["top_artists"][:10] if a not in latest and a not in previous]
    return rising, fading


def taste(store: Store, now: Optional[str] = None) -> dict:
    """A compact description of the listener, with the basis of every part named.

    When some artists form circles (see ``circles``), ``circles`` lists them and
    ``by_circle`` repeats the artist lists with every circle counted as one."""
    tracks = library_tracks(store, now)
    grouped = circles(store, tracks)
    circle_of = {line: c["name"] for c in reversed(grouped) for line in c["credits"]}
    artists, genres, locales = defaultdict(int), defaultdict(int), defaultdict(int)
    units = defaultdict(int)  # as ``artists``, with a circle counted as one
    for track in tracks:
        artists[track["artist"]] += track["plays"]
        units[circle_of.get(track["artist"] or "", track["artist"])] += track["plays"]
        genres[track["genre"] or "?"] += track["plays"]
        locales[track["locale"] or "unknown"] += track["plays"]
    total = sum(t["plays"] for t in tracks) or 1

    def top(counter, count):
        ranked = sorted(counter.items(), key=lambda kv: -kv[1])[:count]
        return [{"name": k, "plays": v, "share": round(v / total, 3)} for k, v in ranked if v]

    with store.read() as db:
        months = db.execute(
            "SELECT summary_id, year, month, attributes FROM replay_summaries WHERE period='month' "
            "ORDER BY year DESC, month DESC LIMIT 6"
        ).fetchall()
        monthly = []
        for row in months:
            attrs = json.loads(row["attributes"] or "{}")
            names = [
                r["name"]
                for r in db.execute(
                    "SELECT name FROM replay_items WHERE summary_id=? AND kind='artist' "
                    "ORDER BY rank LIMIT 20",
                    (row["summary_id"],),
                )
            ]
            monthly.append(
                {
                    "month": f"{row['year']}-{row['month']:02d}",
                    "minutes": attrs.get("listenTimeInMinutes"),
                    "unique_songs": attrs.get("uniqueSongCount"),
                    "top_artists": names,
                }
            )
    rising, fading = _trend(monthly)
    by_circle = {}
    if grouped:
        member_of = {m: c["name"] for c in reversed(grouped) for m in c["members"]}
        as_one = [
            {**m, "top_artists": list(dict.fromkeys(member_of.get(a, a) for a in m["top_artists"]))}
            for m in monthly
        ]
        about = {c["name"]: c for c in grouped}
        up, down = _trend(as_one)
        by_circle = {
            "circles": [{k: c[k] for k in ("name", "members", "plays", "albums")} for c in grouped],
            "by_circle": {
                "top_artists": [
                    {**a, "members": about[a["name"]]["members"][:6]} if a["name"] in about else a
                    for a in top(units, 15)
                ],
                "months": [{**m, "top_artists": m["top_artists"][:5]} for m in as_one],
                "rising_artists": up,
                "fading_artists": down,
            },
        }
    skip_prone = sorted(
        (
            t
            for t in tracks
            if t["skips"] >= SKIP_PRONE_MIN_SKIPS and t["skip_rate"] >= SKIP_PRONE_RATE
        ),
        key=lambda t: -t["skips"],
    )[:10]
    prefs = feedback.listing(store)
    known_locale = sum(v for k, v in locales.items() if k != "unknown")
    return {
        "basis": "Music.app lifetime counters, Apple Replay months and the user's own feedback",
        "library": {
            "songs": len(tracks),
            "lifetime_plays": sum(t["plays"] for t in tracks),
            "favorited": sum(1 for t in tracks if t["favorited"]),
            "never_played": sum(1 for t in tracks if t["plays"] == 0),
        },
        "top_artists": top(artists, 15),
        "genres": top(genres, 10),
        "languages": {
            "by_plays": top({k: v for k, v in locales.items() if k != "unknown"}, 6),
            "coverage": round(known_locale / total, 3),
        },
        "months": [{**m, "top_artists": m["top_artists"][:5]} for m in monthly],
        "rising_artists": rising,
        "fading_artists": fading,
        **by_circle,
        "skip_prone": [
            {"name": t["name"], "artist": t["artist"], "plays": t["plays"], "skips": t["skips"]}
            for t in skip_prone
        ],
        "feedback": {
            "loved": [p for p in prefs if p["verdict"] == "love"][:20],
            "blocked": [p for p in prefs if p["verdict"] == "block"][:50],
        },
    }
