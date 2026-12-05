"""Calendar facts for one civil day in Japan: the DJ's answer to "what kind of day is it".

Everything is derived locally from rules (no per-year tables, no network), so it keeps
working in years nobody typed in:

* Solar terms: the Sun's apparent ecliptic longitude from Meeus, *Astronomical Algorithms*
  ch. 25 (low-precision series, ~0.01 deg), a Newton search for each 15-degree crossing,
  then the instant (Delta T fixed at 69 s) as a JST civil date. Instants are typically within
  ~15 minutes of the official ones, so a term beginning that close to JST midnight may land on
  the neighbouring day. Such borderline terms in 2024-2040 (computed within 20 min of
  midnight): 2024-08-22 处暑, 2024-12-07 大雪, 2025-12-22 冬至, 2030-02-18 雨水,
  2030-06-05 芒种, 2031-10-23 霜降, 2031-11-07 立冬, 2039-05-06 立夏, 2039-08-08 立秋.
  Every 2024-2040 equinox is at least ~24 min from midnight and matches the standard
  equinox-day formula, so 春分の日/秋分の日 are reliable in that range. Dates are JST, so a
  term starting 23:00-24:00 Beijing time (e.g. 2026 芒种) is one day later than in Chinese
  almanacs.
* Japanese national holidays follow the current 祝日法 (as amended for 2020 onwards):
  fixed days, Happy Monday, astronomical equinoxes, 振替休日 (Art. 3-2) and 国民の休日
  (Art. 3-3). One-off special years and future law changes are not modelled.
* Lunar dates come from macOS Foundation's Chinese calendar (pyobjc). Without Foundation the
  ``lunar`` field is None and lunar festivals are silently absent; 清明/冬至 still appear
  because they are solar terms.

Out of scope: 梅雨入り/梅雨明け and 初雪 are declared by JMA from weather observations,
not by the calendar, so they never appear here.
"""

from __future__ import annotations

import datetime as dt
import functools
import math
import re
from typing import Any, Sequence

try:  # Optional: only present on macOS with pyobjc.
    import Foundation as _Foundation
except Exception:  # pragma: no cover - depends on the platform
    _Foundation = None

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_SEASONS_ZH = ("春", "夏", "秋", "冬")
# Index i begins when the Sun's apparent longitude reaches i * 15 degrees.
_TERMS_ZH = (
    "春分", "清明", "谷雨", "立夏", "小满", "芒种", "夏至", "小暑", "大暑", "立秋", "处暑", "白露",
    "秋分", "寒露", "霜降", "立冬", "小雪", "大雪", "冬至", "小寒", "大寒", "立春", "雨水", "惊蛰",
)  # fmt: skip
_SEASON_START = {21: 0, 3: 1, 9: 2, 15: 3}  # 立春/立夏/立秋/立冬 -> season index
_SEASON_KEYS = ("spring", "summer", "autumn", "winter")
_LUNAR_MONTHS = (
    "正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月",
)  # fmt: skip
_DIGITS = "一二三四五六七八九十"
_LUNAR_DAYS = tuple(
    ["初" + c for c in _DIGITS]
    + ["十" + c for c in _DIGITS[:9]]
    + ["二十"]
    + ["廿" + c for c in _DIGITS[:9]]
    + ["三十"]
)
_YEAR_DAYS = 365.2422
_DELTA_T_DAYS = 69.0 / 86400  # TT - UT, adequate for the 2020s-2040s
_JD_ORDINAL = 1721424.5  # Julian Day at 00:00 UT == date.toordinal() + this
_JST_DAYS = 9 / 24


# --- solar terms -------------------------------------------------------------------------


def _sun_longitude(jde: float) -> float:
    """Apparent geometric longitude of the Sun in degrees (Meeus ch. 25, low precision)."""
    t = (jde - 2451545.0) / 36525
    mean = 280.46646 + 36000.76983 * t + 0.0003032 * t * t
    m = math.radians(357.52911 + 35999.05029 * t - 0.0001537 * t * t)
    center = (
        (1.914602 - 0.004817 * t - 0.000014 * t * t) * math.sin(m)
        + (0.019993 - 0.000101 * t) * math.sin(2 * m)
        + 0.000289 * math.sin(3 * m)
    )
    omega = math.radians(125.04 - 1934.136 * t)
    return (mean + center - 0.00569 - 0.00478 * math.sin(omega)) % 360


@functools.lru_cache(maxsize=64)
def _solar_terms(year: int) -> tuple[tuple[dt.date, int], ...]:
    """(JST start date, term index) for the 24 terms of Gregorian ``year``, in date order."""
    out = []
    for index in range(24):
        offset = index * 15 * _YEAR_DAYS / 360
        if index >= 19:  # 小寒..惊蛰 fall before the March equinox of the same year
            offset -= _YEAR_DAYS
        jde = dt.date(year, 3, 20).toordinal() + _JD_ORDINAL + offset
        for _ in range(20):
            step = ((index * 15 - _sun_longitude(jde) + 180) % 360 - 180) * _YEAR_DAYS / 360
            jde += step
            if abs(step) < 1e-6:
                break
        local = jde - _DELTA_T_DAYS + _JST_DAYS - _JD_ORDINAL
        out.append((dt.date.fromordinal(math.floor(local)), index))
    return tuple(sorted(out))


