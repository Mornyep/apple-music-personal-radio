import asyncio
import datetime as dt
import json
import subprocess
import sys
import types

import pytest
import tomllib

from applemusic_mcp.radio import brief, config, dj, dj_server, editions, feedback, focus, report
from applemusic_mcp.radio.store import Store
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import (
    NOW,
    FakeAccount,
    FakeClient,
    add_track,
    catalog_song,
    set_storefront,
)

DAY = dt.date(2026, 11, 10)
FACTS = {
    "date": "2026-11-10",
    "weekday": 1,
    "weekday_zh": "周二",
    "is_weekend": False,
    "occasions": [],
    "upcoming": [],
}


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(
        brief, "day_facts", lambda day, anniversaries=(): dict(FACTS, date=day.isoformat())
    )
    monkeypatch.setattr(
        brief, "weather_for", lambda store, config, day: {"summary": "晴", "place": "东京"}
    )
    s = Store()
    with s.tx() as db:
        for i in range(1, 61):
            add_track(db, i, plays=5 + i, last_played="2026-11-05T00:00:00Z")
    set_storefront(s)
    return s


def catalog_client():
    return FakeClient(
        {
            "/v1/catalog/jp/songs": lambda p: {
                "data": [
                    catalog_song(i) for i in p["ids"].split(",") if i.isdigit() and int(i) < 1000
                ]
            }
        }
    )


def draft(ids=None, title="雨停之后的第一班车", description="周二，雨是半夜停的，路面还没干。"):
    ids = ids if ids is not None else [str(i) for i in range(1, 21)]
    return {
        "title": title,
        "description": description,
        "tracks": [{"id": i, "reason": f"理由{i}"} for i in ids],
    }


def runner_of(*results):
    """A DJ that answers with these results in turn. Like a DJ that read its
    briefing, it hands back the edition's brief_id — unless a draft carries one
    of its own (a DJ that worked blind)."""
    queue, prompts = list(results), []

    def run(config, theme_key, day, prompt):
        prompts.append(prompt)
        result = queue.pop(0)
        if result.get("ok") and "brief_id" not in result["draft"]:
            result = {
                **result,
                "draft": {**result["draft"], "brief_id": brief.brief_id(theme_key, day)},
            }
        return result

    run.prompts = prompts
    return run


OK_INFO = {
    "models": ["claude-sonnet-5-5"],
    "turns": 5,
    "seconds": 40.0,
    "input_tokens": 30000,
    "output_tokens": 900,
}


# --- the command line that starts the DJ ----------------------------------------------------------


def test_command_gives_the_dj_read_tools_only_and_no_way_to_be_asked(settings):
    cmd = dj.build_command("/bin/claude", settings, "commute", DAY, "请制作…")
    assert cmd[:3] == ["/bin/claude", "-p", "请制作…"]
    option = lambda name: cmd[cmd.index(name) + 1]  # noqa: E731
    assert (
        "--restricted" in cmd and "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    )
    assert option("--tools") == "" and option("--permission-prompts") == "none"
    assert option("--model") == "sonnet" and option("--output-format") == "json"
    assert option("--allowedTools").split(",") == [
        "mcp__radio__radio_brief",
        "mcp__radio__radio_library",
        "mcp__radio__radio_search",
        "mcp__radio__radio_tracks",
        "mcp__radio__radio_check",
    ]
    servers = json.loads(option("--mcp-config"))["mcpServers"]
    assert list(servers) == ["radio"] and servers["radio"]["args"] == [
        "-m",
        "applemusic_mcp.radio.dj_server",
    ]
    assert servers["radio"]["env"]["APPLEMUSIC_RADIO_THEME"] == "commute"
    assert servers["radio"]["env"]["APPLEMUSIC_RADIO_DATE"] == "2026-11-10"
    assert json.loads(option("--json-schema"))["required"] == [
        "brief_id",
        "title",
        "description",
        "tracks",
    ]
    assert "不像机器写的" in option("--system-prompt")
    assert not any("token" in part.lower() for part in cmd)


def test_dj_server_offers_only_its_listed_read_only_tools():
    tools = asyncio.run(dj_server.mcp.list_tools())
    assert sorted(t.name for t in tools) == sorted(dj_server.TOOLS)
    assert all(
        t.annotations.readOnlyHint is True and t.annotations.destructiveHint is False for t in tools
    )
    source = open(dj_server.__file__, encoding="utf-8").read()
    assert "AccountWriter" not in source and "editions.publish" not in source


# --- one headless run ---------------------------------------------------------------------------------


def fake_process(monkeypatch, stdout="", returncode=0, raises=None):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        if raises:
            raise raises
        return types.SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)

    monkeypatch.setattr(dj, "claude_binary", lambda: "/bin/claude")
    monkeypatch.setattr(dj.subprocess, "run", run)
    return seen


def test_run_headless_success_and_environment(store, settings, monkeypatch):
    monkeypatch.setenv("SECRET_THING", "do-not-pass")
    body = {
        "is_error": False,
        "structured_output": draft(),
        "num_turns": 6,
        "duration_ms": 41000,
        "total_cost_usd": 0.21,
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 800},
        "modelUsage": {"claude-sonnet-5-5": {}},
        "permission_denials": [{"tool_name": "Bash"}],
    }
    seen = fake_process(monkeypatch, json.dumps(body))
    out = dj.run_headless(settings, "commute", DAY, "p")
    assert out["ok"] and out["draft"]["title"] == "雨停之后的第一班车"
    assert out["info"] == {
        "models": ["claude-sonnet-5-5"],
        "turns": 6,
        "seconds": 41.0,
        "nominal_cost_usd": 0.21,
        "input_tokens": 100,
        "output_tokens": 800,
        "denied_tools": ["Bash"],
    }
    assert (
        "SECRET_THING" not in seen["env"] and seen["env"]["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin"
    )
    assert seen["stdin"] == subprocess.DEVNULL and seen["timeout"] == dj.RUN_TIMEOUT
    assert str(seen["cwd"]).endswith("dj-workdir")


@pytest.mark.parametrize(
    "stdout, returncode, raises, code",
    [
        (
            json.dumps({"is_error": True, "api_error_status": 429, "result": "x"}),
            1,
            None,
            "USAGE_LIMIT",
        ),
        (json.dumps({"is_error": True, "result": "Please run /login"}), 1, None, "NOT_LOGGED_IN"),
        (
            json.dumps({"is_error": True, "api_error_status": 529, "result": "overloaded"}),
            1,
            None,
            "DJ_ERROR_529",
        ),
        (json.dumps({"is_error": False, "result": "just text"}), 0, None, "NO_DRAFT"),
        ("not json", 2, None, "BAD_OUTPUT_EXIT_2"),
        ("", 0, subprocess.TimeoutExpired("claude", 1), "TIMEOUT"),
        ("", 0, OSError("boom"), "LAUNCH_FAILED"),
    ],
)
def test_run_headless_failures_are_codes(
    store, settings, monkeypatch, stdout, returncode, raises, code
):
    fake_process(monkeypatch, stdout, returncode, raises)
    assert dj.run_headless(settings, "commute", DAY, "p")["code"] == code


def test_run_headless_without_claude(store, settings, monkeypatch):
    monkeypatch.setattr(dj, "claude_binary", lambda: None)
    assert dj.run_headless(settings, "commute", DAY, "p") == {
        "ok": False,
        "code": "CLAUDE_NOT_FOUND",
        "info": {},
    }


# --- accepting a draft ---------------------------------------------------------------------------------


def test_draft_problems():
    assert dj.draft_problems(draft()) == []
    assert len(dj.draft_problems(draft(title="", description=""))) == 2
    assert dj.draft_problems(draft(title="通勤电台｜重复节目名"))
    assert dj.draft_problems(draft(title="字" * 21)) and dj.draft_problems(
        draft(description="字" * 91)
    )
    assert dj.draft_problems(draft(), recent_titles=["雨停之后的第一班车"]) == [
        "title 和最近某一期重复了"
    ]
    assert dj.draft_problems({"title": "t", "description": "d", "tracks": [{"reason": "no id"}]})


def test_accepted_draft_is_stored_as_a_trial_edition(store, settings):
    out = dj.produce(
        store,
        settings,
        "commute",
        DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}),
        client=catalog_client(),
    )
    assert out == {"status": "accepted", "edition_id": 1, "attempt": 1}
    edition = editions.get(store, 1)
    assert (edition["status"], edition["origin"], edition["title"]) == (
        "trial",
        "dj",
        "雨停之后的第一班车",
    )
    assert (
        edition["track_ids"] == [str(i) for i in range(1, 21)]
        and edition["reasons"]["3"] == "理由3"
    )
    assert (
        edition["context"]["weather"]["summary"] == "晴"
        and edition["context"]["day"]["weekday_zh"] == "周二"
    )
    assert edition["run_info"]["turns"] == 5 and edition["run_info"]["attempt"] == 1
    assert edition["run_info"]["minutes"] == 60.0
    with store.read() as db:
        assert [r[0] for r in db.execute("SELECT outcome FROM dj_runs")] == ["accepted"]


