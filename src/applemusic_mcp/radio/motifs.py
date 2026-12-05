"""Drawn motifs for covers: snow for winter, a tree for Christmas.

They are meant to look like what they are — figures plotted by a program:
points on a parametric curve, lines from a recursion, marks on a jittered grid.
No clip-art. Each is painted straight into the cover's bitmap in the cover's own
light colour and accent, so it belongs to whatever palette it lands on, and each
is drawn from a seeded random source: the same playlist gets the same picture
every time, a different playlist a different one.

A motif never decides legibility. It is told which rectangles hold text and
keeps its denser parts out of them; the cover's contrast guard runs afterwards.

Coordinates are Quartz's: origin at the bottom left, y upwards.
"""

from __future__ import annotations

import math

import Quartz as Q

NAMES = ("snow", "tree")


def _inside(x: float, y: float, rects, pad: float) -> bool:
    return any(
        rx - pad <= x <= rx + rw + pad and ry - pad <= y <= ry + rh + pad
        for rx, ry, rw, rh in rects
    )


# --- primitives -----------------------------------------------------------------------------


def _dot(ctx, rgb, x, y, radius, alpha):
    Q.CGContextSetRGBFillColor(ctx, *rgb, alpha)
    Q.CGContextFillEllipseInRect(ctx, ((x - radius, y - radius), (2 * radius, 2 * radius)))


def _ring(ctx, rgb, x, y, radius, width, alpha):
    Q.CGContextSetRGBStrokeColor(ctx, *rgb, alpha)
    Q.CGContextSetLineWidth(ctx, width)
    Q.CGContextStrokeEllipseInRect(ctx, ((x - radius, y - radius), (2 * radius, 2 * radius)))


def _stroke(ctx, rgb, points, width, alpha, closed=False):
    Q.CGContextSetRGBStrokeColor(ctx, *rgb, alpha)
    Q.CGContextSetLineWidth(ctx, width)
    Q.CGContextSetLineCap(ctx, Q.kCGLineCapRound)
    Q.CGContextSetLineJoin(ctx, Q.kCGLineJoinRound)
    Q.CGContextMoveToPoint(ctx, *points[0])
    for point in points[1:]:
        Q.CGContextAddLineToPoint(ctx, *point)
    if closed:
        Q.CGContextClosePath(ctx)
    Q.CGContextStrokePath(ctx)


def _gradient(cs, rgb, alphas):
    comps, locs = [], []
    for i, alpha in enumerate(alphas):
        comps += [*rgb, alpha]
        locs.append(i / (len(alphas) - 1))
    return Q.CGGradientCreateWithColorComponents(cs, comps, locs, len(locs))


def _glow(ctx, cs, rgb, x, y, radius, alpha):
    Q.CGContextDrawRadialGradient(
        ctx, _gradient(cs, rgb, (alpha, alpha * 0.35, 0.0)), (x, y), 0, (x, y), radius, 0
    )


def _spark(ctx, cs, rgb, x, y, radius):
    """A plotted star: the {5/2} pentagram as one closed line, with fine rays."""
    _glow(ctx, cs, rgb, x, y, radius * 2.6, 0.45)
    tips = [
        (
            x + math.cos(math.pi / 2 + i * 4 * math.pi / 5) * radius,
            y + math.sin(math.pi / 2 + i * 4 * math.pi / 5) * radius,
        )
        for i in range(5)
    ]
    _stroke(ctx, rgb, tips, max(2.4, radius * 0.11), 1.0, closed=True)
    for i in range(10):
        angle = math.pi / 2 + i * math.pi / 5
        near, far = radius * 1.35, radius * (1.85 if i % 2 == 0 else 1.6)
        _stroke(
            ctx,
            rgb,
            [
                (x + math.cos(angle) * near, y + math.sin(angle) * near),
                (x + math.cos(angle) * far, y + math.sin(angle) * far),
            ],
            1.8,
            0.7,
        )


# --- snow -----------------------------------------------------------------------------------


def _crystal(ctx, rng, rgb, x, y, radius, alpha):
    """A snow crystal grown from a recursion. One arm is generated — where its
    branches sit, how long they are, whether they branch again — and then
    repeated six times, so every crystal is symmetric and no two are alike."""
    width = max(1.6, radius * 0.042)
    count = rng.choice((2, 3, 3))
    places = sorted(rng.uniform(0.28, 0.86) for _ in range(count))
    spans = [rng.uniform(0.20, 0.42) * (1.15 - p) for p in places]
    twigs = rng.random() < 0.6
    tip = rng.choice(("dot", "fork", "none"))
    turn = rng.uniform(0, math.pi / 3)
    segments = []

    def arm(ox, oy, angle, length, depth):
        ex, ey = ox + math.cos(angle) * length, oy + math.sin(angle) * length
        segments.append(((ox, oy), (ex, ey)))
        if depth == 0:
            return
        for place, span in zip(places, spans):
            px, py = ox + math.cos(angle) * length * place, oy + math.sin(angle) * length * place
            for side in (-1, 1):
                reach = length * span * (1.0 if depth == 2 else 0.9)
                arm(px, py, angle + side * math.pi / 3, reach, depth - 1 if twigs else 0)

    for k in range(6):
        angle = turn + k * math.pi / 3
        arm(x, y, angle, radius, 2 if twigs and radius > 46 else 1)
        ex, ey = x + math.cos(angle) * radius, y + math.sin(angle) * radius
        if tip == "dot":
            _dot(ctx, rgb, ex, ey, width * 1.5, alpha)
        elif tip == "fork":
            for side in (-1, 1):
                fork = angle + side * math.pi / 4
                tail = (ex - math.cos(fork) * radius * 0.12, ey - math.sin(fork) * radius * 0.12)
                segments.append(((ex, ey), tail))
    for start, end in segments:
        _stroke(ctx, rgb, [start, end], width, alpha)
    hexagon = [
        (
            x + math.cos(turn + k * math.pi / 3) * radius * 0.13,
            y + math.sin(turn + k * math.pi / 3) * radius * 0.13,
        )
        for k in range(6)
    ]
    _stroke(ctx, rgb, hexagon, width, alpha, closed=True)


