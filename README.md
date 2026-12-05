# Apple Music personal radio

English · [简体中文](README.zh-Hans.md) · [繁體中文](README.zh-Hant.md) · [日本語](README.ja.md) · [한국어](README.ko.md)

At set times every day, it makes a new edition of a playlist for you and puts it in your own Apple Music account. One for the commute, one for lunch, one before bed, and an extra one on holidays.

Claude picks the songs. It first looks at what you've played and skipped lately, today's weather and what's on your calendar. Then it chooses the songs, puts them in order, gives the edition a title and writes a line or two to open it. When you open Music on your phone, the playlist has already changed.

I built this because the recommendations in Apple Music don't know I have an exam today, or that it's raining outside. I've used it myself for over a month, and now I'm putting it out there. So far it has only run on one Mac and one account, both mine. Please read the [limitations](#limitations) before you install it.

This project is built on Eric Pheterson's [applemusic-mcp](https://github.com/epheterson/applemusic-mcp). That project handles talking to Apple Music; this one adds the radio. The upstream README is kept at [docs/upstream-README.md](docs/upstream-README.md).

## How it works

**Each show is one fixed playlist that gets a new edition every day.** By default there's a commute show (07:00), a lunch show (11:30), a late-night show (21:30), and a Special that only gets a new edition on holidays, at the turn of a season and on your own anniversaries. Times, track counts and tone all live in one config file. If you want to add a "workout" show or drop lunch, you change a few lines.

**The DJ can look but can't touch.** Every tool Claude gets is read-only. What it hands in is a draft, and the program checks it: is the track count right, can every song play in your region, are there duplicates, is there anything you said you don't want to hear. Only after the draft passes does a separate piece of code write it to the playlist. Then it reads the playlist back to check the order.

**You can set a few hard rules.** How much of an edition can be songs played in the last three days, how much can be new songs you've never heard, and how many songs can be about "right now". If a draft goes over, it gets sent back to be redone. If it fails twice, the program builds an edition from the rules on its own to fill the slot, and lets you know.

**It remembers how you react.** Play and skip counts, and things you say in chat like "love this one" or "stop playing this artist", all affect the next edition.

**"Right now".** The anime you're watching this week, a concert you're going to, today's exam: tell it, and every edition during that time will include a few related songs. It stops on its own when the time is up.

The rest: each edition gets a cover drawn from the weather and the date. There are weekly and monthly recaps. Songs the radio brought into your library are cleaned out on their own if a week goes by and you haven't played them again or starred them. And in Claude you can ask "what have I been listening to lately" or have it make a playlist on the spot.

## Limitations

- **Mac only.** Reading play counts, uploading covers, reading the calendar and running on a schedule all depend on macOS.
- **You need an Apple Music subscription and [Claude Code](https://claude.com/claude-code).** The DJ runs on your own Claude usage, one or two runs per edition.
- **It uses private APIs from the Apple Music web player.** You don't need a developer account, but it could stop working at any time, and it may not comply with Apple's terms of service. Whether to use it is up to you. When your sign-in expires, it sends a notification instead of quietly stopping.
- **It changes your account.** Once it's live, it rewrites the radio's own playlists and adds songs to your library. It also removes songs it brought in that you haven't played again. Right after install it's in trial mode and writes nothing.
- **Languages other than Chinese are only half done.** Put `language = "ja"` in the config and the DJ writes titles and intros in Japanese. Stand-in editions, system notifications, and the weekday and weather on covers are still in Chinese. Solar terms and holidays are based on Japan's and China's.
- It isn't on PyPI. The `applemusic-mcp` package there is the upstream project and has no radio.
- Running in the cloud (the two cloud folders in `deploy/`) is still experimental. For now it can only make drafts, not publish.

## Install

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

1. Sign in to music.apple.com in Safari, then run:

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. Check the status. The first run creates a config file at `~/Library/Application Support/apple-music-radio/config.toml`. Open it, set the weather to your city, and change the show times to fit your day.

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. Read in your listening history:

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. Make a test edition. This step doesn't change your account:

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. Go live once you're happy with it:

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

The first time it runs on schedule, macOS asks whether it may control Music and read Calendar. Click Allow.

To stop using it: `agent uninstall --name dj`, `agent uninstall --name tick`, then `mode trial`.

## Your data

Everything stays on your Mac: one SQLite database and one config file, with your sign-in kept in the system Keychain. There's no server of mine and no analytics.

By default, only three things leave your Mac: requests to Apple Music; the briefing handed to Claude when the DJ works, which has a summary of your taste and the list of candidate songs; and your latitude and longitude when it checks the weather. From your calendar it only reads titles and times, and you can turn that off. If you also set up the optional tunnel for reaching the radio from your phone, Cloudflare can see what passes through it.

## Help tune the taste

I haven't solved how to tell whether you'll like a song. This is especially true for new songs you've never heard: right now every approach is about as good as guessing.

So I made this part easy to swap out. One function is one scoring method, and one command tests how accurate it is on your own listening history. The report only has numbers, no song titles, so it's safe to post.

If you listen to very different things than I do, your results are especially useful to this project. To learn how to write a method, test it and send it in, see [Taste methods](docs/taste.md) and [Contributing](CONTRIBUTING.md).

## More

- [Optional deployments](docs/deploy.md): connecting from your phone to your Mac at home; running in the cloud (experimental)
- All commands: `apple-music-radio --help`
- Development: `uv sync --all-extras --dev`, then `make test`

## License

MIT, see [LICENSE](LICENSE). Projects this uses or drew on are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project is not affiliated with Apple or Anthropic. Apple Music is a trademark of Apple Inc.