def test_rejected_draft_goes_back_once_with_the_reasons(store, settings):
    feedback.block(store, {"catalog_id": "5", "name": "Song 5", "artist": "Artist"})
    bad = draft(ids=[str(i) for i in range(1, 21)])  # contains the blocked song 5
    good = draft(ids=[str(i) for i in range(6, 26)])
    runner = runner_of(
        {"ok": True, "draft": bad, "info": OK_INFO}, {"ok": True, "draft": good, "info": OK_INFO}
    )
    out = dj.produce(store, settings, "commute", DAY, runner=runner, client=catalog_client())
    assert out["status"] == "accepted" and out["attempt"] == 2
    assert (
        "上一稿没有通过检查" in runner.prompts[1]
        and "BLOCKED" in runner.prompts[1]
        and "5" in runner.prompts[1]
    )
    with store.read() as db:
        assert [r[0] for r in db.execute("SELECT outcome FROM dj_runs ORDER BY id")] == [
            "rejected",
            "accepted",
        ]


def test_two_bad_drafts_fail_and_store_nothing(store, settings):
    too_few = draft(ids=["1", "2"])
    runner = runner_of(
        {"ok": True, "draft": too_few, "info": OK_INFO},
        {"ok": True, "draft": too_few, "info": OK_INFO},
    )
    assert dj.produce(store, settings, "commute", DAY, runner=runner, client=catalog_client()) == {
        "status": "failed",
        "code": "REJECTED",
    }
    assert editions.latest(store, "commute") is None


def test_failed_run_is_retried_once_after_a_pause_but_not_when_hopeless(store, settings):
    pauses = []
    runner = runner_of(
        {"ok": False, "code": "TIMEOUT", "info": {}},
        {"ok": True, "draft": draft(), "info": OK_INFO},
    )
    out = dj.produce(
        store, settings, "commute", DAY, runner=runner, client=catalog_client(), pause=pauses.append
    )
    assert out["status"] == "accepted" and pauses == [dj.RETRY_PAUSE]
    runner = runner_of({"ok": False, "code": "USAGE_LIMIT", "info": {}})
    out = dj.produce(
        store, settings, "lunch", DAY, runner=runner, client=catalog_client(), pause=pauses.append
    )
    assert (
        out == {"status": "failed", "code": "USAGE_LIMIT"}
        and len(runner.prompts) == 1
        and len(pauses) == 1
    )


def test_draft_cannot_be_accepted_when_the_songs_cannot_be_verified(store, settings):
    broken = FakeClient({"/v1/catalog/jp/songs": WebError("SESSION_EXPIRED")})
    runner = runner_of({"ok": True, "draft": draft(), "info": OK_INFO})
    assert dj.produce(store, settings, "commute", DAY, runner=runner, client=broken) == {
        "status": "failed",
        "code": "CHECK_SESSION_EXPIRED",
    }
    assert editions.latest(store, "commute") is None


# --- what is due ----------------------------------------------------------------------------------------


def at(text):
    return dt.datetime.fromisoformat(text)


def test_due_follows_refresh_time_and_window(store, settings):
    assert dj.due(store, settings, at("2026-11-10T06:59")) == []
    assert dj.due(store, settings, at("2026-11-10T07:00")) == [("commute", DAY)]
    assert dj.due(store, settings, at("2026-11-10T12:00")) == [("commute", DAY), ("lunch", DAY)]
    assert dj.due(store, settings, at("2026-11-10T13:00")) == [
        ("lunch", DAY)
    ]  # too late for the morning show
    assert dj.due(store, settings, at("2026-11-10T22:00")) == [("night", DAY)]
    assert dj.due(store, settings, at("2026-11-11T02:00")) == [
        ("night", DAY)
    ]  # still last night's edition
    assert dj.due(store, settings, at("2026-11-11T03:30")) == []
    editions.record(
        store,
        theme="commute",
        day="2026-11-10",
        origin="dj",
        status="trial",
        title="t",
        description="d",
        track_ids=["1"],
    )
    assert dj.due(store, settings, at("2026-11-10T07:05")) == []  # one per day


def test_special_show_runs_only_on_a_new_occasion(store, settings, monkeypatch):
    occasion = {"key": "cn_mid_autumn", "name": "中秋", "kind": "cn_festival"}
    term = {"key": "term_x", "name": "霜降", "kind": "solar_term"}
    facts = {"occasions": [term]}
    monkeypatch.setattr(brief, "day_facts", lambda day, anniversaries=(): dict(FACTS, **facts))
    assert (
        dj.due(store, settings, at("2026-11-10T06:40")) == []
    )  # a solar term alone is not special
    facts["occasions"] = [occasion]
    assert dj.due(store, settings, at("2026-11-10T06:40")) == [("special", DAY)]
    editions.record(
        store,
        theme="special",
        day="2026-11-09",
        origin="dj",
        status="trial",
        title="t",
        description="d",
        track_ids=["1"],
        context={"day": {"occasions": [occasion]}},
    )
    assert dj.due(store, settings, at("2026-11-10T06:40")) == []  # same occasion still running


# --- the whole tick ------------------------------------------------------------------------------------------


def test_run_due_in_trial_mode_touches_no_account(store, settings, monkeypatch):
    monkeypatch.setattr(
        dj, "AccountWriter", lambda **kw: pytest.fail("trial mode must not create a writer")
    )
    runner = runner_of({"ok": True, "draft": draft(), "info": OK_INFO})
    out = dj.run_due(
        store, settings, at("2026-11-10T07:10"), runner=runner, client=catalog_client()
    )
    assert out == [
        {
            "theme": "commute",
            "date": "2026-11-10",
            "edition": "accepted",
            "status": "trial",
            "edition_id": 1,
        }
    ]


def test_run_due_falls_back_to_the_stand_in_and_says_so(store, settings, monkeypatch):
    notes = []
    monkeypatch.setattr(dj.health, "notify", lambda title, message: notes.append(message) or True)
    runner = runner_of({"ok": False, "code": "USAGE_LIMIT", "info": {}})
    out = dj.run_due(
        store, settings, at("2026-11-10T07:10"), runner=runner, client=catalog_client()
    )
    assert out[0]["edition"] == "stand_in" and out[0]["status"] == "trial"
    edition = editions.latest(store, "commute")
    assert (
        edition["origin"] == "fallback"
        and edition["title"] == "11月10日"
        and len(edition["track_ids"]) == 20
    )
    assert notes == ["通勤电台今天由规则代班（DJ 没能交稿：USAGE_LIMIT）。"]