def _snow(ctx, cs, size, rng, light, avoid, crystals=7, cell=62):
    """Snow as a program lays it out: marks on a jittered grid — points of three
    sizes, small plus signs, the odd ring — thinning towards the bottom, and a
    few generated crystals."""
    for gy in range(0, size, cell):
        for gx in range(0, size, cell):
            height = (gy + cell / 2) / size
            if rng.random() > 0.30 + 0.55 * height:
                continue
            x = gx + rng.uniform(0.12, 0.88) * cell
            y = gy + rng.uniform(0.12, 0.88) * cell
            if _inside(x, y, avoid, 4) and rng.random() < 0.8:
                continue
            alpha = rng.choice((0.35, 0.55, 0.85))
            kind = rng.random()
            if kind < 0.60:
                _dot(ctx, light, x, y, rng.choice((1.7, 2.6, 3.8)), alpha)
            elif kind < 0.86:
                arm = rng.uniform(5, 8.5)
                _stroke(ctx, light, [(x - arm, y), (x + arm, y)], 1.7, alpha)
                _stroke(ctx, light, [(x, y - arm), (x, y + arm)], 1.7, alpha)
            else:
                _ring(ctx, light, x, y, rng.uniform(4.0, 6.5), 1.5, alpha)
    placed = []
    sizes = [rng.uniform(92, 118)] + [rng.uniform(50, 72)] * 2 + [rng.uniform(24, 40)] * 8
    for radius in sizes:
        if len(placed) >= crystals:
            break
        for _ in range(30):
            x = rng.uniform(radius + 16, size - radius - 16)
            y = size * (1 - rng.random() ** 1.15 * 0.94)
            if not radius + 16 < y < size - radius - 16:
                continue
            if _inside(x, y, avoid, radius + 26):
                continue
            if any(math.hypot(x - px, y - py) < radius + pr + 44 for px, py, pr in placed):
                continue
            placed.append((x, y, radius))
            _crystal(ctx, rng, light, x, y, radius, rng.uniform(0.6, 0.9))
            break


# --- the tree -------------------------------------------------------------------------------


def tree_box(size):
    """Where the tree stands: upper right. Returns ``(centre x, foot y, height,
    box)``; ``box`` is the rectangle it occupies, for whatever must keep clear."""
    cx, foot, height = size * 0.745, size * 0.455, size * 0.43
    return cx, foot, height, (cx - height * 0.50, foot - 40, height * 1.0, height * 1.24)


def _tree(ctx, cs, size, rng, light, accent, ornament, avoid):
    """A tree that is nothing but three strands of points wound round a cone:
    x = r·cos θ, with the radius shrinking as the strand climbs. Points on the
    near side are larger and brighter than those behind. (The owner compared this
    with a taller tree standing at the lower right and chose this one.)"""
    cx, foot, height, box = tree_box(size)
    radius, turns, count = height * 0.43, 5.5, 150
    colours = [light, accent, ornament or light]
    points, strands = [], []
    for index, colour in enumerate(colours):
        phase = index * 2 * math.pi / 3 + rng.uniform(-0.2, 0.2)
        strand = []
        for i in range(count):
            t = i / (count - 1)
            theta = phase + turns * 2 * math.pi * t
            r = radius * (1 - t)
            depth = math.sin(theta)
            x = cx + r * math.cos(theta)
            y = foot + height * t - r * 0.17 * depth  # seen from a little above
            strand.append((x, y))
            points.append((depth, x, y, colour, t, index == 1 and i % 11 == 5))
        strands.append((colour, strand))
    ring = [  # the circle the tree stands on, dotted
        (math.sin(a), cx + radius * 1.1 * math.cos(a), foot - 10 - radius * 0.19 * math.sin(a))
        for a in (k * 2 * math.pi / 34 for k in range(34))
    ]
    for depth, x, y in ring:
        _dot(ctx, light, x, y, 2.2 + 1.4 * (depth + 1) / 2, 0.22 + 0.4 * (depth + 1) / 2)
    for colour, strand in strands:
        _stroke(ctx, colour, strand, 1.3, 0.20)
    for depth, x, y, colour, t, lit in sorted(points, key=lambda p: p[0]):
        near = (depth + 1) / 2
        if lit and near > 0.35:
            _glow(ctx, cs, colour, x, y, 24, 0.40)
        _dot(ctx, colour, x, y, (2.0 + 4.4 * near) * (1 - 0.38 * t), 0.28 + 0.70 * near)
    _spark(ctx, cs, accent, cx, foot + height + 30, height * 0.062)
    _snow(ctx, cs, size, rng, light, [*avoid, box], crystals=3)


def draw(ctx, cs, name, size, rng, *, light, accent, ornament=None, avoid=()) -> bool:
    """Paint motif *name* (one of ``NAMES``). Unknown names paint nothing."""
    Q.CGContextSaveGState(ctx)
    try:
        if name == "snow":
            _snow(ctx, cs, size, rng, light, list(avoid))
        elif name == "tree":
            _tree(ctx, cs, size, rng, light, accent, ornament, list(avoid))
        else:
            return False
    finally:
        Q.CGContextRestoreGState(ctx)
    return True
