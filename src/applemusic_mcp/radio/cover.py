"""Daily cover art for the radio shows (pure renderer, macOS only).

Design system
-------------
* One palette family per show, defined as three base colours (a soft linear gradient),
  three anchored colour "blobs" (large radial glows) and one roaming accent blob:

  - ``commute``  dawn: deep teal to aqua with an apricot/coral sunrise glow, white type.
  - ``lunch``    noon: butter yellow and sky blue pastels, dark ink type.
  - ``evening``  dusk: copper to amber and pale gold with a low sun, white type.
  - ``night``    midnight: navy/indigo with a faint violet moon glow, lavender-white type.
  - ``special``  festival: wine to vermilion with a gold glow, cream type.
  - anything else falls back to a neutral slate palette.

* Layout (1200 px canvas, 92 px margin): show name top-left (with an optional subtitle
  under it), the date ``M.D`` very large bottom-left, ``weekday · weather`` under it.
  Left edges are aligned on glyph ink, not on advance boxes.
* What varies daily, seeded from sha256(theme, date, seed): a hue shift of up to +/-12 deg
  inside the family, the gradient direction, blob positions/sizes/strength and where the
  accent blob floats. Weather (WMO code, else keywords in ``weather_zh``) sets the mood in
  OKLab: clear is warmer and more saturated; overcast/fog/rain/snow/thunder are muted and
  pulled towards cool tints. The composition stays put when only the weather changes.
* Legibility is enforced, not hoped for: before the type is drawn the background under
  every text box is sampled, and an eased veil of the palette's own deep (or light)
  colour is layered in until WCAG contrast reaches 4.5:1 (3:1 for the big date).
* Output is a 1200x1200 8-bit RGB PNG without alpha (Apple Music accepts 1000-1200 px
  RGB PNG artwork; no alpha avoids odd matting). Only IHDR/sRGB/IDAT/IEND are kept, so the
  bytes depend only on the inputs - on the same macOS build with the same fonts.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import math
import os
import random
import struct
import sys
import zlib
from pathlib import Path

import objc
import Quartz as Q
from AppKit import (
    NSAttributedString,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSFontWeightBold,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSForegroundColorAttributeName,
    NSGraphicsContext,
    NSKernAttributeName,
    NSStringDrawingUsesDeviceMetrics,
)
from Foundation import NSMutableData

SIZE = 1200
MARGIN = 92
SMALL_TARGET, LARGE_TARGET = 4.5, 3.0  # WCAG contrast for small text / the big date

# base gradient (deep -> light), angle in degrees, blobs (hex, x, y, radius, alpha) with
# x/y/radius as fractions of the canvas and y measured from the bottom, accent, ink.
THEMES = {
    "commute": dict(
        base=("#093450", "#126385", "#45A8BC"),
        angle=15,
        blobs=(
            ("#FFAE6E", 1.02, 0.62, 0.70, 0.90),
            ("#FF7B7B", 0.95, 0.12, 0.50, 0.55),
            ("#7FE3C6", 0.78, 1.04, 0.48, 0.35),
        ),
        accent="#9EE6DC",
        ink="#FFFFFF",
    ),
    "lunch": dict(
        base=("#FFD27A", "#FFE6A6", "#FFF6DE"),
        angle=100,
        blobs=(
            ("#8CCBFF", 0.04, 0.96, 0.72, 0.80),
            ("#FFB45E", 0.98, 0.80, 0.56, 0.55),
            ("#A8E8BC", 0.94, 0.00, 0.62, 0.62),
        ),
        accent="#FFF3B0",
        ink="#1E2A3A",
    ),
    "evening": dict(  # kept light: muted by rain or snow it must not drift into "special"
        base=("#8A4210", "#E89424", "#FFD67A"),
        angle=62,
        blobs=(
            ("#FFF4CC", 0.98, 0.30, 0.72, 0.90),
            ("#B8581A", 0.02, 0.78, 0.58, 0.50),  # deep, where the show's name is set
            ("#4A5AA0", 0.80, 1.02, 0.44, 0.28),
        ),
        accent="#FFE6B0",
        ink="#FFFFFF",
    ),
    "night": dict(
        base=("#050818", "#0D1438", "#1A1E58"),
        angle=82,
        blobs=(
            ("#3A2A88", 0.92, 0.86, 0.76, 0.80),
            ("#0F3D66", 0.00, 0.40, 0.62, 0.70),
            ("#6A5CC8", 0.78, 0.74, 0.34, 0.32),
        ),
        accent="#22508A",
        ink="#EEEAFF",
    ),
    "special": dict(
        base=("#3A0C34", "#74195C", "#A6307A"),
        angle=48,
        blobs=(
            ("#F0B24E", 0.96, 0.92, 0.72, 0.90),
            ("#D2518C", -0.02, 0.56, 0.56, 0.50),
            ("#52155A", 0.86, 0.06, 0.56, 0.55),
        ),
        accent="#F6D59A",
        ink="#FFF3DE",
    ),
    "default": dict(
        base=("#22272F", "#38404D", "#5A6577"),
        angle=70,
        blobs=(
            ("#6C8CA8", 0.90, 0.86, 0.70, 0.55),
            ("#887EA0", 0.04, 0.44, 0.58, 0.45),
            ("#7FA7A2", 0.74, 0.14, 0.46, 0.30),
        ),
        accent="#9AB0C4",
        ink="#FFFFFF",
    ),
}

# Palettes for playlists made on the spot. A scene picks one by its feeling; all of
# them carry light ink, so the drawn motifs (snow, a tree) read on every one.
SCENES = {
    "cool": dict(
        base=("#0B2140", "#1F4E7E", "#6FA3CF"),
        angle=75,
        blobs=(
            ("#CFE6FA", 0.95, 0.95, 0.70, 0.55),
            ("#8E8ADB", 0.02, 0.55, 0.60, 0.45),
            ("#3FB6C8", 0.85, 0.08, 0.55, 0.40),
        ),
        accent="#DCEEFF",
        ink="#FFFFFF",
    ),
    "warm": dict(
        base=("#4A1F14", "#A84B2A", "#EBA05C"),
        angle=60,
        blobs=(
            ("#FFD08A", 0.96, 0.90, 0.70, 0.75),
            ("#D9534F", 0.00, 0.50, 0.58, 0.45),
            ("#6B2A3A", 0.85, 0.05, 0.55, 0.50),
        ),
        accent="#FFE2B0",
        ink="#FFF6EA",
    ),
    "night": dict(
        base=("#070817", "#151A40", "#2C2A6B"),
        angle=80,
        blobs=(
            ("#B0508F", 0.98, 0.90, 0.60, 0.45),
            ("#1E4E8C", 0.00, 0.45, 0.62, 0.65),
            ("#5B55C8", 0.75, 0.10, 0.45, 0.40),
        ),
        accent="#C9C2FF",
        ink="#F1ECFF",
    ),
    "fresh": dict(
        base=("#0E4A45", "#2E8F7A", "#A9DDB8"),
        angle=70,
        blobs=(
            ("#F4F0B0", 0.96, 0.92, 0.66, 0.65),
            ("#5AC3D8", 0.02, 0.60, 0.58, 0.50),
            ("#1F6E5A", 0.85, 0.05, 0.55, 0.45),
        ),
        accent="#E9F7C8",
        ink="#FFFFFF",
    ),
    "vivid": dict(
        base=("#2C0B4F", "#B0206A", "#FF7648"),
        angle=50,
        blobs=(
            ("#FFD35C", 0.97, 0.93, 0.62, 0.80),
            ("#4B4BE8", -0.02, 0.50, 0.60, 0.55),
            ("#FF4E86", 0.85, 0.05, 0.50, 0.45),
        ),
        accent="#FFE9A8",
        ink="#FFFFFF",
    ),
    "calm": dict(
        base=("#222B36", "#4A5B6C", "#9FB0BC"),
        angle=70,
        blobs=(
            ("#D8C6A6", 0.95, 0.92, 0.66, 0.50),
            ("#7C96B4", 0.02, 0.50, 0.58, 0.45),
            ("#86AA9C", 0.80, 0.08, 0.50, 0.35),
        ),
        accent="#E6DCC8",
        ink="#FFFFFF",
    ),
    "festive": dict(
        base=("#082A22", "#11503B", "#237A56"),
        angle=65,
        blobs=(
            ("#8E1F2A", 1.00, 0.04, 0.50, 0.60),
            ("#E9C46A", 0.80, 0.98, 0.42, 0.26),
            ("#0C3A52", 0.00, 0.55, 0.60, 0.50),
        ),
        accent="#4FA87C",
        motif_accent="#F6D27A",
        ornament="#E8574F",
        ink="#FFF8EA",
    ),
}

# weather class -> (chroma scale, lightness shift, OKLab tint (a, b), tint strength)
MOODS = {
    None: (1.0, 0.0, (0.0, 0.0), 0.0),
    "clear": (1.12, 0.015, (0.03, 0.07), 0.10),
    "partly": (0.95, 0.0, (0.0, 0.0), 0.0),
    "overcast": (0.76, -0.012, (-0.005, -0.02), 0.12),
    "fog": (0.60, 0.035, (0.0, -0.005), 0.18),
    "drizzle": (0.80, -0.02, (-0.02, -0.05), 0.15),
    "rain": (0.70, -0.035, (-0.025, -0.06), 0.22),
    "snow": (0.58, 0.05, (-0.02, -0.04), 0.20),
    "thunder": (0.72, -0.06, (0.02, -0.07), 0.22),
}
_KEYWORDS = (("thunder", "雷"), ("snow", "雪"), ("rain", "雨"), ("fog", "雾霾"))
_KEYWORDS += (("overcast", "阴"), ("partly", "云"), ("clear", "晴"))

_CJK_FONTS = {
    "semibold": ("PingFangSC-Semibold", "HiraginoSans-W6", "STHeitiSC-Medium"),
    "medium": ("PingFangSC-Medium", "HiraginoSans-W5", "STHeitiSC-Medium"),
}
_SYSTEM_WEIGHTS = {"semibold": NSFontWeightSemibold, "medium": NSFontWeightMedium}
_TRIM = " \u2009\u3000·、，,：:"  # stripped before an ellipsis is appended
# role -> (font weight, size, floor size, kern in em)
ROLES = {
    "program": ("semibold", 68, 52, 0.06),
    "subtitle": ("medium", 44, 34, 0.03),
    "weekday": ("medium", 50, 38, 0.04),
    "label": ("semibold", 54, 44, 0.10),
}


# ----------------------------------------------------------------------------- colour


def _to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _to_srgb(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


_LUMA = [_to_linear(i / 255) for i in range(256)]


def _oklab(hex_colour: str) -> tuple[float, float, float]:
    r, g, b = (_to_linear(int(hex_colour[i : i + 2], 16) / 255) for i in (1, 3, 5))
    lo = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    mi = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    sh = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * lo + 0.7936177850 * mi - 0.0040720468 * sh,
        1.9779984951 * lo - 2.4285922050 * mi + 0.4505937099 * sh,
        0.0259040371 * lo + 0.7827717662 * mi - 0.8086757660 * sh,
    )


def _rgb(lab: tuple[float, float, float]) -> tuple[float, float, float]:
    """OKLab -> sRGB in 0..1, reducing chroma until the colour is inside the gamut."""
    lightness, a, b = lab
    for _ in range(40):
        lo = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
        mi = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
        sh = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
        rgb = (
            4.0767416621 * lo - 3.3077115913 * mi + 0.2309699292 * sh,
            -1.2684380046 * lo + 2.6097574011 * mi - 0.3413193965 * sh,
            -0.0041960863 * lo - 0.7034186147 * mi + 1.7076147010 * sh,
        )
        if all(-1e-4 <= c <= 1.0001 for c in rgb):
            break
        a, b = a * 0.94, b * 0.94
    return tuple(_to_srgb(min(1.0, max(0.0, c))) for c in rgb)


def _mix(p, q, t):
    return tuple(x + (y - x) * t for x, y in zip(p, q))


def _smooth(t: float) -> float:
    return t * t * (3 - 2 * t)


def weather_class(code: int | None, text: str | None = None) -> str | None:
    """WMO weather code (Open-Meteo) -> mood class; falls back to Chinese keywords."""
    if code is not None:
        for kind, codes in (
            ("clear", {0}),
            ("partly", {1, 2}),
            ("overcast", {3}),
            ("fog", {45, 48}),
            ("drizzle", set(range(51, 58))),
            ("rain", set(range(61, 68)) | {80, 81, 82}),
            ("snow", set(range(71, 78)) | {85, 86}),
            ("thunder", set(range(95, 100))),
        ):
            if code in codes:
                return kind
    for kind, chars in _KEYWORDS:
        if text and any(ch in text for ch in chars):
            return kind
    return None


# ----------------------------------------------------------------------------- type


def _font(role: str, size: float):
    weight = ROLES[role][0]
    for name in _CJK_FONTS[weight]:
        font = NSFont.fontWithName_size_(name, size)
        if font is not None:
            return font
    return NSFont.systemFontOfSize_weight_(size, _SYSTEM_WEIGHTS[weight])


def _date_font(size: float):
    return NSFont.systemFontOfSize_weight_(size, NSFontWeightBold)  # SF Pro, by API not by name


def _attr(text: str, font, ink, kern_em: float):
    attrs = {
        NSFontAttributeName: font,
        NSForegroundColorAttributeName: NSColor.colorWithSRGBRed_green_blue_alpha_(*ink, 1.0),
        NSKernAttributeName: kern_em * font.pointSize(),
    }
    return NSAttributedString.alloc().initWithString_attributes_(text, attrs)


def _ink_box(attr) -> tuple[float, float, float, float]:
    """Glyph ink bounds relative to the baseline origin: (x, y, w, h)."""
    r = attr.boundingRectWithSize_options_((1e5, 1e5), NSStringDrawingUsesDeviceMetrics)
    return r.origin.x, r.origin.y, r.size.width, r.size.height


def _width(attr) -> float:
    x, _, w, _ = _ink_box(attr)
    return max(attr.size().width, x + w)


def fit_line(text: str, role: str, max_width: float, ink=(1.0, 1.0, 1.0)):
    """Shrink *text* down to the role's floor size, then cut it and append "…".

    Returns ``(text_used, font_size, attributed_string)``; never wider than *max_width*.
    """
    _, size, floor, kern = ROLES[role]
    for s in range(size, floor - 1, -2):
        attr = _attr(text, _font(role, s), ink, kern)
        if _width(attr) <= max_width:
            return text, s, attr
    font = _font(role, floor)
    lo, hi = 0, len(text)  # largest prefix that still fits with an ellipsis
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _width(_attr(text[:mid].rstrip(_TRIM) + "…", font, ink, kern)) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    cut = text[:lo].rstrip(_TRIM) + "…"
    return cut, floor, _attr(cut, font, ink, kern)


# ----------------------------------------------------------------------------- drawing


def _gradient(cs, stops):
    comps, locs = [], []
    for loc, rgb, alpha in stops:
        comps += [*rgb, alpha]
        locs.append(loc)
    return Q.CGGradientCreateWithColorComponents(cs, comps, locs, len(locs))


def _contrast(y1: float, y2: float) -> float:
    hi, lo = max(y1, y2), min(y1, y2)
    return (hi + 0.05) / (lo + 0.05)


def _pixels(ctx) -> bytes:
    """Copy of the RGBX bitmap, first row = top of the image.

    Read through CGBitmapContextGetData: CGDataProviderCopyData's result is never freed
    under PyObjC (about 5.8 MB leaked per call), which a long-running caller would feel.
    """
    return bytes(Q.CGBitmapContextGetData(ctx).as_buffer(SIZE * SIZE * 4))


def _worst_contrast(raw: bytes, rect, ink_luma: float) -> float:
    """Contrast of the ink against the 95th-percentile worst background pixel in *rect*."""
    x0, y0, w, h = (int(v) for v in rect)
    lumas = []
    for y in range(max(0, y0), min(SIZE, y0 + h), 6):
        row = (SIZE - 1 - y) * SIZE * 4
        for x in range(max(0, x0), min(SIZE, x0 + w), 6):
            i = row + 4 * x
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            lumas.append(0.2126 * _LUMA[r] + 0.7152 * _LUMA[g] + 0.0722 * _LUMA[b])
    lumas.sort(key=lambda v: -_contrast(v, ink_luma))
    return _contrast(lumas[int(len(lumas) * 0.95)], ink_luma) if lumas else 21.0


def _scrim(ctx, cs, rgb, top: bool, reach: float, alpha: float):
    """Full-width veil from the top/bottom edge, eased to nothing over *reach* px (no band)."""
    stops = [(i / 16, rgb, alpha * (1 - _smooth(i / 16))) for i in range(17)]
    edge, end = (SIZE, SIZE - reach) if top else (0, reach)
    Q.CGContextDrawLinearGradient(
        ctx, _gradient(cs, stops), (0, edge), (0, end), Q.kCGGradientDrawsBeforeStartLocation
    )


def _background(spec, digest, mood):
    """Paint the gradient and colour fields of *spec*; returns (ctx, cs, base, ink,
    ink_luma, light_ink). The same code for daily and scene covers."""
    rng = random.Random(int.from_bytes(digest[:8], "big"))
    hue = math.radians(rng.uniform(-12, 12))

    def shade(hex_colour):
        light, a, b = _oklab(hex_colour)
        a, b = a * math.cos(hue) - b * math.sin(hue), a * math.sin(hue) + b * math.cos(hue)
        chroma, dl, tint, k = mood
        a, b = a * chroma + (tint[0] - a * chroma) * k, b * chroma + (tint[1] - b * chroma) * k
        return (min(0.97, max(0.05, light + dl + rng.uniform(-0.012, 0.012))), a, b)

    base = [shade(c) for c in spec["base"]]
    ink = _rgb(_oklab(spec["ink"]))
    ink_luma = 0.2126 * _to_linear(ink[0]) + 0.7152 * _to_linear(ink[1])
    ink_luma += 0.0722 * _to_linear(ink[2])
    light_ink = ink_luma > 0.5

    cs = Q.CGColorSpaceCreateWithName(Q.kCGColorSpaceSRGB)
    ctx = Q.CGBitmapContextCreate(None, SIZE, SIZE, 8, SIZE * 4, cs, Q.kCGImageAlphaNoneSkipLast)
    for setter in (Q.CGContextSetAllowsFontSmoothing, Q.CGContextSetShouldSmoothFonts):
        setter(ctx, False)  # no LCD smoothing: same pixels in launchd, Terminal and pytest
    for setter in (
        Q.CGContextSetAllowsAntialiasing,
        Q.CGContextSetShouldAntialias,
        Q.CGContextSetAllowsFontSubpixelPositioning,
        Q.CGContextSetShouldSubpixelPositionFonts,
    ):
        setter(ctx, True)
    Q.CGContextSetAllowsFontSubpixelQuantization(ctx, False)

    # 1. base gradient, interpolated in OKLab so mid-tones stay clean (no grey dip)
    angle = math.radians(spec["angle"] + rng.uniform(-28, 28))
    ux, uy = math.cos(angle), math.sin(angle)
    reach = (abs(ux) + abs(uy)) * SIZE / 2
    stops = []
    for i in range(17):
        t = i / 16
        lab = _mix(base[0], base[1], t * 2) if t <= 0.5 else _mix(base[1], base[2], t * 2 - 1)
        stops.append((t, _rgb(lab), 1.0))
    c = SIZE / 2
    Q.CGContextDrawLinearGradient(
        ctx,
        _gradient(cs, stops),
        (c - ux * reach, c - uy * reach),
        (c + ux * reach, c + uy * reach),
        Q.kCGGradientDrawsBeforeStartLocation | Q.kCGGradientDrawsAfterEndLocation,
    )

    # 2. soft colour fields: anchored blobs plus one roaming accent
    blobs = [
        (h, x + rng.uniform(-0.1, 0.1), y + rng.uniform(-0.1, 0.1), r * rng.uniform(0.85, 1.15), a)
        for h, x, y, r, a in spec["blobs"]
    ]
    accent = (rng.uniform(0.35, 0.95), rng.uniform(0.42, 0.68), rng.uniform(0.42, 0.62))
    blobs.append((spec["accent"], *accent, 0.42))
    tail = math.exp(-3.5)
    for hex_colour, x, y, radius, alpha in blobs:
        rgb = _rgb(shade(hex_colour))
        alpha *= rng.uniform(0.8, 1.1)
        # Gaussian falloff (no plateau) so fields read as light, not as out-of-focus discs
        falloff = [(math.exp(-3.5 * (i / 16) ** 2) - tail) / (1 - tail) for i in range(17)]
        stops = [(i / 16, rgb, alpha * f) for i, f in enumerate(falloff)]
        centre = (x * SIZE, y * SIZE)
        Q.CGContextDrawRadialGradient(
            ctx, _gradient(cs, stops), centre, 0, centre, radius * SIZE, 0
        )

    return ctx, cs, base, ink, ink_luma, light_ink


def _draw(theme, program, day, weekday_zh, weather_zh, weather_code, subtitle, seed, motif=None):
    """Paint background, contrast guard and type; returns (CG context, lines, contrast)."""
    key = str(theme).strip().lower()
    key = key if key in THEMES else "default"
    spec = THEMES[key]
    digest = hashlib.sha256(f"{key}|{day.isoformat()}|{seed}".encode()).digest()
    mood = MOODS[weather_class(weather_code, weather_zh)]
    ctx, cs, base, ink, ink_luma, light_ink = _background(spec, digest, mood)

    # 3. layout: every line positioned by glyph ink, left edges optically aligned
    width = SIZE - 2 * MARGIN
    lines = []  # (role, attributed string, x, baseline, ink rect, target, top zone?)

    def place(role, attr, baseline, ref_attr, target, top):
        bx, by, bw, bh = _ink_box(attr)
        lines.append(
            (role, attr, MARGIN - bx, baseline, (MARGIN, baseline + by, bw, bh), target, top)
        )
        _, ry, _, rh = _ink_box(ref_attr)
        return baseline + ry, baseline + ry + rh  # reference ink bottom / top

    _, size, attr = fit_line(program, "program", width, ink)
    ref = _attr("国", _font("program", size), ink, 0)
    _, ry, _, rh = _ink_box(ref)
    bottom, _ = place("program", attr, SIZE - MARGIN - (ry + rh), ref, SMALL_TARGET, True)
    if subtitle:
        _, size, attr = fit_line(subtitle, "subtitle", width, ink)
        ref = _attr("国", _font("subtitle", size), ink, 0)
        _, ry, _, rh = _ink_box(ref)
        place("subtitle", attr, bottom - 26 - (ry + rh), ref, SMALL_TARGET, True)

    week = weekday_zh + (f"\u2009·\u2009{weather_zh}" if weather_zh else "")  # thin spaces
    _, size, attr = fit_line(week, "weekday", width, ink)
    ref = _attr("国", _font("weekday", size), ink, 0)
    _, top = place("weekday", attr, MARGIN - _ink_box(ref)[1], ref, SMALL_TARGET, False)

    probe = _attr("00.00", _date_font(300), ink, -0.025)
    date_size = min(330.0, 300 * width / _width(probe))
    date_attr = _attr(f"{day.month}.{day.day}", _date_font(date_size), ink, -0.025)
    zero = _attr("0", _date_font(date_size), ink, 0)
    _, date_top = place("date", date_attr, top + 50 - _ink_box(zero)[1], zero, LARGE_TARGET, False)

    _motif(ctx, cs, spec, digest, motif, ink, light_ink, lines)
    top_zone = SIZE - min(rect[1] for *_, rect, _, is_top in lines if is_top)
    reach = {True: top_zone + 420, False: date_top + 420}
    contrast = _finish(ctx, cs, base, light_ink, ink_luma, lines, reach)
    return ctx, lines, contrast


def _finish(ctx, cs, base, light_ink, ink_luma, lines, reach):
    """Contrast guard, then the type. Returns the measured contrast per role."""
    # 4. contrast guard: deepen (or lighten) the palette's own colour behind failing zones
    if light_ink:
        deep = min(base, key=lambda lab: lab[0])
        scrim_rgb = _rgb((deep[0] * 0.8, deep[1], deep[2]))
    else:
        pale = max(base, key=lambda lab: lab[0])
        scrim_rgb = _rgb((min(0.98, pale[0] + 0.05), pale[1], pale[2]))
    for attempt in range(7):  # bounded: at most six veils per zone
        raw = _pixels(ctx)
        contrast = {role: _worst_contrast(raw, rect, ink_luma) for role, *_, rect, _, _ in lines}
        failing = {is_top for role, *_, target, is_top in lines if contrast[role] < target}
        if not failing or attempt == 6:
            break
        for is_top in sorted(failing):
            _scrim(ctx, cs, scrim_rgb, is_top, reach[is_top], 0.2)

    # 5. type
    nsctx = NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False)
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(nsctx)
        for _, attr, x, baseline, *_ in lines:
            attr.drawWithRect_options_(((x, baseline), (SIZE * 4, SIZE)), 0)
        nsctx.flushGraphics()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    return contrast


# ----------------------------------------------------------------------------- scene covers

TITLE_SIZES = range(200, 92, -4)
TITLE_LEADING = 1.16
TITLE_BLOCK_MAX = 500
_NO_LINE_START = "、，。！？：；・）」』】〉》〜～ー…,.!?:;)]}"
_NO_LINE_END = "（「『【〈《([{"


def _title_units(text: str) -> list:
    """Pieces a title may be broken between: one CJK character, or a whole Latin
    word; punctuation stays with the piece it belongs to."""
    units, i = [], 0
    while i < len(text):
        j = i + 1
        if text[i].isascii() and not text[i].isspace():
            while j < len(text) and text[j].isascii() and not text[j].isspace():
                j += 1
        while j < len(text) and (text[j] in _NO_LINE_START or text[j].isspace()):
            j += 1
        if units and units[-1].rstrip()[-1:] in _NO_LINE_END:
            units[-1] += text[i:j]
        else:
            units.append(text[i:j])
        i = j
    return units


_BREAK_MARKS = "·・•｜|—–"


def _at_break(rows: list) -> list:
    """A separator that lands next to a line break has done its job there: the
    break says the same thing, so "厨房电台 · 今晚开火" on two lines loses its dot."""
    out = []
    for k, row in enumerate(rows):
        row = row.strip()
        if k > 0:
            row = row.lstrip(_BREAK_MARKS).lstrip()
        if k < len(rows) - 1:
            row = row.rstrip(_BREAK_MARKS).rstrip()
        out.append(row)
    return out


def fit_title(text: str, max_width: float, ink=(1.0, 1.0, 1.0), max_lines: int = 3):
    """Set a title as large as it goes in up to three balanced lines.

    Returns ``(font_size, lines)``. A title too long even at the smallest size is
    cut at the end and given an ellipsis.
    """
    text = " ".join(str(text).split())
    units = _title_units(text) or [" "]

    def width(line: str, size: int) -> float:
        return _width(_attr(line.strip(), _font("program", size), ink, 0.01))

    def best(parts: list, size: int):
        count, found = len(parts), None
        for lines in range(1, min(max_lines, count) + 1):
            if lines * size * TITLE_LEADING > TITLE_BLOCK_MAX + size * (TITLE_LEADING - 1):
                break
            cuts = [()] if lines == 1 else (
                [(a,) for a in range(1, count)] if lines == 2
                else [(a, b) for a in range(1, count - 1) for b in range(a + 1, count)]
            )  # fmt: skip
            for cut in cuts:
                edges = (0, *cut, count)
                raw = ["".join(parts[edges[k] : edges[k + 1]]) for k in range(lines)]
                rows = _at_break(raw)
                if not all(rows):
                    continue
                widths = [width(row, size) for row in rows]
                if max(widths) > max_width:
                    continue
                ragged = (max(widths) - min(widths)) / max_width
                after_mark = sum(row.rstrip()[-1:] in _NO_LINE_START + " " for row in raw[:-1])
                orphan = 0.6 if lines > 1 and len(rows[-1]) == 1 else 0.0
                score = ragged + 0.25 * (lines - 1) - 0.3 * after_mark + orphan
                if found is None or score < found[0]:
                    found = (score, rows)
            if found:
                return found[1]  # fewer lines win at the same size
        return None

    for size in TITLE_SIZES:
        rows = best(units, size)
        if rows:
            return size, rows
    size = TITLE_SIZES[-1]
    for keep in range(len(units) - 1, 0, -1):
        rows = best([*units[: keep - 1], units[keep - 1].rstrip(_TRIM) + "…"], size)
        if rows:
            return size, rows
    return size, ["…"]


def _motif(ctx, cs, spec, digest, motif, ink, light_ink, lines) -> None:
    """Paint a drawn motif behind the type, in the palette's own colours."""
    if not motif:
        return
    from . import motifs

    rng = random.Random(int.from_bytes(digest[8:16], "big"))
    gold = "#F6D27A" if light_ink else "#B7791F"
    accent = _rgb(_oklab(spec.get("motif_accent") or gold))
    ornament = _rgb(_oklab(spec["ornament"])) if spec.get("ornament") else None
    avoid = [(r[0] - 20, r[1] - 16, r[2] + 40, r[3] + 32) for *_, r, _, _ in lines]
    motifs.draw(ctx, cs, motif, SIZE, rng, light=ink, accent=accent, ornament=ornament, avoid=avoid)


