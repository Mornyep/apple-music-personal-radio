"""Durable, create-only curation. No retries of side-effecting requests.

The approval token binds a preview; it is not proof of human consent. The MCP
client must obtain that consent. SQLite arbitrates concurrent/replayed calls.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Protocol


class CurationError(Exception):
    """Only controlled, credential-free codes cross the tool boundary."""


class Backend(Protocol):
    rail: str
    account: str

    def resolve(self, ids: list[str]) -> list[dict]: ...
    def create(self, payload: dict) -> str: ...
    def read(self, playlist_id: str) -> dict: ...


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Curation:
    def __init__(self, path: Path, backend: Backend, *, writes: bool = False):
        self.backend = backend
        self.writes = writes
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink():
            raise CurationError("UNSAFE_DATABASE_PATH")
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.path = path
        with self.connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS plans (
                id TEXT PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL,
                payload TEXT NOT NULL, token_hash TEXT NOT NULL,
                account TEXT NOT NULL, rail TEXT NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL,
                status TEXT NOT NULL, playlist_id TEXT, result TEXT
            )"""
            )

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _row(self, plan_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            raise CurationError("PLAN_NOT_FOUND")
        if row["account"] != self.backend.account:
            raise CurationError("ACCOUNT_CHANGED_REAUTHORIZE_OR_REPLAN")
        if row["rail"] != self.backend.rail:
            raise CurationError("CONNECTION_CHANGED")
        return dict(row)

    def status(self, plan_id: str) -> dict:
        row = self._row(plan_id)
        state = row["status"]
        if state == "pending" and row["expires"] <= time.time():
            state = "expired"
        return {
            "plan_id": row["id"],
            "status": state,
            "playlist_id": row["playlist_id"],
            "via": row["rail"],
            "preview": json.loads(row["payload"]),
            "expires_at": row["expires"],
            "result": json.loads(row["result"]) if row["result"] else None,
            "recovery": (
                "Never repeat creation after applying/unknown. Recheck a known playlist ID."
            ),
        }

    def plan(self, name: str, description: str, ids: list[str], key: str) -> dict:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
            raise CurationError("NAME_MUST_BE_1_TO_120_CHARACTERS")
        if not isinstance(description, str) or len(description) > 2000:
            raise CurationError("DESCRIPTION_TOO_LONG")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 50:
            raise CurationError("EXPECT_1_TO_50_CATALOG_IDS")
        if any(not isinstance(x, str) or not re.fullmatch(r"[0-9]{1,20}", x) for x in ids):
            raise CurationError("EXACT_CATALOG_IDS_REQUIRED")
        if len(ids) != len(set(ids)):
            raise CurationError("DUPLICATE_TRACKS")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{8,100}", key):
            raise CurationError("INVALID_IDEMPOTENCY_KEY")
        request = {
            "name": name.strip(),
            "description": description,
            "song_ids": ids,
            "is_public": False,
        }
        key_hash = digest(self.backend.account + ":" + key)
        with self.connect() as db:
            old = db.execute("SELECT * FROM plans WHERE key_hash=?", (key_hash,)).fetchone()
        if old:
            old_request = json.loads(old["payload"])["request"]
            if old_request != request:
                raise CurationError("IDEMPOTENCY_KEY_CONFLICT")
            # Never reissue approval secrets, renew expiry, or re-run an applied plan.
            return self.status(old["id"])
        tracks = self.backend.resolve(ids)
        if [track.get("id") for track in tracks] != ids:
            raise CurationError("CATALOG_RESOLUTION_INCOMPLETE")
        payload = json.dumps({"request": request, "tracks": tracks}, ensure_ascii=False)
        token, plan_id, now = secrets.token_urlsafe(32), uuid.uuid4().hex, time.time()
        try:
            with self.connect() as db:
                db.execute(
                    "INSERT INTO plans VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        plan_id,
                        key_hash,
                        payload,
                        digest(token),
                        self.backend.account,
                        self.backend.rail,
                        now,
                        now + 600,
                        "pending",
                        None,
                        None,
                    ),
                )
        except sqlite3.IntegrityError:
            raise CurationError("CONCURRENT_PLAN_RETRY_SAME_KEY") from None
        return {
            **self.status(plan_id),
            "approval_token": token,
            "instruction": "Show this exact preview and obtain user approval before apply.",
        }

    def cancel(self, plan_id: str) -> dict:
        self._row(plan_id)
        with self.connect() as db:
            db.execute(
                "UPDATE plans SET status='cancelled' WHERE id=? AND status='pending'", (plan_id,)
            )
        return self.status(plan_id)

    def apply(self, plan_id: str, approval_token: str, approved: bool) -> dict:
        if not self.writes:
            raise CurationError("WRITES_DISABLED")
        if approved is not True:
            raise CurationError("USER_APPROVAL_REQUIRED")
        row = self._row(plan_id)
        if not hmac.compare_digest(row["token_hash"], digest(approval_token)):
            raise CurationError("INVALID_APPROVAL_TOKEN")
        # Claim BEFORE external IO. A crash leaves applying; replay cannot create again.
        with self.connect() as db:
            claimed = db.execute(
                "UPDATE plans SET status='applying' WHERE id=? AND status='pending' AND expires>?",
                (plan_id, time.time()),
            ).rowcount
        if not claimed:
            return self.status(plan_id)
        try:
            playlist_id = self.backend.create(json.loads(row["payload"])["request"])
            if not re.fullmatch(r"p\.[A-Za-z0-9-]+", playlist_id):
                raise CurationError("MISSING_PLAYLIST_ID")
            self._finish(plan_id, "verifying", playlist_id=playlist_id)
        except Exception:
            # Even a timeout or malformed response may follow a successful remote write.
            self._finish(plan_id, "unknown", result={"code": "CREATE_OUTCOME_UNKNOWN"})
            return self.status(plan_id)
        return self.recheck(plan_id)

    def _finish(self, plan_id: str, status: str, *, playlist_id=None, result=None):
        with self.connect() as db:
            db.execute(
                "UPDATE plans SET status=?, playlist_id=COALESCE(?,playlist_id), "
                "result=? WHERE id=?",
                (status, playlist_id, json.dumps(result), plan_id),
            )

    def recheck(self, plan_id: str) -> dict:
        row = self._row(plan_id)
        if not row["playlist_id"]:
            return self.status(plan_id)
        request = json.loads(row["payload"])["request"]
        try:
            actual = self.backend.read(row["playlist_id"])
            checks = {
                "name": actual.get("name") == request["name"],
                "description": actual.get("description") == request["description"],
                "ordered_song_ids": actual.get("song_ids") == request["song_ids"],
                "complete_read": actual.get("complete") is True,
                "private": actual.get("is_public") is False,
            }
            state = "succeeded" if all(checks.values()) else "partial_success"
            result = {"checks": checks, "actual_count": len(actual.get("song_ids", []))}
        except Exception:
            state, result = "unknown", {"code": "READBACK_UNAVAILABLE"}
        self._finish(plan_id, state, result=result)
        return self.status(plan_id)
