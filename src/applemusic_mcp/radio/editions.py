"""Editions: what a DJ produced for one show on one day, and the single path that
writes an edition into Apple Music.

Guarantees the publishing path keeps:

* it writes only to the playlist registered for the edition's theme
* before writing it stores what the playlist looked like, so the edition can be
  taken back
* after writing it reads the playlist back and compares the exact order
* every song that entered the library because of an edition is recorded; nothing
  is ever removed from the library here
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Optional

from . import feedback, pool, websync
from .store import Store, utcnow
from .webclient import WebError

SEPARATOR = "｜"
PLAYLIST_NOTE = "这张歌单由本机的 Apple Music 电台每天更新。"


class EditionError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def display_name(program: str, title: str) -> str:
    title = (title or "").strip()
    return f"{program}{SEPARATOR}{title}" if title else program


def _row(row) -> dict:
    out = dict(row)
    for key in ("track_ids", "reasons", "context", "run_info", "snapshot"):
        out[key] = json.loads(out[key]) if out.get(key) else ([] if key == "track_ids" else None)
    return out


def get(store: Store, edition_id: int) -> Optional[dict]:
    with store.read() as db:
        row = db.execute("SELECT * FROM editions WHERE id=?", (edition_id,)).fetchone()
    return _row(row) if row else None


def latest(store: Store, theme: str, day: Optional[str] = None, statuses=None) -> Optional[dict]:
    sql, args = "SELECT * FROM editions WHERE theme=?", [theme]
    if day:
        sql += " AND edition_date=?"
        args.append(day)
    if statuses:
        sql += f" AND status IN ({','.join('?' for _ in statuses)})"
        args += list(statuses)
    with store.read() as db:
        row = db.execute(
            sql + " ORDER BY edition_date DESC, revision DESC LIMIT 1", args
        ).fetchone()
    return _row(row) if row else None


def recent(store: Store, theme: str, limit: int = 5, before: Optional[str] = None) -> list:
    """The last editions of a show (newest first), one per day: the latest revision."""
    with store.read() as db:
        rows = db.execute(
            "SELECT * FROM editions e WHERE theme=? AND status IN ('trial','published') "
            "AND (? IS NULL OR edition_date < ?) AND revision = ("
            "SELECT MAX(revision) FROM editions WHERE theme=e.theme "
            "AND edition_date=e.edition_date AND status IN ('trial','published')) "
            "ORDER BY edition_date DESC LIMIT ?",
            (theme, before, before, limit),
        ).fetchall()
    return [_row(r) for r in rows]


def record(
    store: Store,
    *,
    theme: str,
    day: str,
    origin: str,
    status: str,
    title: str,
    description: str,
    track_ids: list,
    reasons: Optional[dict] = None,
    context: Optional[dict] = None,
    run_info: Optional[dict] = None,
) -> int:
    with store.tx() as db:
        revision = db.execute(
            "SELECT COALESCE(MAX(revision), 0) + 1 FROM editions WHERE theme=? AND edition_date=?",
            (theme, day),
        ).fetchone()[0]
        return db.execute(
            "INSERT INTO editions(theme, edition_date, revision, origin, status, title, "
            "description, track_ids, reasons, context, run_info, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                theme,
                day,
                revision,
                origin,
                status,
                title,
                description,
                json.dumps([str(x) for x in track_ids]),
                json.dumps(reasons or {}, ensure_ascii=False),
                json.dumps(context or {}, ensure_ascii=False),
                json.dumps(run_info or {}, ensure_ascii=False),
                utcnow(),
            ),
        ).lastrowid


def detail(store: Store, theme: str, day: Optional[str] = None) -> Optional[dict]:
    """One edition as a person would want to read it: the songs in order with
    their names and the DJ's reason for each."""
    edition = latest(store, theme, day)
    if edition is None:
        return None
    ids = edition["track_ids"]
    with store.read() as db:
        marks = ",".join("?" for _ in ids) or "''"
        known = {
            r["catalog_id"]: r
            for r in db.execute(
                f"SELECT catalog_id, name, artist FROM catalog_tracks "
                f"WHERE catalog_id IN ({marks})",
                ids,
            )
        }
        in_library = {
            r[0]
            for r in db.execute(
                f"SELECT catalog_id FROM library_songs WHERE removed_at IS NULL "
                f"AND catalog_id IN ({marks})",
                ids,
            )
        }
    reasons = edition["reasons"] or {}
    return {
        "id": edition["id"],
        "theme": edition["theme"],
        "date": edition["edition_date"],
        "revision": edition["revision"],
        "status": edition["status"],
        "origin": edition["origin"],
        "title": edition["title"],
        "description": edition["description"],
        "tracks": [
            {
                "position": index,
                "id": cid,
                "name": known[cid]["name"] if cid in known else None,
                "artist": known[cid]["artist"] if cid in known else None,
                "in_library": cid in in_library,
                "reason": reasons.get(cid, ""),
            }
            for index, cid in enumerate(ids, 1)
        ],
        "context": edition["context"],
        # what the DJ was offered is a ledger for later study, not something to read here
        "run": {k: v for k, v in (edition["run_info"] or {}).items() if k != "offered"},
        "published_at": edition["published_at"],
    }


