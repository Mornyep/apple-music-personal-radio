# 可选的部署

[日本語](../ja/deploy.md) · 简体中文 · [English](../en/deploy.md) · [繁體中文](../zh-Hant/deploy.md) · [한국어](../ko/deploy.md)

这里的东西都不是必需的。电台本身只靠你的 Mac 就能跑。

| 目录 | 用来做什么 | 状态 |
|---|---|---|
| `deploy/remote-tunnel/` | 让手机或网页上的 Claude 连回家里 Mac 上的电台 | 能用 |
| `deploy/cloud-cron/` | 用 Cloudflare 的定时器按点叫醒 GitHub Actions | 试验 |
| `deploy/cloud-snapshot/` | 把加密后的数据库快照推到你的私有仓库，供云端出草稿 | 试验 |

## 从手机连回家里的 Mac

装好之后，你可以在手机上的 Claude 里问电台"今天放了什么"、说"这首别再放了"、让它现做一张歌单。Mac 得开着。

没有自己的域名也能做，路线是这样的：

```
Claude ──HTTPS──▶ 你的 Worker（只转发）──▶ Cloudflare Tunnel ──▶ 家里 Mac 的 127.0.0.1:8765
```

登录验证全在你的 Mac 上，Worker 不保存任何东西。但要知道：**Cloudflare 能看到经过的内容**，包括你的听歌数据。Apple Music 的登录信息不走这条路。另外，这里用到的 Workers VPC 还是 Cloudflare 的测试功能，以后收不收费他们还没说。

### 建立

需要一个 Cloudflare 账号和已经登录的 `wrangler`。下面会在你的账号里新建三样东西。

1. 建隧道：`wrangler tunnel create <隧道名>`
2. 建 VPC 服务：
   `wrangler vpc service create <服务名> --type http --tunnel-id <隧道 UUID> --ipv4 127.0.0.1 --http-port 8765`
3. 把 `deploy/remote-tunnel/wrangler.jsonc` 里的两个占位符换成你的 Worker 名和服务 ID，另存为 `wrangler.local.jsonc`（这个文件不会进 git），然后部署：
   `wrangler deploy -c wrangler.local.jsonc`
4. 回到 Mac：
   - 在 `config.toml` 里加一节 `[remote]`，写上 `public_url = "https://<Worker 名>.<账号>.workers.dev"`
   - 把隧道令牌存进钥匙串：`<输出令牌的命令> | apple-music-radio remote tunnel-token`（从标准输入读，不显示在屏幕上）
   - 装两个常驻任务：`apple-music-radio agent install --name remote` 和 `apple-music-radio agent install --name tunnel`
5. 在 Claude 里添加这个地址作为连接器，按提示输入配对码。配对码用 `apple-music-radio remote pair` 取。

### 撤掉

```bash
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <服务 ID>
wrangler tunnel delete <隧道名>
```

再把 `config.toml` 里的 `[remote]` 删掉。

## 云端运行（试验）

目标是 Mac 不开机也能出节目。现在只做到一半：GitHub Actions 能拿 Mac 最近一次的快照，让真的 DJ 出一份草稿，存起来供对比。**它不发布任何东西**，往你账号里写歌单的仍然只有你的 Mac。

还有两件事没解决：封面只能由 Mac 上的「音乐」上传；农历节日是靠 macOS 算的，Linux 上没有。

### 只能用私有仓库

快照是加密的，但它仍然是你的听歌记录。

- 自己建一个**私有**仓库，把这份代码推一份过去。不要用 GitHub 的 fork：公开仓库的 fork 一定是公开的。
- 运行 `push-bundle.sh` 前，把环境变量 `RADIO_DATA_REMOTE` 设成那个私有仓库的地址。没设的话脚本会直接拒绝运行。
- `deploy/cloud-cron/wrangler.jsonc` 里的 `GITHUB_REPO` 也指向同一个私有仓库。三个密钥（`RADIO_DB_KEY`、`APPLEMUSIC_USER_TOKEN`、`CLAUDE_CODE_OAUTH_TOKEN`）存在那个仓库的 Secrets 里。

各个文件具体做什么，见 [deploy/README.md](../../deploy/README.md)（英文）。
