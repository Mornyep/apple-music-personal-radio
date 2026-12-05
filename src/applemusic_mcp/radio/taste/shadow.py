"""Shadow scoring: note what chosen methods think of a briefing's candidate pool,
without letting it change anything.

Turned on by ``[taste] shadow = ["artist_beta", …]`` in the configuration (off when
the list is empty, the default). When the briefing is built, each method scores the
pool from the history as it stands, and the ``TOP`` best-scored candidate ids go
into the ``meta`` table under ``tasteshadow:<day>:<brief_id>``, kept for
``KEEP_DAYS``. The pool, the briefing and the DJ never see any of it: the methods
get copies of the candidates, and nothing reads these keys back into a briefing.
Comparing them later with what was aired and heard is what they are for.

Failure is never the briefing's problem: a method that fails is noted by its error
code, and anything else that goes wrong is logged and dropped (``brief`` calls
``record`` inside its own guard as well).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import random

from ..store import set_meta, utcnow
from . import registry
from .evaluate import _code, _scores
from .history import History, Song

PREFIX = "tasteshadow:"
TOP = 20
KEEP_DAYS = 14
logger = logging.getLogger(__name__)


def key(day: dt.date, brief_id: str) -> str:
    return f"{PREFIX}{day.isoformat()}:{brief_id}"


def record(store, methods, day: dt.date, brief_id: str, tracks) -> dict:
    """Score ``tracks`` (the pool's candidates, read only) with ``methods`` and keep
    each method's top ``TOP`` ids. Returns what was kept."""
    candidates = [
        Song(str(t["id"]), t.get("name"), t.get("artist"), t.get("album"))
        for t in tracks
        if t.get("id")
    ]
    candidates = list({s.id: s for s in candidates}.values())
    now = utcnow()
    snapshot = History.load(store).as_of(now)
    kept: dict = {"at": now, "pool": len(candidates), "top": {}, "errors": {}}
    for name in dict.fromkeys(methods):
        try:
            method = registry.get(name)
            rng = random.Random(f"tasteshadow/{day.isoformat()}/{brief_id}/{name}")
            scores = _scores(method, snapshot, candidates, rng)
        except Exception as exc:
            kept["errors"][name] = _code(exc)
            logger.warning("taste shadow: method %s failed (%s)", name, _code(exc))
            continue
        order = sorted(range(len(candidates)), key=lambda i: (-scores[i], i))
        kept["top"][name] = [candidates[i].id for i in order[:TOP]]
    with store.tx() as db:
        set_meta(db, key(day, brief_id), json.dumps(kept))
        db.execute(
            "DELETE FROM meta WHERE key LIKE ? AND key < ?",
            (f"{PREFIX}%", f"{PREFIX}{day - dt.timedelta(days=KEEP_DAYS)}"),
        )
    return kept


def kept(store, day: dt.date, brief_id: str):
    raw = store.get_meta(key(day, brief_id))
    return json.loads(raw) if raw else None
