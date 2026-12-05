"""Tests for the day almanac. Expected dates were checked independently: lunar ones against
macOS Foundation's Chinese calendar, Japanese holidays by walking the 祝日法 rules by hand."""

import datetime as dt
import json

import pytest

from applemusic_mcp.radio import almanac

# The lunar calendar comes from macOS's Foundation; elsewhere ``lunar`` is None by design.
needs_lunar = pytest.mark.skipif(
    almanac._Foundation is None, reason="the lunar calendar needs macOS Foundation (pyobjc)"
)

D = dt.date.fromisoformat


def _kinds(facts, kind):
    return [o["name"] for o in facts["occasions"] if o["kind"] == kind]


def _holidays(year):
    out = {}
    day = dt.date(year, 1, 1)
    while day.year == year:
        names = _kinds(almanac.day_facts(day), "jp_holiday")
        if names:
            out[day.isoformat()[5:]] = names[0]
        day += dt.timedelta(days=1)
    return out


# --- Chinese festivals / lunar calendar ---------------------------------------------------


@needs_lunar
@pytest.mark.parametrize(
    "day, name",
    [
        ("2026-02-17", "春节"),
        ("2026-03-03", "元宵节"),
        ("2026-04-05", "清明节"),
        ("2026-06-19", "端午节"),
        ("2026-08-19", "七夕节"),
        ("2026-09-25", "中秋节"),
        ("2026-10-18", "重阳节"),
        ("2026-12-22", "冬至节"),
        ("2027-02-05", "除夕"),  # the 12th month of that lunar year has only 29 days
        ("2027-02-06", "春节"),
        ("2030-02-03", "春节"),
        ("2030-06-05", "端午节"),
    ],
)
def test_chinese_festivals(day, name):
    assert name in _kinds(almanac.day_facts(D(day)), "cn_festival")


@needs_lunar
def test_chuxi_is_only_the_eve():
    assert "除夕" not in _kinds(almanac.day_facts(D("2027-02-04")), "cn_festival")
    assert "除夕" in _kinds(almanac.day_facts(D("2026-02-16")), "cn_festival")


@needs_lunar
def test_lunar_label_and_leap_months():
    assert almanac.day_facts(D("2026-11-10"))["lunar"] == {
        "month": 10,
        "day": 2,
        "leap": False,
        "label": "十月初二",
    }
    assert almanac.day_facts(D("2023-03-22"))["lunar"]["label"] == "闰二月初一"
    leap = almanac.day_facts(D("2025-07-25"))["lunar"]
    assert leap == {"month": 6, "day": 1, "leap": True, "label": "闰六月初一"}
    assert almanac.day_facts(D("2027-02-05"))["lunar"]["label"] == "腊月廿九"
    assert almanac.day_facts(D("2026-12-22"))["lunar"]["label"] == "冬月十四"


@needs_lunar
def test_leap_month_does_not_repeat_festival():
    # 2028 has a leap 5th month: 端午 is on the regular 5/5 (05-28), not the leap one (06-27).
    assert "端午节" in _kinds(almanac.day_facts(D("2028-05-28")), "cn_festival")
    leap_day = almanac.day_facts(D("2028-06-27"))
    assert leap_day["lunar"]["leap"] is True
    assert "端午节" not in _kinds(leap_day, "cn_festival")


# --- solar terms and seasons --------------------------------------------------------------


@pytest.mark.parametrize(
    "day, term",
    [
        ("2026-02-04", "立春"),
        ("2026-03-20", "春分"),
        ("2026-04-05", "清明"),
        ("2026-05-05", "立夏"),
        ("2026-06-21", "夏至"),
        ("2026-08-07", "立秋"),
        ("2026-09-23", "秋分"),
        ("2026-11-07", "立冬"),
        ("2026-12-22", "冬至"),
        ("2027-02-04", "立春"),
        ("2027-03-21", "春分"),
        ("2030-03-20", "春分"),
    ],
)
def test_solar_terms_begin_on_jst_date(day, term):
    facts = almanac.day_facts(D(day))
    assert facts["solar_term"] == term
    assert facts["current_solar_term"] == term
    assert facts["days_into_term"] == 0
    assert term in _kinds(facts, "solar_term")


def test_every_year_has_24_distinct_terms():
    for year in (2024, 2026, 2033, 2040):
        terms = almanac._solar_terms(year)
        assert len({start for start, _ in terms}) == 24
        assert sorted(index for _, index in terms) == list(range(24))


def test_equinox_days_2024_2040_match_standard_formula():
    # The widely used equinox-day formula (valid 1980-2099) is an independent oracle.
    for year in range(2024, 2041):
        leap_adj = (year - 1980) // 4
        spring = int(20.8431 + 0.242194 * (year - 1980) - leap_adj)
        autumn = int(23.2488 + 0.242194 * (year - 1980) - leap_adj)
        assert "春分の日" in _kinds(almanac.day_facts(dt.date(year, 3, spring)), "jp_holiday")
        assert "秋分の日" in _kinds(almanac.day_facts(dt.date(year, 9, autumn)), "jp_holiday")


