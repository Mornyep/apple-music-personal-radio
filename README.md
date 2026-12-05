# Apple Music 个人电台 · apple-music-radio

> A personal radio for Apple Music: at set times of day a headless Claude acts as the DJ,
> reads your own listening history, the weather, the calendar and what you are into right
> now, and publishes a fresh edition into a playlist in your account — checked by code
> before anything is written. Runs on your Mac; prompts and docs are in Chinese for now.

每天在固定的几个时刻，由一个无头的 Claude 当 DJ：读你自己的听歌记录、今天的天气和日历、你最近在意的事，选一期歌，写进你 Apple Music 账号里电台自己的歌单。写之前由代码把关，写之后读回核对。

它是 [epheterson/applemusic-mcp](https://github.com/epheterson/applemusic-mcp) 的一个分支：上游提供 Apple Music 的 MCP 服务器（资料库、歌单、曲库、播放），这里在上面加了“电台”这一层（`src/applemusic_mcp/radio/`）和一个收紧过的 MCP 入口（`apple-music-assistant`）。上游原本的说明在 [docs/upstream-README.md](docs/upstream-README.md)。

**现状：个人项目，作者自己每天在用，但只在作者的一台 Mac 和一个账号上跑过。** 请先读完下面的「限制」再决定要不要装。

## 它做什么

- **按时段出节目**。每个主题是一张固定歌单，每天换一期：默认有通勤（07:00）、午休（11:30）、深夜（21:30），以及只在节日、换季、纪念日出新一期的「特别放送」。主题可以在配置里增删、改时间、改曲数和语气。
- **DJ 只能读，不能写**。DJ 是 `claude -p` 启动的无头会话，只拿到五个只读工具（简报、资料库、搜索、曲目、自查），没有任何内置工具和写入工具。交稿后由代码检查，通过了才由另一段代码发布。
- **代码只管底线**。曲数、每首歌在你的地区确实能播、不重复、你说过不想听的不出现；以及你设了上限的三项：刚播过的歌、和「此刻」有关的歌、从没听过的新歌。不过关就退稿让 DJ 重做一次；两次都失败，由规则生成一期代班节目并通知你。其余（比如常被跳过的歌）只作为提醒交给 DJ 自己权衡。
- **发布可核对、可撤回**。只写该主题登记的那一张歌单；写之前存下歌单原样，写之后读回逐首比对顺序。
- **听了之后会改变下一期**。本机「音乐」的播放和跳过计数、网页端的最近播放和 Replay、你在聊天里说的“喜欢／别再放”，都进本地数据库，成为下一期的候选和排除依据。
- **新歌名额抽签**。新歌占比有上限（默认约五分之一，放在中段）；名额里除一首留给 DJ 外，其余从候选里均匀抽取并记下抽中概率，方便以后无偏地评估“新歌推得准不准”。
- **「此刻」**。你正在追的作品、参加的活动、今天的考试，可以登记为有期限的条目，期间每期给它几首歌，到期自动结束。每周还有一个只能搜索网页的“侦察员”替你找相关活动，找到的只是提议，你点头才算数。
- **封面**。每期按主题、日期、天气画一张封面，经本机「音乐」上传。
- **回顾与看板**。周／月回顾和一张本地 HTML 看板；每个数字都说明它基于哪种来源、覆盖了多少天。
- **带进资料库的歌会自己收拾**。因为电台歌单而进入资料库的歌有记录；下一期换掉后再留七天，没加星、也没回头听的会被移除（可先 `cleanup --dry-run` 看清单）。
- **在聊天里用**。`apple-music-assistant` 是一个 MCP 服务器，可以在 Claude 里问“我最近在听什么”、让它按场景现做一张新歌单、调整电台；也可以经 OAuth 和隧道从手机上的 Claude 连回家里的 Mac（见 [deploy/cloudflare/README.md](deploy/cloudflare/README.md)）。

## 限制（装之前请看）

- **需要 macOS**。采集播放计数、上传封面、读日历、定时任务（launchd）、从 Safari 取登录状态都依赖 Mac。Linux 上只验证过“只出草稿不发布”的影子运行。
- **需要 Apple Music 订阅**，以及装好并登录的 [Claude Code](https://claude.com/claude-code) 命令行（DJ 用它，消耗你自己的 Claude 额度；默认模型 `sonnet`，每期一到两次运行）。
- **走的是 Apple Music 网页端的非公开接口**（沿用上游的做法，不需要 Apple 开发者账号）。它随时可能失效，也可能不符合 Apple 的服务条款，风险自负。会话过期时电台会发一条系统通知，而不是悄悄停更。
- **提示词、默认配置、节目文案是中文的**；节气、节日按日本的日历日和中日两地的节日计算（`almanac.py`）。别的语言和地区目前要自己改 `dj.py`、`brief.py`、`almanac.py`。
- **会改你的账号**：live 模式下会改写电台自己的歌单，会把歌加入资料库，清理规则会把电台带进来的歌移出资料库。默认是 trial 模式，什么都不写。
- 封面场景原型（`experiments/cover_lab/`）和云端运行（`deploy/cloud/`、`deploy/cloudflare-cron/`、`.github/workflows/radio-tick.yml`）是**实验性的**：云端目前只做到影子运行，没有接管发布。
- 没有打包发布到 PyPI。PyPI 上的 `applemusic-mcp` 是上游的包，不含电台。

## 安装和第一期

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync            # 需要 Python 3.11 以上。或：python -m venv .venv && .venv/bin/pip install -e .
```

1. 在 Safari 里打开 music.apple.com 并登录，然后读取会话（令牌存进钥匙串）：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 看看各层的状态。第一次运行会在 `~/Library/Application Support/apple-music-radio/` 生成 `config.toml`，在里面改天气的城市和经纬度、各主题的时间与语气：

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 采集一次，并把网页端能读到的历史拉下来：

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 在 trial 模式下出一期看看（只存在本地，不改账号）：

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 满意之后再上线：建好受管歌单，切到 live，装上两个定时任务（数据采集和 DJ）。

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

撤掉：`agent uninstall --name dj`、`agent uninstall --name tick`，再 `mode trial`。全部命令见 `apple-music-radio --help` 和 [`radio/cli.py`](src/applemusic_mcp/radio/cli.py) 开头。

第一次由 launchd 运行时，macOS 会问是否允许 Python 控制「音乐」和读取「日历」，需要你点允许。

## 数据放在哪

- 全部在本机：`~/Library/Application Support/apple-music-radio/`（SQLite 数据库和 `config.toml`，目录权限 0700），令牌在系统钥匙串。配置文件里没有密钥。
- 往外发的只有三样：对 Apple Music 的请求；DJ 运行时交给 Claude 的简报（你的口味概况和候选歌单，约两三万字）；天气查询（Open-Meteo，只带经纬度）。日历只读标题和起止时间，可在配置里关掉。
- 没有统计、没有账号系统、没有作者的服务器。
- 如果你要试云端运行：加密快照必须推到你自己的**私有**仓库（`RADIO_DATA_REMOTE`），不要推到公开仓库的分支上。

## 结构

```
src/applemusic_mcp/            上游 MCP 服务器（基本未动）
src/applemusic_mcp/safe_server.py   收紧的 MCP 入口 apple-music-assistant
src/applemusic_mcp/radio/      电台
  local / websync / importer   采集：Music.app 计数、网页端、Apple 隐私导出
  pool / brief                 候选池与给 DJ 的简报
  dj / dj_server / rules       无头 DJ、它的只读工具、交稿检查
  editions / writer / cleanup  唯一的发布路径、唯一改账号的代码、清理
  focus / scout / feedback     此刻、侦察员、反馈
  cover / cover_plan           封面
  review / insights / dashboard  回顾、问答、看板
  remote / remote_auth         远程入口（OAuth，仅监听 127.0.0.1）
tests/                         测试（radio 部分为 tests/test_radio_*.py）
deploy/                        可选：隧道中继、云端定时（实验性）
```

## 开发

```bash
uv sync --all-extras --dev
uv run pytest tests/ -q
```

默认的测试不碰真实的「音乐」资料库和账号。

## 致谢与许可

- 基于 Eric Pheterson 的 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp)（MIT），分支点和参考过的其他项目见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- MIT 许可，见 [LICENSE](LICENSE)。
- 与 Apple、Anthropic 无关，也未获其认可。Apple Music 是 Apple Inc. 的商标。
