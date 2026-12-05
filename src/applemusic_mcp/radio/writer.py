"""The only code that changes the Apple Music account.

One method per operation, and an operation is added only after it was run
against the live account and its effect was read back:

* favorite / unfavorite — ``/v1/me/favorites``. Verified 2026-11-10: the star in
  Music.app follows within about 15 seconds and the library size is unchanged
  for a song that is already in the library. (A catalog-id *rating* write returns
  success but never shows in the app, so it is not used.)

* create_playlist — ``POST /v1/me/library/playlists`` (201; private, editable).
* replace_tracks — ``PUT …/playlists/{id}/tracks``: the whole list in one request,
  in the given order (204). Songs that were not in the library are ADDED to the
  library by this call and stay there when later removed from the playlist.
* update_details — ``PATCH …/playlists/{id}`` for name and description (204).
  Artwork cannot be set through this API (a PATCH with artwork is accepted and
  ignored); it is set on the Mac instead.
* playlist_state — the read-back for all of the above. A deleted playlist still
  answers 200 with a nameless tombstone, so "exists" means "has a name".

Nothing here is generic: there is no way to send an arbitrary write, and a
playlist id is never taken from a model: callers pass ids from the local registry.
"""

from __future__ import annotations

import re

from .webclient import WebClient, WebError


def _song_id(catalog_id) -> str:
    text = str(catalog_id or "")
    if not re.fullmatch(r"\d{1,20}", text):
        raise WebError("INVALID_SONG_ID")
    return text


def _playlist_id(playlist_id) -> str:
    text = str(playlist_id or "")
    if not re.fullmatch(r"p\.[A-Za-z0-9]{6,40}", text):
        raise WebError("INVALID_PLAYLIST_ID")
    return text


def _song_ids(catalog_ids) -> list:
    ids = [_song_id(x) for x in catalog_ids or []]
    if not ids or len(ids) > 100 or len(set(ids)) != len(ids):
        raise WebError("INVALID_TRACK_LIST")
    return ids