def test_season_change_occasions():
    facts = almanac.day_facts(D("2026-11-07"))
    assert _kinds(facts, "season_change") == ["入冬"]
    assert facts["season_zh"] == "冬"
    assert almanac.day_facts(D("2026-11-06"))["season_zh"] == "秋"
    assert almanac.day_facts(D("2026-02-04"))["season_zh"] == "春"
    assert almanac.day_facts(D("2026-02-03"))["season_zh"] == "冬"
    assert almanac.day_facts(D("2026-08-07"))["season_zh"] == "秋"
    assert _kinds(almanac.day_facts(D("2026-03-20")), "season_change") == []


def test_early_january_uses_previous_years_winter_solstice():
    facts = almanac.day_facts(D("2027-01-02"))
    assert facts["current_solar_term"] == "冬至"
    assert facts["days_into_term"] == 11
    assert facts["solar_term"] is None
    assert facts["season_zh"] == "冬"


def test_reference_day_2026_11_10():
    facts = almanac.day_facts(D("2026-11-10"))
    assert facts["date"] == "2026-11-10"
    assert (facts["weekday"], facts["weekday_zh"], facts["is_weekend"]) == (1, "周二", False)
    assert facts["is_jp_holiday"] is False
    assert _kinds(facts, "jp_holiday") == []
    assert facts["current_solar_term"] == "立冬"
    assert facts["days_into_term"] == 3
    assert facts["season_zh"] == "冬"
    assert facts["solar_term"] is None
    json.dumps(facts, ensure_ascii=False)


# --- Japanese holidays --------------------------------------------------------------------


def test_japanese_holidays_2026():
    assert _holidays(2026) == {
        "01-01": "元日",
        "01-12": "成人の日",
        "02-11": "建国記念の日",
        "02-23": "天皇誕生日",
        "03-20": "春分の日",
        "04-29": "昭和の日",
        "05-03": "憲法記念日",
        "05-04": "みどりの日",
        "05-05": "こどもの日",
        "05-06": "振替休日",  # 5/3 is a Sunday; 5/4 and 5/5 are already holidays
        "07-20": "海の日",
        "08-11": "山の日",
        "09-21": "敬老の日",
        "09-22": "国民の休日",  # squeezed between 敬老の日 and 秋分の日
        "09-23": "秋分の日",
        "10-12": "スポーツの日",
        "11-03": "文化の日",
        "11-23": "勤労感謝の日",
    }


def test_japanese_holidays_2027():
    assert _holidays(2027) == {
        "01-01": "元日",
        "01-11": "成人の日",
        "02-11": "建国記念の日",
        "02-23": "天皇誕生日",
        "03-21": "春分の日",
        "03-22": "振替休日",  # 春分の日 falls on a Sunday
        "04-29": "昭和の日",
        "05-03": "憲法記念日",
        "05-04": "みどりの日",
        "05-05": "こどもの日",
        "07-19": "海の日",
        "08-11": "山の日",
        "09-20": "敬老の日",
        "09-23": "秋分の日",  # 9/21-22 are not squeezed between two holidays
        "10-11": "スポーツの日",
        "11-03": "文化の日",
        "11-23": "勤労感謝の日",
    }


@pytest.mark.parametrize(
    "day, name",
    [
        ("2025-02-24", "振替休日"),  # 天皇誕生日 on Sunday
        ("2032-09-21", "国民の休日"),  # 敬老の日 9/20, 秋分の日 9/22
        ("2037-09-22", "国民の休日"),  # 敬老の日 9/21, 秋分の日 9/23
        ("2030-01-14", "成人の日"),
        ("2030-03-20", "春分の日"),
        ("2030-05-06", "振替休日"),  # こどもの日 on Sunday
        ("2040-02-23", "天皇誕生日"),
    ],
)
def test_holiday_rules_in_other_years(day, name):
    assert _kinds(almanac.day_facts(D(day)), "jp_holiday") == [name]


def test_no_spurious_kokumin_holiday():
    assert _kinds(almanac.day_facts(D("2027-09-21")), "jp_holiday") == []
    assert _kinds(almanac.day_facts(D("2027-09-22")), "jp_holiday") == []


# --- Japanese seasonal days ---------------------------------------------------------------


@pytest.mark.parametrize(
    "day, name",
    [
        ("2026-01-03", "正月"),
        ("2026-02-03", "節分"),
        ("2025-02-02", "節分"),  # 立春 2025-02-03
        ("2026-02-14", "バレンタインデー"),
        ("2026-03-03", "ひな祭り"),
        ("2026-03-14", "ホワイトデー"),
        ("2026-03-25", "お花見シーズン（目安）"),
        ("2026-04-08", "お花見シーズン（目安）"),
        ("2026-05-10", "母の日"),
        ("2030-05-12", "母の日"),
        ("2026-07-07", "七夕"),
        ("2026-08-16", "お盆"),
        ("2026-10-31", "ハロウィン"),
        ("2026-11-15", "七五三"),
        ("2026-12-24", "クリスマスイブ"),
        ("2026-12-25", "クリスマス"),
        ("2026-12-31", "大晦日"),
    ],
)
def test_japanese_seasonal_days(day, name):
    assert name in _kinds(almanac.day_facts(D(day)), "jp_seasonal")


