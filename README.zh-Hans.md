<p align="center">
  <img src="docs/assets/cover-commute.png" alt="早晨通勤电台的封面" width="170">
  <img src="docs/assets/cover-lunch.png" alt="午休电台的封面" width="170">
  <img src="docs/assets/cover-night.png" alt="深夜电台的封面" width="170">
</p>

<h1 align="center">Apple Music 个人电台</h1>

<p align="center">
  每天到了固定的时间，你自己的 Apple Music 里就会换上今天的歌单。<br>
  歌是 Claude 选的。它看你听了什么、跳过了什么，再看今天的天气和日程。
</p>

<p align="center">
  <a href="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml"><img src="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/Mornyep/apple-music-personal-radio/releases"><img src="https://img.shields.io/github/v/release/Mornyep/apple-music-personal-radio?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/macOS-only-blue" alt="macOS only">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"></a>
</p>

<p align="center">
  <a href="README.md">日本語</a> · 简体中文 · <a href="README.en.md">English</a> · <a href="README.zh-Hant.md">繁體中文</a> · <a href="README.ko.md">한국어</a>
</p>

---

Apple Music 的推荐不知道我今天要考试，也不知道外面在下雨。总觉得差了点什么，我就自己做了这个。

上面几张封面是这个项目真画出来的（节目名和那句话是样例）。

> 我自己每天都在用，但它只在一台 Mac、一个账号上跑过。装之前请先看[限制](#限制)。

## 一天的节目

| 时间 | 节目 | 这一期大概是这样 |
|---|---|---|
| 07:00 | 通勤 | 从刚睡醒也听得进去的歌开始，一点点把人叫醒，20 首 |
| 11:30 | 午休 | 掺几首平时不怎么听的，15 首 |
| 21:30 | 深夜 | 跟着睡前的时间走，越放越安静，25 首 |
| 节日、换季、纪念日 | 特别放送 | 跟这一天有关的 20 首 |

一个节目对应一张歌单。到点以后，里面的歌换成今天这一期，标题、那句话和封面也跟着换。时间、曲数、说话的口气都在配置文件里改。想加一档"健身"，或者把午休删掉，也就几行的事。

## 能做什么

**选歌**

- 先按播放次数、跳过、喜爱和最近听过的歌圈出候选，再由 Claude 挑出来排好顺序
- 当天的天气、节日和节气、日历上的安排，它也会参考
- 可以登记"此刻"：在追的番、要去的演唱会、今天的考试。有效期内每一期都放几首相关的，到期自己结束

**把关**

- DJ（Claude）手里只有只读工具，交出来的只是草稿
- 草稿由代码检查：曲数，在你的地区能不能播，有没有重复，有没有你说过"别再放了"的歌
- 还能设上限：最近 3 天播过的歌占多少，没听过的歌占多少，"此刻"的歌最多几首
- 检查通过的草稿，才由另一段代码写进歌单，写完再读回来核对顺序
- 连着两次没通过，就拿只靠规则凑出来的代班节目顶上，并通知你

**记住**

- 你是听完了还是跳过了，会反映到下一期
- 跟 Claude 聊天时说一句"这首喜欢""这个歌手不用再放了"，它也会记下来
- 电台加进资料库的歌，一周没听、也没加星，就自动清掉

**其他**

- 每期一张按天气和日期画的封面
- 每周、每月的回顾
- 问 Claude"最近在听什么？"，或者让它当场做一张歌单
- 在手机上的 Claude 里连回家里 Mac 上的电台（[可选设置](docs/zh-Hans/deploy.md)）

## 它怎么工作

```mermaid
flowchart LR
    A["「音乐」App<br>Apple Music 网页版"] -->|播放、跳过| B[("本机<br>数据库")]
    W["天气、历法、日历"] --> C
    B --> C["简报"]
    C --> D["DJ（Claude）<br>只读"]
    D -->|草稿| E{"代码检查"}
    E -->|重做| D
    E -->|通过| F["写进歌单<br>读回核对"]
    F --> A
```

全部在你自己的 Mac 上跑，定时启动靠 launchd。

跟 Apple Music 打交道的部分交给了 Eric Pheterson 的 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp)，这个仓库是在它上面加了电台的 fork。上游原来的说明在 [docs/upstream-README.md](docs/upstream-README.md)。

## 开始使用

