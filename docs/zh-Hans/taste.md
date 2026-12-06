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

## 需要大量数据的方法（欢迎共建）

下面七个方法已经写好、能跑、有测试，但它们要的数据比一个人一两个月的记录多得多。**在数据不够时，它们的分数不可信，有的还会比瞎猜更差。** 放在这里是为了让数据更多的人可以直接测，也欢迎一起把它们做好。

| 名字 | 做什么 | 大概需要多少数据 |
|---|---|---|
| `logistic_content` | `logistic` 加上「这首歌是什么」：曲风和年代 | 几个月的记录 |
| `boosted_trees` | 梯度提升树。能学到特征之间的组合，比如「喜欢的歌手 + 很久没听」 | 半年以上 |
| `time_of_day` | 这个歌手是不是你在这个钟点听的 | 每个歌手几十次带时间的播放 |
| `markov` | 刚听完这个歌手，接下来常听谁（一阶马尔可夫链） | 上万次播放 |
| `cooccurrence_cf` | 和你最近在听的歌手常在同一天出现的歌手。用「你自己的每一天」代替「很多用户」 | 真正的协同过滤需要很多听众 |
| `embedding_knn` | 在你提供的向量空间里，离你喜欢的歌有多近 | 每首歌一个向量，项目本身不提供 |
| `linucb` | 上下文老虎机的打分规则：估计值之外，给「拿不准」的歌加分 | 要真的上线试才能评价 |

**用向量**：`.venv/bin/apple-music-radio taste eval --vectors 文件.json`，文件内容是 `{"歌曲 id": [数字, …]}`。向量可以来自音频模型，也可以来自别的任何「相近即相似」的表示。不给向量时，`embedding_knn` 给所有歌同样的分，报告里会写 `constant_scores`。

**我自己的数据（25 天、27 期可用）上的样子**：全部的歌里 `boosted_trees` 约 0.77、`linucb` 约 0.75，和 `play_count` 的 0.74 分不出高下；但在没听过的新歌上，`boosted_trees` 只有约 0.30，比瞎猜还差。原因是它们学的是「两周内会不会再播」，这道题会把「资料库里一直没播的歌」都学成不会听。这正是数据少、训练题又不对口时会发生的事。

**特别欢迎的帮助**：听歌记录更长的人跑一次 `taste eval` 把报告贴出来（报告里只有数字）；能给资料库算向量的人试试 `embedding_knn`；对「多个人的数据怎么在不离开各自电脑的前提下一起用」有想法的人；以及任何新方法。请到 [Issues](https://github.com/Mornyep/apple-music-personal-radio/issues) 说一声，或直接发 PR。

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

- `snapshot.facts(song)`：这首歌到那一刻为止的 `plays`（播放）、`skips`（跳过）、`loved`（喜欢）、`in_library`（在不在资料库）、`last_played`（上次播放），还有 `genre`（曲风）和 `year`（发行年份），可能没有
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
