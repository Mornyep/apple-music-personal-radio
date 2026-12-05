# deploy/

Optional extras. None of them is needed to run the radio: the radio itself runs on
your Mac through launchd (`apple-music-radio agent install …`).

| Folder | What it is | Status |
| --- | --- | --- |
| [`remote-tunnel/`](remote-tunnel/) | A Cloudflare Worker that only relays requests, plus a Workers VPC binding and a Cloudflare Tunnel, so Claude on your phone or the web can reach `apple-music-radio remote serve` (OAuth, listening on 127.0.0.1 only) on your Mac. Steps: [日本語](../docs/ja/deploy.md) · [简体中文](../docs/zh-Hans/deploy.md) · [English](../docs/en/deploy.md) · [繁體中文](../docs/zh-Hant/deploy.md) · [한국어](../docs/ko/deploy.md). | Optional. Works, but Workers VPC is a Cloudflare beta, and Cloudflare can see the traffic in plain text. |
| [`cloud-cron/`](cloud-cron/) | A Cloudflare Cron Worker that starts `.github/workflows/radio-tick.yml` (`workflow_dispatch`) at show times. Its only secret is a fine-grained GitHub token limited to your private repository. | Experimental. |
| [`cloud-snapshot/`](cloud-snapshot/) | `push-bundle.sh` seals the radio database and `config.toml` (AES-256-GCM, key in the keychain as `radio_cloud_key`) and force-pushes it as a single commit to the `data` branch of a private repository; a launchd template runs it before each show; `compare-shadow.py` compares the cloud's drafts with what the Mac published. | Experimental. |

## The cloud runs in shadow mode only

`cloud-cron` + `cloud-snapshot` + `radio-tick.yml` let GitHub Actions draft a show from
the Mac's latest snapshot with the real DJ. The draft is kept as a workflow artifact
for comparison. Nothing is published. The Mac stays the only thing that writes to
your Apple Music account.

## Private repository only

The snapshot is encrypted, but it is still your listening history. Push it **only to
a private repository of your own**:

- Make a private repository and push a copy of this code there. Don't use a GitHub
  fork: a fork of a public repository is always public.
- Set `RADIO_DATA_REMOTE` to that private repository for `push-bundle.sh`. The script
  refuses to run without it; it never falls back to `origin`.
- Point `GITHUB_REPO` in `cloud-cron/wrangler.jsonc` at the same private repository,
  and keep the repository secrets (`RADIO_DB_KEY`, `APPLEMUSIC_USER_TOKEN`,
  `CLAUDE_CODE_OAUTH_TOKEN`) there.
