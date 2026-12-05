"""What the radio does differently off the Mac: where it keeps its data, how it is
scheduled on Windows, how it is signed in without Safari. These run everywhere;
the ones marked ``windows_only`` talk to the real Task Scheduler."""

import subprocess
import sys
import types
import xml.etree.ElementTree as ET

import pytest

from applemusic_mcp.radio import cli, health, store, system, wintask, wizard

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def pretend(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)


# --- where things are ---------------------------------------------------------------------------


def test_data_folder_on_windows_is_under_appdata(monkeypatch, tmp_path):
    for name in ("APPLEMUSIC_RADIO_DIR", "APPLEMUSIC_MCP_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    pretend(monkeypatch, "win32")
    assert store.default_dir() == tmp_path / "Roaming" / "apple-music-radio"
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "mine"))
    assert store.default_dir() == tmp_path / "mine"


def test_data_folder_elsewhere_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.delenv("APPLEMUSIC_RADIO_DIR", raising=False)
    monkeypatch.setenv("APPLEMUSIC_MCP_HOME", str(tmp_path))
    pretend(monkeypatch, "darwin")
    assert store.default_dir() == tmp_path / "Library" / "Application Support" / "apple-music-radio"


def test_child_environment(monkeypatch):
    monkeypatch.setenv("SECRET_THING", "x")
    pretend(monkeypatch, "darwin")
    env = system.child_env()
    assert env["PATH"] == system.POSIX_PATH and "SECRET_THING" not in env and system.quiet() == {}
    pretend(monkeypatch, "win32")
    monkeypatch.setenv("PATH", "C:\\Windows")
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    env = system.child_env()
    assert env["PATH"] == "C:\\Windows" and env["SYSTEMROOT"] == "C:\\Windows"
    assert "SECRET_THING" not in env and system.quiet() == {"creationflags": 0x08000000}
    assert system.name() == "windows"


def test_no_notification_is_attempted_off_the_mac(monkeypatch):
    pretend(monkeypatch, "win32")
    monkeypatch.setattr(health, "_osascript", lambda script: pytest.fail("osascript on Windows"))
    assert health.notify("t", "m") is False


# --- Task Scheduler -----------------------------------------------------------------------------


def test_task_xml_is_well_formed_and_runs_the_right_command():
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    text = wintask.task_xml("dj", python=r"C:\Users\A & B\radio\.venv\Scripts\pythonw.exe")
    root = ET.fromstring(text.split("?>", 1)[1])
    assert root.find("t:Actions/t:Exec/t:Command", ns).text.endswith(
        r"A & B\radio\.venv\Scripts\pythonw.exe"
    )
    assert (
        root.find("t:Actions/t:Exec/t:Arguments", ns).text
        == "-m applemusic_mcp.radio.wintask run dj"
    )
    assert root.find("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval", ns).text == "PT5M"
    assert root.find("t:Settings/t:MultipleInstancesPolicy", ns).text == "IgnoreNew"
    assert root.find("t:Principals/t:Principal/t:RunLevel", ns).text == "LeastPrivilege"


def test_agent_talks_to_schtasks(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    calls, seen_xml = [], []

    def run(*args):
        calls.append(args)
        if args[0] == "/Create":
            seen_xml.append(open(args[4], encoding="utf-16").read())
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    out = wintask.agent("install", "tick", run=run)
    assert out["installed"] is True and out["task"] == "apple-music-radio-tick"
    assert (
        calls[0][:4] == ("/Create", "/TN", "apple-music-radio-tick", "/XML")
        and calls[0][-1] == "/F"
    )
    assert "wintask run tick" in seen_xml[0] and (tmp_path / "radio" / "logs").is_dir()
    assert wintask.agent("status", "tick", run=run)["installed"] is True
    assert wintask.agent("uninstall", "tick", run=run) == {
        "name": "tick", "removed": True, "task": "apple-music-radio-tick",
    }  # fmt: skip
    assert calls[-1] == ("/Delete", "/TN", "apple-music-radio-tick", "/F")
    assert wintask.agent("install", "remote", run=run) == {
        "name": "remote",
        "error": "not_on_windows",
    }

    def refuse(*args):
        return types.SimpleNamespace(returncode=1, stdout="", stderr="Access is denied.\n")

    failed = wintask.agent("install", "dj", run=refuse)
    assert failed["installed"] is False and failed["detail"] == "Access is denied."


def test_cli_agent_goes_to_task_scheduler_on_windows(monkeypatch):
    pretend(monkeypatch, "win32")
    monkeypatch.setattr(wintask, "agent", lambda action, name: {"via": "wintask", "a": action})
    assert cli.agent("status", "dj") == {"via": "wintask", "a": "status"}


def test_the_task_writes_what_the_command_prints_to_a_log(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))

    def main(argv):
        print("ran", argv)
        return 0

    monkeypatch.setattr(cli, "main", main)
    assert wintask.run_logged("dj") == 0
    assert (tmp_path / "radio" / "logs" / "dj.log").read_text(
        encoding="utf-8"
    ) == "ran ['dj-tick']\n"
    monkeypatch.setattr(cli, "main", lambda argv: (_ for _ in ()).throw(RuntimeError("boom")))
    assert wintask.run_logged("dj") == 1
    assert "RuntimeError: boom" in (tmp_path / "radio" / "logs" / "dj.log").read_text(
        encoding="utf-8"
    )
    assert sys.stdout is sys.__stdout__ or sys.stdout is not None