def test_run_due_in_live_mode_publishes_and_retries_a_failed_delivery(store, settings, monkeypatch):
    live = dict(settings, mode="live")
    account = FakeAccount(library=[str(i) for i in range(1, 61)])
    editions.ensure_playlists(store, account, live)
    monkeypatch.setattr(dj, "AccountWriter", lambda **kw: account)
    notes = []
    monkeypatch.setattr(dj.health, "notify", lambda title, message: notes.append(message) or True)
    account.fail_on = "replace"
    runner = runner_of({"ok": True, "draft": draft(), "info": OK_INFO})
    out = dj.run_due(store, live, at("2026-11-10T07:10"), runner=runner, client=catalog_client())
    assert out[0]["status"] == "publish_failed" and "没能写入 Apple Music" in notes[0]
    assert editions.latest(store, "commute")["status"] == "ready"
    account.fail_on = None
    out = dj.run_due(
        store, live, at("2026-11-10T07:15"), runner=runner_of(), client=catalog_client()
    )
    assert (
        out[0]["retry"]
        and out[0]["status"] == "published"
        and out[0]["name"] == "通勤电台｜雨停之后的第一班车"
    )
    target = editions.registry(store)["commute"]["playlist_id"]
    assert account.playlists[target]["tracks"] == [str(i) for i in range(1, 21)]


# --- briefing and the DJ's tools ------------------------------------------------------------------------------


def test_brief_contents_and_avoidance(store, settings):
    editions.record(
        store,
        theme="commute",
        day="2026-11-09",
        origin="dj",
        status="trial",
        title="昨天那期",
        description="d",
        track_ids=["60", "59"],
    )
    editions.record(
        store,
        theme="lunch",
        day="2026-11-10",
        origin="dj",
        status="trial",
        title="午间",
        description="d",
        track_ids=["58"],
    )
    out = brief.build(store, settings, "commute", DAY)
    assert out["edition"]["program"] == "通勤电台" and out["edition"]["track_range"] == [17, 23]
    assert out["edition"]["playlist_name_will_be"].startswith("通勤电台｜")
    assert out["day"]["weekday_zh"] == "周二" and out["day"]["weather"]["summary"] == "晴"
    assert out["voice"] and out["rules"] and out["advice"]
    assert out["recent_editions"][0]["title"] == "昨天那期"
    assert out["recent_editions"][0]["tracks"][0] == {
        "id": "60",
        "name": "Song 60",
        "artist": "Artist",
    }
    assert out["today_elsewhere"] == [{"id": "58", "name": "Song 58", "artist": "Artist"}]
    pool_ids = {t["id"] for t in out["pool"]["tracks"]}
    assert pool_ids and not pool_ids & {"60", "59", "58"}
    assert (
        out["listener"]["library"]["songs"] == 60
        and len(json.dumps(out, ensure_ascii=False)) < 60_000
    )


def test_weather_is_fetched_once_per_day_and_failure_is_not_fatal(tmp_path, monkeypatch, settings):
    store = Store(tmp_path / "w.sqlite3")
    calls = []
    fake = types.ModuleType("applemusic_mcp.radio.weather")
    fake.forecast = lambda lat, lon, day: calls.append((lat, lon, day)) or {"summary": "小雨"}
    monkeypatch.setitem(sys.modules, "applemusic_mcp.radio.weather", fake)
    monkeypatch.setattr("applemusic_mcp.radio.weather", fake, raising=False)
    assert brief.weather_for(store, settings, DAY) == {"summary": "小雨", "place": "东京"}
    assert brief.weather_for(store, settings, DAY)["summary"] == "小雨" and len(calls) == 1
    assert calls[0] == (35.68, 139.76, DAY)
    fake.forecast = lambda *a: 1 / 0
    assert brief.weather_for(store, settings, DAY + dt.timedelta(days=1)) is None
    off = dict(settings, weather={"enabled": False})
    assert brief.weather_for(store, off, DAY + dt.timedelta(days=2)) is None and len(calls) == 1


def test_dj_tools_are_pinned_to_their_edition(store, settings, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "lunch")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", "2026-11-10")
    routes = {
        "/v1/catalog/jp/search": lambda p: {
            "results": {"songs": {"data": [catalog_song(3), catalog_song(777, name="Outside")]}}
        },
        "/v1/catalog/jp/albums/123/tracks": {"data": [catalog_song(4)]},
        "/v1/catalog/jp/songs": lambda p: {"data": [catalog_song(i) for i in p["ids"].split(",")]},
    }
    fake = FakeClient(routes)
    monkeypatch.setattr(dj_server, "client", lambda: fake)
    assert dj_server.radio_brief()["edition"]["program"] == "午休电台"
    found = dj_server.radio_search("夜晚", 5)["songs"]
    assert [(s["id"], s["in_library"], s["playable"]) for s in found] == [
        ("3", True, True),
        ("777", False, True),
    ]
    assert fake.calls[0][1] == {"term": "夜晚", "types": "songs", "limit": 5}
    assert dj_server.radio_tracks("album", "123")["songs"][0]["id"] == "4"
    checked = dj_server.radio_check([str(i) for i in range(1, 16)])
    assert checked["ok"] and checked["total_minutes"] == 45.0
    assert dj_server.radio_check(["1", "2"])["errors"][0]["code"] == "COUNT"  # lunch takes 12 to 18
    assert dj_server.radio_search("", 5)["code"] == "INVALID_INPUT"
    assert dj_server.radio_tracks("album", "../../me/library")["code"] == "INVALID_INPUT"
    assert dj_server.radio_tracks("station", "1")["code"] == "INVALID_INPUT"
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "no_such_show")
    assert dj_server.radio_brief() == {"status": "error", "code": "LOCAL_OPERATION_FAILED"}


def test_dj_tool_web_errors_are_codes(store, settings, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "lunch")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", "2026-11-10")
    monkeypatch.setattr(
        dj_server, "client", lambda: FakeClient({"/v1/catalog/jp/search": WebError("THROTTLED")})
    )
    assert dj_server.radio_search("x") == {"status": "error", "code": "THROTTLED"}


# --- covers ----------------------------------------------------------------------------------------------


def fake_cover_module(monkeypatch, fail=False):
    calls = []
    module = types.ModuleType("applemusic_mcp.radio.cover")

    def render_cover(path, **kwargs):
        if fail:
            raise RuntimeError("no graphics context")
        calls.append(kwargs)
        open(path, "wb").write(b"\x89PNG fake")
        return {"path": str(path)}

    module.render_cover = render_cover
    monkeypatch.setitem(sys.modules, "applemusic_mcp.radio.cover", module)
    monkeypatch.setattr("applemusic_mcp.radio.cover", module, raising=False)
    return calls


def test_accepted_edition_gets_a_rendered_cover_even_in_trial_mode(store, settings, monkeypatch):
    calls = fake_cover_module(monkeypatch)
    dj.produce(
        store,
        settings,
        "commute",
        DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}),
        client=catalog_client(),
    )
    edition = editions.get(store, 1)
    assert edition["cover_status"] == "rendered" and edition["cover_path"].endswith(
        "commute-2026-11-10-r1.png"
    )
    assert (
        calls[0]["program"] == "通勤电台"
        and calls[0]["weekday_zh"] == "周二"
        and calls[0]["subtitle"] is None
    )
    assert calls[0]["day"] == DAY and calls[0]["seed"] == "2026-11-10"


def test_cover_failure_never_costs_the_edition(store, settings, monkeypatch):
    fake_cover_module(monkeypatch, fail=True)
    out = dj.produce(
        store,
        settings,
        "commute",
        DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}),
        client=catalog_client(),
    )
    assert out["status"] == "accepted" and editions.get(store, 1)["cover_status"] == "render_failed"


