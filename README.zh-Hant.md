# Apple Music 個人電台

[English](README.md) · [简体中文](README.zh-Hans.md) · 繁體中文 · [日本語](README.ja.md) · [한국어](README.ko.md)

每天到了固定的時間，它會幫你做一期歌單，放進你自己的 Apple Music 帳號。通勤一期，午休一期，睡前一期，遇到節日再多一期。

負責選歌的是 Claude。它會先看你最近聽了什麼、跳過了什麼、今天天氣怎樣、行事曆上有什麼事，然後挑歌、排順序、下個標題、寫一兩句開場白。打開手機上的「音樂」，歌單已經換好了。

我會做這個，是因為 Apple Music 內建的推薦不知道我今天要考試，也不知道外面在下雨。我自己用了一個多月，現在把它公開出來。它只在我的一台 Mac、一個帳號上跑過，安裝之前請先看[限制](#限制)。

這個專案是建立在 Eric Pheterson 的 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp) 之上。那邊負責跟 Apple Music 溝通，這邊加上了電台。上游的說明保留在 [docs/upstream-README.md](docs/upstream-README.md)。

## 它怎麼運作

**每個節目是一張固定的歌單，每天換一期。** 預設有通勤（07:00）、午休（11:30）、深夜（21:30），還有只在節日、換季和紀念日才出新一期的「特別放送」。時間、曲數、語氣都寫在一個設定檔裡，想加一檔「健身」或拿掉午休，改幾行就好。

**DJ 只能看，不能改。** Claude 拿到的全是唯讀工具。它交上來的是一份草稿，由程式檢查：曲數對不對、每首歌在你的地區能不能播、有沒有重複、有沒有你說過不想聽的。檢查通過了，才由另一段程式把它寫進歌單，寫完再讀回來核對一次順序。

**你可以訂幾條硬規則。** 最近三天播過的歌最多佔多少、沒聽過的新歌最多佔多少、跟「此刻」有關的歌最多幾首。草稿超過了就退回去重做；兩次都不行，程式會自己照規則湊一期頂上，並通知你。

**它會記住你的反應。** 播放和跳過的次數、你在聊天裡說的「這首喜歡」「這個歌手別再放了」，都會影響下一期。

**「此刻」。** 這週在追的動畫、要去的演唱會、今天的考試，告訴它，它就會在這段期間的每一期裡放幾首相關的歌，時間到了自己停。

其他還有：每期一張依天氣和日期畫的封面；每週和每月的回顧；電台帶進資料庫的歌，過了一週你沒再聽、也沒加星號，就會自己清掉；在 Claude 裡直接問「我最近在聽什麼」，或請它當場做一張歌單。

## 限制

- **只能在 Mac 上用。** 讀取播放次數、上傳封面、讀取行事曆、定時執行，都要靠 macOS。
- **需要 Apple Music 訂閱和 [Claude Code](https://claude.com/claude-code)。** DJ 用的是你自己的 Claude 額度，每期跑一兩次。
- **用的是 Apple Music 網頁版的非公開 API。** 不需要開發者帳號，但它隨時可能失效，也可能不符合 Apple 的服務條款。要不要用由你決定。登入過期時它會發通知，不會默默停止更新。
- **它會改動你的帳號。** 正式上線後，它會改寫電台自己的歌單、把歌加進資料庫，也會把它帶進來、你沒再聽的歌清出去。剛裝好時是試用模式，什麼都不寫入。
- **中文以外的語言只做了一半。** 在設定檔裡寫 `language = "ja"`，DJ 就會用日文寫標題和開場白；但代班節目、系統通知、封面上的星期和天氣還是中文。節氣和節日是照日本和中國的來算。
- 沒有發布到 PyPI。PyPI 上的 `applemusic-mcp` 是上游的套件，裡面沒有電台。
- 雲端執行（`deploy/` 裡的兩個 cloud 資料夾）還在試驗，目前只能產出草稿，不能發布。

## 安裝

需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

1. 在 Safari 裡登入 music.apple.com，然後執行：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 看一下狀態。第一次執行會產生設定檔 `~/Library/Application Support/apple-music-radio/config.toml`，打開它，把天氣改成你的城市，把節目時間改成符合你的作息。

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 把聽歌紀錄讀進來：

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 試做一期。這一步不會改動你的帳號：

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 滿意了再上線：

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

第一次定時執行時，macOS 會問要不要允許它控制「音樂」、讀取「行事曆」，按「允許」。

不想用了：`agent uninstall --name dj`、`agent uninstall --name tick`，再 `mode trial`。

## 你的資料

全都在你自己的 Mac 上：一個 SQLite 資料庫和一個設定檔，登入資訊放在系統的鑰匙圈裡。沒有我的伺服器，也沒有統計。

預設情況下，會傳出去的只有三樣：對 Apple Music 的請求；DJ 工作時交給 Claude 的簡報，裡面有你的口味概況和候選歌曲清單；查天氣時的經緯度。行事曆只讀標題和時間，可以關掉。如果你另外裝了「從手機連回家裡」的通道，經過它的內容 Cloudflare 也看得到。

## 一起來調口味

怎麼判斷「這首歌你會不會喜歡」，這件事我還沒做好。尤其是沒聽過的新歌，目前所有辦法都跟亂猜差不多。

所以我把這一塊做成可以隨意替換的：寫一個函式就是一種評分方法，一個指令就能在你自己的聽歌紀錄上測它準不準。測出來的報告只有數字，沒有歌名，可以放心貼出來。

如果你聽的東西跟我很不一樣，你的結果對這個專案特別有用。怎麼寫、怎麼測、怎麼提交，請看[口味方法](docs/zh-Hant/taste.md)和[參與貢獻](docs/zh-Hant/CONTRIBUTING.md)。

## 更多

- [選用的部署](docs/zh-Hant/deploy.md)：從手機連回家裡的 Mac；雲端執行（試驗）
- 所有指令：`apple-music-radio --help`
- 開發：`uv sync --all-extras --dev`，然後 `make test`

## 授權

MIT，見 [LICENSE](LICENSE)。用到和參考過的專案見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本專案與 Apple、Anthropic 無關。Apple Music 是 Apple Inc. 的商標。
