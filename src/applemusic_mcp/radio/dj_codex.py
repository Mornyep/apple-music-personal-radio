"""The DJ run by OpenAI's Codex CLI instead of Claude Code (``dj_backend = "codex"``).

Same contract as ``dj.run_headless``: the DJ gets the briefing through the radio's
read-only MCP server and hands back a draft; nothing here writes to Apple Music.

How the run is fenced in, and where that is weaker than the Claude backend:

- ``--sandbox read-only`` with ``approval_policy = "never"``: no file edits, and a
  shell command that would need approval is refused because nobody is asked.
  Codex keeps its built-in shell tool, though — Claude Code runs with no built-in
  tools at all — so the DJ could still *read* files in the empty working folder.
- ``--ignore-user-config``: the owner's own Codex settings and MCP servers are not
  loaded; sign-in still comes from ``CODEX_HOME``.
- ``enabled_tools``: only the radio's five read tools are offered.

The flags follow the Codex documentation as of December 2026. This backend has not
been run against a real Codex yet: treat it as experimental until someone has.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from . import dj_server
from .store import default_dir

SERVER = "radio"
PASSED_ON = ("CODEX_HOME", "CODEX_API_KEY")  # where Codex finds its sign-in
# Windows will not start a program without these.
SYSTEM_ENV = ("SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "PATHEXT")


def binary() -> Optional[str]:
    chosen = os.environ.get("APPLEMUSIC_RADIO_CODEX")
    candidates = (
        [chosen]
        if chosen
        else [
            shutil.which("codex"),
            "/opt/homebrew/bin/codex",
            "/usr/local/bin/codex",
            str(Path.home() / ".local/bin/codex"),
        ]
    )
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _toml(value) -> str:
    """A value as TOML, for ``-c key=value``. JSON strings, numbers, booleans and
    arrays are valid TOML as they stand; a table needs ``=`` instead of ``:``."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k)} = {_toml(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def build_command(
    program: str, config: dict, theme_key: str, day: dt.date,
    schema_file: Path, answer_file: Path, workdir: Path, instructions: str,
) -> list:  # fmt: skip
    server_env = {
        "APPLEMUSIC_RADIO_THEME": theme_key,
        "APPLEMUSIC_RADIO_DATE": day.isoformat(),
        **{k: v for k, v in os.environ.items() if k.startswith("APPLEMUSIC_")},
    }
    settings = {
        f"mcp_servers.{SERVER}.command": sys.executable,
        f"mcp_servers.{SERVER}.args": ["-m", "applemusic_mcp.radio.dj_server"],
        f"mcp_servers.{SERVER}.env": server_env,
        f"mcp_servers.{SERVER}.enabled_tools": list(dj_server.TOOLS),
        f"mcp_servers.{SERVER}.default_tools_approval_mode": "approve",  # read tools: no asking
        f"mcp_servers.{SERVER}.required": True,  # no briefing, no run
        "approval_policy": "never",  # anything else is refused, nobody is asked
        "web_search": "disabled",
        "project_doc_max_bytes": 0,  # no AGENTS.md
        "developer_instructions": instructions,
    }
    command = [
        program, "exec", "-",  # the prompt comes on stdin
        "--ignore-user-config",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox", "read-only",
        "--cd", str(workdir),
        "--json",
        "--output-schema", str(schema_file),
        "--output-last-message", str(answer_file),
    ]  # fmt: skip
    if config.get("dj_model"):
        command += ["--model", config["dj_model"]]
    for key, value in settings.items():
        command += ["-c", f"{key}={_toml(value)}"]
    return command


def _events(stdout: str) -> list:
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except Exception:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _failure(events: list, stderr: str) -> str:
    said = " ".join(
        json.dumps(e, ensure_ascii=False)
        for e in events
        if e.get("type") in ("error", "turn.failed")
    )
    return (said + " " + (stderr or "")).lower()


def run(config: dict, theme_key: str, day: dt.date, prompt: str) -> dict:
    """One headless DJ run with Codex. Returns what ``dj.run_headless`` returns."""
    from . import dj  # here, not at the top: dj imports this module's caller

    program = binary()
    if not program:
        return {"ok": False, "code": "CODEX_NOT_FOUND", "info": {}}
    workdir = default_dir() / "dj-workdir"
    workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = {
        "HOME": str(Path.home()),
        "USER": os.environ.get("USER", ""),
        "PATH": os.pathsep.join(
            dict.fromkeys([str(Path(program).parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
        ),
        "LANG": "en_US.UTF-8",
        **{k: v for k, v in os.environ.items() if k.startswith("APPLEMUSIC_")},
        **{k: os.environ[k] for k in PASSED_ON + SYSTEM_ENV if os.environ.get(k)},
    }
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="radio-codex-") as scratch:
        schema_file, answer_file = Path(scratch) / "schema.json", Path(scratch) / "answer.json"
        schema_file.write_text(json.dumps(dj.OUTPUT_SCHEMA), encoding="utf-8")
        try:
            done = subprocess.run(
                build_command(
                    program, config, theme_key, day, schema_file, answer_file, workdir,
                    dj.system_prompt(config),
                ),
                cwd=workdir, env=env, input=prompt, capture_output=True, text=True,
                timeout=dj.RUN_TIMEOUT,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": "TIMEOUT", "info": {}}
        except Exception:
            return {"ok": False, "code": "LAUNCH_FAILED", "info": {}}
        try:
            answer = answer_file.read_text(encoding="utf-8")
        except OSError:
            answer = ""
    events = _events(done.stdout or "")
    usage = {}
    for event in events:
        if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
    info = {
        "backend": "codex",
        "models": [config["dj_model"]] if config.get("dj_model") else [],
        "turns": sum(1 for e in events if e.get("type") == "turn.completed") or None,
        "seconds": round(time.monotonic() - started, 1),
        "nominal_cost_usd": None,
        "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cached_input_tokens") or 0),
        "output_tokens": usage.get("output_tokens"),
        "denied_tools": [],
    }
    failed = any(e.get("type") in ("error", "turn.failed") for e in events)
    if done.returncode != 0 or failed:
        text = _failure(events, done.stderr)
        if "usage limit" in text or "rate limit" in text or "429" in text or "quota" in text:
            return {"ok": False, "code": "USAGE_LIMIT", "info": info}
        if "401" in text or "not logged in" in text or "login" in text or "unauthorized" in text:
            return {"ok": False, "code": "NOT_LOGGED_IN", "info": info}
        return {"ok": False, "code": f"DJ_ERROR_{done.returncode}", "info": info}
    try:
        draft = json.loads(answer)
    except Exception:
        draft = None
    if not isinstance(draft, dict):
        return {"ok": False, "code": "NO_DRAFT", "info": info}
    return {"ok": True, "draft": draft, "info": info}
