"""Feedback loop: what the user says about a song changes what the radio picks.

* love   — remembered locally and written back as an Apple Music favourite
* block  — remembered locally only ("not in my radio" is not "I dislike this"),
           for one track (every version of it) or for a whole artist

A statement is never edited. Taking it back marks the row as revoked, so the
history of what was said stays readable.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

from .store import Store, utcnow
from .webclient import WebError


def norm(text: Optional[str]) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def track_key(name: Optional[str], artist: Optional[str]) -> str:
    return f"t:{norm(name)}|{norm(artist)}"


def artist_key(artist: Optional[str]) -> str:
    return f"a:{norm(artist)}"


class Blocks:
    """Everything currently blocked, in a form that is cheap to test against."""

    def __init__(self, catalog_ids=(), track_keys=(), artist_keys=()):
        self.catalog_ids = set(catalog_ids)
        self.track_keys = set(track_keys)
        self.artists = {k[2:] for k in artist_keys if len(k) > 2}

    def reason(self, catalog_id, name, artist) -> Optional[str]:
        if catalog_id and str(catalog_id) in self.catalog_ids:
            return "track"
        if track_key(name, artist) in self.track_keys:
            return "track"
        credited = norm(artist)
        if credited and any(blocked in credited for blocked in self.artists):
            return "artist"
        return None


def load(store: Store) -> dict:
    """Active preferences: ``{"blocks": Blocks, "loved_ids": set, "loved_keys": set}``."""
    with store.read() as db:
        rows = db.execute(
            "SELECT scope, verdict, catalog_id, match_key FROM preferences WHERE revoked_at IS NULL"
        ).fetchall()
    blocked = [r for r in rows if r["verdict"] == "block"]
    loved = [r for r in rows if r["verdict"] == "love"]
    return {
        "blocks": Blocks(
            [r["catalog_id"] for r in blocked if r["scope"] == "track" and r["catalog_id"]],
            [r["match_key"] for r in blocked if r["scope"] == "track"],
            [r["match_key"] for r in blocked if r["scope"] == "artist"],
        ),
        "loved_ids": {r["catalog_id"] for r in loved if r["catalog_id"]},
        "loved_keys": {r["match_key"] for r in loved},
    }


def listing(store: Store) -> list:
    with store.read() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT scope, verdict, catalog_id, name, artist, note, apple_write, created_at "
                "FROM preferences WHERE revoked_at IS NULL ORDER BY id DESC"
            )
        ]


# --- finding the song the user means ------------------------------------------------


def find(store: Store, *, catalog_id: str = "", name: str = "", artist: str = "") -> dict:
    """Resolve a song from the local database.

    Returns ``{"status": "found", "song": {...}}``, ``{"status": "ambiguous",
    "candidates": [...]}`` or ``{"status": "not_found"}``. Only local data is
    used; an unknown catalog id is accepted as given, without a name."""
    with store.read() as db:
        if catalog_id:
            if not re.fullmatch(r"\d{1,20}", str(catalog_id)):
                return {"status": "not_found"}
            row = db.execute(
                "SELECT catalog_id, name, artist FROM catalog_tracks WHERE catalog_id=? "
                "UNION ALL SELECT catalog_id, name, artist FROM library_songs WHERE catalog_id=? "
                "LIMIT 1",
                (str(catalog_id), str(catalog_id)),
            ).fetchone()
            song = (
                dict(row) if row else {"catalog_id": str(catalog_id), "name": None, "artist": None}
            )
            return {"status": "found", "song": song}
        wanted, credited = norm(name), norm(artist)
        if not wanted:
            return {"status": "not_found"}
        matches = {}
        for row in db.execute(
            "SELECT l.catalog_id, t.name, t.artist, t.played_count FROM local_tracks t "
            "LEFT JOIN track_links l USING(persistent_id) WHERE t.removed_at IS NULL "
            "UNION ALL SELECT catalog_id, name, artist, 0 FROM catalog_tracks"
        ):
            title = norm(row["name"])
            if wanted not in title or (credited and credited not in norm(row["artist"])):
                continue
            key = track_key(row["name"], row["artist"])
            best = matches.get(key)
            better = best is None or (row["catalog_id"] and not best["catalog_id"])
            if better or row["played_count"] > best["plays"]:
                matches[key] = {
                    "catalog_id": row["catalog_id"] or (best or {}).get("catalog_id"),
                    "name": row["name"],
                    "artist": row["artist"],
                    "plays": max(row["played_count"], (best or {}).get("plays", 0)),
                    "exact": title == wanted,
                }
    if not matches:
        return {"status": "not_found"}
    found = sorted(matches.values(), key=lambda m: (not m["exact"], -m["plays"]))
    exact = [m for m in found if m["exact"]]
    if len(found) == 1 or len(exact) == 1:
        chosen = (exact or found)[0]
        return {"status": "found", "song": {k: chosen[k] for k in ("catalog_id", "name", "artist")}}
    return {
        "status": "ambiguous",
        "candidates": [
            {k: m[k] for k in ("catalog_id", "name", "artist", "plays")} for m in found[:8]
        ],
    }


# --- statements -----------------------------------------------------------------------


def _active(db, verdict: str, key: str):
    return db.execute(
        "SELECT id FROM preferences WHERE verdict=? AND match_key=? AND revoked_at IS NULL",
        (verdict, key),
    ).fetchone()


def _insert(db, scope, verdict, song, key, note, apple_write) -> None:
    db.execute(
        "INSERT INTO preferences(scope, verdict, catalog_id, name, artist, match_key, note, "
        "apple_write, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            scope,
            verdict,
            song.get("catalog_id"),
            song.get("name"),
            song.get("artist"),
            key,
            note,
            apple_write,
            utcnow(),
        ),
    )


def love(store: Store, song: dict, writer=None, storefront: str = "", note: str = "") -> dict:
    """Remember the song as loved and favourite it in Apple Music.

    The local note is kept even when the account write fails, and the result says
    which of the two happened. Favouriting a song that is not in the library can
    add it there (an account setting decides), so that is checked and reported."""
    key = track_key(song.get("name"), song.get("artist"))
    result = {"song": song, "local": "recorded", "apple": "skipped", "added_to_library": None}
    apple_write = "none"
    if writer is not None and song.get("catalog_id"):
        try:
            was_in_library = (
                writer.in_library(song["catalog_id"], storefront) if storefront else None
            )
            writer.favorite(song["catalog_id"])
            apple_write = "favorited"
            result["apple"] = "favorited"
            if was_in_library is False:
                result["added_to_library"] = writer.in_library(song["catalog_id"], storefront)
            elif was_in_library:
                result["added_to_library"] = False
        except WebError as exc:
            apple_write = f"failed:{exc.code}"
            result["apple"] = apple_write
    with store.tx() as db:
        # a loved track is no longer a blocked track
        db.execute(
            "UPDATE preferences SET revoked_at=? WHERE verdict='block' AND scope='track' "
            "AND match_key=? AND revoked_at IS NULL",
            (utcnow(), key),
        )
        if _active(db, "love", key):
            result["local"] = "already_recorded"
            db.execute(
                "UPDATE preferences SET apple_write=? WHERE verdict='love' AND match_key=? "
                "AND revoked_at IS NULL AND apple_write!='favorited'",
                (apple_write, key),
            )
        else:
            _insert(db, "track", "love", song, key, note, apple_write)
    result["undo"] = "music_feedback(action='unlove', ...)"
    return result


def unlove(store: Store, song: dict, writer=None) -> dict:
    key = track_key(song.get("name"), song.get("artist"))
    result = {"song": song, "apple": "skipped"}
    if writer is not None and song.get("catalog_id"):
        try:
            writer.unfavorite(song["catalog_id"])
            result["apple"] = "unfavorited"
        except WebError as exc:
            result["apple"] = f"failed:{exc.code}"
    with store.tx() as db:
        changed = db.execute(
            "UPDATE preferences SET revoked_at=? WHERE verdict='love' AND match_key=? "
            "AND revoked_at IS NULL",
            (utcnow(), key),
        ).rowcount
    result["local"] = "revoked" if changed else "nothing_to_revoke"
    return result


def block(store: Store, song: dict, scope: str = "track", note: str = "") -> dict:
    """Keep a track (all versions) or an artist out of the radio. Local only."""
    if scope not in ("track", "artist"):
        raise ValueError(scope)
    if scope == "artist":
        if not norm(song.get("artist")):
            return {"status": "error", "code": "ARTIST_REQUIRED"}
        key = artist_key(song.get("artist"))
        stored = {"catalog_id": None, "name": None, "artist": song.get("artist")}
    else:
        if not norm(song.get("name")):
            return {"status": "error", "code": "SONG_NAME_REQUIRED"}
        key = track_key(song.get("name"), song.get("artist"))
        stored = song
    with store.tx() as db:
        if _active(db, "block", key):
            return {
                "song": stored,
                "scope": scope,
                "local": "already_blocked",
                "apple": "untouched",
            }
        _insert(db, scope, "block", stored, key, note, "none")
    return {
        "song": stored,
        "scope": scope,
        "local": "blocked",
        "apple": "untouched",
        "undo": "music_feedback(action='unblock', ...)",
    }


def unblock(store: Store, song: dict, scope: str = "track") -> dict:
    key = (
        artist_key(song.get("artist"))
        if scope == "artist"
        else track_key(song.get("name"), song.get("artist"))
    )
    with store.tx() as db:
        changed = db.execute(
            "UPDATE preferences SET revoked_at=? WHERE verdict='block' AND scope=? "
            "AND match_key=? AND revoked_at IS NULL",
            (utcnow(), scope, key),
        ).rowcount
    return {"scope": scope, "local": "unblocked" if changed else "nothing_to_unblock"}
