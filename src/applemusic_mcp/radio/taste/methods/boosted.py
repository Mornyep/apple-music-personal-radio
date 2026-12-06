"""``boosted_trees``: gradient-boosted decision trees on the ``WIDE`` description.

Where a logistic regression adds its features up, trees can use them together
("an artist I like *and* a song I have not played for months"). Small on purpose:
shallow trees, log loss, each feature cut into at most ``BINS`` ranges, a penalty
on leaf values. Trained on the same question as ``logistic`` (``_features``), and
it falls back to ``artist_beta`` in the same cases.

**Needs a lot of history.** With a few hundred played songs the trees mostly learn
the noise of one fortnight; expect it to trail ``logistic`` until there is half a
year or more to learn from. Reports from longer histories are welcome.
"""

from __future__ import annotations

import bisect
import math

from ..registry import register
from . import _features
from ._features import HORIZON_DAYS, NEGATIVES_PER_POSITIVE, Describer, sigmoid
from .artist import LIKE_PLAYS, PRIOR_STRENGTH, artist_beta

TREES = 40
DEPTH = 2
RATE = 0.2
BINS = 16
MIN_LEAF = 5
PENALTY = 1.0


def _cuts(values: list, bins: int) -> list:
    """Up to ``bins - 1`` thresholds between the distinct values of one feature."""
    distinct = sorted(set(values))
    if len(distinct) <= 1:
        return []
    middles = [(a + b) / 2 for a, b in zip(distinct, distinct[1:])]
    if len(middles) < bins:
        return middles
    return sorted({middles[(i * len(middles)) // bins] for i in range(1, bins)})


def _tree(binned, grad, hess, rows, depth, cuts, min_leaf, penalty):
    g, h = sum(grad[i] for i in rows), sum(hess[i] for i in rows)
    leaf = -g / (h + penalty)
    if depth == 0 or len(rows) < 2 * min_leaf:
        return leaf
    here = g * g / (h + penalty)
    best = None  # (gain, feature, cut index)
    for j, thresholds in enumerate(cuts):
        if not thresholds:
            continue
        size = len(thresholds) + 1
        gs, hs, ns = [0.0] * size, [0.0] * size, [0] * size
        for i in rows:
            b = binned[i][j]
            gs[b] += grad[i]
            hs[b] += hess[i]
            ns[b] += 1
        gl = hl = 0.0
        nl = 0
        for k in range(size - 1):
            gl, hl, nl = gl + gs[k], hl + hs[k], nl + ns[k]
            if nl < min_leaf or len(rows) - nl < min_leaf:
                continue
            gr, hr = g - gl, h - hl
            gain = gl * gl / (hl + penalty) + gr * gr / (hr + penalty) - here
            if gain > 1e-9 and (best is None or gain > best[0]):
                best = (gain, j, k)
    if best is None:
        return leaf
    _, j, k = best
    left = [i for i in rows if binned[i][j] <= k]
    right = [i for i in rows if binned[i][j] > k]
    return (
        j,
        cuts[j][k],
        _tree(binned, grad, hess, left, depth - 1, cuts, min_leaf, penalty),
        _tree(binned, grad, hess, right, depth - 1, cuts, min_leaf, penalty),
    )


def _leaf(tree, row: list) -> float:
    while isinstance(tree, tuple):
        tree = tree[2] if row[tree[0]] < tree[1] else tree[3]
    return tree


def fit(rows, labels, trees=TREES, depth=DEPTH, rate=RATE, bins=BINS, min_leaf=MIN_LEAF,
        penalty=PENALTY) -> dict:  # fmt: skip
    """Fit the trees. Returns ``{"start", "rate", "trees"}``."""
    n, d = len(rows), len(rows[0])
    cuts = [_cuts([r[j] for r in rows], bins) for j in range(d)]
    binned = [[bisect.bisect_right(cuts[j], r[j]) for j in range(d)] for r in rows]
    base = min(0.999, max(0.001, sum(labels) / n))
    start = math.log(base / (1 - base))
    raw = [start] * n
    everything = list(range(n))
    grown = []
    for _ in range(trees):
        chance = [sigmoid(z) for z in raw]
        grad = [p - y for p, y in zip(chance, labels)]
        hess = [max(p * (1 - p), 1e-6) for p in chance]
        tree = _tree(binned, grad, hess, everything, depth, cuts, min_leaf, penalty)
        if not isinstance(tree, tuple):
            break  # nothing left worth a split
        grown.append(tree)
        for i in everything:
            raw[i] += rate * _leaf(tree, rows[i])
    return {"start": start, "rate": rate, "trees": grown}


def predict(model: dict, row: list) -> float:
    """The fitted chance for one row of features, between 0 and 1."""
    return sigmoid(model["start"] + model["rate"] * sum(_leaf(t, row) for t in model["trees"]))


@register("boosted_trees")
def boosted_trees(
    snapshot,
    candidates,
    rng,
    trees: int = TREES,
    depth: int = DEPTH,
    rate: float = RATE,
    horizon_days: float = HORIZON_DAYS,
    negatives_per_positive: float = NEGATIVES_PER_POSITIVE,
    like_plays: int = LIKE_PLAYS,
    strength: float = PRIOR_STRENGTH,
):
    """Gradient-boosted trees on counts, genre and decade. Needs half a year of history or more."""
    if trees < 1 or depth < 1 or rate <= 0 or horizon_days <= 0 or negatives_per_positive <= 0:
        raise ValueError("trees, depth, rate, horizon_days and negatives_per_positive are positive")
    rows, labels = _features.training_set(
        snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, True
    )
    if not _features.learnable(labels):
        return artist_beta(snapshot, candidates, rng, like_plays=like_plays, strength=strength)
    model = fit(rows, labels, trees, depth, rate)
    describe = Describer(snapshot, like_plays, strength, True)
    return [predict(model, describe.row(snapshot.facts(song))) for song in candidates]
