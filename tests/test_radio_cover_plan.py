"""Cover plans: sky, weather at the show hour, scene choice, preview -> final."""

import datetime as dt
import json

from applemusic_mcp.radio import cover_plan as cp

J = cp.JST


def at(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=J)


def test_sun_rises_and_sets_when_the_almanac_says():
    # Tokyo 2026-12-04: sunrise 06:34, sunset 16:27 (Open-Meteo); apparent horizon ~ -0.8 deg
    assert abs(cp.sky(at("2026-12-04T06:34"))["sun"]["alt"] + 0.8) < 0.6
    assert abs(cp.sky(at("2026-12-04T16:27"))["sun"]["alt"] + 0.8) < 0.6
    noon = cp.sky(at("2026-12-04T11:30"))["sun"]
    assert 150 < noon["az"] < 210 and noon["alt"] > 25


def test_a_waning_crescent_is_not_up_in_the_evening():
    s = cp.sky(at("2026-12-03T21:30"))
    assert s["moon"]["alt"] < 0 and not s["moon"]["waxing"]
    assert cp.sky(at("2026-12-04T03:00"))["moon"]["alt"] > 0


def test_the_evening_show_after_sunset_is_twilight():
    assert cp.sky(at("2026-12-04T16:30"))["light"] == "twilight"


def test_weather_is_read_at_the_show_hour():
    hourly = {
        "time": ["2026-12-04T16:00", "2026-12-04T17:00"],
        "weather_code": [0, 63], "cloud_cover": [10, 100], "cloud_cover_low": [5, 90],
        "visibility": [45000, 8000], "wind_speed_10m": [5, 35], "precipitation": [0, 2.1],
        "temperature_2m": [14.6, 12.0],
    }
    w = cp.weather_at(hourly, at("2026-12-04T16:30"))
    assert w["kind"] == "clear" and w["fuji_visible"] and w["wind"] == "calm"
    w = cp.weather_at(hourly, at("2026-12-04T17:10"))
    assert w["kind"] == "rain" and not w["fuji_visible"] and w["wind"] == "windy"
    assert cp.weather_at(hourly, at("2026-12-05T07:00")) is None


def test_classify_uses_cloud_cover_for_dry_codes():
    assert cp.classify(1, 70) == "cloudy"
    assert cp.classify(3, 95) == "overcast"
    assert cp.classify(95) == "thunder" and cp.classify(73) == "snow"


def _facts(theme="evening", day="2026-12-04", kind="clear", fuji=True, **kw):
    w = {"kind": kind, "code": 0, "cloud": 10, "wind": "calm", "temp": 14, "fuji_visible": fuji}
    return cp.facts_for(theme, dt.date.fromisoformat(day), w, **kw)


def test_rules_are_deterministic_and_explained():
    a, b = cp.plan(_facts()), cp.plan(_facts())
    assert a == b and a["source"] == "rules" and a["why"] and not cp.validate(a)
    json.dumps(a, ensure_ascii=False)  # storable as is


def test_no_fuji_scene_when_fuji_is_hidden():
    ranked = cp.candidates(_facts(theme="lunch", kind="overcast", fuji=False))
    fuji = next(c for c in ranked if c["scene"] == "fuji")
    assert any("看不见" in w for w in fuji["why"])


def test_tie_in_songs_pull_towards_the_coast():
    tracks = [{"id": str(i)} for i in range(10)]
    p = cp.plan(_facts(theme="night", tracks=tracks, focus_hits=5))
    assert p["scene"] in cp.FOCUS_SCENES


def test_the_last_scene_is_not_repeated_without_reason():
    first = cp.plan(_facts(theme="lunch"))["scene"]
    again = cp.candidates(_facts(theme="lunch", recent_scenes=[first]))
    assert any("上一期刚用过" in w for w in next(c for c in again if c["scene"] == first)["why"])


def test_seasonal_overlays():
    assert "momiji" in _facts(day="2026-12-04")["overlays"]
    assert "christmas" in _facts(theme="night", day="2026-12-24")["overlays"]
    assert "christmas" not in _facts(theme="lunch", day="2026-12-24")["overlays"]
    assert "sakura" in _facts(theme="lunch", day="2027-04-01")["overlays"]
    assert "new_year" in _facts(theme="commute", day="2027-01-01")["overlays"]


def test_sun_out_of_view_is_not_drawn():
    p = cp.plan(_facts(theme="commute", day="2026-12-04"))
    # 07:00 sun is in the east-southeast; the coast scenes look west-southwest
    if p["scene"] in ("shonan", "shichirigahama"):
        assert not p["bodies"]["sun"]["show"]


def test_final_keeps_the_scene_unless_the_weather_flips():
    tracks = [{"id": "a", "plays": 3, "new": False}, {"id": "b", "plays": 0, "new": True}]
    pre = cp.plan(_facts(kind="clear"))
    same = cp.finalize(pre, _facts(kind="partly"), tracks)
    assert same["scene"] == pre["scene"] and same["stage"] == "final"
    assert same["highlights"] == {"new": [1], "most_played": 0, "focus": []}
    wet = cp.finalize(pre, _facts(kind="rain", fuji=False), tracks)
    assert "重新选景" in wet["why"][0] and not cp.validate(wet)


def test_a_model_may_only_choose_among_the_top_three():
    f = _facts()
    top = [c["scene"] for c in cp.candidates(f)[:3]]
    good = cp.plan(f, choose=cp.llm_chooser(lambda _: json.dumps({"scene": top[2], "why": "x"})))
    assert good["scene"] == top[2] and good["source"] == "model"
    bad = cp.plan(f, choose=cp.llm_chooser(lambda _: '{"scene": "mars"}'))
    assert bad["source"] == "rules" and bad["scene"] == top[0]
    broken = cp.plan(f, choose=cp.llm_chooser(lambda _: "no json"))
    assert broken["source"] == "rules"

    def boom(_):
        raise RuntimeError

    assert cp.plan(f, choose=cp.llm_chooser(boom))["source"] == "rules"
