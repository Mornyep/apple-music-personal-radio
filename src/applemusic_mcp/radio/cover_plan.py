"""Cover plans: what a show's cover should picture today, decided anywhere.

Pure Python (standard library only), so it runs in the cloud. It turns the facts of a
show - the hour it airs, the sky at that hour, the weather at that hour, the season, the
songs, what the listener is following - into a *plan*: a small JSON object written only
in the closed vocabulary below. A renderer on the Mac paints a plan; it never decides.

Why a plan, stored per edition: a cover upload is confirmed by reading the picture back
and comparing bytes, so every re-render must come from the same plan. Rules are
deterministic; an optional language-model chooser may pick among the rules' top
candidates, and whatever it says is validated and falls back to the rules.

Two stages, one scene:
* ``preview`` - the night before (forecast, sky, season, focus; no songs yet).
* ``finalize`` - on the day: same scene, songs and the actual weather added. The scene
  changes only if the weather crossed between dry and wet, so the swap doesn't jump.

Sky positions use low-precision formulas (about a degree): enough to say whether the
sun or moon is up and roughly where, not for exact events (no "diamond Fuji" claims).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import random
from typing import Callable, Optional

VERSION = 1
JST = dt.timezone(dt.timedelta(hours=9))

# ------------------------------------------------------------------ vocabulary

# facing: compass bearing the viewer looks along; fov: degrees visible across the cover.
SCENES = {
    "shonan": dict(zh="湘南·江之岛", facing=255, fov=100, tags={"sea", "coast", "fuji_far"}),
    "shichirigahama": dict(zh="七里ヶ浜", facing=235, fov=90, tags={"sea", "coast", "rail"}),
    "tokyo": dict(zh="东京", facing=180, fov=100, tags={"city"}),
    "minatomirai": dict(zh="横滨港未来", facing=300, fov=100, tags={"city", "sea"}),
    "fuji": dict(zh="富士·河口湖", facing=170, fov=100, tags={"fuji_near", "lake"}),
    "kamakura": dict(zh="镰仓大佛", facing=355, fov=90, tags={"temple"}),
}
OVERLAYS = ("new_year", "sakura", "fireworks", "momiji", "christmas", "snow_ground")
WEATHER = ("clear", "partly", "cloudy", "overcast", "fog", "drizzle", "rain", "heavy_rain",
           "snow", "thunder")
WET = {"drizzle", "rain", "heavy_rain", "snow", "thunder"}
SHOW_TIMES = {"commute": "07:00", "lunch": "11:30", "evening": "16:30", "night": "21:30",
              "special": "06:30"}
BASE = {  # scene weights per show
    "commute": dict(shonan=3, shichirigahama=3, tokyo=2, minatomirai=1, fuji=2, kamakura=1),
    "lunch": dict(shonan=2, shichirigahama=2, tokyo=2, minatomirai=1, fuji=3, kamakura=2),
    "evening": dict(shonan=3, shichirigahama=2, tokyo=2, minatomirai=2, fuji=2, kamakura=1),
    "night": dict(shonan=2, shichirigahama=1, tokyo=3, minatomirai=3, fuji=1, kamakura=1),
    "special": dict(shonan=2, shichirigahama=1, tokyo=2, minatomirai=2, fuji=3, kamakura=2),
}
FOCUS_SCENES = {"shonan", "shichirigahama"}  # scenes a coast-themed focus leans towards
DEFAULT_PLACE = dict(lat=35.68, lon=139.76)  # weather city (Tokyo)


def _rng(*parts) -> random.Random:
    seed = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return random.Random(int.from_bytes(seed[:8], "big"))


# ------------------------------------------------------------------ sky


def _days_j2000(when: dt.datetime) -> float:
    utc = when.astimezone(dt.timezone.utc)
    return (utc - dt.datetime(2000, 1, 1, 12, tzinfo=dt.timezone.utc)).total_seconds() / 86400


def _altaz(ra: float, dec: float, d: float, lat: float, lon: float):
    gmst = (280.46061837 + 360.98564736629 * d) % 360
    h = math.radians((gmst + lon - math.degrees(ra)) % 360)
    phi = math.radians(lat)
    alt = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(h))
    az = math.atan2(-math.sin(h), math.tan(dec) * math.cos(phi) - math.sin(phi) * math.cos(h))
    return math.degrees(alt), math.degrees(az) % 360


def _equatorial(lam: float, beta: float, d: float):
    eps = math.radians(23.439 - 0.0000004 * d)
    ra = math.atan2(math.sin(lam) * math.cos(eps) - math.tan(beta) * math.sin(eps), math.cos(lam))
    dec = math.asin(math.sin(beta) * math.cos(eps) + math.cos(beta) * math.sin(eps) * math.sin(lam))
    return ra, dec


def sky(when: dt.datetime, lat: float = DEFAULT_PLACE["lat"], lon: float = DEFAULT_PLACE["lon"]):
    """Sun and moon at *when* (aware datetime): altitude/azimuth in degrees, moon phase."""
    d = _days_j2000(when)
    g = math.radians((357.528 + 0.9856003 * d) % 360)
    sun_lam = math.radians((280.460 + 0.9856474 * d + 1.915 * math.sin(g)
                            + 0.020 * math.sin(2 * g)) % 360)
    s_alt, s_az = _altaz(*_equatorial(sun_lam, 0.0, d), d, lat, lon)
    L = math.radians((218.316 + 13.176396 * d) % 360)
    M = math.radians((134.963 + 13.064993 * d) % 360)
    F = math.radians((93.272 + 13.229350 * d) % 360)
    moon_lam = L + math.radians(6.289) * math.sin(M)
    moon_beta = math.radians(5.128) * math.sin(F)
    m_alt, m_az = _altaz(*_equatorial(moon_lam, moon_beta, d), d, lat, lon)
    elong = (math.degrees(moon_lam - sun_lam)) % 360
    return {
        "sun": {"alt": round(s_alt, 1), "az": round(s_az, 1)},
        "moon": {"alt": round(m_alt, 1), "az": round(m_az, 1),
                 "illum": round((1 - math.cos(math.radians(elong))) / 2, 2),
                 "waxing": elong < 180},
        "light": _light(s_alt),
    }


def _light(alt: float) -> str:
    if alt >= 12:
        return "day"
    if alt >= 0:
        return "golden"
    if alt >= -6:
        return "twilight"
    if alt >= -12:
        return "dusk"
    return "night"


def in_view(scene: str, az: float) -> Optional[float]:
    """Where a body at compass *az* falls across the cover (0 left .. 1 right), or None."""
    s = SCENES[scene]
    off = (az - s["facing"] + 540) % 360 - 180
    if abs(off) > s["fov"] / 2:
        return None
    return round(0.5 + off / s["fov"], 3)


# ------------------------------------------------------------------ weather


def weather_at(hourly: dict, when: dt.datetime) -> Optional[dict]:
    """The weather at the show's hour from an Open-Meteo ``hourly`` block (local times)."""
    stamp = when.astimezone(JST).strftime("%Y-%m-%dT%H:00")
    try:
        i = hourly["time"].index(stamp)
    except (KeyError, ValueError):
        return None

    def get(key):
        values = hourly.get(key) or []
        return values[i] if i < len(values) else None

    code, cloud = get("weather_code"), get("cloud_cover")
    vis, low = get("visibility"), get("cloud_cover_low")
    wind, rain = get("wind_speed_10m"), get("precipitation")
    kind = classify(code, cloud)
    return {
        "kind": kind,
        "code": code,
        "cloud": cloud,
        "wind": "windy" if (wind or 0) >= 30 else "breezy" if (wind or 0) >= 12 else "calm",
        "temp": get("temperature_2m"),
        # heuristic, not a forecast of the mountain itself: a long view, little low
        # cloud, nothing falling
        "fuji_visible": bool(vis is not None and vis >= 30000 and (low or 0) <= 40
                             and (cloud or 0) < 90 and (rain or 0) == 0
                             and kind not in WET | {"fog"}),
    }


