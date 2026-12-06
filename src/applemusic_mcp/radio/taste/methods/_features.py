"""What the fitted methods have in common: how a song is described by numbers, the
question they are trained on, and a little linear algebra. Not a method itself (the
registry skips modules whose name starts with ``_``).

Two descriptions of a song:

``BASE`` — its own counts (plays and skips as logs, starred or loved, in the
library, never played, days since it was last played as a log) and its artist's
other songs, the song itself left out as in ``artist_beta`` (the smoothed share
that is liked, how many there are, and their plays, as logs).

``WIDE`` — ``BASE`` and what the song *is*: its genre's and its decade's other
songs (smoothed liked share and how many), the year, and whether genre or year is
unknown. These are the only numbers that say anything about a song by an artist
the listener has never played.

The training question (``training_set``): cut the snapshot once more,
``horizon_days`` before ``as_of``; every song known then is a row, labelled 1 if
it was played between then and ``as_of``. Songs that were not played far outnumber
the ones that were, so at most ``negatives_per_positive`` of them are drawn (from
``rng``) for each one played.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict

from ..history import artist_key
from .artist import _liked, _prior

BASE = (
    "plays", "skips", "loved", "in_library", "never_played", "days_since_played",
    "artist_liked_share", "artist_songs", "artist_plays",
)  # fmt: skip
WIDE = BASE + (
    "genre_liked_share", "genre_songs", "no_genre",
    "decade_liked_share", "decade_songs", "no_year", "year",
)  # fmt: skip
HORIZON_DAYS = 14
NEGATIVES_PER_POSITIVE = 10
MIN_PLAYED = 10
FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def moment(stamp: str):
    """A ``datetime`` from a UTC stamp, or ``None``."""
    try:
        return dt.datetime.strptime(stamp, FORMAT)
    except (TypeError, ValueError):
        return None


def days_between(earlier: str, later: str) -> float:
    a, b = moment(earlier), moment(later)
    return max(0.0, (b - a).total_seconds() / 86400) if a and b else 0.0


def _artist(facts):
    key = artist_key(facts.artist)
    return None if key == "a:" else key


def _genre(facts):
    return facts.genre.strip().lower() if facts.genre and facts.genre.strip() else None


def _decade(facts):
    return facts.year // 10 if facts.year else None


class Describer:
    """Turns a song's facts at one snapshot into a row of numbers (``BASE`` or
    ``WIDE``). Group totals are counted once; a song is taken out of its own
    groups' totals."""

    def __init__(self, snapshot, like_plays: int, strength: float, wide: bool = False):
        self.moment = snapshot.as_of
        self.like_plays = like_plays
        self.prior = _prior(snapshot, like_plays, None, None, strength)
        self.keys = (_artist, _genre, _decade) if wide else (_artist,)
        self.wide = wide
        self.totals = [defaultdict(lambda: [0, 0, 0]) for _ in self.keys]  # songs, liked, plays
        self.known: set = set()
        for facts in snapshot.songs():
            self.known.update(facts.ids)
            liked = 1 if _liked(facts, like_plays) else 0
            for totals, key_of in zip(self.totals, self.keys):
                key = key_of(facts)
                if key is not None:
                    total = totals[key]
                    total[0] += 1
                    total[1] += liked
                    total[2] += facts.plays

    def _others(self, facts, which: int) -> tuple:
        """(smoothed liked share, songs, plays) of the other songs in one of the
        song's groups; the prior alone for a song without that group."""
        key = self.keys[which](facts)
        songs, liked, plays = (
            self.totals[which].get(key, (0, 0, 0)) if key is not None else (0,) * 3
        )
        if key is not None and (facts.id in self.known or self.known.intersection(facts.ids)):
            songs -= 1
            liked -= 1 if _liked(facts, self.like_plays) else 0
            plays -= facts.plays
        songs, liked, plays = max(0, songs), max(0, liked), max(0, plays)
        a, b = self.prior
        return (a + liked) / (a + b + songs), songs, plays

    def row(self, facts) -> list:
        share, songs, plays = self._others(facts, 0)
        since = days_between(facts.last_played, self.moment) if facts.last_played else 0.0
        out = [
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
        if self.wide:
            genre_share, genre_songs, _ = self._others(facts, 1)
            decade_share, decade_songs, _ = self._others(facts, 2)
            out += [
                genre_share,
                math.log1p(genre_songs),
                0.0 if _genre(facts) else 1.0,
                decade_share,
                math.log1p(decade_songs),
                0.0 if facts.year else 1.0,
                (facts.year - 2000) / 10 if facts.year else 0.0,
            ]
        return out


def training_set(
    snapshot, rng, horizon_days, negatives_per_positive, like_plays, strength, wide=False
) -> tuple:
    """Rows and labels from the window before ``snapshot.as_of`` (see the module text)."""
    end = moment(snapshot.as_of)
    if end is None:
        return [], []
    then = snapshot.earlier((end - dt.timedelta(days=horizon_days)).strftime(FORMAT))
    plays_now = {}
    for facts in snapshot.songs():
        for sid in facts.ids or (facts.id,):
            plays_now[sid] = facts.plays
    describe = Describer(then, like_plays, strength, wide)
    played, not_played = [], []
    for facts in then.songs():
        row = describe.row(facts)
        (played if plays_now.get(facts.id, facts.plays) > facts.plays else not_played).append(row)
    keep = int(negatives_per_positive * len(played))
    if 0 < keep < len(not_played):
        not_played = rng.sample(not_played, keep)
    return played + not_played, [1.0] * len(played) + [0.0] * len(not_played)


def learnable(labels: list) -> bool:
    """Whether a training set has enough of both answers to learn from."""
    played = int(sum(labels))
    return played >= MIN_PLAYED and played < len(labels)


class Scaler:
    """Standardises rows by the mean and spread of the training rows; a column
    that does not vary becomes 0."""

    def __init__(self, rows: list):
        n, d = len(rows), len(rows[0])
        self.mean = [sum(r[j] for r in rows) / n for j in range(d)]
        self.scale = [
            math.sqrt(sum((r[j] - self.mean[j]) ** 2 for r in rows) / n) for j in range(d)
        ]

    def __call__(self, row: list) -> list:
        return [
            (value - mean) / scale if scale > 1e-9 else 0.0
            for value, mean, scale in zip(row, self.mean, self.scale)
        ]


def solve(matrix: list, vector: list) -> list:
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


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)