class AccountWriter(WebClient):
    def create_playlist(self, name: str, description: str = "") -> str:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise WebError("INVALID_PLAYLIST_NAME")
        body = self._request(
            "POST",
            "/v1/me/library/playlists",
            json={
                "attributes": {
                    "name": name.strip(),
                    "description": str(description)[:1000],
                    "isPublic": False,
                }
            },
        )
        data = body.get("data") or []
        return _playlist_id(data[0].get("id") if data and isinstance(data[0], dict) else "")

    def replace_tracks(self, playlist_id, catalog_ids) -> None:
        self._request(
            "PUT",
            f"/v1/me/library/playlists/{_playlist_id(playlist_id)}/tracks",
            json={"data": [{"id": x, "type": "songs"} for x in _song_ids(catalog_ids)]},
            empty_ok=True,
        )

    def update_details(self, playlist_id, name: str, description: str) -> None:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise WebError("INVALID_PLAYLIST_NAME")
        self._request(
            "PATCH",
            f"/v1/me/library/playlists/{_playlist_id(playlist_id)}",
            json={"attributes": {"name": name.strip(), "description": str(description)[:1000]}},
            empty_ok=True,
        )

    def playlist_state(self, playlist_id) -> dict:
        pid = _playlist_id(playlist_id)
        data = self.get(f"/v1/me/library/playlists/{pid}").get("data") or []
        attrs = (data[0].get("attributes") or {}) if data and isinstance(data[0], dict) else {}
        description = attrs.get("description")
        if isinstance(description, dict):
            description = description.get("standard")
        state = {
            "exists": bool(attrs.get("name")),
            "name": attrs.get("name"),
            "description": description or "",
            "can_edit": attrs.get("canEdit") is True,
            "artwork_url": (attrs.get("artwork") or {}).get("url"),
            "track_ids": [],
            "library_ids": {},
        }
        offset = 0
        while state["exists"]:
            try:
                page = self.get(
                    f"/v1/me/library/playlists/{pid}/tracks", {"limit": 100, "offset": offset}
                )
            except WebError as exc:
                if exc.code == "HTTP_404":  # an empty playlist has no tracks relationship
                    break
                raise
            tracks = [t for t in page.get("data") or [] if isinstance(t, dict)]
            for track in tracks:
                play = (track.get("attributes") or {}).get("playParams") or {}
                catalog = play.get("catalogId") or (
                    track.get("id") if track.get("type") == "songs" else None
                )
                state["track_ids"].append(str(catalog) if catalog else None)
                if catalog and track.get("id"):
                    state["library_ids"][str(catalog)] = track["id"]
            offset += len(tracks)
            if not tracks or not page.get("next"):
                break
        return state

    def remove_library_song(self, library_id) -> None:
        """Remove ONE song from the library by its library id (``i.…``). Verified
        2026-11-10: 204, the entry is gone, the library count drops by one, and
        other copies of the same song (e.g. a purchase) are untouched. Callers must
        pass only ids from the radio's own ledger of songs it brought in."""
        text = str(library_id or "")
        if not re.fullmatch(r"i\.[A-Za-z0-9]{6,40}", text):
            raise WebError("INVALID_LIBRARY_ID")
        self._request("DELETE", f"/v1/me/library/songs/{text}", empty_ok=True)

    def in_library_ids(self, catalog_ids, storefront: str) -> set:
        """Which of these catalog songs are already in the library (asked live,
        because the local copy of the library can be days old)."""
        if not re.fullmatch(r"[a-z]{2}", storefront or ""):
            raise WebError("STOREFRONT_UNAVAILABLE")
        ids = [_song_id(x) for x in dict.fromkeys(catalog_ids or [])]
        present = set()
        for start in range(0, len(ids), 100):
            body = self.get(
                f"/v1/catalog/{storefront}/songs",
                {"ids": ",".join(ids[start : start + 100]), "relate": "library"},
            )
            for song in body.get("data") or []:
                related = ((song.get("relationships") or {}).get("library") or {}).get("data")
                if related:
                    present.add(str(song.get("id")))
        return present

    def favorite(self, catalog_id) -> None:
        self._request(
            "POST", "/v1/me/favorites", params={"ids[songs]": _song_id(catalog_id)}, empty_ok=True
        )

    def unfavorite(self, catalog_id) -> None:
        self._request(
            "DELETE", "/v1/me/favorites", params={"ids[songs]": _song_id(catalog_id)}, empty_ok=True
        )

    def is_favorite(self, catalog_id) -> bool:
        """Read back the state a favorite write should have produced."""
        try:
            body = self.get(f"/v1/me/ratings/songs/{_song_id(catalog_id)}")
        except WebError as exc:
            if exc.code == "HTTP_404":
                return False
            raise
        data = body.get("data") or []
        return bool(data) and (data[0].get("attributes") or {}).get("value") == 1

    def library_favorite(self, library_id) -> bool:
        """The star as set on the library copy of a song. Verified 2026-11-10: a
        song starred in the app reads 1 here and on the catalog rating alike, an
        unstarred one is a 404 on both."""
        text = str(library_id or "")
        if not re.fullmatch(r"i\.[A-Za-z0-9]{6,40}", text):
            raise WebError("INVALID_LIBRARY_ID")
        try:
            body = self.get(f"/v1/me/ratings/library-songs/{text}")
        except WebError as exc:
            if exc.code == "HTTP_404":
                return False
            raise
        data = body.get("data") or []
        return bool(data) and (data[0].get("attributes") or {}).get("value") == 1

    def in_library(self, catalog_id, storefront: str) -> bool:
        if not re.fullmatch(r"[a-z]{2}", storefront or ""):
            raise WebError("STOREFRONT_UNAVAILABLE")
        body = self.get(
            f"/v1/catalog/{storefront}/songs/{_song_id(catalog_id)}", {"relate": "library"}
        )
        data = body.get("data") or []
        related = ((data[0].get("relationships") or {}).get("library") or {}) if data else {}
        return bool(related.get("data"))
