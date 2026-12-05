"""Automatic clean-up of songs the radio brought into the library.

The owner's rule (2026-11-10), replacing "keep them and ask me weekly":

* A song that entered the library only because a radio playlist contained it
  stays while that playlist still holds it. For a daily show that is until the
  next edition replaces it; for a scene playlist, until the owner deletes the
  playlist.
* After that, a song from a daily show gets seven more days. Starred songs stay,
  and so does a song the owner came back to: one played on two different days
  since it arrived. What is left after the seven days is removed, heard or not.
  (Changed 2026-11-12. Before, a song that was heard and not starred went the
  moment its show moved on — so nothing the owner listened to ever stayed, and
  the DJ read every such removal as "did not like it".)
* Deleting a scene playlist is the owner saying "done with this": its songs go
  with it at once, heard or not (clarified 2026-11-10, when a song lingered after
  its playlist was deleted). Taking one song out of a scene playlist that is kept
  says the same about that song. Stars and the owner's own playlists still keep
  them.
* A song the owner put into a playlist of their own is never removed — taking a
  song out of the library also takes it out of every playlist.

What this module may delete is fenced in three ways. It only ever looks at the
radio's own ledger (``radio_library_adds``), so a song the owner added is not
even a candidate. It removes nothing it cannot fully check: if Music.app is not
running, or the song cannot be found on this Mac, the decision waits. And one run
removes at most ``MAX_REMOVALS`` songs.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import unicodedata
from typing import Callable, Optional

from . import editions, feedback, local
from .store import Store, set_meta, utcnow
from .webclient import WebError

GRACE_DAYS = 7
COME_BACK_DAYS = 2  # played on this many different days: the owner came back to it
MAX_REMOVALS = 25
EVERY_HOURS = 6
PROBE_MINUTES = 30

WATCH_SCRIPT = """
function run() {
  const app = Application('Music');
  if (!app.running()) return JSON.stringify({error: 'MUSIC_NOT_RUNNING'});
  const wanted = __WANTED__;
  const seen = {};
  app.userPlaylists().forEach(p => {
    let name;
    try { name = p.name().normalize('NFC'); } catch (e) { return; }
    if (wanted.indexOf(name) < 0) return;
    seen[name] = seen[name] || [];
    try { p.tracks.persistentID().forEach(id => seen[name].push(id)); } catch (e) {}
  });
  return JSON.stringify({playlists: seen});
}
"""

HOLDING_SCRIPT = """
function run() {
  const app = Application('Music');
  if (!app.running()) return JSON.stringify({error: 'MUSIC_NOT_RUNNING'});
  const wanted = __WANTED__;
  const library = app.libraryPlaylists()[0];
  const lists = app.userPlaylists();
  const info = lists.map(p => {
    try { return {name: p.name(), plain: !p.smart() && String(p.specialKind()) === 'none'}; }
    catch (e) { return null; }
  });
  const result = wanted.map(w => {
    let ids = [];
    try {
      ids = library.tracks.whose({name: w.name})()
        .filter(t => t.artist() === w.artist).map(t => t.persistentID());
    } catch (e) { return {name: w.name, artist: w.artist, found: false, playlists: []}; }
    const held = [];
    lists.forEach((p, i) => {
      if (!info[i]) { held.push('?'); return; }
      if (!info[i].plain) return;
      try {
        const inList = id => p.tracks.whose({persistentID: id})().length > 0;
        if (ids.some(inList)) held.push(info[i].name);
      } catch (e) { held.push('?'); }
    });
    return {name: w.name, artist: w.artist, found: ids.length > 0, playlists: held};
  });
  return JSON.stringify({result: result});
}
"""


class CleanupError(Exception):
    pass


def playlists_holding(songs: list, runner: Optional[Callable] = None) -> dict:
    """Which of the owner's plain playlists (not smart ones) hold each song, asked
    of Music.app on this Mac. Returns ``{(name, artist): [playlist names]}``; a song
    this Mac does not have is left out, and ``"?"`` stands for a playlist that could
    not be read. Raises ``CleanupError`` when Music.app cannot be asked at all."""
    if not songs:
        return {}
    wanted = json.dumps([{"name": s["name"], "artist": s["artist"]} for s in songs])
    try:
        raw = (runner or local.run_jxa)(HOLDING_SCRIPT.replace("__WANTED__", wanted), 120)
        data = json.loads(raw)
    except Exception:
        raise CleanupError("MUSIC_UNAVAILABLE") from None
    if not isinstance(data, dict) or "result" not in data:
        raise CleanupError(str((data or {}).get("error") or "MUSIC_UNAVAILABLE"))
    return {
        (item["name"], item["artist"]): list(item.get("playlists") or [])
        for item in data["result"]
        if item.get("found")
    }


def scene_playlists_changed(store: Store, config: dict, runner: Optional[Callable] = None) -> bool:
    """Has a scene playlist whose songs are still on the ledger vanished from this
    Mac's Music.app, or does it hold different songs than when this last looked?
    That is how a deleted playlist, or a song taken out of one, is noticed within
    minutes instead of hours. It asks Music.app only — no network — so it can be
    asked on every tick, and it decides nothing: ``run`` asks the account before it
    acts. When there is nothing to watch, Music.app is not asked at all; unsure
    means False. It remembers what it saw, so one change is reported once (a
    playlist that is missing keeps being reported until ``run`` has dealt with it)."""
    with store.read() as db:
        waiting = {
            r["catalog_id"]
            for r in db.execute(
                "SELECT catalog_id, theme FROM radio_library_adds WHERE reviewed_at IS NULL"
            )
            if r["theme"] not in config["themes"]
        }
        watched = sorted(
            {
                unicodedata.normalize("NFC", r["name"])
                for r in db.execute(
                    "SELECT name, track_ids FROM scene_playlists WHERE status != 'deleted'"
                )
                if waiting & set(json.loads(r["track_ids"]))
            }
        )
    if not watched:
        return False
    try:
        script = WATCH_SCRIPT.replace("__WANTED__", json.dumps(watched))
        seen = json.loads((runner or local.run_jxa)(script, 60))["playlists"]
        picture = json.dumps({name: sorted(seen[name]) for name in sorted(seen)})
    except Exception:
        return False
    if any(name not in seen for name in watched):
        return True
    mark = hashlib.sha256(picture.encode()).hexdigest()
    if mark == store.get_meta("cleanup_scene_seen"):
        return False
    with store.tx() as db:
        set_meta(db, "cleanup_scene_seen", mark)
    return True


def _stamp(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(stamp: str) -> dt.datetime:
    return dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def _starred(store: Store, writer, row: dict) -> bool:
    if writer.is_favorite(row["catalog_id"]):
        return True
    if row["library_id"] and writer.library_favorite(row["library_id"]):
        return True
    key = feedback.track_key(row["name"], row["artist"])
    with store.read() as db:  # the star as this Mac last saw it
        for track in db.execute(
            "SELECT name, artist FROM local_tracks WHERE favorited=1 AND removed_at IS NULL "
            "AND name=?",
            (row["name"],),
        ):
            if feedback.track_key(track["name"], track["artist"]) == key:
                return True
    return False


def _settle(store: Store, catalog_id: str, decision: str, reason: str) -> None:
    with store.tx() as db:
        db.execute(
            "UPDATE radio_library_adds SET reviewed_at=?, decision=?, reason=? WHERE catalog_id=?",
            (utcnow(), decision, reason, catalog_id),
        )


def run(
    store: Store,
    writer,
    config: dict,
    now: Optional[dt.datetime] = None,
    holder: Optional[Callable] = None,
    dry_run: bool = False,
) -> dict:
    """Apply the rule once. Returns what was kept, removed, left waiting and put
    off; with ``dry_run`` nothing is written anywhere."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out = {"checked": 0, "kept": [], "removed": [], "waiting": [], "postponed": []}
    with store.read() as db:
        released_at = {
            r["catalog_id"]: r["released_at"]
            for r in db.execute(
                "SELECT catalog_id, released_at FROM radio_library_adds WHERE reviewed_at IS NULL"
            )
        }
        scenes = [
            dict(r)
            for r in db.execute("SELECT playlist_id, name, track_ids, status FROM scene_playlists")
        ]
    rows = editions.pending_library_review(store)
    out["checked"] = len(rows)
    if not rows:
        return out

    programs = [t["program"] for t in config["themes"].values()]
    on_air = set()
    for theme in config["themes"]:
        current = editions.on_air(store, theme)
        on_air |= {str(x) for x in (current or {}).get("track_ids") or []}
    alive: dict = {}
    holds: dict = {}  # what each living scene playlist has in it right now

    def scene_alive(playlist: dict) -> bool:
        if playlist["status"] == "deleted":
            return False
        pid = playlist["playlist_id"]
        if pid not in alive:
            state = writer.playlist_state(pid)
            alive[pid] = bool(state["exists"])
            holds[pid] = {str(x) for x in state["track_ids"] if x}
            renamed = alive[pid] and state["name"] and state["name"] != playlist["name"]
            if renamed:  # keep knowing it by the name the owner gave it
                playlist["name"] = state["name"]
            if not dry_run and (renamed or not alive[pid]):
                with store.tx() as db:
                    if renamed:
                        db.execute(
                            "UPDATE scene_playlists SET name=? WHERE playlist_id=?",
                            (state["name"], pid),
                        )
                    else:
                        db.execute(
                            "UPDATE scene_playlists SET status='deleted' WHERE playlist_id=?",
                            (pid,),
                        )
        return alive[pid]

    def label(row: dict) -> dict:
        return {"id": row["catalog_id"], "name": row["name"], "artist": row["artist"]}

    due = []
    for row in rows:
        cid = row["catalog_id"]
        try:
            if row["theme"] in config["themes"]:
                held, let_go = cid in on_air, ""
            else:
                origins = [s for s in scenes if cid in json.loads(s["track_ids"])]
                if not origins:
                    out["postponed"].append({**label(row), "why": "origin_unknown"})
                    continue
                # every one is asked (no short cut), so a deleted one is marked as such
                living = [s for s in origins if scene_alive(s)]
                # (a daily show that picked the song up meanwhile holds it as well)
                held = cid in on_air or any(cid in holds[s["playlist_id"]] for s in living)
                # the owner's own doing: deleted every scene playlist that had it, or
                # took this song out of the ones that are left
                let_go = "taken_out_of_playlist" if living else "playlist_deleted"
            if held:  # its playlist still has it
                if released_at.get(cid) and not dry_run:
                    with store.tx() as db:
                        db.execute(
                            "UPDATE radio_library_adds SET released_at=NULL WHERE catalog_id=?",
                            (cid,),
                        )
                out["waiting"].append({**label(row), "why": "still_in_its_playlist"})
                continue
            since = released_at.get(cid) or _stamp(now)
            if not released_at.get(cid) and not dry_run:
                with store.tx() as db:
                    db.execute(
                        "UPDATE radio_library_adds SET released_at=? WHERE catalog_id=?",
                        (since, cid),
                    )
            if _starred(store, writer, row):
                out["kept"].append({**label(row), "why": "starred"})
                if not dry_run:
                    _settle(store, cid, "kept", "starred")
                continue
            heard = bool(row["plays_since"])
            if let_go:  # the owner's own doing: no waiting
                due.append((row, "heard_not_starred" if heard else let_go))
            elif (row["days_played"] or 0) >= COME_BACK_DAYS:
                out["kept"].append({**label(row), "why": "played_again"})
                if not dry_run:
                    _settle(store, cid, "kept", "played_again")
            elif now < _moment(since) + dt.timedelta(days=GRACE_DAYS):
                why = "heard_once" if heard else "not_heard_yet"
                out["waiting"].append({**label(row), "why": why})
            else:
                due.append((row, "not_played_again" if heard else "unheard_7_days"))
        except WebError as exc:
            out["postponed"].append({**label(row), "why": exc.code})

    if not due:
        return out
    try:
        holding = (holder or playlists_holding)([row for row, _ in due])
    except CleanupError as exc:
        out["postponed"] += [{**label(row), "why": str(exc)} for row, _ in due]
        return out
    living_scenes = {
        s["name"] for s in scenes if s["status"] != "deleted" and alive.get(s["playlist_id"], True)
    }
    for row, reason in due:
        cid = row["catalog_id"]
        found = holding.get((row["name"], row["artist"]))
        if found is None:
            out["postponed"].append({**label(row), "why": "not_on_this_mac_yet"})
            continue
        others = [
            n
            for n in found
            if not any(n == p or n.startswith(p + editions.SEPARATOR) for p in programs)
        ]
        if "?" in others:
            out["postponed"].append({**label(row), "why": "playlist_unreadable"})
        elif any(n not in living_scenes for n in others):
            out["kept"].append({**label(row), "why": "in_your_playlist"})
            if not dry_run:
                _settle(store, cid, "kept", "in_your_playlist")
        elif others:  # only in a scene playlist the owner still has
            out["waiting"].append({**label(row), "why": "in_a_scene_playlist"})
        elif not row["library_id"]:
            out["postponed"].append({**label(row), "why": "library_id_unknown"})
        elif len(out["removed"]) >= MAX_REMOVALS:
            out["postponed"].append({**label(row), "why": "limit_per_run"})
        elif dry_run:
            out["removed"].append({**label(row), "why": reason})
        else:
            try:
                writer.remove_library_song(row["library_id"])
            except WebError as exc:
                out["postponed"].append({**label(row), "why": exc.code})
                continue
            _settle(store, cid, "removed", reason)
            out["removed"].append({**label(row), "why": reason})
    return out