def test_live_delivery_applies_the_cover_after_publishing(store, settings, monkeypatch):
    fake_cover_module(monkeypatch)
    live = dict(settings, mode="live")
    account = FakeAccount(library=[str(i) for i in range(1, 61)])
    editions.ensure_playlists(store, account, live)
    applied = []
    fake_artwork = types.ModuleType("applemusic_mcp.radio.artwork")
    fake_artwork.set_cover = (
        lambda writer, pid, name, path: applied.append((pid, name, path.name)) or "verified"
    )
    monkeypatch.setitem(sys.modules, "applemusic_mcp.radio.artwork", fake_artwork)
    monkeypatch.setattr("applemusic_mcp.radio.artwork", fake_artwork, raising=False)
    out = dj.produce(
        store,
        live,
        "commute",
        DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}),
        client=catalog_client(),
    )
    delivered = dj.deliver(store, live, out["edition_id"], writer=account)
    target = editions.registry(store)["commute"]["playlist_id"]
    assert delivered["status"] == "published" and delivered["cover"] == "verified"
    assert applied == [(target, "通勤电台｜雨停之后的第一班车", "commute-2026-11-10-r1.png")]
    assert editions.get(store, out["edition_id"])["cover_status"] == "verified"
    fake_artwork.set_cover = lambda *a: 1 / 0
    second = dj.produce(
        store,
        live,
        "lunch",
        DAY,
        client=catalog_client(),
        runner=runner_of(
            {
                "ok": True,
                "draft": draft(ids=[str(i) for i in range(21, 36)], title="饭后"),
                "info": OK_INFO,
            }
        ),
    )
    assert (
        dj.deliver(store, live, second["edition_id"], writer=account)["cover"] == "failed"
    )  # still published


def test_a_shorter_edition_is_accepted_once_the_listener_is_known_to_stop_early(
    store, settings, monkeypatch
):
    short = draft([str(i) for i in range(1, 12)])  # 11 songs; the commute show is set to 17–23
    out = dj.produce(
        store, settings, "commute", DAY,
        runner=runner_of(*[{"ok": True, "draft": short, "info": OK_INFO}] * 2),
        client=catalog_client(), pause=lambda s: None,
    )  # fmt: skip
    assert out == {"status": "failed", "code": "REJECTED"}

    monkeypatch.setattr(
        report, "reach", lambda *a, **k: {"typical_heard": 8, "editions": 3, "of": "this_show"}
    )
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "commute")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", DAY.isoformat())
    fake = catalog_client()
    monkeypatch.setattr(dj_server, "client", lambda: fake)
    told = dj_server.radio_brief()["edition"]
    assert (told["target_tracks"], told["track_range"]) == (11, [10, 14])
    assert dj_server.radio_check([str(i) for i in range(1, 12)])["errors"] == []
    assert dj_server.radio_check([str(i) for i in range(1, 10)])["errors"][0]["code"] == "COUNT"
    out = dj.produce(
        store, settings, "commute", DAY,
        runner=runner_of({"ok": True, "draft": short, "info": OK_INFO}), client=catalog_client(),
    )  # fmt: skip
    assert (
        out["status"] == "accepted"
        and len(editions.get(store, out["edition_id"])["track_ids"]) == 11
    )


# --- the DJ has to have read its briefing ----------------------------------------------------


def test_a_draft_made_without_the_briefing_is_refused_and_says_so(store, settings, monkeypatch):
    blind = {**draft(), "brief_id": ""}  # well-formed, playable songs — and made blind
    guessed = {**draft(), "brief_id": "deadbeef"}
    run = runner_of(
        {"ok": True, "draft": blind, "info": OK_INFO},
        {"ok": True, "draft": guessed, "info": OK_INFO},
    )
    out = dj.produce(
        store, settings, "commute", DAY, runner=run, client=catalog_client(), pause=lambda s: None
    )
    assert out == {"status": "failed", "code": "BRIEF_NOT_READ"}
    assert "radio_brief" in run.prompts[1] and brief.brief_id("commute", DAY) not in run.prompts[1]
    with store.read() as db:
        assert [r[0] for r in db.execute("SELECT outcome FROM dj_runs")] == ["rejected"] * 2
        assert db.execute("SELECT COUNT(*) FROM editions").fetchone()[0] == 0
    # the mark belongs to one show on one day
    assert brief.brief_id("commute", DAY) != brief.brief_id("lunch", DAY)
    assert brief.brief_id("commute", DAY) != brief.brief_id("commute", DAY + dt.timedelta(days=1))
    assert (
        dj.draft_problems({**draft(), "brief_id": brief.brief_id("commute", DAY)}, (), None) == []
    )

    notes = []
    monkeypatch.setattr(dj.health, "notify", lambda title, text: notes.append(text))
    monkeypatch.setattr(
        dj, "run_headless", runner_of(*[{"ok": True, "draft": blind, "info": OK_INFO}] * 2)
    )
    monkeypatch.setattr(dj, "WebClient", lambda budget=0: catalog_client())
    monkeypatch.setattr(dj.time, "sleep", lambda s: None)
    results = dj.run_due(store, settings, at("2026-11-10 07:05"), pause=lambda s: None)
    assert [r["edition"] for r in results if r.get("theme") == "commute"] == ["stand_in"]
    assert any("BRIEF_NOT_READ" in note for note in notes)


def test_what_the_dj_is_sent_is_compact_and_fits(store, settings, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "night")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", DAY.isoformat())
    monkeypatch.setattr(dj_server, "_state", {})
    records = [{"id": "1", "name": "A", "plays": 3}, {"id": "2", "name": "B", "source": "x"}]
    assert dj_server._tables({"songs": records, "rules": ["a", "b"], "empty": []}) == {
        "songs": {
            "columns": ["id", "name", "plays", "source"],
            "rows": [["1", "A", 3, None], ["2", "B", None, "x"]],
        },
        "rules": ["a", "b"],
        "empty": [],
    }
    told = dj_server.radio_brief()  # plain data for whoever calls the function
    mark = brief.brief_id("night", DAY)
    assert told["brief_id"] == mark and list(told)[-1] == "brief_id" and "表格" in told["tables"]
    sent = dj_server.text(told)
    # the mark is the very last thing sent: a result cut short anywhere does not carry it
    assert sent.endswith(f'"brief_id":"{mark}"}}') and mark not in sent[: -len(mark) - 2]
    assert sent.index('"pool"') < sent.index('"brief_id"')
    assert "\n" not in sent and ": " not in sent.split('"rules"')[0][:200]
    again = json.loads(sent)
    assert again["pool"]["tracks"]["columns"][:3] == ["id", "name", "artist"]
    assert len(again["pool"]["tracks"]["rows"]) == len(told["pool"]["tracks"])
    assert len(sent) < dj_server.BRIEF_BUDGET
    assert len(sent) < 0.6 * len(json.dumps(told, ensure_ascii=False, indent=2))

    # what the DJ's client is given is that text, and nothing structured besides it
    tools = {t.name: t for t in asyncio.run(dj_server.mcp.list_tools())}
    assert all(t.outputSchema is None for t in tools.values())
    asked = {name: t.inputSchema["properties"] for name, t in tools.items()}
    assert asked["radio_brief"] == {} and set(asked["radio_library"]) == {"query", "limit"}
    assert asked["radio_library"]["limit"]["default"] == 20
    assert asked["radio_check"]["track_ids"]["type"] == "array"
    assert tools["radio_check"].description.startswith("Check a draft")
    answer = asyncio.run(dj_server.mcp.call_tool("radio_brief", {}))
    content = answer[0] if isinstance(answer, tuple) else answer
    assert len(content) == 1 and json.loads(content[0].text)["edition"]["program"] == "深夜电台"


def test_a_briefing_that_outgrows_its_budget_loses_candidates_not_the_dj(store):
    tracks = [
        {"id": str(n), "name": "某一首歌的名字" * 3, "artist": "某位歌手", "bucket": bucket}
        for bucket, count in (("current", 120), ("steady", 80), ("discovery", 80))
        for n in range(count)
    ]
    big = {"edition": {"brief_id": "t"}, "pool": {"size": 280, "tracks": tracks}}
    budget = 8000
    assert len(dj_server.text(big)) > budget
    cut = dj_server.fit(big, budget)
    assert len(dj_server.text(cut)) <= budget
    left = [t["bucket"] for t in cut["pool"]["tracks"]]
    assert cut["pool"]["left_out"] == 280 - len(left) > 0
    assert cut["pool"]["size"] == len(left) == sum(cut["pool"]["buckets"].values())
    assert "没有放进来" in cut["pool"]["left_out_meaning"]
    assert abs(left.count("current") - left.count("steady")) <= 1  # evenly, largest first
    assert cut["edition"] == big["edition"] and set(left) == {"current", "steady", "discovery"}
    assert len(big["pool"]["tracks"]) == 280  # the briefing passed in is not changed
    small = {"pool": {"tracks": tracks[:3]}}
    assert dj_server.fit(small) is small