def classify(code, cloud=None) -> str:
    code = int(code) if code is not None else None
    if code in (95, 96, 99):
        return "thunder"
    if code is not None and (71 <= code <= 77 or code in (85, 86)):
        return "snow"
    if code in (65, 82):
        return "heavy_rain"
    if code in (61, 63, 66, 67, 80, 81):
        return "rain"
    if code in (51, 53, 55, 56, 57):
        return "drizzle"
    if code in (45, 48):
        return "fog"
    if cloud is not None:
        return ("clear" if cloud < 25 else "partly" if cloud < 60
                else "cloudy" if cloud < 88 else "overcast")
    return {0: "clear", 1: "clear", 2: "partly", 3: "overcast"}.get(code, "cloudy")


def from_daily(code, description=None) -> dict:
    """Fallback when only the day's summary is known (the brief's weather block)."""
    kind = classify(code)
    if code is None and description:
        for word, k in (("雷", "thunder"), ("雪", "snow"), ("大雨", "heavy_rain"), ("雨", "rain"),
                        ("雾", "fog"), ("阴", "overcast"), ("云", "partly"), ("晴", "clear")):
            if word in description:
                kind = k
                break
    return {"kind": kind, "code": code, "cloud": None, "wind": "calm", "temp": None,
            "fuji_visible": kind in ("clear", "partly")}