def maybe_run(
    store: Store,
    writer_factory: Callable,
    config: dict,
    force: bool = False,
    probe: Optional[Callable] = None,
) -> Optional[dict]:
    """Run at most every few hours, or right after a new edition went out, or —
    at most every half hour — when a scene playlist has vanished from this Mac or
    no longer holds the same songs."""
    last = store.get_meta("cleanup_at")
    now = dt.datetime.now(dt.timezone.utc)
    if not force and last and now - _moment(last) < dt.timedelta(hours=EVERY_HOURS):
        probed = store.get_meta("cleanup_probe_at")
        if probed and now - _moment(probed) < dt.timedelta(minutes=PROBE_MINUTES):
            return None
        if not (probe or scene_playlists_changed)(store, config):
            return None
        with store.tx() as db:
            set_meta(db, "cleanup_probe_at", _stamp(now))
    with store.read() as db:
        waiting = db.execute(
            "SELECT COUNT(*) FROM radio_library_adds WHERE reviewed_at IS NULL"
        ).fetchone()[0]
    with store.tx() as db:
        set_meta(db, "cleanup_at", _stamp(now))
    if not waiting:
        return None
    return run(store, writer_factory(), config, now)


def settled_recently(store: Store, days: int = 30, now: Optional[dt.datetime] = None) -> list:
    since = _stamp((now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(days=days))
    with store.read() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT catalog_id, name, artist, theme, decision, reason, reviewed_at "
                "FROM radio_library_adds WHERE reviewed_at >= ? ORDER BY reviewed_at DESC",
                (since,),
            )
        ]
