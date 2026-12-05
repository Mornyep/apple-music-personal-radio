"""``apple-music-radio setup``: the settings form, the fixed steps and the local server.
No test here starts a real command or leaves this computer."""

import json
import threading
import tomllib
import urllib.error
import urllib.request

import pytest

from applemusic_mcp.radio import config, wizard


@pytest.fixture(autouse=True)
def on_a_mac(monkeypatch):
    """These describe the Mac's steps; the other systems are in test_radio_windows.py."""
    monkeypatch.setattr(wizard.system, "name", lambda: "mac")


@pytest.fixture
def radio_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    return tmp_path / "radio"


# --- editing config.toml ----------------------------------------------------------------------


def test_set_value_replaces_a_line_and_keeps_the_comments():
    text = wizard.set_value(config.DEFAULT_TEXT, "weather", "name", "大阪")
    assert tomllib.loads(text)["weather"]["name"] == "大阪"
    assert text.count("\n") == config.DEFAULT_TEXT.count("\n")
    assert "# 读本机「日历」App" in text


def test_set_value_wakes_a_commented_line_where_it_stands():
    text = wizard.set_value(config.DEFAULT_TEXT, None, "language", "ja")
    lines = text.split("\n")
    at = lines.index('language = "ja"')
    assert lines[at - 1].startswith("# 也可以写") and '# language = "ja"' not in text
    assert tomllib.loads(text)["language"] == "ja"


def test_set_value_adds_removes_and_creates_sections():
    text = wizard.set_value(config.DEFAULT_TEXT, "themes.lunch", "tolerance", 3)
    assert tomllib.loads(text)["themes"]["lunch"]["tolerance"] == 3
    assert tomllib.loads(text)["themes"]["night"].get("tolerance") is None
    gone = wizard.set_value(text, "themes.lunch", "tolerance", None)
    assert "tolerance" not in tomllib.loads(gone)["themes"]["lunch"]
    made = wizard.set_value('mode = "trial"\n', "weather", "enabled", False)
    assert tomllib.loads(made) == {"mode": "trial", "weather": {"enabled": False}}
    top = wizard.set_value('mode = "trial"\n\n[weather]\nenabled = true\n', None, "language", "en")
    assert tomllib.loads(top)["language"] == "en" and tomllib.loads(top)["weather"]["enabled"]


def test_a_quote_in_a_name_cannot_break_the_file():
    text = wizard.apply_settings(config.DEFAULT_TEXT, {"weather": {"name": 'A"\n[x]\ny=1'}})
    assert tomllib.loads(text)["weather"]["name"] == 'A"\n[x]\ny=1' and "x" not in tomllib.loads(
        text
    )


def test_apply_settings_writes_the_form(radio_dir):
    form = {
        "language": "ja",
        "dj_backend": "codex",
        "weather": {"enabled": True, "name": "大阪", "latitude": 34.6937, "longitude": 135.5022},
        "themes": [
            {"key": "commute", "program": "朝の通勤ラジオ", "refresh": "06:45"},
            {"key": "nope", "program": "x", "refresh": "01:00"},
        ],
    }
    raw = tomllib.loads(wizard.apply_settings(config.DEFAULT_TEXT, form))
    conf = config.validate(raw)
    assert conf["language"] == "ja" and conf["dj_backend"] == "codex"
    assert "dj_model" not in raw  # "sonnet" means nothing to Codex
    assert raw["weather"] == {"enabled": True, "name": "大阪", "latitude": 34.6937,
                              "longitude": 135.5022}  # fmt: skip
    assert raw["themes"]["commute"]["refresh"] == "06:45" and "nope" not in raw["themes"]
    assert raw["themes"]["commute"]["program"] == "朝の通勤ラジオ"
    back = tomllib.loads(
        wizard.apply_settings(
            wizard.apply_settings(config.DEFAULT_TEXT, form),
            {"language": "zh-Hans", "dj_backend": "claude"},
        )
    )
    assert "language" not in back and "dj_backend" not in back and back["dj_model"] == "sonnet"


@pytest.mark.parametrize(
    "form",
    [
        {"themes": [{"key": "commute", "refresh": "25:00"}]},
        {"weather": {"latitude": "north"}},
        {"weather": {"latitude": 95}},
        {"dj_backend": "gemini"},
        {"language": "x" * 60},
    ],
)
def test_a_bad_answer_is_refused_and_nothing_is_saved(radio_dir, form):
    with pytest.raises(config.ConfigError):
        wizard.save_settings(form)
    assert not config.path().exists()


def test_saving_keeps_the_file_as_it_was_before_the_wizard(radio_dir):
    radio_dir.mkdir()
    config.path().write_text(config.DEFAULT_TEXT.replace("东京", "札幌"), encoding="utf-8")
    wizard.save_settings({"language": "en"})
    wizard.save_settings({"language": "ko"})
    kept = config.path().with_name("config.toml.before-setup").read_text(encoding="utf-8")
    assert "札幌" in kept and "language = " not in kept.replace('# language = "ja"', "")
    assert wizard.settings_of()["language"] == "ko"
    assert wizard.settings_of()["weather"]["name"] == "札幌"


def test_settings_of_does_not_create_the_file(radio_dir):
    seen = wizard.settings_of()
    assert seen["exists"] is False and seen["language"] == "zh-Hans" and seen["mode"] == "trial"
    assert [t["key"] for t in seen["themes"]] == ["commute", "lunch", "night", "special"]
    assert not config.path().exists()


# --- the place search -------------------------------------------------------------------------


