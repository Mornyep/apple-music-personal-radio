"""``dj_backend = "codex"``: the DJ run by the Codex CLI. Nothing here starts a real
Codex; the command line and the reading of its output are what is tested."""

import datetime as dt
import json
import os
import subprocess
import tomllib
import types
from pathlib import Path

import pytest

from applemusic_mcp.radio import config, dj, dj_codex, dj_server, scout

DAY = dt.date(2026, 12, 4)
DRAFT = {"brief_id": "b1", "title": "t", "description": "d", "tracks": [{"id": "1", "reason": "r"}]}


def settings(**extra):
    return config.validate({**tomllib.loads(config.DEFAULT_TEXT), **extra})


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(dj_codex, "binary", lambda: "/opt/bin/codex")
    return tmp_path


def fake_codex(monkeypatch, events=(), answer=None, returncode=0, stderr="", raises=None):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs, cmd=cmd)
        if raises:
            raise raises
        seen["schema"] = json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_text())
        if answer is not None:
            Path(cmd[cmd.index("--output-last-message") + 1]).write_text(answer, encoding="utf-8")
        stdout = "\n".join(json.dumps(e) for e in events)
        return types.SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)

    monkeypatch.setattr(dj_codex.subprocess, "run", run)
    return seen


# --- config -----------------------------------------------------------------------------------


def test_claude_stays_the_default_backend():
    conf = settings()
    assert conf["dj_backend"] == "claude" and conf["dj_model"] == "sonnet"


def test_codex_does_not_inherit_a_claude_model_name():
    raw = tomllib.loads(config.DEFAULT_TEXT)
    del raw["dj_model"]
    assert config.validate({**raw, "dj_backend": "codex"})["dj_model"] == ""
    assert (
        config.validate({**raw, "dj_backend": "codex", "dj_model": "gpt-x"})["dj_model"] == "gpt-x"
    )


def test_an_unknown_backend_is_refused():
    with pytest.raises(config.ConfigError):
        settings(dj_backend="gemini")


# --- the command line -------------------------------------------------------------------------


def command(conf, tmp_path, instructions="系统提示"):
    return dj_codex.build_command(
        "/opt/bin/codex", conf, "commute", DAY,
        tmp_path / "schema.json", tmp_path / "answer.json", tmp_path / "work", instructions,
    )  # fmt: skip


def overrides(cmd) -> dict:
    """The ``-c key=value`` pairs, each value parsed as the TOML it is sent as."""
    found = {}
    for i, part in enumerate(cmd):
        if part == "-c":
            key, _, value = cmd[i + 1].partition("=")
            found[key] = tomllib.loads(f"v = {value}")["v"]
    return found


