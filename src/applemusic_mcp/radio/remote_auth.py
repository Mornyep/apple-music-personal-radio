"""Who may use the remote entry: OAuth with a pairing code typed in by the owner.

The MCP SDK provides the OAuth endpoints (metadata, dynamic client registration,
/authorize, /token with PKCE, /revoke). This module is the part behind them:

* a client may only register redirect addresses that belong to Claude, and what
  an unauthenticated caller can make this server store is small and bounded
* /authorize does not grant anything by itself — it leads to a page that asks
  for a pairing code. The code is made on this Mac (``apple-music-radio remote
  pair``) FOR ONE waiting request, named by a short request number that the page
  and the command both show. It is valid for ten minutes, works once, and is
  void after five wrong tries; tries made on any other request are not counted,
  so a stranger cannot use up the owner's code.
* authorization codes and tokens are random 256-bit values, stored only as
  SHA-256 hashes
* access tokens live an hour; a refresh token is replaced on every use and its
  replacement is valid for thirty days — so access lasts as long as it is used
  and ends after thirty idle days. A refresh token has one living successor at
  most: repeating an exchange within a minute (a retry) gives the same answer
  again; a replaced or superseded refresh token that turns up later ends the
  whole pairing.

Nothing in here is ever logged, and no secret is put in an exception message.

The SDK's ``RegistrationError``, ``AuthorizeError`` and ``TokenError`` are frozen
dataclasses, so they cannot travel through a ``with store.tx()`` block (leaving
the block tries to set their traceback and fails). They are raised only after
the block ends.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import unicodedata
from typing import Optional
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .store import Store, set_meta

SCOPE = "radio"
CLAUDE_CALLBACKS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)
PAIR_CODE_TTL = 10 * 60
PAIR_MAX_WRONG = 5
PENDING_TTL = 10 * 60
CODE_TTL = 5 * 60
ACCESS_TTL = 60 * 60
REFRESH_IDLE_TTL = 30 * 24 * 3600
REFRESH_REUSE_GRACE = 60
MAX_CLIENTS = 50
MAX_PENDING = 200
MAX_CLIENT_INFO_BYTES = 4096  # what one registration may store
MAX_PARAMS_BYTES = 2048  # what one /authorize may store


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def redirect_allowed(uri: str, allow_loopback: bool = False) -> bool:
    """Only Claude's own callback addresses; a loopback callback (Claude Code on
    this machine) only when that is switched on for local testing."""
    if uri in CLAUDE_CALLBACKS:
        return True
    if not allow_loopback:
        return False
    parsed = urlparse(uri)
    return (
        parsed.scheme == "http"
        and parsed.hostname in ("localhost", "127.0.0.1")
        and not parsed.username
        and not parsed.fragment
    )


# --- the pairing code ---------------------------------------------------------------------


def request_number(txn_hash: str) -> str:
    """The short number a waiting request is known by — shown on the pairing page
    and by ``remote pair`` so the owner can see they are the same request."""
    return str(txn_hash)[:4].upper()


def waiting_requests(store: Store, now: Optional[float] = None) -> list:
    """Requests that are waiting for a pairing code, newest first."""
    now = int(time.time() if now is None else now)
    with store.read() as db:
        rows = db.execute(
            "SELECT txn_hash, expires_at FROM oauth_pending WHERE expires_at > ? "
            "ORDER BY expires_at DESC",
            (now,),
        ).fetchall()
    return [
        {
            "number": request_number(r["txn_hash"]),
            "txn_hash": r["txn_hash"],
            "started_at": r["expires_at"] - PENDING_TTL,
        }
        for r in rows
    ]


def new_pairing_code(store: Store, txn_hash: str, now: Optional[float] = None) -> str:
    """Make a pairing code for ONE waiting request (replacing any earlier code)
    and return it — the only time it exists in the clear. Eight digits, shown as
    1234-5678."""
    now = time.time() if now is None else now
    digits = f"{secrets.randbelow(10**8):08d}"
    record = {
        "hash": _hash(digits),
        "txn_hash": str(txn_hash),
        "expires_at": int(now) + PAIR_CODE_TTL,
        "wrong": 0,
    }
    with store.tx() as db:
        set_meta(db, "remote_pairing", json.dumps(record))
    return f"{digits[:4]}-{digits[4:]}"


def pairing_state(store: Store, txn: str = "", now: Optional[float] = None) -> str:
    """``none``, ``ready``, ``expired``, ``locked``, or ``other_request`` when a
    code exists but was made for a different request — never the code itself."""
    now = time.time() if now is None else now
    raw = store.get_meta("remote_pairing")
    if not raw:
        return "none"
    record = json.loads(raw)
    if txn and record.get("txn_hash") != _hash(txn):
        return "other_request"
    if record["wrong"] >= PAIR_MAX_WRONG:
        return "locked"
    return "ready" if record["expires_at"] > now else "expired"


def check_pairing_code(store: Store, txn: str, typed: str, now: Optional[float] = None) -> bool:
    """True exactly once, for the right code typed into the request it was made
    for. A wrong try on that request is counted; a try on any other request is
    refused without being counted."""
    now = time.time() if now is None else now
    folded = unicodedata.normalize("NFKC", str(typed or ""))  # full-width digits are digits
    digits = "".join(ch for ch in folded if ch in "0123456789")
    with store.tx() as db:
        row = db.execute("SELECT value FROM meta WHERE key='remote_pairing'").fetchone()
        if not row:
            return False
        record = json.loads(row["value"])
        if not txn or not hmac.compare_digest(str(record.get("txn_hash")), _hash(str(txn))):
            return False
        if record["wrong"] >= PAIR_MAX_WRONG or record["expires_at"] <= now:
            return False
        if len(digits) == 8 and hmac.compare_digest(_hash(digits), record["hash"]):
            db.execute("DELETE FROM meta WHERE key='remote_pairing'")
            return True
        record["wrong"] += 1
        set_meta(db, "remote_pairing", json.dumps(record))
        return False


# --- the provider the SDK calls -----------------------------------------------------------


class PairingProvider:
    """``OAuthAuthorizationServerProvider`` for one owner and a pairing code."""

    def __init__(self, store: Store, pair_url: str, allow_loopback: bool = False, clock=time.time):
        self.store, self.pair_url = store, pair_url
        self.allow_loopback, self.clock = allow_loopback, clock
        # refresh answers of the last minute, by the hash of the token they replaced:
        # a retry of the same exchange gets the same answer instead of a second branch
        self._recent: dict = {}

    def _now(self) -> int:
        return int(self.clock())

    # clients

    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        with self.store.read() as db:
            row = db.execute(
                "SELECT info FROM oauth_clients WHERE client_id=?", (str(client_id),)
            ).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["info"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if len(client_info.model_dump_json()) > MAX_CLIENT_INFO_BYTES:
            raise RegistrationError("invalid_client_metadata", "client metadata is too large")
        uris = [str(u) for u in client_info.redirect_uris or []]
        if not uris or not all(redirect_allowed(u, self.allow_loopback) for u in uris):
            raise RegistrationError(
                "invalid_redirect_uri", "redirect_uris must be Claude's callback"
            )
        now = self._now()
        with self.store.tx() as db:
            # forget clients that never paired, oldest first, before refusing a new one
            db.execute(
                "DELETE FROM oauth_clients WHERE created_at < ? AND client_id NOT IN "
                "(SELECT client_id FROM oauth_tokens WHERE revoked_at IS NULL AND expires_at > ?)",
                (now - 24 * 3600, now),
            )
            full = db.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] >= MAX_CLIENTS
            if not full:
                db.execute(
                    "INSERT INTO oauth_clients(client_id, info, created_at) VALUES(?,?,?)",
                    (client_info.client_id, client_info.model_dump_json(), now),
                )
        if full:
            raise RegistrationError("invalid_client_metadata", "too many registered clients")

    # /authorize → the pairing page

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        stored = params.model_dump_json()
        if len(stored) > MAX_PARAMS_BYTES or not 43 <= len(params.code_challenge) <= 128:
            raise AuthorizeError("invalid_request", "authorization request is too large")
        txn, now = _new_secret(), self._now()
        with self.store.tx() as db:
            db.execute("DELETE FROM oauth_pending WHERE expires_at <= ?", (now,))
            if db.execute("SELECT COUNT(*) FROM oauth_pending").fetchone()[0] >= MAX_PENDING:
                db.execute(
                    "DELETE FROM oauth_pending WHERE txn_hash IN (SELECT txn_hash FROM "
                    "oauth_pending ORDER BY expires_at LIMIT 50)"
                )
            db.execute(
                "INSERT INTO oauth_pending(txn_hash, client_id, params, expires_at) "
                "VALUES(?,?,?,?)",
                (_hash(txn), client.client_id, stored, now + PENDING_TTL),
            )
        return f"{self.pair_url}?txn={txn}"

    def pending(self, txn: str) -> Optional[dict]:
        """The waiting request behind a pairing page, or None."""
        txn_hash = _hash(str(txn or ""))
        with self.store.read() as db:
            row = db.execute(
                "SELECT client_id, expires_at FROM oauth_pending "
                "WHERE txn_hash=? AND expires_at > ?",
                (txn_hash, self._now()),
            ).fetchone()
        if not row:
            return None
        return {
            "client_id": row["client_id"],
            "number": request_number(txn_hash),
            "started_at": row["expires_at"] - PENDING_TTL,
        }

    def approve(self, txn: str) -> Optional[tuple]:
        """Turn a waiting request into an authorization code. Returns
        ``(redirect_uri, code, state)`` or None; a request can be approved once."""
        now = self._now()
        with self.store.tx() as db:
            row = db.execute(
                "SELECT client_id, params FROM oauth_pending WHERE txn_hash=? AND expires_at > ?",
                (_hash(str(txn or "")), now),
            ).fetchone()
            if not row:
                return None
            db.execute("DELETE FROM oauth_pending WHERE txn_hash=?", (_hash(str(txn)),))
            params = json.loads(row["params"])
            code = _new_secret()
            data = {
                "scopes": params.get("scopes") or [SCOPE],
                "code_challenge": params["code_challenge"],
                "redirect_uri": params["redirect_uri"],
                "redirect_uri_provided_explicitly": params["redirect_uri_provided_explicitly"],
                "resource": params.get("resource"),
            }
            db.execute(
                "INSERT INTO oauth_codes(code_hash, client_id, data, expires_at) VALUES(?,?,?,?)",
                (_hash(code), row["client_id"], json.dumps(data), now + CODE_TTL),
            )
        return params["redirect_uri"], code, params.get("state")

    def reject(self, txn: str) -> None:
        with self.store.tx() as db:
            db.execute("DELETE FROM oauth_pending WHERE txn_hash=?", (_hash(str(txn or "")),))

    # codes → tokens

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> Optional[AuthorizationCode]:
        with self.store.read() as db:
            row = db.execute(
                "SELECT client_id, data, expires_at FROM oauth_codes WHERE code_hash=?",
                (_hash(str(authorization_code)),),
            ).fetchone()
        if not row or row["client_id"] != client.client_id:
            return None
        data = json.loads(row["data"])
        return AuthorizationCode(
            code=authorization_code,
            client_id=row["client_id"],
            expires_at=float(row["expires_at"]),
            **data,
        )

    def _issue(
        self, db, client_id: str, scopes: list, resource, family: str, now: int, parent=None
    ) -> OAuthToken:
        access, refresh = _new_secret(), _new_secret()
        for kind, token, ttl in (
            ("access", access, ACCESS_TTL),
            ("refresh", refresh, REFRESH_IDLE_TTL),
        ):
            db.execute(
                "INSERT INTO oauth_tokens(token_hash, kind, family, client_id, scopes, resource, "
                "created_at, expires_at, parent_hash) VALUES(?,?,?,?,?,?,?,?,?)",
                (_hash(token), kind, family, client_id, " ".join(scopes), resource, now,
                 now + ttl, parent),
            )  # fmt: skip
        db.execute("UPDATE oauth_clients SET last_used_at=? WHERE client_id=?", (now, client_id))
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        now, tokens = self._now(), None
        with self.store.tx() as db:
            used = db.execute(
                "DELETE FROM oauth_codes WHERE code_hash=? AND client_id=? AND expires_at > ?",
                (_hash(authorization_code.code), client.client_id, now),
            ).rowcount
            if used == 1:
                tokens = self._issue(
                    db, client.client_id, authorization_code.scopes, authorization_code.resource,
                    secrets.token_hex(16), now,
                )  # fmt: skip
        if tokens is None:  # already exchanged, expired, or someone else's
            raise TokenError("invalid_grant", "authorization code is not valid")
        return tokens

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> Optional[RefreshToken]:
        now = self._now()
        with self.store.tx() as db:
            row = db.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='refresh'",
                (_hash(str(refresh_token)),),
            ).fetchone()
            if not row or row["client_id"] != client.client_id:
                return None
            replaced_long_ago = row["rotated_at"] and now - row["rotated_at"] > REFRESH_REUSE_GRACE
            if row["superseded_at"] or replaced_long_ago:
                # a refresh token that was replaced came back: someone holds a copy
                db.execute(
                    "UPDATE oauth_tokens SET revoked_at=? WHERE family=? AND revoked_at IS NULL",
                    (now, row["family"]),
                )
                return None
            if row["revoked_at"]:
                return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list
    ) -> OAuthToken:
        now, tokens = self._now(), None
        parent = _hash(refresh_token.token)
        self._recent = {k: v for k, v in self._recent.items() if v[0] > now}
        with self.store.tx() as db:
            row = db.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='refresh' "
                "AND client_id=? AND revoked_at IS NULL AND expires_at > ?",
                (parent, client.client_id, now),
            ).fetchone()
            stale = row and row["rotated_at"] and now - row["rotated_at"] > REFRESH_REUSE_GRACE
            if row and not stale:
                remembered = self._recent.get(parent)
                if row["rotated_at"] and remembered:
                    tokens = remembered[1]  # the same exchange again: the same answer
                else:
                    if row["rotated_at"]:
                        # exchanged before, but the answer is no longer known here (a
                        # restart): the earlier successor gives way to a new one
                        db.execute(
                            "UPDATE oauth_tokens SET revoked_at=?, superseded_at=? "
                            "WHERE parent_hash=? AND revoked_at IS NULL",
                            (now, now, parent),
                        )
                    else:
                        db.execute(
                            "UPDATE oauth_tokens SET rotated_at=? WHERE token_hash=?", (now, parent)
                        )
                    # the access tokens of this pairing end with the refresh that replaces them
                    db.execute(
                        "UPDATE oauth_tokens SET revoked_at=? WHERE family=? AND kind='access' "
                        "AND revoked_at IS NULL AND created_at < ?",
                        (now, row["family"], now - REFRESH_REUSE_GRACE),
                    )
                    tokens = self._issue(
                        db, client.client_id, scopes or row["scopes"].split(), row["resource"],
                        row["family"], now, parent,
                    )  # fmt: skip
                    self._recent[parent] = (now + REFRESH_REUSE_GRACE, tokens)
        if tokens is None:
            raise TokenError("invalid_grant", "refresh token is not valid")
        return tokens

    # using and ending tokens

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        with self.store.read() as db:
            row = db.execute(
                "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='access' "
                "AND revoked_at IS NULL AND expires_at > ?",
                (_hash(str(token)), self._now()),
            ).fetchone()
        if not row:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            resource=row["resource"],
        )

    async def revoke_token(self, token) -> None:
        with self.store.tx() as db:
            row = db.execute(
                "SELECT family FROM oauth_tokens WHERE token_hash=?", (_hash(token.token),)
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE oauth_tokens SET revoked_at=? WHERE family=? AND revoked_at IS NULL",
                    (self._now(), row["family"]),
                )


# --- for the owner, on this Mac -----------------------------------------------------------


def revoke_everything(store: Store, now: Optional[float] = None) -> dict:
    """End every pairing and forget every client and waiting request."""
    now = int(time.time() if now is None else now)
    with store.tx() as db:
        ended = db.execute(
            "SELECT COUNT(DISTINCT family) FROM oauth_tokens WHERE revoked_at IS NULL "
            "AND expires_at > ?",
            (now,),
        ).fetchone()[0]
        for table in ("oauth_tokens", "oauth_codes", "oauth_pending", "oauth_clients"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM meta WHERE key='remote_pairing'")
    return {"pairings_ended": ended}


def overview(store: Store, now: Optional[float] = None) -> dict:
    now = int(time.time() if now is None else now)
    with store.tx() as db:  # also the place where old rows are swept
        db.execute(
            "DELETE FROM oauth_tokens WHERE expires_at < ? "
            "OR (revoked_at IS NOT NULL AND revoked_at < ?)",
            (now - 24 * 3600, now - 24 * 3600),
        )
        db.execute("DELETE FROM oauth_codes WHERE expires_at <= ?", (now,))
        db.execute("DELETE FROM oauth_pending WHERE expires_at <= ?", (now,))
        rows = db.execute(
            "SELECT t.family, c.info, MIN(t.created_at) AS since, "
            "MAX(t.created_at) AS last_refresh, "
            "MAX(CASE WHEN t.kind='refresh' THEN t.expires_at END) AS until "
            "FROM oauth_tokens t LEFT JOIN oauth_clients c USING(client_id) "
            "WHERE t.revoked_at IS NULL AND t.expires_at > ? GROUP BY t.family",
            (now,),
        ).fetchall()
        clients = db.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0]
    pairings = []
    for row in rows:
        name = (json.loads(row["info"]).get("client_name") if row["info"] else None) or "unknown"
        pairings.append(
            {"client": str(name)[:60], "since": row["since"], "last_refresh": row["last_refresh"],
             "valid_until_if_unused": row["until"]}
        )  # fmt: skip
    return {
        "pairing_code": pairing_state(store, now=now),
        "waiting_requests": len(waiting_requests(store, now)),
        "pairings": pairings,
        "clients": clients,
    }