def _draw_scene(mood, title, footer, label, motif, seed):
    """A cover for a playlist made on the spot: its name set large at the lower
    left, a small label above, an optional drawn motif behind."""
    key = mood if mood in SCENES else "calm"
    spec = SCENES[key]
    digest = hashlib.sha256(f"scene|{key}|{title}|{seed}".encode()).digest()
    ctx, cs, base, ink, ink_luma, light_ink = _background(spec, digest, MOODS[None])
    width = SIZE - 2 * MARGIN
    lines = []

    def place(role, attr, baseline, target, top):
        bx, by, bw, bh = _ink_box(attr)
        lines.append(
            (role, attr, MARGIN - bx, baseline, (MARGIN, baseline + by, bw, bh), target, top)
        )

    _, size, attr = fit_line(label, "label", width, ink)
    ref = _attr("国", _font("label", size), ink, 0)
    _, ry, _, rh = _ink_box(ref)
    place("label", attr, SIZE - MARGIN - (ry + rh), SMALL_TARGET, True)

    block_bottom = float(MARGIN)
    if footer:
        _, size, attr = fit_line(footer, "weekday", width, ink)
        ref = _attr("国", _font("weekday", size), ink, 0)
        _, ry, _, rh = _ink_box(ref)
        place("footer", attr, MARGIN - ry, SMALL_TARGET, False)
        block_bottom = MARGIN + rh + 44

    title_size, rows = fit_title(title, width, ink)
    if motif == "tree":
        from . import motifs

        # The tree stands upper right. A short name may brush its foot (the look the
        # owner chose); a name whose upper lines would run into it is set narrower.
        _, foot, _, box = motifs.tree_box(SIZE)
        limit = box[0] + 100 - MARGIN
        leading = title_size * TITLE_LEADING
        reaches_tree = block_bottom + len(rows) * leading > foot - 40
        widest = max(_width(_attr(r, _font("program", title_size), ink, 0.01)) for r in rows)
        if reaches_tree and widest > limit:
            title_size, rows = fit_title(title, limit, ink)
    ref = _attr("国", _font("program", title_size), ink, 0)
    _, ry, _, rh = _ink_box(ref)
    leading = title_size * TITLE_LEADING
    block_top = block_bottom
    for index, row in enumerate(reversed(rows)):  # last line sits lowest
        baseline = block_bottom - ry + index * leading
        attr = _attr(row, _font("program", title_size), ink, 0.01)
        place(f"title{len(rows) - index}", attr, baseline, LARGE_TARGET, False)
        block_top = max(block_top, baseline + ry + rh)

    _motif(ctx, cs, spec, digest, motif, ink, light_ink, lines)
    top_zone = SIZE - min(rect[1] for *_, rect, _, is_top in lines if is_top)
    reach = {True: top_zone + 420, False: min(SIZE, block_top + 380)}
    contrast = _finish(ctx, cs, base, light_ink, ink_luma, lines, reach)
    return ctx, lines, contrast


