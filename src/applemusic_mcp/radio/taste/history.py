"""The listening history as a timeline that can be cut at any moment.

``History`` holds everything the radio's database knows about what the listener did
(plays, skips, stars, "love" notes, which songs were in the library when), each
with the time it happened. ``History.as_of(t)`` gives a ``Snapshot``: the same
history with everything from ``t`` on left out. A scoring method only ever sees a
snapshot, so when a past edition is replayed it cannot see what happened while that
edition was on air.

How the facts of a song are worked out at a moment ``t`` (all strictly before ``t``):

* ``plays`` / ``skips`` — the larger of two counts. Music.app's lifetime counter of
  the song's library copies, rolled back to ``t`` by taking off every counter change
  (``mac_delta`` event) from ``t`` on; a copy the collector first saw at or after
  ``t`` is not counted, because when its earlier plays happened is unknown. And the
  dated events of every source, per day the most any one source saw (as the
  ``daily_plays`` view does, by UTC day here).
* ``loved`` — a star in Music.app at ``t`` (the current star, rolled back through
  the recorded star changes) or a "love" note made before ``t`` and not taken back
  by then.
* ``in_library`` — a library copy added before ``t`` and not removed by then.
* ``heard`` — ``plays > 0``: the definition ``pool.unheard`` uses (Music.app's
  counter, or a play in any source, under the song's id, a library track linked to
  it, or the same title and artist under another id), cut at ``t``.

A song is known by its catalog id; a library track that is not linked to the
catalog by ``"pid:<persistent id>"``; a play known only by title and artist by
``"key:<title+artist key>"``. Ids with the same title and artist
(``feedback.track_key``) are one song: the same recording often sits in the catalog
under several ids.

Nothing here writes, and ``History.load`` only reads.
"""

from __future__ import annotations

import bisect
import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from .. import feedback
from ..store import iso

COUNTER_SOURCE = "mac_delta"  # events that are changes of Music.app's own counters


@dataclass(frozen=True)
class Song:
    """A song to be scored, or one the history knows. ``id`` is a catalog id (or
    ``pid:…`` / ``key:…``, see the module text). ``genre`` is its first genre that
    says something (not "Music"), ``year`` the year it came out; both as Apple
    Music or Music.app gives them, ``None`` when unknown."""

    id: str
    name: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None
    genre: Optional[str] = None
    year: Optional[int] = None


@dataclass(frozen=True)
class Event:
    """One dated observation. ``kind`` is ``play`` or ``skip``; ``count`` how many;
    ``source`` where it came from (``mac_delta``, ``recent_played``,
    ``privacy_export`` …); ``track`` the Music.app track for counter changes."""

    at: str
    song: str
    kind: str
    count: int = 1
    source: str = ""
    track: Optional[str] = None


@dataclass(frozen=True)
class Track:
    """One Music.app library track as it stands now: its counters, its star, when
    the collector first saw it and when it was added / removed."""

    id: str  # persistent id
    song: str
    plays: int = 0
    skips: int = 0
    favorited: bool = False
    first_seen: str = ""
    added: Optional[str] = None
    removed: Optional[str] = None
    last_played: Optional[str] = None


@dataclass(frozen=True)
class StarChange:
    """A recorded change of a track's star: ``old`` → ``new`` at ``at``."""

    at: str
    track: str
    old: bool
    new: bool


@dataclass(frozen=True)
class Love:
    """A "love" note for a song: made at ``at``, taken back at ``revoked`` (or
    never). ``song`` is a catalog id or ``None``; ``key`` its title+artist key."""

    at: str
    song: Optional[str]
    key: str
    revoked: Optional[str] = None


@dataclass(frozen=True)
class Membership:
    """A song in the cloud library from ``added`` until ``removed`` (or now)."""

    song: str
    added: str
    removed: Optional[str] = None


@dataclass(frozen=True)
class SongFacts:
    """What a snapshot knows about one song. ``ids`` are all the ids it goes by."""

    id: str
    name: Optional[str]
    artist: Optional[str]
    plays: int
    skips: int
    loved: bool
    in_library: bool
    last_played: Optional[str]
    ids: tuple = ()
    genre: Optional[str] = None
    year: Optional[int] = None

    @property
    def heard(self) -> bool:
        return self.plays > 0


