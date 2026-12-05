# 公网入口：Cloudflare Worker + Workers VPC + Tunnel

没有域名时的做法（用一个只做转发的 Worker 当中继）：

```
Claude（Anthropic 云端） ──HTTPS──▶ <name>.<account>.workers.dev   （worker.mjs，只转发）
                                        │ Workers VPC 绑定
                                        ▼
                                  Cloudflare Tunnel ◀── cloudflared（这台 Mac 主动连出去）
                                        │
                                        ▼
                                  127.0.0.1:8765  apple-music-radio remote serve（OAuth 在这里）
```

- 鉴权全部在 Mac 上；Worker 不持有任何密钥、不存储、不记日志。
- Cloudflare 能看到通信明文（收听数据和访问令牌）。Apple Music 的令牌不经过这条路。
- Workers VPC 仍是测试版：官方说明测试期间对所有套餐免费，之后的定价未公布。

## 建立（都用已登录的 wrangler；会在 Cloudflare 账号里新建三样东西）

1. 隧道：`wrangler tunnel create <tunnel-name>`
2. VPC 服务：`wrangler vpc service create <service-name> --type http --tunnel-id <隧道 UUID> --ipv4 127.0.0.1 --http-port 8765`
3. 把 `wrangler.jsonc` 里的两个占位符换成 Worker 名和服务 ID，另存为 `wrangler.local.jsonc`（不入库），然后
   `wrangler deploy -c wrangler.local.jsonc`
4. 在 Mac 上：
   - `config.toml` 加 `[remote]`，`public_url = "https://<name>.<account>.workers.dev"`
   - 隧道令牌存进钥匙串：`… | apple-music-radio remote tunnel-token`（从标准输入读，不回显）
   - 两个常驻任务：`apple-music-radio agent install --name remote`、`apple-music-radio agent install --name tunnel`

## 撤掉

```
apple-music-radio agent uninstall --name tunnel
apple-music-radio agent uninstall --name remote
apple-music-radio remote revoke
wrangler delete -c wrangler.local.jsonc
wrangler vpc service delete <服务 ID>
wrangler tunnel delete <隧道名>
```
并删掉 `config.toml` 里的 `[remote]`。