@windows_only
def test_a_real_task_can_be_created_found_and_removed(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(wintask, "task_name", lambda name: f"apple-music-radio-test-{name}")
    try:
        made = wintask.agent("install", "tick")
        assert made["installed"] is True, made
        assert wintask.agent("status", "tick")["installed"] is True
        listed = subprocess.run(
            ["schtasks", "/Query", "/TN", "apple-music-radio-test-tick", "/XML"],
            capture_output=True, text=True,
        )  # fmt: skip
        assert "applemusic_mcp.radio.wintask run tick" in listed.stdout
    finally:
        assert wintask.agent("uninstall", "tick")["removed"] is True
    assert wintask.agent("status", "tick")["installed"] is False


# --- signing in by pasting ----------------------------------------------------------------------

GOOD = "Ab1+/=_-." * 12


def test_a_pasted_token_is_saved_once_cleaned(monkeypatch):
    saved = []
    monkeypatch.setattr(wizard.auth, "save_user_token", saved.append)
    assert wizard.save_token(f'  "{GOOD}"\n') is True and saved == [GOOD]
    for bad in ("", "short", "<script>" * 10, None, GOOD + "\x00"):
        assert wizard.save_token(bad) is False
    assert saved == [GOOD]


def test_login_by_paste_says_what_happened_but_not_the_token(monkeypatch, capsys):
    saved = []
    monkeypatch.setattr(wizard.auth, "save_user_token", saved.append)
    assert wizard.login_by_paste(lambda: GOOD + "\n") == 0 and saved == [GOOD]
    assert wizard.login_by_paste(lambda: "nope") == 1
    printed = capsys.readouterr()
    assert GOOD not in printed.out + printed.err and "media-user-token" in printed.out


def test_radio_login_pastes_where_there_is_no_safari(monkeypatch):
    pretend(monkeypatch, "win32")
    monkeypatch.setattr(wizard, "login_by_paste", lambda: 7)
    assert cli.main(["login"]) == 7


def test_wizard_steps_off_the_mac(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(wizard.dj, "claude_binary", lambda: None)
    monkeypatch.setattr(wizard.dj_codex, "binary", lambda: None)
    pretend(monkeypatch, "win32")
    plan = wizard.steps()
    assert "login" not in plan and plan["import"] == [["sync", "--backfill"]]
    assert plan["live"][-1] == ["agent", "install", "--name", "dj"]
    assert wizard.checks()[0]["level"] == "win"


def test_the_token_endpoint_never_echoes_the_token(monkeypatch, tmp_path):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    saved = []
    monkeypatch.setattr(wizard.auth, "save_user_token", saved.append)
    wiz = wizard.Wizard(token="tok")
    assert wiz.handle("POST", "/api/token", {"token": GOOD}) == (200, {"ok": True})
    assert wiz.handle("POST", "/api/token", {"token": "x"}) == (400, {"ok": False})
    assert saved == [GOOD] and GOOD not in str(wiz.jobs.snapshot())
    assert wiz.jobs.snapshot()["steps"]["login"]["state"] == "failed"
