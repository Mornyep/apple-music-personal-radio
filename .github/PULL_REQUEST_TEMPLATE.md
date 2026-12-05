<!-- 中文 / 日本語 / 한국어 / English are all fine. -->

## What this changes


## How I checked it

<!-- `make test`, and for a taste method: the output of
     `apple-music-radio taste eval --methods yours,play_count --out report.json` -->

- [ ] No listening data in this PR (no database, no exports, no logs with song names).
      A `taste eval` report is fine: it holds numbers only.
- [ ] For a taste method: it reads only its arguments (no files, no network, no new dependencies).