def test_search_results_know_what_the_radio_brought_in_and_what_it_aired(
    store, settings, monkeypatch
):
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "lunch")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", DAY.isoformat())
    monkeypatch.setattr(dj_server, "_state", {})
    fake = FakeClient(
        {
            "/v1/catalog/jp/search": lambda p: {
                "results": {
                    "songs": {
                        "data": [
                            catalog_song(777, name="Brought In"),
                            catalog_song(778, name="Song 3"),  # song 3 again, under another id
                            catalog_song(779, name="Never Seen"),
                        ]
                    }
                }
            },
            "/v1/catalog/jp/songs": lambda p: {
                "data": [catalog_song(i) for i in p["ids"].split(",")]
            },
        }
    )
    monkeypatch.setattr(dj_server, "client", lambda: fake)
    with store.tx() as db:  # the radio added 777 yesterday; the weekly library sync has not run
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at) VALUES('777', 'i.777', 'Brought In', 'Artist', 'night', 1, ?)",
            (NOW,),
        )
    yesterday = editions.record(
        store, theme="night", day="2026-11-09", origin="dj", status="ready", title="昨晚",
        description="。", track_ids=["3", "4"], reasons={}, context={}, run_info={},
    )  # fmt: skip
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET status='published', published_at=? WHERE id=?",
            (dj_server.utcnow(), yesterday),
        )
    found = {s["name"]: s for s in dj_server.radio_search("x", 5)["songs"]}
    assert found["Brought In"]["in_library"] is True
    assert (
        found["Never Seen"]["in_library"] is False and "aired_days_ago" not in found["Never Seen"]
    )
    again = found["Song 3"]  # id 778: the library has this recording as id 3, aired last night
    assert (again["aired_days_ago"], again["aired_14d"], again["resting"]) == (0, 1, True)
    assert again["in_library"] is True  # not a discovery: the same song under another id
    mine = dj_server.radio_library("Song 3", 40)["songs"]  # Song 3 and Song 30 … Song 39
    assert len(mine) == 11 and mine[-1]["id"] == "3" and mine[-1]["resting"] is True
    assert "resting" not in mine[0] and mine[0]["plays"] >= mine[1]["plays"]
    top = dj_server.radio_library("Song", 20)["songs"]  # more hits than asked for:
    assert not {"3", "4"} & {s["id"] for s in top}  # the ones just aired are not among them
    checked = dj_server.radio_check([str(i) for i in range(1, 16)])
    assert checked["ok"] and {w["code"]: w["ids"] for w in checked["warnings"]}[
        "RECENTLY_AIRED"
    ] == [
        "3",
        "4",
    ]


def test_the_owner_can_set_a_limit_on_songs_that_just_aired():
    base = tomllib.loads(config.DEFAULT_TEXT)
    assert config.validate(base)["repeat_limit"] is None  # not set: warned about, not refused
    assert config.validate({**base, "repeat_limit": 0.3})["repeat_limit"] == 0.3
    assert config.validate({**base, "repeat_limit": 0})["repeat_limit"] == 0.0
    for bad in (1.5, -0.1, "0.3", True):
        with pytest.raises(config.ConfigError):
            config.validate({**base, "repeat_limit": bad})


def test_the_owner_can_set_how_many_songs_about_right_now_an_edition_may_have():
    base = tomllib.loads(config.DEFAULT_TEXT)
    assert config.validate(base)["focus_limit"] == config.FOCUS_LIMIT == 4  # not set: four
    assert config.validate({**base, "focus_limit": 0})["focus_limit"] is None  # 0: no limit
    assert config.validate({**base, "focus_limit": 10})["focus_limit"] == 10
    for bad in (11, -1, 2.5, "4", True, None):
        with pytest.raises(config.ConfigError):
            config.validate({**base, "focus_limit": bad})


def test_the_owner_can_set_the_share_of_new_songs_and_it_is_a_fifth_unless_set():
    base = tomllib.loads(config.DEFAULT_TEXT)
    assert config.validate(base)["new_share"] == config.NEW_SHARE == 0.2  # 2026-12-04
    assert config.validate({**base, "new_share": 0})["new_share"] == 0.0
    assert config.validate({**base, "new_share": 1})["new_share"] == 1.0
    assert config.validate({**base, "new_share": 0.35})["new_share"] == 0.35
    for bad in (1.5, -0.1, "0.2", True, None):
        with pytest.raises(config.ConfigError):
            config.validate({**base, "new_share": bad})


# --- songs about "right now", all entries together (2026-12-04) -----------------------------------

OST = "青春ブタ野郎はディアフレンドの夢を見ない Original Soundtrack"


def one_series_twice(store):
    """One series as two entries — the user's and its soundtrack inferred from the
    listening data — as on the live radio from 2026-11-11."""
    focus.add(store, "青春ブタ野郎", keywords=["fox capture plan"], today=DAY)
    focus.add(store, OST, keywords=["fox capture plan"], origin="listening", today=DAY)


def soundtrack_client(*ost_ids):
    """The catalog, where ``ost_ids`` are songs of that soundtrack."""
    ost = {str(i) for i in ost_ids}

    def song(i):
        extra = {"name": f"劇伴 {i}", "artistName": "fox capture plan", "albumName": OST}
        return catalog_song(i, **(extra if i in ost else {}))

    return FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [song(i) for i in p["ids"].split(",")]}}
    )


def test_a_draft_with_too_many_songs_about_right_now_goes_back_once_naming_them(store, settings):
    one_series_twice(store)
    heavy = draft()  # songs 1-20, six of them from the soundtrack
    light = draft([str(i) for i in range(3, 23)])  # four of them
    runner = runner_of(
        {"ok": True, "draft": heavy, "info": OK_INFO}, {"ok": True, "draft": light, "info": OK_INFO}
    )
    client = soundtrack_client(1, 2, 3, 4, 5, 6)
    out = dj.produce(store, settings, "commute", DAY, runner=runner, client=client)
    assert out["status"] == "accepted" and out["attempt"] == 2
    told = runner.prompts[1]
    assert "FOCUS_LIMIT" in told and "有 6 首" in told and "「劇伴 1」" in told
    assert "每期最多 4 首" in told and "换掉其中 2 首" in told and "1 2 3 4 5 6" in told
    with store.read() as db:
        assert [r[0] for r in db.execute("SELECT outcome FROM dj_runs ORDER BY id")] == [
            "rejected",
            "accepted",
        ]
    # twice too many: the stand-in takes over, as for any other draft that fails twice
    again = {**heavy, "title": "周三的通勤路上"}
    runner = runner_of(*[{"ok": True, "draft": again, "info": OK_INFO}] * 2)
    tomorrow = DAY + dt.timedelta(days=1)
    out = dj.produce(store, settings, "commute", tomorrow, runner=runner, client=client)
    assert out == {"status": "failed", "code": "REJECTED"}
    with store.read() as db:
        said = [
            json.loads(r[0])["problems"]
            for r in db.execute("SELECT detail FROM dj_runs WHERE edition_date=?", (str(tomorrow),))
        ]
    assert [[p.split("：")[0] for p in problems] for problems in said] == [["FOCUS_LIMIT"]] * 2


