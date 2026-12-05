"""Carry the radio's state between the Mac and the cloud runner, sealed.

A *bundle* is one file: a SQLite snapshot of the radio database plus ``config.toml``,
zipped, then sealed with AES-256-GCM. The key never sits next to the bundle: on the Mac
it is in the keychain (``radio_cloud_key``), in the cloud it is the repository secret
``RADIO_DB_KEY``. The bundle travels on a data branch of the private repository.

What never leaves the Mac: the remote connector's OAuth tables (``oauth_*``) are emptied
in the snapshot, so the cloud copy holds no way into the connector.

Format: b"RADIO1" | 12-byte nonce | AES-GCM(ciphertext + tag), with the header as
associated data. Packing uses SQLite's backup API, so a live database is read safely.
"""

from __future__ import annotations

import base64
import io
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"RADIO1"
KEY_NAME = "radio_cloud_key"
PRIVATE_TABLES = ("oauth_clients", "oauth_pending", "oauth_codes", "oauth_tokens")


class BundleError(Exception):
    pass


def new_key() -> str:
    return base64.urlsafe_b64encode(AESGCM.generate_key(bit_length=256)).decode()


def _key(text: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(text.strip().encode())
    except Exception:
        raise BundleError("BAD_KEY") from None
    if len(raw) != 32:
        raise BundleError("BAD_KEY")
    return raw


def snapshot(db_path: Path) -> bytes:
    """A consistent copy of the database without the connector's OAuth rows."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "radio.sqlite3"
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
            names = {r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in PRIVATE_TABLES:
                if table in names:
                    dst.execute(f"DELETE FROM {table}")
            dst.commit()
            dst.execute("VACUUM")
        finally:
            src.close()
            dst.close()
        return copy.read_bytes()


def pack(db_path: Path, config_path: Path, key: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("radio.sqlite3", snapshot(db_path))
        if config_path.exists():
            z.write(config_path, "config.toml")
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(_key(key)).encrypt(nonce, buf.getvalue(), MAGIC)


def unpack(blob: bytes, key: str, target: Path) -> list:
    """Open a bundle into *target* (created, 0700). Returns the file names written."""
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 12 + 16:
        raise BundleError("NOT_A_BUNDLE")
    nonce, sealed = blob[len(MAGIC):len(MAGIC) + 12], blob[len(MAGIC) + 12:]
    try:
        plain = AESGCM(_key(key)).decrypt(nonce, sealed, MAGIC)
    except BundleError:
        raise
    except Exception:
        raise BundleError("WRONG_KEY_OR_DAMAGED") from None
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    written = []
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        for name in z.namelist():
            if name not in ("radio.sqlite3", "config.toml"):
                raise BundleError("UNEXPECTED_FILE")
            (target / name).write_bytes(z.read(name))
            written.append(name)
    return written
