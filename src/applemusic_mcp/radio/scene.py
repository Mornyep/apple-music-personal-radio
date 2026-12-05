"""A playlist made on the spot for a scene the listener describes in a chat.

The model in that chat is the DJ here: it asks for a briefing, picks the songs,
has them checked, and then one new playlist is created. The user chose to have
this without a confirmation step, so the safety is in what it can do at all: it
creates ONE NEW playlist and fills it once. It cannot touch any existing
playlist — the managed shows included — because the only playlist id it ever
writes to is the one it has just been given by the create call.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Optional

from . import brief, editions, rules, websync
from .store import Store, default_dir, set_meta
from .webclient import WebError

TITLE_MAX, DESCRIPTION_MAX = 20, 90
DUPLICATE_WINDOW_MINUTES = 10
LOOKS = ("cool", "warm", "night", "fresh", "vivid", "calm", "festive")
MOTIFS = ("snow", "tree")
_CHRISTMAS = ("圣诞", "聖誕", "クリスマス", "christmas", "xmas")
_WINTER = ("雪", "冬", "寒", "snow", "winter")
_LOOK_WORDS = (
    ("night", ("深夜", "夜", "睡", "失眠", "凌晨", "night")),
    ("cool", ("雨", "冷", "海", "rain", "blue")),
    ("fresh", ("晨", "早", "春", "散步", "morning", "spring")),
    ("vivid", ("运动", "跑步", "健身", "派对", "开车", "兜风", "打扫", "夏", "party", "workout")),
    ("warm", ("咖啡", "午后", "暖", "秋", "读书", "写", "黄昏", "傍晚", "coffee", "autumn")),
    ("warm", ("厨房", "做饭", "下厨", "料理", "开火", "kitchen", "cook")),
)
_SEASON_LOOK = {"冬": "cool", "春": "fresh", "夏": "vivid", "秋": "warm"}


def style_for(title: str, scene_text: str = "", season: str = "", look: str = "", motif: str = ""):
    """Which palette and drawn motif a scene playlist's cover gets. What the DJ
    chose wins; otherwise the words of the title and the scene decide, then the
    season. Returns ``(look, motif_or_None)``."""
    words = f"{title} {scene_text}".lower()
    christmas = any(w in words for w in _CHRISTMAS)
    winter = any(w in words for w in _WINTER)
    if motif not in MOTIFS:
        motif = "" if motif == "none" else ("tree" if christmas else "snow" if winter else "")
    if look not in LOOKS:
        look = "festive" if christmas else "cool" if winter else ""
        for name, keys in () if look else _LOOK_WORDS:
            if any(k in words for k in keys):
                look = name
                break
        look = look or _SEASON_LOOK.get(season, "calm")
    return look, motif or None


def render_cover(store: Store, config: dict, playlist_id: str) -> Optional[Path]:
    """Draw the cover of a recorded scene playlist. Best effort, like the daily
    covers: a playlist without a picture is still a playlist."""
    with store.read() as db:
        row = db.execute(
            "SELECT * FROM scene_playlists WHERE playlist_id=?", (playlist_id,)
        ).fetchone()
    if not row:
        return None
    try:
        from . import cover

        day = dt.datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=dt.timezone.utc
        ).astimezone().date()  # fmt: skip
        facts = brief.day_facts(day, config.get("anniversaries") or ())
        look, motif = style_for(
            row["name"], row["scene"] or "", facts.get("season_zh") or "",
            row["look"] or "", row["motif"] or "",
        )  # fmt: skip
        weather = (brief.weather_for(store, config, day) or {}).get("description")
        weekday = facts.get("weekday_zh") or brief.WEEKDAYS[day.weekday()]
        footer = " · ".join(x for x in (f"{day.month}.{day.day}", weekday, weather) if x)
        folder = default_dir() / "covers"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / f"scene-{playlist_id}.png"
        cover.render_scene_cover(
            path, title=row["name"], mood=look, motif=motif, footer=footer, seed=playlist_id
        )
    except Exception:
        _set_cover(store, playlist_id, None, "render_failed")
        return None
    _set_cover(store, playlist_id, path, "rendered", look, motif or "none")
    return path


def apply_cover(store: Store, writer, playlist_id: str, **timing) -> str:
    """Put the rendered cover on the playlist (through Music.app on this Mac)."""
    with store.read() as db:
        row = db.execute(
            "SELECT name, cover_path FROM scene_playlists WHERE playlist_id=?", (playlist_id,)
        ).fetchone()
    if not row or not row["cover_path"] or not Path(row["cover_path"]).is_file():
        return "no_cover"
    try:
        from . import artwork

        status = artwork.set_cover(
            writer, playlist_id, row["name"], Path(row["cover_path"]), **timing
        )
    except Exception:
        status = "failed"
    _set_cover(store, playlist_id, None, status)
    return status


def _set_cover(store: Store, playlist_id: str, path, status: str, look=None, motif=None) -> None:
    with store.tx() as db:
        db.execute(
            "UPDATE scene_playlists SET cover_path=COALESCE(?, cover_path), cover_status=?, "
            "look=COALESCE(?, look), motif=COALESCE(?, motif) WHERE playlist_id=?",
            (str(path) if path else None, status, look, motif, playlist_id),
        )


def give_cover(store: Store, config: dict, writer, playlist_id: str, **timing) -> str:
    """Draw the cover and put it on the playlist. Returns the cover status."""
    if render_cover(store, config, playlist_id) is None:
        return "render_failed"
    return apply_cover(store, writer, playlist_id, **timing)


def covers_waiting(store: Store, now: Optional[dt.datetime] = None) -> list:
    """Scene playlists of the last two days whose cover has not reached them yet
    (Music.app was closed, or the new playlist had not synced to the Mac). Retries
    that did reach Music.app are spaced out by ``artwork.retry_due`` — a retry may
    open Music.app, which must not happen every five minutes."""
    from . import artwork

    now = now or dt.datetime.now(dt.timezone.utc)
    since = (now - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.read() as db:
        found = [
            r["playlist_id"]
            for r in db.execute(
                "SELECT playlist_id FROM scene_playlists WHERE created_at >= ? "
                "AND status LIKE 'filled%' AND COALESCE(cover_status, 'pending') IN "
                "('pending', 'rendered', 'music_not_running', 'music_unresponsive', "
                "'not_found', 'unverified')",
                (since,),
            )
        ]
    artwork.forget_tries(store, "scene:", {f"scene:{p}" for p in found})
    return [p for p in found if artwork.retry_due(store, f"scene:{p}", now)]


def retry_cover(store: Store, config: dict, writer, playlist_id: str, **timing) -> str:
    """One more try at a waiting scene cover (counted for the spacing)."""
    from . import artwork

    status = give_cover(store, config, writer, playlist_id, **timing)
    artwork.note_try(store, f"scene:{playlist_id}", status)
    return status


def text_problems(title: str, description: str, programs=()) -> list:
    problems = []
    if not title or len(title) > TITLE_MAX or editions.SEPARATOR in title or "\n" in title:
        problems.append(f"title 要有内容、不超过 {TITLE_MAX} 字、不含「｜」和换行")
    elif any(title.startswith(p) for p in programs):
        problems.append("title 不能以每日节目的名字开头")
    if len(description) > DESCRIPTION_MAX or "\n" in description:
        problems.append(f"description 不超过 {DESCRIPTION_MAX} 字、不换行")
    return problems


def check(store: Store, client, song_ids: list) -> dict:
    low, high = brief.SCENE_TRACKS
    return rules.check_draft(store, client, song_ids, min_tracks=low, max_tracks=high)


def _recent_duplicate(store: Store, name: str, ids: list, now: dt.datetime) -> Optional[dict]:
    since = (now - dt.timedelta(minutes=DUPLICATE_WINDOW_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.read() as db:
        row = db.execute(
            "SELECT playlist_id, name, status FROM scene_playlists WHERE name=? AND track_ids=? "
            "AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
            (name, json.dumps(ids), since),
        ).fetchone()
    return dict(row) if row else None


def create(
    store: Store,
    writer,
    config: dict,
    *,
    title: str,
    description: str = "",
    song_ids: list,
    scene: str = "",
    look: str = "",
    motif: str = "",
    now: Optional[dt.datetime] = None,
) -> dict:
    """Check the songs, then create one new playlist holding them in order. Its
    cover is made afterwards (``render_cover`` / ``apply_cover``)."""
    title, description = str(title or "").strip(), str(description or "").strip()
    programs = [t["program"] for t in config["themes"].values()]
    problems = text_problems(title, description, programs)
    if problems:
        return {"status": "rejected", "problems": problems}
    report = check(store, writer, song_ids)
    if not report["ok"]:
        return {"status": "rejected", "errors": report["errors"], "warnings": report["warnings"]}
    ids = [t["id"] for t in report["tracks"]]
    now = now or dt.datetime.now(dt.timezone.utc)
    again = _recent_duplicate(store, title, ids, now)
    if again:  # the same request sent twice (a retry after a timeout) makes one playlist
        return {
            "status": "already_created",
            "playlist_id": again["playlist_id"],
            "name": again["name"],
            "state": again["status"],
        }

    region = websync.storefront(store, writer)
    already_there = writer.in_library_ids(ids, region)
    playlist_id = writer.create_playlist(title, description)
    with store.tx() as db:  # recorded before it is filled, so a failure below leaves a trace
        db.execute(
            "INSERT INTO scene_playlists(playlist_id, name, description, scene, track_ids, status, "
            "created_at, look, motif, cover_status) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (playlist_id, title, description, str(scene or "")[:200], json.dumps(ids), "created",
             now.strftime("%Y-%m-%dT%H:%M:%SZ"), look if look in LOOKS else None,
             motif if motif in (*MOTIFS, "none") else None, "pending"),
        )  # fmt: skip
    try:
        writer.replace_tracks(playlist_id, ids)
        after = writer.playlist_state(playlist_id)
    except WebError as exc:
        return {
            "status": "created_empty",
            "playlist_id": playlist_id,
            "name": title,
            "code": exc.code,
            "note": "the playlist exists but could not be filled",
        }
    verified = after["track_ids"] == ids and after["name"] == title
    added = [x for x in ids if x not in already_there]
    names = {t["id"]: t for t in report["tracks"]}
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")  # the same clock as the duplicate check
    with store.tx() as db:
        db.execute(
            "UPDATE scene_playlists SET status=? WHERE playlist_id=?",
            ("filled" if verified else "filled_unverified", playlist_id),
        )
        for catalog_id in added:  # same ledger as the daily shows
            editions.note_library_add(
                db, catalog_id, after["library_ids"].get(catalog_id), names[catalog_id]["name"],
                names[catalog_id]["artist"], "scene", 0, stamp,
            )  # fmt: skip
    return {
        "status": "created",
        "playlist_id": playlist_id,
        "name": title,
        "tracks": len(ids),
        "minutes": report["total_minutes"],
        "verified": verified,
        "added_to_library": [
            {"id": x, "name": names[x]["name"], "artist": names[x]["artist"]} for x in added
        ],
        "warnings": [w["code"] for w in report["warnings"]],
        "cover": "being made (appears on the playlist within a minute or two)",
    }


def adopt(
    store: Store,
    writer,
    *,
    playlist_id: str,
    name: str,
    description: str = "",
    tracks: list,
    already_there: Optional[set],
    now: Optional[dt.datetime] = None,
) -> dict:
    """Take in a playlist that was just made for the listener by the older
    preview-and-approve tools, so that it is looked after like any scene playlist:
    it gets a cover, and the songs it brought into the library are on the ledger.

    ``tracks`` are its songs in order (``id``, ``name``, ``artist``).
    ``already_there`` are the catalog ids the library had just BEFORE the playlist
    was made; pass ``None`` when that was not established — then nothing goes on
    the ledger, because the ledger decides what may later be removed. Never
    changes the playlist, and a playlist already on record is left as it is."""
    state = writer.playlist_state(playlist_id)
    if not state["exists"]:
        return {"status": "not_found"}
    ids = [str(t["id"]) for t in tracks]
    names = {str(t["id"]): t for t in tracks}
    added = [] if already_there is None else [x for x in ids if x not in already_there]
    stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.tx() as db:
        taken = db.execute(
            "INSERT OR IGNORE INTO scene_playlists(playlist_id, name, description, scene, "
            "track_ids, status, created_at, cover_status) VALUES(?,?,?,?,?,?,?,?)",
            (playlist_id, name, description, "", json.dumps(ids), "filled", stamp, "pending"),
        ).rowcount
        if not taken:
            return {"status": "already_known"}
        for catalog_id in added:
            editions.note_library_add(
                db, catalog_id, state["library_ids"].get(catalog_id),
                names[catalog_id].get("name"), names[catalog_id].get("artist"), "scene", 0, stamp,
            )  # fmt: skip
    return {
        "status": "adopted",
        "added_to_library": [
            {"id": x, "name": names[x].get("name"), "artist": names[x].get("artist")} for x in added
        ],
        "library_known": already_there is not None,
    }


_BEFORE = "library_before:"
BEFORE_KEPT_DAYS = 7


def remember_library_before(store: Store, plan_id: str, already_there: Optional[set]) -> None:
    """Note, just before one of the older tools creates a playlist, which of its
    songs the library already has (``None``: could not be asked). It is kept until
    the playlist has been taken in — which may be a later call, when the first
    answer was "outcome unknown" and a recheck found the playlist after all."""
    now = dt.datetime.now(dt.timezone.utc)
    old = (now - dt.timedelta(days=BEFORE_KEPT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    note = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    note["there"] = None if already_there is None else sorted(already_there)
    with store.tx() as db:
        for row in db.execute(
            "SELECT key, value FROM meta WHERE key LIKE ?", (_BEFORE + "%",)
        ).fetchall():  # plans that never came to anything
            if json.loads(row["value"]).get("at", "") < old:
                db.execute("DELETE FROM meta WHERE key=?", (row["key"],))
        set_meta(db, _BEFORE + plan_id, json.dumps(note))


def library_before(store: Store, plan_id: str):
    """``(noted, already_there)`` for a plan: whether a note is waiting, and the
    catalog ids it holds (``None`` when the library could not be asked then)."""
    raw = store.get_meta(_BEFORE + plan_id)
    if not raw:
        return False, None
    there = json.loads(raw).get("there")
    return True, None if there is None else {str(x) for x in there}


def forget_library_before(store: Store, plan_id: str) -> None:
    with store.tx() as db:
        db.execute("DELETE FROM meta WHERE key=?", (_BEFORE + plan_id,))


def listing(store: Store, limit: int = 20) -> list:
    with store.read() as db:
        rows = db.execute(
            "SELECT playlist_id, name, description, scene, track_ids, status, created_at, "
            "cover_status FROM scene_playlists ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {**{k: r[k] for k in ("name", "description", "scene", "status", "created_at")},
         "cover": r["cover_status"], "tracks": len(json.loads(r["track_ids"]))}
        for r in rows
    ]  # fmt: skip
