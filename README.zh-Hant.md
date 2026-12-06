<p align="center">
  <img src="docs/assets/cover-commute.png" alt="早晨通勤電台的封面" width="170">
  <img src="docs/assets/cover-lunch.png" alt="午休電台的封面" width="170">
  <img src="docs/assets/cover-night.png" alt="深夜電台的封面" width="170">
</p>

<h1 align="center">Apple Music 個人電台</h1>

<p align="center">
  每天到了固定的時間，你自己的 Apple Music 裡就會出現今天的歌單。<br>
  選歌的是 Claude。它會看你聽了哪些歌、跳過哪些歌，還有今天的天氣和行程。
</p>

<p align="center">
  <a href="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml"><img src="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/Mornyep/apple-music-personal-radio/releases"><img src="https://img.shields.io/github/v/release/Mornyep/apple-music-personal-radio?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/macOS-only-blue" alt="macOS only">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"></a>
</p>

<p align="center">
  <a href="README.md">日本語</a> · <a href="README.zh-Hans.md">简体中文</a> · <a href="README.en.md">English</a> · 繁體中文 · <a href="README.ko.md">한국어</a>
</p>

---

Apple Music 的推薦不知道我今天要考試，也不知道外面在下雨。總覺得少了點什麼，所以我自己做了這個。

上面的封面是這個專案實際畫出來的（節目名稱和那句話是範例）。

> 我自己每天都在用，但它只在一台 Mac、一個帳號上跑過。安裝之前請先看[限制](#限制)。

## 一天的節目

| 時間 | 節目 | 這一期是什麼樣子 |
|---|---|---|
| 07:00 | 通勤 | 從剛起床也聽得下去的歌開始，讓人慢慢醒過來的 20 首 |
| 11:30 | 午休 | 混進幾首平常不太會聽的，共 15 首 |
| 21:30 | 深夜 | 配合睡前的時間，越來越安靜的 25 首 |
| 節日、換季、紀念日 | 特別放送 | 和這一天有關的 20 首 |

每個節目對應一張歌單。時間一到，裡面的歌就換成今天這一期，標題、那句話和封面也會一起換新。時間、曲數、說話的語氣都在設定檔裡改。想加一檔「健身」或拿掉午休，改幾行就好。

## 能做什麼

**選歌**

- 先根據播放次數、跳過、喜愛、最近聽過的歌列出候選，再由 Claude 挑選、排好順序
- 當天的天氣、節日和節氣、行事曆上的行程，它也會拿來參考
- 可以登記「此刻」：正在追的動畫、要去的演唱會、今天的考試。期間內每一期都會放幾首相關的歌，到期自動結束

**把關**

- DJ（Claude）手上只有唯讀工具，交出來的只是草稿
- 草稿由程式檢查：曲數、在你的地區能不能播、有沒有重複、有沒有你說過「別再放了」的歌
- 也可以設上限：最近 3 天播過的歌佔多少、沒聽過的歌佔多少、「此刻」的歌最多幾首
- 通過檢查的草稿，才由另一段程式寫進歌單，寫完再讀回來確認順序
- 連續兩次沒通過，就改用只照規則湊出來的代班節目，並通知你

**記住**

- 你是聽完還是跳過，會反映在下一期
- 跟 Claude 聊天時說「這首喜歡」「這個歌手不用再放了」，也會被記下來
- 電台加進資料庫的歌，一週沒聽、也沒加星號，就會自動清掉

**其他**

- 每期依天氣和日期畫一張封面
- 每週、每月的回顧
- 問 Claude「最近在聽什麼？」，或請它當場做一張歌單
- 從手機上的 Claude 連到家裡 Mac 上的電台（[選用設定](docs/zh-Hant/deploy.md)）

## 運作方式

```mermaid
flowchart LR
    A["「音樂」App<br>Apple Music 網頁版"] -->|播放、跳過| B[("本機的<br>SQLite 資料庫")]
    W["天氣、曆法、行事曆"] --> C
    B --> C["簡報"]
    C --> D["DJ（Claude）<br>唯讀"]
    D -->|草稿| E{"程式檢查"}
    E -->|重做| D
    E -->|通過| F["寫進歌單<br>讀回確認"]
    F --> A
```

全部都在你自己的 Mac 上執行，定時啟動用的是 launchd。

和 Apple Music 溝通的部分交給了 Eric Pheterson 的 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp)，這個儲存庫是在它上面加上電台的 fork。上游原本的說明在 [docs/upstream-README.md](docs/upstream-README.md)。

## 開始使用