# ------------------------------------------------------------------ season


def overlays_for(day: dt.date, theme: str, weather: dict, light: str, occasions=()) -> list:
    md = (day.month, day.day)
    names = " ".join(occasions or ())
    out = []
    if md <= (1, 3):
        out.append("new_year")
    if (3, 22) <= md <= (4, 8):
        out.append("sakura")
    if ((7, 15) <= md <= (8, 31) or "花火" in names) and light in ("twilight", "dusk", "night"):
        out.append("fireworks")
    if (11, 10) <= md <= (12, 10):
        out.append("momiji")
    if (12, 20) <= md <= (12, 25) and light in ("twilight", "dusk", "night"):
        out.append("christmas")
    if weather.get("kind") == "snow":
        out.append("snow_ground")
    return out


# ------------------------------------------------------------------ the rules


def candidates(facts: dict) -> list:
    """Every scene scored, best first: [{scene, score, why[]}]."""
    theme, day = facts["theme"], facts["day"]
    wx, sk = facts["weather"], facts["sky"]
    hits, n = facts.get("focus_hits", 0), max(1, facts.get("n_tracks") or 1)
    recent = facts.get("recent_scenes") or []
    jitter = _rng("scene", theme, day)
    scored = []
    for scene, spec in SCENES.items():
        why, score = [], float(BASE.get(theme, BASE["special"])[scene])
        why.append(f"档位基础 {score:g}")
        if scene in FOCUS_SCENES and hits:
            bonus = 4.0 if hits / n >= 0.3 else 2.0
            score += bonus
            why.append(f"联动歌曲 {hits}/{n} 首 +{bonus:g}")
        if "fuji_near" in spec["tags"] and not wx.get("fuji_visible"):
            score -= 3
            why.append("富士山大概看不见 −3")
        if "city" in spec["tags"] and sk["light"] in ("dusk", "night"):
            score += 1.5
            why.append("夜里城市有灯 +1.5")
        if "city" in spec["tags"] and wx["kind"] in WET:
            score += 1
            why.append("雨夜街灯倒影 +1")
        if "temple" in spec["tags"] and ("momiji" in facts["overlays"]
                                         or "sakura" in facts["overlays"]):
            score += 2
            why.append("红叶/樱花季 +2")
        if "temple" in spec["tags"] and wx["kind"] in ("drizzle", "rain"):
            score += 0.5
            why.append("雨中的寺 +0.5")
        sun_x = in_view(scene, sk["sun"]["az"])
        if sun_x is not None and -4 <= sk["sun"]["alt"] <= 10 and wx["kind"] in (
                "clear", "partly"):
            score += 2
            why.append("太阳正好在画面里低垂 +2")
        if recent and recent[0] == scene:
            score -= 2
            why.append("上一期刚用过 −2")
        elif scene in recent[:3]:
            score -= 0.8
            why.append("最近用过 −0.8")
        j = jitter.random()
        score += j
        scored.append({"scene": scene, "score": round(score, 2), "why": why})
    scored.sort(key=lambda c: -c["score"])
    return scored