def _truthy(value) -> bool:
    return str(value) in ("1", "True", "true")


def _day(stamp: str) -> str:
    return stamp[:10]


_GENERIC_GENRES = {"music", "ミュージック", "音乐", "音樂", "음악"}


def _genre(value) -> Optional[str]:
    """The first genre that says something, from a JSON list (the catalog) or one
    name (Music.app)."""
    if not value:
        return None
    names = [value]
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:
            names = json.loads(value)
        except ValueError:
            return None
    for name in names if isinstance(names, list) else []:
        if isinstance(name, str) and name.strip() and name.strip().lower() not in _GENERIC_GENRES:
            return name.strip()
    return None


def _year(value) -> Optional[int]:
    """A year from ``2006-02-15`` or ``2006``; ``None`` for anything else (Music.app
    writes 0 for unknown)."""
    try:
        year = int(str(value)[:4])
    except (TypeError, ValueError):
        return None
    return year if 1000 <= year <= 9999 else None


class History:
    """Everything known, with times. Build it with ``History.load(store)`` or
    directly from the dataclasses above (tests do)."""

    def __init__(
        self,
        songs: Iterable[Song] = (),
        events: Iterable[Event] = (),
        tracks: Iterable[Track] = (),
        stars: Iterable[StarChange] = (),
        loves: Iterable[Love] = (),
        library: Iterable[Membership] = (),
    ):
        self.songs = {s.id: s for s in songs}
        self.events = sorted(events, key=lambda e: e.at)
        self.tracks = list(tracks)
        self.stars = sorted(stars, key=lambda s: s.at)
        self.loves = list(loves)
        self.library = list(library)
        for item in [*self.events, *self.tracks, *self.library]:
            self.songs.setdefault(item.song, Song(item.song))
        self._by_song: dict = defaultdict(list)  # song id -> events (sorted)
        self._counter: dict = defaultdict(list)  # track id -> counter events (sorted)
        for event in self.events:
            self._by_song[event.song].append(event)
            if event.source == COUNTER_SOURCE and event.track:
                self._counter[event.track].append(event)
        self._times = [e.at for e in self.events]
        self._song_times = {sid: [e.at for e in es] for sid, es in self._by_song.items()}
        self._counter_times = {tid: [e.at for e in es] for tid, es in self._counter.items()}
        self._tracks: dict = defaultdict(list)
        for track in self.tracks:
            self._tracks[track.song].append(track)
        self._stars: dict = defaultdict(list)
        for change in self.stars:
            self._stars[change.track].append(change)
        self._loves_by_id: dict = defaultdict(list)
        self._loves_by_key: dict = defaultdict(list)
        for love in self.loves:
            if love.song:
                self._loves_by_id[love.song].append(love)
            self._loves_by_key[love.key].append(love)
        self._library: dict = defaultdict(list)
        for member in self.library:
            self._library[member.song].append(member)
        self._key: dict = {}
        self._by_key: dict = defaultdict(set)
        for song in self.songs.values():
            if song.name:
                key = feedback.track_key(song.name, song.artist)
                self._key[song.id] = key
                self._by_key[key].add(song.id)

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, store) -> "History":
        """Read the whole history from the radio's database (read only)."""
        with store.read() as db:
            link = {
                r[0]: str(r[1])
                for r in db.execute(
                    "SELECT persistent_id, catalog_id FROM track_links WHERE catalog_id IS NOT NULL"
                )
            }

            def song_of(pid, catalog_id=None, name=None, artist=None) -> Optional[str]:
                if catalog_id:
                    return str(catalog_id)
                if pid and pid in link:
                    return link[pid]
                if pid:
                    return f"pid:{pid}"
                if name:
                    return f"key:{feedback.track_key(name, artist)}"
                return None

            names: dict = {}
            for r in db.execute(
                "SELECT catalog_id, name, artist, album, genres, release_date FROM catalog_tracks"
            ):
                names[str(r[0])] = Song(str(r[0]), r[1], r[2], r[3], _genre(r[4]), _year(r[5]))
            for r in db.execute(
                "SELECT catalog_id, name, artist, album, genres, release_date FROM library_songs "
                "WHERE catalog_id IS NOT NULL"
            ):
                names.setdefault(
                    str(r[0]), Song(str(r[0]), r[1], r[2], r[3], _genre(r[4]), _year(r[5]))
                )
            tracks = []
            for r in db.execute(
                "SELECT persistent_id, name, artist, album, played_count, skipped_count, "
                "favorited, first_seen, date_added, removed_at, played_date, genre, year "
                "FROM local_tracks"
            ):
                sid = song_of(r[0])
                names.setdefault(sid, Song(sid, r[1], r[2], r[3], _genre(r[11]), _year(r[12])))
                tracks.append(
                    Track(
                        id=r[0], song=sid, plays=int(r[4] or 0), skips=int(r[5] or 0),
                        favorited=bool(r[6]), first_seen=iso(r[7]) or "",
                        added=iso(r[8]), removed=iso(r[9]), last_played=iso(r[10]),
                    )
                )  # fmt: skip
            events = []
            for r in db.execute(
                "SELECT source, kind, persistent_id, catalog_id, name, artist, occurred_at, count "
                "FROM play_events WHERE kind IN ('play', 'skip')"
            ):
                at = iso(r[6])
                sid = song_of(r[2], r[3], r[4], r[5])
                if not at or not sid:
                    continue
                if sid not in names and r[4]:
                    names[sid] = Song(sid, r[4], r[5])
                events.append(
                    Event(at, sid, r[1], int(r[7] if r[7] is not None else 1), r[0], r[2])
                )
            stars = [
                StarChange(iso(r[2]), r[0], _truthy(r[3]), _truthy(r[4]))
                for r in db.execute(
                    "SELECT persistent_id, field, observed_at, old_value, new_value "
                    "FROM flag_events WHERE field='favorited' ORDER BY observed_at, id"
                )
                if iso(r[2])
            ]
            loves = [
                Love(iso(r[0]), str(r[1]) if r[1] else None, r[2], iso(r[3]))
                for r in db.execute(
                    "SELECT created_at, catalog_id, match_key, revoked_at FROM preferences "
                    "WHERE verdict='love' AND scope='track'"
                )
                if iso(r[0])
            ]
            library = [
                Membership(str(r[0]), iso(r[1]), iso(r[2]))
                for r in db.execute(
                    "SELECT catalog_id, first_seen, removed_at FROM library_songs "
                    "WHERE catalog_id IS NOT NULL"
                )
                if iso(r[1])
            ]
        return cls(names.values(), events, tracks, stars, loves, library)

    # ------------------------------------------------------------------ cutting
    def as_of(self, moment: str) -> "Snapshot":
        """The history as it stood just before ``moment`` (UTC,
        ``YYYY-MM-DDTHH:MM:SSZ``): nothing at or after it is visible."""
        return Snapshot(self, moment)

    # ------------------------------------------------------------------ internals
    def _ids(self, song: Song) -> set:
        ids = {song.id}
        if song.name:
            ids |= self._by_key.get(feedback.track_key(song.name, song.artist), set())
        key = self._key.get(song.id)
        if key:
            ids |= self._by_key[key]
        return ids

    def _counted(self, track: Track, kind: str, moment: str) -> int:
        """A track's counter rolled back to ``moment``; 0 for a track first seen
        at or after it."""
        if not track.first_seen or track.first_seen >= moment:
            return 0
        later = self._counter.get(track.id, [])
        start = bisect.bisect_left(self._counter_times.get(track.id, []), moment)
        taken = sum(e.count for e in later[start:] if e.kind == kind)
        return max(0, (track.plays if kind == "play" else track.skips) - taken)

    def _starred(self, track: Track, moment: str) -> bool:
        if not track.first_seen or track.first_seen >= moment:
            return False
        changes = self._stars.get(track.id, [])
        later = [c for c in changes if c.at >= moment]
        return later[0].old if later else track.favorited

    def _facts(self, ids: set, moment: str, label: Song) -> SongFacts:
        counted = {"play": 0, "skip": 0}
        per_day: dict = defaultdict(lambda: defaultdict(int))  # (kind, day) -> source -> n
        last = None
        loved = in_library = False
        keys = set()
        for sid in ids:
            if sid in self._key:
                keys.add(self._key[sid])
            for track in self._tracks.get(sid, ()):
                counted["play"] += self._counted(track, "play", moment)
                counted["skip"] += self._counted(track, "skip", moment)
                loved = loved or self._starred(track, moment)
                if _begun(track) < moment and not (track.removed and track.removed <= moment):
                    in_library = True
                if track.last_played and track.last_played < moment:
                    last = max(filter(None, [last, track.last_played]))
            events = self._by_song.get(sid, ())
            stop = bisect.bisect_left(self._song_times.get(sid, []), moment)
            for event in events[:stop]:
                per_day[(event.kind, _day(event.at))][event.source] += event.count
                if event.kind == "play" and event.count > 0:
                    last = max(filter(None, [last, event.at]))
            for member in self._library.get(sid, ()):
                if member.added < moment and not (member.removed and member.removed <= moment):
                    in_library = True
            for love in self._loves_by_id.get(sid, ()):
                loved = loved or _active(love, moment)
        for key in keys | ({feedback.track_key(label.name, label.artist)} if label.name else set()):
            for love in self._loves_by_key.get(key, ()):
                loved = loved or _active(love, moment)
        from_events = {"play": 0, "skip": 0}
        for (kind, _), sources in per_day.items():
            from_events[kind] += max(sources.values())
        return SongFacts(
            id=label.id,
            name=label.name,
            artist=label.artist,
            plays=max(counted["play"], from_events["play"]),
            skips=max(counted["skip"], from_events["skip"]),
            loved=loved,
            in_library=in_library,
            last_played=last,
            ids=tuple(sorted(ids)),
            genre=label.genre or self._first(ids, "genre"),
            year=label.year or self._first(ids, "year"),
        )

    def _first(self, ids: set, what: str):
        """``genre`` or ``year`` from whichever of a song's ids has one."""
        for sid in sorted(ids):
            value = getattr(self.songs.get(sid), what, None)
            if value:
                return value
        return None


