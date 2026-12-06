# 口味方法

[日本語](../ja/taste.md) · 简体中文 · [English](../en/taste.md) · [繁體中文](../zh-Hant/taste.md) · [한국어](../ko/taste.md)

"口味方法"是一个给歌打分的函数：给它你到某一刻为止的听歌记录和一批歌，它说出每首歌你有多大可能会听。

现在这些方法**不参与选歌**。它们只做两件事：在你过去的节目上接受测试；或者在旁边悄悄记下"如果让我选，我会选哪些"。等哪个方法被证明确实比瞎猜强，再谈接进去。

## 先看看现状

```bash
.venv/bin/apple-music-radio taste list
.venv/bin/apple-music-radio taste eval
```

`taste eval` 会把你过去每一期节目重放一遍：只用那一期出稿之前的数据给歌打分，再对照你后来实际听没听。它只读数据库，不改任何东西，也不联网。

内置五个方法：

| 名字 | 做什么 |
|---|---|
| `play_count` | 这首歌你播过几次。最朴素的基线 |
| `artist_love_ratio` | 这个歌手的其他歌里，你喜欢的占多少 |
| `artist_beta` | 同上，但歌手的歌太少时不轻信，往整体平均靠 |
| `artist_beta_thompson` | 在 `artist_beta` 上加一点随机，给冷门歌手机会 |
| `logistic` | 从你自己的记录里学权重：最近两周你播了哪些歌，用播放、跳过、喜欢、多久没听、同歌手其他歌这几样来解释 |

## 怎么读报告

每个方法有一个 `auc`，在 0 和 1 之间。0.5 是瞎猜，越高越准。旁边的 `ci95` 是这个数的可信范围：**如果范围里包含 0.5，就不能说它比瞎猜强。**

报告分两组：

- `all`：节目里所有的歌
- `new`：播出时你从没听过的歌。这一组才是真正难的

如果某一组写着 `insufficient_data`，说明数据还不够，先别看那个数。电台跑满一两个月再测比较有意义。

作为参考，我自己的数据（24 天、23 期可用）是这样的：全部的歌里 `play_count` 最准，约 0.75；新歌那一组，所有方法的范围都包含 0.5。也就是说，新歌这道题现在没人答得上。

### 哪些歌算数

你不一定把一期听完。所以只有你顺着听下来的那一段算数：听了的算"听到"，中间跳过的算"没听"，这一段之前和之后的不算。同一首歌如果同时挂在两档节目上，也不算，免得一次播放被数两遍。

## 写一个自己的方法

在 `src/applemusic_mcp/radio/taste/methods/` 里新建一个文件：

```python
# my_method.py
from ..registry import register

@register("my_method")
def my_method(snapshot, candidates, rng):
    """播放次数多的歌，分数高一点。"""
    return [snapshot.facts(song).plays for song in candidates]
```

放进去就行，不用在别处登记。然后：

```bash
.venv/bin/apple-music-radio taste eval --methods my_method,play_count
```

你能用的东西：

- `snapshot.facts(song)`：这首歌到那一刻为止的 `plays`（播放）、`skips`（跳过）、`loved`（喜欢）、`in_library`（在不在资料库）、`last_played`（上次播放）
- `snapshot.songs()`：到那一刻为止你所有的歌
- `snapshot.events()`：到那一刻为止每一次播放和跳过
- `snapshot.earlier(t)`：同一份记录在更早的时刻切一刀，给要从这段时间里学东西的方法用
- `candidates`：要打分的歌，每首有 `id`、`name`、`artist`、`album`
- `rng`：需要随机时用它

几条规矩：

- 有几首歌就返回几个数，顺序一致，越高越可能被听
- 只用传进来的东西。不读文件，不联网，不碰数据库
- 要随机就用 `rng`，别用 `random` 或者当前时间，否则每次结果不一样，没法比
- 只用 Python 标准库

`snapshot` 里只有那一刻之前的数据，所以你想偷看答案也看不到。

## 让它在旁边跟着跑

在 `config.toml` 里加：

```toml
[taste]
shadow = ["my_method"]
```

之后每次出节目，它都会记下这个方法给候选歌打的分，但节目本身一点不变。攒上几周，就能看出它跟 DJ 实际选的、跟你实际听的差多少。

## 把结果分享出来

```bash
.venv/bin/apple-music-radio taste eval --out report.json
```

`report.json` 里只有数字和方法的名字。没有歌名、歌手、任何 ID，也没有日期，只有"跨了多少天"。你可以打开看一眼再决定贴不贴。

怎么提交见[参与贡献](CONTRIBUTING.md)。
