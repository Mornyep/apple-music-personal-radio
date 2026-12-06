"""``time_of_day``: does this artist belong to this hour?

Of an artist's dated plays, the share that fell within ``hours`` of the clock time
of ``snapshot.as_of`` (round the clock: 23:00 is two hours from 01:00), pulled
towards the listener's overall share for that time of day when the artist has few
plays. An artist never played gets exactly the overall share.

It says nothing about whether the artist is liked — only *when*. On its own it is
a weak ranker; it is here as the simplest piece of context a larger model could
use.

Hours are UTC, as the history stores them. For one listener in one time zone that
is the local clock shifted by a constant, which changes nothing; a listener who
moves between zones blurs it.

**Needs a lot of dated plays**: each artist's plays are spread over the hours of
the day, so a few dozen plays per artist are the least that says anything. Other
context — weekday, weather, which show — would be built the same way; additions
are welcome.
"""

from __future__ import annotations

from collections import defaultdict

from ..history import artist_key
from ..registry import register
from ._features import moment

HOURS = 3
STRENGTH = 5.0


def _hour(stamp: str):
    at = moment(stamp)
    return None if at is None else at.hour + at.minute / 60


def _near(hour: float, target: float, hours: float) -> bool:
    gap = abs(hour - target) % 24
    return min(gap, 24 - gap) <= hours


@register("time_of_day")
def time_of_day(snapshot, candidates, rng, hours: float = HOURS, strength: float = STRENGTH):
    """Share of the artist's plays that fell around this time of day. Needs many dated plays."""
    if not 0 < hours <= 12 or strength <= 0:
        raise ValueError("hours is between 0 and 12, strength is positive")
    target = _hour(snapshot.as_of)
    artist_of = {}
    for facts in snapshot.songs():
        for sid in facts.ids or (facts.id,):
            artist_of[sid] = artist_key(facts.artist)
    inside: dict = defaultdict(float)
    total: dict = defaultdict(float)
    for event in snapshot.events():
        hour = _hour(event.at)
        if event.kind != "play" or event.count <= 0 or hour is None or target is None:
            continue
        key = artist_of.get(event.song, "a:")
        total[key] += event.count
        total[None] += event.count
        if _near(hour, target, hours):
            inside[key] += event.count
            inside[None] += event.count
    overall = inside[None] / total[None] if total[None] else 0.5
    scores = []
    for song in candidates:
        key = artist_key(song.artist)
        key = key if key != "a:" else "?"  # an unnamed artist has no plays of its own
        scores.append((strength * overall + inside[key]) / (strength + total[key]))
    return scores
