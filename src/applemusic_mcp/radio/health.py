"""Health: what is working, what is not, and one notification when the user must act.

The web token is an unofficial path and can stop working at any time. When it
does, the Mac layer keeps collecting; this module makes the failure visible
instead of letting the playlists quietly go stale.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Callable, Optional

from .. import auth
from . import websync
from .store import Store, set_meta, utcnow

NOTIFY_AGAIN_AFTER = 24 * 3600
TITLE = "Apple Music 电台"


def _osascript(script: str) -> None:
    subprocess.run(["osascript", "-e", script], capture_output=True, timeout=15)


def notify(title: str, message: str) -> bool:
    """Show a macOS notification. Best effort: a failure here must never break a run."""

    def quoted(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    if sys.platform != "darwin":
        return False  # no notifications elsewhere yet: `status` and the log say the same
    try:
        _osascript(f'display notification "{quoted(message)}" with title "{quoted(title)}"')
        return True
    except Exception:
        return False


def status(store: Store) -> dict:
    """A snapshot of every layer's state. Contains no credentials."""
    with store.read() as db:

        def one(sql, *args):
            row = db.execute(sql, args).fetchone()
            return row[0] if row else None

        last_run = db.execute(
            "SELECT started_at, status, detail, track_count FROM collector_runs "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        recent_statuses = [
            r[0] for r in db.execute("SELECT status FROM collector_runs ORDER BY id DESC LIMIT 3")
        ]
        events = {
            f"{r['source']}/{r['kind']}": {
                "rows": r["n"],
                "count": r["total"],
                "latest": r["latest"],
            }
            for r in db.execute(
                "SELECT source, kind, COUNT(*) AS n, SUM(count) AS total, "
                "MAX(occurred_at) AS latest FROM play_events GROUP BY source, kind"
            )
        }
        tasks = {}
        for task in websync.TASKS:
            last = db.execute(
                "SELECT started_at, status, requests FROM sync_runs WHERE task=? "
                "ORDER BY id DESC LIMIT 1",
                (task,),
            ).fetchone()
            tasks[task] = {
                "last_status": last["status"] if last else None,
                "last_attempt": last["started_at"] if last else None,
                "last_ok": one(
                    "SELECT MAX(started_at) FROM sync_runs WHERE task=? AND status='ok'", task
                ),
            }
        report = {
            "database": str(store.path),
            "schema_version": one("PRAGMA user_version"),
            "local": {
                "baseline_at": one("SELECT value FROM meta WHERE key='local_baseline_at'"),
                "last_ok": one("SELECT value FROM meta WHERE key='local_last_ok'"),
                "last_skip_music_not_running": one(
                    "SELECT value FROM meta WHERE key='local_last_skip'"
                ),
                "last_run": dict(last_run) if last_run else None,
                "recent_statuses": recent_statuses,
                "tracks": one("SELECT COUNT(*) FROM local_tracks WHERE removed_at IS NULL"),
                "linked_to_catalog": one(
                    "SELECT COUNT(*) FROM track_links WHERE catalog_id IS NOT NULL"
                ),
            },
            "web": {
                "session": one("SELECT value FROM meta WHERE key='web_session'") or "unknown",
                "last_ok": one("SELECT value FROM meta WHERE key='web_last_ok'"),
                "backoff_until": one("SELECT value FROM meta WHERE key='web_backoff_until'"),
                "tasks": tasks,
                "library_songs": one("SELECT COUNT(*) FROM library_songs WHERE removed_at IS NULL"),
                "replay_summaries": one("SELECT COUNT(*) FROM replay_summaries"),
            },
            "imports": [
                dict(r)
                for r in db.execute(
                    "SELECT filename, kind, imported_at, rows_imported FROM import_files "
                    "ORDER BY imported_at"
                )
            ],
            "events": events,
        }
    try:
        report["web"]["user_token_present"] = bool(auth.has_user_token())
    except Exception:
        report["web"]["user_token_present"] = None
    return report


def problems(report: dict) -> list:
    """Problems that need the user: (key, message). Throttling is not one of them —
    it clears by itself."""
    found = []
    session = report["web"]["session"]
    if session in ("SESSION_EXPIRED", "LOGIN_REQUIRED"):
        found.append(
            (
                "web_session",
                "网页令牌已失效：推荐、Replay 和歌单更新暂停，Mac 本地采集不受影响。"
                "请在 Safari 重新登录 music.apple.com 后运行 apple-music-radio login。",
            )
        )
    statuses = report["local"]["recent_statuses"]
    last = report["local"]["last_run"] or {}
    if len(statuses) >= 3 and all(s == "error" for s in statuses):
        if last.get("detail") == "AUTOMATION_DENIED":
            message = (
                "读取不到「音乐」的播放记录：没有自动化权限。"
                "请到 系统设置 → 隐私与安全性 → 自动化 里允许控制「音乐」。"
            )
        else:
            message = f"本地播放记录采集连续失败（{last.get('detail') or '未知原因'}）。"
        found.append(("local_collector", message))
    return found


def check_and_notify(
    store: Store,
    now: Optional[str] = None,
    notifier: Optional[Callable[[str, str], bool]] = None,
) -> list:
    """Notify once per problem, then at most once a day while it lasts."""
    now = now or utcnow()
    current = problems(status(store))
    active = {key for key, _ in current}
    sent = []
    with store.tx() as db:
        for key, message in current:
            row = db.execute("SELECT value FROM meta WHERE key=?", (f"notified:{key}",)).fetchone()
            if row and websync.epoch(now) - websync.epoch(row["value"]) < NOTIFY_AGAIN_AFTER:
                continue
            if (notifier or notify)(TITLE, message):
                set_meta(db, f"notified:{key}", now)
                sent.append(key)
        for key in ("web_session", "local_collector"):
            if key not in active:  # cleared: a recurrence should notify immediately
                db.execute("DELETE FROM meta WHERE key=?", (f"notified:{key}",))
    return sent
