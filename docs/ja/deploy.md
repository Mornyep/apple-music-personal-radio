# オプションのデプロイ

日本語 · [简体中文](../zh-Hans/deploy.md) · [English](../en/deploy.md) · [繁體中文](../zh-Hant/deploy.md) · [한국어](../ko/deploy.md)

ここにあるものはどれも必須ではありません。ラジオ自体は Mac だけで動きます。

| ディレクトリ | 用途 | 状態 |
|---|---|---|
| `deploy/remote-tunnel/` | スマホや Web の Claude から、自宅の Mac で動いているラジオにつなぐ | 使えます |
| `deploy/cloud-cron/` | Cloudflare のタイマーで、決まった時刻に GitHub Actions を起こす | 試験中 |
| `deploy/cloud-snapshot/` | 暗号化したデータベースのスナップショットを自分のプライベートリポジトリに push し、クラウドで下書きを作れるようにする | 試験中 |

## スマホから自宅の Mac につなぐ

設定しておくと、スマホの Claude からラジオに「今日は何を流した？」と聞いたり、「この曲はもう流さないで」と伝えたり、その場でプレイリストを作ってもらったりできます。Mac は起動したままにしておく必要があります。

独自ドメインがなくても大丈夫です。経路はこうなります。

```
Claude ──HTTPS──▶ 自分の Worker（転送するだけ）──▶ Cloudflare Tunnel ──▶ 自宅 Mac の 127.0.0.1:8765
```

ログインの認証はすべて Mac 側で行い、Worker は何も保存しません。ただし、**通過する内容は Cloudflare から見えます**。再生履歴などのデータも含まれます。Apple Music のログイン情報はこの経路を通りません。また、ここで使う Workers VPC はまだ Cloudflare のベータ機能で、今後有料になるかどうかは発表されていません。

### セットアップ

Cloudflare のアカウントと、ログイン済みの `wrangler` が必要です。以下の手順で、自分のアカウントに3つのものを新しく作ります。

1. トンネルを作る：`wrangler tunnel create <トンネル名>`
2. VPC サービスを作る：
   `wrangler vpc service create <サービス名> --type http --tunnel-id <トンネルの UUID> --ipv4 127.0.0.1 --http-port 8765`
3. `deploy/remote-tunnel/wrangler.jsonc` にある2つのプレースホルダーを自分の Worker 名とサービス ID に書き換え、`wrangler.local.jsonc` という名前で保存します（このファイルは git に入りません）。それからデプロイします。
   `wrangler deploy -c wrangler.local.jsonc`
4. Mac に戻って、次の作業をします。
   - `config.toml` に `[remote]` セクションを足し、`public_url = "https://<Worker 名>.<アカウント名>.workers.dev"` と書く
   - トンネルのトークンをキーチェーンに保存する：`<トークンを出力するコマンド> | apple-music-radio remote tunnel-token`（標準入力から読むので、画面には表示されません）
   - 常駐タスクを2つ入れる：`apple-music-radio agent install --name remote` と `apple-music-radio agent install --name tunnel`
5. Claude でこの URL をコネクタとして追加し、案内に従ってペアリングコードを入力します。ペアリングコードは `apple-music-radio remote pair` で取得できます。

### 片付け

```bash
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <サービス ID>
wrangler tunnel delete <トンネル名>
```

最後に `config.toml` から `[remote]` を消します。

## クラウド実行（試験中）

Mac の電源が入っていなくても番組を出せるようにするのが目標です。今はまだ半分で、GitHub Actions が Mac の最新のスナップショットを使って本物の DJ に下書きを作らせ、比較用に保存するところまでです。**プレイリストには何も反映しません。** アカウントのプレイリストに書き込むのは、これまでどおり自分の Mac だけです。

まだ解決していないことが2つあります。カバー画像は Mac の「ミュージック」からしかアップロードできないこと。旧暦の祝日は macOS に計算させているので、Linux では出せないことです。

### プライベートリポジトリ限定

スナップショットは暗号化されていますが、中身はやはり自分の再生履歴です。

- 自分で**プライベート**リポジトリを作り、このコードを push してください。GitHub の fork は使わないでください。公開リポジトリの fork は必ず公開になります。
- `push-bundle.sh` を実行する前に、環境変数 `RADIO_DATA_REMOTE` にそのプライベートリポジトリの URL を設定してください。設定されていないと、スクリプトは実行を拒否します。
- `deploy/cloud-cron/wrangler.jsonc` の `GITHUB_REPO` も、同じプライベートリポジトリを指すようにします。3つのシークレット（`RADIO_DB_KEY`、`APPLEMUSIC_USER_TOKEN`、`CLAUDE_CODE_OAUTH_TOKEN`）は、そのリポジトリの Secrets に保存します。

各ファイルの役割は [deploy/README.md](../../deploy/README.md)（英語）を見てください。
