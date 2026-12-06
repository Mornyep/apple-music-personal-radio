"""Taste models: pluggable ways to score songs for the listener, and a fair test of
them on the listener's own history.

Nothing here takes part in choosing songs. Methods are scored against past editions
(``evaluate``, ``apple-music-radio taste eval``) and can watch the candidate pool
from the side (``shadow``, ``[taste] shadow = [...]``); the pool and the briefing
stay exactly as they are.

Writing a method
================

A method is a plain function, registered under a name::

    # src/applemusic_mcp/radio/taste/methods/my_method.py
    from ..registry import register

    @register("my_method")
    def my_method(snapshot, candidates, rng, weight: float = 1.0):
        \"\"\"One line saying what it does (shown by `taste list`).\"\"\"
        return [weight * snapshot.facts(song).plays for song in candidates]

Putting the file in ``taste/methods/`` is all it takes: every module there is
imported when the registry is first used. (``register("name", function)`` works
too, for a method defined elsewhere.)

The contract:

* **Input.** ``snapshot`` is the history cut at one moment (``history.Snapshot``):
  ``snapshot.as_of`` is that moment; ``snapshot.facts(song)`` gives a
  ``SongFacts`` (``plays``, ``skips``, ``loved``, ``in_library``,
  ``last_played``, ``heard``, ``ids``, and ``genre`` / ``year`` when known) for
  a song under any of its ids;
  ``snapshot.songs()`` gives the facts of every song known then (once per song);
  ``snapshot.events()`` the dated play and skip events before then;
  ``snapshot.earlier(t)`` the same history cut at an earlier moment, for a
  method that learns from what happened in between.
  ``candidates`` is a list of ``history.Song`` (``id``, ``name``, ``artist``,
  ``album``) — in an evaluation the songs of one edition, in their order; in the
  shadow the candidate pool. ``rng`` is a ``random.Random`` seeded by the caller.
* **Output.** One finite number per candidate, in the same order; higher means
  "more likely to be heard". Only the order within one call matters: an
  evaluation never compares scores from two calls. Ties are allowed (they count
  half).
* **Pure.** A method reads only its arguments. It does not open the database or
  any file, does not use the network or the account, and does not change the
  snapshot or the candidates. All randomness comes from ``rng`` — not from
  ``random`` itself, the clock or ``hash()`` — so the same call gives the same
  scores. Standard library only.
* **Options** are keyword arguments with defaults. ``registry.get(name, **options)``
  binds them; a variant can be registered under its own name (as
  ``artist_beta_thompson`` is).
* **Names** are lowercase letters, digits and ``_``, at most 40; a name can be
  registered once. The name is what appears in a report.

No leakage by construction: a method cannot see past ``snapshot.as_of``, and in an
evaluation that moment is when the edition was drafted (before publishing added its
new songs to the library).

Built-in methods: ``play_count`` and ``artist_love_ratio`` (baselines),
``artist_beta`` / ``artist_beta_thompson`` (Beta-Binomial per artist; see
``methods/artist.py``), ``logistic`` (a logistic regression fitted on the listener's
own history; see ``methods/logistic.py``).

Written, tested, and in need of far more data than one listener's month or two —
without it their scores cannot be trusted (each module's text says what it needs
and where help is welcome): ``logistic_content`` (``logistic`` with genre and
decade), ``boosted_trees`` (``methods/boosted.py``), ``time_of_day``
(``methods/context.py``), ``markov`` (``methods/sequence.py``),
``cooccurrence_cf`` and ``embedding_knn`` (``methods/neighbours.py``), ``linucb``
(``methods/bandit.py``).

Running an evaluation
=====================

``apple-music-radio taste list`` lists the methods. ``apple-music-radio taste eval
[--methods a,b] [--out FILE] [--db PATH]`` replays the editions and prints the
report (and writes it to FILE); ``--db`` reads another copy of the database, which
is only ever opened read-only. How labels are made and what the report holds is in
``evaluate``'s module text.
"""

from .history import History, Snapshot, Song, SongFacts
from .registry import describe, get, names, register

__all__ = [
    "History", "Snapshot", "Song", "SongFacts", "describe", "get", "names", "register",
]  # fmt: skip
