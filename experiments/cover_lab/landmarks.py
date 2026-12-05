"""Paint a cover plan (prototype renderer; macOS, writes PNG files only).

The plan comes from ``applemusic_mcp.radio.cover_plan`` (pure Python, cloud-ready):
scene, light, the show-hour weather, sun/moon placement, seasonal overlays, variant,
highlights. This module only paints; every random choice is seeded on (theme, date,
scene) so the same plan and songs give the same bytes.

Scenes: shonan, shichirigahama, tokyo, minatomirai, fuji, kamakura.
Songs are always part of the land: hills, houses or buildings whose height follows the
song's energy and width its length; new songs light up; the song played most gets a mark.

Run:  .venv/bin/python experiments/cover_lab/landmarks.py OUT_DIR EDITION_ID [...]
      (add --force-date=EDITION_ID:YYYY-MM-DD:THEME for a seasonal demo row on a past edition)
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
import sys
from pathlib import Path

import objc
import Quartz as Q

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))
import draw  # noqa: E402
from applemusic_mcp.radio import cover as livecover  # noqa: E402
from applemusic_mcp.radio import cover_plan as cp  # noqa: E402
from draw import M, SIZE, disc, energy, fill, glow, hx, mix, rng, smooth_path, stroke, text  # noqa

CS = draw.CS
GREY_DAY, GREY_NIGHT = hx("#A7AEB8"), hx("#3E4352")

SKIES = {  # (zenith, horizon) by light; theme only nudges
    "day": ("#3F9AD6", "#DDF0F8"),
    "golden": ("#3D6C9C", "#F8C28A"),
    "twilight_am": ("#26426E", "#F3A98B"),
    "twilight_pm": ("#2B2452", "#EF8A52"),
    "dusk": ("#121A3E", "#5A3A6E"),
    "night": ("#040817", "#17204A"),
}
LAND = {"day": "#2E4A3E", "golden": "#2A2E3A", "twilight": "#24172C", "dusk": "#140F24",
        "night": "#070B1C"}
SEA = {"day": "#3A8DB8", "golden": "#3C6A86", "twilight": "#4A3550", "dusk": "#1C1D3A",
       "night": "#0A1330"}


# ------------------------------------------------------------------ helpers


def poly(ctx, pts, rgb, a=1.0):
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, *pts[0])
    for p in pts[1:]:
        Q.CGContextAddLineToPoint(ctx, *p)
    Q.CGContextClosePath(ctx)
    fill(ctx, rgb, a)
    Q.CGContextFillPath(ctx)


def rrect(ctx, x, y, w, h, r, rgb, a=1.0):
    Q.CGContextAddPath(ctx, Q.CGPathCreateWithRoundedRect(((x, y), (w, h)), r, r, None))
    fill(ctx, rgb, a)
    Q.CGContextFillPath(ctx)


def band(ctx, top, bottom, y0, y1):
    """Vertical gradient confined to y0..y1."""
    Q.CGContextSaveGState(ctx)
    Q.CGContextClipToRect(ctx, ((0, y0), (SIZE, y1 - y0)))
    g = Q.CGGradientCreateWithColorComponents(CS, [*bottom, 1, *top, 1], [0.0, 1.0], 2)
    Q.CGContextDrawLinearGradient(ctx, g, (0, y0), (0, y1), 0)
    Q.CGContextRestoreGState(ctx)


def ridge(ctx, pts, rgb, a=1.0, floor=-10):
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, pts[0][0], floor)
    Q.CGContextAddLineToPoint(ctx, *pts[0])
    smooth_path(ctx, pts)
    Q.CGContextAddLineToPoint(ctx, pts[-1][0], floor)
    Q.CGContextClosePath(ctx)
    fill(ctx, rgb, a)
    Q.CGContextFillPath(ctx)


HEADER_BOX = (M - 10, SIZE - M - 140, 640, 150)  # x, y, w, h: kept free of clouds and fx


def in_header(x, y, pad=40):
    hx_, hy, hw, hh = HEADER_BOX
    return hx_ - pad < x < hx_ + hw + pad and hy - pad < y < hy + hh + pad


class Look:
    """Colours for one plan: sky, land, sea, ink, with weather greying applied."""

    def __init__(self, plan):
        light, theme = plan["light"], plan["theme"]
        key = light
        if light == "twilight":
            key = "twilight_am" if theme in ("commute", "special") else "twilight_pm"
        zen, hor = (hx(c) for c in SKIES[key])
        kind = plan["weather"]["kind"]
        grey = GREY_DAY if light in ("day", "golden") else GREY_NIGHT
        g = {"partly": 0.08, "cloudy": 0.3, "overcast": 0.5, "fog": 0.6, "drizzle": 0.5,
             "rain": 0.58, "heavy_rain": 0.66, "snow": 0.45, "thunder": 0.62}.get(kind, 0)
        self.zen, self.hor = mix(zen, grey, g), mix(hor, grey, g * 1.1)
        lk = "twilight" if light.startswith("twilight") else light
        self.land = mix(hx(LAND[lk]), grey, g * 0.3)
        self.sea = mix(hx(SEA[lk]), grey, g * 0.5)
        self.lamp = hx("#FFC75A")
        self.night = light in ("dusk", "night")
        self.lit = plan["variant"].get("lights_on", False)
        self.kind = kind
        self.grey = g
        self.momiji = "momiji" in plan["overlays"]
        self.sakura = "sakura" in plan["overlays"]
        self.snow = "snow_ground" in plan["overlays"]

    def far(self, t):  # aerial perspective: far things fade toward the horizon
        if self.night:  # at night the far city is a shade lighter than the sky behind it
            return mix(mix(self.hor, (0.55, 0.6, 0.75), 0.18), self.land, 0.35 * (1 - t))
        return mix(self.land, self.hor, t)


# ------------------------------------------------------------------ sky


def paint_sky(ctx, plan, lk, r, hz):
    band(ctx, lk.zen, lk.hor, hz, SIZE)
    if lk.night and lk.kind in ("clear", "partly"):
        for _ in range(230):
            x, y = r.uniform(0, SIZE), r.uniform(hz + 80, SIZE)
            disc(ctx, x, y, r.uniform(0.6, 2.2), (1, 1, 1), r.uniform(0.15, 0.8))
    b = plan["bodies"]
    sun, moon = b["sun"], b["moon"]
    if sun["show"]:
        x = sun["x"] * SIZE
        y = hz + max(-30, min(640, sun["alt"] * 16))
        warm = max(0.0, min(1.0, 1 - sun["alt"] / 25))
        col = mix(hx("#FFF8E2"), hx("#FFA24C"), warm)
        glow(ctx, x, y, 420, col, 0.45)
        disc(ctx, x, y, 64, col)
    elif plan["light"] in ("golden", "twilight") and lk.kind in ("clear", "partly", "cloudy"):
        # the sun is behind us or just down: warm the horizon instead
        glow(ctx, SIZE * (0.15 if plan["theme"] == "commute" else 0.85), hz, 700,
             hx("#FF9A5C"), 0.25)
    if moon["show"]:
        x = moon["x"] * SIZE
        y = hz + max(60, min(660, moon["alt"] * 11))
        rad = 44
        glow(ctx, x, y, 200, hx("#FFF4D6"), 0.2)
        disc(ctx, x, y, rad, hx("#FFF4D6"))
        illum = moon["illum"]
        if illum < 0.97:  # terminator: a shadow disc clipped to the moon
            d = 2 * rad * illum * (-1 if moon["waxing"] else 1)
            Q.CGContextSaveGState(ctx)
            Q.CGContextAddEllipseInRect(ctx, ((x - rad, y - rad), (2 * rad, 2 * rad)))
            Q.CGContextClip(ctx)
            disc(ctx, x + d, y, rad * 1.03, mix(lk.zen, lk.hor, 0.4), 0.95)
            Q.CGContextRestoreGState(ctx)


def paint_clouds(ctx, lk, r, y0, y1):
    n = {"clear": 1, "partly": 4, "cloudy": 8, "overcast": 12, "fog": 6, "drizzle": 10,
         "rain": 12, "heavy_rain": 14, "snow": 10, "thunder": 14}[lk.kind]
    col = mix((1, 1, 1), lk.hor, 0.35 if not lk.night else 0.75)
    dark = lk.kind in ("rain", "heavy_rain", "thunder", "overcast")
    if dark:
        col = mix(col, (0.3, 0.32, 0.36), 0.35)
    for _ in range(n):
        x, y = r.uniform(-150, SIZE), r.uniform(y0, y1)
        if in_header(x + 150, y):
            y = max(y0, HEADER_BOX[1] - 170)
        for _ in range(7):
            w, h = r.uniform(110, 260), r.uniform(28, 64)
            cx, cy = x + r.uniform(-130, 130), y + r.uniform(-12, 22)
            if in_header(cx + w / 2, cy + h / 2, 10):
                continue
            fill(ctx, col, 0.22 if n < 4 else 0.3)
            Q.CGContextFillEllipseInRect(ctx, ((cx, cy), (w, h)))


def paint_weather(ctx, plan, lk, r):
    kind, wind = lk.kind, plan["weather"].get("wind", "calm")
    slant = {"calm": 8, "breezy": 20, "windy": 38}[wind]
    if kind in ("drizzle", "rain", "heavy_rain", "thunder"):
        n, a, ln = {"drizzle": (90, 0.12, 30), "rain": (170, 0.18, 60),
                    "heavy_rain": (300, 0.24, 80), "thunder": (240, 0.22, 74)}[kind]
        stroke(ctx, (1, 1, 1), a, 2)
        for _ in range(n):
            x, y = r.uniform(-60, SIZE + 120), r.uniform(0, SIZE)
            if in_header(x, y):
                continue
            Q.CGContextBeginPath(ctx)
            Q.CGContextMoveToPoint(ctx, x, y)
            Q.CGContextAddLineToPoint(ctx, x - slant, y - ln)
            Q.CGContextStrokePath(ctx)
    if kind == "thunder":
        x, y = r.uniform(650, 1000), 980
        stroke(ctx, hx("#FFF6C8"), 0.95, 5)
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, x, y)
        for _ in range(6):
            x += r.uniform(-50, 40)
            y -= r.uniform(60, 90)
            Q.CGContextAddLineToPoint(ctx, x, y)
        Q.CGContextStrokePath(ctx)
        glow(ctx, x, y + 200, 500, hx("#E9E6FF"), 0.18)
    if kind == "snow" or lk.snow:
        for _ in range(200 if kind == "snow" else 60):
            x, y = r.uniform(0, SIZE), r.uniform(0, SIZE)
            if not in_header(x, y):
                disc(ctx, x, y, r.uniform(2, 6), (1, 1, 1), 0.75)
    if kind == "fog":
        for k in range(6):
            fill(ctx, mix((1, 1, 1), lk.hor, 0.4), 0.14)
            Q.CGContextFillRect(ctx, ((0, 180 + k * 70), (SIZE, 46)))


# ------------------------------------------------------------------ landmarks


def fuji(ctx, cx, base, h, w, rock, snow, cap):
    top = w * 0.07
    pts = [(cx - w / 2, base)]
    for i in range(1, 9):
        t = i / 9
        pts.append((cx - w / 2 + (w / 2 - top) * t, base + h * (t ** 1.6)))
    pts += [(cx - top, base + h), (cx - top * 0.3, base + h - 6), (cx + top * 0.4, base + h - 2),
            (cx + top, base + h)]
    for i in range(8, 0, -1):
        t = i / 9
        pts.append((cx + w / 2 - (w / 2 - top) * t, base + h * (t ** 1.6)))
    pts.append((cx + w / 2, base))
    poly(ctx, pts, rock)
    yc = base + h * (1 - cap)
    tc = ((yc - base) / h) ** (1 / 1.6)
    xl, xr = cx - w / 2 + (w / 2 - top) * tc, cx + w / 2 - (w / 2 - top) * tc
    cap_pts = [(cx - top, base + h), (cx + top, base + h), (xr, yc)]
    for i in range(1, 11):
        cap_pts.append((xr - (xr - xl) * i / 11, yc - h * cap * (0.28 if i % 2 else 0.06)))
    cap_pts.append((xl, yc))
    poly(ctx, cap_pts, snow, 0.96)


def sea_candle(ctx, x, base, col, lit, s=1.0):
    """Enoshima's lighthouse: a slim tapering shaft, a wide round deck, a glass lantern
    with a rounded crown - no cross-bar silhouette."""
    poly(ctx, [(x - 15 * s, base), (x + 15 * s, base), (x + 8 * s, base + 128 * s),
               (x - 8 * s, base + 128 * s)], col)
    Q.CGContextAddPath(ctx, Q.CGPathCreateWithEllipseInRect(
        ((x - 30 * s, base + 124 * s), (60 * s, 22 * s)), None))
    fill(ctx, col)
    Q.CGContextFillPath(ctx)
    rrect(ctx, x - 17 * s, base + 140 * s, 34 * s, 30 * s, 9 * s, col)
    Q.CGContextAddPath(ctx, Q.CGPathCreateWithEllipseInRect(
        ((x - 14 * s, base + 158 * s), (28 * s, 30 * s)), None))
    fill(ctx, col)
    Q.CGContextFillPath(ctx)
    if lit:
        glow(ctx, x, base + 158 * s, 90 * s, hx("#FFF1B8"), 0.6)
        rrect(ctx, x - 12 * s, base + 145 * s, 24 * s, 18 * s, 5 * s, hx("#FFF1B8"))
        for sgn in (-1, 1):
            poly(ctx, [(x, base + 154 * s), (x + sgn * 560, base + 200 * s),
                       (x + sgn * 560, base + 120 * s)], hx("#FFF1B8"), 0.07)


def enoshima(ctx, cx, sea_y, col, lit, r, s=1.0):
    ridge(ctx, [(cx - 240 * s, sea_y), (cx - 150 * s, sea_y + 40 * s), (cx - 50 * s, sea_y + 74 * s),
                (cx + 40 * s, sea_y + 80 * s), (cx + 130 * s, sea_y + 52 * s),
                (cx + 220 * s, sea_y + 14 * s), (cx + 260 * s, sea_y)], col, floor=sea_y - 2)
    for i in range(15):
        x = cx - 160 * s + i * 22 * s + r.uniform(-5, 5)
        y = sea_y + 42 * s + 34 * s * math.sin((i / 14) * math.pi)
        disc(ctx, x, y, r.uniform(11, 19) * s, col)
    sea_candle(ctx, cx + 14 * s, sea_y + 88 * s, col, lit, s)


def train(ctx, x, y, lit, s=1.0):
    body, stripe = hx("#2F6B4F"), hx("#EFE5C6")
    win = hx("#FFE6A8") if lit else hx("#CFE4EC")
    for k in range(2):
        cx = x + k * 232 * s
        rrect(ctx, cx, y, 222 * s, 74 * s, 18 * s, body)
        fill(ctx, stripe)
        Q.CGContextFillRect(ctx, ((cx + 4 * s, y + 8 * s), (214 * s, 16 * s)))
        for j in range(5):
            fill(ctx, win, 0.95)
            Q.CGContextFillRect(ctx, ((cx + 16 * s + j * 40 * s, y + 36 * s), (28 * s, 24 * s)))
        stroke(ctx, body, 1, 3)
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, cx + 96 * s, y + 74 * s)
        Q.CGContextAddLineToPoint(ctx, cx + 116 * s, y + 98 * s)
        Q.CGContextAddLineToPoint(ctx, cx + 136 * s, y + 74 * s)
        Q.CGContextStrokePath(ctx)
    if lit:
        glow(ctx, x + 460 * s, y + 30 * s, 70 * s, hx("#FFE6A8"), 0.6)


def torii(ctx, x, y, s, rgb):
    poly(ctx, [(x - 34 * s, y), (x - 26 * s, y), (x - 24 * s, y + 70 * s), (x - 32 * s, y + 70 * s)], rgb)
    poly(ctx, [(x + 26 * s, y), (x + 34 * s, y), (x + 32 * s, y + 70 * s), (x + 24 * s, y + 70 * s)], rgb)
    poly(ctx, [(x - 44 * s, y + 54 * s), (x + 44 * s, y + 54 * s), (x + 44 * s, y + 61 * s),
               (x - 44 * s, y + 61 * s)], rgb)
    poly(ctx, [(x - 56 * s, y + 72 * s), (x + 56 * s, y + 72 * s), (x + 48 * s, y + 83 * s),
               (x - 48 * s, y + 83 * s)], rgb)


def tree(ctx, x, y, size, col, lk, r):
    """A round canopy; red/orange in momiji season, pink in sakura season."""
    if lk.momiji and r.random() < 0.7:
        col = mix(col, r.choice((hx("#C8452B"), hx("#E07A2A"), hx("#B8322A"))), 0.7)
    elif lk.sakura and r.random() < 0.7:
        col = mix(col, hx("#F2B6C8"), 0.75)
    fill(ctx, mix(col, (0, 0, 0), 0.3))
    Q.CGContextFillRect(ctx, ((x - 3, y - size * 0.6), (6, size * 0.7)))
    for _ in range(4):
        disc(ctx, x + r.uniform(-size * 0.4, size * 0.4), y + r.uniform(-size * 0.1, size * 0.4),
             size * r.uniform(0.45, 0.65), col)


# ------------------------------------------------------------------ songs as land


def song_layout(e, plan, n_plan):
    """Per-song heights in 0..1 and widths summing to 1 (preview: planned count, even)."""
    tracks = e["tracks"] if plan["stage"] == "final" else None
    if tracks:
        total = sum(t["dur"] for t in tracks)
        return [(energy(t), t["dur"] / total, t, i) for i, t in enumerate(tracks)]
    r = rng("plan-songs", e["theme"], e["day"])
    return [(0.45 + 0.2 * math.sin(i * 1.7 + r.random()), 1 / n_plan, None, i)
            for i in range(n_plan)]


def song_hills(ctx, plan, songs, lk, base, lo, hi, col, r):
    n = len(songs)
    xs = [-30 + (SIZE + 60) * (i + 0.5) / n for i in range(n)]
    hs = [base + lo + (hi - lo) * h for h, *_ in songs]
    pts = [(-40, base + lo * 0.7)]
    for i, (x, h) in enumerate(zip(xs, hs)):
        pts.append((x, h))
        if i < n - 1:
            pts.append(((x + xs[i + 1]) / 2, base + (min(h, hs[i + 1]) - base) * 0.84))
    pts.append((SIZE + 40, base + lo * 0.7))
    ridge(ctx, pts, col)
    if lk.snow:
        for x, h in zip(xs, hs):
            disc(ctx, x, h - 4, 14, (1, 1, 1), 0.85)
    marks(ctx, plan, songs, [(x, h) for x, h in zip(xs, hs)], lk)
    return xs, hs


def marks(ctx, plan, songs, tops, lk):
    hl = plan.get("highlights") or {}
    for (x, y), (_, _, t, i) in zip(tops, songs):
        if i in hl.get("new", []):
            glow(ctx, x, y + 14, 48, lk.lamp, 0.6)
            disc(ctx, x, y + 14, 6.5, lk.lamp)


# ------------------------------------------------------------------ scenes


def scene_shonan(ctx, e, plan, lk, r, songs):
    hz = 540
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 200, hz + 500)
    if plan["weather"].get("fuji_visible") and (not lk.night or plan["bodies"]["moon"]["show"]):
        fuji(ctx, 250 + r.uniform(-30, 30), hz, 170, 560, lk.far(0.62),
             mix(lk.hor, (1, 1, 1), 0.65 if not lk.night else 0.25), 0.33)
    band(ctx, mix(lk.sea, lk.hor, 0.35), mix(lk.sea, (0, 0, 0), 0.3), 0, hz)
    sx = plan["bodies"]["sun"]["x"] if plan["bodies"]["sun"]["show"] else (
        plan["bodies"]["moon"]["x"] if plan["bodies"]["moon"]["show"] else None)
    if sx is not None:  # light's road on the water
        for k in range(24):
            w = r.uniform(24, 90) * (1 + k * 0.08)
            fill(ctx, hx("#FFE7B8"), max(0.05, 0.5 - k * 0.019))
            Q.CGContextFillRect(ctx, ((sx * SIZE - w / 2 + r.uniform(-14, 14), hz - 8 - k * 15),
                                      (w, 3)))
    enoshima(ctx, 860 + r.uniform(-30, 20), hz - 4, lk.far(0.3), lk.lit, r)
    song_hills(ctx, plan, songs, lk, 0, 150, 300, lk.land, r)
    if plan["variant"].get("train"):
        fill(ctx, mix(lk.land, (0, 0, 0), 0.3))
        Q.CGContextFillRect(ctx, ((0, 92), (SIZE, 8)))
        train(ctx, r.uniform(80, 520), 100, lk.lit)
    return hz


def scene_shichirigahama(ctx, e, plan, lk, r, songs):
    hz = 640
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 150, hz + 420)
    band(ctx, mix(lk.sea, lk.hor, 0.4), mix(lk.sea, (0, 0, 0), 0.15), 470, hz)
    enoshima(ctx, 820 + r.uniform(-40, 40), hz - 2, lk.far(0.55), lk.lit, r, s=0.42)
    # the road dips down to the sea between rows of houses (the songs)
    ground = mix(lk.land, lk.hor, 0.18)
    band(ctx, mix(ground, lk.hor, 0.25), ground, 0, 472)
    poly(ctx, [(380, 0), (820, 0), (640, 470), (575, 470)], mix(lk.land, (0.5, 0.5, 0.55), 0.35))
    stroke(ctx, (1, 1, 1), 0.5, 4)
    Q.CGContextSetLineDash(ctx, 0, [26, 22], 2)
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, 600, 0)
    Q.CGContextAddLineToPoint(ctx, 607, 470)
    Q.CGContextStrokePath(ctx)
    Q.CGContextSetLineDash(ctx, 0, None, 0)
    hl = plan.get("highlights") or {}

    def houses(group, side, row):
        scale = 0.7 if row else 1.0
        base_y = 175 if row else 0
        x = (0 if side < 0 else SIZE) + (-side * 30 if row else 0)
        for h, w, t, i in group:
            width = (64 + 70 * w * len(songs)) * scale
            hh = (110 + 220 * h) * scale
            x0 = x if side < 0 else x - width
            col = mix(lk.land, lk.hor, (0.3 if row else 0.05) + 0.06 * r.random())
            poly(ctx, [(x0, base_y), (x0 + width, base_y), (x0 + width, base_y + hh),
                       (x0 + width / 2, base_y + hh + 30 * scale), (x0, base_y + hh)], col)
            if lk.snow:
                poly(ctx, [(x0, base_y + hh), (x0 + width / 2, base_y + hh + 30 * scale),
                           (x0 + width, base_y + hh), (x0 + width / 2, base_y + hh + 18)],
                     (1, 1, 1), 0.9)
            lit = i in hl.get("new", []) or (lk.lit and r.random() < 0.45)
            for j in range(max(1, int(hh / 80))):
                for wx_ in (0.25, 0.6):
                    fill(ctx, lk.lamp if lit else mix(col, (1, 1, 1), 0.12), 0.92 if lit else 0.45)
                    Q.CGContextFillRect(ctx, ((x0 + width * wx_, base_y + 28 + j * 80),
                                              (14 * scale, 22 * scale)))
            if i in hl.get("new", []):
                glow(ctx, x0 + width / 2, base_y + hh + 34 * scale, 40, lk.lamp, 0.45)
            x = x + width - 4 if side < 0 else x - width + 4

    left, right = songs[0::2], songs[1::2]
    for side, group in ((-1, left), (1, right)):  # back rows
        houses(group[1::2], side, 1)
    fill(ctx, mix(lk.land, (0, 0, 0), 0.35))  # the coastal railway
    Q.CGContextFillRect(ctx, ((0, 160), (SIZE, 9)))
    if plan["variant"].get("train"):
        train(ctx, r.uniform(200, 560), 169, lk.lit, s=0.8)
    for side, group in ((-1, left), (1, right)):  # front rows
        houses(group[0::2], side, 0)
    cx = 815  # crossing signal at the road's edge
    stroke(ctx, hx("#2A2A2E"), 1, 6)
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, cx, 0)
    Q.CGContextAddLineToPoint(ctx, cx, 330)
    Q.CGContextStrokePath(ctx)
    for sgn in (-1, 1):
        poly(ctx, [(cx - 46, 300 + sgn * 24), (cx - 40, 300 + sgn * 30), (cx + 46, 300 - sgn * 24),
                   (cx + 40, 300 - sgn * 30)], hx("#F2E9D8"))
    on = lk.lit or plan["variant"].get("train")
    for dx in (-24, 24):
        disc(ctx, cx + dx, 262, 10, hx("#E8412F") if on else hx("#6A2A24"))
        if on:
            glow(ctx, cx + dx, 262, 40, hx("#FF5A44"), 0.5)
    return hz


def scene_tokyo(ctx, e, plan, lk, r, songs):
    hz = 420
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 380, hz + 620)
    back = lk.far(0.55)
    for _ in range(28):
        w, h = r.uniform(40, 110), r.uniform(80, 270)
        fill(ctx, back, 0.95)
        Q.CGContextFillRect(ctx, ((r.uniform(-40, SIZE), hz - 120), (w, h + 120)))
    tower(ctx, plan["variant"].get("tower", "skytree"), r.uniform(780, 980), hz - 160,
          lk.far(0.35), lk.lit, r)
    buildings(ctx, plan, songs, lk, r, 0, 140, 330)
    return hz


def tower(ctx, kind, x, base, col, lit, r):
    if kind == "skytree":
        h = 640
        poly(ctx, [(x - 26, base), (x + 26, base), (x + 5, base + h * 0.92), (x - 5, base + h * 0.92)], col)
        for frac, w in ((0.58, 36), (0.78, 24)):
            rrect(ctx, x - w / 2, base + h * frac, w, 26, 8, col)
        poly(ctx, [(x - 2, base + h * 0.92), (x + 2, base + h * 0.92), (x + 1, base + h), (x - 1, base + h)], col)
        if lit:
            accent = hx("#9C8CFF") if r.random() < 0.5 else hx("#7FD7FF")
            for frac in (0.3, 0.45, 0.6, 0.72, 0.84):
                w = 26 * (1 - frac) + 4
                fill(ctx, accent, 0.85)
                Q.CGContextFillRect(ctx, ((x - w / 2, base + h * frac), (w, 3)))
            glow(ctx, x, base + h * 0.6, 130, accent, 0.25)
            disc(ctx, x, base + h, 4, hx("#FF5A5A"))
    else:
        h = 470
        for side in (-1, 1):
            poly(ctx, [(x + side * 70, base), (x + side * 40, base), (x + side * 4, base + h * 0.9),
                       (x + side * 10, base + h * 0.9)], col)
        poly(ctx, [(x - 50, base + h * 0.3), (x + 50, base + h * 0.3), (x + 44, base + h * 0.34),
                   (x - 44, base + h * 0.34)], col)
        poly(ctx, [(x - 22, base + h * 0.66), (x + 22, base + h * 0.66), (x + 18, base + h * 0.7),
                   (x - 18, base + h * 0.7)], col)
        poly(ctx, [(x - 3, base + h * 0.9), (x + 3, base + h * 0.9), (x + 1, base + h), (x - 1, base + h)], col)
        if lit:
            glow(ctx, x, base + h * 0.5, 160, hx("#FF8A3D"), 0.3)
            stroke(ctx, hx("#FFB066"), 0.9, 3)
            for side in (-1, 1):
                Q.CGContextBeginPath(ctx)
                Q.CGContextMoveToPoint(ctx, x + side * 55, base)
                Q.CGContextAddLineToPoint(ctx, x + side * 7, base + h * 0.9)
                Q.CGContextStrokePath(ctx)


def buildings(ctx, plan, songs, lk, r, base, lo, hi, reflect_y=None):
    hl = plan.get("highlights") or {}
    x = -10
    win_on, win_off = lk.lamp, mix(lk.land, (1, 1, 1), 0.12)
    christmas = "christmas" in plan["overlays"]
    for h, w, t, i in songs:
        width = (SIZE + 20) * w
        hh = lo + (hi - lo) * h
        rb = rng("bld", plan["day"], i)
        col = mix(lk.land, lk.hor, rb.uniform(0, 0.16))
        fill(ctx, col)
        Q.CGContextFillRect(ctx, ((x + 2, base), (width - 4, hh)))
        if lk.snow:
            fill(ctx, (1, 1, 1), 0.85)
            Q.CGContextFillRect(ctx, ((x + 2, base + hh - 5), (width - 4, 7)))
        new = i in hl.get("new", [])
        if width > 30:
            cols, rows = max(1, int((width - 16) / 18)), int((hh - 30) / 26)
            for a in range(cols):
                for b in range(rows):
                    on = (new and rb.random() < 0.8) or (lk.lit and rb.random() < 0.3)
                    c = win_on
                    if christmas and on and rb.random() < 0.3:
                        c = rb.choice((hx("#FF5A5A"), hx("#5AD08A"), hx("#FFE27A")))
                    fill(ctx, c if on else win_off, 0.92 if on else 0.55)
                    Q.CGContextFillRect(ctx, ((x + 10 + a * 18, base + 16 + b * 26), (8, 12)))
        if new:
            disc(ctx, x + width / 2, base + hh + 10, 5, hx("#FF5A5A"))
            glow(ctx, x + width / 2, base + hh + 10, 30, hx("#FF5A5A"), 0.5)
        if hl.get("most_played") == i:  # a little rooftop flag for the song played most
            stroke(ctx, mix(col, (1, 1, 1), 0.5), 1, 3)
            Q.CGContextBeginPath(ctx)
            Q.CGContextMoveToPoint(ctx, x + width / 2, base + hh)
            Q.CGContextAddLineToPoint(ctx, x + width / 2, base + hh + 46)
            Q.CGContextStrokePath(ctx)
            poly(ctx, [(x + width / 2, base + hh + 46), (x + width / 2 + 30, base + hh + 38),
                       (x + width / 2, base + hh + 30)], hx("#E8412F"))
        x += width


def scene_minatomirai(ctx, e, plan, lk, r, songs):
    hz = 420
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 380, hz + 620)
    far = lk.far(0.4)
    # Landmark Tower, three stepped towers, the big wheel, the sail-shaped hotel
    lx = 360 + r.uniform(-30, 30)
    poly(ctx, [(lx - 70, hz), (lx + 70, hz), (lx + 52, hz + 540), (lx - 52, hz + 540)], far)
    rrect(ctx, lx - 40, hz + 540, 80, 24, 6, far)
    for k, (dx, hh) in enumerate(((560, 300), (650, 250), (740, 200))):
        poly(ctx, [(dx - 40, hz), (dx + 40, hz), (dx + 40, hz + hh), (dx + 20, hz + hh + 26),
                   (dx - 20, hz + hh + 26), (dx - 40, hz + hh)], mix(far, lk.hor, 0.1 * k))
    if lk.lit:
        for _ in range(140):
            x = lx + r.uniform(-48, 48)
            y = hz + r.uniform(20, 520)
            if abs(x - lx) < 70 - (y - hz) * 0.03:
                fill(ctx, lk.lamp, r.uniform(0.35, 0.8))
                Q.CGContextFillRect(ctx, ((x, y), (5, 7)))
        disc(ctx, lx, hz + 566, 5, hx("#FF5A5A"))
    wx, wy, wr = 930, hz + 190, 170
    stroke(ctx, far, 1, 6)
    Q.CGContextStrokeEllipseInRect(ctx, ((wx - wr, wy - wr), (2 * wr, 2 * wr)))
    poly(ctx, [(wx - 8, wy), (wx + 8, wy), (wx + 50, hz), (wx - 50, hz)], far)
    for k in range(24):
        a = k * math.tau / 24
        stroke(ctx, far, 0.7, 2)
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, wx, wy)
        Q.CGContextAddLineToPoint(ctx, wx + wr * math.cos(a), wy + wr * math.sin(a))
        Q.CGContextStrokePath(ctx)
        if lk.lit:
            c = (hx("#7FD7FF"), hx("#FF8AC8"), hx("#FFE27A"), hx("#8CFFB0"))[k % 4]
            disc(ctx, wx + wr * math.cos(a), wy + wr * math.sin(a), 5, c)
    if lk.lit:
        glow(ctx, wx, wy, 260, hx("#9CC8FF"), 0.18)
        disc(ctx, wx, wy, 26, hx("#FFFFFF"), 0.4)
    sx = 1110
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, sx - 70, hz)
    Q.CGContextAddQuadCurveToPoint(ctx, sx - 60, hz + 200, sx + 20, hz + 230)
    Q.CGContextAddLineToPoint(ctx, sx + 70, hz)
    Q.CGContextClosePath(ctx)
    fill(ctx, mix(far, lk.hor, 0.15))
    Q.CGContextFillPath(ctx)
    # waterfront buildings = the songs, then the harbour mirrors everything
    band(ctx, mix(lk.sea, lk.hor, 0.2), mix(lk.sea, (0, 0, 0), 0.35), 0, hz - 140)
    buildings(ctx, plan, songs, lk, r, hz - 140, 50, 170)
    img = Q.CGBitmapContextCreateImage(ctx)
    Q.CGContextSaveGState(ctx)
    Q.CGContextClipToRect(ctx, ((0, 0), (SIZE, hz - 140)))
    Q.CGContextTranslateCTM(ctx, 0, 2 * (hz - 140))
    Q.CGContextScaleCTM(ctx, 1, -1)
    Q.CGContextSetAlpha(ctx, 0.35)
    Q.CGContextDrawImage(ctx, ((0, 0), (SIZE, SIZE)), img)
    Q.CGContextRestoreGState(ctx)
    for k in range(40):  # ripples
        y = r.uniform(10, hz - 150)
        fill(ctx, (1, 1, 1), 0.06)
        Q.CGContextFillRect(ctx, ((r.uniform(0, SIZE), y), (r.uniform(40, 200), 2)))
    if plan["variant"].get("ship"):
        x = r.uniform(120, 700)
        poly(ctx, [(x, 120), (x + 300, 120), (x + 270, 80), (x + 30, 80)], mix(lk.land, (0, 0, 0), 0.2))
        rrect(ctx, x + 70, 120, 150, 40, 6, mix(lk.land, (1, 1, 1), 0.25))
    return hz


def scene_fuji(ctx, e, plan, lk, r, songs):
    hz = 400
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 470, hz + 700)
    visible = plan["weather"].get("fuji_visible")
    rock = mix(lk.far(0.35), (0.3, 0.32, 0.4), 0.2) if not lk.night else mix(lk.zen, (0.4, 0.42, 0.55), 0.35)
    snow = mix((1, 1, 1), lk.hor, 0.15) if not lk.night else hx("#C9CCDD")
    if plan["light"] in ("golden", "twilight") and not plan["bodies"]["sun"]["show"]:
        snow = mix(snow, hx("#FFB59A"), 0.4)  # alpenglow when the sun is behind us
    if visible:
        fuji(ctx, 600 + r.uniform(-60, 60), hz, 520, 1250, rock, snow, 0.42)
    else:  # hidden in cloud: only the lower flanks show
        Q.CGContextSaveGState(ctx)
        Q.CGContextClipToRect(ctx, ((0, 0), (SIZE, hz + 170)))
        fuji(ctx, 600, hz, 520, 1250, rock, snow, 0.42)
        Q.CGContextRestoreGState(ctx)
        for k in range(5):
            fill(ctx, mix((1, 1, 1), lk.hor, 0.5), 0.35)
            Q.CGContextFillEllipseInRect(ctx, ((-200 + k * 300 + r.uniform(-60, 60), hz + 120),
                                               (520, 130)))
    # the lake mirrors the mountain
    lake_top = hz
    img = Q.CGBitmapContextCreateImage(ctx)
    band(ctx, mix(lk.sea, lk.hor, 0.3), mix(lk.sea, (0, 0, 0), 0.3), 0, lake_top)
    Q.CGContextSaveGState(ctx)
    Q.CGContextClipToRect(ctx, ((0, 120), (SIZE, lake_top - 120)))
    Q.CGContextTranslateCTM(ctx, 0, 2 * lake_top)
    Q.CGContextScaleCTM(ctx, 1, -1)
    Q.CGContextSetAlpha(ctx, 0.4)
    Q.CGContextDrawImage(ctx, ((0, 0), (SIZE, SIZE)), img)
    Q.CGContextRestoreGState(ctx)
    for k in range(30):
        fill(ctx, (1, 1, 1), 0.07)
        Q.CGContextFillRect(ctx, ((r.uniform(0, SIZE), r.uniform(130, lake_top - 10)),
                                  (r.uniform(60, 240), 2)))
    # near shore: a band of trees, one per song, height by energy
    xs = []
    n = len(songs)
    tops = []
    for k, (h, w, t, i) in enumerate(songs):
        x = -20 + (SIZE + 40) * (k + 0.5) / n
        size = 34 + 40 * h
        tree(ctx, x, 120 + size * 0.6, size, mix(lk.land, (0.1, 0.25, 0.12), 0.3), lk,
             rng("tree", plan["day"], i))
        tops.append((x, 120 + size * 1.1))
        xs.append(x)
    fill(ctx, lk.land)
    Q.CGContextFillRect(ctx, ((0, 0), (SIZE, 124)))
    marks(ctx, plan, songs, tops, lk)
    hl = plan.get("highlights") or {}
    if hl.get("most_played") is not None and hl["most_played"] < len(xs):
        torii(ctx, xs[hl["most_played"]], 124, 0.75, hx("#D8432E"))
    return hz


def scene_kamakura(ctx, e, plan, lk, r, songs):
    hz = 360
    paint_sky(ctx, plan, lk, r, hz)
    paint_clouds(ctx, lk, r, hz + 500, hz + 720)
    hills = [(x, hz + 120 + 70 * math.sin(x / 170 + 1.3)) for x in range(-40, SIZE + 80, 80)]
    ridge(ctx, hills, lk.far(0.45))
    # the seated Buddha, three-quarters of a cover high
    bc = mix(hx("#4D6B62"), lk.land, 0.45) if not lk.night else mix(hx("#2F3A44"), lk.land, 0.4)
    cx, by = 600, 150
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, cx - 330, by)
    Q.CGContextAddCurveToPoint(ctx, cx - 340, by + 120, cx - 260, by + 200, cx - 200, by + 230)
    Q.CGContextAddCurveToPoint(ctx, cx - 210, by + 330, cx - 190, by + 420, cx - 120, by + 470)
    Q.CGContextAddLineToPoint(ctx, cx + 120, by + 470)
    Q.CGContextAddCurveToPoint(ctx, cx + 190, by + 420, cx + 210, by + 330, cx + 200, by + 230)
    Q.CGContextAddCurveToPoint(ctx, cx + 260, by + 200, cx + 340, by + 120, cx + 330, by)
    Q.CGContextClosePath(ctx)
    fill(ctx, bc)
    Q.CGContextFillPath(ctx)
    rrect(ctx, cx - 44, by + 460, 88, 40, 16, bc)  # neck
    Q.CGContextFillEllipseInRect(ctx, ((cx - 92, by + 470), (184, 210)))  # head
    for k in range(15):  # snail-shell curls make the crown's outline bumpy
        a = math.pi * (0.12 + 0.76 * k / 14)
        disc(ctx, cx + 92 * math.cos(a), by + 575 + 105 * math.sin(a), 13, bc)
    Q.CGContextFillEllipseInRect(ctx, ((cx - 44, by + 660), (88, 56)))  # low ushnisha
    for sgn in (-1, 1):  # long ears
        rrect(ctx, cx + sgn * 92 - 14, by + 520, 28, 110, 12, bc)
    disc(ctx, cx, by + 590, 4, mix(bc, (1, 1, 1), 0.4))
    if lk.lit:
        glow(ctx, cx, by + 320, 420, hx("#FFC98A"), 0.16)
    # the songs: trees in the temple grounds; lanterns for new songs
    n = len(songs)
    tops = []
    for k, (h, w, t, i) in enumerate(songs):
        side = -1 if k % 2 == 0 else 1
        j = k // 2
        x = cx + side * (380 + j * (220 / max(1, n // 2)) * 1.6)
        x = max(30, min(SIZE - 30, x if abs(x - cx) < 590 else cx + side * (380 + (j % 5) * 44)))
        size = 40 + 60 * h
        tree(ctx, x, 120 + size * 0.5 + (j % 3) * 18, size, mix(lk.land, (0.12, 0.3, 0.16), 0.35),
             lk, rng("ktree", plan["day"], i))
        tops.append((x, 120 + size * 1.05 + (j % 3) * 18))
    fill(ctx, mix(lk.land, (0.4, 0.38, 0.33), 0.2))
    Q.CGContextFillRect(ctx, ((0, 0), (SIZE, 130)))
    marks(ctx, plan, songs, tops, lk)
    return hz


SCENES = {"shonan": scene_shonan, "shichirigahama": scene_shichirigahama, "tokyo": scene_tokyo,
          "minatomirai": scene_minatomirai, "fuji": scene_fuji, "kamakura": scene_kamakura}


# ------------------------------------------------------------------ overlays


def paint_overlays(ctx, plan, lk, r):
    ov = plan["overlays"]
    if "fireworks" in ov:
        for _ in range(3):
            x, y, rad = r.uniform(200, 1000), r.uniform(700, 950), r.uniform(80, 150)
            if in_header(x, y, 120):
                x += 400
            c = r.choice((hx("#FFD36E"), hx("#FF7AA8"), hx("#8FE3FF"), hx("#B6FF8F")))
            glow(ctx, x, y, rad * 1.6, c, 0.18)
            for k in range(36):
                a = k * math.tau / 36
                stroke(ctx, c, 0.85, 2.5)
                Q.CGContextBeginPath(ctx)
                Q.CGContextMoveToPoint(ctx, x + rad * 0.3 * math.cos(a), y + rad * 0.3 * math.sin(a))
                Q.CGContextAddLineToPoint(ctx, x + rad * math.cos(a), y + rad * math.sin(a))
                Q.CGContextStrokePath(ctx)
                disc(ctx, x + rad * math.cos(a), y + rad * math.sin(a), 3, c)
    if "momiji" in ov or "sakura" in ov:
        colors = ((hx("#D9482C"), hx("#F08A2E"), hx("#B83226")) if "momiji" in ov
                  else (hx("#F7C6D4"), hx("#FBE0E8"), hx("#F2A9BE")))
        many = plan["scene"] in ("kamakura", "fuji")
        count = 0 if lk.night else (46 if many else 12)
        for _ in range(count):
            x, y = r.uniform(0, SIZE), r.uniform(80, SIZE - 60)
            if in_header(x, y):
                continue
            Q.CGContextSaveGState(ctx)
            Q.CGContextTranslateCTM(ctx, x, y)
            Q.CGContextRotateCTM(ctx, r.uniform(0, math.tau))
            c = r.choice(colors)
            s = r.uniform(7, 13)
            if "momiji" in ov:  # five-pointed leaf
                pts = []
                for k in range(10):
                    rr = s if k % 2 == 0 else s * 0.45
                    a = k * math.pi / 5
                    pts.append((rr * math.cos(a), rr * math.sin(a)))
                poly(ctx, pts, c, 0.9)
            else:  # petal
                Q.CGContextFillEllipseInRect(ctx, ((-s, -s * 0.45), (2 * s, s * 0.9)))
            Q.CGContextRestoreGState(ctx)
    if "christmas" in ov:
        y0 = SIZE - 300
        for row in range(2):
            pts = [(x, y0 - row * 60 - 40 * math.sin(math.pi * x / SIZE)) for x in range(0, SIZE + 1, 30)]
            stroke(ctx, (0.1, 0.1, 0.12), 0.6, 2)
            Q.CGContextBeginPath(ctx)
            Q.CGContextMoveToPoint(ctx, *pts[0])
            for p in pts[1:]:
                Q.CGContextAddLineToPoint(ctx, *p)
            Q.CGContextStrokePath(ctx)
            for k, (x, y) in enumerate(pts):
                if in_header(x, y, 0):
                    continue
                c = (hx("#FF5A5A"), hx("#FFE27A"), hx("#5AD08A"), hx("#8FD8FF"))[k % 4]
                glow(ctx, x, y - 6, 16, c, 0.6)
                disc(ctx, x, y - 6, 4, c)
    if "new_year" in ov:  # kadomatsu in the lower right corner
        x, y = SIZE - 170, 40
        for k, h in enumerate((180, 230, 150)):
            bx = x + k * 30
            poly(ctx, [(bx, y), (bx + 22, y), (bx + 22, y + h - 20), (bx, y + h)], hx("#5E9E4E"))
        rrect(ctx, x - 20, y, 130, 70, 10, hx("#C9A66B"))
        for k in range(5):
            disc(ctx, x - 20 + k * 30, y + 80, 20, hx("#2F6B3A"))


# ------------------------------------------------------------------ text + contrast guard


def text_rect(x, y, size, w):
    return (x, y - size * 0.25, w, size * 1.05)


def measure(ctx, rects, ink):
    raw = livecover._pixels(ctx)
    luma = 0.2126 * livecover._LUMA[int(ink[0] * 255)] + 0.7152 * livecover._LUMA[
        int(ink[1] * 255)] + 0.0722 * livecover._LUMA[int(ink[2] * 255)]
    return min(livecover._worst_contrast(raw, r, luma) for r in rects)


def header(ctx, e, plan, lk):
    program = draw.PROGRAMS[plan["theme"]]
    w = plan["weather"]
    line = f"{e['day'].month}.{e['day'].day}  {e['weekday']} · {WX_ZH.get(w['kind'], '')}"
    if w.get("temp") is not None:
        line += f" {round(w['temp'])}°"
    rects = [text_rect(M, SIZE - M - 58, 64, 300), text_rect(M + 2, SIZE - M - 120, 38, 420)]
    white, dark = (1, 1, 1), (0.08, 0.1, 0.14)
    ink = max((white, dark), key=lambda c: measure(ctx, rects, c))
    contrast = measure(ctx, rects, ink)
    veil = (0.02, 0.03, 0.08) if ink == white else (0.98, 0.98, 0.96)
    steps = 0
    while contrast < 4.5 and steps < 6:  # deepen behind the type until it reads
        livecover._scrim(ctx, CS, veil, True, 420, 0.2)
        contrast = measure(ctx, rects, ink)
        steps += 1
    text(ctx, program, M, SIZE - M - 58, 64, ink, "semibold", kern=0.06)
    text(ctx, line, M + 2, SIZE - M - 120, 38, ink, "medium", a=0.88)
    return round(contrast, 1)


def footer(ctx, e, plan):
    if plan["stage"] != "final" or not e.get("title"):
        return None
    g = Q.CGGradientCreateWithColorComponents(CS, [0, 0, 0, 0.62, 0, 0, 0, 0.0], [0.0, 1.0], 2)
    Q.CGContextDrawLinearGradient(ctx, g, (0, 0), (0, 200), 0)
    rect = [text_rect(M, 40, 36, 900)]
    c = measure(ctx, rect, (1, 1, 1))
    text(ctx, e["title"], M, 40, 36, (1, 1, 1), "medium", a=0.96, maxw=SIZE - 2 * M)
    return round(c, 1)


WX_ZH = dict(clear="晴", partly="晴间多云", cloudy="多云", overcast="阴", fog="雾", drizzle="毛毛雨",
             rain="雨", heavy_rain="大雨", snow="雪", thunder="雷雨")


def render(e, plan, n_plan, path):
    with objc.autorelease_pool():
        ctx = draw.canvas()
        lk = Look(plan)
        r = rng("paint", plan["theme"], plan["day"], plan["scene"])
        songs = song_layout(e, plan, n_plan)
        SCENES[plan["scene"]](ctx, e, plan, lk, r, songs)
        paint_overlays(ctx, plan, lk, r)
        paint_weather(ctx, plan, lk, r)
        top_c = header(ctx, e, plan, lk)
        bot_c = footer(ctx, e, plan)
        png = draw._png(Q.CGBitmapContextCreateImage(ctx))
    Path(path).write_bytes(png)
    return top_c, bot_c


# ------------------------------------------------------------------ demo driver


def edition_facts(db, e, hourly_cache, recent):
    day = e["day"]
    if day not in hourly_cache:
        try:
            hourly_cache[day] = cp.fetch_hourly(day)
        except Exception:
            hourly_cache[day] = None
    hh, mm = map(int, cp.SHOW_TIMES[e["theme"]].split(":"))
    when = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=cp.JST)
    w = cp.weather_at(hourly_cache[day], when) if hourly_cache[day] else None
    w = w or cp.from_daily(e["code"], e["weather_zh"])
    hits = focus_hits(db, e["tracks"])
    for t in e["tracks"]:
        t["focus"] = False
    return cp.facts_for(e["theme"], day, w, tracks=e["tracks"], focus_hits=hits,
                        recent_scenes=recent), hits


def focus_hits(db, tracks):
    rows = db.execute("select keywords, name from focus where status='active'").fetchall()
    keys = []
    for kw, name in rows:
        keys += [k.lower() for k in json.loads(kw or "[]")] + [name.lower()]
    return sum(any(k and k in f"{t.get('name') or ''} {t.get('artist') or ''}".lower() for k in keys)
               for t in tracks)


def main(argv):
    force = [a for a in argv if a.startswith("--force-date")]
    argv = [a for a in argv if not a.startswith("--force-date")]
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    live_path = os.path.expanduser("~/Library/Application Support/apple-music-radio/radio.sqlite3")
    live = sqlite3.connect("file:" + live_path.replace(" ", "%20") + "?mode=ro", uri=True)
    copy = out / "radio-copy.sqlite3"
    db = sqlite3.connect(copy)
    live.backup(db)
    live.close()
    from applemusic_mcp.radio.store import Store
    store = Store(copy)
    plan_n = {"commute": 20, "lunch": 15, "evening": 20, "night": 25, "special": 20}
    cache, recent, rows, small, labels, report = {}, [], [], [], [], []
    for a in argv[1:]:
        e = draw.load(db, int(a), store)
        facts, hits = edition_facts(db, e, cache, recent)
        pre = cp.plan(facts, stage="preview")
        fin = cp.finalize(pre, facts, e["tracks"])
        recent.insert(0, fin["scene"])
        row = []
        for p in (pre, fin):
            f = out / f"{e['id']}-{p['stage']}.png"
            c1, c2 = render(e, p, plan_n[e["theme"]], f)
            cap = (f"{draw.PROGRAMS[e['theme']]} {e['day'].month}.{e['day'].day} "
                   f"{'前一晚' if p['stage'] == 'preview' else '当天'}·{cp.SCENES[p['scene']]['zh']}")
            row.append((f, cap))
            report.append(dict(edition=e["id"], stage=p["stage"], scene=p["scene"],
                               light=p["light"], weather=p["weather"]["kind"],
                               fuji=p["weather"].get("fuji_visible"),
                               sun=p["bodies"]["sun"]["show"], moon=p["bodies"]["moon"]["show"],
                               overlays=p["overlays"], why=p["why"], contrast=[c1, c2]))
        small.append(row[1][0])
        rows.append(row)
        labels.append(f"#{e['id']}")
    for spec in force:  # seasonal demo: a real edition's songs on a forced date
        _, rest = spec.split("=", 1)
        eid, day, theme = rest.split(":")
        e = draw.load(db, int(eid), store)
        e["day"], e["theme"] = dt.date.fromisoformat(day), theme
        w = {"kind": "clear", "code": 0, "cloud": 10, "wind": "calm", "temp": None,
             "fuji_visible": True}
        facts = cp.facts_for(theme, e["day"], w, tracks=e["tracks"], recent_scenes=[])
        p = cp.finalize(cp.plan(facts), facts, e["tracks"])
        f = out / f"forced-{day}-{theme}.png"
        render(e, p, plan_n[theme], f)
        rows.append([(f, f"演示·假定 {day[5:]} {cp.SCENES[p['scene']]['zh']}")])
        labels.append("演示")
        report.append(dict(forced=day, theme=theme, scene=p["scene"], overlays=p["overlays"],
                           why=p["why"]))
    # pad rows for the sheet
    width = max(len(r_) for r_ in rows)
    flat = []
    for r_ in rows:
        flat += r_
    grid = [flat[i:i + 4] for i in range(0, len(flat), 4)]
    draw.sheet(grid, small[:10], out / "plan-sheet.png", [""] * len(grid))
    (out / "plans.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(out / "plan-sheet.png")
    return width


if __name__ == "__main__":
    main(sys.argv[1:])
