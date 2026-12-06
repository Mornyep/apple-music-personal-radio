"""An optional way to find songs outside the library: Last.fm's "similar tracks".

Last.fm keeps what its listeners play, and for a song it can say which other songs
the same people play (``track.getSimilar``). That is other people's listening —
the one thing a single listener's own history cannot give — and it reaches songs
that are not anybody's greatest hits.

**Off unless the owner turns it on, because it sends something out.** For each
seed, the title and artist of one song the listener loves or plays a lot go to
Last.fm (ws.audioscrobbler.com) over HTTPS, with the owner's API key. Nothing else
does: no listening history, no account, no ids. To turn it on, get an API key from
https://www.last.fm/api/account/create and either put it, alone, in the file
``lastfm.key`` in the radio's data folder (readable by the owner only), or set
``APPLEMUSIC_RADIO_LASTFM_KEY``. Without a key this module does nothing at all.

What a run does (``sync``): takes a few seeds — a different few each day —, asks
Last.fm for songs similar to each, drops the ones already in the library, and
looks the rest up in the Apple Music catalog by title and artist. A song that is
found becomes a candidate (``discovery_tracks``, source ``lastfm_similar``); every
lookup, found or not, is remembered (``discovery_routes``) so the catalog is not
asked twice.

Known weak spot: Last.fm often writes Japanese titles and artists in Latin
letters while the catalog has them in Japanese, and then the lookup finds nothing.
The run reports how many were not found (``unmatched``).
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Callable, Optional

from . import feedback
from .store import Store, default_dir, set_meta, utcnow
from .webclient import WebClient, WebError

SOURCE = "lastfm_similar"
ENDPOINT = "https://ws.audioscrobbler.com/2.0/"
KEY_FILE = "lastfm.key"
KEY_ENV = "APPLEMUSIC_RADIO_LASTFM_KEY"
SEEDS = 6  # songs asked about per run
SEED_POOL = 60  # the favourites the seeds are taken from in turn
PER_SEED = 5  # catalog lookups per seed
ASK = 30  # similar songs asked of Last.fm per seed
LIKE_PLAYS = 5
FORGET_DAYS = 30  # a lookup that found nothing is tried again after this
TIMEOUT = 15


def api_key() -> Optional[str]:
    """The owner's Last.fm API key, or None when the feature is off."""
    key = (os.environ.get(KEY_ENV) or "").strip()
    if not key:
        try:
            key = (default_dir() / KEY_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
    return key if key.isalnum() and 16 <= len(key) <= 64 else None


def _fetch(params: dict) -> dict:
    url = ENDPOINT + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "apple-music-radio"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 — fixed https host
        return json.loads(response.read().decode("utf-8"))


def similar(key: str, name: str, artist: str, fetch: Optional[Callable] = None) -> list:
    """Songs Last.fm lists as similar to one song: ``[{"name", "artist", "match"}]``,
    nearest first. Empty when Last.fm does not know the song or cannot be reached."""
    try:
        body = (fetch or _fetch)(
            {
                "method": "track.getsimilar",
                "track": name,
                "artist": artist,
                "autocorrect": 1,
                "limit": ASK,
                "api_key": key,
                "format": "json",
            }
        )
    except Exception:
        return []
    tracks = (
        ((body or {}).get("similartracks") or {}).get("track") if isinstance(body, dict) else None
    )
    out = []
    for track in tracks if isinstance(tracks, list) else []:
        if not isinstance(track, dict):
            continue
        who = track.get("artist")
        who = who.get("name") if isinstance(who, dict) else who
        title = track.get("name")
        if (
            not isinstance(title, str)
            or not isinstance(who, str)
            or not title.strip()
            or not who.strip()
        ):
            continue
        try:
            match = float(track.get("match") or 0)
        except (TypeError, ValueError):
            match = 0.0
        out.append({"name": title.strip()[:200], "artist": who.strip()[:200], "match": match})
    return out


def seeds(store: Store, day: int) -> list:
    """``[(catalog id, title, artist)]``: a few of the songs the listener has starred
    or played often, most recently played first, a different few each day."""
    with store.read() as db:
        rows = db.execute(
            "SELECT l.catalog_id, t.name, t.artist FROM local_tracks t JOIN track_links l "
            "USING(persistent_id) WHERE t.removed_at IS NULL AND l.catalog_id IS NOT NULL "
            "AND t.name IS NOT NULL AND t.artist IS NOT NULL "
            "AND (t.favorited = 1 OR t.played_count >= ?) "
            "ORDER BY t.played_date DESC, t.persistent_id LIMIT ?",
            (LIKE_PLAYS, SEED_POOL),
        ).fetchall()
    found = [(str(r[0]), r[1], r[2]) for r in rows]
    if len(found) <= SEEDS:
        return found
    start = (day * SEEDS) % len(found)
    return (found + found)[start : start + SEEDS]


def _same(wanted_name: str, wanted_artist: str, attrs: dict) -> bool:
    """Whether a catalog song is the one Last.fm named: the same title, and one
    artist's name inside the other's (the catalog credits features in the artist)."""
    title, artist = feedback.norm(attrs.get("name")), feedback.norm(attrs.get("artistName"))
    want_title, want_artist = feedback.norm(wanted_name), feedback.norm(wanted_artist)
    if not title or not want_title or not artist or not want_artist:
        return False
    return title == want_title and (artist in want_artist or want_artist in artist)


def _lookup(client: WebClient, region: str, name: str, artist: str) -> Optional[dict]:
    body = client.get(
        f"/v1/catalog/{region}/search",
        {"term": f"{name} {artist}"[:200], "types": "songs", "limit": 5},
    )
    songs = (((body or {}).get("results") or {}).get("songs") or {}).get("data") or []
    for song in songs:
        attrs = song.get("attributes") if isinstance(song, dict) else None
        if (
            isinstance(attrs, dict)
            and song.get("id")
            and attrs.get("playParams")
            and _same(name, artist, attrs)
        ):
            return song
    return None


def sync(
    store: Store, client: WebClient, fetch: Optional[Callable] = None, region: str = ""
) -> dict:
    """One run (see the module text). ``{"enabled": False}`` without a key."""
    from . import pool, websync

    key = api_key()
    if not key:
        return {"enabled": False}
    now = utcnow()
    day = int(websync.epoch(now) // 86400)
    region = region or websync.storefront(store, client)
    with store.read() as db:
        owned = pool.library_keys(db)
        known = {
            r[0]: (r[1], r[2])
            for r in db.execute(
                "SELECT match_key, catalog_id, last_seen FROM discovery_routes WHERE source=?",
                (SOURCE,),
            )
        }
    stale = websync.stamp(websync.epoch(now) - FORGET_DAYS * 86400)
    counts = {"seeds": 0, "similar": 0, "owned": 0, "known": 0, "found": 0, "unmatched": 0}
    spent = False
    for seed_id, seed_name, seed_artist in seeds(store, day):
        counts["seeds"] += 1
        looked = 0
        label = f"喜欢《{websync._short(seed_name, 40)}》的人也常听"
        for item in similar(key, seed_name, seed_artist, fetch):
            counts["similar"] += 1
            match_key = feedback.track_key(item["name"], item["artist"])
            if match_key in owned:
                counts["owned"] += 1
                continue
            song = None
            catalog_id = None
            if match_key in known and (known[match_key][0] or known[match_key][1] >= stale):
                catalog_id = known[match_key][0]
                counts["known"] += 1
            elif looked >= PER_SEED or spent:
                continue
            else:
                looked += 1
                try:
                    song = _lookup(client, region, item["name"], item["artist"])
                except WebError as exc:
                    if exc.code != "BUDGET_EXHAUSTED":
                        raise
                    spent = True
                    continue
                catalog_id = str(song["id"]) if song else None
                counts["found" if song else "unmatched"] += 1
            with store.tx() as db:
                if song:
                    websync.upsert_catalog(db, [song], now)
                db.execute(
                    "INSERT INTO discovery_routes(source, match_key, catalog_id, seed, score, "
                    "first_seen, last_seen) VALUES(?,?,?,?,?,?,?) ON CONFLICT(source, match_key) "
                    "DO UPDATE SET catalog_id=excluded.catalog_id, seed=excluded.seed, "
                    "score=excluded.score, last_seen=excluded.last_seen",
                    (SOURCE, match_key, catalog_id, seed_id, item["match"], now, now),
                )
                if catalog_id:  # another route's row is left as it is; only its date moves
                    db.execute(
                        "INSERT INTO discovery_tracks(catalog_id, source, source_ref, source_name, "
                        "first_seen, last_seen) VALUES(?,?,?,?,?,?) ON CONFLICT(catalog_id) "
                        "DO UPDATE SET last_seen=excluded.last_seen",
                        (catalog_id, SOURCE, seed_id, label, now, now),
                    )
            known[match_key] = (catalog_id, now)
    with store.tx() as db:
        set_meta(db, "lastfm_last_run", json.dumps({"at": now, **counts}))
        total = db.execute(
            "SELECT COUNT(*) FROM discovery_tracks WHERE source=?", (SOURCE,)
        ).fetchone()[0]
    return {"enabled": True, **counts, "candidates": total}
