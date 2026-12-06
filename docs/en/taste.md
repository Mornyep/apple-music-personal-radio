# Taste methods

[日本語](../ja/taste.md) · [简体中文](../zh-Hans/taste.md) · English · [繁體中文](../zh-Hant/taste.md) · [한국어](../ko/taste.md)

A "taste method" is a function that scores songs. You give it your listening history up to some moment, plus a batch of songs, and it says how likely you are to play each one.

Right now these methods **don't take part in picking songs**. They only do two things: get tested against your past editions, or quietly note on the side "if it were up to me, I'd pick these". Once a method has shown it really does beat guessing, we can talk about plugging it in.

## See where things stand

```bash
.venv/bin/apple-music-radio taste list
.venv/bin/apple-music-radio taste eval
```

`taste eval` replays every edition you've had. For each one it scores songs using only the data from before that edition was drafted, then checks whether you actually played them later. It only reads the database. It doesn't change anything and doesn't go online.

Five methods are built in:

| Name | What it does |
|---|---|
| `play_count` | How many times you've played the song. The plainest baseline |
| `artist_love_ratio` | Of this artist's other songs, the share you've loved |
| `artist_beta` | Same as above, but when an artist has too few songs it doesn't trust that and leans toward the overall average |
| `artist_beta_thompson` | `artist_beta` plus a little randomness, to give less-played artists a chance |
| `logistic` | Learns weights from your own history: which of your songs you played in the last two weeks, described by plays, skips, loves, recency and the artist's other songs |

## Methods that need a lot of data (help welcome)

The seven methods below are written, run, and have tests — but they want far more data than one person's month or two of listening. **Without enough data their scores can't be trusted, and some do worse than guessing.** They are here so that people with more data can test them right away, and so that we can make them good together.

| Name | What it does | Roughly how much data |
|---|---|---|
| `logistic_content` | `logistic` plus what the song *is*: genre and decade | A few months of history |
| `boosted_trees` | Gradient-boosted trees. Can learn combinations, like "an artist I love + not played for months" | Half a year or more |
| `time_of_day` | Whether this is an artist you play at this hour | Dozens of dated plays per artist |
| `markov` | Who you tend to play right after the artist you just played (first-order Markov chain) | Tens of thousands of plays |
| `cooccurrence_cf` | Artists that show up on the same days as the ones you're playing lately. Your own days stand in for "many users" | Real collaborative filtering needs many listeners |
| `embedding_knn` | How close a song is to the ones you love, in a vector space you supply | One vector per song; the project ships none |
| `linucb` | A contextual bandit's scoring rule: on top of the estimate, a bonus for songs it is unsure about | Has to run live to be judged |

**Using vectors**: `.venv/bin/apple-music-radio taste eval --vectors file.json`, where the file is `{"song id": [numbers, …]}`. The vectors can come from an audio model or from anything else where close means alike. Without vectors, `embedding_knn` gives every song the same score and the report says `constant_scores`.

**On my own data (25 days, 27 usable editions)**: over all songs `boosted_trees` is about 0.77 and `linucb` about 0.75, not distinguishable from `play_count` at 0.74. But on songs never played before, `boosted_trees` is about 0.30 — worse than guessing. They are trained on "will this be played again within two weeks", and that question teaches them that a song sitting unplayed in the library won't be listened to. This is exactly what happens with little data and a training question that doesn't match.

**Help that would matter most**: someone with a longer history running `taste eval` and posting the report (it holds numbers only); someone who can compute vectors for a library trying `embedding_knn`; ideas on how several people's data could be used together without leaving their own computers; and any new method. Say so in [Issues](https://github.com/Mornyep/apple-music-personal-radio/issues), or open a PR.

## Reading the report

Each method gets an `auc` between 0 and 1. 0.5 is guessing, and higher is more accurate. Next to it, `ci95` is the range you can trust that number within. **If the range includes 0.5, you can't say the method beats guessing.**

The report has two groups:

- `all`: every song in the editions
- `new`: songs you had never heard when they aired. This is the group that's actually hard

If a group says `insufficient_data`, there isn't enough data yet, so don't read that number for now. Testing means more once the radio has run for a month or two.

For reference, here is my own data (24 days, 23 usable editions). Across all songs, `play_count` is the most accurate, at about 0.75. In the new-songs group, every method's range includes 0.5. In other words, nobody can answer the new-songs question yet.

### Which songs count

You don't always listen to a whole edition. So only the stretch you listened through in order counts. Songs you played in it count as "heard", songs you skipped in the middle count as "not heard", and anything before or after that stretch doesn't count. If the same song is on two shows at the same time, it doesn't count either, so one play isn't counted twice.

## Write your own method

Create a new file in `src/applemusic_mcp/radio/taste/methods/`:

```python
# my_method.py
from ..registry import register

@register("my_method")
def my_method(snapshot, candidates, rng):
    """Songs you've played more get a higher score."""
    return [snapshot.facts(song).plays for song in candidates]
```

Dropping the file in is enough. You don't need to register it anywhere else. Then:

```bash
.venv/bin/apple-music-radio taste eval --methods my_method,play_count
```

What you can use:

- `snapshot.facts(song)`: this song's numbers up to that moment: `plays`, `skips`, `loved`, `in_library` (whether it's in your library) and `last_played`, plus `genre` and `year` (the release year), either of which may be missing
- `snapshot.songs()`: all your songs up to that moment
- `snapshot.events()`: every play and skip up to that moment
- `snapshot.earlier(t)`: the same history cut at an earlier moment, for a method that learns from what happened in between
- `candidates`: the songs to score. Each has an `id`, `name`, `artist` and `album`
- `rng`: use it when you need randomness

A few rules:

- Return one number per song, in the same order. Higher means more likely to be played
- Only use what's passed in. Don't read files, don't go online, don't touch the database
- If you need randomness, use `rng`, not `random` or the current time. Otherwise every run gives different results and you can't compare them
- Python standard library only

`snapshot` only holds data from before that moment, so even if you wanted to peek at the answers, you couldn't.

## Let it run alongside

Add this to `config.toml`:

```toml
[taste]
shadow = ["my_method"]
```

From then on, every time an edition is made, it records the scores this method gave the candidate songs. The edition itself doesn't change at all. After a few weeks you can see how far it is from what the DJ actually picked and what you actually played.

## Share your results

```bash
.venv/bin/apple-music-radio taste eval --out report.json
```

`report.json` only has numbers and method names. No song titles, no artists, no IDs of any kind, and no dates, only how many days it covers. You can open it and look before you decide whether to post it.

For how to submit it, see [Contributing](CONTRIBUTING.md).