def render_scene_cover(
    path,
    *,
    title: str,
    mood: str = "calm",
    motif: str | None = None,
    footer: str | None = None,
    label: str = "场景歌单",
    seed: str = "",
) -> dict:
    """Render the cover of a scene playlist to *path* (PNG) and describe the file."""
    with objc.autorelease_pool():
        ctx, _, _ = _draw_scene(mood, title, footer, label, motif, seed)
        png = _png(Q.CGBitmapContextCreateImage(ctx))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_bytes(png)
    os.replace(tmp, target)
    return {
        "path": str(target),
        "width": SIZE,
        "height": SIZE,
        "bytes": len(png),
        "sha256": hashlib.sha256(png).hexdigest(),
    }


# ----------------------------------------------------------------------------- PNG


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _png(image) -> bytes:
    """ImageIO filters the rows; keep IHDR/sRGB/IDAT/IEND only and deflate harder."""
    data = NSMutableData.data()
    dest = Q.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    Q.CGImageDestinationAddImage(dest, image, None)
    if not Q.CGImageDestinationFinalize(dest):
        raise RuntimeError("ImageIO could not encode the cover as PNG")
    # bytes(memoryview(...)): plain bytes(NSData) leaks one copy per call under PyObjC
    png, pos, ihdr, idat = bytes(memoryview(data)), 8, b"", []
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos : pos + 8])
        body = png[pos + 8 : pos + 8 + length]
        ihdr = body if kind == b"IHDR" else ihdr
        if kind == b"IDAT":
            idat.append(body)
        pos += 12 + length
    if ihdr[8:10] != b"\x08\x02":  # bit depth 8, colour type 2 (RGB, no alpha)
        raise RuntimeError(f"unexpected PNG pixel format {ihdr[8:10]!r}")
    # Dithered gradients leave tiny filter residuals: run-length deflate packs them best/fastest
    deflate = zlib.compressobj(9, zlib.DEFLATED, 15, 9, zlib.Z_RLE)
    packed = deflate.compress(zlib.decompress(b"".join(idat))) + deflate.flush()
    return b"".join(
        (b"\x89PNG\r\n\x1a\n", _chunk(b"IHDR", ihdr), _chunk(b"sRGB", b"\x00"))
        + (_chunk(b"IDAT", packed), _chunk(b"IEND", b""))
    )


