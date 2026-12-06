# 發現新歌

電台每期會放幾首不在你資料庫裡的歌。這一頁說明它們從哪來、怎麼看它們後來怎麼樣，以及怎麼開啟一條可選的新來源。

## 來源

每首資料庫外的歌都記著自己是從哪條路來的：

| 名稱 | 是什麼 |
|---|---|
| `latest_release` | 你常聽的歌手剛發行的作品 |
| `artist_top` | 你常聽的歌手的熱門歌裡，你還沒收的 |
| `similar_artist` | 曲庫認為相近的歌手的熱門歌 |
| `lastfm_similar` | Last.fm 上，喜歡你某首歌的人也常聽的歌（可選，預設關閉） |
| `dj_search` | DJ 自己想到並在曲庫裡查到的 |
| `unknown` | 較早的節目，當時沒有記錄 |

## 看結果

```bash
.venv/bin/apple-music-radio discovery report
```

它只讀資料庫，不連網。報告裡只有來源的名稱和數字，沒有歌名、歌手和日期，可以直接貼出來。

每條來源有兩組數字：

- **聽了**（`heard` / `answered`）：節目播出期間，你順著聽下來的那一段裡，這首歌是聽了還是跳過了。和 `taste eval` 用的是同一個標準。
- **留下來**（`kept` / `settled`）：節目換掉之後的 30 天裡，你又播了它至少兩次，或者把它標為喜愛。聽一遍不費力，這一項才說明它合你的口味。

要等 30 天過完才算數（`settled`）。還沒到的歸在 `still_watched` 裡，`kept_so_far` 是其中已經留下來的。某一項不到 5 首時不給比例，只給數量。

## 開啟 Last.fm 這條來源

**它會往外傳送資料，所以預設是關閉的。** 開啟之後，每天會把你喜愛的幾首歌的**歌名和歌手名**傳給 Last.fm，問它「聽這首的人還聽什麼」。除此之外什麼都不傳：不傳聆聽記錄，不傳帳號，不傳任何 id。

開啟的方法：

1. 在 <https://www.last.fm/api/account/create> 申請一個 API key（需要 Last.fm 帳號）。
2. 把這個 key 單獨存成一個檔案，檔名 `lastfm.key`，放在電台的資料夾裡（macOS 是 `~/Library/Application Support/apple-music-radio/`）。

```bash
chmod 600 ~/Library/Application\ Support/apple-music-radio/lastfm.key
```

刪掉這個檔案就關閉了。也可以改用環境變數 `APPLEMUSIC_RADIO_LASTFM_KEY`。

開啟之後，資料庫外的名額裡最多四分之一留給這條來源。

已知的弱點：Last.fm 常把日文歌名和歌手名寫成羅馬字，而曲庫裡是日文，這時就對不上。每次執行會記下有多少首沒對上（`unmatched`）。**這條來源我自己還沒有接上真的 Last.fm 跑過**，歡迎試過之後告訴我結果。
