"""``apple-music-radio`` — the radio's command line.

    apple-music-radio status                  what each layer knows and whether it is healthy
    apple-music-radio collect                 read Music.app's counters once
    apple-music-radio sync [--task T] [--backfill]   run web sync tasks now
    apple-music-radio tick                    data agent: collect + whatever sync is due
    apple-music-radio dj-tick                 DJ agent: produce the editions that are due
    apple-music-radio edition THEME [--date D]   produce one edition now
    apple-music-radio editions [--theme T]    list recent editions
    apple-music-radio mode [trial|live]       show or switch the mode
    apple-music-radio setup-playlists         create the managed playlists (account write)
    apple-music-radio scene-cover PLAYLIST_ID  draw and upload a scene playlist's cover
    apple-music-radio cleanup [--dry-run]     apply the clean-up rule for radio-added songs
    apple-music-radio review [week|month] [--date D]    facts for a look back
    apple-music-radio dashboard [--open]      write the local dashboard page
    apple-music-radio features status|import <file>   tempo and loudness measurements
    apple-music-radio reach status|reset      how far the listener gets (reset: start counting anew)
    apple-music-radio remote serve|pair|status|revoke   the HTTP entry behind OAuth (127.0.0.1)
    apple-music-radio remote tunnel-token     read a tunnel token from stdin into the Keychain
    apple-music-radio remote tunnel           run the tunnel connector (cloudflared)
    apple-music-radio import-history PATH [--dry-run]   Apple privacy export
    apple-music-radio login                   re-read the session from a signed-in Safari
    apple-music-radio agent print|install|uninstall|status [--name tick|dj]
    apple-music-radio taste list|eval [--methods a,b] [--out FILE] [--db PATH]
                      [--vectors FILE]        taste methods
    apple-music-radio discovery report [--out FILE] [--db PATH]
                                              songs from outside the library, by route

Only ``setup-playlists`` and, in live mode, ``dj-tick`` / ``edition`` write to the
Apple Music account — and only to the radio's own playlists.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from .. import auth
from . import config, dj, editions, health, importer, local, system, websync
from .store import Store, default_dir, utcnow
from .writer import AccountWriter

TICK_HARD_LIMIT = 240  # a stuck data run (e.g. a keychain prompt) must not outlive its slot
DJ_HARD_LIMIT = 45 * 60  # several editions with retries can take a while
AGENTS = {
    "tick": {"label": "local.apple-music-radio.tick", "command": "tick", "interval": 300},
    "dj": {"label": "local.apple-music-radio.dj", "command": "dj-tick", "interval": 300},
    # the remote entry: two processes that stay up — the HTTP server (127.0.0.1 only)
    # and the tunnel connector that dials out to Cloudflare
    "remote": {"label": "local.apple-music-radio.remote", "command": ["remote", "serve"]},
    "tunnel": {"label": "local.apple-music-radio.tunnel", "command": ["remote", "tunnel"]},
}
TUNNEL_TOKEN_KEY = "cloudflare_tunnel_token"
CLOUDFLARED_PATHS = ("/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared")
AGENT_LABEL = AGENTS["tick"]["label"]
EDITION_FIELDS = (
    "id", "theme", "edition_date", "revision", "origin", "status", "title", "description"
)  # fmt: skip


def tick(store: Store) -> dict:
    """One background run: collect locally, then whatever web sync is due."""
    result = {"at": utcnow(), "collect": local.collect(store), "sync": []}
    for task in websync.due_tasks(store):
        outcome = websync.run_task(store, task)
        result["sync"].append(outcome)
        if outcome["status"] in ("THROTTLED", "SESSION_EXPIRED", "LOGIN_REQUIRED"):
            break  # the remaining tasks would fail the same way
    result["notified"] = health.check_and_notify(store)
    with store.tx() as db:  # a month of uneventful run rows is enough
        db.execute(
            "DELETE FROM collector_runs WHERE started_at < ? AND COALESCE(play_events,0)=0 "
            "AND COALESCE(skip_events,0)=0 AND status='ok'",
            (websync.stamp(websync.epoch(result["at"]) - 30 * 86400),),
        )
    return result


def refresh_dashboard(store: Store) -> Optional[Path]:
    """Rewrite the local dashboard page. Best effort: a page that could not be
    written never fails the run that asked for it."""
    try:
        from . import dashboard

        return dashboard.render(store)
    except Exception:
        return None


def _open_path(path: Path) -> None:
    subprocess.run(["open", str(path)], capture_output=True, timeout=15)


def _noteworthy(result: dict) -> bool:
    collect = result["collect"]
    quiet = collect.get("status") in ("ok", "skipped_not_running") and not any(
        collect.get(k) for k in ("play_events", "skip_events", "flag_events", "new_tracks")
    )
    return not quiet or bool(result["sync"]) or bool(result["notified"])


def agent_plist(python: str, log_dir: Path, name: str = "tick") -> bytes:
    spec = AGENTS[name]
    command = spec["command"] if isinstance(spec["command"], list) else [spec["command"]]
    plist = {
        "Label": spec["label"],
        "ProgramArguments": [python, "-m", "applemusic_mcp.radio.cli", *command],
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": str(log_dir / f"{name}.log"),
        "StandardErrorPath": str(log_dir / f"{name}.err.log"),
    }
    if "interval" in spec:
        plist["StartInterval"] = spec["interval"]
    else:  # a process that stays up; restarted if it stops, but not in a tight loop
        plist["KeepAlive"] = True
        plist["ThrottleInterval"] = 30
    return plistlib.dumps(plist)


def _exec(binary: str, argv: list, env: dict) -> None:
    os.execve(binary, argv, env)


def run_tunnel() -> int:
    """Become the tunnel connector. The token comes from the Keychain and is
    handed over in the environment, so it is never on a command line."""
    token = auth.secret_get(TUNNEL_TOKEN_KEY)
    binary = next((p for p in CLOUDFLARED_PATHS if os.path.exists(p)), None)
    if not token:
        print("没有隧道令牌。先运行 apple-music-radio remote tunnel-token。", file=sys.stderr)
        return 1
    if not binary:
        print("没有找到 cloudflared。", file=sys.stderr)
        return 1
    env = {
        "HOME": str(Path.home()),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "TUNNEL_TOKEN": token.strip(),
    }
    _exec(binary, [binary, "tunnel", "--no-autoupdate", "run"], env)
    return 0


def store_tunnel_token(text: str) -> bool:
    """Keep a tunnel token in the Keychain. A token is base64 of a small JSON
    object naming the account and the tunnel; anything else is refused."""
    token = "".join(str(text or "").split())
    try:
        fields = json.loads(base64.b64decode(token + "=" * (-len(token) % 4)))
    except Exception:
        return False
    if not isinstance(fields, dict) or not {"a", "t", "s"} <= set(fields):
        return False
    auth.secret_set(TUNNEL_TOKEN_KEY, token)
    return True


def _agent_paths(name: str = "tick") -> tuple:
    home = Path.home()
    return (
        home / "Library" / "LaunchAgents" / f"{AGENTS[name]['label']}.plist",
        home / "Library" / "Logs" / "apple-music-radio",
    )


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)


def agent(action: str, name: str = "tick") -> dict:
    if sys.platform == "win32":  # Task Scheduler instead of launchd
        from . import wintask

        return wintask.agent(action, name)
    plist_path, log_dir = _agent_paths(name)
    label = AGENTS[name]["label"]
    domain = f"gui/{os.getuid()}"
    if action == "print":
        return {
            "plist": agent_plist(sys.executable, log_dir, name).decode(),
            "path": str(plist_path),
        }
    if action == "status":
        loaded = _launchctl("print", f"{domain}/{label}").returncode == 0
        return {
            "name": name,
            "installed": plist_path.exists(),
            "loaded": loaded,
            "path": str(plist_path),
        }
    if action == "install":
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_path.write_bytes(agent_plist(sys.executable, log_dir, name))
        _launchctl("bootout", f"{domain}/{label}")
        done = _launchctl("bootstrap", domain, str(plist_path))
        return {
            "name": name,
            "installed": done.returncode == 0,
            "path": str(plist_path),
            "log_dir": str(log_dir),
        }
    if action == "uninstall":
        _launchctl("bootout", f"{domain}/{label}")
        existed = plist_path.exists()
        plist_path.unlink(missing_ok=True)
        return {"name": name, "removed": existed, "path": str(plist_path)}
    raise ValueError(action)


def utc_stamp(epoch_seconds) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch_seconds)))


def _local_time(stamp) -> str:
    """Stored times are UTC; show them in the Mac's own time zone."""
    if not stamp:
        return "无"
    return time.strftime("%m-%d %H:%M", time.localtime(websync.epoch(stamp)))