def _bodies(scene: str, sk: dict, wx: dict) -> dict:
    sun_x = in_view(scene, sk["sun"]["az"])
    moon_x = in_view(scene, sk["moon"]["az"])
    hidden = wx["kind"] in ("overcast", "fog") or wx["kind"] in WET
    return {
        "sun": {"x": sun_x, "alt": sk["sun"]["alt"],
                "show": sun_x is not None and sk["sun"]["alt"] > -1 and not hidden},
        "moon": {"x": moon_x, "alt": sk["moon"]["alt"], "illum": sk["moon"]["illum"],
                 "waxing": sk["moon"]["waxing"],
                 "show": moon_x is not None and sk["moon"]["alt"] > 2 and not hidden
                 and sk["moon"]["illum"] > 0.04},
    }


def _variant(scene: str, theme: str, day, light: str) -> dict:
    r = _rng("variant", scene, theme, day)
    v = {}
    if scene == "tokyo":
        v["tower"] = "skytree" if r.random() < 0.6 else "tokyotower"
    if scene in ("shonan", "shichirigahama"):
        v["train"] = theme in ("commute", "evening") or r.random() < 0.3
    if scene == "minatomirai":
        v["ship"] = r.random() < 0.5
    v["lights_on"] = light in ("twilight", "dusk", "night")
    return v


def facts_for(theme: str, day: dt.date, weather: dict, *, tracks=None, focus_hits: int = 0,
              recent_scenes=None, occasions=(), place=DEFAULT_PLACE) -> dict:
    hh, mm = map(int, SHOW_TIMES.get(theme, "12:00").split(":"))
    when = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=JST)
    sk = sky(when, place["lat"], place["lon"])
    return {
        "theme": theme, "day": day.isoformat(), "at": when.isoformat(),
        "weather": weather, "sky": sk,
        "overlays": overlays_for(day, theme, weather, sk["light"], occasions),
        "focus_hits": focus_hits, "n_tracks": len(tracks or []) or None,
        "recent_scenes": list(recent_scenes or []),
    }


def plan(facts: dict, *, stage: str = "preview", tracks=None, choose=None) -> dict:
    """Build a plan. *choose* is an optional chooser (see ``llm_chooser``); the rules
    decide whenever it is absent or returns something invalid."""
    ranked = candidates(facts)
    pick, source = ranked[0]["scene"], "rules"
    if choose is not None:
        try:
            choice = choose(facts, ranked[:3])
        except Exception:  # a chooser never breaks a cover
            choice = None
        if choice and choice.get("scene") in {c["scene"] for c in ranked[:3]}:
            pick, source = choice["scene"], "model"
            facts = dict(facts, chooser_note=str(choice.get("why", ""))[:120])
    out = {
        "version": VERSION, "stage": stage, "theme": facts["theme"], "day": facts["day"],
        "scene": pick, "source": source,
        "light": facts["sky"]["light"],
        "weather": facts["weather"],
        "bodies": _bodies(pick, facts["sky"], facts["weather"]),
        "overlays": [o for o in facts["overlays"] if o in OVERLAYS],
        "variant": _variant(pick, facts["theme"], facts["day"], facts["sky"]["light"]),
        "why": next(c["why"] for c in ranked if c["scene"] == pick),
        "runner_up": [c["scene"] for c in ranked if c["scene"] != pick][:2],
    }
    if facts.get("chooser_note"):
        out["why"] = out["why"] + [f"模型：{facts['chooser_note']}"]
    if tracks:
        out["highlights"] = highlights(tracks)
    return out


def highlights(tracks: list) -> dict:
    most = max(range(len(tracks)), key=lambda i: tracks[i].get("plays") or 0) if tracks else None
    return {"new": [i for i, t in enumerate(tracks) if t.get("new")], "most_played": most,
            "focus": [i for i, t in enumerate(tracks) if t.get("focus")]}


