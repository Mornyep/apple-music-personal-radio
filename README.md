<p align="center">
  <img src="docs/assets/cover-commute.png" alt="朝の通勤ラジオのカバー" width="170">
  <img src="docs/assets/cover-lunch.png" alt="昼休みラジオのカバー" width="170">
  <img src="docs/assets/cover-night.png" alt="深夜ラジオのカバー" width="170">
</p>

<h1 align="center">Apple Music パーソナルラジオ</h1>

<p align="center">
  毎日決まった時間に、自分の Apple Music に今日のプレイリストが届きます。<br>
  選曲するのは Claude。聴いた曲、飛ばした曲、今日の天気と予定を見て決めます。
</p>

<p align="center">
  <a href="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml"><img src="https://github.com/Mornyep/apple-music-personal-radio/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/Mornyep/apple-music-personal-radio/releases"><img src="https://img.shields.io/github/v/release/Mornyep/apple-music-personal-radio?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/macOS-only-blue" alt="macOS only">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"></a>
</p>

<p align="center">
  日本語 · <a href="README.zh-Hans.md">简体中文</a> · <a href="README.en.md">English</a> · <a href="README.zh-Hant.md">繁體中文</a> · <a href="README.ko.md">한국어</a>
</p>

---

Apple Music のおすすめは、今日が試験の日だということも、外が雨だということも知りません。それが物足りなくて作りました。

上のカバーは、このプロジェクトが実際に描いたものです（番組名と一言はサンプル）。

