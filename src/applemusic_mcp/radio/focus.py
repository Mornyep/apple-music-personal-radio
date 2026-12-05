""" "Right now": what the listener is into or busy with at the moment.

General taste says who the listener is; this says what their days look like this
week — a collaboration event they are taking part in, a series they are following,
an exam today. While an entry is active the DJ gives it a few songs in every
edition, ahead of general taste. Every entry ends by itself.

"A few" is for all entries together, and an edition with more than the configured
``focus_limit`` of them is sent back (``rules.check_draft``): one series often has
two or three entries at once (one the user named, its soundtrack inferred from the
listening data), and at three or four songs each, from 2026-11-26 the median edition
had six — a fifth of everything aired was one series the listener played far less
of anywhere else.

Entries come from four places and are labelled with their origin:
``user`` (said in chat), ``listening`` (a sudden favourite in the listening data),
``calendar`` and ``scout`` (found on the web). Only ``scout`` entries start as
proposals that need the user's yes.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from typing import Optional

from .feedback import norm
from .store import Store, utcnow

DEFAULT_DAYS = 30
LISTENING_DAYS = 14  # an inferred interest lapses unless the data keeps showing it
MAX_TEXT = 80


def _clean(text, limit: int = MAX_TEXT) -> str:
    """Plain single-line text. Entries end up in the DJ's briefing, so nothing
    from outside may smuggle formatting or a wall of instructions into it."""
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _row(row) -> dict:
    out = dict(row)
    out["keywords"] = json.loads(out.get("keywords") or "[]")
    out.pop("match_key", None)
    return out


def add(
    store: Store, name: str, *, keywords=(), note: str = "", until: Optional[str] = None,
    origin: str = "user", status: str = "active", today: Optional[dt.date] = None,
) -> dict:  # fmt: skip
    """Add an entry, or refresh the one with the same name. A user's statement
    wins over an inferred one; an entry the user ended or dismissed is not revived
    by inference."""
    name = _clean(name)
    if not name or not norm(name):
        return {"status": "error", "code": "NAME_REQUIRED"}
    today = today or dt.date.today()
    if until and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
        return {"status": "error", "code": "INVALID_DATE"}
    days = LISTENING_DAYS if origin == "listening" else DEFAULT_DAYS
    until = until or (today + dt.timedelta(days=days)).isoformat()
    words = [w for w in dict.fromkeys(_clean(k, 40) for k in keywords or []) if w][:12]
    key, now = norm(name), utcnow()
    with store.tx() as db:
        old = db.execute(
            "SELECT * FROM focus WHERE match_key=? ORDER BY id DESC LIMIT 1", (key,)
        ).fetchone()
        if old and origin != "user":
            if old["status"] in ("ended", "dismissed") or old["origin"] == "user":
                return {"status": "kept", "entry": _row(old)}
            if old["status"] in ("active", "proposed"):
                db.execute(
                    "UPDATE focus SET until=?, updated_at=? WHERE id=?", (until, now, old["id"])
                )
                return {"status": "refreshed", "id": old["id"]}
        if old and old["status"] in ("active", "proposed"):
            db.execute(
                "UPDATE focus SET name=?, keywords=?, note=?, origin=?, status=?, until=?, "
                "updated_at=? WHERE id=?",
                (name, json.dumps(words, ensure_ascii=False), _clean(note, 200), origin, status,
                 until, now, old["id"]),
            )  # fmt: skip
            return {"status": "updated", "id": old["id"]}
        new_id = db.execute(
            "INSERT INTO focus(name, match_key, keywords, note, origin, status, starts_on, until, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (name, key, json.dumps(words, ensure_ascii=False), _clean(note, 200), origin, status,
             today.isoformat(), until, now, now),
        ).lastrowid  # fmt: skip
    return {"status": "added", "id": new_id}


def active(store: Store, day: Optional[dt.date] = None) -> list:
    """Entries in effect on ``day``: active and not past their end date."""
    day = (day or dt.date.today()).isoformat()
    with store.read() as db:
        rows = db.execute(
            "SELECT * FROM focus WHERE status='active' AND (until IS NULL OR until >= ?) "
            "ORDER BY CASE origin WHEN 'user' THEN 0 WHEN 'calendar' THEN 1 ELSE 2 END, id DESC",
            (day,),
        ).fetchall()
    return [_row(r) for r in rows]


def terms(entry: dict) -> list:
    """The words that make a song "about" an entry: its name and its keywords,
    normalised the way ``radio_library`` searches (case, width and punctuation
    ignored) — the DJ finds an entry's songs by searching for these. How a song is
    matched against them: ``related``."""
    words = [entry.get("name"), *(entry.get("keywords") or [])]
    return [w for w in dict.fromkeys(norm(word) for word in words) if w]


# Chinese, Japanese and Korean script: a word in it is found anywhere in a field.
_CJK = "\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af"
_HAS_CJK = re.compile(f"[{_CJK}]")
# Words of any other script, split at everything else — CJK characters included.
_WORD = re.compile(f"[^\\W_{_CJK}]+")


def _words(text) -> list:
    return _WORD.findall(unicodedata.normalize("NFKC", str(text or "")).casefold())


def _matcher(word):
    """How one of an entry's words is looked for in a song's fields. A word with CJK
    script in it, as before: anywhere, case, width and punctuation ignored. Any other
    only as whole words — an entry inferred from the listening data takes an artist
    such as "Eve" or "Ado" for its keyword, and "Believe", "Steve", "Shadow" or
    "Paradoxes" are not about it. Written run together ("AveMujica" for "Ave
    Mujica") still counts."""
    if _HAS_CJK.search(unicodedata.normalize("NFKC", str(word or ""))):
        wanted = norm(word)
        return (lambda name, words: wanted in name) if wanted else None
    parts = _words(word)
    if not parts:
        return None
    phrase, joined = f" {' '.join(parts)} ", "".join(parts)
    return lambda name, words: phrase in f" {' '.join(words)} " or joined in words


def related(entries, name=None, artist=None, album=None) -> list:
    """Names of the entries a song is about: one of an entry's ``terms`` is in its
    title, its artist or its album title (``_matcher`` says how)."""
    fields = [(norm(text), _words(text)) for text in (name, artist, album) if norm(text)]
    found = []
    for entry in entries:
        words = [entry.get("name"), *(entry.get("keywords") or [])]
        matchers = [m for m in map(_matcher, words) if m]
        if any(match(text, split) for match in matchers for text, split in fields):
            found.append(entry["name"])
    return found


def listing(store: Store, include_closed: bool = False) -> list:
    with store.read() as db:
        rows = db.execute(
            "SELECT * FROM focus WHERE (? OR status IN ('active','proposed')) ORDER BY id DESC",
            (1 if include_closed else 0,),
        ).fetchall()
    return [_row(r) for r in rows]


def _set_status(store: Store, entry_id, name, new: str, allowed: tuple) -> dict:
    with store.tx() as db:
        marks = ",".join("?" for _ in allowed)
        if entry_id:
            row = db.execute(
                f"SELECT id FROM focus WHERE id=? AND status IN ({marks})", (entry_id, *allowed)
            ).fetchone()
        else:
            row = db.execute(
                f"SELECT id FROM focus WHERE match_key=? AND status IN ({marks}) ORDER BY id DESC",
                (norm(name), *allowed),
            ).fetchone()
        if not row:
            return {"status": "error", "code": "NOT_FOUND"}
        db.execute("UPDATE focus SET status=?, updated_at=? WHERE id=?", (new, utcnow(), row["id"]))
    return {"status": new, "id": row["id"]}


def end(store: Store, entry_id=None, name: str = "") -> dict:
    return _set_status(store, entry_id, name, "ended", ("active",))


def confirm(store: Store, entry_id=None, name: str = "") -> dict:
    return _set_status(store, entry_id, name, "active", ("proposed",))


def dismiss(store: Store, entry_id=None, name: str = "") -> dict:
    return _set_status(store, entry_id, name, "dismissed", ("proposed",))


def infer_from_listening(store: Store, today: Optional[dt.date] = None, limit: int = 2) -> list:
    """Sudden favourites: albums at the top of the latest Replay month that were
    nowhere in the three months before. They become short-lived entries that stay
    only while the data keeps showing them. Returns the names added or refreshed."""
    today = today or dt.date.today()
    with store.read() as db:
        months = [
            r[0]
            for r in db.execute(
                "SELECT summary_id FROM replay_summaries WHERE period='month' "
                "ORDER BY year DESC, month DESC LIMIT 4"
            )
        ]
        if len(months) < 2:
            return []
        latest = db.execute(
            "SELECT name, artist FROM replay_items WHERE summary_id=? AND kind='album' "
            "AND rank <= 3 ORDER BY rank",
            (months[0],),
        ).fetchall()
        marks = ",".join("?" for _ in months[1:])
        earlier = {
            norm(r[0])
            for r in db.execute(
                f"SELECT name FROM replay_items WHERE kind='album' AND summary_id IN ({marks})",
                months[1:],
            )
        }
    found = []
    for album in latest:
        if not album["name"] or norm(album["name"]) in earlier or len(found) >= limit:
            continue
        outcome = add(
            store, album["name"], keywords=[album["artist"]] if album["artist"] else [],
            note="最近一个月突然听得很多（由收听数据推断）", origin="listening", today=today,
        )  # fmt: skip
        if outcome.get("status") in ("added", "refreshed"):
            found.append(album["name"])
    return found