def _begun(track: Track) -> str:
    """When a track was first in the library as far as anything says: added, or
    first seen by the collector, whichever is earlier ("~" for never)."""
    return min(filter(None, [track.added, track.first_seen]), default="~")


def _active(love: Love, moment: str) -> bool:
    return love.at < moment and not (love.revoked and love.revoked < moment)


@dataclass
class Snapshot:
    """The history up to (not including) ``as_of``. This is all a scoring method
    gets to see. Read only; results are cached, so do not change what it returns."""

    history: History
    as_of: str
    _songs: Optional[list] = field(default=None, repr=False)

    def earlier(self, moment: str) -> "Snapshot":
        """The same history cut at an earlier ``moment`` — for a method that learns
        from what happened between then and ``as_of``. A later moment is refused:
        that would show what this snapshot hides."""
        if not isinstance(moment, str) or moment > self.as_of:
            raise ValueError("a snapshot can only be cut earlier")
        return Snapshot(self.history, moment)

    def facts(self, song: Song) -> SongFacts:
        """What was known about ``song`` at ``as_of``, under any of its ids."""
        return self.history._facts(self.history._ids(song), self.as_of, song)

    def songs(self) -> list:
        """Every song known at ``as_of`` — in the library then, or played, skipped
        or loved before then — once each (ids with one title and artist together)."""
        if self._songs is None:
            h, moment = self.history, self.as_of
            known = set()
            for sid, events in h._by_song.items():
                if events and events[0].at < moment:
                    known.add(sid)
            for sid, tracks in h._tracks.items():
                if any(_begun(t) < moment for t in tracks):
                    known.add(sid)
            for sid, members in h._library.items():
                if any(m.added < moment for m in members):
                    known.add(sid)
            for love in h.loves:
                if love.at < moment and love.song:
                    known.add(love.song)
            seen: set = set()
            out = []
            for sid in sorted(known):
                if sid in seen:
                    continue
                song = h.songs.get(sid, Song(sid))
                ids = h._ids(song)
                seen |= ids
                out.append(h._facts(ids, moment, song))
            self._songs = out
        return self._songs

    def events(self) -> Sequence[Event]:
        """The dated play and skip events before ``as_of``, oldest first."""
        h = self.history
        return tuple(h.events[: bisect.bisect_left(h._times, self.as_of)])


def artist_key(artist: Optional[str]) -> str:
    """The key artists are grouped by (``feedback.artist_key``: the whole credit
    line, case, width and punctuation ignored). ``"a:"`` for no artist."""
    return feedback.artist_key(artist)