def test_seasonal_boundaries():
    assert _kinds(almanac.day_facts(D("2026-01-04")), "jp_seasonal") == []
    assert _kinds(almanac.day_facts(D("2026-04-09")), "jp_seasonal") == []
    assert "節分" not in _kinds(almanac.day_facts(D("2025-02-03")), "jp_seasonal")


def test_occasion_keys_are_unique_when_names_overlap():
    for day in ("2026-04-05", "2026-07-07", "2026-11-07", "2026-12-22", "2026-01-01"):
        keys = [o["key"] for o in almanac.day_facts(D(day))["occasions"]]
        assert len(keys) == len(set(keys)), day
    kinds = {o["kind"] for o in almanac.day_facts(D("2026-04-05"))["occasions"]}
    assert kinds == {"jp_seasonal", "cn_festival", "solar_term"}


# --- upcoming and anniversaries -----------------------------------------------------------


def test_upcoming_lists_next_seven_days():
    upcoming = almanac.day_facts(D("2026-11-10"))["upcoming"]
    assert {"name": "七五三", "kind": "jp_seasonal", "in_days": 5} in upcoming
    assert all(1 <= item["in_days"] <= 7 for item in upcoming)
    # 小雪 (11-22) and 勤労感謝の日 (11-23) are beyond the window.
    assert not {"小雪", "勤労感謝の日"} & {item["name"] for item in upcoming}


def test_upcoming_crosses_new_year_and_dedupes_multi_day():
    upcoming = almanac.day_facts(D("2026-12-28"))["upcoming"]
    assert upcoming[:3] == [
        {"name": "大晦日", "kind": "jp_seasonal", "in_days": 3},
        {"name": "元日", "kind": "jp_holiday", "in_days": 4},
        {"name": "正月", "kind": "jp_seasonal", "in_days": 4},
    ]
    assert [item["name"] for item in upcoming].count("正月") == 1
    # Already running today, so not "upcoming".
    names = [item["name"] for item in almanac.day_facts(D("2026-08-13"))["upcoming"]]
    assert "お盆" not in names


def test_anniversaries_and_malformed_items():
    items = [
        {"date": "11-10", "name": "开播纪念日"},
        {"date": "11-12", "name": "生日"},
        {"date": "2026-11-10", "name": "bad format"},
        {"date": "13-01", "name": "bad month"},
        {"date": "02-30", "name": "bad day"},
        {"date": "11-10", "name": ""},
        {"date": 1110, "name": "not a string"},
        {"name": "missing date"},
        "not a dict",
        None,
    ]
    facts = almanac.day_facts(D("2026-11-10"), items)
    anniversaries = [o for o in facts["occasions"] if o["kind"] == "anniversary"]
    assert [o["name"] for o in anniversaries] == ["开播纪念日"]
    assert anniversaries[0]["key"].startswith("anniversary:")
    assert {"name": "生日", "kind": "anniversary", "in_days": 2} in facts["upcoming"]


def test_leap_day_anniversary():
    items = [{"date": "02-29", "name": "闰日"}]
    assert _kinds(almanac.day_facts(D("2028-02-29"), items), "anniversary") == ["闰日"]
    assert _kinds(almanac.day_facts(D("2027-02-28"), items), "anniversary") == []


# --- Foundation fallback ------------------------------------------------------------------


def test_without_foundation_lunar_is_absent_but_nothing_crashes(monkeypatch):
    monkeypatch.setattr(almanac, "_Foundation", None)
    facts = almanac.day_facts(D("2026-02-17"))
    assert facts["lunar"] is None
    assert _kinds(facts, "cn_festival") == []
    assert _kinds(almanac.day_facts(D("2027-02-05")), "cn_festival") == []
    # Solar-term based festivals do not need the lunar calendar.
    assert "清明节" in _kinds(almanac.day_facts(D("2026-04-05")), "cn_festival")
    assert "冬至节" in _kinds(almanac.day_facts(D("2026-12-22")), "cn_festival")
    json.dumps(almanac.day_facts(D("2026-11-10")), ensure_ascii=False)


def test_broken_foundation_degrades_to_no_lunar(monkeypatch):
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("boom")

    monkeypatch.setattr(almanac, "_Foundation", Broken())
    facts = almanac.day_facts(D("2026-09-25"))
    assert facts["lunar"] is None
    assert "中秋节" not in _kinds(facts, "cn_festival")


def test_everything_is_json_serialisable():
    day = D("2026-01-01")
    while day < D("2026-03-01"):
        json.dumps(almanac.day_facts(day, [{"date": "01-15", "name": "x"}]), ensure_ascii=False)
        day += dt.timedelta(days=1)
