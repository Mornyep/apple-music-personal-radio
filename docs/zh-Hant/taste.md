# 口味方法

[日本語](../ja/taste.md) · [简体中文](../zh-Hans/taste.md) · [English](../en/taste.md) · 繁體中文 · [한국어](../ko/taste.md)

「口味方法」是一個幫歌評分的函式：給它你到某個時間點為止的聽歌紀錄和一批歌，它會說出每首歌你有多大機會去聽。

目前這些方法**不參與選歌**。它們只做兩件事：拿你過去的節目來測試；或是在旁邊默默記下「如果讓我選，我會選哪些」。等哪個方法證明了確實比亂猜強，再來談要不要接進去。

## 先看看現況

```bash
.venv/bin/apple-music-radio taste list
.venv/bin/apple-music-radio taste eval
```

`taste eval` 會把你過去每一期節目重播一遍：只用那一期出稿之前的資料幫歌評分，再對照你後來實際有沒有聽。它只讀取 SQLite 資料庫，不改任何東西，也不連網。

內建五個方法：

| 名稱 | 做什麼 |
|---|---|
| `play_count` | 這首歌你播過幾次。最樸素的基準 |
| `artist_love_ratio` | 這個歌手的其他歌裡，你喜愛的佔多少 |
| `artist_beta` | 同上，但歌手的歌太少時不輕易相信，往整體平均靠 |
| `artist_beta_thompson` | 在 `artist_beta` 上加一點隨機，給冷門歌手機會 |
| `logistic` | 從你自己的記錄裡學權重：最近兩週你播了哪些歌，用播放、跳過、喜愛、多久沒聽、同歌手其他歌這幾項來解釋 |

## 需要大量資料的方法（歡迎共建）

下面七個方法已經寫好、能跑、有測試，但它們要的資料比一個人一兩個月的記錄多得多。**資料不夠時，它們的分數不可信，有的還會比亂猜更差。** 放在這裡是為了讓資料更多的人可以直接測，也歡迎一起把它們做好。

| 名稱 | 做什麼 | 大概需要多少資料 |
|---|---|---|
| `logistic_content` | `logistic` 加上「這首歌是什麼」：曲風和年代 | 幾個月的記錄 |
| `boosted_trees` | 梯度提升樹。能學到特徵之間的組合，例如「喜愛的歌手 + 很久沒聽」 | 半年以上 |
| `time_of_day` | 這個歌手是不是你在這個時段聽的 | 每個歌手幾十次帶時間的播放 |
| `markov` | 剛聽完這個歌手，接下來常聽誰（一階馬可夫鏈） | 上萬次播放 |
| `cooccurrence_cf` | 和你最近在聽的歌手常在同一天出現的歌手。用「你自己的每一天」代替「很多使用者」 | 真正的協同過濾需要很多聽眾 |
| `embedding_knn` | 在你提供的向量空間裡，離你喜愛的歌有多近 | 每首歌一個向量，專案本身不提供 |
| `linucb` | 情境式吃角子老虎機的評分規則：估計值之外，給「拿不準」的歌加分 | 要真的上線試才能評價 |

**使用向量**：`.venv/bin/apple-music-radio taste eval --vectors 檔案.json`，檔案內容是 `{"歌曲 id": [數字, …]}`。向量可以來自音訊模型，也可以來自任何「相近即相似」的表示。不給向量時，`embedding_knn` 給所有歌同樣的分，報告裡會寫 `constant_scores`。

**我自己的資料（25 天、27 期可用）上的樣子**：全部的歌裡 `boosted_trees` 約 0.77、`linucb` 約 0.75，和 `play_count` 的 0.74 分不出高下；但在沒聽過的新歌上，`boosted_trees` 只有約 0.30，比亂猜還差。原因是它們學的是「兩週內會不會再播」，這道題會把「資料庫裡一直沒播的歌」都學成不會聽。這正是資料少、訓練題又不對口時會發生的事。