def edition_lines(store: Store, theme: str = "", limit: int = 12) -> list:
    with store.read() as db:
        rows = db.execute(
            "SELECT id, theme, edition_date, revision, origin, status, title, description, "
            "track_ids "
            "FROM editions WHERE (?='' OR theme=?) ORDER BY edition_date DESC, id DESC LIMIT ?",
            (theme, theme, limit),
        ).fetchall()
    return [
        {**{k: r[k] for k in EDITION_FIELDS},
         "tracks": len(json.loads(r["track_ids"]))}
        for r in rows
    ]  # fmt: skip


def _print_status(report: dict, settings=None, store=None) -> None:
    loc, web = report["local"], report["web"]
    when = _local_time
    print(f"数据库  {report['database']}（结构版本 {report['schema_version']}）")
    print(
        f"Mac 本地  曲目 {loc['tracks']}，已对应曲库 {loc['linked_to_catalog']}；"
        f"基线 {when(loc['baseline_at'])}；最近一次成功采集 {when(loc['last_ok'])}"
    )
    if loc["last_run"]:
        print(
            f"          最近一次运行：{loc['last_run']['status']} {loc['last_run']['detail'] or ''}"
        )
    token = {True: "有", False: "无", None: "读取失败"}[web["user_token_present"]]
    print(f"网页层  会话 {web['session']}，令牌 {token}；最近成功 {when(web['last_ok'])}")
    if web["backoff_until"] and web["backoff_until"] > utcnow():
        print(f"          被限流，暂停到 {when(web['backoff_until'])}")
    for task, info in web["tasks"].items():
        print(
            f"          {task:<16} 最近成功 {when(info['last_ok'])}，最近状态 {info['last_status']}"
        )
    print(
        f"          云端资料库 {web['library_songs']} 首，Replay 时段 {web['replay_summaries']} 个"
    )
    if report["events"]:
        for key, info in sorted(report["events"].items()):
            print(
                f"事件    {key:<28} {info['count']} 次（{info['rows']} 行），"
                f"最新 {when(info['latest'])}"
            )
    else:
        print("事件    还没有（基线之后有新的播放才会出现）")
    for item in report["imports"]:
        print(f"导入    {item['filename']}（{item['kind']}）{item['rows_imported']} 行")
    if settings and store:
        mode = "试播（只存本地，不改 Apple Music）" if settings["mode"] == "trial" else "已上线"
        managed = editions.registry(store)
        print(f"电台    模式：{mode}；受管歌单 {len(managed)} / {len(settings['themes'])}")
        for key, theme in settings["themes"].items():
            last = editions.latest(store, key)
            shown = (
                f"{last['edition_date']} {last['status']}「{last['title']}」" if last else "还没有"
            )
            print(
                f"          {theme['program']}（{theme['refresh']}，约 {theme['tracks']} 首）"
                f"最近一期：{shown}"
            )
    for _, message in health.problems(report):
        print(f"需要处理  {message}")