def test_the_dj_sees_the_same_limit_in_its_own_check_and_its_briefing(store, settings, monkeypatch):
    one_series_twice(store)
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", "commute")
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", DAY.isoformat())
    monkeypatch.setattr(dj_server, "client", lambda: soundtrack_client(1, 2, 3, 4, 5))
    monkeypatch.setattr(dj_server, "_state", {})
    monkeypatch.setattr(dj_server.config, "load", lambda: settings)
    checked = dj_server.radio_check([str(i) for i in range(1, 21)])
    assert not checked["ok"] and checked["errors"][0]["code"] == "FOCUS_LIMIT"
    assert checked["errors"][0]["ids"] == ["1", "2", "3", "4", "5"]
    assert dj_server.radio_check([str(i) for i in range(2, 22)])["ok"]
    meaning = dj_server.radio_brief()["now"]["meaning"]
    assert "一共带三四首" in meaning and "不是每条各带这么多" in meaning and "超过 4 首" in meaning
    fewer = brief.build(store, {**settings, "focus_limit": 2}, "commute", DAY)["now"]["meaning"]
    assert "一共带至多 2 首" in fewer and "超过 2 首" in fewer and "三四首" not in fewer
    # a playlist made on the spot is not counted, and its briefing does not say so
    scene = brief.scene(store, settings, "散步", DAY)["now"]["meaning"]
    assert "退回" not in scene and "三四首" in scene
    assert "一共带三四首" in dj.SYSTEM_PROMPT and "不是每条各三四首" in dj.SYSTEM_PROMPT


# --- what the DJ was offered, kept with each edition (2026-12-04) ---------------------------------


def test_an_edition_keeps_what_the_dj_was_offered_and_where_each_song_came_from(
    store, settings, monkeypatch
):
    with store.tx() as db:
        for cid, source in (("2001", "latest_release"), ("2002", "similar_artist")):
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, album, fetched_at) "
                "VALUES(?,?,?,?,?)",
                (cid, f"New {cid}", "New Artist", f"LP {cid}", NOW),
            )
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?,?,'r1','来历',?,?)", (cid, source, NOW, NOW)
            )
    told = dj_server.briefing(store, settings, "commute", DAY)
    sent = dj_server.text(told)
    assert dj.offer_codes(store, told) and dj_server.text(told) == sent  # only reads it
    offered = [t["id"] for t in told["pool"]["tracks"]]
    assert {"2001", "2002"} <= set(offered)
    library = [x for x in offered if x not in ("2001", "2002")]
    picked = library[:16] + ["2001", "2002", "999"]  # 999: found by the DJ itself
    client = FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [catalog_song(i) for i in p["ids"].split(",")]}}
    )
    out = dj.produce(
        store, settings, "commute", DAY,
        runner=runner_of({"ok": True, "draft": draft(picked), "info": OK_INFO}), client=client,
    )  # fmt: skip
    info = editions.get(store, out["edition_id"])["run_info"]
    # this DJ never called radio_brief: the wrapper's own copy stands in, and says so
    assert info["offered"]["source"] == "rebuilt"
    pool_codes = info["offered"]["pool"].split()
    assert [code.lstrip("abcdefghijklmnopqrstuvwxyz?") for code in pool_codes] == offered
    assert "dn2001" in pool_codes and "ds2002" in pool_codes
    by_id = {code.lstrip("abcdefghijklmnopqrstuvwxyz?"): code for code in pool_codes}
    assert all(by_id[x][: -len(x)] in dj.BUCKET_CODES.values() for x in library)
    assert info["offered"]["picked"].split() == [
        *(by_id[x][: -len(x)] for x in library[:16]),
        "dn",
        "ds",
        "search",
    ]
    # nothing of this reaches the DJ: what was measured and listed is the briefing as sent
    assert info["brief_chars"] == len(sent)
    assert "dn2001" not in sent and "offered" not in sent
    assert len(json.dumps(info["offered"])) < 1500  # an 80-song pool is about 1 KB
    # kept with the edition only: not with every run, and not in what the chat is shown
    with store.read() as db:
        assert all("offered" not in r[0] for r in db.execute("SELECT detail FROM dj_runs"))
    shown = editions.detail(store, "commute", DAY.isoformat())["run"]
    assert "offered" not in shown and shown["attempt"] == 1

    # a briefing cut down to its budget: only what the DJ was actually given is listed
    monkeypatch.setattr(dj_server.fit, "__defaults__", (6000,))
    cut = dj_server.briefing(store, settings, "lunch", DAY)
    assert cut["pool"]["left_out"] > 0
    lunch = [t["id"] for t in cut["pool"]["tracks"]]
    out = dj.produce(
        store, settings, "lunch", DAY,
        runner=runner_of({"ok": True, "draft": draft([str(i) for i in range(30, 45)]), "info": OK_INFO}),
        client=client,
    )  # fmt: skip
    listed = editions.get(store, out["edition_id"])["run_info"]["offered"]["pool"].split()
    assert [code.lstrip("abcdefghijklmnopqrstuvwxyz?") for code in listed] == lunch


def open_catalog():
    """The catalog, where every id is a playable song."""
    return FakeClient(
        {"/v1/catalog/jp/songs": lambda p: {"data": [catalog_song(i) for i in p["ids"].split(",")]}}
    )


def serve_the_dj(monkeypatch, settings, theme="commute", day=DAY):
    """dj_server as the DJ's own process sees it, on the test's database."""
    monkeypatch.setenv("APPLEMUSIC_RADIO_THEME", theme)
    monkeypatch.setenv("APPLEMUSIC_RADIO_DATE", day.isoformat())
    monkeypatch.setattr(dj_server, "_state", {})
    monkeypatch.setattr(dj_server.config, "load", lambda: settings)


def test_an_edition_keeps_the_candidates_of_the_briefing_the_dj_was_actually_sent(
    store, settings, monkeypatch
):
    """The wrapper's own copy of the briefing is built before the run; the DJ reads
    its briefing later, in its own process, and by then the pool may have moved — a
    song crossed a bucket edge with the clock, the Mac recorded a play, new releases
    arrived. What is kept is what the DJ's radio_brief sent (found 2026-12-04)."""
    serve_the_dj(monkeypatch, settings)
    sent = []

    def dj_at_work(config_, theme_key, day, prompt):
        with store.tx() as db:  # while the DJ starts up, two new releases come in
            for cid in ("2001", "2002"):
                db.execute(
                    "INSERT INTO catalog_tracks(catalog_id, name, artist, album, fetched_at) "
                    "VALUES(?,?,?,?,?)",
                    (cid, f"New {cid}", "New Artist", f"LP {cid}", NOW),
                )
                db.execute(
                    "INSERT INTO discovery_tracks VALUES(?, 'latest_release', ?, '新作', ?, ?)",
                    (cid, f"r{cid}", NOW, NOW),
                )
        told = dj_server.radio_brief()
        sent.append([t["id"] for t in told["pool"]["tracks"]])
        library = [x for x in sent[-1] if x not in ("2001", "2002")]
        picked = library[:17] + ["2001", "999"]  # 999: found by the DJ itself
        return {
            "ok": True,
            "draft": {**draft(picked), "brief_id": told["brief_id"]},
            "info": OK_INFO,
        }

    out = dj.produce(store, settings, "commute", DAY, runner=dj_at_work, client=open_catalog())
    offered = editions.get(store, out["edition_id"])["run_info"]["offered"]
    codes = offered["pool"].split()
    assert offered["source"] == "sent"
    assert [code.lstrip("abcdefghijklmnopqrstuvwxyz?") for code in codes] == sent[0]
    assert "dn2001" in codes and "dn2002" in codes
    assert offered["picked"].split()[-2:] == ["dn", "search"]
    assert dj_server.take_offered(store, "commute", DAY) is None  # kept once, then forgotten

    # the note changes nothing in what the DJ reads, and cannot cost it its briefing
    assert dj_server.text(dj_server.radio_brief()) == dj_server.text(
        dj_server.briefing(store, settings, "commute", DAY)
    )
    monkeypatch.setattr(dj_server, "offer_codes", lambda *a: 1 / 0)
    assert dj_server.radio_brief()["brief_id"] == brief.brief_id("commute", DAY)


# --- new songs: about a fifth of an edition, not at its start (2026-12-04) -------------------------


