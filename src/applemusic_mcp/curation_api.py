"""Strict Apple readback adapter, deliberately separate from permissive UI helpers."""

from urllib.parse import urljoin, urlparse

import requests

from . import auth
from .curation import CurationError, digest


class AppleCurationAPI:
    def __init__(self, rail: str = "official", session=None):
        if rail not in {"official", "web"}:
            raise CurationError("RAIL_MUST_BE_OFFICIAL_OR_WEB")
        self.rail = rail
        try:
            user = auth.get_user_token()
            developer = (
                auth.get_developer_token() if rail == "official" else auth.resolve_web_token()
            )
        except Exception:
            raise CurationError("LOGIN_REQUIRED_FOR_SELECTED_RAIL") from None
        self.account = digest(user)
        self.origin = (
            "https://api.music.apple.com"
            if rail == "official"
            else "https://amp-api.music.apple.com"
        )
        self.headers = {
            "Authorization": f"Bearer {developer}",
            "Music-User-Token": user,
            "Content-Type": "application/json",
            "Origin": "https://music.apple.com",
        }
        self.session = session or requests.Session()

    def _request(self, method, path, **kwargs):
        url = urljoin(self.origin, path)
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != urlparse(self.origin).netloc
            or not parsed.path.startswith("/v1/")
            or parsed.fragment
        ):
            raise CurationError("UNSAFE_API_URL")
        try:
            response = self.session.request(
                method, url, headers=self.headers, timeout=(5, 20), allow_redirects=False, **kwargs
            )
            if not 200 <= response.status_code < 300:
                raise CurationError(f"APPLE_HTTP_{response.status_code}")
            body = response.json()
            if not isinstance(body, dict) or body.get("errors"):
                raise CurationError("INVALID_APPLE_RESPONSE")
            return body
        except CurationError:
            raise
        except Exception:
            raise CurationError("APPLE_REQUEST_FAILED") from None

    def resolve(self, ids):
        storefronts = self._request("GET", "/v1/me/storefront").get("data", [])
        if len(storefronts) != 1:
            raise CurationError("STOREFRONT_UNAVAILABLE")
        sf = storefronts[0].get("id", "")
        if not isinstance(sf, str) or not sf.isalpha() or len(sf) != 2:
            raise CurationError("INVALID_STOREFRONT")
        data = self._request("GET", f"/v1/catalog/{sf}/songs", params={"ids": ",".join(ids)})
        by_id = {t["id"]: t for t in data.get("data", [])}
        result = []
        for song_id in ids:
            item = by_id.get(song_id, {})
            attrs = item.get("attributes", {})
            if item.get("type") != "songs" or not attrs.get("playParams"):
                raise CurationError("SONG_UNAVAILABLE_IN_ACCOUNT_STOREFRONT")
            result.append(
                {
                    "id": song_id,
                    "name": attrs.get("name"),
                    "artist": attrs.get("artistName"),
                    "album": attrs.get("albumName"),
                    "duration_ms": attrs.get("durationInMillis"),
                    "content_rating": attrs.get("contentRating", "unknown"),
                    "storefront": sf,
                }
            )
        return result

    def create(self, payload):
        # One request containing the ordered tracks; never retry a POST.
        body = self._request(
            "POST",
            "/v1/me/library/playlists",
            json={
                "attributes": {
                    "name": payload["name"],
                    "description": payload["description"],
                    "isPublic": False,
                },
                "relationships": {
                    "tracks": {"data": [{"id": x, "type": "songs"} for x in payload["song_ids"]]}
                },
            },
        )
        return body["data"][0]["id"]

    def read(self, playlist_id):
        path = f"/v1/me/library/playlists/{playlist_id}"
        body = self._request("GET", path)
        item = body["data"][0]
        if item.get("id") != playlist_id:
            raise CurationError("PLAYLIST_ID_MISMATCH")
        attrs = item["attributes"]
        description = attrs.get("description", {})
        if isinstance(description, dict):
            description = description.get("standard")
        ids, seen = [], set()
        next_path = path + "/tracks?limit=100"
        for _ in range(10):
            if next_path in seen:
                raise CurationError("PAGINATION_LOOP")
            seen.add(next_path)
            page = self._request("GET", next_path)
            if not isinstance(page.get("data"), list):
                raise CurationError("INCOMPLETE_TRACK_RESPONSE")
            for track in page["data"]:
                params = track.get("attributes", {}).get("playParams", {})
                catalog_id = params.get("catalogId")
                if not catalog_id and track.get("type") == "songs":
                    catalog_id = track.get("id")
                if not catalog_id:
                    raise CurationError("CATALOG_ID_UNAVAILABLE")
                ids.append(str(catalog_id))
            next_path = page.get("next")
            if not next_path:
                return {
                    "name": attrs.get("name"),
                    "description": description,
                    "song_ids": ids,
                    "complete": True,
                    "is_public": attrs.get("isPublic"),
                }
        raise CurationError("READBACK_PAGE_LIMIT")
