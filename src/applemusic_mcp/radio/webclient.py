"""Strict read client for the web-player API (amp-api.music.apple.com).

Rules this client enforces, because it carries the account's media-user-token:

* one fixed HTTPS host, ``/v1/`` paths only, no redirects followed
* failures surface as short codes — never a response body, URL, header or the
  text of an underlying exception, so a token cannot leak through an error
* a per-run request budget: the web path is rate limited on a rolling window
  and reports no remaining quota, so every run states up front how much it may use

This class has no public write method. Changing the account is only possible
through the named, individually verified operations of ``writer.AccountWriter``.
"""

from __future__ import annotations

import time
from typing import Optional

import requests

from .. import amp_api, auth

ORIGIN = "https://amp-api.music.apple.com"
TIMEOUT = (5, 30)


class WebError(Exception):
    """A controlled failure code: LOGIN_REQUIRED, SESSION_EXPIRED, THROTTLED,
    BUDGET_EXHAUSTED, UNSAFE_PATH, REQUEST_FAILED, INVALID_RESPONSE, HTTP_<status>."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class WebClient:
    def __init__(self, session=None, budget: int = 40, pause: float = 0.0):
        self.session = session or requests.Session()
        self.budget = budget
        self.pause = pause
        self.requests = 0
        self._headers: Optional[dict] = None

    def _auth_headers(self) -> dict:
        if self._headers is None:
            try:
                developer = auth.resolve_web_token()
                user = auth.get_user_token()
            except Exception:
                raise WebError("LOGIN_REQUIRED") from None
            self._headers = {
                "Authorization": f"Bearer {developer}",
                "Music-User-Token": user,
                "Origin": "https://music.apple.com",
            }
        return self._headers

    def get(self, path: str, params: Optional[dict] = None) -> dict:
        """GET a ``/v1/...`` path (a ``next`` link from a previous page is accepted
        as is) and return the decoded JSON object."""
        return self._request("GET", path, params=params)

    def _request(self, method: str, path: str, params=None, json=None, empty_ok=False) -> dict:
        """The single place a request leaves this process. Not public: reads go
        through ``get``; writes exist only as the named operations of
        ``writer.AccountWriter``."""
        if not isinstance(path, str) or not path.startswith("/v1/") or "://" in path:
            raise WebError("UNSAFE_PATH")
        if self.requests >= self.budget:
            raise WebError("BUDGET_EXHAUSTED")
        headers = self._auth_headers()
        if self.requests and self.pause:
            time.sleep(self.pause)
        self.requests += 1
        try:
            response = self.session.request(
                method,
                ORIGIN + path,
                params=params,
                json=json,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=False,
            )
        except Exception:
            raise WebError("REQUEST_FAILED") from None
        status = response.status_code
        amp_api.note_status(status)  # keep the shared "recently throttled" memory current
        if status in (401, 403):
            raise WebError("SESSION_EXPIRED")
        if status == 429:
            raise WebError("THROTTLED")
        if not 200 <= status < 300:
            raise WebError(f"HTTP_{status}")
        if empty_ok and not getattr(response, "content", b"x"):
            return {}
        try:
            body = response.json()
        except Exception:
            raise WebError("INVALID_RESPONSE") from None
        if not isinstance(body, dict):
            raise WebError("INVALID_RESPONSE")
        return body
