"""The remote entry: the same MCP server over HTTP, behind OAuth.

It listens on 127.0.0.1 only. Reaching it from outside is the job of a tunnel
chosen separately; this module does not open anything to the network by itself.

``options(config, store)`` gives the extra arguments the server is built with in
remote mode, and ``add_pairing_page`` adds the one page a person ever sees: the
form that asks for the pairing code.
"""

from __future__ import annotations

import html
import logging
import time
from urllib.parse import urlparse

from mcp.server.auth.provider import construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from . import remote_auth
from .store import Store

DEFAULT_PORT = 8765
PAIR_PATH = "/pair"
MIN_SECONDS_BETWEEN_TRIES = 1.0  # per waiting request
MAX_BODY_BYTES = 256 * 1024  # an MCP call or an OAuth form is a few kilobytes
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'",
}


class RemoteConfigError(Exception):
    pass


def settings(config: dict) -> dict:
    """The ``[remote]`` part of the configuration, checked."""
    raw = config.get("remote") or {}
    port = int(raw.get("port", DEFAULT_PORT))
    if not 1024 <= port <= 65535:
        raise RemoteConfigError("remote.port must be between 1024 and 65535")
    public = str(raw.get("public_url") or "").rstrip("/")
    local = f"http://127.0.0.1:{port}"
    if public:
        parsed = urlparse(public)
        if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query:
            raise RemoteConfigError("remote.public_url must look like https://host (no path)")
    loopback = raw.get("allow_loopback_clients", not public)
    if not isinstance(loopback, bool):
        raise RemoteConfigError("remote.allow_loopback_clients must be true or false")
    if public and loopback:
        raise RemoteConfigError("remote.allow_loopback_clients cannot be on with a public_url")
    return {
        "port": port,
        "public_url": public or local,
        "is_public": bool(public),
        # loopback redirect addresses (Claude Code on this Mac) only for a local trial
        "allow_loopback_clients": loopback,
    }


def options(config: dict, store: Store) -> dict:
    """Keyword arguments for the MCP server in remote mode."""
    remote = settings(config)
    base = remote["public_url"]
    provider = remote_auth.PairingProvider(
        store, base + PAIR_PATH, allow_loopback=remote["allow_loopback_clients"]
    )
    hosts = ["127.0.0.1:*", "localhost:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*"]
    if remote["is_public"]:
        host = urlparse(base).netloc
        hosts += [host, f"{host}:443"]
        origins += [base]
    return {
        "auth_server_provider": provider,
        "auth": AuthSettings(
            issuer_url=base,
            resource_server_url=base + "/mcp",
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[remote_auth.SCOPE], default_scopes=[remote_auth.SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[remote_auth.SCOPE],
        ),
        "host": "127.0.0.1",
        "port": remote["port"],
        "streamable_http_path": "/mcp",
        # No per-connection state on the server: every request stands on its own. A
        # server that remembers sessions answers 400 to a client that still holds a
        # session from before a restart — seen live on 2026-11-10 — and this server
        # restarts whenever the Mac does.
        "stateless_http": True,
        "log_level": "WARNING",  # no access log: request lines can carry one-time values
        "transport_security": TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
        ),
    }


# --- the pairing page -------------------------------------------------------------------------

PAGE = """<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>连接 Apple Music 电台</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ font: 16px/1.6 -apple-system, "PingFang SC", sans-serif; margin: 0; padding: 32px 20px;
  display: flex; justify-content: center; }}
main {{ max-width: 420px; width: 100%; }}
h1 {{ font-size: 20px; margin: 0 0 12px; }}
p {{ margin: 0 0 12px; }}
.muted {{ opacity: .7; font-size: 14px; }}
.error {{ color: #c0392b; }}
input {{ font: 600 24px/1.4 ui-monospace, monospace; letter-spacing: 2px; width: 100%;
  box-sizing: border-box; padding: 10px 12px; border: 1px solid #8885; border-radius: 10px;
  background: transparent; color: inherit; text-align: center; }}
button {{ font: inherit; font-weight: 600; width: 100%; margin-top: 12px; padding: 12px;
  border: 0; border-radius: 10px; background: #a6307a; color: #fff; }}
</style></head><body><main>
<h1>连接 Apple Music 电台</h1>
{body}
</main></body></html>"""

