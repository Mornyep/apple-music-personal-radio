import json
import plistlib
import sys

import pytest

from applemusic_mcp import auth
from applemusic_mcp.radio import cli, health, local, websync
from applemusic_mcp.radio.store import Store, set_meta

NOW = "2026-11-10T04:00:00Z"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(auth, "has_user_token", lambda: True)
    return Store()


def fail_runs(store, detail, n=3):
    with store.tx() as db:
        for _ in range(n):
            db.execute(
                "INSERT INTO collector_runs(started_at, status, detail) VALUES(?, 'error', ?)",
                (NOW, detail),
            )


# --- health -------------------------------------------------------------------------


def test_status_of_an_empty_database_has_no_problems(store):
    report = health.status(store)
    assert report["local"]["baseline_at"] is None and report["web"]["session"] == "unknown"
    assert report["events"] == {} and health.problems(report) == []
    json.dumps(report)  # must be serialisable as is


def test_status_never_contains_a_token(store, monkeypatch):
    monkeypatch.setattr(auth, "get_user_token", lambda: "SENTINEL-USER-TOKEN")
    assert "SENTINEL" not in json.dumps(health.status(store))


def test_expired_session_notifies_once_a_day_and_again_after_recovery(store):
    with store.tx() as db:
        set_meta(db, "web_session", "SESSION_EXPIRED")
    sent = []
    notifier = lambda title, message: sent.append((title, message)) or True  # noqa: E731
    assert health.check_and_notify(store, NOW, notifier) == ["web_session"]
    assert "网页令牌已失效" in sent[0][1] and "本地采集不受影响" in sent[0][1]
    assert health.check_and_notify(store, "2026-11-10T10:00:00Z", notifier) == []
    assert health.check_and_notify(store, "2026-11-11T04:00:01Z", notifier) == ["web_session"]
    with store.tx() as db:
        set_meta(db, "web_session", "ok")
    assert health.check_and_notify(store, "2026-11-11T05:00:00Z", notifier) == []
    with store.tx() as db:
        set_meta(db, "web_session", "SESSION_EXPIRED")
    assert health.check_and_notify(store, "2026-11-11T06:00:00Z", notifier) == ["web_session"]
    assert len(sent) == 3


def test_failed_notification_is_retried_next_time(store):
    with store.tx() as db:
        set_meta(db, "web_session", "LOGIN_REQUIRED")
    assert health.check_and_notify(store, NOW, lambda *a: False) == []
    assert health.check_and_notify(store, NOW, lambda *a: True) == ["web_session"]


def test_collector_problem_needs_three_failures_in_a_row(store):
    fail_runs(store, "AUTOMATION_DENIED", n=2)
    assert health.problems(health.status(store)) == []
    fail_runs(store, "AUTOMATION_DENIED", n=1)
    ((key, message),) = health.problems(health.status(store))
    assert key == "local_collector" and "自动化" in message


def test_throttling_is_not_a_user_problem(store):
    with store.tx() as db:
        set_meta(db, "web_backoff_until", "2099-01-01T00:00:00Z")
    assert health.problems(health.status(store)) == []


def test_notify_survives_a_broken_osascript():
    # conftest replaces _osascript with a guard that raises: notify must report False, not raise.
    assert health.notify("t", 'quote " and \\ backslash') is False


def test_notify_escapes_the_script(monkeypatch):
    monkeypatch.setattr(health.sys, "platform", "darwin")
    seen = []
    monkeypatch.setattr(health, "_osascript", seen.append)
    assert health.notify('T"', 'line\nbreak "x"') is True
    assert seen == ['display notification "line break \\"x\\"" with title "T\\""']


# --- tick -----------------------------------------------------------------------------


def test_tick_collects_then_runs_due_tasks_and_stops_at_expired_session(store, monkeypatch):
    calls = []

    def fake_run(store, task, **options):
        calls.append(task)
        return {
            "task": task,
            "status": "SESSION_EXPIRED" if task == "replay" else "ok",
            "requests": 1,
        }

    monkeypatch.setattr(websync, "run_task", fake_run)
    monkeypatch.setattr(health, "check_and_notify", lambda store: ["web_session"])
    result = cli.tick(store)
    assert result["collect"] == {"status": "skipped_not_running"}
    assert calls == ["recent", "replay"]  # nothing after the expired session
    assert result["notified"] == ["web_session"] and cli._noteworthy(result)


def test_quiet_tick_is_not_logged():
    quiet = {"collect": {"status": "ok", "play_events": 0}, "sync": [], "notified": []}
    assert not cli._noteworthy(quiet)
    assert not cli._noteworthy(
        {"collect": {"status": "skipped_not_running"}, "sync": [], "notified": []}
    )
    assert cli._noteworthy(
        {"collect": {"status": "ok", "play_events": 1}, "sync": [], "notified": []}
    )
    assert cli._noteworthy(
        {"collect": {"status": "error", "code": "X"}, "sync": [], "notified": []}
    )