def _locked(name: str, limit: int, work) -> None:
    """Run ``work`` unless another run of the same kind is still going."""
    with open(default_dir() / f"{name}.lock", "w") as lock:
        if not system.try_lock(lock):
            return
        if not hasattr(signal, "SIGALRM"):  # Windows: the scheduled task has its own limit
            work()
            return

        # On the hard limit raise instead of dying outright, so that cleanup in
        # ``finally`` blocks runs (e.g. quitting a Music.app opened for a cover).
        def out_of_time(signum, frame):
            raise TimeoutError(f"{name} run passed its {limit} s limit")

        previous = signal.signal(signal.SIGALRM, out_of_time)
        signal.alarm(limit)
        try:
            work()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)


def lock_held(name: str) -> bool:
    """True while a run of that kind is going (a second one would be skipped)."""
    try:
        with open(default_dir() / f"{name}.lock", "a") as lock:
            if not system.try_lock(lock):
                return True
            system.unlock(lock)
    except OSError:
        return False
    return False


def taste_command(args, emit) -> int:
    """``taste list`` / ``taste eval``. The database is opened read-only and never
    created; the report carries numbers and method names only (taste/evaluate.py)."""
    from .store import DB_NAME
    from .taste import evaluate, registry
    from .taste.readonly import DatabaseNotFound, ReadOnlyStore

    if args.action == "list":
        emit(registry.describe())
        return 0
    wanted = [m.strip() for m in args.methods.split(",") if m.strip()]
    unknown = [m for m in wanted if m not in registry.names()]
    if unknown:
        emit({"status": "error", "code": "UNKNOWN_METHOD", "methods": registry.names()})
        return 2
    try:
        store = ReadOnlyStore(Path(args.db) if args.db else default_dir() / DB_NAME)
    except DatabaseNotFound:
        emit({"status": "error", "code": "DATABASE_NOT_FOUND"})
        return 1
    options = {}
    if args.vectors:  # read here: a method itself never opens a file
        try:
            vectors = json.loads(Path(args.vectors).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            vectors = None
        if not isinstance(vectors, dict):
            emit({"status": "error", "code": "VECTORS_UNREADABLE"})
            return 2
        options["embedding_knn"] = {"vectors": vectors}
    resamples = args.resamples or evaluate.RESAMPLES
    result = evaluate.evaluate(store, wanted or None, resamples=resamples, options=options)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    emit(result)
    return 0


def discovery_command(args, emit) -> int:
    """``discovery report``: what became of the songs from outside the library, by
    the route they came in on. Read-only, and numbers only (radio/discovery.py)."""
    from . import discovery
    from .store import DB_NAME
    from .taste.readonly import DatabaseNotFound, ReadOnlyStore

    try:
        store = ReadOnlyStore(Path(args.db) if args.db else default_dir() / DB_NAME)
    except DatabaseNotFound:
        emit({"status": "error", "code": "DATABASE_NOT_FOUND"})
        return 1
    result = discovery.summary(store)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    emit(result)
    return 0


def main(argv=None) -> int:
    if sys.platform == "win32":  # a Windows console is rarely UTF-8; the radio prints Chinese
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(prog="apple-music-radio", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true")
    sub.add_parser("collect")
    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--task", action="append", choices=websync.TASKS)
    p_sync.add_argument("--backfill", action="store_true", help="fetch every Replay period")
    sub.add_parser("tick")
    sub.add_parser("dj-tick")
    p_edition = sub.add_parser("edition")
    p_edition.add_argument("theme")
    p_edition.add_argument("--date", default="")
    p_editions = sub.add_parser("editions")
    p_editions.add_argument("--theme", default="")
    p_editions.add_argument("--limit", type=int, default=12)
    p_mode = sub.add_parser("mode")
    p_mode.add_argument("value", nargs="?", choices=["trial", "live"])
    sub.add_parser("setup-playlists")
    p_cleanup = sub.add_parser("cleanup")
    p_cleanup.add_argument("--dry-run", action="store_true")
    p_scene_cover = sub.add_parser("scene-cover")
    p_scene_cover.add_argument("playlist_id")
    p_review = sub.add_parser("review")
    p_review.add_argument("kind", nargs="?", choices=["week", "month"], default="week")
    p_review.add_argument("--date", default="")
    p_reach = sub.add_parser("reach")
    p_reach.add_argument("action", choices=["status", "reset"])
    p_features = sub.add_parser("features")
    p_features.add_argument("action", choices=["status", "import"])
    p_features.add_argument("path", nargs="?", default="")
    p_dashboard = sub.add_parser("dashboard")
    p_dashboard.add_argument("--open", action="store_true")
    p_remote = sub.add_parser("remote")
    p_remote.add_argument(
        "action", choices=["serve", "pair", "status", "revoke", "tunnel", "tunnel-token"]
    )
    p_remote.add_argument("--request", default="", help="request number shown on the page")
    sub.add_parser("link")
    p_import = sub.add_parser("import-history")
    p_import.add_argument("path")
    p_import.add_argument("--dry-run", action="store_true")
    p_login = sub.add_parser("login")
    p_login.add_argument("--paste", action="store_true", help="paste the token (no Safari)")
    p_setup = sub.add_parser("setup", help="set up in the browser, step by step")
    p_setup.add_argument("--port", type=int, default=0)
    p_setup.add_argument("--no-open", action="store_true", help="print the address only")
    p_ckey = sub.add_parser("cloud-key", help="create the bundle key in the keychain")
    p_ckey.add_argument("--print", action="store_true", help="write the key to stdout (pipe it)")
    p_cpack = sub.add_parser("cloud-pack", help="seal database + config into a bundle")
    p_cpack.add_argument("out")
    p_cunpack = sub.add_parser("cloud-unpack", help="open a bundle (key in RADIO_DB_KEY)")
    p_cunpack.add_argument("bundle")
    p_cunpack.add_argument("target")
    p_shadow = sub.add_parser("shadow", help="draft one edition without publishing it")
    p_shadow.add_argument("theme")
    p_shadow.add_argument("--date", default="")
    p_agent = sub.add_parser("agent")
    p_agent.add_argument("action", choices=["print", "install", "uninstall", "status"])
    p_agent.add_argument("--name", choices=sorted(AGENTS), default="tick")
    p_found = sub.add_parser("discovery", help="songs from outside the library, by route")
    p_found.add_argument("action", choices=["report"])
    p_found.add_argument("--out", default="", help="also write the report to this file")
    p_found.add_argument("--db", default="", help="database to read (opened read-only)")
    p_taste = sub.add_parser("taste", help="taste methods: list them, or replay the editions")
    p_taste.add_argument("action", choices=["list", "eval"])
    p_taste.add_argument("--methods", default="", help="comma-separated names (default: all)")
    p_taste.add_argument("--out", default="", help="also write the report to this file")
    p_taste.add_argument("--db", default="", help="database to read (opened read-only)")
    p_taste.add_argument(
        "--vectors", default="", help='JSON {"song id": [numbers]} for embedding_knn'
    )
    p_taste.add_argument("--resamples", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    def emit(value) -> None:
        print(json.dumps(value, ensure_ascii=False, indent=2))

    if args.command == "setup":  # before Store(): looking at the page creates nothing
        from . import wizard

        return wizard.serve(args.port, open_browser=not args.no_open)
    if args.command == "login" and (args.paste or sys.platform != "darwin"):
        from . import wizard

        return wizard.login_by_paste()
    if args.command == "login":
        from ..cli import _login_safari

        return _login_safari()
    if args.command == "agent":
        emit(agent(args.action, args.name))
        return 0
    if args.command == "taste":  # before Store(): an evaluation must not create or migrate
        return taste_command(args, emit)
    if args.command == "discovery":  # read-only as well
        return discovery_command(args, emit)

    if args.command in ("cloud-key", "cloud-pack", "cloud-unpack"):
        from . import cloudsync

        if args.command == "cloud-key":
            from .. import auth

            key = auth.secret_get(cloudsync.KEY_NAME)
            if not key:
                key = cloudsync.new_key()
                auth.secret_set(cloudsync.KEY_NAME, key)
            if args.print:
                sys.stdout.write(key)
            else:
                print("bundle key is in the keychain")
            return 0
        if args.command == "cloud-pack":
            from .. import auth

            key = auth.secret_get(cloudsync.KEY_NAME)
            if not key:
                print("no bundle key: run cloud-key first", file=sys.stderr)
                return 1
            blob = cloudsync.pack(default_dir() / "radio.sqlite3", config.path(), key)
            Path(args.out).write_bytes(blob)
            emit({"bytes": len(blob)})
            return 0
        key = os.environ.get("RADIO_DB_KEY", "")
        try:
            emit(
                {
                    "written": cloudsync.unpack(
                        Path(args.bundle).read_bytes(), key, Path(args.target)
                    )
                }
            )
        except cloudsync.BundleError as exc:
            print(f"bundle: {exc}", file=sys.stderr)
            return 1
        return 0

    store = Store()
    if args.command == "shadow":
        # A cloud dry run: the DJ drafts and the rules check it, nothing is published.
        settings = config.load()
        day = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
        outcome = dj.produce(store, settings, args.theme, day, origin="shadow")
        result = {
            k: outcome[k] for k in ("status", "code", "edition_id", "attempt") if k in outcome
        }
        if outcome.get("edition_id"):
            with store.read() as db:
                row = db.execute(
                    "SELECT title, track_ids, run_info FROM editions WHERE id=?",
                    (outcome["edition_id"],),
                ).fetchone()
            info = json.loads(row[2] or "{}")
            result.update(
                title=row[0],
                track_ids=json.loads(row[1] or "[]"),
                run={
                    k: info.get(k)
                    for k in (
                        "models",
                        "turns",
                        "seconds",
                        "brief_chars",
                        "warnings",
                        "minutes",
                        "new_picks",
                    )
                },
            )
        with store.read() as db:  # why earlier drafts of this run were sent back (codes only)
            rejected = db.execute(
                "SELECT detail FROM dj_runs WHERE theme=? AND edition_date=? AND outcome='rejected'",
                (args.theme, day.isoformat()),
            ).fetchall()
        result["rejections"] = [
            sorted({str(p).split("：")[0] for p in json.loads(r[0] or "{}").get("problems", [])})
            for r in rejected
        ]
        emit(result)
        return 0 if outcome.get("status") == "accepted" else 1
    if args.command == "status":
        report = health.status(store)
        if args.json:
            emit(report)
        else:
            try:
                settings = config.load()
            except config.ConfigError:
                settings = None
            _print_status(report, settings, store)
    elif args.command == "collect":
        emit(local.collect(store))
    elif args.command == "link":
        emit(websync.link_tracks(store))
    elif args.command == "sync":
        results = []
        for task in args.task or websync.due_tasks(store):
            options = {"backfill": True} if (args.backfill and task == "replay") else {}
            results.append(websync.run_task(store, task, **options))
        emit(results)
    elif args.command == "import-history":
        emit(importer.import_history(store, args.path, dry_run=args.dry_run))
    elif args.command == "editions":
        emit(edition_lines(store, args.theme, args.limit))
    elif args.command == "mode":
        if args.value:
            config.set_mode(args.value)
        emit({"mode": config.load()["mode"]})
    elif args.command == "cleanup":
        from . import cleanup

        writer = AccountWriter(budget=60, pause=0.2)
        emit(cleanup.run(store, writer, config.load(), dry_run=args.dry_run))
    elif args.command == "scene-cover":
        from . import scene

        def one_cover():
            from . import artwork

            settings = config.load()
            writer = AccountWriter(budget=14, pause=0.2)
            with artwork.music_session(open_music=settings["cover"]["open_music"]):
                emit({"cover": scene.give_cover(store, settings, writer, args.playlist_id)})

        _locked("cover", 600, one_cover)
    elif args.command == "review":
        from . import review

        emit(review.summary(store, args.kind, args.date or None))
    elif args.command == "reach":
        from . import brief
        from .store import set_meta

        if args.action == "reset":  # editions up to now no longer say how long one should be
            with store.tx() as db:
                set_meta(db, "reach_since", utcnow())
        settings = config.load()
        emit(
            {
                "counting_editions_since": store.get_meta("reach_since"),
                "shows": {
                    key: {k: plan[k] for k in ("target", "range", "allowed", "listening")}
                    for key, theme in settings["themes"].items()
                    for plan in [brief.track_plan(store, key, theme)]
                },
            }
        )
    elif args.command == "features":
        from . import audio

        if args.action == "status":
            emit(audio.coverage(store))
        elif not args.path:
            parser.error("features import needs the path of the export")
        else:
            try:
                emit(audio.import_file(store, Path(args.path)))
            except OSError:
                emit({"status": "error", "code": "FILE_NOT_READABLE"})
                return 1
    elif args.command == "dashboard":
        page = refresh_dashboard(store)
        if page is None:
            emit({"status": "error", "code": "DASHBOARD_NOT_WRITTEN"})
            return 1
        print(page)
        if args.open:
            _open_path(page)
    elif args.command == "remote":
        from . import remote, remote_auth

        if args.action == "serve":
            # The owner chose (2026-11-10) to give the remote entry the same tools as the
            # local one; an explicit environment setting still wins.
            os.environ["APPLEMUSIC_RADIO_REMOTE"] = "1"
            os.environ.setdefault("APPLE_MUSIC_ENABLE_WRITES", "true")
            os.environ.setdefault("APPLE_MUSIC_CURATION_RAIL", "web")
            from .. import safe_server

            safe_server.main()
        elif args.action == "pair":
            waiting = remote_auth.waiting_requests(store)
            wanted = args.request.strip().upper()
            chosen = [w for w in waiting if w["number"] == wanted] if wanted else waiting
            if not waiting:
                print("还没有等待中的连接请求。先在 Claude 里点“连接”，"
                      "看到输入配对码的页面后再运行这条命令。")  # fmt: skip
                return 1
            if len(chosen) != 1:
                print("有多个等待中的连接请求，请用 --request 指定页面上显示的请求编号：")
                for w in waiting[:10]:
                    print(f"  {w['number']}  {_local_time(utc_stamp(w['started_at']))} 发起")
                return 1
            (request,) = chosen
            code = remote_auth.new_pairing_code(store, request["txn_hash"])
            began = _local_time(utc_stamp(request["started_at"]))
            print(f"请求编号：{request['number']}（{began} 发起）——和页面上显示的一致再继续。")
            print(f"配对码：{code}\n十分钟内有效，只能用一次；输错五次作废。")
        elif args.action == "revoke":
            emit(remote_auth.revoke_everything(store))
        elif args.action == "tunnel":
            return run_tunnel()
        elif args.action == "tunnel-token":
            if not store_tunnel_token(sys.stdin.read()):
                print("这不像隧道令牌，没有保存。", file=sys.stderr)
                return 1
            print("隧道令牌已存入钥匙串。")
        else:
            where = remote.settings(config.load())
            emit({**{k: where[k] for k in ("public_url", "port", "is_public")},
                  **remote_auth.overview(store)})  # fmt: skip
    elif args.command == "setup-playlists":
        emit(editions.ensure_playlists(store, AccountWriter(budget=30, pause=0.2), config.load()))
    elif args.command == "edition":
        settings = config.load()
        if args.theme not in settings["themes"]:
            emit({"status": "error", "code": "UNKNOWN_THEME", "themes": sorted(settings["themes"])})
            return 2
        day = dt.date.fromisoformat(args.date) if args.date else dt.date.today()

        def one():
            from . import artwork

            outcome = dj.produce(store, settings, args.theme, day, origin="manual")
            if outcome["status"] == "accepted":
                with artwork.music_session(open_music=settings["cover"]["open_music"]):
                    outcome = {**outcome, **dj.deliver(store, settings, outcome["edition_id"])}
            refresh_dashboard(store)
            emit(outcome)

        _locked("dj", DJ_HARD_LIMIT, one)
    elif args.command == "dj-tick":

        def due_editions():
            from . import artwork, scene

            settings = config.load()
            # Covers need Music.app; with [cover] open_music it is opened in the
            # background when one is due and quit again afterwards if it was ours.
            with artwork.music_session(open_music=settings["cover"]["open_music"]) as music:
                results = dj.run_due(store, settings)
                if results:
                    refresh_dashboard(store)
                retried = []
                for edition_id in dj.covers_waiting(store, settings):  # e.g. Music.app was closed
                    writer = AccountWriter(budget=14, pause=0.2)
                    status = dj.retry_cover(store, settings, edition_id, writer)
                    retried.append({"edition_id": edition_id, "cover": status})
                for playlist_id in scene.covers_waiting(store)[:2]:
                    writer = AccountWriter(budget=14, pause=0.2)
                    status = scene.retry_cover(store, settings, writer, playlist_id, attempts=1)
                    retried.append({"scene": playlist_id, "cover": status})
            noted = [r for r in retried if r["cover"] != "music_not_running"]
            if noted or music.get("opened"):
                print(
                    json.dumps(
                        {"at": utcnow(), "covers": noted, "music": music.get("closed")},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            from . import cleanup

            went_out = any(r.get("status") == "published" for r in results or [])
            swept = cleanup.maybe_run(
                store, lambda: AccountWriter(budget=60, pause=0.2), config.load(), force=went_out
            )
            if swept and (swept["kept"] or swept["removed"]):
                print(
                    json.dumps({"at": utcnow(), "cleanup": swept}, ensure_ascii=False), flush=True
                )
            if results:
                print(
                    json.dumps({"at": utcnow(), "editions": results}, ensure_ascii=False),
                    flush=True,
                )

        _locked("dj", DJ_HARD_LIMIT, due_editions)
    elif args.command == "tick":

        def data():
            result = tick(store)
            if _noteworthy(result):
                print(json.dumps(result, ensure_ascii=False), flush=True)

        _locked("tick", TICK_HARD_LIMIT, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