def _term_dates(year: int) -> dict[int, dt.date]:
    return {index: start for start, index in _solar_terms(year)}


def _current_term(day: dt.date) -> tuple[dt.date, int]:
    for start, index in reversed(_solar_terms(day.year - 1) + _solar_terms(day.year)):
        if start <= day:
            return start, index
    raise AssertionError("unreachable: the previous year's 冬至 always precedes")


# --- lunar calendar ----------------------------------------------------------------------


@functools.lru_cache(maxsize=4)
def _calendars(foundation: Any) -> tuple[Any, Any]:
    tz = foundation.NSTimeZone.timeZoneWithName_("Asia/Tokyo")
    pair = []
    for ident in (foundation.NSCalendarIdentifierGregorian, foundation.NSCalendarIdentifierChinese):
        cal = foundation.NSCalendar.alloc().initWithCalendarIdentifier_(ident)
        cal.setTimeZone_(tz)
        pair.append(cal)
    return pair[0], pair[1]


def _lunar(day: dt.date) -> tuple[int, int, bool] | None:
    """(month, day, is_leap_month) in the Chinese calendar, or None if unavailable."""
    if _Foundation is None:
        return None
    try:
        gregorian, chinese = _calendars(_Foundation)
        comps = _Foundation.NSDateComponents.alloc().init()
        comps.setYear_(day.year)
        comps.setMonth_(day.month)
        comps.setDay_(day.day)
        comps.setHour_(12)  # noon JST: far from any day boundary
        units = _Foundation.NSCalendarUnitMonth | _Foundation.NSCalendarUnitDay
        got = chinese.components_fromDate_(units, gregorian.dateFromComponents_(comps))
        return int(got.month()), int(got.day()), bool(got.isLeapMonth())
    except Exception:
        return None


def _lunar_label(month: int, day: int, leap: bool) -> str:
    return ("闰" if leap else "") + _LUNAR_MONTHS[month - 1] + _LUNAR_DAYS[day - 1]


# --- occasions ---------------------------------------------------------------------------


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    return first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


@functools.lru_cache(maxsize=64)
def _jp_holidays(year: int) -> dict[dt.date, tuple[str, str]]:
    """date -> (key, name) for Japanese national holidays and substitute days of ``year``."""
    d, terms = dt.date, _term_dates(year)
    shukujitsu = {
        d(year, 1, 1): ("ganjitsu", "元日"),
        _nth_weekday(year, 1, 0, 2): ("seijin", "成人の日"),
        d(year, 2, 11): ("kenkoku", "建国記念の日"),
        d(year, 2, 23): ("tenno", "天皇誕生日"),
        terms[0]: ("shunbun", "春分の日"),
        d(year, 4, 29): ("showa", "昭和の日"),
        d(year, 5, 3): ("kenpo", "憲法記念日"),
        d(year, 5, 4): ("midori", "みどりの日"),
        d(year, 5, 5): ("kodomo", "こどもの日"),
        _nth_weekday(year, 7, 0, 3): ("umi", "海の日"),
        d(year, 8, 11): ("yama", "山の日"),
        _nth_weekday(year, 9, 0, 3): ("keiro", "敬老の日"),
        terms[12]: ("shubun", "秋分の日"),
        _nth_weekday(year, 10, 0, 2): ("sports", "スポーツの日"),
        d(year, 11, 3): ("bunka", "文化の日"),
        d(year, 11, 23): ("kinro", "勤労感謝の日"),
    }
    one = dt.timedelta(days=1)
    holidays = dict(shukujitsu)
    for day in shukujitsu:  # Art. 3-3: a plain day squeezed between two 祝日
        if day + one not in shukujitsu and day + 2 * one in shukujitsu:
            holidays[day + one] = ("kokumin", "国民の休日")
    for day in shukujitsu:  # Art. 3-2: a 祝日 on Sunday moves to the next non-祝日
        if day.weekday() == 6:
            sub = day + one
            while sub in shukujitsu:
                sub += one
            holidays.setdefault(sub, ("furikae", "振替休日"))
    return holidays


_JP_FIXED = {
    (2, 14): ("valentine", "バレンタインデー"),
    (3, 3): ("hinamatsuri", "ひな祭り"),
    (3, 14): ("white_day", "ホワイトデー"),
    (7, 7): ("tanabata", "七夕"),
    (10, 31): ("halloween", "ハロウィン"),
    (11, 15): ("shichigosan", "七五三"),
    (12, 24): ("christmas_eve", "クリスマスイブ"),
    (12, 25): ("christmas", "クリスマス"),
    (12, 31): ("omisoka", "大晦日"),
}
_JP_RANGES = (  # inclusive (start, end) as (month, day); お花見 is a rough Tokyo-area window
    ((1, 1), (1, 3), "shogatsu", "正月"),
    ((3, 25), (4, 8), "hanami", "お花見シーズン（目安）"),
    ((8, 13), (8, 16), "obon", "お盆"),
)
_CN_LUNAR = {
    (1, 1): ("chunjie", "春节"),
    (1, 15): ("yuanxiao", "元宵节"),
    (5, 5): ("duanwu", "端午节"),
    (7, 7): ("qixi", "七夕节"),
    (8, 15): ("zhongqiu", "中秋节"),
    (9, 9): ("chongyang", "重阳节"),
}


