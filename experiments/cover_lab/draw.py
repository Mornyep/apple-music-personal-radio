"""Drawing helpers shared by the cover prototype (``landmarks.py``).

Quartz/AppKit primitives (canvas, fills, glows, text), the edition loader that reads
a copy of the radio database, and the contact sheet. macOS only; writes PNG files
only. This is what is left of the first cover prototype once ``landmarks.py``
replaced its four styles.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import sys
from pathlib import Path

import Quartz as Q
from AppKit import (
    NSURL,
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
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from applemusic_mcp.radio.cover import _png  # noqa: E402  (same PNG contract as live covers)

SIZE = 1200
M = 92
CS = Q.CGColorSpaceCreateWithName(Q.kCGColorSpaceSRGB)
PROGRAMS = {"commute": "通勤电台", "lunch": "午休电台", "evening": "傍晚电台",
            "night": "深夜电台", "special": "特别放送"}


def hx(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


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


def smooth_path(ctx, pts):
    """Catmull-Rom through pts as cubic Béziers (path must already be started)."""
    for i in range(len(pts) - 1):
        p0 = pts[max(0, i - 1)]
        p1, p2 = pts[i], pts[i + 1]
        p3 = pts[min(len(pts) - 1, i + 2)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        Q.CGContextAddCurveToPoint(ctx, *c1, *c2, *p2)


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
