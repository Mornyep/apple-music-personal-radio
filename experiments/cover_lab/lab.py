"""Cover lab: prototype generative covers (offline; writes PNG files only).

Four styles, each in two variants:
  * preview — drawn the night before: date, forecast, season, lunar day only;
  * full    — the same base layout plus layers taken from that edition's songs.
The base layout is seeded on (theme, date) only, so swapping preview -> full the
next day changes what is *on* the picture, not where things are.

Run:  .venv/bin/python experiments/cover_lab/lab.py OUT_DIR EDITION_ID [EDITION_ID ...]
Reads the live database read-only. Touches no app.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import random
import sqlite3
import sys
from pathlib import Path

import objc
import Quartz as Q
from AppKit import (
    NSAttributedString,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSFontWeightBold,
    NSFontWeightHeavy,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSForegroundColorAttributeName,
    NSGraphicsContext,
    NSKernAttributeName,
    NSStringDrawingUsesDeviceMetrics,
    NSURL,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from applemusic_mcp.radio.cover import _png  # noqa: E402  (same PNG contract as live covers)

SIZE = 1200
M = 92
CS = Q.CGColorSpaceCreateWithName(Q.kCGColorSpaceSRGB)
PROGRAMS = {"commute": "通勤电台", "lunch": "午休电台", "evening": "傍晚电台",
            "night": "深夜电台", "special": "特别放送"}
DEPART = {"commute": "07:00", "lunch": "11:30", "evening": "16:30", "night": "21:30",
          "special": "06:30"}


def hx(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


PALETTES = {  # bg, mid, light, accent, accent2, ink, dark-ink?
    "commute": ("#0E3A52", "#1F6F8B", "#F3E9D2", "#FF9F6B", "#7FE3C6", "#FFFFFF"),
    "lunch": ("#FFE39A", "#8FCDE6", "#FFF8E6", "#E8553B", "#2E7D8C", "#2A2420"),
    "evening": ("#6E2A1A", "#D9772F", "#FFE1B0", "#FFD166", "#8E5BD0", "#FFF6EA"),
    "night": ("#0D1130", "#2D2A6B", "#C9C3FF", "#FFCF70", "#7EE0FF", "#EEEAFF"),
    "special": ("#5A0F23", "#B3262E", "#FFE3B3", "#FFC94A", "#FF8FA3", "#FFF3E0"),
}


def palette(theme, weather):
    bg, mid, light, acc, acc2, ink = (hx(c) for c in PALETTES.get(theme, PALETTES["night"]))
    grey = hx("#8A8F98")
    w = {"rain": 0.32, "cloud": 0.22, "fog": 0.3, "snow": 0.15}.get(weather, 0)
    bg, mid = mix(bg, grey, w), mix(mid, grey, w)
    return dict(bg=bg, mid=mid, light=light, acc=acc, acc2=acc2, ink=ink,
                dark_ink=sum(ink) < 1.5)


def weather_kind(code, text):
    text = text or ""
    if code is not None:
        if code in (0, 1):
            return "clear"
        if code in (2, 3):
            return "cloud"
        if code in (45, 48):
            return "fog"
        if 71 <= code <= 77 or code in (85, 86):
            return "snow"
        if code >= 51:
            return "rain"
    for k, words in (("snow", "雪"), ("rain", "雨"), ("fog", "雾"), ("cloud", "阴云")):
        if any(w in text for w in words):
            return k
    return "clear"


def rng(*parts):
    seed = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return random.Random(int.from_bytes(seed[:8], "big"))


# ------------------------------------------------------------------ data


def load(db, edition_id, store=None):
    row = db.execute(
        "select theme, edition_date, title, track_ids, context, published_at, created_at "
        "from editions where id=?", (edition_id,)).fetchone()
    theme, day, title, ids, ctx, published, created = row
    ids, ctx = json.loads(ids), json.loads(ctx or "{}")
    at = published or created
    tracks = []
    for cid in ids:
        r = db.execute(
            "select c.name, c.artist, c.release_date, c.duration_ms, c.genres, a.tempo, a.lufs "
            "from catalog_tracks c left join audio_features a on a.isrc=c.isrc "
            "where c.catalog_id=?", (cid,)).fetchone() or (None,) * 7
        heard = db.execute(
            "select coalesce(max(t.played_count),0) from track_links l join local_tracks t "
            "using(persistent_id) where l.catalog_id=?", (cid,)).fetchone()[0]
        name, artist, rel, dur, genres, tempo, lufs = r
        tracks.append(dict(id=cid, name=name, artist=artist or "?",
                           year=int(rel[:4]) if rel else None,
                           dur=(dur or 240000) / 1000, tempo=tempo, lufs=lufs,
                           plays=heard, new=False))
    if store is not None:  # the radio's own definition of a never-played song
        from applemusic_mcp.radio import pool
        fresh = set(map(str, pool.unheard(store, [
            dict(id=t["id"], name=t["name"], artist=t["artist"]) for t in tracks])))
        for t in tracks:
            t["new"] = str(t["id"]) in fresh
    w = ctx.get("weather") or {}
    d = ctx.get("day") or {}
    return dict(id=edition_id, theme=theme, day=dt.date.fromisoformat(day), title=title,
                tracks=tracks, weather_zh=w.get("description"), code=w.get("code"),
                tmax=w.get("temp_max"), tmin=w.get("temp_min"),
                weekday=d.get("weekday_zh") or "周一二三四五六日"[0],
                lunar_day=(d.get("lunar") or {}).get("day"), term=d.get("current_solar_term"))


def energy(t):
    if t["lufs"] is not None:
        return max(0.0, min(1.0, (t["lufs"] + 18) / 12))
    if t["tempo"]:
        return max(0.0, min(1.0, (t["tempo"] - 70) / 110))
    return 0.35 + 0.3 * rng("e", t["id"]).random()


# ------------------------------------------------------------------ drawing primitives


def canvas():
    return Q.CGBitmapContextCreate(None, SIZE, SIZE, 8, SIZE * 4, CS, Q.kCGImageAlphaNoneSkipLast)


def fill(ctx, rgb, a=1.0):
    Q.CGContextSetRGBFillColor(ctx, *rgb, a)


def stroke(ctx, rgb, a=1.0, w=1.0):
    Q.CGContextSetRGBStrokeColor(ctx, *rgb, a)
    Q.CGContextSetLineWidth(ctx, w)


def disc(ctx, x, y, r, rgb, a=1.0):
    fill(ctx, rgb, a)
    Q.CGContextFillEllipseInRect(ctx, ((x - r, y - r), (2 * r, 2 * r)))


def glow(ctx, x, y, r, rgb, a):
    g = Q.CGGradientCreateWithColorComponents(CS, [*rgb, a, *rgb, 0.0], [0.0, 1.0], 2)
    Q.CGContextDrawRadialGradient(ctx, g, (x, y), 0, (x, y), r, 0)


def vgrad(ctx, top, bottom, y0=0, y1=SIZE):
    g = Q.CGGradientCreateWithColorComponents(CS, [*bottom, 1, *top, 1], [0.0, 1.0], 2)
    Q.CGContextDrawLinearGradient(ctx, g, (0, y0), (0, y1),
                                  Q.kCGGradientDrawsBeforeStartLocation
                                  | Q.kCGGradientDrawsAfterEndLocation)


FONTS = {"heavy": NSFontWeightHeavy, "bold": NSFontWeightBold,
         "semibold": NSFontWeightSemibold, "medium": NSFontWeightMedium}
CJK = {"heavy": "PingFangSC-Semibold", "bold": "PingFangSC-Semibold",
       "semibold": "PingFangSC-Semibold", "medium": "PingFangSC-Medium"}


def font(size, weight="semibold", latin=False, mono=False):
    if mono:
        return NSFont.monospacedSystemFontOfSize_weight_(size, FONTS[weight])
    if latin:
        return NSFont.systemFontOfSize_weight_(size, FONTS[weight])
    return NSFont.fontWithName_size_(CJK[weight], size) or NSFont.systemFontOfSize_weight_(
        size, FONTS[weight])


def attr(text, f, rgb, a=1.0, kern=0.0):
    return NSAttributedString.alloc().initWithString_attributes_(text, {
        NSFontAttributeName: f,
        NSForegroundColorAttributeName: NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, a),
        NSKernAttributeName: kern * f.pointSize(),
    })


def width(at):
    r = at.boundingRectWithSize_options_((1e5, 1e5), NSStringDrawingUsesDeviceMetrics)
    return max(at.size().width, r.origin.x + r.size.width)


def text(ctx, s, x, y, size, rgb, weight="semibold", a=1.0, latin=False, mono=False,
         kern=0.0, maxw=None, anchor="left"):
    f = font(size, weight, latin, mono)
    at = attr(s, f, rgb, a, kern)
    while maxw and width(at) > maxw and size > 14:
        size -= 2
        f = font(size, weight, latin, mono)
        at = attr(s, f, rgb, a, kern)
    w = width(at)
    if anchor == "right":
        x -= w
    elif anchor == "center":
        x -= w / 2
    ns = NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False)
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(ns)
        at.drawWithRect_options_(((x, y), (SIZE * 4, SIZE)), 0)
        ns.flushGraphics()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    return w


def header(ctx, e, p, ink=None, date_inline=True):
    """Program name top-left, small date line under it (the 'small date' layout)."""
    ink = ink or p["ink"]
    text(ctx, PROGRAMS[e["theme"]], M, SIZE - M - 58, 64, ink, "semibold", kern=0.06)
    line = f"{e['day'].month}.{e['day'].day}  {e['weekday']}"
    if e["weather_zh"]:
        line += f" · {e['weather_zh']}"
    if e["tmax"] is not None:
        line += f" {round(e['tmax'])}°"
    text(ctx, line, M + 2, SIZE - M - 120, 38, ink, "medium", a=0.82)


def smooth_path(ctx, pts):
    """Catmull-Rom through pts as cubic Béziers (path must already be started)."""
    for i in range(len(pts) - 1):
        p0 = pts[max(0, i - 1)]
        p1, p2 = pts[i], pts[i + 1]
        p3 = pts[min(len(pts) - 1, i + 2)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        Q.CGContextAddCurveToPoint(ctx, *c1, *c2, *p2)


# ------------------------------------------------------------------ style 1: record grooves


def style_groove(ctx, e, p, full, n_plan):
    r0 = rng("groove", e["theme"], e["day"])
    fill(ctx, p["bg"])
    Q.CGContextFillRect(ctx, ((0, 0), (SIZE, SIZE)))
    cx, cy = 700 + r0.uniform(-40, 40), 470 + r0.uniform(-40, 30)
    glow(ctx, cx, cy, 900, p["mid"], 0.55)
    R, Rin = 560.0, 205.0
    vinyl = mix(p["bg"], (0.05, 0.05, 0.07), 0.78)
    Q.CGContextSaveGState(ctx)
    Q.CGContextSetShadowWithColor(ctx, (0, -18), 50, Q.CGColorCreateSRGB(0, 0, 0, 0.45))
    disc(ctx, cx, cy, R, vinyl)
    Q.CGContextRestoreGState(ctx)

    tracks = e["tracks"] if full else [dict(id=f"plan{i}", dur=1.0, new=False, tempo=None,
                                            lufs=None) for i in range(n_plan)]
    total = sum(t["dur"] for t in tracks)
    gap = 7.0
    span = (R - 18 - Rin) - gap * (len(tracks) - 1)
    r_out = R - 18
    for i, t in enumerate(tracks):
        band = span * t["dur"] / total
        rt = rng("g", t["id"])
        k = int((t["tempo"] or rt.uniform(80, 170)) / 14)
        amp = 0.6 + 2.6 * (energy(t) if full else 0.4)
        phase = rt.uniform(0, math.tau)
        col, a = (p["acc"], 0.62) if (full and t["new"]) else (p["light"], 0.20)
        r = r_out
        while r > r_out - band:
            stroke(ctx, col, a * rt.uniform(0.6, 1.0), 1.3)
            Q.CGContextBeginPath(ctx)
            for s in range(0, 361, 3):
                th = math.radians(s)
                rr = r + amp * math.sin(k * th + phase)
                x, y = cx + rr * math.cos(th), cy + rr * math.sin(th)
                (Q.CGContextMoveToPoint if s == 0 else Q.CGContextAddLineToPoint)(ctx, x, y)
            Q.CGContextClosePath(ctx)
            Q.CGContextStrokePath(ctx)
            r -= 5.5
        r_out -= band + gap
    # sheen
    Q.CGContextSaveGState(ctx)
    Q.CGContextAddEllipseInRect(ctx, ((cx - R, cy - R), (2 * R, 2 * R)))
    Q.CGContextClip(ctx)
    for ang, a in ((r0.uniform(35, 55), 0.10), (r0.uniform(215, 235), 0.07)):
        th = math.radians(ang)
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, cx, cy)
        Q.CGContextAddArc(ctx, cx, cy, R, th - 0.18, th + 0.18, 0)
        Q.CGContextClosePath(ctx)
        fill(ctx, (1, 1, 1), a)
        Q.CGContextFillPath(ctx)
    Q.CGContextRestoreGState(ctx)
    # label
    lab = p["acc2"] if not p["dark_ink"] else p["light"]
    disc(ctx, cx, cy, Rin - 22, lab)
    disc(ctx, cx, cy, 9, vinyl)
    ink = (0.1, 0.1, 0.12)
    text(ctx, f"{e['day'].month}.{e['day'].day}", cx, cy + 40, 74, ink, "bold",
         latin=True, anchor="center")
    if full:
        mins = round(sum(t["dur"] for t in e["tracks"]) / 60)
        new = sum(t["new"] for t in e["tracks"])
        sub = f"{len(e['tracks'])} 首 · {mins} 分" + (f" · 新 {new}" if new else "")
    else:
        sub = f"{DEPART[e['theme']]} 开播"
    text(ctx, sub, cx, cy - 52, 26, ink, "medium", anchor="center", a=0.8)
    text(ctx, "SIDE A" if e["theme"] in ("commute", "lunch") else "SIDE B", cx, cy - 92, 18,
         ink, "semibold", latin=True, anchor="center", a=0.55, kern=0.3)
    header(ctx, e, p)


# ------------------------------------------------------------------ style 2: skyline


SKY = {
    "commute": ("#163E5C", "#F5B48A"), "lunch": ("#69BDE3", "#FFF3D1"),
    "evening": ("#3A1C4E", "#F28A3C"), "night": ("#050918", "#1E2452"),
    "special": ("#4A0E25", "#E8743B"),
}


def style_skyline(ctx, e, p, full, n_plan):
    r0 = rng("sky", e["theme"], e["day"])
    wk = weather_kind(e["code"], e["weather_zh"])
    top, hor = (hx(c) for c in SKY[e["theme"]])
    if wk in ("cloud", "rain", "fog"):
        g = hx("#9097A3") if e["theme"] in ("lunch", "commute") else hx("#4A4F5E")
        top, hor = mix(top, g, 0.45), mix(hor, g, 0.4)
    vgrad(ctx, top, hor, 300, SIZE)
    night = e["theme"] == "night"
    if night or e["theme"] == "evening":
        for _ in range(170 if night else 50):
            x, y = r0.uniform(0, SIZE), r0.uniform(560, SIZE)
            disc(ctx, x, y, r0.uniform(0.8, 2.4), (1, 1, 1), r0.uniform(0.15, 0.8))
    # sun / moon
    sx, sy, sr = {"commute": (300, 600, 80), "lunch": (860, 930, 70),
                  "evening": (880, 520, 110), "night": (880, 930, 62),
                  "special": (600, 640, 120)}[e["theme"]]
    sx += r0.uniform(-30, 30)
    body = {"commute": "#FFD6A0", "lunch": "#FFF7D6", "evening": "#FFC06A",
            "night": "#FFF4D8", "special": "#FFD27A"}[e["theme"]]
    if wk not in ("rain", "fog"):
        glow(ctx, sx, sy, sr * 4, hx(body), 0.35 if wk == "clear" else 0.15)
        disc(ctx, sx, sy, sr, hx(body), 1.0 if wk == "clear" else 0.55)
        if night and e["lunar_day"]:  # phase from the lunar day: 15 = full
            ph = (e["lunar_day"] - 1) / 29.5
            off = sr * 2 * (1 - abs(1 - 2 * ph)) * (1 if ph < 0.5 else -1)
            disc(ctx, sx + (sr * 2 - abs(off)) * (1 if ph < 0.5 else -1) * -1, sy, sr * 1.02,
                 top, 0.96)
    if wk in ("cloud", "rain", "fog", "snow"):
        cc = (1, 1, 1) if e["theme"] in ("lunch", "commute") else hx("#9AA0B5")
        for _ in range(7):
            x, y = r0.uniform(-100, SIZE), r0.uniform(700, 1050)
            for _ in range(5):
                disc(ctx, x + r0.uniform(-90, 90), y + r0.uniform(-20, 30), r0.uniform(40, 90),
                     cc, 0.22)
    # far ridges (base layout)
    base_cols = [mix(hor, p["bg"], 0.35), mix(hor, p["bg"], 0.6)]
    for li, (yb, amp, col) in enumerate(((560, 70, base_cols[0]), (470, 90, base_cols[1]))):
        pts = [(x, yb + amp * math.sin(x / r0.uniform(90, 160) + li) +
                r0.uniform(-amp, amp) * 0.4) for x in range(-40, SIZE + 80, 80)]
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, -40, 0)
        Q.CGContextAddLineToPoint(ctx, *pts[0])
        smooth_path(ctx, pts)
        Q.CGContextAddLineToPoint(ctx, SIZE + 80, 0)
        Q.CGContextClosePath(ctx)
        fill(ctx, col)
        Q.CGContextFillPath(ctx)
    # front ridge: one peak per song, height from its energy
    front = mix(p["bg"], (0.02, 0.02, 0.04), 0.65)
    n = len(e["tracks"]) if full else n_plan
    xs = [-30 + (SIZE + 60) * (i + 0.5) / n for i in range(n)]
    if full:
        hs = [190 + 170 * energy(t) for t in e["tracks"]]
    else:
        hs = [210 + 60 * math.sin(i * 1.7 + r0.random()) for i in range(n)]
    pts = [(-40, 150)]
    for i, (x, h) in enumerate(zip(xs, hs)):
        pts.append((x, h))
        if i < n - 1:
            pts.append(((x + xs[i + 1]) / 2, min(h, hs[i + 1]) * 0.86))
    pts.append((SIZE + 40, 150))
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, -40, 0)
    Q.CGContextAddLineToPoint(ctx, *pts[0])
    smooth_path(ctx, pts)
    Q.CGContextAddLineToPoint(ctx, SIZE + 40, 0)
    Q.CGContextClosePath(ctx)
    fill(ctx, front)
    Q.CGContextFillPath(ctx)
    if full:  # a lantern on every new song's peak
        for x, h, t in zip(xs, hs, e["tracks"]):
            if t["new"]:
                glow(ctx, x, h + 14, 46, p["acc"], 0.6)
                disc(ctx, x, h + 14, 7, p["acc"])
    if wk == "rain":
        stroke(ctx, (1, 1, 1), 0.18, 2)
        for _ in range(140):
            x, y = r0.uniform(0, SIZE + 200), r0.uniform(0, SIZE)
            Q.CGContextBeginPath(ctx)
            Q.CGContextMoveToPoint(ctx, x, y)
            Q.CGContextAddLineToPoint(ctx, x - 22, y - 60)
            Q.CGContextStrokePath(ctx)
    if wk == "snow":
        for _ in range(160):
            disc(ctx, r0.uniform(0, SIZE), r0.uniform(0, SIZE), r0.uniform(2, 6), (1, 1, 1), 0.7)
    ink = (1, 1, 1) if sum(top) < 1.8 else (0.12, 0.12, 0.16)
    header(ctx, e, p, ink=ink)
    if full and e["title"]:
        text(ctx, e["title"], M, M - 4, 40, (1, 1, 1), "medium", a=0.9, maxw=SIZE - 2 * M)
    elif e["term"]:
        text(ctx, e["term"], M, M - 4, 40, (1, 1, 1), "medium", a=0.7)


# ------------------------------------------------------------------ style 3: ticket


def style_ticket(ctx, e, p, full, n_plan):
    r0 = rng("ticket", e["theme"], e["day"])
    fill(ctx, p["bg"])
    Q.CGContextFillRect(ctx, ((0, 0), (SIZE, SIZE)))
    stroke(ctx, p["mid"], 0.35, 14)
    for k in range(-SIZE, SIZE * 2, 64):  # diagonal stripes
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, k, 0)
        Q.CGContextAddLineToPoint(ctx, k + SIZE, SIZE)
        Q.CGContextStrokePath(ctx)
    header(ctx, e, p)
    W, H = 1000, 560
    Q.CGContextSaveGState(ctx)
    Q.CGContextTranslateCTM(ctx, 600, 520)
    Q.CGContextRotateCTM(ctx, math.radians(r0.uniform(-6, -2.5)))
    Q.CGContextTranslateCTM(ctx, -W / 2, -H / 2)
    paper, ink = hx("#FBF4E4"), (0.13, 0.12, 0.12)
    Q.CGContextSaveGState(ctx)
    Q.CGContextSetShadowWithColor(ctx, (0, -16), 34, Q.CGColorCreateSRGB(0, 0, 0, 0.4))
    path = Q.CGPathCreateWithRoundedRect(((0, 0), (W, H)), 22, 22, None)
    Q.CGContextAddPath(ctx, path)
    fill(ctx, paper)
    Q.CGContextFillPath(ctx)
    Q.CGContextRestoreGState(ctx)
    fill(ctx, p["acc"])
    Q.CGContextFillRect(ctx, ((0, H - 56), (W, 34)))
    stub = 735
    disc(ctx, stub, H, 26, p["bg"])  # notches
    disc(ctx, stub, 0, 26, p["bg"])
    stroke(ctx, ink, 0.4, 3)
    Q.CGContextSetLineDash(ctx, 0, [10, 10], 2)
    Q.CGContextBeginPath(ctx)
    Q.CGContextMoveToPoint(ctx, stub, 30)
    Q.CGContextAddLineToPoint(ctx, stub, H - 30)
    Q.CGContextStrokePath(ctx)
    Q.CGContextSetLineDash(ctx, 0, None, 0)
    text(ctx, f"RADIO EXPRESS  ·  NO.{e['id']:04d}", 46, H - 48, 22, ink, "semibold",
         latin=True, kern=0.18)
    text(ctx, PROGRAMS[e["theme"]], 46, H - 150, 76, ink, "heavy")
    text(ctx, f"{e['day']:%Y.%m.%d}  {e['weekday']}  {DEPART[e['theme']]} 发车", 48, H - 205,
         32, ink, "medium", a=0.85)
    if full:
        mins = round(sum(t["dur"] for t in e["tracks"]) / 60)
        new = sum(t["new"] for t in e["tracks"])
        text(ctx, f"全程 {len(e['tracks'])} 站 · {mins} 分钟 · 新站 {new}", 48, H - 260, 32, ink,
             "medium", a=0.85)
        seen, order = {}, []
        for t in e["tracks"]:
            seen[t["artist"]] = seen.get(t["artist"], 0) + 1 + t["plays"] / 50
        top = sorted(seen, key=lambda a: -seen[a])[:3]
        text(ctx, "途经  " + " ／ ".join(top), 48, H - 318, 30, ink, "semibold",
             maxw=stub - 90)
        bar_seed = "".join(t["id"] for t in e["tracks"])
    else:
        w = e["weather_zh"] or ""
        tt = f"{round(e['tmax'])}° / {round(e['tmin'])}°" if e["tmax"] is not None else ""
        text(ctx, f"预报 {w} {tt}", 48, H - 260, 32, ink, "medium", a=0.85)
        text(ctx, "途经  ——  开车前公布", 48, H - 318, 30, ink, "semibold", a=0.6)
        bar_seed = f"{e['theme']}{e['day']}"
    rb = rng("bar", bar_seed)
    x = 48
    fill(ctx, ink)
    while x < stub - 60:
        w = rb.choice((2, 2, 3, 4, 6))
        Q.CGContextFillRect(ctx, ((x, 40), (w, 92)))
        x += w + rb.choice((3, 4, 5, 7))
    # stub
    text(ctx, "座位", stub + 40, H - 130, 28, ink, "medium", a=0.7)
    seat = f"{rng('seat', e['theme'], e['day']).randint(1, 20):02d}" + "ABCD"[e["day"].day % 4]
    text(ctx, seat, stub + 40, H - 240, 96, ink, "bold", latin=True)
    text(ctx, f"{e['day'].month}.{e['day'].day}", stub + 40, H - 300, 40, ink, "semibold",
         latin=True, a=0.8)
    # stamp
    Q.CGContextSaveGState(ctx)
    Q.CGContextTranslateCTM(ctx, stub + 130, 120)
    Q.CGContextRotateCTM(ctx, math.radians(r0.uniform(12, 24)))
    stamp = hx("#C8382E") if full else (0.45, 0.45, 0.48)
    stroke(ctx, stamp, 0.85, 6)
    Q.CGContextStrokeEllipseInRect(ctx, ((-82, -82), (164, 164)))
    stroke(ctx, stamp, 0.85, 2)
    Q.CGContextStrokeEllipseInRect(ctx, ((-68, -68), (136, 136)))
    text(ctx, "已发车" if full else "待发车", 0, -14, 34, stamp, "heavy", a=0.9, anchor="center")
    Q.CGContextRestoreGState(ctx)
    Q.CGContextRestoreGState(ctx)


# ------------------------------------------------------------------ style 4: constellation


def style_stars(ctx, e, p, full, n_plan):
    r0 = rng("stars", e["theme"], e["day"])
    tint = {"commute": "#123A56", "lunch": "#1F3F6E", "evening": "#3A1E3E", "night": "#0B1030",
            "special": "#3E0E22"}[e["theme"]]
    deep = hx(tint)
    vgrad(ctx, mix(deep, (0, 0, 0), 0.45), deep)
    for _ in range(420):
        disc(ctx, r0.uniform(0, SIZE), r0.uniform(0, SIZE), r0.uniform(0.6, 2.0), (1, 1, 1),
             r0.uniform(0.08, 0.5))
    glow(ctx, r0.uniform(300, 900), r0.uniform(300, 800), 700, p["acc2"], 0.16)
    if full:
        tr = e["tracks"]
        years = [t["year"] for t in tr if t["year"]]
        y0, y1 = (min(years), max(years)) if years else (2000, 2026)
        durs = [t["dur"] for t in tr]
        pts = []
        for t in tr:
            rt = rng("st", t["id"])
            yr = t["year"] or rt.randint(y0, y1)
            x = 140 + 920 * ((yr - y0) / max(1, y1 - y0)) + rt.uniform(-34, 34)
            y = 200 + 640 * energy(t) + rt.uniform(-40, 40)
            r = 4 + 9 * (t["dur"] - min(durs)) / max(1, max(durs) - min(durs))
            pts.append((x, y, r, t))
        stroke(ctx, p["light"], 0.32, 1.6)
        Q.CGContextBeginPath(ctx)
        Q.CGContextMoveToPoint(ctx, pts[0][0], pts[0][1])
        for x, y, *_ in pts[1:]:
            Q.CGContextAddLineToPoint(ctx, x, y)
        Q.CGContextStrokePath(ctx)
        for x, y, r, t in pts:
            if t["new"]:
                glow(ctx, x, y, r * 7, p["acc"], 0.45)
                fill(ctx, p["acc"])
                Q.CGContextBeginPath(ctx)
                for k in range(8):
                    rr = r * 3.2 if k % 2 == 0 else r * 0.7
                    a = k * math.pi / 4
                    (Q.CGContextMoveToPoint if k == 0 else Q.CGContextAddLineToPoint)(
                        ctx, x + rr * math.cos(a), y + rr * math.sin(a))
                Q.CGContextClosePath(ctx)
                Q.CGContextFillPath(ctx)
            else:
                glow(ctx, x, y, r * 4, (1, 1, 1), 0.25)
                disc(ctx, x, y, r * 0.8, (1, 1, 1), 0.95)
        for x, y, r, t in sorted(pts, key=lambda q: -q[3]["plays"])[:3]:
            right = x > SIZE - 380
            text(ctx, t["artist"], x - 16 if right else x + 16, y - 34, 24, (1, 1, 1), "medium",
                 a=0.8, maxw=300, anchor="right" if right else "left")
        name = {"commute": "晨行座", "lunch": "午憩座", "evening": "暮光座", "night": "夜航座",
                "special": "节庆座"}[e["theme"]]
        text(ctx, name, M, M + 40, 64, p["ink"] if not p["dark_ink"] else (1, 1, 1), "bold")
        text(ctx, f"{len(tr)} 颗星 · {y0}–{y1}", M + 2, M - 6, 30, (1, 1, 1), "medium", a=0.7)
    else:
        text(ctx, "今晚的星还没升起", M, M, 34, (1, 1, 1), "medium", a=0.6)
    header(ctx, e, p, ink=(1, 1, 1))


STYLES = {"groove": style_groove, "skyline": style_skyline, "ticket": style_ticket,
          "stars": style_stars}


def render(e, style, full, n_plan, path):
    with objc.autorelease_pool():
        ctx = canvas()
        p = palette(e["theme"], weather_kind(e["code"], e["weather_zh"]))
        STYLES[style](ctx, e, p, full, n_plan)
        png = _png(Q.CGBitmapContextCreateImage(ctx))
    Path(path).write_bytes(png)
    return hashlib.sha256(png).hexdigest()


# ------------------------------------------------------------------ contact sheet


def load_img(path):
    src = Q.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    return Q.CGImageSourceCreateImageAtIndex(src, 0, None)


def sheet(cells, small, out, labels):
    tile, pad, lab = 380, 24, 44
    cols = len(cells[0])
    W = pad + cols * (tile + pad) + 150
    H = pad + len(cells) * (tile + pad + lab) + 230
    ctx = Q.CGBitmapContextCreate(None, W, H, 8, W * 4, CS, Q.kCGImageAlphaNoneSkipLast)
    Q.CGContextSetInterpolationQuality(ctx, Q.kCGInterpolationHigh)
    fill(ctx, hx("#F4F2EE"))
    Q.CGContextFillRect(ctx, ((0, 0), (W, H)))
    ink = (0.15, 0.15, 0.18)
    y = H - pad
    for ri, row in enumerate(cells):
        y -= lab
        for ci, (path, cap) in enumerate(row):
            text(ctx, cap, pad + ci * (tile + pad), y + 12, 20, ink, "medium")
        y -= tile
        for ci, (path, cap) in enumerate(row):
            Q.CGContextDrawImage(ctx, ((pad + ci * (tile + pad), y), (tile, tile)), load_img(path))
        text(ctx, labels[ri], pad + cols * (tile + pad), y + tile / 2, 26, ink, "semibold")
        y -= pad
    y -= 40
    text(ctx, "实际显示大小（约 150 px）：", pad, y + 6, 20, ink, "medium")
    y -= 160
    for i, path in enumerate(small):
        Q.CGContextDrawImage(ctx, ((pad + i * 170, y), (150, 150)), load_img(path))
    Path(out).write_bytes(_png(Q.CGBitmapContextCreateImage(ctx)))


def main(argv):
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    db_path = os.path.expanduser("~/Library/Application Support/apple-music-radio/radio.sqlite3")
    live = sqlite3.connect("file:" + db_path.replace(" ", "%20") + "?mode=ro", uri=True)
    copy = out / "radio-copy.sqlite3"
    db = sqlite3.connect(copy)
    live.backup(db)
    live.close()
    from applemusic_mcp.radio.store import Store
    store = Store(copy)
    eds = [load(db, int(a), store) for a in argv[1:]]
    plan = {"commute": 20, "lunch": 15, "evening": 20, "night": 25, "special": 20}
    cells, small, labels = [], [], []
    names = {"groove": "唱片纹", "skyline": "地平线", "ticket": "车票", "stars": "星图"}
    for style in STYLES:
        row = []
        for e in eds:
            for full in (False, True):
                f = out / f"{style}-{e['id']}-{'full' if full else 'preview'}.png"
                render(e, style, full, plan[e["theme"]], f)
                row.append((f, f"{PROGRAMS[e['theme']]} {e['day'].month}.{e['day'].day} · "
                               + ("当天版" if full else "前一晚预传版")))
                if full:
                    small.append(f)
        cells.append(row)
        labels.append(names[style])
    old = Path(os.path.expanduser("~/Library/Application Support/apple-music-radio/covers"))
    small += [old / f"{e['theme']}-{e['day']}-r1.png" for e in eds
              if (old / f"{e['theme']}-{e['day']}-r1.png").exists()]
    sheet(cells, small, out / "contact-sheet.png", labels)
    print(out / "contact-sheet.png")


if __name__ == "__main__":
    main(sys.argv[1:])