def _parse_anniversaries(items: Sequence[Any]) -> list[tuple[int, int, str]]:
    out = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        date, name = item.get("date"), item.get("name")
        if not (isinstance(date, str) and isinstance(name, str) and name.strip()):
            continue
        if not re.fullmatch(r"\d{2}-\d{2}", date):
            continue
        month, day = int(date[:2]), int(date[3:])
        try:
            dt.date(2000, month, day)  # leap year, so 02-29 is accepted
        except ValueError:
            continue
        out.append((month, day, name.strip()))
    return out


def _occasions(day: dt.date, anniversaries: list[tuple[int, int, str]]) -> list[dict]:
    found: list[tuple[str, str, str]] = []  # (kind, key, name)
    if day in _jp_holidays(day.year):
        key, name = _jp_holidays(day.year)[day]
        found.append(("jp_holiday", key, name))

    md, terms = (day.month, day.day), _term_dates(day.year)
    seasonal = [(key, name) for start, end, key, name in _JP_RANGES if start <= md <= end]
    if md in _JP_FIXED:
        seasonal.append(_JP_FIXED[md])
    if day == terms[21] - dt.timedelta(days=1):
        seasonal.append(("setsubun", "節分"))
    if day == _nth_weekday(day.year, 5, 6, 2):
        seasonal.append(("mothers_day", "母の日"))
    found += [("jp_seasonal", key, name) for key, name in seasonal]

    lunar = _lunar(day)
    if lunar is not None and not lunar[2] and lunar[:2] in _CN_LUNAR:
        found.append(("cn_festival", *_CN_LUNAR[lunar[:2]]))
    if lunar is not None and _lunar(day + dt.timedelta(days=1)) == (1, 1, False):
        found.append(("cn_festival", "chuxi", "除夕"))
    if day == terms[1]:
        found.append(("cn_festival", "qingming", "清明节"))
    if day == terms[18]:
        found.append(("cn_festival", "dongzhi", "冬至节"))

    for index, start in terms.items():
        if start == day:
            found.append(("solar_term", f"term{index * 15:03d}", _TERMS_ZH[index]))
            if index in _SEASON_START:
                season = _SEASON_START[index]
                found.append(("season_change", _SEASON_KEYS[season], "入" + _SEASONS_ZH[season]))

    for month, mday, name in anniversaries:
        if md == (month, mday):
            found.append(("anniversary", f"{month:02d}-{mday:02d}:{name}", name))

    return [{"key": f"{kind}:{key}", "name": name, "kind": kind} for kind, key, name in found]


# --- public API --------------------------------------------------------------------------


def day_facts(day: dt.date, anniversaries: Sequence[dict] = ()) -> dict:
    """Describe a JST civil ``day`` as a JSON-serialisable dict for the DJ.

    ``upcoming`` lists occasions starting in the next 7 days (``in_days`` 1-7), once per
    occasion at its nearest day; multi-day occasions already running today are left out.
    Lunar month names follow the folk style: 正月 ... 十月, 冬月, 腊月, with a 闰 prefix.
    Anniversaries are ``{"date": "MM-DD", "name": ...}``; malformed items are ignored and a
    02-29 anniversary only matches in leap years.
    """
    parsed = _parse_anniversaries(anniversaries)
    term_start, term_index = _current_term(day)
    lunar = _lunar(day)
    occasions = _occasions(day, parsed)

    seen = {occ["key"] for occ in occasions}
    upcoming = []
    for ahead in range(1, 8):
        for occ in _occasions(day + dt.timedelta(days=ahead), parsed):
            if occ["key"] not in seen:
                seen.add(occ["key"])
                upcoming.append({"name": occ["name"], "kind": occ["kind"], "in_days": ahead})

    return {
        "date": day.isoformat(),
        "weekday": day.weekday(),
        "weekday_zh": _WEEKDAYS_ZH[day.weekday()],
        "is_weekend": day.weekday() >= 5,
        "is_jp_holiday": day in _jp_holidays(day.year),
        "season_zh": _SEASONS_ZH[(term_index - 21) % 24 // 6],
        "solar_term": _TERMS_ZH[term_index] if term_start == day else None,
        "current_solar_term": _TERMS_ZH[term_index],
        "days_into_term": (day - term_start).days,
        "lunar": (
            None
            if lunar is None
            else {
                "month": lunar[0],
                "day": lunar[1],
                "leap": lunar[2],
                "label": _lunar_label(*lunar),
            }
        ),
        "occasions": occasions,
        "upcoming": upcoming,
    }
