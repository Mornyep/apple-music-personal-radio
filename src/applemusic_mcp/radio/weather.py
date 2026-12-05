"""One day's weather from Open-Meteo, compact enough for the DJ to read.

Open-Meteo needs no key, and one GET returns the daily aggregates plus hourly values for the
requested day. The response shape was checked against the live API (Tokyo, 2026-11-10):
``daily`` and ``hourly`` hold parallel arrays keyed by ``time`` ("YYYY-MM-DD" and
"YYYY-MM-DDTHH:00", local to ``timezone``); single values may be null.

Errors carry only a short code (never the URL or upstream text), so they are safe to log or
hand to a prompt. Representative hours: morning 08:00, noon 12:00, evening 18:00.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import requests

API_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT = (5, 15)  # (connect, read) seconds
_DAILY = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
    "precipitation_sum",
)
_HOURLY = ("temperature_2m", "precipitation_probability", "weather_code")
_SLICES = (("morning", 8), ("noon", 12), ("evening", 18))
_WMO_ZH = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "阵雨", 81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "阵雪",
    95: "雷雨", 96: "雷雨伴冰雹", 99: "雷雨伴冰雹",
}  # fmt: skip


class WeatherError(Exception):
    """A forecast failure; ``code`` is REQUEST_FAILED, HTTP_<status>, INVALID_RESPONSE or
    OUT_OF_RANGE."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def describe(code: int | None) -> str:
    """Chinese label for a WMO weather interpretation code."""
    return _WMO_ZH.get(code, "未知") if code is not None else "未知"


def _num(value: Any) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    return value


def _code(value: Any) -> int | None:
    value = _num(value)
    return None if value is None else int(value)


def _parse(data: Any, day: dt.date) -> dict:
    daily, hourly = data["daily"], data["hourly"]
    try:
        i = daily["time"].index(day.isoformat())
    except ValueError:
        raise WeatherError("OUT_OF_RANGE") from None
    code = _code(daily["weather_code"][i])
    result: dict[str, Any] = {
        "date": day.isoformat(),
        "description": describe(code),
        "code": code,
        "temp_max": _num(daily["temperature_2m_max"][i]),
        "temp_min": _num(daily["temperature_2m_min"][i]),
        "precipitation_probability": _num(daily["precipitation_probability_max"][i]),
        "precipitation_mm": _num(daily["precipitation_sum"][i]),
    }
    hours = {stamp: n for n, stamp in enumerate(hourly["time"])}
    for name, hour in _SLICES:
        n = hours.get(f"{day.isoformat()}T{hour:02d}:00")
        if n is None:
            result[name] = None
            continue
        slice_code = _code(hourly["weather_code"][n])
        result[name] = {
            "hour": hour,
            "temperature": _num(hourly["temperature_2m"][n]),
            "precipitation_probability": _num(hourly["precipitation_probability"][n]),
            "description": describe(slice_code),
            "code": slice_code,
        }
    return result


def forecast(
    latitude: float,
    longitude: float,
    day: dt.date,
    timezone: str = "Asia/Tokyo",
    session: Any = None,
) -> dict:
    """Forecast for ``day`` at the given place with one request; raises ``WeatherError``.

    ``session`` is anything with ``requests``-style ``.get`` (injectable for tests).
    """
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "timezone": timezone,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
        "daily": ",".join(_DAILY),
        "hourly": ",".join(_HOURLY),
    }
    http = session if session is not None else requests
    try:
        resp = http.get(API_URL, params=params, timeout=TIMEOUT, allow_redirects=False)
    except Exception:
        raise WeatherError("REQUEST_FAILED") from None
    status = getattr(resp, "status_code", None)
    if status != 200:
        raise WeatherError(f"HTTP_{status}" if isinstance(status, int) else "INVALID_RESPONSE")
    try:
        data = resp.json()
    except Exception:
        raise WeatherError("INVALID_RESPONSE") from None
    try:
        return _parse(data, day)
    except WeatherError:
        raise
    except Exception:
        raise WeatherError("INVALID_RESPONSE") from None