def add_outside(store, ids, source="similar_artist"):
    """Songs from outside the library that the pool may offer, one album each."""
    with store.tx() as db:
        for cid in map(str, ids):
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, album, fetched_at) "
                "VALUES(?,?,?,?,?)",
                (cid, f"Song {cid}", "Artist", f"LP {cid}", NOW),
            )
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?, ?, ?, '和他常听的歌手相近', ?, ?)",
                (cid, source, f"r{cid}", NOW, NOW),
            )


def test_a_draft_with_too_many_new_songs_goes_back_once_and_the_dj_can_see_why(
    store, settings, monkeypatch
):
    known = [str(i) for i in range(1, 21)]  # all played many times
    heavy = draft(known[:8] + ["2001", "2002", "2003", "2004", "2005"] + known[8:15])
    light = draft(["2001"] + known[:8] + ["2002", "2003"] + known[8:17])
    runner = runner_of(
        {"ok": True, "draft": heavy, "info": OK_INFO}, {"ok": True, "draft": light, "info": OK_INFO}
    )
    out = dj.produce(store, settings, "commute", DAY, runner=runner, client=open_catalog())
    assert out["status"] == "accepted" and out["attempt"] == 2
    told = runner.prompts[1]
    assert "NEW_SONGS" in told and "新歌有 5 首" in told and "「Song 2001」" in told
    assert "新歌最多 4 首" in told and "换掉其中 1 首" in told
    # a new song first is only a warning: kept with the edition, not a reason to refuse it
    run = editions.get(store, out["edition_id"])["run_info"]
    assert run["attempt"] == 2 and "NEW_IN_OPENING" in run["warnings"]

    # the DJ's own check says the same, so it can put it right before handing in
    serve_the_dj(monkeypatch, settings)
    monkeypatch.setattr(dj_server, "client", open_catalog)
    checked = dj_server.radio_check([t["id"] for t in heavy["tracks"]])
    assert [e["code"] for e in checked["errors"]] == ["NEW_SONGS"]
    assert checked["errors"][0]["ids"] == ["2001", "2002", "2003", "2004", "2005"]
    checked = dj_server.radio_check([t["id"] for t in light["tracks"]])
    warned = {w["code"]: w["ids"] for w in checked["warnings"]}
    assert checked["ok"] and warned["NEW_IN_OPENING"] == ["2001"]


def test_the_briefing_says_how_many_new_songs_and_where_they_go(store, settings, monkeypatch):
    add_outside(store, range(2001, 2005))
    serve_the_dj(monkeypatch, settings)
    told = dj_server.radio_brief()
    assert told["edition"]["target_tracks"] == 20 and told["edition"]["new_limit"] == 4
    tracks = told["pool"]["tracks"]
    assert {t["id"] for t in tracks if t.get("new")} == {"2001", "2002", "2003", "2004"}
    shorter = brief.build(store, settings, "lunch", DAY)["edition"]
    assert shorter["target_tracks"] == 15 and shorter["new_limit"] == 3
    advice = " ".join(told["advice"])
    assert "edition.new_limit" in advice and "不放前三首" in advice and "每期几首就够" not in advice
    # the opening is for familiar favourites now, not for new songs and focus songs
    assert "最想让他听到的歌" not in brief.REACH_ADVICE and "新歌放在中段、不放前三首" in brief.REACH_ADVICE
    assert "熟悉、常听的歌为主" in brief.REACH_ADVICE and "最多一两首" in brief.REACH_ADVICE
    assert "每期带几首他没听过的" not in dj.SYSTEM_PROMPT
    assert "新歌每期最多 edition.new_limit 首" in dj.SYSTEM_PROMPT
    assert "不放在前三首" in dj.SYSTEM_PROMPT and "它也算在新歌的名额里" in dj.SYSTEM_PROMPT
    # a playlist made on the spot is not counted: no limit, no marks
    scene = brief.scene(store, settings, "散步", DAY)
    assert "new_limit" not in scene["scene"] and not any(
        t.get("new") for t in scene["pool"]["tracks"]
    )


def test_the_stand_in_keeps_to_the_limit_on_new_songs_too(store, settings):
    add_outside(store, range(2001, 2007))  # the pool gives the 25-song night show five
    plain = editions.stand_in(store, settings["themes"]["night"], DAY)
    outside = [t["id"] for t in plain["tracks"] if int(t["id"]) > 2000]
    assert len(plain["tracks"]) == 25 and len(outside) == 5  # without a limit: as drawn
    out = dj.stand_in(store, settings, "night", DAY, "TEST")
    ids = editions.get(store, out["edition_id"])["track_ids"]
    assert len(ids) == 25 and len(set(ids)) == 25
    assert [x for x in ids if int(x) > 2000] == outside[:4]  # the fifth gave way
    assert set(ids) - set(outside) <= {str(i) for i in range(1, 61)}  # to a song he knows


def test_a_run_keeps_the_size_of_its_briefing_and_what_it_repeated(store, settings, monkeypatch):
    notes = []
    monkeypatch.setattr(dj.health, "notify", lambda title, text: notes.append(text))
    last_night = editions.record(
        store, theme="night", day="2026-11-09", origin="dj", status="ready", title="昨晚",
        description="。", track_ids=[str(i) for i in range(1, 8)], reasons={}, context={}, run_info={},
    )  # fmt: skip
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET status='published', published_at=? WHERE id=?",
            (dj_server.utcnow(), last_night),
        )
    out = dj.produce(
        store, settings, "commute", DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}), client=catalog_client(),
    )  # fmt: skip
    info = editions.get(store, out["edition_id"])["run_info"]
    assert 5000 < info["brief_chars"] < dj_server.BRIEF_BUDGET and info["pool_left_out"] == 0
    assert info["recently_aired"] == 7 and "RECENTLY_AIRED" in info["warnings"]
    assert notes == ["通勤电台这一期有 7 首（共 20 首）是电台刚放过的歌。"]  # 7 of 20: told

    notes.clear()  # a briefing that had to be cut is said out loud
    monkeypatch.setattr(dj_server.fit, "__defaults__", (6000,))
    lunch = draft([str(i) for i in range(21, 36)])
    out = dj.produce(
        store, settings, "lunch", DAY,
        runner=runner_of({"ok": True, "draft": lunch, "info": OK_INFO}), client=catalog_client(),
    )  # fmt: skip
    assert editions.get(store, out["edition_id"])["run_info"]["pool_left_out"] > 0
    assert any("超出长度预算" in note for note in notes)


