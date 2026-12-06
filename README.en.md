<p align="center">
  <img src="docs/assets/cover-commute.png" alt="Cover of the morning commute show" width="170">
  <img src="docs/assets/cover-lunch.png" alt="Cover of the lunch show" width="170">
  <img src="docs/assets/cover-night.png" alt="Cover of the late-night show" width="170">
</p>

<h1 align="center">Apple Music personal radio</h1>

<p align="center">
  At set times every day, today's playlist shows up in your own Apple Music.<br>
  Claude picks the songs. It looks at what you played and skipped, and at today's weather and plans.
</p>

<p align="center">
  <a href="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml"><img src="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/Mornyep/apple-music-personal-radio/releases"><img src="https://img.shields.io/github/v/release/Mornyep/apple-music-personal-radio?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/macOS-only-blue" alt="macOS only">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"></a>
</p>

<p align="center">
  <a href="README.md">日本語</a> · <a href="README.zh-Hans.md">简体中文</a> · English · <a href="README.zh-Hant.md">繁體中文</a> · <a href="README.ko.md">한국어</a>
</p>

---

Apple Music's recommendations don't know I have an exam today, or that it's raining outside. That kept bugging me, so I built this.

The covers above are real output from this project. The show names and one-line notes are samples.

> I use it every day, but it has only ever run on one Mac with one account. Read the [limitations](#limitations) before you install it.

## A day of shows

| Time | Show | What you get |
|---|---|---|
| 07:00 | Commute | 20 songs that start gentle enough for just-woke-up ears and wake you up bit by bit |
| 11:30 | Lunch | 15 songs, with a few you don't usually play mixed in |
| 21:30 | Late night | 25 songs that get quieter as bedtime gets closer |
| Holidays, the turn of a season, anniversaries | Special | 20 songs about the day |

Each show is one playlist. When its time comes, the songs are swapped for today's edition, and the title, the one-line note and the cover change with them. Times, track counts and the way the DJ talks all live in the config file. Adding a "workout" show or dropping lunch takes a few lines.

## What it does

**Picking**

- It builds candidates from play counts, skips, favorites and recent plays, then Claude picks from them and puts them in order
- It also looks at the day's weather, holidays and solar terms, and what's on your calendar
- You can add things to "right now": the anime you're following, a concert you're going to, today's exam. While one lasts, every edition gets a few songs for it, and it drops out on its own when it expires

**Checking**

- The DJ (Claude) only gets read-only tools. What it hands back is a draft
- Code checks the draft: the track count, whether each song plays in your region, duplicates, and songs you said you never want to hear again
- You can set limits too: how much of an edition can be songs played in the last 3 days, how much can be songs you've never heard, and how many can be "right now" songs
- Only a draft that passes gets written to the playlist, by separate code, which then reads the playlist back to check the order
- If it fails twice in a row, a stand-in edition built from rules alone goes out instead, and you get a notification

**Remembering**

- Whether you played a song or skipped it shapes the next edition
- If you tell Claude "I like this one" or "I'm done with this artist", that sticks too
- Songs the radio added to your library are cleaned out if a week goes by and you haven't played or starred them

**Also**

- A cover for each edition, drawn from the weather and the date
- Weekly and monthly recaps
- Ask Claude "what have I been listening to?", or have it make a playlist on the spot
- Reach the radio on your Mac at home from Claude on your phone ([optional setup](docs/en/deploy.md))

## How it works

```mermaid
flowchart LR
    A["Music app<br>Apple Music on the web"] -->|plays and skips| B[("Local<br>database")]
    W["Weather, almanac, calendar"] --> C
    B --> C["Briefing"]
    C --> D["DJ (Claude)<br>read-only"]
    D -->|draft| E{"Code checks it"}
    E -->|try again| D
    E -->|passes| F["Write to the playlist<br>read back to check"]
    F --> A
```

All of it runs on your own Mac. launchd starts it on schedule.

Talking to Apple Music is handled by Eric Pheterson's [applemusic-mcp](https://github.com/epheterson/applemusic-mcp). This repository is a fork of it with a radio built on top. The original README is at [docs/upstream-README.md](docs/upstream-README.md).

## Getting started

You need macOS, Python 3.11 or later, [uv](https://docs.astral.sh/uv/), an Apple Music subscription, and [Claude Code](https://claude.com/claude-code) with your account signed in. You can use OpenAI's Codex CLI instead of Claude Code, but that path is experimental and has not been run against a real Codex yet.

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

The easy way is to set up in the browser. This command opens a page; follow it step by step. You pick your settings and press the buttons.

```bash
.venv/bin/apple-music-radio setup
```

To do the same by hand:

1. Sign in to music.apple.com in Safari, then run:

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. Check the status. The first run creates a config file at `~/Library/Application Support/apple-music-radio/config.toml`. Open it and set the weather location and the show times to fit your day.

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. Import your listening history.

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. Make one edition as a test. Nothing gets written to your account yet.

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. If you like it, go live.

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

On the first scheduled run, macOS asks whether to let it control Music and read Calendar. Allow both.

To stop, run `agent uninstall --name dj`, `agent uninstall --name tick`, then `mode trial`.

## Configuration

`config.toml` looks like this. To have the DJ write in English, add `language` at the top.

```toml
language = "en"          # language for the DJ's titles, one-line notes and reasons for each song

[weather]
enabled = true
name = "Tokyo"
latitude = 35.68
longitude = 139.76

[themes.commute]
program = "Morning commute radio"
refresh = "07:00"
tracks = 20
scene = "Out the door and on the way to work. Still sleepy, so ease in."
voice = "Clear and light. Don't talk much."
```

There are ready-made examples in [`presets/`](presets/).

## Help improve taste prediction

The part that guesses whether you'll like a song doesn't work well yet. On my data, no method beats plain play counts, and for songs you've never heard, they do no better than guessing.

So I made this part swappable.

- One function is one taste method
- `apple-music-radio taste eval` measures how well it guesses on your own listening history
- The report holds numbers only. There are no song titles or artist names in it, so you can paste it as is

Maybe you mostly listen to J-pop, or classical, or hip-hop. The more your listening differs from mine, the more your results help. How to write a method is in [Taste methods](docs/en/taste.md), and how to send it in is in [Contributing](docs/en/CONTRIBUTING.md).

## Limitations

- **It only works properly on a Mac.** Play and skip counts, covers, the calendar and notifications all depend on macOS. Windows is experimental: the groundwork for running on Apple Music's web side alone is in (a pasted sign-in, scheduled runs through Task Scheduler, the setup page). Without skip counts the DJ has less to go on than on a Mac. Nobody has made a full edition on Windows yet. If you try it, please open an issue and say how it went.
- **It uses your Claude usage.** Each edition takes one or two runs.
- **It uses private APIs from the Apple Music web player.** You don't need a developer account, but these APIs could stop working at any time, and using them may not fit Apple's terms of service. Whether to use it is your call. You get a notification when your sign-in expires.
- **It changes your account.** Once it's live, it rewrites the radio's playlists, adds songs to your library and cleans out the ones you didn't listen to. Right after install it's in trial mode and writes nothing.
- **Languages other than Simplified Chinese are only half done.** `language = "en"` only changes the text the DJ writes. Stand-in editions, notifications, and the weekday and weather on covers stay in Simplified Chinese. I also haven't tried other languages with the real DJ yet. Holidays and solar terms come from Japan and China.
- **It isn't on PyPI.** The `applemusic-mcp` package on PyPI is the upstream one and has no radio in it.
- Running in the cloud (the two cloud folders in `deploy/`) is experimental and only gets as far as making drafts.

## Your data

Everything stays on your Mac: one SQLite database and one config file, with your sign-in in the Keychain. There's no server of mine, and nothing collects usage data.

By default, only three things leave your Mac: requests to Apple Music; the briefing the DJ gets (a summary of your taste and the candidate songs); and your latitude and longitude when it checks the weather. From your calendar it reads only titles and times, and you can turn that off. If you set up the tunnel for connecting from your phone, Cloudflare can also see what goes through it.

## Docs

- [Taste methods](docs/en/taste.md): how to write one, measure it and read the report
- [Finding new music](docs/en/discovery.md): where songs from outside your library come from, whether they stayed, and how to turn on Last.fm
- [Contributing](docs/en/CONTRIBUTING.md)
- [Optional deployments](docs/en/deploy.md): from your phone to your Mac at home; running in the cloud (experimental)
- All commands: `apple-music-radio --help`
- Development: `uv sync --all-extras --dev`, then `make test`

## License

MIT ([LICENSE](LICENSE)). The projects I used and drew on are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project isn't affiliated with Apple or Anthropic. Apple Music is a trademark of Apple Inc.
