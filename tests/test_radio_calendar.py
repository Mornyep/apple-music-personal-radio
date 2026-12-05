import datetime as dt
import json

import pytest

from applemusic_mcp.radio import calendar_source as cal
from applemusic_mcp.radio import config
from applemusic_mcp.radio.store import Store

DAY = dt.date(2026, 11, 10)
ON = {"calendar": {"enabled": True, "days": 3}}
RAW = [
    {
        "title": "  期末\n考试 ",
        "start": "2026-11-11T00:30:00.000Z",
        "end": "2026-11-11T02:30:00.000Z",
        "all_day": False,
    },
    {
        "title": "江之岛",
        "start": "2026-11-10T15:00:00.000Z",
        "end": "2026-11-12T15:00:00.000Z",
        "all_day": True,
    },
    {
        "title": "",
        "start": "2026-11-10T01:00:00.000Z",
        "end": "2026-11-10T02:00:00.000Z",
        "all_day": False,
    },
    {"title": "坏的", "start": "不是时间", "end": "x", "all_day": False},
]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    __import__("time").tzset()
    return Store(tmp_path / "radio.sqlite3")


def test_events_are_reduced_to_title_and_local_times(store, monkeypatch):
    seen = []
    monkeypatch.setattr(
        cal, "_run_script", lambda script, *args: seen.append(args) or json.dumps(RAW)
    )
    events = cal.read_events(dt.datetime(2026, 11, 10), dt.datetime(2026, 11, 13))
    assert seen == [("2026-11-10T00:00:00", "2026-11-13T00:00:00")]
    assert events == [
        {
            "title": "江之岛",
            "date": "2026-11-11",
            "time": None,
            "until": "2026-11-12",
            "all_day": True,
        },
        {
            "title": "期末 考试",
            "date": "2026-11-11",
            "time": "09:30",
            "until": None,
            "all_day": False,
        },
    ]
    assert all(set(e) == {"title", "date", "time", "until", "all_day"} for e in events)


def test_script_only_reads():
    for forbidden in (
        "make(",
        "delete",
        ".push({title: e.summary(), start: e.startDate(), end: e.endDate(), all_day: e.alldayEvent(), ",
    ):
        assert forbidden not in cal.SCRIPT
    for field in ("location", "description", "attendees", "url"):
        assert field not in cal.SCRIPT
    assert (
        "app.quit()" in cal.SCRIPT and "wasRunning" in cal.SCRIPT
    )  # closes Calendar only if it opened it


def test_read_once_a_day_and_off_by_default(store, monkeypatch):
    calls = []
    monkeypatch.setattr(
        cal, "_run_script", lambda script, *args: calls.append(1) or json.dumps(RAW)
    )
    assert cal.upcoming(store, {}, DAY) == [] and calls == []
    first = cal.upcoming(store, ON, DAY)
    assert len(first) == 2 and cal.upcoming(store, ON, DAY) == first and len(calls) == 1


def test_failure_is_quiet_and_retried_only_after_a_while(store, monkeypatch):
    calls = []

    def boom(script, *args):
        calls.append(1)
        raise RuntimeError("not authorised")

    monkeypatch.setattr(cal, "_run_script", boom)
    at = dt.datetime(2026, 11, 10, 7, 0)
    assert cal.upcoming(store, ON, DAY, at) == []
    assert cal.upcoming(store, ON, DAY, at + dt.timedelta(hours=1)) == [] and len(calls) == 1
    assert cal.upcoming(store, ON, DAY, at + dt.timedelta(hours=7)) == [] and len(calls) == 2


def test_config_and_default_guard(store):
    import tomllib

    settings = config.validate(tomllib.loads(config.DEFAULT_TEXT))
    assert settings["calendar"] == {"enabled": True, "days": 3}
    assert (
        config.validate({"themes": {"a": {"program": "A", "refresh": "07:00"}}})["calendar"][
            "enabled"
        ]
        is False
    )
    assert cal.upcoming(store, ON, DAY) == []  # conftest's guard raises; the failure stays quiet


# --- repeating events ---------------------------------------------------------------------------

JST = dt.timezone(dt.timedelta(hours=9))


def at(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=JST)


def days(first, rule, start, end):
    found = cal.occurrences(at(first), rule, at(start), at(end))
    return None if found is None else [m.strftime("%Y-%m-%d %H:%M") for m in found]


def test_yearly_events_come_round_again(store):
    birthday = ("2000-01-13T00:00", "FREQ=YEARLY;INTERVAL=1")
    assert days(*birthday, "2027-01-12T00:00", "2027-01-15T00:00") == ["2027-01-13 00:00"]
    assert days(*birthday, "2026-11-10T00:00", "2026-11-13T00:00") == []
    counted = ("2025-11-03T00:00", "FREQ=YEARLY;INTERVAL=1;COUNT=5")
    assert days(*counted, "2029-11-01T00:00", "2029-11-05T00:00") == ["2029-11-03 00:00"]
    assert days(*counted, "2030-11-01T00:00", "2030-11-05T00:00") == []  # five times, then over
    monday = ("2025-10-13T00:00", "FREQ=YEARLY;INTERVAL=1;COUNT=5;BYMONTH=10;BYDAY=2MO")
    assert days(*monday, "2026-10-01T00:00", "2026-11-01T00:00") == ["2026-10-12 00:00"]
    leap = ("2024-02-29T09:00", "FREQ=YEARLY")
    assert days(*leap, "2025-01-01T00:00", "2028-12-31T00:00") == ["2028-02-29 09:00"]
    every_other = ("2024-06-01T00:00", "FREQ=YEARLY;INTERVAL=2")
    assert days(*every_other, "2025-01-01T00:00", "2027-01-01T00:00") == ["2026-06-01 00:00"]