需要：macOS、Python 3.11 以上、[uv](https://docs.astral.sh/uv/)、Apple Music 訂閱、已登入的 [Claude Code](https://claude.com/claude-code)。也可以不用 Claude Code，改用 OpenAI 的 Codex CLI，不過這條路還在試驗，沒有用真的 Codex 跑過。

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

最省事的是在瀏覽器裡設定。執行下面這條指令會打開一個頁面，照著頁面一步步來就行：選好設定，然後按按鈕。

```bash
.venv/bin/apple-music-radio setup
```

想自己一步步下指令的話，是這樣：

1. 先在 Safari 登入 music.apple.com，再執行：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 看一下狀態。第一次執行會產生設定檔 `~/Library/Application Support/apple-music-radio/config.toml`，打開它，把天氣的地點和節目時間改成你自己的。

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 匯入聽歌紀錄。

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 先試做一期。這個階段不會寫入你的帳號。

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 滿意了再正式上線。

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

第一次定時執行時，macOS 會詢問是否允許它控制「音樂」、讀取「行事曆」，請按「允許」。

不想用了，依序執行 `agent uninstall --name dj`、`agent uninstall --name tick`、`mode trial`。

## 設定

`config.toml` 大概長這樣。想讓 DJ 用繁體中文寫，就在最上面加上 `language`。

```toml
language = "zh-Hant"     # DJ 寫的標題、那句話和選歌理由用的語言

[weather]
enabled = true
name = "東京"
latitude = 35.68
longitude = 139.76

[themes.commute]
program = "早晨通勤電台"
refresh = "07:00"
tracks = 20
scene = "出門了，在通勤的路上。還有點睏，慢慢來。"
voice = "清爽、輕快、話不多。"
```

現成的範例放在 [`presets/`](presets/)。

## 一起讓口味預測更準

「猜你會不會喜歡這首歌」這一塊，目前還做得不好。在我自己的資料上，哪一種方法都贏不了單純看播放次數；遇到沒聽過的新歌，更是跟亂猜分不出差別。

所以我把這一塊做成可以替換的：

- 寫一個函式，就是一種口味方法
- 用 `apple-music-radio taste eval`，拿你自己的聽歌紀錄測它準不準
- 產出的報告只有數字，不含歌名，也不含歌手名，可以直接貼出來

不管你主要聽 J-POP、古典還是嘻哈，跟我聽的東西越不一樣，你的結果就越有幫助。怎麼寫請看[口味方法](docs/zh-Hant/taste.md)，怎麼提交請看[參與貢獻](docs/zh-Hant/CONTRIBUTING.md)。

## 限制

- **能好好用的只有 Mac。** 讀取播放和跳過次數、封面、行事曆、通知，都要靠 macOS。Windows 還在試驗：只用網頁版 Apple Music 的那套基礎已經放進來了（貼上登入資訊、用工作排程器定時執行、設定頁面）。因為拿不到跳過記錄，選歌的依據會比 Mac 上少。還沒有人在 Windows 上完整做出過一期，試過的人請開 Issue 告訴我。
- **會用到你的 Claude 額度。** 每期執行一到兩次。
- **用的是 Apple Music 網頁版的非公開 API。** 不需要開發者帳號，但它隨時可能失效，也可能不符合 Apple 的服務條款。要不要用由你決定。登入過期時會發通知。
- **它會改動你的帳號。** 正式上線後，它會改寫電台用的歌單、把歌加進資料庫、清掉你沒聽的歌。剛裝好時是試用模式，什麼都不寫入。
- **簡體中文以外的語言只做了一半。** `language = "zh-Hant"` 只會改變 DJ 寫的文字；代班節目、通知、封面上的星期和天氣還是簡體中文。其他語言也還沒用真正的 DJ 試過。節日和節氣用的是日本和中國的。
- **沒有發布到 PyPI。** PyPI 上的 `applemusic-mcp` 是上游的套件，裡面沒有電台。
- 雲端執行（`deploy/` 裡的兩個 cloud 資料夾）還在試驗，只做到產出草稿為止。

## 資料怎麼處理

資料全部在你自己的 Mac 上：一個 SQLite 資料庫、一個設定檔，登入資訊放在鑰匙圈裡。沒有我的伺服器，也不蒐集使用情況。

預設只有三樣東西會傳出去：對 Apple Music 的請求；交給 DJ 的簡報（口味概況和候選歌曲）；查天氣時的經緯度。行事曆只讀標題和時間，也可以關掉。如果你裝了從手機連回來的通道，經過它的內容 Cloudflare 也看得到。

## 文件

- [口味方法](docs/zh-Hant/taste.md)：怎麼寫、怎麼測、報告怎麼看
- [發現新歌](docs/zh-Hant/discovery.md)：資料庫外的歌從哪來、留沒留下、怎麼開啟 Last.fm
- [參與貢獻](docs/zh-Hant/CONTRIBUTING.md)
- [選用的部署](docs/zh-Hant/deploy.md)：從手機連回家裡的 Mac；雲端執行（試驗）
- 所有指令：`apple-music-radio --help`
- 開發：`uv sync --all-extras --dev`，然後 `make test`

## 授權

MIT（[LICENSE](LICENSE)）。用到和參考過的專案都列在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本專案與 Apple、Anthropic 無關。Apple Music 是 Apple Inc. 的商標。
