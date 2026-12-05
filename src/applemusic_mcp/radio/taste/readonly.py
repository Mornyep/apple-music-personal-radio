"""A ``Store`` that can only read: opening it creates, migrates and changes nothing.

``Store()`` itself creates the file, sets its mode, switches it to WAL and runs the
migrations. An evaluation must leave the database it reads exactly as it was, so it
goes through this instead; every module that takes a ``Store`` and only reads
(``report.results``, ``editions.get``, ``History.load``) works with it unchanged.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..store import Store


class DatabaseNotFound(FileNotFoundError):
    pass


class ReadOnlyStore(Store):
    def __init__(self, path):  # noqa: D107 — on purpose no super().__init__: it writes
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise DatabaseNotFound("DATABASE_NOT_FOUND")

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    def _migrate(self) -> None:  # never
        raise RuntimeError("READ_ONLY")