def render_cover(
    path,
    *,
    theme: str,
    program: str,
    day: dt.date,
    weekday_zh: str,
    weather_zh: str | None = None,
    weather_code: int | None = None,
    subtitle: str | None = None,
    seed: str = "",
    motif: str | None = None,
) -> dict:
    """Render one daily cover to *path* (PNG) and describe the file written. *motif*
    adds a drawn element (snow on a snowy day, a tree at Christmas)."""
    if motif == "auto":
        motif = "snow" if weather_class(weather_code, weather_zh) == "snow" else None
    with objc.autorelease_pool():
        ctx, _, _ = _draw(
            theme, program, day, weekday_zh, weather_zh, weather_code, subtitle, seed, motif
        )
        png = _png(Q.CGBitmapContextCreateImage(ctx))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_bytes(png)
    os.replace(tmp, target)
    return {
        "path": str(target),
        "width": SIZE,
        "height": SIZE,
        "bytes": len(png),
        "sha256": hashlib.sha256(png).hexdigest(),
    }


# ----------------------------------------------------------------------------- demo

_WEEKDAYS = "周一 周二 周三 周四 周五 周六 周日".split()
_WEATHER_WORDS = dict(
    zip((0, 2, 3, 45, 53, 63, 73, 95), "晴 多云 阴 雾 毛毛雨 雨 雪 雷阵雨".split())
)
_PROGRAMS = {
    "commute": "通勤电台",
    "lunch": "午休电台",
    "evening": "傍晚电台",
    "night": "深夜电台",
    "special": "特别放送",
}