FORM = """<p>有一个连接请求想使用这台 Mac 上的电台。连接后对方可以读取你的收听数据、
管理电台歌单并控制这台 Mac 的播放。</p>
<p>请求编号 <b>{number}</b> · {started} 发起</p>
<p class="muted"><b>只有你自己刚在 Claude 的设置里点了“连接”，才继续。</b>
别人发来的链接，不要输入配对码。</p>
<p class="muted">在 Mac 上运行 <code>apple-music-radio remote pair</code>，核对它显示的请求编号
和这里一致，再输入它给出的配对码。配对码十分钟内有效，只能用一次。</p>
{error}
<form method="post" action="{action}">
<input type="hidden" name="txn" value="{txn}">
<input name="code" inputmode="numeric" autocomplete="one-time-code"
  maxlength="12" placeholder="0000-0000" autofocus required>
<button type="submit">连接</button>
</form>"""
HINTS = {
    "none": "现在没有可用的配对码。请在 Mac 上运行 apple-music-radio remote pair。",
    "expired": "配对码已过期。请在 Mac 上重新生成一个。",
    "locked": "输错次数太多，这个配对码已作废。请在 Mac 上重新生成一个。",
    "other_request": "这个配对码不是为这次连接生成的。请在 Mac 上重新运行 "
    "apple-music-radio remote pair，并核对请求编号。",
}


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(body=body), status_code=status, headers=PAGE_HEADERS)


def _gone() -> HTMLResponse:
    return _page("<p>这个连接请求已失效。请回到 Claude 里重新连接。</p>", 400)


def add_pairing_page(
    server,
    provider: remote_auth.PairingProvider,
    store: Store,
    min_gap: float = MIN_SECONDS_BETWEEN_TRIES,
) -> None:
    """Register GET/POST /pair on the server. The page is the only thing a person
    sees; everything else is called by Claude's servers. It shows nothing that the
    requesting client chose (a name could say anything), only the request number
    and when the request began."""
    last_try: dict = {}

    def form(txn: str, waiting: dict, error: str = "") -> str:
        return FORM.format(
            number=html.escape(waiting["number"]),
            started=time.strftime("%H:%M", time.localtime(waiting["started_at"])),
            error=f'<p class="error">{html.escape(error)}</p>' if error else "",
            action=PAIR_PATH,
            txn=html.escape(txn),
        )

    @server.custom_route(PAIR_PATH, methods=["GET", "POST"], include_in_schema=False)
    async def pair(request: Request) -> Response:
        if request.method == "GET":
            txn = request.query_params.get("txn", "")
            waiting = provider.pending(txn)
            return _page(form(txn, waiting)) if waiting else _gone()

        data = await request.form()
        txn, typed = str(data.get("txn", "")), str(data.get("code", ""))
        waiting = provider.pending(txn)
        if not waiting:
            return _gone()
        # one try a second per request; a stranger's request cannot slow down the owner's
        now = time.monotonic()
        if len(last_try) > 1000:
            last_try.clear()
        # None, not 0.0: the monotonic clock itself can be below min_gap soon after boot
        last = last_try.get(waiting["number"])
        if last is not None and now - last < min_gap:
            return _page(form(txn, waiting, "太快了，请稍等一下再试。"), 429)
        last_try[waiting["number"]] = now
        if not remote_auth.check_pairing_code(store, txn, typed):
            hint = HINTS.get(remote_auth.pairing_state(store, txn), "配对码不对，请再试一次。")
            return _page(form(txn, waiting, hint), 403)
        approved = provider.approve(txn)
        if not approved:
            return _gone()
        redirect_uri, code, state = approved
        return RedirectResponse(
            construct_redirect_uri(redirect_uri, code=code, state=state),
            status_code=302,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )


# --- running it ---------------------------------------------------------------------------------


class BodyLimit:
    """Refuse a request body over the limit before it is read into memory. The
    OAuth endpoints can be called by anyone, so nothing they accept may be large."""

    def __init__(self, app, limit: int = MAX_BODY_BYTES):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope.get("headers") or []).get(b"content-length")
        too_large = bool(declared) and (not declared.isdigit() or int(declared) > self.limit)
        seen, overflow = 0, False

        async def refuse():
            await send(
                {
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [(b"content-type", b"text/plain"), (b"cache-control", b"no-store")],
                }
            )
            await send({"type": "http.response.body", "body": b"Request too large\n"})

        if too_large:
            return await refuse()

        async def limited_receive():
            nonlocal seen, overflow
            if overflow:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.limit:
                    # answer now, and let the application see a client that went away
                    overflow = True
                    await refuse()
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if not overflow:  # whatever the application says after that is dropped
                await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not overflow:
                raise


def serve(server) -> None:
    """Run the remote entry until stopped: 127.0.0.1 only, no access log, request
    bodies capped."""
    import uvicorn

    if server.settings.auth is None:  # never serve these tools over HTTP without OAuth
        raise RemoteConfigError("the server was not built in remote mode")
    logging.getLogger().setLevel(logging.WARNING)  # the SDK logs session ids at INFO
    uvicorn.run(
        BodyLimit(server.streamable_http_app()),
        host="127.0.0.1",
        port=server.settings.port,
        log_level="warning",
        access_log=False,
    )