需要：macOS、Python 3.11 以上、[uv](https://docs.astral.sh/uv/)、Apple Music 订阅、已经登录的 [Claude Code](https://claude.com/claude-code)。也可以不用 Claude Code，改用 OpenAI 的 Codex CLI，不过这条路还在试验，没有用真的 Codex 跑过。

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

最省事的是在浏览器里设置。运行下面这条命令会打开一个页面，照着页面一步步来就行：选好设置，然后按按钮。

```bash
.venv/bin/apple-music-radio setup
```

想自己一步步敲命令的话，是这样：

1. 先在 Safari 里登录 music.apple.com，然后：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 看一眼状态。第一次运行会生成配置文件 `~/Library/Application Support/apple-music-radio/config.toml`，打开它，把天气的地点和节目时间改成你自己的。

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 把听歌记录读进来。

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 先试做一期。这一步不会往你的账号里写任何东西。

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 满意了再正式上线。

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

第一次定时运行时，macOS 会问要不要允许它控制「音乐」、读取「日历」，点允许。

不想用了，依次运行 `agent uninstall --name dj`、`agent uninstall --name tick`、`mode trial`。

## 配置

`config.toml` 长这样。不写 `language` 就是简体中文；想让 DJ 用别的语言写，在最上面加一行，例如 `language = "ja"`。

```toml
[weather]
enabled = true
name = "东京"
latitude = 35.68
longitude = 139.76

[themes.commute]
program = "通勤电台"
refresh = "07:00"
tracks = 20
scene = "早上出门、通勤路上。人刚醒，需要一点一点提起精神。"
voice = "清醒、轻快、话不多。"
```

现成的例子放在 [`presets/`](presets/) 里。

## 一起把口味猜得更准

"你会不会喜欢这首歌"，这件事我还没猜好。在我自己的数据上，哪种办法都比不过最简单的看播放次数；碰到没听过的新歌，跟瞎猜几乎分不出来。

所以我把这一块做成了可以换掉的：

- 写一个函数，就是一种口味方法
- 用 `apple-music-radio taste eval`，在你自己的听歌记录上测它准不准
- 测出来的报告只有数字，没有歌名，也没有歌手名，可以直接贴出来

主要听 J-POP 的、听古典的、听嘻哈的，你听的东西跟我越不一样，你的结果就越帮得上忙。怎么写见[口味方法](docs/zh-Hans/taste.md)，怎么交见[参与贡献](docs/zh-Hans/CONTRIBUTING.md)。

## 限制

- **能好好用的只有 Mac。** 读播放和跳过次数、封面、日历、通知，都靠 macOS。Windows 还在试验：只用网页版 Apple Music 的那套底子已经放进来了（粘贴登录信息、用任务计划程序定时运行、设置页面）。因为拿不到跳过记录，选歌的依据会比 Mac 上少。还没有人在 Windows 上完整做出过一期，试过的人请开 Issue 告诉我。
- **会用掉你的 Claude 额度。** 每期跑一到两次。
- **用的是 Apple Music 网页版的非公开接口。** 不需要开发者账号，但它随时可能失效，也可能不符合 Apple 的服务条款。用不用你自己决定。登录过期时会发通知。
- **它会改你的账号。** 正式上线后，它会改写电台用的歌单，把歌加进资料库，再把你没听的歌清出去。刚装好时是试运行模式，什么都不写。
- **别的语言只做了一半。** 写上 `language = "ja"`，DJ 写的文字会变成日语，但变的也只有这部分：代班节目、通知、封面上的星期和天气还是简体中文。别的语言也还没用真的 DJ 试过。节日和节气用的是日本和中国的。
- **没有发布到 PyPI。** PyPI 上的 `applemusic-mcp` 是上游的包，里面没有电台。
- 云端运行（`deploy/` 里的两个 cloud 目录）还在试验，只做到出草稿为止。

## 你的数据

数据都在你自己的 Mac 上：一个 SQLite 数据库，一个配置文件，登录信息在钥匙串里。没有我的服务器，也不收集使用情况。

默认会发出去的只有三样：发给 Apple Music 的请求；交给 DJ 的简报（口味概况和候选歌）；查天气用的经纬度。日历只读标题和时间，也可以关掉。如果你装了从手机连回家的隧道，经过它的内容 Cloudflare 也看得到。

## 文档

- [口味方法](docs/zh-Hans/taste.md)：怎么写，怎么测，报告怎么看
- [发现新歌](docs/zh-Hans/discovery.md)：库外的歌从哪来、留没留下、怎么开 Last.fm
- [参与贡献](docs/zh-Hans/CONTRIBUTING.md)
- [可选的部署](docs/zh-Hans/deploy.md)：从手机连回家里的 Mac；云端运行（试验）
- 全部命令：`apple-music-radio --help`
- 开发：`uv sync --all-extras --dev`，然后 `make test`

## 许可

MIT（[LICENSE](LICENSE)）。用到和参考过的项目都列在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目与 Apple、Anthropic 无关。Apple Music 是 Apple Inc. 的商标。
