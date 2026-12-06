"""Fitted methods: logistic regression on the listener's own history.

The counting methods count; these learn weights. ``logistic`` describes a song by
``BASE`` and ``logistic_content`` by ``WIDE`` (``_features``: the numbers, and the
question the fit is trained on). The candidates are then scored by the same
numbers as they stand at ``as_of``.

The fit is plain: features standardised on the training rows, an L2 penalty
(``l2``), Newton's method. With fewer than ``MIN_PLAYED`` songs played in the
window, or none unplayed, there is nothing to learn from and the scores are
``artist_beta``'s.

What it is not: it is trained on "played again within two weeks, anywhere", which
is not the question an evaluation asks ("heard or passed over while on an
edition's playlist"). It is one listener's history and a handful of features; with
little history the weights move a lot from one cut to the next.
"""

from __future__ import annotations

from ..registry import register
from . import _features
from ._features import BASE, HORIZON_DAYS, MIN_PLAYED, NEGATIVES_PER_POSITIVE, WIDE, Describer
from ._features import sigmoid as _sigmoid
from ._features import solve as _solve
from .artist import LIKE_PLAYS, PRIOR_STRENGTH, artist_beta

FEATURES = BASE
L2 = 1.0
STEPS = 25
__all__ = ["FEATURES", "MIN_PLAYED", "WIDE", "fit", "predict", "training_set", "logistic"]


def fit(rows: list, labels: list, l2: float = L2, steps: int = STEPS) -> dict:
    """Fit the regression. Returns ``{"mean", "scale", "weights", "bias"}``; a
    feature that does not vary gets weight 0."""
    d = len(rows[0])
    scaler = _features.Scaler(rows)
    xs = [scaler(r) for r in rows]
    w = [0.0] * (d + 1)  # the last one is the bias, which is not penalised
    for _ in range(steps):
        grad = [0.0] * (d + 1)
        hess = [[0.0] * (d + 1) for _ in range(d + 1)]
        for x, y in zip(xs, labels):
            p = _sigmoid(sum(wj * xj for wj, xj in zip(w, x)) + w[d])
            err, s = p - y, max(p * (1 - p), 1e-6)
            full = x + [1.0]
            for i in range(d + 1):
                grad[i] += err * full[i]
                si = s * full[i]
                if si:
                    row = hess[i]
                    for j in range(i, d + 1):
                        row[j] += si * full[j]
        for i in range(d + 1):
            for j in range(i):
                hess[i][j] = hess[j][i]
        for i in range(d):
            grad[i] += l2 * w[i]
            hess[i][i] += l2
        hess[d][d] += 1e-9
        try:
            step = _solve(hess, grad)
        except ZeroDivisionError:
            break
        w = [wi - si for wi, si in zip(w, step)]
        if max(abs(si) for si in step) < 1e-6:
            break
    return {"mean": scaler.mean, "scale": scaler.scale, "weights": w[:d], "bias": w[d]}


def predict(model: dict, row: list) -> float:
    """The fitted chance for one row of features, between 0 and 1."""
    z = model["bias"]
    for value, mean, scale, weight in zip(row, model["mean"], model["scale"], model["weights"]):
        if scale > 1e-9:
            z += weight * (value - mean) / scale
    return _sigmoid(z)


def training_set(
    snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, wide=False
):
    """Rows and labels from the window before ``snapshot.as_of`` (``_features``)."""
    return _features.training_set(
        snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, wide
    )


def _run(snapshot, candidates, rng, wide, horizon_days, l2, negatives_per_positive, like_plays,
         strength):  # fmt: skip
    if horizon_days <= 0 or l2 < 0 or negatives_per_positive <= 0:
        raise ValueError("horizon_days and negatives_per_positive are positive, l2 is not negative")
    rows, labels = training_set(
        snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, wide
    )
    if not _features.learnable(labels):
        return artist_beta(snapshot, candidates, rng, like_plays=like_plays, strength=strength)
    model = fit(rows, labels, l2)
    describe = Describer(snapshot, like_plays, strength, wide)
    return [predict(model, describe.row(snapshot.facts(song))) for song in candidates]


@register("logistic")
def logistic(
    snapshot,
    candidates,
    rng,
    horizon_days: float = HORIZON_DAYS,
    l2: float = L2,
    negatives_per_positive: float = NEGATIVES_PER_POSITIVE,
    like_plays: int = LIKE_PLAYS,
    strength: float = PRIOR_STRENGTH,
):
    """Logistic regression fitted on which known songs were played in the last two weeks."""
    return _run(snapshot, candidates, rng, False, horizon_days, l2, negatives_per_positive,
                like_plays, strength)  # fmt: skip


@register("logistic_content")
def logistic_content(
    snapshot,
    candidates,
    rng,
    horizon_days: float = HORIZON_DAYS,
    l2: float = L2,
    negatives_per_positive: float = NEGATIVES_PER_POSITIVE,
    like_plays: int = LIKE_PLAYS,
    strength: float = PRIOR_STRENGTH,
):
    """logistic plus what the song is: genre and decade. Needs months of history."""
    return _run(snapshot, candidates, rng, True, horizon_days, l2, negatives_per_positive,
                like_plays, strength)  # fmt: skip