def test_geocode_asks_only_for_the_name_and_shapes_the_answer():
    asked = []

    def fetch(url):
        asked.append(url)
        return {"results": [
            {"name": "Osaka", "admin1": "Osaka", "country": "Japan",
             "latitude": 34.69374, "longitude": 135.50218},
            {"name": "broken"},
        ]}  # fmt: skip

    found = wizard.geocode(" Osaka ", "ja-JP", fetch)
    assert found == [{"name": "Osaka", "region": "Osaka, Japan", "latitude": 34.6937,
                      "longitude": 135.5022}]  # fmt: skip
    assert asked[0].startswith(wizard.GEOCODE_URL + "?name=Osaka&") and "language=ja" in asked[0]
    assert wizard.geocode("x", fetch=fetch) == [] and len(asked) == 1


def test_geocode_failure_is_an_empty_list():
    def fetch(url):
        raise OSError("offline")

    assert wizard.geocode("Osaka", fetch=fetch) == []


# --- steps ------------------------------------------------------------------------------------


def test_steps_are_the_commands_of_the_readme(radio_dir):
    plan = wizard.steps()
    assert plan["login"] == [["login"]]
    assert plan["import"] == [["collect"], ["sync", "--backfill"]]
    assert plan["trial"] == [["edition", "commute"]]
    assert plan["live"][:2] == [["setup-playlists"], ["mode", "live"]]
    assert plan["stop"][-1] == ["mode", "trial"]


def jobs_with(codes, ran):
    def runner(args, note):
        ran.append(args)
        note("line from " + args[0])
        return codes.get(args[0], 0)

    return wizard.Jobs(runner=runner, plan=wizard.steps)


def test_a_step_runs_its_commands_in_order_and_stops_at_a_failure(radio_dir):
    ran = []
    jobs = jobs_with({"mode": 3}, ran)
    assert jobs.start("live") == {"ok": False, "error": "needs_confirm"} and not ran
    assert jobs.start("live", confirm=True) == {"ok": True}
    jobs.thread.join(5)
    assert ran == [["setup-playlists"], ["mode", "live"]]
    shot = jobs.snapshot()
    assert shot["running"] is None and shot["steps"]["live"]["state"] == "failed"
    assert shot["steps"]["live"]["log"][-1] == "(exit 3)"
    assert "$ apple-music-radio setup-playlists" in shot["steps"]["live"]["log"]


def test_only_known_steps_and_one_at_a_time(radio_dir):
    gate, ran = threading.Event(), []

    def runner(args, note):
        ran.append(args)
        gate.wait(5)
        return 0

    jobs = wizard.Jobs(runner=runner)
    assert jobs.start("rm -rf") == {"ok": False, "error": "unknown_step"}
    assert jobs.start("login") == {"ok": True}
    assert jobs.start("import") == {"ok": False, "error": "busy"}
    gate.set()
    jobs.thread.join(5)
    assert jobs.snapshot()["steps"]["login"]["state"] == "done" and ran == [["login"]]


# --- the server -------------------------------------------------------------------------------


@pytest.fixture
def served(radio_dir):
    ran = []
    server, wiz, url = wizard.start(0, wizard.Wizard(jobs=jobs_with({}, ran), token="tok"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"base": url.split("/?")[0], "url": url, "ran": ran, "wizard": wiz}
    server.shutdown()
    server.server_close()


def call(served, path, body=None, token="tok", host=None):
    headers = {"X-Setup-Token": token} if token else {}
    if host:
        headers["Host"] = host
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(served["base"] + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, reply.read().decode("utf-8"), dict(reply.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8"), dict(exc.headers)


def test_the_page_needs_the_token_in_its_address(served):
    status, body, headers = call(served, "/?t=tok", token=None)
    assert status == 200 and "<!doctype html>" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert call(served, "/", token=None)[0] == 403
    assert call(served, "/?t=wrong", token=None)[0] == 403


def test_the_api_refuses_strangers(served):
    assert call(served, "/api/state", token=None)[0] == 403
    assert call(served, "/api/state", token="nope")[0] == 403
    assert call(served, "/api/state", host="evil.example:80")[0] == 403
    assert call(served, "/api/run", {"step": "login"}, token=None)[0] == 403
    assert served["ran"] == []
    assert call(served, "/api/nothing")[0] == 404


def test_state_settings_and_run_over_http(served):
    status, body, _ = call(served, "/api/state")
    state = json.loads(body)
    assert status == 200 and state["settings"]["exists"] is False and state["running"] is None
    assert {c["id"] for c in state["checks"]} == {"os", "python", "claude", "codex", "dj"}
    status, body, _ = call(
        served, "/api/settings", {"language": "en", "weather": {"name": "Leeds"}}
    )
    assert status == 200 and json.loads(body)["settings"]["language"] == "en"
    assert config.load()["weather"]["name"] == "Leeds"
    status, body, _ = call(
        served, "/api/settings", {"themes": [{"key": "night", "refresh": "9pm"}]}
    )
    assert status == 400 and json.loads(body)["ok"] is False
    assert call(served, "/api/run", {"step": "live"})[0] == 409 and served["ran"] == []
    assert call(served, "/api/run", {"step": "trial"})[0] == 200
    served["wizard"].jobs.thread.join(5)
    assert served["ran"] == [["edition", "commute"]]


def test_the_page_has_every_string_in_every_language():
    import re

    from applemusic_mcp.radio import wizard_page

    blocks = re.split(
        r'\n  (?:"?[\w-]+"?): \{\n', wizard_page.PAGE.split("const T = {")[1].split("\n};")[0]
    )
    keys = [set(re.findall(r"(?:^|[\s,])(\w+): \"", block)) for block in blocks[1:]]
    assert len(keys) == 5 and all(k == keys[0] for k in keys) and len(keys[0]) > 40
    used = set(re.findall(r'data-t="(\w+)"', wizard_page.PAGE))
    assert used <= keys[0]
