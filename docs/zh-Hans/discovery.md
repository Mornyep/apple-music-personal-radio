# 发现新歌

电台每期会放几首不在你资料库里的歌。这一页讲它们从哪来、怎么看它们的下场，以及怎么打开一条可选的新来路。

## 来路

每首库外的歌都记着自己是从哪条路来的：

| 名字 | 是什么 |
|---|---|
| `latest_release` | 你常听的歌手刚出的作品 |
| `artist_top` | 你常听的歌手的热门歌里，你还没收的 |
| `similar_artist` | 曲库认为相近的歌手的热门歌 |
| `lastfm_similar` | Last.fm 上，喜欢你某首歌的人也常听的歌（可选，默认关） |
| `dj_search` | DJ 自己想到并在曲库里查到的 |
| `unknown` | 较早的节目，当时没记 |

## 看结果

```bash
.venv/bin/apple-music-radio discovery report
```

它只读数据库，不联网。报告里只有来路的名字和数字，没有歌名、歌手和日期，可以直接贴出来。

每条来路有两组数：

- **听了**（`heard` / `answered`）：节目在播时，你顺着听下来的那一段里，这首歌听了还是跳过了。和 `taste eval` 用的是同一个标准。
- **留下来**（`kept` / `settled`）：节目换掉之后的 30 天里，你又播了它至少两次，或者给它点了星。听一遍不费力，这一项才说明它对你的胃口。

要等 30 天过完才算数（`settled`）。没到的归在 `still_watched` 里，`kept_so_far` 是其中已经留下来的。某一项不到 5 首时不给比例，只给个数。

## 打开 Last.fm 这条路

**它会往外发东西，所以默认是关的。** 打开之后，每天会把你喜欢的几首歌的**歌名和歌手名**发给 Last.fm，问它"听这首的人还听什么"。除此之外什么都不发：不发听歌记录，不发账号，不发任何 id。

打开的办法：

1. 在 <https://www.last.fm/api/account/create> 申请一个 API key（需要 Last.fm 账号）。
2. 把这个 key 单独存成一个文件，文件名 `lastfm.key`，放在电台的数据文件夹里（macOS 是 `~/Library/Application Support/apple-music-radio/`）。

```bash
chmod 600 ~/Library/Application\ Support/apple-music-radio/lastfm.key
```

删掉这个文件就关了。也可以改用环境变量 `APPLEMUSIC_RADIO_LASTFM_KEY`。

打开之后，库外的名额里最多四分之一留给这条路。

已知的短处：Last.fm 常把日文歌名和歌手名写成罗马字，而曲库里是日文，这时就对不上。每次运行会记下有多少首没对上（`unmatched`）。**这条路我自己还没有接上真的 Last.fm 跑过**，欢迎试了之后告诉我结果。
