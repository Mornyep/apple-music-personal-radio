# Optional deployments

[日本語](../ja/deploy.md) · [简体中文](../zh-Hans/deploy.md) · English · [繁體中文](../zh-Hant/deploy.md) · [한국어](../ko/deploy.md)

Nothing here is required. The radio runs on your Mac alone.

| Folder | What it's for | Status |
|---|---|---|
| `deploy/remote-tunnel/` | Lets Claude on your phone or on the web connect back to the radio on your Mac at home | Works |
| `deploy/cloud-cron/` | Uses a Cloudflare scheduled trigger to wake up GitHub Actions on time | Experimental |
| `deploy/cloud-snapshot/` | Pushes an encrypted snapshot of the database to your private repo, so drafts can be made in the cloud | Experimental |

## Connect from your phone to your Mac at home

Once it's set up, you can use Claude on your phone to ask the radio "what did you play today", tell it "don't play this one again", or have it make a playlist on the spot. Your Mac has to be on.

You don't need your own domain. The route looks like this:

```
Claude ──HTTPS──▶ your Worker (forwarding only) ──▶ Cloudflare Tunnel ──▶ 127.0.0.1:8765 on your Mac at home
```

Sign-in checks all happen on your Mac, and the Worker doesn't store anything. But be aware: **Cloudflare can see what passes through**, including your listening data. Your Apple Music sign-in doesn't go this way. Also, the Workers VPC used here is still a Cloudflare beta feature, and they haven't said whether it will cost money later.

### Set it up

You need a Cloudflare account and `wrangler` already logged in. The steps below create three things in your account.

1. Create the tunnel: `wrangler tunnel create <tunnel-name>`
2. Create the VPC service:
   `wrangler vpc service create <service-name> --type http --tunnel-id <tunnel-UUID> --ipv4 127.0.0.1 --http-port 8765`
3. In `deploy/remote-tunnel/wrangler.jsonc`, replace the two placeholders with your Worker name and service ID, and save it as `wrangler.local.jsonc` (this file stays out of git). Then deploy:
   `wrangler deploy -c wrangler.local.jsonc`
4. Back on your Mac:
   - Add a `[remote]` section to `config.toml` with `public_url = "https://<worker-name>.<account>.workers.dev"`
   - Save the tunnel token to the Keychain: `<command that prints the token> | apple-music-radio remote tunnel-token` (it reads from standard input, so the token never shows on screen)
   - Install two background jobs: `apple-music-radio agent install --name remote` and `apple-music-radio agent install --name tunnel`
5. In Claude, add this URL as a connector and enter the pairing code when it asks. Get the pairing code with `apple-music-radio remote pair`.

### Take it down

```bash
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <service-ID>
wrangler tunnel delete <tunnel-name>
```

Then delete the `[remote]` section from `config.toml`.

## Running in the cloud (experimental)

The goal is to make editions even when your Mac is off. It's only halfway there. GitHub Actions can take the Mac's latest snapshot, have the real DJ write a draft, and save it for comparison. **It doesn't publish anything.** Your Mac is still the only thing that writes playlists to your account.

Two problems are still open. Only Music on the Mac can upload covers. And lunar-calendar holidays are worked out by macOS, which Linux doesn't have.

### Private repos only

The snapshot is encrypted, but it's still your listening history.

- Create a **private** repo yourself and push a copy of this code to it. Don't use a GitHub fork: a fork of a public repo is always public.
- Before you run `push-bundle.sh`, set the environment variable `RADIO_DATA_REMOTE` to that private repo's URL. If it isn't set, the script refuses to run.
- Point `GITHUB_REPO` in `deploy/cloud-cron/wrangler.jsonc` at the same private repo. The three secrets (`RADIO_DB_KEY`, `APPLEMUSIC_USER_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`) go in that repo's Secrets.

For what each file does, see [deploy/README.md](../../deploy/README.md).