def finalize(preview: dict, facts: dict, tracks: list) -> dict:
    """The day-of plan: keep the preview's scene unless the weather flipped wet <-> dry."""
    flipped = (preview["weather"]["kind"] in WET) != (facts["weather"]["kind"] in WET)
    if flipped:
        out = plan(facts, stage="final", tracks=tracks)
        out["why"] = ["天气和预报不一样（干/湿翻转），重新选景"] + out["why"]
        return out
    out = dict(preview)
    out.update(stage="final", light=facts["sky"]["light"], weather=facts["weather"],
               bodies=_bodies(preview["scene"], facts["sky"], facts["weather"]),
               overlays=[o for o in facts["overlays"] if o in OVERLAYS],
               highlights=highlights(tracks))
    return out


def validate(p: dict) -> list:
    """Problems with a plan (empty list = valid)."""
    errs = []
    if p.get("scene") not in SCENES:
        errs.append("scene")
    if p.get("weather", {}).get("kind") not in WEATHER:
        errs.append("weather")
    if any(o not in OVERLAYS for o in p.get("overlays", [])):
        errs.append("overlays")
    if p.get("stage") not in ("preview", "final"):
        errs.append("stage")
    return errs


# ------------------------------------------------------------------ optional model chooser


def llm_chooser(run: Callable[[str], str]) -> Callable:
    """Wrap *run* (prompt -> text, e.g. a headless Claude call) as a chooser that picks
    one of the rules' top three scenes. Its answer must be JSON {"scene": .., "why": ..}."""

    def choose(facts: dict, top: list):
        brief = {
            "show": facts["theme"], "date": facts["day"], "time": facts["at"][11:16],
            "light": facts["sky"]["light"], "weather": facts["weather"]["kind"],
            "fuji_visible": facts["weather"].get("fuji_visible"),
            "season_overlays": facts["overlays"],
            "tie_in_songs": f"{facts.get('focus_hits', 0)}/{facts.get('n_tracks') or '?'}",
            "recent_scenes": facts.get("recent_scenes", [])[:3],
            "options": [{"scene": c["scene"], "place": SCENES[c["scene"]]["zh"],
                         "rule_score": c["score"], "rule_reasons": c["why"]} for c in top],
        }
        prompt = (
            "你在给一档私人电台挑今天封面画的地方。只能从 options 里选一个，"
            "考虑时段、真实天气、季节和最近用过的场景，避免重复，让画面和此刻的感觉相符。"
            "只输出一行 JSON：{\"scene\": \"<options 里的 scene>\", \"why\": \"<不超过 30 字>\"}\n"
            + json.dumps(brief, ensure_ascii=False)
        )
        text = run(prompt)
        start, end = text.find("{"), text.rfind("}")
        return json.loads(text[start:end + 1]) if start >= 0 < end else None

    return choose


# ------------------------------------------------------------------ show-hour weather fetch

HOURLY_FIELDS = ("weather_code", "cloud_cover", "cloud_cover_low", "visibility",
                 "wind_speed_10m", "precipitation", "temperature_2m")


def fetch_hourly(day: dt.date, place=DEFAULT_PLACE, get=None) -> dict:
    """Open-Meteo hourly values for *day* (also works for days up to ~3 months back,
    where the values are the model's analysis of what happened). Field names checked
    against the live API on 2026-12-04. Separate from ``weather.py`` on purpose: that
    one feeds the DJ's brief and is left alone."""
    import urllib.parse
    import urllib.request

    query = urllib.parse.urlencode({
        "latitude": place["lat"], "longitude": place["lon"], "timezone": "Asia/Tokyo",
        "start_date": day.isoformat(), "end_date": day.isoformat(),
        "hourly": ",".join(HOURLY_FIELDS),
    })
    url = f"https://api.open-meteo.com/v1/forecast?{query}"
    if get is not None:
        return get(url)["hourly"]
    with urllib.request.urlopen(url, timeout=15) as resp:  # noqa: S310 (fixed https host)
        return json.load(resp)["hourly"]