def _case(stem, theme, day, code=None, subtitle=None, program=None, weather=None):
    day = dt.date.fromisoformat(day)
    return stem, dict(
        theme=theme,
        program=program or _PROGRAMS.get(theme, theme),
        day=day,
        weekday_zh=_WEEKDAYS[day.weekday()],
        weather_zh=weather or _WEATHER_WORDS.get(code),
        weather_code=code,
        subtitle=subtitle,
    )


def _demo_cases():
    """(file stem, render kwargs) covering every show, weather mood and layout edge case."""
    shows = {  # three days per show: (date, WMO code, subtitle)
        "commute": (("2026-11-10", 0, None), ("2026-11-11", 2, None), ("2026-11-12", 63, None)),
        "lunch": (("2026-11-10", 0, None), ("2026-11-11", 3, None), ("2026-11-12", 73, None)),
        "evening": (("2026-11-10", 0, None), ("2026-11-11", 3, None), ("2026-11-12", 63, None)),
        "night": (("2026-11-10", 0, None), ("2026-11-11", 63, None), ("2026-11-12", 45, None)),
        "special": (
            ("2026-11-07", 0, "立冬"),
            ("2026-11-03", 0, "文化の日"),
            ("2027-02-06", 0, "春节 · 新年第一首"),
        ),
    }
    for theme, days in shows.items():
        for day, code, sub in days:
            yield _case(
                f"{theme}-{day[5:7]}{day[8:]}-{_WEATHER_WORDS[code]}", theme, day, code, sub
            )
        for code in _WEATHER_WORDS:  # same day, every weather mood
            yield _case(f"weather-{theme}-{code:02d}", theme, "2026-11-10", code)
    long_sub = "献给所有在凌晨两点还醒着的人：一份很长很长的、不该放在封面上的副标题"
    yield _case("edge-long-subtitle", "special", "2026-12-24", subtitle=long_sub)
    yield _case(
        "edge-long-program", "night", "2026-11-10", program="深夜电台 · 给睡不着的你和窗外的雨"
    )
    yield _case("edge-0101-no-weather", "commute", "2027-01-01")
    yield _case("edge-1231-thunder", "lunch", "2026-12-31", 95)
    yield _case("edge-unknown-theme", "jazz", "2026-11-10", 2, program="爵士之夜")
    yield _case("edge-weather-text-only", "night", "2026-11-10", weather="小雪转阴")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m applemusic_mcp.radio.cover")
    parser.add_argument("--demo", metavar="DIR", required=True, help="write a review set here")
    args = parser.parse_args(argv)
    for stem, kwargs in _demo_cases():
        info = render_cover(Path(args.demo) / f"{stem}.png", **kwargs)
        print(f"{stem:32} {info['bytes']:>9,} B  {info['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