def registry(store: Store) -> dict:
    with store.read() as db:
        return {
            r["theme"]: {"playlist_id": r["playlist_id"], "program": r["program"]}
            for r in db.execute("SELECT * FROM managed_playlists")
        }


def ensure_playlists(store: Store, writer, config: dict) -> dict:
    """Create the managed playlist of every theme that has none yet. This is the
    one-time step that needs the user's go-ahead; a registered playlist that was
    deleted in the meantime is reported, never silently recreated."""
    known = registry(store)
    result = {"created": [], "existing": [], "missing": []}
    for key, theme in config["themes"].items():
        if key in known:
            state = writer.playlist_state(known[key]["playlist_id"])
            bucket = "existing" if state["exists"] and state["can_edit"] else "missing"
            result[bucket].append(key)
            continue
        playlist_id = writer.create_playlist(theme["program"], PLAYLIST_NOTE)
        with store.tx() as db:
            db.execute(
                "INSERT INTO managed_playlists(theme, playlist_id, program, created_at) "
                "VALUES(?,?,?,?)",
                (key, playlist_id, theme["program"], utcnow()),
            )
        result["created"].append(key)
    return result


def forget_playlist(store: Store, theme: str) -> bool:
    """Drop a registry entry whose playlist the user deleted, so it can be recreated."""
    with store.tx() as db:
        return db.execute("DELETE FROM managed_playlists WHERE theme=?", (theme,)).rowcount > 0


def note_library_add(db, catalog_id, library_id, name, artist, theme, edition_id, stamp) -> None:
    """Put a song the radio has just brought into the library on its ledger — only
    for songs the library did not have a moment before. A song that was on the
    ledger earlier (brought in once, then removed) starts over: the old entry
    describes a stay that has ended, and left in place it would keep this new one
    from ever being looked at."""
    db.execute(
        "INSERT OR REPLACE INTO radio_library_adds(catalog_id, library_id, name, artist, "
        "theme, edition_id, added_at) VALUES(?,?,?,?,?,?,?)",
        (catalog_id, library_id, name, artist, theme, edition_id, stamp),
    )


def publish(store: Store, writer, config: dict, edition_id: int) -> dict:
    """Write one edition into its theme's managed playlist and verify the result."""
    edition = get(store, edition_id)
    if edition is None:
        raise EditionError("EDITION_NOT_FOUND")
    theme = config["themes"].get(edition["theme"])
    managed = registry(store).get(edition["theme"])
    if theme is None or managed is None:
        raise EditionError("NO_MANAGED_PLAYLIST")
    track_ids = [str(x) for x in edition["track_ids"]]
    if not track_ids:
        raise EditionError("EMPTY_EDITION")
    playlist_id = managed["playlist_id"]
    before = writer.playlist_state(playlist_id)
    if not before["exists"] or not before["can_edit"]:
        raise EditionError("MANAGED_PLAYLIST_GONE")
    region = websync.storefront(store, writer)
    already_there = writer.in_library_ids(track_ids, region)

    name = display_name(theme["program"], edition["title"])
    snapshot = {k: before[k] for k in ("name", "description", "track_ids")}
    with store.tx() as db:  # the snapshot is saved before anything is changed
        db.execute(
            "UPDATE editions SET snapshot=? WHERE id=?",
            (json.dumps(snapshot, ensure_ascii=False), edition_id),
        )
    writer.replace_tracks(playlist_id, track_ids)
    writer.update_details(playlist_id, name, edition["description"] or "")
    after = writer.playlist_state(playlist_id)
    checks = {
        "tracks_in_order": after["track_ids"] == track_ids,
        "name": after["name"] == name,
        "description": after["description"] == (edition["description"] or ""),
    }
    added = [x for x in track_ids if x not in already_there]
    now = utcnow()
    with store.tx() as db:
        for catalog_id in added:
            known = db.execute(
                "SELECT name, artist FROM catalog_tracks WHERE catalog_id=?", (catalog_id,)
            ).fetchone()
            note_library_add(
                db,
                catalog_id,
                after["library_ids"].get(catalog_id),
                known["name"] if known else None,
                known["artist"] if known else None,
                edition["theme"],
                edition_id,
                now,
            )
        db.execute(
            "UPDATE editions SET status=?, published_at=? WHERE id=?",
            ("published" if all(checks.values()) else "published_unverified", now, edition_id),
        )
    return {
        "edition_id": edition_id,
        "playlist_id": playlist_id,
        "name": name,
        "verified": all(checks.values()),
        "checks": checks,
        "added_to_library": added,
    }


