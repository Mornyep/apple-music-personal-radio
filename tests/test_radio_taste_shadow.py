"""Shadow scoring: off by default, never changes the briefing, never breaks it."""

import copy
import json
import tomllib

import pytest

from applemusic_mcp.radio import brief, config
from applemusic_mcp.radio.taste import History, registry, shadow
from tests.test_radio_audio import DAY, library, settings, store  # noqa: F401 (fixtures)


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)


def build(store, settings, methods=None):  # noqa: F811
    if methods is not None:
        settings = {**settings, "taste": {"shadow": methods}}
    return json.dumps(brief.build(store, settings, "commute", DAY), ensure_ascii=False).encode()


def kept_keys(store):  # noqa: F811
    with store.read() as db:
        return [r[0] for r in db.execute("SELECT key FROM meta WHERE key LIKE 'tasteshadow:%'")]


def test_config_has_no_shadow_unless_asked():
    assert config.validate(tomllib.loads(config.DEFAULT_TEXT))["taste"] == {"shadow": []}
    asked = tomllib.loads(config.DEFAULT_TEXT + '\n[taste]\nshadow = ["artist_beta", "artist_beta"]\n')
    assert config.validate(asked)["taste"] == {"shadow": ["artist_beta"]}
    for bad in ('shadow = "artist_beta"', 'shadow = ["Artist Beta"]', "shadow = [1]"):
        with pytest.raises(config.ConfigError):
            config.validate(tomllib.loads(config.DEFAULT_TEXT + f"\n[taste]\n{bad}\n"))
    with pytest.raises(config.ConfigError):
        config.validate({**tomllib.loads(config.DEFAULT_TEXT), "taste": 3})


def test_off_by_default_nothing_is_run_or_kept(store, settings, quiet, monkeypatch):  # noqa: F811
    library(store)

    def must_not_run(*a, **k):
        raise AssertionError("shadow ran while off")

    monkeypatch.setattr(shadow, "record", must_not_run)
    build(store, settings)  # the default configuration
    build(store, {k: v for k, v in settings.items() if k != "taste"})  # hand-made settings
    assert kept_keys(store) == []


def test_on_the_briefing_is_byte_for_byte_the_same_and_the_top_is_kept(store, settings, quiet):  # noqa: F811
    library(store)
    off = build(store, settings)
    on = build(store, settings, ["artist_beta", "play_count"])
    assert on == off == build(store, settings)
    kept = shadow.kept(store, DAY, brief.brief_id("commute", DAY))
    pool_ids = {t["id"] for t in json.loads(off)["pool"]["tracks"]}
    assert set(kept["top"]) == {"artist_beta", "play_count"} and not kept["errors"]
    for name, top in kept["top"].items():
        assert 0 < len(top) <= shadow.TOP and set(top) <= pool_ids
    assert kept["pool"] == len(pool_ids)
    assert kept_keys(store) == [shadow.key(DAY, brief.brief_id("commute", DAY))]


def test_a_failing_method_or_a_broken_shadow_does_not_stop_the_briefing(
    store, settings, quiet, monkeypatch  # noqa: F811
):
    library(store)
    off = build(store, settings)

    def broken(snapshot, candidates, rng):
        raise RuntimeError("nope")

    registry.register("test_shadow_broken", broken)
    try:
        assert build(store, settings, ["test_shadow_broken", "no_such_method", "play_count"]) == off
    finally:
        registry._METHODS.pop("test_shadow_broken", None)
    kept = shadow.kept(store, DAY, brief.brief_id("commute", DAY))
    assert kept["errors"] == {"test_shadow_broken": "RuntimeError", "no_such_method": "UnknownMethod"}
    assert "play_count" in kept["top"]

    def no_history(cls, store):
        raise OSError("disk")

    monkeypatch.setattr(History, "load", classmethod(no_history))
    assert build(store, settings, ["play_count"]) == off


def test_the_methods_get_copies_and_the_pool_is_left_alone(store):  # noqa: F811
    library(store)
    tracks = [{"id": str(i), "name": f"Song {i}", "artist": "Artist", "new": True} for i in (1, 2, 3)]
    before = copy.deepcopy(tracks)
    seen = []

    def grabby(snapshot, candidates, rng):
        seen.append(type(candidates[0]).__name__)
        candidates.clear()  # its own copy of the list
        return []

    registry.register("test_shadow_grabby", grabby)
    try:
        kept = shadow.record(store, ["test_shadow_grabby", "play_count"], DAY, "abcd1234", tracks)
    finally:
        registry._METHODS.pop("test_shadow_grabby", None)
    assert tracks == before and seen == ["Song"]
    assert kept["errors"] == {"test_shadow_grabby": "ValueError"}
    assert kept["top"]["play_count"][0] == "3"  # the most played of the three
