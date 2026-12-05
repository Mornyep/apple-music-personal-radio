# 選用的部署

[日本語](../ja/deploy.md) · [简体中文](../zh-Hans/deploy.md) · [English](../en/deploy.md) · 繁體中文 · [한국어](../ko/deploy.md)

這裡的東西都不是必要的。電台本身只靠你的 Mac 就能跑。

| 資料夾 | 用途 | 狀態 |
|---|---|---|
| `deploy/remote-tunnel/` | 讓手機或網頁上的 Claude 連回家裡 Mac 上的電台 | 可用 |
| `deploy/cloud-cron/` | 用 Cloudflare 的排程準時叫醒 GitHub Actions | 試驗 |
| `deploy/cloud-snapshot/` | 把加密後的資料庫快照推到你的私人儲存庫，讓雲端產出草稿 | 試驗 |

## 從手機連回家裡的 Mac

設定好之後，你可以在手機上的 Claude 裡問電台「今天放了什麼」、說「這首別再放了」、請它當場做一張歌單。Mac 必須開著。

沒有自己的網域也能做，路線是這樣：

```
Claude ──HTTPS──▶ 你的 Worker（只轉發）──▶ Cloudflare Tunnel ──▶ 家裡 Mac 的 127.0.0.1:8765
```

登入驗證全在你的 Mac 上，Worker 不儲存任何東西。但要知道：**Cloudflare 看得到經過的內容**，包括你的聽歌資料。Apple Music 的登入資訊不走這條路。另外，這裡用到的 Workers VPC 還是 Cloudflare 的測試版功能，以後收不收費他們還沒說。

### 建立

需要一個 Cloudflare 帳號和已經登入的 `wrangler`。下面的步驟會在你的帳號裡建立三樣東西。

1. 建立通道：`wrangler tunnel create <通道名稱>`
2. 建立 VPC 服務：
   `wrangler vpc service create <服務名稱> --type http --tunnel-id <通道 UUID> --ipv4 127.0.0.1 --http-port 8765`
3. 把 `deploy/remote-tunnel/wrangler.jsonc` 裡的兩個預留位置換成你的 Worker 名稱和服務 ID，另存成 `wrangler.local.jsonc`（這個檔案不會進 git），然後部署：
   `wrangler deploy -c wrangler.local.jsonc`
4. 回到 Mac：
   - 在 `config.toml` 裡加一節 `[remote]`，寫上 `public_url = "https://<Worker 名稱>.<帳號>.workers.dev"`
   - 把通道權杖存進鑰匙圈：`<輸出權杖的指令> | apple-music-radio remote tunnel-token`（從標準輸入讀取，不會顯示在螢幕上）
   - 安裝兩個常駐任務：`apple-music-radio agent install --name remote` 和 `apple-music-radio agent install --name tunnel`
5. 在 Claude 裡把這個網址加成連接器，依提示輸入配對碼。配對碼用 `apple-music-radio remote pair` 取得。

### 撤除

```bash
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <服務 ID>
wrangler tunnel delete <通道名稱>
```

再把 `config.toml` 裡的 `[remote]` 刪掉。

## 雲端執行（試驗）

目標是 Mac 沒開機也能出節目。目前只做到一半：GitHub Actions 能拿到 Mac 最近一次的快照，讓真正的 DJ 出一份草稿，存起來做比較。**它不會發布任何東西**，往你帳號裡寫歌單的仍然只有你的 Mac。

還有兩件事沒解決：封面只能由 Mac 上的「音樂」上傳；農曆節日是靠 macOS 算的，Linux 上沒有。

### 只能用私人儲存庫

快照有加密，但它仍然是你的聽歌紀錄。

- 自己建一個**私人**儲存庫，把這份程式碼推一份過去。不要用 GitHub 的 fork：公開儲存庫的 fork 一定是公開的。
- 執行 `push-bundle.sh` 之前，把環境變數 `RADIO_DATA_REMOTE` 設成那個私人儲存庫的網址。沒設定的話，腳本會直接拒絕執行。
- `deploy/cloud-cron/wrangler.jsonc` 裡的 `GITHUB_REPO` 也指向同一個私人儲存庫。三個金鑰（`RADIO_DB_KEY`、`APPLEMUSIC_USER_TOKEN`、`CLAUDE_CODE_OAUTH_TOKEN`）存在那個儲存庫的 Secrets 裡。

各個檔案具體做什麼，請看 [deploy/README.md](../../deploy/README.md)（英文）。
