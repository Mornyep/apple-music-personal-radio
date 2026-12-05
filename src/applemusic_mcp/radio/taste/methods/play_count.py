"""Baseline: how often the listener has played the song."""

from __future__ import annotations

from ..registry import register


@register("play_count")
def play_count(snapshot, candidates, rng):
    """Baseline: lifetime plays of the song before the cut (0 for a song never played)."""
    return [float(snapshot.facts(song).plays) for song in candidates]