def test_command_fences_the_dj_in(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", "/somewhere")
    monkeypatch.setenv("SECRET_THING", "do-not-pass")
    cmd = command(settings(dj_backend="codex", dj_model="gpt-x"), tmp_path)
    assert cmd[:3] == ["/opt/bin/codex", "exec", "-"]
    for flag in ("--ignore-user-config", "--ephemeral", "--skip-git-repo-check", "--json"):
        assert flag in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert cmd[cmd.index("--model") + 1] == "gpt-x"
    sent = overrides(cmd)
    assert sent["approval_policy"] == "never" and sent["web_search"] == "disabled"
    assert sent["project_doc_max_bytes"] == 0
    assert sent["mcp_servers.radio.args"] == ["-m", "applemusic_mcp.radio.dj_server"]
    assert sent["mcp_servers.radio.enabled_tools"] == list(dj_server.TOOLS)
    assert sent["mcp_servers.radio.required"] is True
    env = sent["mcp_servers.radio.env"]
    assert (
        env["APPLEMUSIC_RADIO_THEME"] == "commute" and env["APPLEMUSIC_RADIO_DATE"] == "2026-12-04"
    )
    assert env["APPLEMUSIC_RADIO_DIR"] == "/somewhere" and "SECRET_THING" not in env


def test_no_model_flag_when_none_is_set(tmp_path):
    raw = tomllib.loads(config.DEFAULT_TEXT)
    del raw["dj_model"]
    assert "--model" not in command(config.validate({**raw, "dj_backend": "codex"}), tmp_path)


def test_the_system_prompt_survives_the_trip_through_toml(tmp_path):
    conf = settings(dj_backend="codex", language="ja")
    prompt = dj.system_prompt(conf)
    assert '"' in prompt or "\n" in prompt  # worth testing only if it needs escaping
    assert overrides(command(conf, tmp_path, prompt))["developer_instructions"] == prompt


# --- one run ----------------------------------------------------------------------------------


def test_a_run_returns_the_draft_and_what_it_cost(home, monkeypatch):
    monkeypatch.setenv("SECRET_THING", "do-not-pass")
    monkeypatch.setenv("CODEX_HOME", "/codex-home")
    events = [
        {"type": "thread.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "…"}},
        {"type": "turn.completed",
         "usage": {"input_tokens": 100, "cached_input_tokens": 900, "output_tokens": 70}},
    ]  # fmt: skip
    seen = fake_codex(monkeypatch, events, json.dumps(DRAFT))
    out = dj.run_headless(settings(dj_backend="codex", dj_model="gpt-x"), "commute", DAY, "请制作")
    assert out["ok"] and out["draft"] == DRAFT
    assert out["info"]["backend"] == "codex" and out["info"]["models"] == ["gpt-x"]
    assert out["info"]["input_tokens"] == 1000 and out["info"]["output_tokens"] == 70
    assert out["info"]["turns"] == 1 and out["info"]["denied_tools"] == []
    assert seen["input"] == "请制作" and seen["timeout"] == dj.RUN_TIMEOUT
    assert seen["schema"] == dj.OUTPUT_SCHEMA
    assert "SECRET_THING" not in seen["env"] and seen["env"]["CODEX_HOME"] == "/codex-home"
    assert seen["env"]["PATH"].split(os.pathsep)[0] == str(Path("/opt/bin/codex").parent)
    assert str(seen["cwd"]).endswith("dj-workdir")


def test_without_codex(home, monkeypatch):
    monkeypatch.setattr(dj_codex, "binary", lambda: None)
    out = dj.run_headless(settings(dj_backend="codex"), "commute", DAY, "p")
    assert out == {"ok": False, "code": "CODEX_NOT_FOUND", "info": {}}
    assert "CODEX_NOT_FOUND" in dj.FATAL


@pytest.mark.parametrize(
    "events, answer, returncode, stderr, raises, code",
    [
        ([], None, 0, "", subprocess.TimeoutExpired("codex", 1), "TIMEOUT"),
        ([], None, 0, "", OSError("no"), "LAUNCH_FAILED"),
        ([{"type": "error", "message": "You've hit your usage limit"}], None, 1, "", None,
         "USAGE_LIMIT"),
        ([{"type": "turn.failed", "error": {"message": "429 Too Many Requests"}}], None, 1, "",
         None, "USAGE_LIMIT"),
        ([], None, 1, "Not logged in. Run codex login", None, "NOT_LOGGED_IN"),
        ([], None, 2, "boom", None, "DJ_ERROR_2"),
        ([{"type": "turn.completed", "usage": {}}], None, 0, "", None, "NO_DRAFT"),
        ([{"type": "turn.completed", "usage": {}}], "not json", 0, "", None, "NO_DRAFT"),
        ([{"type": "turn.completed", "usage": {}}], "[1]", 0, "", None, "NO_DRAFT"),
    ],
)  # fmt: skip
def test_failures_are_codes(home, monkeypatch, events, answer, returncode, stderr, raises, code):
    fake_codex(monkeypatch, events, answer, returncode, stderr, raises)
    out = dj.run_headless(settings(dj_backend="codex"), "commute", DAY, "p")
    assert out["ok"] is False and out["code"] == code


def test_a_failed_turn_is_a_failure_even_with_exit_zero(home, monkeypatch):
    fake_codex(monkeypatch, [{"type": "turn.failed", "error": {"message": "x"}}], json.dumps(DRAFT))
    assert not dj.run_headless(settings(dj_backend="codex"), "commute", DAY, "p")["ok"]


# --- the scout needs Claude Code's web search --------------------------------------------------


def test_the_scout_sits_out_under_codex(home, monkeypatch):
    from applemusic_mcp.radio.store import Store

    monkeypatch.setattr(scout, "subjects", lambda store, day: ["某作品"])
    called = []
    monkeypatch.setattr(scout, "run_headless", lambda *a: called.append(a))
    out = scout.run(Store(), settings(dj_backend="codex"), DAY)
    assert out == {"status": "skipped_backend"} and not called
