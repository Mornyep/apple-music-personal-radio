# Finding new music

Every show plays a few songs that aren't in your library. This page explains where they come from, how to see what became of them, and how to turn on one more optional source.

## Routes

Each song from outside the library remembers the route it came by:

| Name | What it is |
|---|---|
| `latest_release` | Something just released by an artist you play |
| `artist_top` | A well-known song by an artist you play that you don't have yet |
| `similar_artist` | A well-known song by an artist the catalog lists as similar |
| `lastfm_similar` | A song that people who like one of your songs also play, according to Last.fm (optional, off by default) |
| `dj_search` | One the DJ thought of and looked up in the catalog |
| `unknown` | From an older show, when this wasn't recorded |

## Seeing the results

```bash
.venv/bin/apple-music-radio discovery report
```

It only reads the database and doesn't use the network. The report contains route names and numbers only — no songs, artists or dates — so you can paste it anywhere.

Each route has two sets of numbers:

- **Heard** (`heard` / `answered`): while the show was on air, in the stretch you listened through in order, did you play the song or pass it over? This is the same rule `taste eval` uses.
- **Kept** (`kept` / `settled`): in the 30 days after the show was replaced, did you play the song at least twice more, or love it? Hearing a song once costs nothing; this is the number that says it was to your taste.

A song only counts once those 30 days are over (`settled`). Until then it is in `still_watched`, and `kept_so_far` says how many of those have already stayed. With fewer than 5 songs, the report gives counts but no share.

## Turning on Last.fm

**It sends something out, so it is off by default.** Once on, each day it sends the **title and artist** of a few songs you love to Last.fm and asks what else people who play them listen to. Nothing else is sent: no listening history, no account, no ids.

To turn it on:

1. Get an API key at <https://www.last.fm/api/account/create> (you need a Last.fm account).
2. Save the key, on its own, in a file named `lastfm.key` in the radio's data folder (on macOS, `~/Library/Application Support/apple-music-radio/`).

```bash
chmod 600 ~/Library/Application\ Support/apple-music-radio/lastfm.key
```

Delete the file to turn it off. You can use the environment variable `APPLEMUSIC_RADIO_LASTFM_KEY` instead.

Once on, up to a quarter of the outside-the-library places go to this route.

A known weak spot: Last.fm often writes Japanese titles and artists in Latin letters while the catalog has them in Japanese, and then no match is found. Each run records how many weren't matched (`unmatched`). **I haven't run this route against the real Last.fm yet** — if you try it, please tell me how it went.
