"""``linucb``: a contextual bandit's scoring rule (LinUCB), replayed on the history.

A ridge regression on the ``WIDE`` description gives each song an expected chance
of being played; LinUCB adds a bonus for how *unsure* that estimate is — large for
a song unlike anything the listener's history has shown — so that uncertain songs
get tried instead of being ranked last for ever::

    score = theta · x + alpha * sqrt(x · A⁻¹ · x)

``alpha`` sets how much being unsure is worth (0 gives the plain regression).

**This is only the scoring half.** A bandit earns its keep online: it shows a
song, sees what happened, and updates. Here the model is rebuilt from the history
at every call and nothing it recommends is ever shown, so an offline evaluation
cannot say whether its exploring pays — and it will usually score *worse* offline
than the same model without the bonus, because exploring is betting against the
record. Judging it properly needs the radio to act on its picks and enough
listening afterwards. Help with that experiment is welcome.
"""

from __future__ import annotations

import math

from ..registry import register
from . import _features
from ._features import HORIZON_DAYS, NEGATIVES_PER_POSITIVE, Describer, Scaler, solve
from .artist import LIKE_PLAYS, PRIOR_STRENGTH, artist_beta

ALPHA = 1.0
L2 = 1.0


@register("linucb")
def linucb(
    snapshot,
    candidates,
    rng,
    alpha: float = ALPHA,
    l2: float = L2,
    horizon_days: float = HORIZON_DAYS,
    negatives_per_positive: float = NEGATIVES_PER_POSITIVE,
    like_plays: int = LIKE_PLAYS,
    strength: float = PRIOR_STRENGTH,
):
    """LinUCB: a linear estimate plus a bonus for being unsure. Needs to run online to be judged."""
    if alpha < 0 or l2 <= 0 or horizon_days <= 0 or negatives_per_positive <= 0:
        raise ValueError(
            "l2, horizon_days and negatives_per_positive are positive, alpha is not negative"
        )
    rows, labels = _features.training_set(
        snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, True
    )
    if not _features.learnable(labels):
        return artist_beta(snapshot, candidates, rng, like_plays=like_plays, strength=strength)
    scaler = Scaler(rows)
    d = len(rows[0]) + 1  # and a constant
    a = [[l2 if i == j else 0.0 for j in range(d)] for i in range(d)]
    b = [0.0] * d
    for row, y in zip(rows, labels):
        x = scaler(row) + [1.0]
        for i in range(d):
            if x[i]:
                line = a[i]
                for j in range(d):
                    line[j] += x[i] * x[j]
                b[i] += y * x[i]
    theta = solve(a, b)
    describe = Describer(snapshot, like_plays, strength, True)
    scores = []
    for song in candidates:
        x = scaler(describe.row(snapshot.facts(song))) + [1.0]
        unsure = sum(xi * zi for xi, zi in zip(x, solve(a, x)))
        scores.append(sum(t * xi for t, xi in zip(theta, x)) + alpha * math.sqrt(max(0.0, unsure)))
    return scores
