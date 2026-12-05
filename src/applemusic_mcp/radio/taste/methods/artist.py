"""Methods that judge a song by its artist's other songs.

A song of the artist counts as *liked* when, before the cut, it was starred or
loved, or played at least ``like_plays`` times (default 5: the play count from
which the pool calls a song an established favourite, ``pool.bucket``). The song
being scored is left out of its own artist's count, so these say something
different from ``play_count`` and work the same for songs never played. Artists
are grouped by the whole credit line (``history.artist_key``).
"""

from __future__ import annotations

from collections import defaultdict

from ..history import artist_key
from ..registry import register

LIKE_PLAYS = 5
# Weight of the empirical prior in ``artist_beta``: worth this many songs.
PRIOR_STRENGTH = 2.0


def _liked(facts, like_plays: int) -> bool:
    return facts.loved or facts.plays >= like_plays


def _artist_counts(snapshot, candidates, like_plays: int) -> list:
    """Per candidate: (liked, songs) among its artist's other songs."""
    by_artist: dict = defaultdict(list)
    for facts in snapshot.songs():
        key = artist_key(facts.artist)
        if key != "a:":
            by_artist[key].append(facts)
    out = []
    for song in candidates:
        own = set(snapshot.facts(song).ids) | {song.id}
        others = [f for f in by_artist.get(artist_key(song.artist), ()) if not own & set(f.ids)]
        out.append((sum(1 for f in others if _liked(f, like_plays)), len(others)))
    return out


@register("artist_love_ratio")
def artist_love_ratio(snapshot, candidates, rng, like_plays: int = LIKE_PLAYS):
    """Baseline: share of the artist's other songs that are liked (0 for an artist with none)."""
    return [
        liked / songs if songs else 0.0
        for liked, songs in _artist_counts(snapshot, candidates, like_plays)
    ]


def _prior(snapshot, like_plays, alpha, beta, strength) -> tuple:
    if alpha is not None and beta is not None:
        if alpha <= 0 or beta <= 0:
            raise ValueError("alpha and beta must be positive")
        return float(alpha), float(beta)
    songs = snapshot.songs()
    rate = sum(1 for f in songs if _liked(f, like_plays)) / len(songs) if songs else 0.5
    rate = min(0.99, max(0.01, rate))
    return strength * rate, strength * (1 - rate)


@register("artist_beta")
def artist_beta(
    snapshot,
    candidates,
    rng,
    mode: str = "mean",
    alpha=None,
    beta=None,
    strength: float = PRIOR_STRENGTH,
    like_plays: int = LIKE_PLAYS,
):
    """Beta-Binomial per artist: posterior of the share of the artist's songs that are liked.

    Each artist's other songs are trials and the liked ones successes; with a
    Beta(alpha, beta) prior the posterior is Beta(alpha + liked, beta + songs -
    liked). ``mode="mean"`` scores the posterior mean; ``mode="thompson"`` one draw
    from the posterior (from ``rng``), which gives artists with little evidence a
    chance to rank high. Without ``alpha`` and ``beta`` the prior is empirical: the
    share of all known songs that are liked, worth ``strength`` songs.
    """
    if mode not in ("mean", "thompson"):
        raise ValueError("mode is 'mean' or 'thompson'")
    a0, b0 = _prior(snapshot, like_plays, alpha, beta, strength)
    scores = []
    for liked, songs in _artist_counts(snapshot, candidates, like_plays):
        a, b = a0 + liked, b0 + songs - liked
        scores.append(rng.betavariate(a, b) if mode == "thompson" else a / (a + b))
    return scores


@register("artist_beta_thompson")
def artist_beta_thompson(snapshot, candidates, rng, **options):
    """artist_beta with mode="thompson": one posterior draw per song, from the seeded rng."""
    return artist_beta(snapshot, candidates, rng, **{**options, "mode": "thompson"})