def test_neither_the_dj_nor_the_stand_in_fails_for_want_of_the_airing_record(
    store, settings, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("no airing record today")

    monkeypatch.setattr(dj.report, "exposure", broken)
    monkeypatch.setattr(dj.health, "notify", lambda title, text: None)
    out = dj.produce(
        store, settings, "commute", DAY,
        runner=runner_of({"ok": True, "draft": draft(), "info": OK_INFO}), client=catalog_client(),
    )  # fmt: skip
    assert out["status"] == "accepted"
    info = editions.get(store, out["edition_id"])["run_info"]
    assert info["brief_error"] == "RuntimeError" and info["recently_aired"] == 0
    assert dj.stand_in(store, settings, "lunch", DAY, "TEST")["status"] == "stand_in"


def test_a_real_sized_briefing_stays_well_inside_the_budget(tmp_path, settings, monkeypatch):
    """The tripwire for the next change that makes the briefing bigger. On 2026-11-12
    one more fact per candidate pushed it past what the DJ's client passes on. If
    this fails: slim the briefing, or measure with the real client before raising
    the numbers (dj_server.BRIEF_BUDGET says how)."""
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    monkeypatch.setattr(
        brief, "day_facts", lambda day, anniversaries=(): dict(FACTS, date=day.isoformat())
    )
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: {"summary": "晴", "place": "东京"})
    monkeypatch.setattr(brief, "calendar_for", lambda *a, **k: [])
    monkeypatch.setattr(dj_server, "_state", {})
    s = Store()
    credit = "桜島麻衣(CV:瀬戸麻沙美), 古賀朋絵(CV:東山奈央) & 双葉理央(CV:種﨑敦美)"
    album = "青春ブタ野郎はディアフレンドの夢を見ない Original Soundtrack"
    last = ["2026-11-05", "2026-09-01", "2026-03-01", "2026-11-01"]
    with s.tx() as db:
        for i in range(1, 321):  # every bucket full, every candidate with every fact
            kind = i % 4
            add_track(
                db, i, f"とても長い曲名のうた その{i} (TVアニメ主題歌 ver.)", credit, album=album,
                plays=[40, 12, 9, 1][kind], genre="Anime", last_played=last[kind] + "T00:00:00Z",
                added="2026-10-20T00:00:00Z" if kind == 3 else "2024-01-01T00:00:00Z",
            )  # fmt: skip
            db.execute("UPDATE catalog_tracks SET isrc=? WHERE catalog_id=?", (f"ISRC{i}", str(i)))
            db.execute(
                "INSERT INTO audio_features(isrc, seconds, tempo, tempo_second, steady, meter, "
                "lufs, onset_rate, analysed_at, imported_at) "
                "VALUES(?,30,128,128.4,0.97,4,-8.6,4.4,?,?)",
                (f"ISRC{i}", NOW, NOW),
            )
        for i in range(2001, 2041):  # discovery candidates, two per album (pool.ALBUM_CAP)
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, album, audio_locale, genres, "
                "fetched_at) VALUES(?,?,?,?,'ja','[\"Anime\"]',?)",
                (
                    str(i),
                    f"まだ持っていない曲 その{i} (Album Version)",
                    credit,
                    f"{album} {i // 2}",
                    NOW,
                ),
            )
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?, 'similar_artist', 'a1', ?, ?, ?)",
                (str(i), "和米倉千尋相近的茅原実里", NOW, NOW),
            )
    set_storefront(s)
    for n in range(6):
        focus.add(
            s, f"青春ブタ野郎 関連イベント その{n}", note="周遊イベントに参加中", until="2026-12-10"
        )
    stamp = iter(f"2026-11-{d:02d}T{h:02d}:30:00Z" for d in range(13, 20) for h in (1, 5, 9, 13))
    first = 400
    shows = (("night", range(14, 20)), ("commute", (20,)), ("lunch", (20,)), ("special", (20,)))
    for theme, days in shows:  # six nights before, three other shows today: all at full length
        for d in days:
            longest = settings["themes"][theme]["max_tracks"]
            ids = [str(i) for i in range(first, first + longest)]
            first += longest
            eid = editions.record(
                s, theme=theme, day=f"2026-11-{d}", origin="dj", status="ready",
                title=f"十一月{d}日的一期节目标题", description="周四，东京晴，傍晚十度左右，风有点凉。" * 2,
                track_ids=ids, reasons={}, context={}, run_info={},
            )  # fmt: skip
            with s.tx() as db:
                db.execute(
                    "UPDATE editions SET status='published', published_at=? WHERE id=?",
                    (next(stamp), eid),
                )
                for i in ids:
                    db.execute(
                        "INSERT OR IGNORE INTO catalog_tracks(catalog_id, name, artist, fetched_at) "
                        "VALUES(?,?,?,?)",
                        (i, f"前に流した曲のなまえ その{i} (Live Version)", credit, NOW),
                    )
    told = dj_server.briefing(s, settings, "night", dt.date(2026, 11, 20))
    assert told["pool"]["size"] == 80 and "left_out" not in told["pool"], told["pool"]["buckets"]
    assert len(told["recent_editions"]) == 5 and len(told["today_elsewhere"]) == 23 + 18 + 23
    assert set(told["today_elsewhere"][0]) == {"id", "name"}
    assert all(k in told["pool"]["tracks"][0] for k in ("bpm", "energy", "plays", "album"))
    assert (
        told["pool"]["tracks"][0]["artist"] == "桜島麻衣(CV:瀬戸麻沙美) 等 3 位"
    )  # long credits are cut
    size = len(dj_server.text(told))
    # 33,709 when this was written (real briefings: 21,000–26,000). Whole, with nothing left
    # out, and with room to spare below what the client was measured to pass on (48,000).
    assert size < 35000 < dj_server.BRIEF_BUDGET, size


# --- covers that missed a closed Music.app are put on later (2026-12-04) --------------------------


def _live_edition(store, settings, monkeypatch, title="雨停之后的第一班车", ids=None, account=None):
    from applemusic_mcp.radio import artwork

    fake_cover_module(monkeypatch)
    live = dict(settings, mode="live")
    if account is None:
        account = FakeAccount(library=[str(i) for i in range(1, 61)])
        editions.ensure_playlists(store, account, live)
    monkeypatch.setattr(artwork.local, "music_running", lambda: False)
    out = dj.produce(
        store, live, "commute", DAY, client=catalog_client(),
        runner=runner_of({"ok": True, "draft": draft(ids=ids, title=title), "info": OK_INFO}),
    )  # fmt: skip
    delivered = dj.deliver(store, live, out["edition_id"], writer=account)
    assert delivered["status"] == "published" and delivered["cover"] == "music_not_running"
    return live, account, out["edition_id"]


def test_a_cover_that_missed_a_closed_music_app_is_put_on_later(store, settings, monkeypatch):
    from applemusic_mcp.radio import artwork

    live, account, edition_id = _live_edition(store, settings, monkeypatch)
    assert dj.covers_waiting(store, settings) == []  # trial mode: no playlists to cover
    assert dj.covers_waiting(store, live) == [edition_id]
    assert dj.retry_cover(store, live, edition_id, account) == "music_not_running"
    assert dj.covers_waiting(store, live) == [edition_id]  # a closed app costs no attempt
    applied = []
    monkeypatch.setattr(artwork.local, "music_running", lambda: True)
    monkeypatch.setattr(
        artwork, "_run_script", lambda script, *args: applied.append(args) or "ATTEMPTED"
    )
    monkeypatch.setattr(artwork, "verify", lambda writer, pid, path, **kw: True)
    assert dj.retry_cover(store, live, edition_id, account) == "verified"
    assert applied[0][0] == "通勤电台｜雨停之后的第一班车"
    assert editions.get(store, edition_id)["cover_status"] == "verified"
    assert dj.covers_waiting(store, live) == []


def test_only_the_edition_on_air_is_retried_and_not_too_often(store, settings, monkeypatch):
    from applemusic_mcp.radio import artwork

    live, account, first = _live_edition(store, settings, monkeypatch)
    monkeypatch.setattr(artwork.local, "music_running", lambda: True)
    monkeypatch.setattr(artwork, "_run_script", lambda script, *args: "NOT_FOUND")
    monkeypatch.setattr(artwork.time, "sleep", lambda s: None)
    assert dj.retry_cover(store, live, first, account) == "not_found"
    now = dt.datetime.now(dt.timezone.utc)
    assert dj.covers_waiting(store, live, now) == []  # just tried
    assert dj.covers_waiting(store, live, now + dt.timedelta(minutes=16)) == [first]
    monkeypatch.setattr(artwork.local, "music_running", lambda: False)
    _, _, second = _live_edition(
        store, settings, monkeypatch, "第二天", [str(i) for i in range(21, 41)], account
    )
    later = now + dt.timedelta(minutes=16)
    assert dj.covers_waiting(store, live, later) == [second]  # the first is off the air
    assert store.get_meta(f"cover_tries:edition:{first}") is None


def test_a_cover_the_cloud_showed_late_is_confirmed_without_music(store, settings, monkeypatch):
    from applemusic_mcp.radio import artwork

    live, account, edition_id = _live_edition(store, settings, monkeypatch)
    with store.tx() as db:
        db.execute("UPDATE editions SET cover_status='unverified' WHERE id=?", (edition_id,))
    monkeypatch.setattr(
        artwork, "_run_script", lambda *a: pytest.fail("the picture is already there")
    )
    monkeypatch.setattr(artwork, "verify", lambda writer, pid, path, attempts=8, wait=8.0: True)
    assert dj.retry_cover(store, live, edition_id, account) == "verified"
    assert dj.covers_waiting(store, live) == []
