"""Tests for the Open-Meteo forecast wrapper. No network: every call goes to a fake session.
The payload mirrors the shape observed from the live API on 2026-11-10 (numbers made up)."""

import datetime as dt

import pytest
import requests

from applemusic_mcp.radio import weather
from applemusic_mcp.radio.weather import WeatherError

DAY = dt.date(2026, 11, 10)
SECRET = "https://api.open-meteo.com/v1/forecast?latitude=35.68 secret-detail"


def _payload(day="2026-11-10"):
    hours = [f"{day}T{h:02d}:00" for h in range(24)]
    temps = [round(9.0 + 0.2 * h, 1) for h in range(24)]
    probs = [min(100, 10 + 4 * h) for h in range(24)]
    codes = [0] * 6 + [2] * 4 + [3] * 4 + [61] * 6 + [95] * 4
    return {
        "latitude": 35.7,
        "longitude": 139.75,
        "generationtime_ms": 0.2,
        "utc_offset_seconds": 32400,
        "timezone": "Asia/Tokyo",
        "timezone_abbreviation": "GMT+9",
        "elevation": 12.0,
        "hourly_units": {
            "time": "iso8601",
            "temperature_2m": "°C",
            "precipitation_probability": "%",
            "weather_code": "wmo code",
        },
        "hourly": {
            "time": hours,
            "temperature_2m": temps,
            "precipitation_probability": probs,
            "weather_code": codes,
        },
        "daily_units": {
            "time": "iso8601",
            "weather_code": "wmo code",
            "temperature_2m_max": "°C",
            "temperature_2m_min": "°C",
            "precipitation_probability_max": "%",
            "precipitation_sum": "mm",
        },
        "daily": {
            "time": [day],
            "weather_code": [63],
            "temperature_2m_max": [13.6],
            "temperature_2m_min": [7.4],
            "precipitation_probability_max": [85],
            "precipitation_sum": [6.2],
        },
    }


class FakeResponse:
    def __init__(self, status=200, body=None, json_error=None):
        self.status_code = status
        self._body = body
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise self._json_error
        return self._body


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, params=None, timeout=None, allow_redirects=True):
        self.calls.append(
            {"url": url, "params": params, "timeout": timeout, "allow_redirects": allow_redirects}
        )
        if self.error:
            raise self.error
        return self.response


def _fail(session, day=DAY):
    with pytest.raises(WeatherError) as info:
        weather.forecast(35.68, 139.76, day, session=session)
    err = info.value
    assert str(err) == err.code
    assert SECRET not in repr(err) and "open-meteo" not in repr(err)
    # No chained upstream exception may surface in a traceback either.
    assert err.__cause__ is None
    assert err.__context__ is None or err.__suppress_context__
    return err.code


def test_normal_response():
    session = FakeSession(FakeResponse(body=_payload()))
    result = weather.forecast(35.68, 139.76, DAY, session=session)
    assert result == {
        "date": "2026-11-10",
        "description": "中雨",
        "code": 63,
        "temp_max": 13.6,
        "temp_min": 7.4,
        "precipitation_probability": 85,
        "precipitation_mm": 6.2,
        "morning": {
            "hour": 8,
            "temperature": 10.6,
            "precipitation_probability": 42,
            "description": "多云",
            "code": 2,
        },
        "noon": {
            "hour": 12,
            "temperature": 11.4,
            "precipitation_probability": 58,
            "description": "阴",
            "code": 3,
        },
        "evening": {
            "hour": 18,
            "temperature": 12.6,
            "precipitation_probability": 82,
            "description": "小雨",
            "code": 61,
        },
    }
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == "https://api.open-meteo.com/v1/forecast"
    assert call["timeout"] == (5, 15)
    assert call["allow_redirects"] is False
    params = call["params"]
    assert (params["latitude"], params["longitude"], params["timezone"]) == (
        35.68,
        139.76,
        "Asia/Tokyo",
    )
    assert params["start_date"] == params["end_date"] == "2026-11-10"
    assert set(params["daily"].split(",")) == {
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_probability_max",
        "precipitation_sum",
    }
    assert set(params["hourly"].split(",")) == {
        "temperature_2m",
        "precipitation_probability",
        "weather_code",
    }


def test_nulls_and_unknown_codes_are_tolerated():
    body = _payload()
    body["daily"]["precipitation_probability_max"] = [None]
    body["daily"]["weather_code"] = [42]
    body["hourly"]["temperature_2m"][8] = None
    body["hourly"]["weather_code"][12] = None
    result = weather.forecast(35.68, 139.76, DAY, session=FakeSession(FakeResponse(body=body)))
    assert result["precipitation_probability"] is None
    assert result["description"] == "未知" and result["code"] == 42
    assert result["morning"]["temperature"] is None
    assert result["noon"]["description"] == "未知" and result["noon"]["code"] is None


def test_missing_hour_gives_none_slice():
    body = _payload()
    for key in body["hourly"]:
        body["hourly"][key] = body["hourly"][key][:10]
    result = weather.forecast(35.68, 139.76, DAY, session=FakeSession(FakeResponse(body=body)))
    assert result["morning"]["hour"] == 8
    assert result["noon"] is None and result["evening"] is None


@pytest.mark.parametrize("status", [400, 404, 429, 500, 503, 301, 302])
def test_http_errors(status):
    assert (
        _fail(FakeSession(FakeResponse(status=status, body={"error": True, "reason": SECRET})))
        == f"HTTP_{status}"
    )


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError(SECRET),
        requests.Timeout(SECRET),
        requests.TooManyRedirects(SECRET),
        OSError(SECRET),
    ],
)
def test_request_failures_do_not_leak(error):
    assert _fail(FakeSession(error=error)) == "REQUEST_FAILED"


def test_malformed_json():
    assert _fail(FakeSession(FakeResponse(json_error=ValueError(SECRET)))) == "INVALID_RESPONSE"


def _drop_hourly(body):
    del body["hourly"]
    return body


def _bad_temp(body):
    body["daily"]["temperature_2m_max"] = ["13.6"]
    return body


def _short_daily(body):
    body["daily"]["temperature_2m_min"] = []
    return body


def _bool_code(body):
    body["hourly"]["weather_code"][8] = True
    return body


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "<html>" + SECRET,
        {"daily": None, "hourly": None},
        _drop_hourly(_payload()),
        _bad_temp(_payload()),
        _short_daily(_payload()),
        _bool_code(_payload()),
    ],
)
def test_invalid_bodies(body):
    assert _fail(FakeSession(FakeResponse(body=body))) == "INVALID_RESPONSE"


def test_day_outside_returned_range():
    session = FakeSession(FakeResponse(body=_payload(day="2026-11-11")))
    assert _fail(session) == "OUT_OF_RANGE"


def test_response_without_status_is_invalid():
    class Weird:
        pass

    assert _fail(FakeSession(Weird())) == "INVALID_RESPONSE"


def test_weather_error_exposes_code():
    err = WeatherError("HTTP_500")
    assert err.code == "HTTP_500" and str(err) == "HTTP_500"
    assert weather.describe(0) == "晴" and weather.describe(None) == "未知"
