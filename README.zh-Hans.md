# Apple Music 个人电台

[English](README.md) · 简体中文 · [繁體中文](README.zh-Hant.md) · [日本語](README.ja.md) · [한국어](README.ko.md)

每天到了固定的时间，它替你做一期歌单，放进你自己的 Apple Music 账号里。通勤一期，午休一期，睡前一期，过节再加一期。

选歌的是 Claude。它会先看你最近听了什么、跳过了什么、今天什么天气、日历上有什么事，然后挑歌、排顺序、起个标题、写一两句开场白。打开手机上的「音乐」，歌单已经换好了。

我做它是因为 Apple Music 自带的推荐不知道我今天要考试，也不知道外面在下雨。我自己用了一个多月，现在把它放出来。它只在我的一台 Mac、一个账号上跑过，装之前请先看[限制](#限制)。

这个项目建在 Eric Pheterson 的 [applemusic-mcp](https://github.com/epheterson/applemusic-mcp) 之上。那边负责跟 Apple Music 打交道，这边加了电台。上游的说明留在 [docs/upstream-README.md](docs/upstream-README.md)。

## 它怎么工作

**每个节目是一张固定的歌单，每天换一期。** 默认有通勤（07:00）、午休（11:30）、深夜（21:30）和只在节日、换季和纪念日出新一期的特别放送。时间、曲数、语气都写在一个配置文件里，想加一档"健身"或者删掉午休，改几行就行。

**DJ 只能看，不能改。** Claude 拿到的全是只读工具。它交上来的是一份草稿，由程序检查：曲数对不对，每首歌在你的地区能不能播，有没有重复，有没有你说过不想听的。检查过了，才由另一段代码写进歌单，写完再读回来核对一遍顺序。

**你可以定几条硬规矩。** 最近三天播过的歌最多占多少，没听过的新歌最多占多少，跟"此刻"有关的歌最多几首。草稿超了就退回去重做；两次都不行，程序自己按规则凑一期顶上，并通知你。

**它会记住你的反应。** 播放和跳过的次数、你在聊天里说的"这首喜欢""这个歌手别再放了"，都会影响下一期。

**"此刻"。** 这周在追的番、要去的演唱会、今天的考试，告诉它，它会在这段时间的每一期里放几首相关的歌，到期自己停。

其余的：每期一张按天气和日期画的封面；每周和每月的回顾；电台带进资料库的歌，过一周你没再听、也没加星，就自己清掉；在 Claude 里直接问"我最近在听什么"或者让它现做一张歌单。

## 限制

- **只能在 Mac 上用。** 读播放次数、传封面、读日历、定时运行，都靠 macOS。
- **要有 Apple Music 订阅和 [Claude Code](https://claude.com/claude-code)。** DJ 用的是你自己的 Claude 额度，每期跑一两次。
- **用的是 Apple Music 网页版的非公开接口。** 不需要开发者账号，但它随时可能失效，也可能不符合 Apple 的服务条款。用不用你自己决定。登录过期时它会发通知，不会悄悄停更。
- **它会改你的账号。** 上线后会改写电台自己的歌单，会把歌加进资料库，也会把它带进来、你没再听的歌清出去。刚装好时是试运行模式，什么都不写。
- **中文以外的语言只做了一半。** 在配置里写 `language = "ja"`，DJ 就用日语写标题和开场白；但代班节目、系统通知、封面上的星期和天气还是中文。节气和节日按日本和中国的来算。
- 没有发布到 PyPI。PyPI 上的 `applemusic-mcp` 是上游的包，里面没有电台。
- 云端运行（`deploy/` 里的两个 cloud 目录）还在试验，目前只能出草稿，不能发布。

## 安装

需要 Python 3.11 以上和 [uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

1. 在 Safari 里登录 music.apple.com，然后运行：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 看一眼状态。第一次运行会生成配置文件 `~/Library/Application Support/apple-music-radio/config.toml`，打开它，把天气改成你的城市，把节目时间改成你的作息。

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 把听歌记录读进来：

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 试做一期。这一步不会改你的账号：

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 满意了再上线：

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

第一次定时运行时，macOS 会问要不要允许它控制「音乐」、读取「日历」，点允许。

不想用了：`agent uninstall --name dj`、`agent uninstall --name tick`，再 `mode trial`。

## 你的数据

都在你自己的 Mac 上：一个 SQLite 数据库和一个配置文件，登录信息在系统钥匙串里。没有我的服务器，没有统计。

默认情况下，会发出去的只有三样：对 Apple Music 的请求；DJ 干活时交给 Claude 的简报，里面有你的口味概况和候选歌单；查天气时的经纬度。日历只读标题和时间，可以关。如果你另外装了“从手机连回家里”的隧道，经过它的内容 Cloudflare 也看得到。

## 一起来调口味

怎么判断"这首歌你会不会喜欢"，这件事我还没做好。尤其是没听过的新歌，现在所有办法都跟瞎猜差不多。

所以我把这块做成了可以随便换的：写一个函数就是一种打分方法，一条命令就能在你自己的听歌记录上测它准不准。测出来的报告只有数字，没有歌名，可以放心贴出来。

如果你听的东西跟我很不一样，你的结果对这个项目特别有用。怎么写、怎么测、怎么交，见[口味方法](docs/zh-Hans/taste.md)和[参与贡献](docs/zh-Hans/CONTRIBUTING.md)。

## 更多

- [可选的部署](docs/zh-Hans/deploy.md)：从手机连回家里的 Mac；云端运行（试验）
- 全部命令：`apple-music-radio --help`
- 开发：`uv sync --all-extras --dev`，然后 `make test`

## 许可

MIT，见 [LICENSE](LICENSE)。用到和参考过的项目见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目与 Apple、Anthropic 无关。Apple Music 是 Apple Inc. 的商标。
