# Contributing

English · [简体中文](docs/zh-Hans/CONTRIBUTING.md) · [繁體中文](docs/zh-Hant/CONTRIBUTING.md) · [日本語](docs/ja/CONTRIBUTING.md) · [한국어](docs/ko/CONTRIBUTING.md)

Thanks for taking the time. One person maintains this project, so I may be slow to reply, but I read every PR and issue. You can write in Chinese, Japanese, Korean or English.

## The three things I want most

**1. Your evaluation report.** Even if you don't write a single line of code, it helps a lot to run `taste eval --out report.json` once, paste the result into an issue, and add a line about what you mostly listen to (J-pop, classical, rap...). I only have my own data, so I don't know whether these methods work for anyone else.

**2. New taste methods.** See [Taste methods](docs/taste.md) for how to write one. When you open a PR, please attach a report from your own data, run together with `play_count` so the two are easy to compare.

**3. Radio presets.** A config that suits a certain way of listening: show times, scenes, the DJ's voice. For example, a "late-night J-pop station" or a "commute station instead of podcasts". Put it in `presets/` as one `.toml` file with two or three sentences explaining it.

Bug fixes, translations and doc changes are welcome too, of course.

## Please don't submit your listening history

Databases, exported CSVs, logs with song titles in them: keep all of these out of PRs and issues. Once something is in a public repo, you can't fully delete it.

The `taste eval` report was designed so it can be made public. It only has numbers. You can open it and check for yourself before posting.

## What gets a new method merged

- It follows the rules in [Taste methods](docs/taste.md): only use the data passed in, no network, no reading or writing files, no new dependencies
- It has tests, and `make test` passes
- It comes with a report

Once merged, it's **off by default**. Anyone who wants it turns it on in their config. Before it can take part in picking songs by default, it has to beat the current approach on several people's data. We'll work that out slowly in the issues.

If your method didn't do better on your data, you can still submit it. "This idea doesn't work" is a useful result too, as long as you write it up clearly.

## Development

```bash
uv sync --all-extras --dev
make test
```

The tests don't touch your real Music library or your account.

Code comments and commit messages are in English. The DJ's prompts are in Chinese. Before changing them, please open an issue so we can talk it over, because a prompt change can't be verified by tests alone.

## Security issues

Please don't open a public issue. Use "Report a vulnerability" on the repo's Security page.