def test_tick_prunes_only_old_uneventful_runs(store, monkeypatch):
    monkeypatch.setattr(websync, "due_tasks", lambda store: [])
    with store.tx() as db:
        db.execute(
            "INSERT INTO collector_runs(started_at, status, play_events) VALUES('2020-01-01T00:00:00Z','ok',0)"
        )
        db.execute(
            "INSERT INTO collector_runs(started_at, status, play_events) VALUES('2020-01-01T00:05:00Z','ok',2)"
        )
        db.execute(
            "INSERT INTO collector_runs(started_at, status) VALUES('2020-01-01T00:10:00Z','error')"
        )
    cli.tick(store)
    with store.read() as db:
        left = [r[0] for r in db.execute("SELECT started_at FROM collector_runs ORDER BY id")]
    assert left == ["2020-01-01T00:05:00Z", "2020-01-01T00:10:00Z"]


# --- command line -----------------------------------------------------------------------


def test_main_tick_prints_only_when_noteworthy(store, monkeypatch, capsys):
    monkeypatch.setattr(websync, "due_tasks", lambda store: [])
    assert cli.main(["tick"]) == 0
    assert capsys.readouterr().out == ""
    monkeypatch.setattr(local, "collect", lambda store: {"status": "ok", "play_events": 2})
    assert cli.main(["tick"]) == 0
    assert json.loads(capsys.readouterr().out)["collect"]["play_events"] == 2


def test_main_status_text_and_json(store, capsys):
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    assert "Mac 本地" in text and "网页层" in text and "还没有" in text
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] >= 1


def test_main_collect_sync_and_import(store, tmp_path, monkeypatch, capsys):
    assert cli.main(["collect"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "skipped_not_running"}
    seen = []
    monkeypatch.setattr(
        websync, "run_task", lambda store, task, **o: seen.append((task, o)) or {"task": task}
    )
    assert cli.main(["sync", "--task", "replay", "--task", "recent", "--backfill"]) == 0
    assert seen == [("replay", {"backfill": True}), ("recent", {})]
    capsys.readouterr()
    assert cli.main(["import-history", str(tmp_path / "missing.csv"), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "not_found"


def test_agent_plist_runs_the_tick_every_five_minutes(tmp_path):
    plist = plistlib.loads(cli.agent_plist("/venv/bin/python", tmp_path))
    assert plist["Label"] == "local.apple-music-radio.tick" and plist["StartInterval"] == 300
    assert plist["ProgramArguments"] == [
        "/venv/bin/python",
        "-m",
        "applemusic_mcp.radio.cli",
        "tick",
    ]
    assert plist["StandardOutPath"] == str(tmp_path / "tick.log")
    assert "EnvironmentVariables" not in plist  # nothing secret or configurable is baked in


def test_agent_print_does_not_touch_launchd(capsys):
    # conftest's guard on _launchctl would raise if print tried to call it.
    assert cli.main(["agent", "print"]) == 0
    assert "local.apple-music-radio.tick" in capsys.readouterr().out


def test_agent_install_and_uninstall_use_launchctl(tmp_path, monkeypatch):
    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(cli, "_launchctl", lambda *args: calls.append(args) or Done())
    monkeypatch.setattr(
        cli,
        "_agent_paths",
        lambda name="tick": (tmp_path / "agents" / "x.plist", tmp_path / "logs"),
    )
    assert cli.agent("install")["installed"] is True
    assert (tmp_path / "agents" / "x.plist").exists() and calls[-1][0] == "bootstrap"
    assert cli.agent("status")["installed"] is True
    assert cli.agent("uninstall") == {
        "name": "tick",
        "removed": True,
        "path": str(tmp_path / "agents" / "x.plist"),
    }
    assert not (tmp_path / "agents" / "x.plist").exists() and calls[-1][0] == "bootout"


def test_lock_held_sees_a_run_in_progress(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path))
    assert cli.lock_held("dj") is False
    with open(tmp_path / "dj.lock", "w") as running:
        fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert cli.lock_held("dj") is True
    assert cli.lock_held("dj") is False
    ran = []
    cli._locked("dj", 5, lambda: ran.append(cli.lock_held("dj")))
    assert ran == [True]


def test_review_and_dashboard_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path))
    assert cli.main(["review", "month", "--date", "2026-11-10"]) == 0
    facts = json.loads(capsys.readouterr().out)
    assert facts["kind"] == "month" and facts["start"] == "2026-11-01"
    assert facts["coverage"]["status"] == "none"  # an empty database knows nothing, and says so
    assert cli.main(["dashboard"]) == 0
    page = capsys.readouterr().out.strip()
    assert page == str(tmp_path / "dashboard" / "index.html")
    assert (tmp_path / "dashboard" / "index.html").stat().st_mode & 0o777 == 0o600
    with pytest.raises(RuntimeError, match="Blocked"):  # --open is guarded in tests
        cli.main(["dashboard", "--open"])


