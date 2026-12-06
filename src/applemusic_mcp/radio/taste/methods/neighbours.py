"""Methods that score a song by what it is close to.

``cooccurrence_cf`` — collaborative filtering with the only "users" one listener
has: their own days. Two artists are close when they tend to be played on the same
days (cosine of the sets of days). A candidate is scored by how close its artist
is to the artists played in the last ``recent_days``, each weighted by its plays
then. The candidate's own artist is left out of that sum, so this is "like what
you are playing lately", not "what you are playing lately". An artist never played
has no days and scores 0.

    **Real collaborative filtering needs many listeners.** It works because other
    people have already heard the songs you have not; one person's days cannot
    stand in for that, and this method cannot say anything about an artist the
    listener has never played. This project keeps listening data on the owner's
    machine, so a shared model is a design question as much as a coding one:
    how histories could be pooled without leaving their owners' hands. Ideas and
    contributions are welcome.

``embedding_knn`` — nearest neighbours in a vector space. Give it ``vectors``: a
mapping from song id to a list of numbers (an audio embedding, a text embedding
of the title and genre — anything where close means alike). A candidate is scored
by the mean cosine similarity to the ``k`` liked songs nearest to it. A candidate
without a vector scores 0, and so does every candidate when no vectors are given
(an evaluation then reports ``constant_scores``).

    **The project ships no vectors.** Making them means audio files or a
    pretrained model, which is outside what the radio installs. The method is the
    half that needs no download; ``apple-music-radio taste eval --vectors FILE``
    reads a JSON file of ``{"<song id>": [numbers…]}`` for it. Someone with a way
    to compute embeddings for a library is very welcome to try it and report.
"""

from __future__ import annotations

import math
from collections import defaultdict

from ..history import artist_key
from ..registry import register
from ._features import days_between
from .artist import LIKE_PLAYS, _liked

RECENT_DAYS = 14
NEIGHBOURS = 10


@register("cooccurrence_cf")
def cooccurrence_cf(snapshot, candidates, rng, recent_days: float = RECENT_DAYS):
    """Artists played on the same days as your recent ones. Real CF needs many listeners."""
    if recent_days <= 0:
        raise ValueError("recent_days is positive")
    artist_of = {}
    for facts in snapshot.songs():
        for sid in facts.ids or (facts.id,):
            artist_of[sid] = artist_key(facts.artist)
    days: dict = defaultdict(set)
    recent: dict = defaultdict(float)
    for event in snapshot.events():
        key = artist_of.get(event.song, "a:")
        if event.kind != "play" or event.count <= 0 or key == "a:":
            continue
        days[key].add(event.at[:10])
        if days_between(event.at, snapshot.as_of) <= recent_days:
            recent[key] += event.count
    weight = sum(recent.values())
    scores = []
    for song in candidates:
        key = artist_key(song.artist)
        mine = days.get(key)
        if not mine or not weight:
            scores.append(0.0)
            continue
        near = 0.0
        for other, plays in recent.items():
            if other != key:
                theirs = days[other]
                near += plays * len(mine & theirs) / math.sqrt(len(mine) * len(theirs))
        scores.append(near / weight)
    return scores


def _unit(vector):
    """A vector scaled to length 1, or ``None`` if it is not a usable vector."""
    try:
        values = [float(v) for v in vector]
    except (TypeError, ValueError):
        return None
    length = math.sqrt(sum(v * v for v in values))
    if not values or not math.isfinite(length) or length < 1e-12:
        return None
    return [v / length for v in values]


@register("embedding_knn")
def embedding_knn(
    snapshot, candidates, rng, vectors=None, k: int = NEIGHBOURS, like_plays: int = LIKE_PLAYS
):
    """Nearest liked songs in a vector space you supply (``vectors``). The project ships none."""
    if k < 1:
        raise ValueError("k is at least 1")
    if not vectors:
        return [0.0] * len(candidates)
    if not hasattr(vectors, "get"):
        raise ValueError("vectors is a mapping from song id to a list of numbers")

    def of(ids):
        for sid in ids:
            unit = _unit(vectors.get(sid)) if vectors.get(sid) is not None else None
            if unit:
                return unit
        return None

    liked = []  # (ids, unit vector)
    for facts in snapshot.songs():
        if _liked(facts, like_plays):
            unit = of(facts.ids or (facts.id,))
            if unit:
                liked.append((set(facts.ids) | {facts.id}, unit))
    scores = []
    for song in candidates:
        own = set(snapshot.facts(song).ids) | {song.id}
        mine = of(sorted(own))
        if not mine:
            scores.append(0.0)
            continue
        near = sorted(
            (
                sum(a * b for a, b in zip(mine, unit))
                for ids, unit in liked
                if not own & ids and len(unit) == len(mine)
            ),
            reverse=True,
        )[:k]
        scores.append(sum(near) / len(near) if near else 0.0)
    return scores