> 作者が毎日使っていますが、動かしたのは Mac 1 台、アカウント 1 つだけです。入れる前に[制限](#制限)を読んでください。

## 1 日の流れ

| 時刻 | 番組 | こんな回になります |
|---|---|---|
| 07:00 | 通勤 | 起き抜けに聴ける曲から始めて、少しずつ目を覚ます 20 曲 |
| 11:30 | 昼休み | いつもと違う曲を混ぜた 15 曲 |
| 21:30 | 深夜 | 寝るまでの時間に合わせて、だんだん静かになる 25 曲 |
| 祝日・季節の変わり目・記念日 | 特別番組 | その日にちなんだ 20 曲 |

番組は 1 つにつきプレイリストが 1 つ。時間になると中身が今日の回に入れ替わり、タイトルと一言、カバーも新しくなります。時刻も曲数も話し方も設定ファイルで変えられます。「筋トレ」を足すのも、昼休みを消すのも数行です。

## できること

**選ぶ**

- 再生回数、スキップ、お気に入り、最近聴いた曲をもとに候補を作り、Claude が選んで並べます
- その日の天気、祝日や節気、カレンダーの予定も材料にします
- 「今ハマっているもの」を登録できます。追っているアニメ、行く予定のライブ、今日の試験。期間中は毎回数曲入り、期限が来たら自動で終わります

**守る**

- DJ（Claude）に渡すのは読み取り専用のツールだけ。出てくるのは下書きです
- 下書きはコードが検査します。曲数、自分の地域で再生できるか、重複、「もう流さないで」と言った曲
- 上限も決められます。直近 3 日に流した曲の割合、初めて聴く曲の割合、「今ハマっているもの」の曲数
- 通ったものだけを別のコードがプレイリストに書き込み、書いたあと読み直して順番を確かめます
- 2 回続けて通らなければ、ルールだけで組んだ代打の回を出して通知します

**覚える**

- 聴いたか飛ばしたかは次の回に反映されます
- Claude との会話で「この曲好き」「このアーティストはもういい」と言えば、それも残ります
- ラジオがライブラリに入れた曲は、1 週間聴かず、スターも付けなければ自動で片付けます

**そのほか**

- 回ごとに天気と日付から描くカバー
- 週ごと・月ごとの振り返り
- Claude に「最近なに聴いてる？」と聞く、その場でプレイリストを作ってもらう
- スマホの Claude から自宅の Mac のラジオにつなぐ（[任意の設定](docs/ja/deploy.md)）

## しくみ

```mermaid
flowchart LR
    A["ミュージック App<br>Apple Music Web"] -->|再生・スキップ| B[("手元の<br>データベース")]
    W["天気・暦・カレンダー"] --> C
    B --> C["ブリーフィング"]
    C --> D["DJ（Claude）<br>読み取り専用"]
    D -->|下書き| E{"コードが検査"}
    E -->|やり直し| D
    E -->|合格| F["プレイリストに書き込み<br>読み直して確認"]
    F --> A
```

全部、自分の Mac の上で動きます。定時の起動は launchd です。

Apple Music とのやり取りは Eric Pheterson さんの [applemusic-mcp](https://github.com/epheterson/applemusic-mcp) に任せていて、このリポジトリはその上にラジオを載せたフォークです。元の説明は [docs/upstream-README.md](docs/upstream-README.md) にあります。

## はじめかた

必要なもの：macOS、Python 3.11 以上、[uv](https://docs.astral.sh/uv/)、Apple Music のサブスクリプション、ログイン済みの [Claude Code](https://claude.com/claude-code)。Claude Code の代わりに OpenAI の Codex CLI も選べますが、こちらは試験中で、本物の Codex ではまだ動かしていません。

```bash
git clone https://github.com/Mornyep/apple-music-personal-radio.git apple-music-radio
cd apple-music-radio
uv sync
```

いちばん簡単なのはブラウザでのセットアップです。次のコマンドでページが開くので、画面のとおりに進めてください。設定を選んで、ボタンを押していくだけです。

```bash
.venv/bin/apple-music-radio setup
```

同じことを手で進めるなら、こうです。

1. Safari で music.apple.com にログインしてから：

   ```bash
   .venv/bin/apple-music-radio login
   ```

2. 状態を見ます。初回に設定ファイル `~/Library/Application Support/apple-music-radio/config.toml` ができるので、開いて天気の地点と番組の時刻を自分に合わせます。

   ```bash
   .venv/bin/apple-music-radio status
   ```

3. 再生履歴を取り込みます。

   ```bash
   .venv/bin/apple-music-radio collect
   .venv/bin/apple-music-radio sync --backfill
   ```

4. 試しに 1 回作ります。この段階ではアカウントに何も書きません。

   ```bash
   .venv/bin/apple-music-radio edition commute
   .venv/bin/apple-music-radio editions
   ```

5. 気に入ったら本番にします。

   ```bash
   .venv/bin/apple-music-radio setup-playlists
   .venv/bin/apple-music-radio mode live
   .venv/bin/apple-music-radio agent install --name tick
   .venv/bin/apple-music-radio agent install --name dj
   ```

最初の定時実行で、macOS が「ミュージック」の操作と「カレンダー」の読み取りを許可するか聞いてきます。許可してください。

やめるときは `agent uninstall --name dj`、`agent uninstall --name tick`、`mode trial` の順です。

## 設定

`config.toml` はこういう形です。日本語で書かせたいときは、いちばん上に `language` を足します。

```toml
language = "ja"          # DJ が書くタイトル・一言・選曲理由の言語

[weather]
enabled = true
name = "東京"
latitude = 35.68
longitude = 139.76

[themes.commute]
program = "朝の通勤ラジオ"
refresh = "07:00"
tracks = 20
scene = "家を出て、通勤の途中。まだ眠いので少しずつ。"
voice = "すっきり、軽め、口数は少なく。"
```

出来合いの例は [`presets/`](presets/) に置いてあります。

## 好みの推定を一緒に育てる

「この曲を気に入るかどうか」を当てる部分は、まだうまくできていません。作者のデータでは、どの方法も単純な再生回数に勝てず、初めて聴く曲については当てずっぽうと区別がつきません。

そこで、この部分は差し替えられるようにしました。

- 関数を 1 つ書けば、それが 1 つの推定メソッドです
- `apple-music-radio taste eval` で、自分の再生履歴を使って当たり具合を測れます
- 出てくるレポートは数字だけです。曲名もアーティスト名も入らないので、そのまま貼れます

J-POP 中心の人、クラシックの人、ヒップホップの人。作者と聴くものが違う人の結果ほど助かります。書き方は[好み推定メソッド](docs/ja/taste.md)、出し方は[コントリビュート](docs/ja/CONTRIBUTING.md)にあります。

## 制限

- **きちんと動くのは Mac だけです。** 再生回数とスキップの読み取り、カバー、カレンダー、通知は macOS 頼みです。Windows は試験中で、Web 版の Apple Music だけを使う土台まで入れました（ログイン情報の貼り付け、タスク スケジューラでの定時実行、セットアップのページ）。スキップの記録が取れないぶん、選曲の材料は Mac より少なくなります。Windows で 1 回分を最後まで作った人はまだいません。試してくれた人は Issue で教えてください。
- **Claude の利用枠を使います。** 番組 1 回につき、実行は 1〜2 回です。
- **Apple Music の Web 版の非公開 API を使っています。** 開発者アカウントは要りませんが、いつ使えなくなってもおかしくなく、Apple の利用規約に合わない可能性もあります。使うかどうかは自分で決めてください。ログインが切れたときは通知が出ます。
- **アカウントを書き換えます。** 本番にすると、ラジオ用のプレイリストを書き換え、曲をライブラリに追加し、聴かなかった曲を片付けます。入れた直後は試運転モードで、何も書きません。
- **日本語対応は途中です。** `language = "ja"` で DJ の文章は日本語になりますが、代打の回、通知、カバーの曜日と天気は中国語のままです。日本語での出力を本物の DJ で試したことはまだありません。祝日と節気は日本と中国のものを使います。
- **PyPI にはありません。** PyPI の `applemusic-mcp` は上流のパッケージで、ラジオは入っていません。
- クラウドで動かす仕組み（`deploy/` の cloud 2 つ）は試験中で、下書きを作るところまでです。

## データの扱い

データは全部、自分の Mac にあります。SQLite のデータベースと設定ファイルが 1 つずつ、ログイン情報はキーチェーンです。作者のサーバーも、利用状況の収集もありません。

デフォルトで外に出るのは 3 つだけです。Apple Music へのリクエスト。DJ に渡すブリーフィング（好みの概要と候補曲）。天気を調べるときの緯度・経度。カレンダーはタイトルと時刻しか読まず、オフにもできます。スマホからつなぐトンネルを入れた場合は、そこを通る内容が Cloudflare からも見えます。

## ドキュメント

- [好み推定メソッド](docs/ja/taste.md)：書き方、測り方、レポートの読み方
- [新しい曲との出会い](docs/ja/discovery.md)：ライブラリの外の曲がどこから来るか、残ったかどうか、Last.fm の有効化
- [コントリビュート](docs/ja/CONTRIBUTING.md)
- [任意のデプロイ](docs/ja/deploy.md)：スマホから自宅の Mac へ／クラウド実行（試験中）
- コマンド一覧：`apple-music-radio --help`
- 開発：`uv sync --all-extras --dev` のあと `make test`

## ライセンス

MIT（[LICENSE](LICENSE)）。使わせてもらったもの、参考にしたものは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) にまとめています。

Apple、Anthropic とは関係のないプロジェクトです。Apple Music は Apple Inc. の商標です。