def test_weekly_monthly_and_daily_rules(store):
    lesson = ("2026-10-05T10:50", "FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,WE")  # first one is a Monday
    assert days(*lesson, "2026-11-10T00:00", "2026-11-17T00:00") == [
        "2026-11-11 10:50",
        "2026-11-16 10:50",
    ]
    fortnight = ("2026-11-02T18:00", "FREQ=WEEKLY;INTERVAL=2")
    assert days(*fortnight, "2026-11-03T00:00", "2026-12-01T00:00") == [
        "2026-11-16 18:00",
        "2026-11-30 18:00",
    ]
    until = ("2026-10-05T10:50", "FREQ=WEEKLY;UNTIL=20261109T145959Z")  # ends 9 Nov, local time
    assert days(*until, "2026-11-01T00:00", "2026-12-01T00:00") == [
        "2026-11-02 10:50",
        "2026-11-09 10:50",
    ]
    until_day = ("2026-10-05T10:50", "FREQ=WEEKLY;UNTIL=20261109")
    assert days(*until_day, "2026-11-05T00:00", "2026-12-01T00:00") == ["2026-11-09 10:50"]
    rent = ("2026-01-31T09:00", "FREQ=MONTHLY;INTERVAL=1")  # months without a 31st are skipped
    assert days(*rent, "2026-02-01T00:00", "2026-06-01T00:00") == [
        "2026-03-31 09:00",
        "2026-05-31 09:00",
    ]
    last_friday = ("2026-01-30T20:00", "FREQ=MONTHLY;BYDAY=-1FR")
    assert days(*last_friday, "2026-11-01T00:00", "2026-12-31T00:00") == [
        "2026-11-27 20:00",
        "2026-12-25 20:00",
    ]
    pills = ("2026-11-01T08:00", "FREQ=DAILY;INTERVAL=3;COUNT=4")
    assert days(*pills, "2026-11-01T00:00", "2026-12-01T00:00") == [
        "2026-11-01 08:00",
        "2026-11-04 08:00",
        "2026-11-07 08:00",
        "2026-11-10 08:00",
    ]


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=MONTHLY;BYDAY=1MO,3MO",
        "FREQ=MONTHLY;BYSETPOS=-1;BYDAY=MO,TU,WE,TH,FR",
        "FREQ=YEARLY;BYMONTH=3,9",
        "FREQ=YEARLY;BYDAY=2MO",
        "FREQ=MONTHLY;BYMONTHDAY=15",  # the event itself starts on the 10th
        "FREQ=HOURLY",
        "FREQ=WEEKLY;INTERVAL=0",
        "FREQ=WEEKLY;UNTIL=someday",
        "INTERVAL=2",
        "",
        "FREQ=WEEKLY;FREQ=DAILY",
    ],
)
def test_a_rule_that_is_not_fully_understood_is_never_guessed(store, rule):
    assert days("2026-11-10T09:00", rule, "2026-11-01T00:00", "2027-11-01T00:00") is None


def test_repeating_events_show_up_on_the_days_they_fall(store, monkeypatch):
    raw = [
        {
            "title": "妈妈生日",
            "start": "2000-11-10T15:00:00.000Z",  # 11 November, all day, Tokyo
            "end": "2000-11-11T14:59:59.000Z",
            "all_day": True,
            "rule": "FREQ=YEARLY;INTERVAL=1",
        },
        {
            "title": "日语课",
            "start": "2026-10-05T01:50:00.000Z",  # Mondays 10:50
            "end": "2026-10-05T04:30:00.000Z",
            "all_day": False,
            "rule": "FREQ=WEEKLY;BYDAY=MO,TH",
            "excluded": ["2026-11-12T01:50:00.000Z"],  # this Thursday is cancelled
        },
        {
            "title": "日语课",  # the same lesson, seen through a second calendar
            "start": "2026-10-05T01:50:00.000Z",
            "end": "2026-10-05T04:30:00.000Z",
            "all_day": False,
            "rule": "FREQ=WEEKLY;BYDAY=MO,TH",
            "excluded": ["2026-11-12T01:50:00.000Z"],
        },
        {
            "title": "看不懂的规则",
            "start": "2026-11-10T01:00:00.000Z",
            "end": "2026-11-10T02:00:00.000Z",
            "all_day": False,
            "rule": "FREQ=MONTHLY;BYSETPOS=2;BYDAY=TU",
        },
        {
            "title": "早就结束的",
            "start": "2020-11-10T01:00:00.000Z",
            "end": "2020-11-10T02:00:00.000Z",
            "all_day": False,
            "rule": "FREQ=YEARLY;COUNT=3",
        },
    ]
    monkeypatch.setattr(cal, "_run_script", lambda *a: json.dumps(raw))
    start = dt.datetime(2026, 11, 10)
    assert cal.read_events(start, start + dt.timedelta(days=7)) == [
        {"title": "妈妈生日", "date": "2026-11-11", "time": None, "until": None, "all_day": True},
        {"title": "日语课", "date": "2026-11-16", "time": "10:50", "until": None, "all_day": False},
    ]


def test_script_reads_repeating_events_without_writing():
    assert "recurrence" in cal.SCRIPT and "excludedDates" in cal.SCRIPT
    for word in ("make(", "delete", ".push(app", "summary =", "save("):
        assert word not in cal.SCRIPT
