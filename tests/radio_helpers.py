"""Shared builders for the radio tests (plain data, no fixtures)."""

from applemusic_mcp.radio.store import set_meta
from applemusic_mcp.radio.webclient import WebError

NOW = "2026-11-10T04:00:00Z"


class FakeClient:
    """Answers GETs from a route table: path -> body, callable(params) or WebError."""

    def __init__(self, routes=None, budget=1000):
        self.routes, self.budget, self.requests, self.calls = routes or {}, budget, 0, []

    def get(self, path, params=None):
        if self.requests >= self.budget:
            raise WebError("BUDGET_EXHAUSTED")
        self.requests += 1
        self.calls.append((path, dict(params or {})))
        answer = self.routes[path]
        if callable(answer):
            answer = answer(dict(params or {}))
        if isinstance(answer, WebError):
            raise answer
        return answer


def catalog_song(i, playable=True, **attrs):
    base = {
        "name": f"Song {i}",
        "artistName": "Artist",
        "albumName": "Album",
        "durationInMillis": 180000,
        "isrc": f"ISRC{i}",
        "audioLocale": "ja",
        "genreNames": ["J-Pop"],
        "releaseDate": "2024-01-01",
    }
    if playable:
        base["playParams"] = {"id": str(i), "kind": "song"}
    base.update(attrs)
    return {"id": str(i), "type": "songs", "attributes": base}


def add_track(
    db,
    cid,
    name=None,
    artist="Artist",
    *,
    plays=10,
    skips=0,
    last_played="2026-11-01T00:00:00Z",
    added="2024-01-01T00:00:00Z",
    favorited=0,
    disliked=0,
    cloud_status="subscription",
    locale="ja",
    genre="Pop",
    pid=None,
    album="Album",
):
    """Insert one library song: Music.app row, cloud row, link and catalog details."""
    name = name or f"Song {cid}"
    pid = pid or f"P{cid}"
    db.execute(
        "INSERT INTO local_tracks(persistent_id, name, artist, album, genre, duration_s, "
        "date_added, cloud_status, track_class, played_count, played_date, skipped_count, skipped_date, "
        "favorited, disliked, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            pid,
            name,
            artist,
            album,
            genre,
            180.0,
            added,
            cloud_status,
            "sharedTrack",
            plays,
            last_played,
            skips,
            None,
            favorited,
            disliked,
            NOW,
            NOW,
        ),
    )
    db.execute(
        "INSERT OR IGNORE INTO library_songs(library_id, catalog_id, name, artist, album, "
        "duration_ms, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?)",
        (f"i.{cid}", str(cid), name, artist, album, 180000, NOW, NOW),
    )
    db.execute(
        "INSERT INTO track_links VALUES(?,?,?,?,?,?)",
        (pid, f"i.{cid}", str(cid), "name_artist_album", 1.0, NOW),
    )
    db.execute(
        "INSERT OR IGNORE INTO catalog_tracks(catalog_id, name, artist, album, duration_ms, "
        "audio_locale, genres, fetched_at) VALUES(?,?,?,?,?,?,?,?)",
        (str(cid), name, artist, album, 180000, locale, "[]", NOW),
    )


def set_storefront(store, code="jp"):
    with store.tx() as db:
        set_meta(db, "storefront", code)


class FakeAccount:
    """An in-memory stand-in for AccountWriter: playlists, a library, and a log of writes."""

    def __init__(self, library=()):
        self.playlists, self.library, self.writes, self.counter = {}, set(map(str, library)), [], 0
        self.fail_on = None
        self.requests = 0

    def _maybe_fail(self, operation):
        if self.fail_on == operation:
            raise WebError("HTTP_500")

    def create_playlist(self, name, description=""):
        self._maybe_fail("create")
        self.counter += 1
        playlist_id = f"p.TEST{self.counter:04d}"
        self.playlists[playlist_id] = {
            "name": name,
            "description": description,
            "tracks": [],
            "can_edit": True,
        }
        self.writes.append(("create", playlist_id, name))
        return playlist_id

    def playlist_state(self, playlist_id):
        entry = self.playlists.get(playlist_id)
        if entry is None:
            return {
                "exists": False,
                "name": None,
                "description": "",
                "can_edit": False,
                "artwork_url": None,
                "track_ids": [],
                "library_ids": {},
            }
        return {
            "exists": True,
            "name": entry["name"],
            "description": entry["description"],
            "can_edit": entry["can_edit"],
            "artwork_url": None,
            "track_ids": list(entry["tracks"]),
            "library_ids": {t: f"i.{t}" for t in entry["tracks"]},
        }

    def replace_tracks(self, playlist_id, catalog_ids):
        self._maybe_fail("replace")
        self.playlists[playlist_id]["tracks"] = [str(x) for x in catalog_ids]
        self.library |= {str(x) for x in catalog_ids}  # the real API adds them to the library
        self.writes.append(("replace", playlist_id, [str(x) for x in catalog_ids]))

    def update_details(self, playlist_id, name, description):
        self._maybe_fail("details")
        self.playlists[playlist_id].update(name=name, description=description)
        self.writes.append(("details", playlist_id, name))

    def is_favorite(self, catalog_id):
        self._maybe_fail("favorite_read")
        return str(catalog_id) in getattr(self, "starred", set())

    def library_favorite(self, library_id):
        return str(library_id)[2:] in getattr(self, "starred_in_library", set())

    def remove_library_song(self, library_id):
        self._maybe_fail("remove")
        self.library.discard(str(library_id)[2:])
        self.writes.append(("remove", library_id))

    def in_library_ids(self, catalog_ids, storefront):
        return {str(x) for x in catalog_ids if str(x) in self.library}