def test_radio_review_tool(tmp_path, monkeypatch):
    from applemusic_mcp import safe_server as safe

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path))
    out = safe.radio_review(kind="week", date="2026-11-10")
    assert out["status"] == "ok" and out["start"] == "2026-11-09" and out["end"] == "2026-11-16"
    assert out["dashboard"] == str(tmp_path / "dashboard" / "index.html")
    assert any("治愈" in line for line in out["writing"])
    assert safe.radio_review(kind="week", date="11-10")["code"] == "INVALID_INPUT"
    assert safe.radio_review(kind="week", date="2026-13-40")["code"] == "INVALID_INPUT"
    assert safe.radio_review(kind="year")["code"] == "INVALID_INPUT"


def test_the_remote_agents_stay_up_instead_of_running_on_a_timer(tmp_path):
    served = plistlib.loads(cli.agent_plist("/venv/bin/python", tmp_path, "remote"))
    assert served["ProgramArguments"][-2:] == ["remote", "serve"]
    assert served["KeepAlive"] is True and "StartInterval" not in served
    assert served["Label"] == "local.apple-music-radio.remote"
    tunnel = plistlib.loads(cli.agent_plist("/venv/bin/python", tmp_path, "tunnel"))
    assert tunnel["ProgramArguments"][-2:] == ["remote", "tunnel"]
    assert "TUNNEL_TOKEN" not in str(tunnel)  # the token is never written into the job
    timer = plistlib.loads(cli.agent_plist("/venv/bin/python", tmp_path, "tick"))
    assert timer["StartInterval"] == 300 and "KeepAlive" not in timer


def test_tunnel_token_goes_to_the_keychain_and_only_into_the_environment(
    tmp_path, monkeypatch, capsys
):
    import base64
    import io

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path))
    token = base64.b64encode(
        json.dumps({"a": "acct", "t": "tunnel", "s": "c2VjcmV0"}).encode()
    ).decode()
    monkeypatch.setattr(cli, "_exec", lambda *a: pytest.fail("no tunnel without a token"))
    assert cli.main(["remote", "tunnel"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("not a token"))
    assert (
        cli.main(["remote", "tunnel-token"]) == 1 and auth.secret_get(cli.TUNNEL_TOKEN_KEY) is None
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(f"  {token}\n"))
    assert cli.main(["remote", "tunnel-token"]) == 0
    shown = capsys.readouterr()
    assert token not in shown.out and token not in shown.err  # never echoed
    assert auth.secret_get(cli.TUNNEL_TOKEN_KEY) == token

    started = []
    monkeypatch.setattr(cli, "_exec", lambda binary, argv, env: started.append((binary, argv, env)))
    monkeypatch.setattr(cli, "CLOUDFLARED_PATHS", (sys.executable,))
    assert cli.main(["remote", "tunnel"]) == 0
    ((binary, argv, env),) = started
    assert argv[1:] == ["tunnel", "--no-autoupdate", "run"] and token not in " ".join(argv)
    assert env["TUNNEL_TOKEN"] == token and set(env) == {"HOME", "PATH", "TUNNEL_TOKEN"}
    monkeypatch.setattr(cli, "CLOUDFLARED_PATHS", ("/nowhere/cloudflared",))
    assert cli.main(["remote", "tunnel"]) == 1


def test_reach_reset_forgets_the_editions_so_far(store, monkeypatch, capsys):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    assert cli.main(["reach", "status"]) == 0
    before = json.loads(capsys.readouterr().out)
    assert before["counting_editions_since"] is None
    assert before["shows"]["commute"] == {
        "target": 20, "range": [17, 23], "allowed": [17, 23], "listening": None,
    }  # fmt: skip
    assert cli.main(["reach", "reset"]) == 0
    after = json.loads(capsys.readouterr().out)
    assert after["counting_editions_since"] == Store(store.path).get_meta("reach_since")
    assert after["counting_editions_since"].startswith("20")


def test_a_run_past_its_hard_limit_still_cleans_up(tmp_path, monkeypatch):
    import time as _time

    from applemusic_mcp.radio import cli as radio_cli

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    (tmp_path / "radio").mkdir()
    cleaned = []

    def work():
        try:
            _time.sleep(5)
        finally:
            cleaned.append(True)  # e.g. quitting a Music.app opened for a cover

    with pytest.raises(TimeoutError):
        radio_cli._locked("test", 1, work)
    assert cleaned == [True]
