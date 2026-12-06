"""``markov``: what tends to come next.

A first-order Markov chain over artists. Two plays less than ``gap_minutes`` apart
are one after the other; every such pair is counted as a step from the first
play's artist to the second's. A candidate is scored by how often its artist
followed the artist played last before ``snapshot.as_of``::

    score = (steps(last → artist) + strength * share(artist)) / (steps from last + strength)

where ``share`` is the artist's share of all plays, so an artist never seen after
``last`` falls back to how much it is played at all. If nothing was played in the
``fresh_hours`` before ``as_of`` there is no "last" and the score is the share
alone.

Limits worth knowing: it looks one step back, at artists rather than songs; and
most of the history's times are when the collector *noticed* a play (every few
minutes), so plays close together can be in the wrong order.

**Needs tens of thousands of plays.** With a few hundred, almost every pair of
artists has never been seen in a row and the score is the fallback. A real
sequence model (longer context, songs instead of artists, learned embeddings)
needs more still, and is the natural next step — contributions welcome.
"""

from __future__ import annotations

from collections import defaultdict

from ..history import artist_key
from ..registry import register
from ._features import moment

GAP_MINUTES = 30
FRESH_HOURS = 6
STRENGTH = 5.0


@register("markov")
def markov(
    snapshot,
    candidates,
    rng,
    gap_minutes: float = GAP_MINUTES,
    fresh_hours: float = FRESH_HOURS,
    strength: float = STRENGTH,
):
    """Markov chain over artists: what followed the artist played last. Needs many plays."""
    if gap_minutes <= 0 or fresh_hours <= 0 or strength <= 0:
        raise ValueError("gap_minutes, fresh_hours and strength are positive")
    artist_of = {}
    for facts in snapshot.songs():
        for sid in facts.ids or (facts.id,):
            artist_of[sid] = artist_key(facts.artist)
    plays: dict = defaultdict(float)
    steps: dict = defaultdict(lambda: defaultdict(float))
    leaving: dict = defaultdict(float)
    before = None  # (time, artist) of the play before
    for event in snapshot.events():
        at = moment(event.at)
        key = artist_of.get(event.song, "a:")
        if event.kind != "play" or event.count <= 0 or at is None or key == "a:":
            continue
        plays[key] += event.count
        if before and (at - before[0]).total_seconds() <= gap_minutes * 60:
            steps[before[1]][key] += 1
            leaving[before[1]] += 1
        before = (at, key)
    everything = sum(plays.values())
    now = moment(snapshot.as_of)
    last = None
    if before and now and (now - before[0]).total_seconds() <= fresh_hours * 3600:
        last = before[1]
    scores = []
    for song in candidates:
        key = artist_key(song.artist)
        share = plays.get(key, 0.0) / everything if everything else 0.0
        if last is None:
            scores.append(share)
        else:
            scores.append(
                (steps[last].get(key, 0.0) + strength * share) / (leaving[last] + strength)
            )
    return scores