def on_air(store: Store, theme_key: str) -> Optional[dict]:
    """The edition that was written to the show's playlist last — by when it was
    published, not by date or revision: an older revision can be published after a
    newer one (found on the live account, 2026-11-10)."""
    with store.read() as db:
        row = db.execute(
            "SELECT * FROM editions WHERE theme=? AND status IN ('published', "
            "'published_unverified') ORDER BY published_at DESC, id DESC LIMIT 1",
            (theme_key,),
        ).fetchone()
    return _row(row) if row else None


def _rollback_target(store: Store, theme_key: str):
    edition = on_air(store, theme_key)
    managed = registry(store).get(theme_key)
    if edition is None or managed is None:
        raise EditionError("NOTHING_TO_ROLL_BACK")
    snapshot = edition["snapshot"] or {}
    track_ids = [x for x in snapshot.get("track_ids") or [] if x]
    if not track_ids or not snapshot.get("name"):
        raise EditionError("NO_EARLIER_STATE")
    return edition, managed, snapshot, track_ids


def rollback_preview(store: Store, theme_key: str) -> dict:
    """What a rollback would do, without doing it."""
    edition, _, snapshot, track_ids = _rollback_target(store, theme_key)
    return {
        "edition_id": edition["id"],
        "takes_back": {"date": edition["edition_date"], "title": edition["title"]},
        "restores": {"name": snapshot["name"], "tracks": len(track_ids)},
    }


def rollback(
    store: Store, writer, config: dict, theme_key: str, expect_edition: Optional[int] = None
) -> dict:
    """Put a show's playlist back to what it was before its latest edition.
    ``expect_edition`` refuses to act when the latest edition is no longer the one
    that was previewed."""
    edition, managed, snapshot, track_ids = _rollback_target(store, theme_key)
    if expect_edition is not None and edition["id"] != expect_edition:
        raise EditionError("EDITION_CHANGED")
    writer.replace_tracks(managed["playlist_id"], track_ids)
    writer.update_details(
        managed["playlist_id"], snapshot["name"], snapshot.get("description") or ""
    )
    after = writer.playlist_state(managed["playlist_id"])
    with store.tx() as db:
        db.execute("UPDATE editions SET status='rolled_back' WHERE id=?", (edition["id"],))
    return {
        "rolled_back_edition": edition["id"],
        "restored_name": snapshot["name"],
        "verified": after["track_ids"] == track_ids and after["name"] == snapshot["name"],
        "note": "songs the edition added to the library stay there; the cover is not changed",
    }


def stand_in(
    store: Store, theme: dict, day: dt.date, exclude=(), exposure=None, new_share=None
) -> dict:
    """The rule-based edition used when the DJ could not deliver: the best of the
    candidate pool in a plain order, with a title that does not pretend otherwise.
    ``exposure`` keeps out what the shows aired lately, as in a DJ's briefing.
    ``new_share`` (config): no more never-played songs than a DJ's draft may have
    (``pool.new_limit``); the ones over it give way to songs the listener knows."""
    seed = f"{day.isoformat()}/{theme['key']}/stand-in"
    drawn = pool.candidate_pool(
        store, size=theme["tracks"], seed=seed, exclude=exclude, exposure=exposure
    )["tracks"][: theme["max_tracks"]]
    if new_share is not None:
        new = pool.unheard(store, drawn)
        over = set(new[pool.new_limit(len(drawn), new_share) :])
        if over:
            more = pool.candidate_pool(
                store, size=2 * theme["tracks"], seed=seed + "/known",
                exclude=[*exclude, *(t["id"] for t in drawn)], exposure=exposure,
            )["tracks"]  # fmt: skip
            unknown = set(pool.unheard(store, more))
            known = [t for t in more if t["id"] not in unknown]
            drawn = [t for t in drawn if t["id"] not in over] + known[: len(over)]
    return {
        "title": f"{day.month}月{day.day}日",
        "description": "今天 DJ 请假，这一期按你的收听记录自动排的。",
        "tracks": [{"id": t["id"], "reason": f"规则代班：{t['bucket']}"} for t in drawn],
    }


