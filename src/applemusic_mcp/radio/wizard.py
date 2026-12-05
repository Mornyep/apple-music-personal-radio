"""``apple-music-radio setup``: a page in the browser that walks through setting up.

A small web server on this computer only (127.0.0.1). The page fills in the few
settings a newcomer needs and then runs the same commands the README lists, one
step at a time, showing what each one printed.

What keeps it safe:

- it listens on 127.0.0.1 only and checks the ``Host`` header (DNS rebinding);
- every request must carry a token that exists only in the URL this process opened;
- the page cannot name a command: it names a *step*, and the commands of each step
  are fixed in ``steps()``;
- the step that changes the Apple Music account runs only with ``confirm`` set.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import tomllib
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

from .. import auth
from . import config, dj, dj_codex, system, wizard_page

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
LOG_LINES = 400  # of one step's output kept for the page
CLAUDE_MODELS = {"sonnet", "opus", "haiku"}
LANGUAGES = ("zh-Hans", "ja", "en", "zh-Hant", "ko")


# --- config.toml, edited line by line so that the comments stay ---------------------------------


def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)


def _section_span(lines: list, section: Optional[str]) -> tuple:
    """Lines ``[start, end)`` that belong to ``[section]`` (None: before any header).
    ``start`` is the first line after the header; (None, None) if there is no such section."""
    header = re.compile(r"^\s*\[\[?[^\]]+\]\]?\s*(#.*)?$")
    if section is None:
        start = 0
    else:
        wanted = re.compile(r"^\s*\[" + re.escape(section) + r"\]\s*(#.*)?$")
        found = next((i for i, line in enumerate(lines) if wanted.match(line)), None)
        if found is None:
            return None, None
        start = found + 1
    end = next((i for i in range(start, len(lines)) if header.match(lines[i])), len(lines))
    return start, end


def set_value(text: str, section: Optional[str], key: str, value) -> str:
    """``key = value`` in ``[section]`` of this TOML text. ``value`` None removes the
    line. A commented-out ``# key = …`` is replaced where it stands, so that the
    explanation above it stays next to it."""
    lines = text.split("\n")
    start, end = _section_span(lines, section)
    if start is None:
        if value is None:
            return text
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join(lines + ["", f"[{section}]", f"{key} = {_toml(value)}", ""])
    live = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    dormant = re.compile(r"^\s*#\s*" + re.escape(key) + r"\s*=")
    at = next((i for i in range(start, end) if live.match(lines[i])), None)
    if value is None:
        if at is not None:
            del lines[at]
        return "\n".join(lines)
    new = f"{key} = {_toml(value)}"
    if at is None:
        at = next((i for i in range(start, end) if dormant.match(lines[i])), None)
    if at is not None:
        lines[at] = new
        return "\n".join(lines)
    where = end  # after the section's last line that is not blank
    while where > start and not lines[where - 1].strip():
        where -= 1
    if section is None:  # top-level keys: after the last one there is
        top = [i for i in range(start, end) if re.match(r"^\s*[\w-]+\s*=", lines[i])]
        where = top[-1] + 1 if top else 0
    lines.insert(where, new)
    return "\n".join(lines)


def settings_of(file: Optional[Path] = None) -> dict:
    """What the form shows: the file as it is, or the defaults if there is none yet."""
    file = Path(file) if file else config.path()
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
        conf = config.validate(raw)
        exists = True
    except (OSError, tomllib.TOMLDecodeError, config.ConfigError):
        exists = file.exists()
        conf = config.validate(tomllib.loads(config.DEFAULT_TEXT))
    weather = conf.get("weather") or {}
    return {
        "exists": exists,
        "mode": conf["mode"],
        "language": conf.get("language") or dj.DEFAULT_LANGUAGE,
        "dj_backend": conf["dj_backend"],
        "weather": {
            "enabled": bool(weather.get("enabled")),
            "name": weather.get("name", ""),
            "latitude": weather.get("latitude"),
            "longitude": weather.get("longitude"),
        },
        "themes": [
            {
                "key": key,
                "program": theme["program"],
                "refresh": theme["refresh"],
                "occasions_only": bool(theme.get("occasions_only")),
            }
            for key, theme in conf["themes"].items()
        ],
    }


def apply_settings(text: str, form: dict) -> str:
    """The TOML text with the form's answers written in. Raises ConfigError if the
    result would not be a valid configuration; nothing is saved here."""
    current = tomllib.loads(text)
    language = str(form.get("language") or "").strip()
    if language:
        default = language.lower() in dj._DEFAULT_LANGUAGE_ALIASES
        text = set_value(text, None, "language", None if default else language)
    backend = form.get("dj_backend")
    if backend:
        if backend not in config.DJ_BACKENDS:
            raise config.ConfigError("dj_backend must be one of: " + ", ".join(config.DJ_BACKENDS))
        text = set_value(text, None, "dj_backend", None if backend == "claude" else backend)
        model = str(current.get("dj_model", ""))
        if backend == "codex" and model in CLAUDE_MODELS:
            text = set_value(text, None, "dj_model", None)  # Codex does not know that name
        if backend == "claude" and "dj_model" not in current:
            text = set_value(text, None, "dj_model", "sonnet")
    weather = form.get("weather")
    if isinstance(weather, dict):
        if "enabled" in weather:
            text = set_value(text, "weather", "enabled", bool(weather["enabled"]))
        if str(weather.get("name") or "").strip():
            text = set_value(text, "weather", "name", str(weather["name"]).strip()[:60])
        for side, limit in (("latitude", 90), ("longitude", 180)):
            if weather.get(side) not in (None, ""):
                try:
                    number = round(float(weather[side]), 4)
                except (TypeError, ValueError):
                    raise config.ConfigError(f"{side} must be a number") from None
                if not -limit <= number <= limit:
                    raise config.ConfigError(f"{side} is out of range")
                text = set_value(text, "weather", side, number)
    for theme in form.get("themes") or []:
        key = str(theme.get("key") or "")
        if key not in (current.get("themes") or {}):
            continue  # the form edits the shows there are; it does not add any
        if str(theme.get("refresh") or "").strip():
            text = set_value(text, f"themes.{key}", "refresh", str(theme["refresh"]).strip())
        if str(theme.get("program") or "").strip():
            text = set_value(text, f"themes.{key}", "program", str(theme["program"]).strip()[:40])
    try:
        config.validate(tomllib.loads(text))
    except tomllib.TOMLDecodeError:
        raise config.ConfigError("the settings could not be written as valid TOML") from None
    return text


def save_settings(form: dict, file: Optional[Path] = None) -> dict:
    file = Path(file) if file else config.path()
    if file.exists():
        text = file.read_text(encoding="utf-8")
        backup = file.with_name(file.name + ".before-setup")
        if not backup.exists():  # the file as it was before the wizard first touched it
            backup.write_text(text, encoding="utf-8")
    else:
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        text = config.DEFAULT_TEXT
    file.write_text(apply_settings(text, form), encoding="utf-8")
    return settings_of(file)


# --- what is on this computer --------------------------------------------------------------------


def checks() -> list:
    where = system.name()
    mac = where == "mac"
    claude, codex = dj.claude_binary(), dj_codex.binary()
    return [
        {
            "id": "os",
            "ok": mac,
            "level": {"mac": "ok", "windows": "win"}.get(where, "warn"),
            "detail": sys.platform,
        },
        {
            "id": "python",
            "ok": sys.version_info >= (3, 11),
            "level": "ok" if sys.version_info >= (3, 11) else "bad",
            "detail": ".".join(map(str, sys.version_info[:3])),
        },
        {"id": "claude", "ok": bool(claude), "level": "ok" if claude else "info", "detail": ""},
        {"id": "codex", "ok": bool(codex), "level": "ok" if codex else "info", "detail": ""},
        {
            "id": "dj",
            "ok": bool(claude or codex),
            "level": "ok" if (claude or codex) else "bad",
            "detail": "",
        },
    ]


def geocode(query: str, language: str = "en", fetch: Optional[Callable] = None) -> list:
    """Places with this name and their coordinates (Open-Meteo, the service the
    weather comes from). Only the name typed into the box is sent."""
    query = query.strip()[:60]
    if len(query) < 2:
        return []
    url = GEOCODE_URL + "?" + urllib.parse.urlencode(
        {"name": query, "count": 6, "language": language[:2].lower() or "en", "format": "json"}
    )  # fmt: skip
    if fetch is None:

        def fetch(address):
            with urllib.request.urlopen(address, timeout=8) as reply:  # noqa: S310 (fixed https host)
                return json.loads(reply.read().decode("utf-8"))

    try:
        found = (fetch(url) or {}).get("results") or []
    except Exception:
        return []
    return [
        {
            "name": str(p.get("name", "")),
            "region": ", ".join(str(p[k]) for k in ("admin1", "country") if p.get(k)),
            "latitude": round(float(p["latitude"]), 4),
            "longitude": round(float(p["longitude"]), 4),
        }
        for p in found
        if isinstance(p, dict) and "latitude" in p and "longitude" in p
    ]


# --- signing in without Safari -------------------------------------------------------------------

TOKEN = re.compile(r"[A-Za-z0-9+/=_.%-]{40,4096}")


def save_token(text: str) -> bool:
    """Keep a pasted ``media-user-token`` where the radio keeps its sign-in (the
    system's credential store). Refuses anything that does not look like one; the
    token itself is never printed or logged."""
    token = "".join(str(text or "").split()).strip("\"'")
    if not TOKEN.fullmatch(token):
        return False
    auth.save_user_token(token)
    return True


PASTE_HELP = """\
Sign in at https://music.apple.com in your browser. Then open the developer tools
(F12), go to Application (Chrome, Edge) or Storage (Firefox) > Cookies >
https://music.apple.com, and copy the value of "media-user-token".
"""


def login_by_paste(read: Optional[Callable] = None) -> int:
    """``apple-music-radio login --paste``: the way to sign in where there is no Safari."""
    print(PASTE_HELP)
    if read is None:
        if sys.stdin.isatty():
            import getpass

            read = lambda: getpass.getpass("media-user-token (hidden): ")  # noqa: E731
        else:
            read = sys.stdin.readline
    if save_token(read()):
        print("Saved. Next: apple-music-radio sync --backfill")
        return 0
    print("That does not look like a media-user-token. Nothing was saved.", file=sys.stderr)
    return 1


# --- steps: fixed commands, run one at a time ----------------------------------------------------


def first_show(file: Optional[Path] = None) -> str:
    shows = [t["key"] for t in settings_of(file)["themes"] if not t["occasions_only"]]
    return shows[0] if shows else "commute"


def steps(file: Optional[Path] = None) -> dict:
    """The commands of each step, as arguments to ``apple-music-radio``."""
    mac = system.name() == "mac"
    return {
        **({"login": [["login"]]} if mac else {}),  # elsewhere the token is pasted
        "import": [["collect"], ["sync", "--backfill"]] if mac else [["sync", "--backfill"]],
        "trial": [["edition", first_show(file)]],
        "live": [
            ["setup-playlists"],
            ["mode", "live"],
            ["agent", "install", "--name", "tick"],
            ["agent", "install", "--name", "dj"],
        ],
        "stop": [
            ["agent", "uninstall", "--name", "dj"],
            ["agent", "uninstall", "--name", "tick"],
            ["mode", "trial"],
        ],
    }


NEEDS_CONFIRM = {"live"}  # these change the Apple Music account


def run_command(args: list, on_line: Callable) -> int:
    """One ``apple-music-radio`` command; every line it prints goes to ``on_line``."""
    process = subprocess.Popen(
        [sys.executable, "-m", "applemusic_mcp.radio.cli", *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )  # fmt: skip
    for line in process.stdout:
        on_line(line.rstrip("\n"))
    return process.wait()


class Jobs:
    """At most one step running; what each step last did."""

    def __init__(self, runner: Callable = run_command, plan: Callable = steps):
        self.runner, self.plan = runner, plan
        self.lock = threading.Lock()
        self.running: Optional[str] = None
        self.results: dict = {}
        self.thread: Optional[threading.Thread] = None

    def start(self, step: str, confirm: bool = False) -> dict:
        plan = self.plan()
        if step not in plan:
            return {"ok": False, "error": "unknown_step"}
        if step in NEEDS_CONFIRM and not confirm:
            return {"ok": False, "error": "needs_confirm"}
        with self.lock:
            if self.running:
                return {"ok": False, "error": "busy"}
            self.running = step
            self.results[step] = {"state": "running", "log": [], "command": ""}
        self.thread = threading.Thread(target=self._work, args=(step, plan[step]), daemon=True)
        self.thread.start()
        return {"ok": True}

    def _work(self, step: str, commands: list) -> None:
        result = self.results[step]

        def note(line: str) -> None:
            with self.lock:
                result["log"].append(line[:500])
                del result["log"][:-LOG_LINES]

        state = "done"
        try:
            for args in commands:
                with self.lock:
                    result["command"] = " ".join(args)
                note("$ apple-music-radio " + " ".join(args))
                code = self.runner(args, note)
                if code != 0:
                    note(f"(exit {code})")
                    state = "failed"
                    break
        except Exception as exc:
            note(f"({type(exc).__name__})")
            state = "failed"
        with self.lock:
            result["state"] = state
            self.running = None

    def record(self, step: str, state: str, line: str) -> None:
        """A step that was done without a command (the pasted sign-in)."""
        with self.lock:
            self.results[step] = {"state": state, "log": [line], "command": ""}

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "running": self.running,
                "steps": {k: {**v, "log": list(v["log"])} for k, v in self.results.items()},
            }


# --- the server ----------------------------------------------------------------------------------


class Wizard:
    def __init__(self, jobs: Optional[Jobs] = None, token: Optional[str] = None):
        self.jobs = jobs or Jobs()
        self.token = token or secrets.token_urlsafe(24)

    def state(self) -> dict:
        return {
            "platform": system.name(),
            "checks": checks(),
            "settings": settings_of(),
            "config_path": str(config.path()),
            "trial_show": first_show(),
            "languages": list(LANGUAGES),
            **self.jobs.snapshot(),
        }

    def handle(self, method: str, target: str, body: dict) -> tuple:
        """(status, json) for an API call the token and host of which are already checked."""
        url = urllib.parse.urlsplit(target)
        query = urllib.parse.parse_qs(url.query)
        if method == "GET" and url.path == "/api/state":
            return 200, self.state()
        if method == "GET" and url.path == "/api/geocode":
            name = (query.get("q") or [""])[0]
            return 200, {"places": geocode(name, (query.get("lang") or ["en"])[0])}
        if method == "POST" and url.path == "/api/settings":
            try:
                return 200, {"ok": True, "settings": save_settings(body)}
            except config.ConfigError as exc:
                return 400, {"ok": False, "error": str(exc)}
        if method == "POST" and url.path == "/api/token":
            saved = save_token(body.get("token"))
            self.jobs.record("login", "done" if saved else "failed", "saved" if saved else "")
            return (200 if saved else 400), {"ok": saved}
        if method == "POST" and url.path == "/api/run":
            started = self.jobs.start(str(body.get("step") or ""), bool(body.get("confirm")))
            return (200 if started["ok"] else 409), started
        return 404, {"ok": False, "error": "not_found"}


def make_handler(wizard: Wizard, port_of: Callable):
    class Handler(BaseHTTPRequestHandler):
        server_version = "radio-setup"

        def log_message(self, *args) -> None:  # nothing on the terminal for every poll
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")  # fmt: skip

        def _local(self) -> bool:
            port = port_of()
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _trusted(self) -> bool:
            sent = self.headers.get("X-Setup-Token", "")
            return self._local() and secrets.compare_digest(sent, wizard.token)

        def do_GET(self) -> None:  # noqa: N802
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/":
                given = (urllib.parse.parse_qs(url.query).get("t") or [""])[0]
                if not self._local() or not secrets.compare_digest(given, wizard.token):
                    return self._send(403, b"Open the address the setup command printed.\n",
                                      "text/plain; charset=utf-8")  # fmt: skip
                return self._send(200, wizard_page.PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if not self._trusted():
                return self._json(403, {"ok": False, "error": "forbidden"})
            self._json(*wizard.handle("GET", self.path, {}))

        def do_POST(self) -> None:  # noqa: N802
            if not self._trusted():
                return self._json(403, {"ok": False, "error": "forbidden"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(size, 65536)) or b"{}")
            except Exception:
                return self._json(400, {"ok": False, "error": "bad_json"})
            if not isinstance(body, dict):
                return self._json(400, {"ok": False, "error": "bad_json"})
            self._json(*wizard.handle("POST", self.path, body))

    return Handler


def start(port: int = 0, wizard: Optional[Wizard] = None) -> tuple:
    """Start listening; returns (server, wizard, url). The caller serves and closes."""
    wizard = wizard or Wizard()
    holder: dict = {}
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(wizard, lambda: holder["port"]))
    server.daemon_threads = True
    holder["port"] = server.server_address[1]
    return server, wizard, f"http://127.0.0.1:{holder['port']}/?t={wizard.token}"


def serve(port: int = 0, open_browser: bool = True) -> int:
    try:
        server, _, url = start(port)
    except OSError:
        print(f"Port {port} is in use. Leave out --port to pick a free one.", file=sys.stderr)
        return 1
    print("Setup runs in your browser. If it did not open by itself, go to:")
    print(f"  {url}")
    print("Press Ctrl+C here when you are done.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
