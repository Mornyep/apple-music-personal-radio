"""A fitted method: logistic regression on the listener's own history.

The other methods count; this one learns weights. It cuts the snapshot once more,
``horizon_days`` before ``as_of`` (``snapshot.earlier``), describes every song
known then by a few numbers, and asks which of them were played between that
moment and ``as_of``. A logistic regression is fitted to that question, and the
candidates are then scored by the same numbers as they stand at ``as_of``.

What a song is described by (``FEATURES``):

* its own counts: plays and skips (log), starred or loved, in the library, never
  played, days since it was last played (log);
* its artist's other songs, the song itself left out as in ``artist_beta``: the
  smoothed share that is liked, how many there are, and their plays (log).

The fit is plain: features standardised on the training rows, an L2 penalty
(``l2``), Newton's method. Songs that were not played far outnumber the ones that
were, so at most ``negatives_per_positive`` of them are drawn (from ``rng``) for
each one played. With fewer than ``MIN_PLAYED`` songs played in the window, or
none unplayed, there is nothing to learn from and the scores are ``artist_beta``'s.

What it is not: it is trained on "played again within two weeks, anywhere", which
is not the question an evaluation asks ("heard or passed over while on an
edition's playlist"). It is one listener's history and a handful of features; with
little history the weights move a lot from one cut to the next.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict

from ..history import artist_key
from ..registry import register
from .artist import LIKE_PLAYS, PRIOR_STRENGTH, _liked, _prior, artist_beta

FEATURES = (
    "plays", "skips", "loved", "in_library", "never_played", "days_since_played",
    "artist_liked_share", "artist_songs", "artist_plays",
)  # fmt: skip
HORIZON_DAYS = 14
L2 = 1.0
NEGATIVES_PER_POSITIVE = 10
MIN_PLAYED = 10
STEPS = 25
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _days_between(earlier: str, later: str) -> float:
    try:
        gap = dt.datetime.strptime(later, _FORMAT) - dt.datetime.strptime(earlier, _FORMAT)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, gap.total_seconds() / 86400)


class _Artists:
    """Per artist at one snapshot: songs, liked songs and plays — so that a song
    can be taken out of its own artist's totals."""

    def __init__(self, snapshot, like_plays: int, strength: float):
        self.like_plays = like_plays
        self.prior = _prior(snapshot, like_plays, None, None, strength)
        self.totals: dict = defaultdict(lambda: [0, 0, 0])  # key -> [songs, liked, plays]
        self.known: set = set()
        for facts in snapshot.songs():
            self.known.update(facts.ids)
            key = artist_key(facts.artist)
            if key != "a:":
                total = self.totals[key]
                total[0] += 1
                total[1] += 1 if _liked(facts, like_plays) else 0
                total[2] += facts.plays

    def others(self, facts) -> tuple:
        """(smoothed liked share, songs, plays) of the artist's other songs."""
        songs, liked, plays = self.totals.get(artist_key(facts.artist), (0, 0, 0))
        if self.known.intersection(facts.ids) or facts.id in self.known:
            songs -= 1
            liked -= 1 if _liked(facts, self.like_plays) else 0
            plays -= facts.plays
        songs, liked, plays = max(0, songs), max(0, liked), max(0, plays)
        a, b = self.prior
        return (a + liked) / (a + b + songs), songs, plays


def _row(facts, artists: _Artists, moment: str) -> list:
    share, songs, plays = artists.others(facts)
    since = _days_between(facts.last_played, moment) if facts.last_played else 0.0
    return [
        math.log1p(facts.plays),
        math.log1p(facts.skips),
        1.0 if facts.loved else 0.0,
        1.0 if facts.in_library else 0.0,
        0.0 if facts.plays else 1.0,
        math.log1p(since),
        share,
        math.log1p(songs),
        math.log1p(plays),
    ]


def _solve(matrix: list, vector: list) -> list:
    """Gaussian elimination with partial pivoting; raises on a singular matrix."""
    n = len(vector)
    rows = [list(matrix[i]) + [vector[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-12:
            raise ZeroDivisionError("singular")
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(col + 1, n):
            factor = rows[r][col] / rows[col][col]
            if factor:
                for c in range(col, n + 1):
                    rows[r][c] -= factor * rows[col][c]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        out[r] = (rows[r][n] - sum(rows[r][c] * out[c] for c in range(r + 1, n))) / rows[r][r]
    return out


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def fit(rows: list, labels: list, l2: float = L2, steps: int = STEPS) -> dict:
    """Fit the regression. Returns ``{"mean", "scale", "weights", "bias"}``; a
    feature that does not vary gets weight 0."""
    n, d = len(rows), len(rows[0])
    mean = [sum(r[j] for r in rows) / n for j in range(d)]
    scale = [math.sqrt(sum((r[j] - mean[j]) ** 2 for r in rows) / n) for j in range(d)]
    xs = [[(r[j] - mean[j]) / scale[j] if scale[j] > 1e-9 else 0.0 for j in range(d)] for r in rows]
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
    return {"mean": mean, "scale": scale, "weights": w[:d], "bias": w[d]}


def predict(model: dict, row: list) -> float:
    """The fitted chance for one row of features, between 0 and 1."""
    z = model["bias"]
    for value, mean, scale, weight in zip(row, model["mean"], model["scale"], model["weights"]):
        if scale > 1e-9:
            z += weight * (value - mean) / scale
    return _sigmoid(z)


def training_set(snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength):
    """Rows and labels from the window before ``snapshot.as_of``: every song known
    at the start of the window, 1 if it was played during it."""
    try:
        start = dt.datetime.strptime(snapshot.as_of, _FORMAT) - dt.timedelta(days=horizon_days)
    except (TypeError, ValueError):
        return [], []
    then = snapshot.earlier(start.strftime(_FORMAT))
    plays_now = {}
    for facts in snapshot.songs():
        for sid in facts.ids or (facts.id,):
            plays_now[sid] = facts.plays
    artists = _Artists(then, like_plays, strength)
    played, not_played = [], []
    for facts in then.songs():
        row = _row(facts, artists, then.as_of)
        (played if plays_now.get(facts.id, facts.plays) > facts.plays else not_played).append(row)
    keep = int(negatives_per_positive * len(played))
    if 0 < keep < len(not_played):
        not_played = rng.sample(not_played, keep)
    return played + not_played, [1.0] * len(played) + [0.0] * len(not_played)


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
    if horizon_days <= 0 or l2 < 0 or negatives_per_positive <= 0:
        raise ValueError("horizon_days and negatives_per_positive are positive, l2 is not negative")
    rows, labels = training_set(
        snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength
    )
    played = int(sum(labels))
    if played < MIN_PLAYED or played == len(labels):
        return artist_beta(snapshot, candidates, rng, like_plays=like_plays, strength=strength)
    model = fit(rows, labels, l2)
    artists = _Artists(snapshot, like_plays, strength)
    now = snapshot.as_of
    return [predict(model, _row(snapshot.facts(song), artists, now)) for song in candidates]