**特別歡迎的協助**：聽歌記錄更長的人跑一次 `taste eval` 把報告貼出來（報告裡只有數字）；能替資料庫算向量的人試試 `embedding_knn`；對「多個人的資料怎麼在不離開各自電腦的前提下一起用」有想法的人；以及任何新方法。請到 [Issues](https://github.com/Mornyep/apple-music-personal-radio/issues) 說一聲，或直接發 PR。

## 怎麼看報告

每個方法有一個 `auc`，介於 0 和 1 之間。0.5 是亂猜，越高越準。旁邊的 `ci95` 是這個數字的可信範圍：**如果範圍裡包含 0.5，就不能說它比亂猜強。**

報告分成兩組：

- `all`：節目裡所有的歌
- `new`：播出時你從沒聽過的歌。這一組才是真正難的

如果某一組寫著 `insufficient_data`，代表資料還不夠，先別看那個數字。電台跑滿一兩個月再測比較有意義。

給你參考，我自己的資料（24 天、23 期可用）是這樣的：全部的歌裡 `play_count` 最準，約 0.75；新歌那一組，所有方法的範圍都包含 0.5。也就是說，新歌這一題目前沒有人答得出來。

### 哪些歌算數

你不一定會把一期聽完。所以只有你順著聽下來的那一段算數：聽了的算「聽到」，中間跳過的算「沒聽」，這一段之前和之後的都不算。同一首歌如果同時掛在兩個節目上，也不算，免得一次播放被算兩次。

## 寫一個自己的方法

在 `src/applemusic_mcp/radio/taste/methods/` 裡新增一個檔案：

```python
# my_method.py
from ..registry import register

@register("my_method")
def my_method(snapshot, candidates, rng):
    """播放次數多的歌，分數高一點。"""
    return [snapshot.facts(song).plays for song in candidates]
```

放進去就好，不用在別的地方登記。然後：

```bash
.venv/bin/apple-music-radio taste eval --methods my_method,play_count
```

你可以用的東西：

- `snapshot.facts(song)`：這首歌到那個時間點為止的 `plays`（播放）、`skips`（跳過）、`loved`（喜愛）、`in_library`（在不在資料庫裡）、`last_played`（上次播放），還有 `genre`（曲風）和 `year`（發行年份），可能沒有
- `snapshot.songs()`：到那個時間點為止你所有的歌
- `snapshot.events()`：到那個時間點為止每一次的播放和跳過
- `snapshot.earlier(t)`：同一份記錄在更早的時間點切一刀，給要從這段時間裡學東西的方法用
- `candidates`：要評分的歌，每首都有 `id`、`name`、`artist`、`album`
- `rng`：需要隨機時用它

幾條規則：

- 有幾首歌就回傳幾個數字，順序一致，越高代表越可能被聽
- 只用傳進來的東西。不讀檔案、不連網、不碰 SQLite 資料庫
- 需要隨機就用 `rng`，不要用 `random` 或目前時間，不然每次結果都不一樣，沒辦法比較
- 只用 Python 標準函式庫

`snapshot` 裡只有那個時間點之前的資料，所以就算你想偷看答案也看不到。

## 讓它在旁邊跟著跑

在 `config.toml` 裡加上：

```toml
[taste]
shadow = ["my_method"]
```

之後每次出節目，它都會記下這個方法給候選歌曲打的分數，但節目本身完全不變。累積幾週，就能看出它跟 DJ 實際選的、跟你實際聽的差多少。

## 把結果分享出來

```bash
.venv/bin/apple-music-radio taste eval --out report.json
```

`report.json` 裡只有數字和方法名稱。沒有歌名、歌手、任何 ID，也沒有日期，只有「橫跨了幾天」。你可以先打開看一眼，再決定要不要貼出來。

怎麼提交請看[參與貢獻](CONTRIBUTING.md)。
