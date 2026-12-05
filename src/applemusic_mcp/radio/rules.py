"""Bottom lines for an edition.

The DJ chooses freely. Code enforces only what must never go wrong — the number
of tracks, that each one can actually be played from this account's storefront,
no duplicates, and nothing the user blocked — and, where the owner has set a limit,
too many songs that just aired, too many songs about "right now" or too many songs
the listener has never played. Everything else is reported as a warning for the DJ
to weigh, not as a rule.
"""

from __future__ import annotations

import re
from typing import Optional

from . import feedback, focus, pool, websync
from .store import Store, utcnow
from .webclient import WebClient

REPEAT_ALLOWANCE = 2  # with a limit set, this many recently aired songs always pass


def check_draft(
    store: Store,
    client: WebClient,
    catalog_ids: list,
    *,
    min_tracks: int,
    max_tracks: int,
    recent_ids=(),
    elsewhere_ids=(),
    now: Optional[str] = None,
    exposure: Optional[dict] = None,
    repeat_limit: Optional[float] = None,
    focus_entries=(),
    focus_limit: Optional[int] = None,
    new_share: Optional[float] = None,
    new_picks=(),
) -> dict:
    """``exposure`` (``report.exposure``) is what the radio aired lately in any show.
    Songs of the draft that are still cooling are named in RECENTLY_AIRED — a
    warning, or an error once they are more than ``repeat_limit`` of the draft
    (and more than ``REPEAT_ALLOWANCE`` songs) when the owner has set a limit.

    ``focus_entries`` (``focus.active``) and ``focus_limit``: more than that many
    songs about any of the entries — all entries counted together — is FOCUS_LIMIT,
    an error that names the songs. Without a limit nothing is counted (a playlist
    made on the spot may be all about one series if the listener asked for it).

    ``new_share`` (config): songs the listener has never played (``pool.unheard``)
    beyond ``pool.new_limit`` of the draft are NEW_SONGS, an error that names them;
    such a song among the first three is NEW_IN_OPENING, a warning. Without it
    nothing is counted."""
    ids = [str(x) for x in catalog_ids or []]
    errors: list = []
    warnings: list = []

    def error(code, detail, bad=()):
        errors.append({"code": code, "detail": detail, "ids": list(bad)})

    def warn(code, detail, bad=()):
        warnings.append({"code": code, "detail": detail, "ids": list(bad)})

    malformed = [x for x in ids if not re.fullmatch(r"\d{1,20}", x)]
    if malformed:
        error("INVALID_ID", "catalog song ids are digits only", malformed)
    seen, duplicates = set(), []
    for x in ids:
        if x in seen and x not in duplicates:
            duplicates.append(x)
        seen.add(x)
    if duplicates:
        error("DUPLICATE", "a song may appear once", duplicates)
    if not min_tracks <= len(ids) <= max_tracks:
        error("COUNT", f"{len(ids)} tracks given; this theme takes {min_tracks} to {max_tracks}")

    valid = [x for x in dict.fromkeys(ids) if x not in malformed]
    found: dict = {}
    if valid:
        region = websync.storefront(store, client)
        for start in range(0, len(valid), 100):
            body = client.get(
                f"/v1/catalog/{region}/songs", {"ids": ",".join(valid[start : start + 100])}
            )
            songs = [s for s in body.get("data") or [] if isinstance(s, dict) and s.get("id")]
            with store.tx() as db:
                websync.upsert_catalog(db, songs, utcnow())
            for song in songs:
                found[str(song["id"])] = song.get("attributes") or {}
    missing = [x for x in valid if x not in found]
    if missing:
        error("UNAVAILABLE", "not in this account's storefront", missing)
    unplayable = [x for x in valid if x in found and not found[x].get("playParams")]
    if unplayable:
        error("UNPLAYABLE", "listed in the catalog but cannot be played", unplayable)

    blocks = feedback.load(store)["blocks"]
    blocked = [
        x
        for x in valid
        if x in found and blocks.reason(x, found[x].get("name"), found[x].get("artistName"))
    ]
    if blocked:
        error("BLOCKED", "the user asked not to hear these (track or artist)", blocked)

    library = {t["catalog_id"]: t for t in pool.library_tracks(store, now)}
    with store.read() as db:
        in_cloud = pool.library_ids(db)
        owned = pool.library_keys(db)

    def in_library(x) -> bool:  # under this id, or the same recording under another
        attrs = found.get(x) or {}
        key = feedback.track_key(attrs.get("name"), attrs.get("artistName"))
        return x in in_cloud or x in library or (bool(attrs.get("name")) and key in owned)

    disliked = [x for x in valid if library.get(x, {}).get("disliked")]
    if disliked:
        warn("DISLIKED", "marked 'suggest less' in Apple Music", disliked)
    skip_prone = [
        x
        for x in valid
        if x in library
        and library[x]["skips"] >= pool.SKIP_PRONE_MIN_SKIPS
        and library[x]["skip_rate"] >= pool.SKIP_PRONE_RATE
    ]
    if skip_prone:
        warn("SKIP_PRONE", "usually skipped", skip_prone)
    recent = {str(x) for x in recent_ids}
    repeats = [x for x in valid if x in recent]
    if repeats:
        warn(
            "REPEAT",
            f"{len(repeats)} of {len(valid)} were in this theme's recent editions",
            repeats,
        )
    elsewhere = {str(x) for x in elsewhere_ids}
    shared = [x for x in valid if x in elsewhere]
    if shared:
        warn("ALSO_TODAY", "already in another show's edition today", shared)
    cooling = []
    for x in valid:
        attrs = found.get(x) or {}
        record = pool.aired(exposure, x, attrs.get("name"), attrs.get("artistName"))
        if record and record["cooling"]:
            cooling.append(x)
    if cooling:
        allowed = max(REPEAT_ALLOWANCE, int((repeat_limit or 0) * len(valid) + 1e-9))
        too_many = repeat_limit is not None and len(cooling) > allowed
        (error if too_many else warn)(
            "RECENTLY_AIRED",
            f"{len(cooling)} of {len(valid)} were on air in one of the shows in the last "
            "3 days, or 3 times or more in the last 14, or keep being passed over unheard: "
            "replace them" + (f" (at most {allowed} such songs are accepted)" if too_many else ""),
            cooling,
        )
    if focus_limit is not None and focus_entries:
        about = [
            x
            for x in valid
            if x in found
            and focus.related(
                focus_entries,
                found[x].get("name"),
                found[x].get("artistName"),
                found[x].get("albumName"),
            )
        ]
        if len(about) > focus_limit:
            error(
                "FOCUS_LIMIT",
                f"和 now.focus 有关的歌有 {len(about)} 首："
                + "、".join(f"「{found[x].get('name')}」" for x in about)
                + f"。now.focus 的所有条目加在一起，每期最多 {focus_limit} 首，不是每条各算；"
                f"换掉其中 {len(about) - focus_limit} 首",
                about,
            )
    if new_share is not None:
        new = pool.unheard(
            store,
            [
                {"id": x, "name": found[x].get("name"), "artist": found[x].get("artistName")}
                for x in valid
                if x in found
            ],
        )
        allowed = pool.new_limit(len(valid), new_share)
        if len(new) > allowed:
            error(
                "NEW_SONGS",
                f"他从没播放过的新歌有 {len(new)} 首："
                + "、".join(f"「{found[x].get('name')}」" for x in new)
                + f"。这一期 {len(valid)} 首，新歌最多 {allowed} 首（约五分之一）；"
                f"换掉其中 {len(new) - allowed} 首，换成他听过的歌",
                new,
            )
        missing = [x for x in new_picks if x not in valid]
        if missing:
            warn(
                "NEW_PICK_MISSING",
                f"抽签定下的新歌有 {len(missing)} 首没用上；除非不能播放或实在不搭，请用上它们",
                missing,
            )
        opening = [x for x in valid[:3] if x in new]
        if opening:
            warn(
                "NEW_IN_OPENING",
                "前三首里有他从没播放过的新歌："
                + "、".join(f"「{found[x].get('name')}」" for x in opening)
                + "。开头放他熟悉、常听的歌，新歌挪到中段",
                opening,
            )
    outside = [x for x in valid if x in found and not in_library(x)]
    if outside:
        warn(
            "NOT_IN_LIBRARY",
            f"{len(outside)} songs are not in the library and will be added to it by the playlist",
            outside,
        )

    tracks = [
        {
            "id": x,
            "name": found[x].get("name"),
            "artist": found[x].get("artistName"),
            "duration_ms": found[x].get("durationInMillis"),
            "locale": found[x].get("audioLocale"),
            "in_library": in_library(x),
        }
        for x in valid
        if x in found
    ]
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "tracks": tracks,
        "total_minutes": round(sum((t["duration_ms"] or 0) for t in tracks) / 60000, 1),
    }