def pending_library_review(store: Store) -> list:
    """Songs the radio brought into the library that the user has not decided
    about, with ``plays_since``: plays since the song arrived, and ``days_played``:
    on how many different days.

    Music.app plays are recorded under the catalog id only once the local track
    has been linked to the catalog. Until then they sit under the local track,
    which is matched here by title and artist. ``None`` means no local copy was
    found and nothing was recorded — unknown, which is not the same as zero."""
    with store.read() as db:
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT a.catalog_id, a.library_id, a.name, a.artist, a.theme, a.added_at, "
                "date(a.added_at, 'localtime') AS added_day, "
                "EXISTS(SELECT 1 FROM track_links l WHERE l.catalog_id=a.catalog_id) AS linked "
                "FROM radio_library_adds a WHERE a.reviewed_at IS NULL ORDER BY a.added_at"
            )
        ]
        if not rows:
            return []
        unlinked: dict = {}
        for track in db.execute(
            "SELECT persistent_id, name, artist FROM local_tracks t WHERE removed_at IS NULL "
            "AND NOT EXISTS(SELECT 1 FROM track_links l WHERE l.persistent_id=t.persistent_id)"
        ):
            key = feedback.track_key(track["name"], track["artist"])
            unlinked.setdefault(key, []).append("pid:" + track["persistent_id"])
        for row in rows:
            by_name = unlinked.get(feedback.track_key(row["name"], row["artist"]), [])
            keys = [row["catalog_id"], *(by_name if row["name"] else [])]
            played, days = db.execute(
                "SELECT COALESCE(SUM(n), 0), COUNT(DISTINCT day) FROM daily_plays "
                "WHERE kind='play' AND n > 0 AND day >= ? "
                f"AND track_key IN ({','.join('?' for _ in keys)})",
                [row.pop("added_day"), *keys],
            ).fetchone()
            known = bool(row.pop("linked")) or len(keys) > 1
            row["plays_since"] = played if (played or known) else None
            row["days_played"] = days if (played or known) else None
    return rows


def review_decide(store: Store, writer, catalog_ids: list, decision: str) -> dict:
    """Settle songs from the review list: ``keep`` them, or ``remove`` them from
    the library. Only songs in the radio's own ledger that are still unreviewed
    can be touched — a song the listener added themself is never in that list."""
    if decision not in ("keep", "remove"):
        raise EditionError("INVALID_DECISION")
    done, skipped = [], []
    for catalog_id in dict.fromkeys(str(x) for x in catalog_ids or []):
        with store.read() as db:
            row = db.execute(
                "SELECT library_id FROM radio_library_adds WHERE catalog_id=? "
                "AND reviewed_at IS NULL",
                (catalog_id,),
            ).fetchone()
        if row is None:
            skipped.append({"id": catalog_id, "why": "not_in_review_list"})
            continue
        if decision == "remove":
            if not row["library_id"]:
                skipped.append({"id": catalog_id, "why": "library_id_unknown"})
                continue
            try:
                writer.remove_library_song(row["library_id"])
            except WebError as exc:
                skipped.append({"id": catalog_id, "why": exc.code})
                continue
        with store.tx() as db:
            db.execute(
                "UPDATE radio_library_adds SET reviewed_at=?, decision=? WHERE catalog_id=?",
                (utcnow(), "kept" if decision == "keep" else "removed", catalog_id),
            )
        done.append(catalog_id)
    return {"decision": decision, "done": done, "skipped": skipped}


__all__ = [
    "EditionError",
    "WebError",
    "display_name",
    "ensure_playlists",
    "forget_playlist",
    "get",
    "latest",
    "on_air",
    "pending_library_review",
    "publish",
    "recent",
    "record",
    "registry",
    "rollback",
    "rollback_preview",
    "stand_in",
]
