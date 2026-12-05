"""Remote entry: OAuth with a pairing code. Everything runs in-process on a
temporary database; nothing listens on a socket and nothing leaves the machine."""

import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

import pytest
import tomllib
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    RegistrationError,
    TokenError,
)
from mcp.server.fastmcp import FastMCP
from mcp.shared.auth import OAuthClientInformationFull
from starlette.testclient import TestClient

from applemusic_mcp.radio import config, remote, remote_auth
from applemusic_mcp.radio.store import Store

BASE = "http://127.0.0.1:8765"
CALLBACK = remote_auth.CLAUDE_CALLBACKS[0]
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
)


class Clock:
    def __init__(self, at=1_800_000_000):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "radio.sqlite3")


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


def run(coroutine):
    return asyncio.run(coroutine)


def digits(code):
    return code.replace("-", "")


def wrong_for(code):
    return "00000000" if digits(code) != "00000000" else "11111111"


def txn_hash(txn):
    return hashlib.sha256(txn.encode()).hexdigest()


# --- configuration ------------------------------------------------------------------------------


def test_remote_settings(settings):
    local = remote.settings(settings)
    assert local == {
        "port": 8765,
        "public_url": BASE,
        "is_public": False,
        "allow_loopback_clients": True,
    }
    public = remote.settings(
        {"remote": {"public_url": "https://radio.example.ts.net/", "port": 9000}}
    )
    assert public["public_url"] == "https://radio.example.ts.net" and public["is_public"]
    assert public["allow_loopback_clients"] is False  # only Claude's callback once it is public
    for bad in ("http://radio.example.com", "https://radio.example.com/mcp", "radio.example.com"):
        with pytest.raises(remote.RemoteConfigError):
            remote.settings({"remote": {"public_url": bad}})
    with pytest.raises(remote.RemoteConfigError):
        remote.settings({"remote": {"port": 80}})


def test_loopback_clients_cannot_be_switched_on_for_a_public_address():
    public = "https://radio.example.workers.dev"
    with pytest.raises(remote.RemoteConfigError):
        remote.settings({"remote": {"public_url": public, "allow_loopback_clients": True}})
    for not_a_boolean in ("false", "true", 0, 1, None):  # a TOML string must not read as "on"
        with pytest.raises(remote.RemoteConfigError):
            remote.settings({"remote": {"allow_loopback_clients": not_a_boolean}})
    assert (
        remote.settings({"remote": {"allow_loopback_clients": False}})["allow_loopback_clients"]
        is False
    )


def test_server_options_listen_locally_and_name_the_public_host(store):
    out = remote.options({"remote": {"public_url": "https://radio.example.ts.net"}}, store)
    assert out["host"] == "127.0.0.1" and out["log_level"] == "WARNING"
    assert str(out["auth"].issuer_url).rstrip("/") == "https://radio.example.ts.net"
    assert str(out["auth"].resource_server_url) == "https://radio.example.ts.net/mcp"
    assert out["auth"].required_scopes == ["radio"]
    security = out["transport_security"]
    assert security.enable_dns_rebinding_protection is True
    assert "radio.example.ts.net" in security.allowed_hosts
    assert out["auth_server_provider"].allow_loopback is False


# --- the pairing code ---------------------------------------------------------------------------


def test_pairing_code_works_once_for_the_request_it_was_made_for(store):
    assert remote_auth.pairing_state(store) == "none"
    assert remote_auth.check_pairing_code(store, "txn-a", "12345678") is False
    code = remote_auth.new_pairing_code(store, txn_hash("txn-a"), now=1000)
    assert re.fullmatch(r"\d{4}-\d{4}", code)
    assert remote_auth.pairing_state(store, "txn-a", now=1001) == "ready"
    assert remote_auth.pairing_state(store, "txn-b", now=1001) == "other_request"
    assert digits(code) not in (store.get_meta("remote_pairing") or "")  # only a hash is kept
    assert remote_auth.check_pairing_code(store, "txn-b", code, now=1002) is False  # wrong request
    assert remote_auth.check_pairing_code(store, "txn-a", code, now=1002) is True
    assert remote_auth.check_pairing_code(store, "txn-a", code, now=1003) is False
    assert remote_auth.pairing_state(store, now=1003) == "none"


def test_tries_on_another_request_do_not_use_up_the_code(store):
    code = remote_auth.new_pairing_code(store, txn_hash("mine"), now=1000)
    for _ in range(remote_auth.PAIR_MAX_WRONG * 3):
        assert (
            remote_auth.check_pairing_code(store, "a-strangers", wrong_for(code), now=1001) is False
        )
        assert remote_auth.check_pairing_code(store, "", wrong_for(code), now=1001) is False
    assert remote_auth.pairing_state(store, "mine", now=1001) == "ready"
    assert remote_auth.check_pairing_code(store, "mine", code, now=1002) is True


def test_pairing_code_expires_and_locks(store):
    code = remote_auth.new_pairing_code(store, txn_hash("t"), now=1000)
    late = 1000 + remote_auth.PAIR_CODE_TTL
    assert remote_auth.check_pairing_code(store, "t", code, now=late) is False
    assert remote_auth.pairing_state(store, "t", now=late) == "expired"

    code = remote_auth.new_pairing_code(store, txn_hash("t"), now=2000)
    for _ in range(remote_auth.PAIR_MAX_WRONG):
        assert remote_auth.check_pairing_code(store, "t", wrong_for(code), now=2001) is False
    assert remote_auth.pairing_state(store, "t", now=2001) == "locked"
    assert remote_auth.check_pairing_code(store, "t", code, now=2002) is False  # too late


def test_full_width_digits_and_separators_are_read_as_the_code(store):
    code = remote_auth.new_pairing_code(store, txn_hash("t"), now=1000)
    full_width = "".join(chr(ord(ch) + 0xFEE0) if ch.isdigit() else "－" for ch in code)
    assert full_width != code
    assert remote_auth.check_pairing_code(store, "t", f" {full_width} ", now=1001) is True
    assert json.loads(store.get_meta("remote_pairing") or '{"wrong": 0}')["wrong"] == 0


# --- who may register ---------------------------------------------------------------------------


def client_info(redirect=CALLBACK, client_id="c1", name="Claude", **extra):
    redirects = redirect if isinstance(redirect, list) else [redirect]
    return OAuthClientInformationFull(
        client_id=client_id,
        client_secret="s3cret",
        redirect_uris=redirects,
        client_name=name,
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="client_secret_post",
        scope="radio",
        **extra,
    )


@pytest.mark.parametrize(
    "uri, loopback, allowed",
    [
        (CALLBACK, False, True),
        ("https://claude.com/api/mcp/auth_callback", False, True),
        ("https://claude.ai/api/mcp/auth_callback/", False, False),
        ("https://claude.ai.evil.example/api/mcp/auth_callback", False, False),
        ("https://evil.example/cb", True, False),
        ("http://localhost:3118/callback", False, False),
        ("http://localhost:3118/callback", True, True),
        ("http://127.0.0.1:50000/callback", True, True),
        ("http://user@localhost:3118/callback", True, False),
        ("http://localhost.evil.example/callback", True, False),
        ("https://localhost:3118/callback", True, False),
    ],
)
def test_redirect_addresses(uri, loopback, allowed):
    assert remote_auth.redirect_allowed(uri, loopback) is allowed


def test_only_claude_callbacks_can_register(store):
    provider = remote_auth.PairingProvider(store, BASE + "/pair")
    run(provider.register_client(client_info()))
    assert run(provider.get_client("c1")).client_name == "Claude"
    assert run(provider.get_client("nobody")) is None
    for redirects in ("https://evil.example/cb", [CALLBACK, "https://evil.example/cb"]):
        with pytest.raises(RegistrationError) as refused:
            run(provider.register_client(client_info(redirects, "c2")))
        assert refused.value.error == "invalid_redirect_uri"
    assert run(provider.get_client("c2")) is None


def test_client_registrations_are_capped_and_stale_ones_forgotten(store):
    clock = Clock()
    provider = remote_auth.PairingProvider(store, BASE + "/pair", clock=clock)
    for i in range(remote_auth.MAX_CLIENTS):
        run(provider.register_client(client_info(client_id=f"c{i}")))
    with pytest.raises(RegistrationError):
        run(provider.register_client(client_info(client_id="one-too-many")))
    clock.at += 25 * 3600  # a day later the ones that never paired make room
    run(provider.register_client(client_info(client_id="later")))
    with store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] == 1


def test_what_a_stranger_can_make_the_server_store_is_small(store):
    provider = remote_auth.PairingProvider(store, BASE + "/pair")
    with pytest.raises(RegistrationError) as refused:
        run(provider.register_client(client_info(client_id="big", name="n" * 5000)))
    assert refused.value.error == "invalid_client_metadata"
    with pytest.raises(RegistrationError):
        run(provider.register_client(client_info(client_id="big", jwks={"pad": "j" * 5000})))
    client = client_info()
    run(provider.register_client(client))

    def params(**over):
        base = {
            "state": "s", "scopes": ["radio"], "code_challenge": CHALLENGE,
            "redirect_uri": CALLBACK, "redirect_uri_provided_explicitly": True,
        }  # fmt: skip
        return AuthorizationParams(**{**base, **over})

    for bad in ({"state": "s" * 3000}, {"resource": "r" * 3000}, {"code_challenge": "c" * 500},
                {"code_challenge": "short"}):  # fmt: skip
        with pytest.raises(AuthorizeError):
            run(provider.authorize(client, params(**bad)))
    with store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_pending").fetchone()[0] == 0
        assert db.execute("SELECT MAX(length(info)) FROM oauth_clients").fetchone()[0] < 4096
    assert "txn=" in run(provider.authorize(client, params()))


# --- the whole flow over HTTP -------------------------------------------------------------------


def build(store, settings, min_gap=0):
    extra = remote.options(settings, store)
    server = FastMCP("test", **extra)

    @server.tool()
    def ping() -> str:
        return "pong"

    remote.add_pairing_page(server, extra["auth_server_provider"], store, min_gap=min_gap)
    return server, extra["auth_server_provider"]


@pytest.fixture
def web(store, settings):
    server, provider = build(store, settings)
    app = remote.BodyLimit(server.streamable_http_app())
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        client.store, client.provider = store, provider
        yield client


def register(web, redirect=CALLBACK, **extra):
    return web.post(
        "/register",
        json={
            "redirect_uris": [redirect],
            "client_name": "Claude",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_post",
            **extra,
        },
    )


def start(web, client, state="st4te"):
    """Go to /authorize and return the pairing-page transaction."""
    answer = web.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client["client_id"],
            "redirect_uri": CALLBACK,
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": state,
            "scope": "radio",
            "resource": BASE + "/mcp",
        },
    )
    assert answer.status_code == 302, answer.text
    target = urlparse(answer.headers["location"])
    assert (target.netloc, target.path) == ("127.0.0.1:8765", "/pair")
    return parse_qs(target.query)["txn"][0]


def code_for(web, txn):
    return remote_auth.new_pairing_code(web.store, txn_hash(txn))


def pair(web, txn):
    done = web.post("/pair", data={"txn": txn, "code": code_for(web, txn)})
    assert done.status_code == 302, done.text
    target = urlparse(done.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
    return parse_qs(target.query)


def token(web, client, **form):
    return web.post(
        "/token",
        data={"client_id": client["client_id"], "client_secret": client["client_secret"], **form},
    )


def tokens_for(web):
    client = register(web).json()
    back = pair(web, start(web, client))
    answer = token(
        web, client, grant_type="authorization_code", code=back["code"][0],
        redirect_uri=CALLBACK, code_verifier=VERIFIER, resource=BASE + "/mcp",
    )  # fmt: skip
    assert answer.status_code == 200, answer.text
    return client, answer.json(), back


def call_mcp(web, access=None, **headers):
    headers = {"Accept": "application/json, text/event-stream", **headers}
    if access:
        headers["Authorization"] = f"Bearer {access}"
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "0"},
        },
    }
    return web.post("/mcp", json=body, headers=headers)


def test_without_a_token_the_server_only_says_where_to_log_in(web):
    answer = call_mcp(web)
    assert answer.status_code == 401
    challenge = answer.headers["www-authenticate"]
    assert challenge.startswith("Bearer") and "resource_metadata=" in challenge
    assert call_mcp(web, "not-a-token").status_code == 401
    resource = web.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == BASE + "/mcp"
    assert [u.rstrip("/") for u in resource["authorization_servers"]] == [BASE]
    meta = web.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["registration_endpoint"] == BASE + "/register"
    assert meta["authorization_endpoint"] == BASE + "/authorize"


def test_registration_over_http_refuses_foreign_redirects_and_bulk(web):
    assert register(web).status_code == 201
    refused = register(web, "https://evil.example/cb")
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_redirect_uri"
    bulky = register(web, jwks={"pad": "j" * 8000})
    assert bulky.status_code == 400 and bulky.json()["error"] == "invalid_client_metadata"


def test_oversized_requests_are_refused_before_they_are_read(web):
    client = register(web).json()
    huge = "s" * (remote.MAX_BODY_BYTES + 10)
    answer = web.post("/authorize", data={"client_id": client["client_id"], "state": huge})
    assert answer.status_code == 413
    chunked = web.post("/register", content=(part for part in [b"{" + huge.encode(), b"}"]))
    assert chunked.status_code == 413
    # a large-but-allowed body still cannot leave a large row behind
    answer = web.post(
        "/authorize",
        data={
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": CALLBACK,
            "code_challenge": CHALLENGE, "code_challenge_method": "S256", "state": "s" * 50_000,
        },
    )  # fmt: skip
    assert answer.status_code == 302 and "error=invalid_request" in answer.headers["location"]
    assert answer.headers["location"].startswith(CALLBACK)
    with web.store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_pending").fetchone()[0] == 0


def test_full_flow_from_registration_to_a_tool_call(web):
    client, tokens, back = tokens_for(web)
    assert back["state"] == ["st4te"]
    assert (
        tokens["token_type"].lower() == "bearer" and tokens["expires_in"] == remote_auth.ACCESS_TTL
    )
    assert tokens["refresh_token"] and tokens["scope"] == "radio"
    ok = call_mcp(web, tokens["access_token"])
    assert ok.status_code == 200 and "test" in ok.text
    assert call_mcp(web, tokens["access_token"], Host="evil.example").status_code == 421
    # nothing usable is stored: no token and no code, in the database or its write-ahead log
    raw = b"".join(
        path.read_bytes()
        for path in web.store.path.parent.iterdir()
        if path.name.startswith(web.store.path.name)
    )
    assert client["client_secret"].encode() in raw  # the scan does see what was just written
    for secret in (tokens["access_token"], tokens["refresh_token"], back["code"][0]):
        assert secret.encode() not in raw
    # the authorization code worked once
    again = token(
        web, client, grant_type="authorization_code", code=back["code"][0],
        redirect_uri=CALLBACK, code_verifier=VERIFIER,
    )  # fmt: skip
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"


def test_the_pairing_page_grants_nothing_without_the_code(web):
    client = register(web).json()
    txn = start(web, client)
    page = web.get("/pair", params={"txn": txn})
    assert page.status_code == 200 and "配对码" in page.text
    assert remote_auth.request_number(txn_hash(txn)) in page.text  # the number the command shows
    assert "别人发来的链接" in page.text
    assert page.headers["x-frame-options"] == "DENY" and page.headers["cache-control"] == "no-store"
    assert web.get("/pair", params={"txn": "made-up"}).status_code == 400
    assert web.post("/pair", data={"txn": "made-up", "code": "12345678"}).status_code == 400

    none_yet = web.post("/pair", data={"txn": txn, "code": "12345678"})
    assert none_yet.status_code == 403 and "location" not in none_yet.headers
    code = code_for(web, txn)
    for _ in range(remote_auth.PAIR_MAX_WRONG):
        refused = web.post("/pair", data={"txn": txn, "code": wrong_for(code)})
        assert refused.status_code == 403 and "location" not in refused.headers
    locked = web.post("/pair", data={"txn": txn, "code": code})
    assert locked.status_code == 403 and "作废" in locked.text
    with web.store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    code = code_for(web, txn)
    done = web.post("/pair", data={"txn": txn, "code": code})
    assert done.status_code == 302
    assert web.post("/pair", data={"txn": txn, "code": code}).status_code == 400  # one approval


def test_a_strangers_real_request_can_neither_use_nor_use_up_the_owners_code(web):
    mine = start(web, register(web).json())
    theirs = start(web, register(web).json())  # anyone can get this far
    code = code_for(web, mine)
    for _ in range(remote_auth.PAIR_MAX_WRONG + 3):
        refused = web.post("/pair", data={"txn": theirs, "code": wrong_for(code)})
        assert refused.status_code == 403
    stolen_try = web.post("/pair", data={"txn": theirs, "code": code})  # even the right digits
    assert stolen_try.status_code == 403 and "不是为这次连接生成的" in stolen_try.text
    assert remote_auth.pairing_state(web.store, mine) == "ready"
    assert web.post("/pair", data={"txn": mine, "code": code}).status_code == 302


def test_the_try_limit_is_per_request(store, settings):
    server, _ = build(store, settings, min_gap=60)
    with TestClient(server.streamable_http_app(), base_url=BASE, follow_redirects=False) as web:
        web.store = store
        mine = start(web, register(web).json())
        theirs = start(web, register(web).json())
        code = code_for(web, mine)
        assert web.post("/pair", data={"txn": theirs, "code": "00000000"}).status_code == 403
        assert web.post("/pair", data={"txn": theirs, "code": "00000000"}).status_code == 429
        # the stranger hammering their own request does not slow the owner down
        assert web.post("/pair", data={"txn": mine, "code": code}).status_code == 302


def test_the_page_shows_nothing_the_client_chose(web):
    answer = register(web, client_name="<script>alert(1)</script> Claude 官方")
    page = web.get("/pair", params={"txn": start(web, answer.json())})
    assert "script" not in page.text.replace("<script", "").lower() or "<script>" not in page.text
    assert "官方" not in page.text and "alert" not in page.text


def test_pkce_and_client_secret_are_enforced(web):
    client = register(web).json()
    back = pair(web, start(web, client))
    bad_verifier = token(
        web, client, grant_type="authorization_code", code=back["code"][0],
        redirect_uri=CALLBACK, code_verifier="x" * 64,
    )  # fmt: skip
    assert bad_verifier.status_code == 400
    back = pair(web, start(web, client))
    stranger = {**client, "client_secret": "wrong"}
    refused = token(
        web, stranger, grant_type="authorization_code", code=back["code"][0],
        redirect_uri=CALLBACK, code_verifier=VERIFIER,
    )  # fmt: skip
    assert refused.status_code in (400, 401)


def test_refresh_over_http_and_the_revocation_endpoint(web):
    client, tokens, _ = tokens_for(web)
    fresh = token(web, client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert fresh.status_code == 200
    renewed = fresh.json()
    assert renewed["refresh_token"] != tokens["refresh_token"]
    assert renewed["access_token"] != tokens["access_token"]
    assert call_mcp(web, renewed["access_token"]).status_code == 200
    assert remote_auth.overview(web.store)["pairings"][0]["client"] == "Claude"

    revoked = web.post(
        "/revoke",
        data={"client_id": client["client_id"], "client_secret": client["client_secret"],
              "token": renewed["refresh_token"]},
    )  # fmt: skip
    assert revoked.status_code == 200
    assert call_mcp(web, renewed["access_token"]).status_code == 401
    gone = token(web, client, grant_type="refresh_token", refresh_token=renewed["refresh_token"])
    assert gone.status_code in (400, 401)


def test_revoking_everything_from_the_mac(web):
    client, tokens, _ = tokens_for(web)
    assert remote_auth.revoke_everything(web.store) == {"pairings_ended": 1}
    assert call_mcp(web, tokens["access_token"]).status_code == 401
    assert remote_auth.overview(web.store) == {
        "pairing_code": "none",
        "waiting_requests": 0,
        "pairings": [],
        "clients": 0,
    }


def test_the_real_server_in_remote_mode_demands_a_token(tmp_path):
    """The server Claude will actually talk to (not a stand-in), built the way
    ``remote serve`` builds it."""
    script = (
        "from starlette.testclient import TestClient\n"
        "from applemusic_mcp import safe_server\n"
        "from applemusic_mcp.radio import remote\n"
        "assert safe_server.mcp.settings.auth is not None\n"
        "app = remote.BodyLimit(safe_server.mcp.streamable_http_app())\n"
        "with TestClient(app, base_url='http://127.0.0.1:8765') as c:\n"
        "    r = c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},\n"
        "               headers={'Accept': 'application/json, text/event-stream'})\n"
        "    print(r.status_code, 'resource_metadata=' in r.headers.get('www-authenticate', ''))\n"
    )
    env = {
        **os.environ,
        "APPLEMUSIC_RADIO_REMOTE": "1",
        "APPLEMUSIC_RADIO_DIR": str(tmp_path),
        "APPLEMUSIC_NO_KEYRING": "1",
    }
    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.stdout.strip().splitlines()[-1] == "401 True", done.stderr[-400:]


def test_a_restart_does_not_strand_a_connected_client(store, settings):
    """Found live: after the server restarted, Claude kept sending the session id
    it had been given before, and a server that tracks sessions answered 400."""
    server, _ = build(store, settings)
    with TestClient(server.streamable_http_app(), base_url=BASE, follow_redirects=False) as web:
        web.store = store
        _, tokens, _ = tokens_for(web)
        assert call_mcp(web, tokens["access_token"]).status_code == 200
    restarted, _ = build(store, settings)  # a new process: nothing in memory survives
    with TestClient(restarted.streamable_http_app(), base_url=BASE) as web:
        listing = web.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {tokens['access_token']}",
                "mcp-session-id": "a-session-from-before-the-restart",
                "mcp-protocol-version": "2025-06-18",
            },
        )
        assert listing.status_code == 200 and "ping" in listing.text


def test_serving_refuses_a_server_built_without_oauth():
    with pytest.raises(remote.RemoteConfigError):
        remote.serve(FastMCP("no auth"))


# --- token lifetimes, with a clock ----------------------------------------------------------------


def paired(store, clock):
    provider = remote_auth.PairingProvider(store, BASE + "/pair", clock=clock)
    client = client_info()
    run(provider.register_client(client))
    params = AuthorizationParams(
        state="s", scopes=["radio"], code_challenge=CHALLENGE, redirect_uri=CALLBACK,
        redirect_uri_provided_explicitly=True, resource=BASE + "/mcp",
    )  # fmt: skip
    txn = parse_qs(urlparse(run(provider.authorize(client, params))).query)["txn"][0]
    waiting = provider.pending(txn)
    assert waiting["number"] == remote_auth.request_number(txn_hash(txn))
    assert waiting["started_at"] == clock.at
    _, code, state = provider.approve(txn)
    assert state == "s" and provider.approve(txn) is None
    loaded = run(provider.load_authorization_code(client, code))
    assert loaded.code_challenge == CHALLENGE and loaded.resource == BASE + "/mcp"
    return provider, client, run(provider.exchange_authorization_code(client, loaded)), loaded


def test_codes_and_requests_expire(store):
    clock = Clock()
    provider = remote_auth.PairingProvider(store, BASE + "/pair", clock=clock)
    client = client_info()
    run(provider.register_client(client))
    params = AuthorizationParams(
        state=None, scopes=None, code_challenge=CHALLENGE, redirect_uri=CALLBACK,
        redirect_uri_provided_explicitly=True,
    )  # fmt: skip
    txn = parse_qs(urlparse(run(provider.authorize(client, params))).query)["txn"][0]
    assert [w["number"] for w in remote_auth.waiting_requests(store, clock.at)] == [
        remote_auth.request_number(txn_hash(txn))
    ]
    clock.at += remote_auth.PENDING_TTL
    assert provider.pending(txn) is None and provider.approve(txn) is None
    assert remote_auth.waiting_requests(store, clock.at) == []

    txn = parse_qs(urlparse(run(provider.authorize(client, params))).query)["txn"][0]
    _, code, _ = provider.approve(txn)
    loaded = run(provider.load_authorization_code(client, code))
    assert loaded.scopes == ["radio"]  # the default when the client asked for none
    assert run(provider.load_authorization_code(client_info(client_id="other"), code)) is None
    clock.at += remote_auth.CODE_TTL
    with pytest.raises(TokenError):
        run(provider.exchange_authorization_code(client, loaded))


def test_access_lasts_an_hour_and_the_pairing_thirty_idle_days(store):
    clock = Clock()
    provider, client, tokens, loaded = paired(store, clock)
    with pytest.raises(TokenError):  # the code is used up
        run(provider.exchange_authorization_code(client, loaded))
    assert run(provider.load_access_token(tokens.access_token)).scopes == ["radio"]
    clock.at += remote_auth.ACCESS_TTL
    assert run(provider.load_access_token(tokens.access_token)) is None

    # used every 29 days it keeps going; left alone for 30 it ends
    current = tokens.refresh_token
    for _ in range(3):
        clock.at += 29 * 24 * 3600
        held = run(provider.load_refresh_token(client, current))
        assert held.expires_at > clock.at
        current = run(provider.exchange_refresh_token(client, held, ["radio"])).refresh_token
    clock.at += remote_auth.REFRESH_IDLE_TTL
    held = run(provider.load_refresh_token(client, current))
    assert held.expires_at <= clock.at  # the SDK refuses an expired token; so does the exchange
    with pytest.raises(TokenError):
        run(provider.exchange_refresh_token(client, held, ["radio"]))


def live_refresh_tokens(store, at):
    with store.read() as db:
        return db.execute(
            "SELECT COUNT(*) FROM oauth_tokens WHERE kind='refresh' AND revoked_at IS NULL "
            "AND rotated_at IS NULL AND expires_at > ?",
            (at,),
        ).fetchone()[0]


def test_repeating_a_refresh_gives_the_same_answer_not_a_second_branch(store):
    clock = Clock()
    provider, client, tokens, _ = paired(store, clock)
    first = run(provider.load_refresh_token(client, tokens.refresh_token))
    second = run(provider.exchange_refresh_token(client, first, ["radio"]))
    clock.at += 10  # the answer got lost and the client asks again
    retry = run(provider.load_refresh_token(client, tokens.refresh_token))
    again = run(provider.exchange_refresh_token(client, retry, ["radio"]))
    assert (again.access_token, again.refresh_token) == (second.access_token, second.refresh_token)
    assert live_refresh_tokens(store, clock.at) == 1  # one way forward, however often it is asked
    assert run(provider.load_access_token(second.access_token)) is not None


def test_after_a_restart_a_retry_replaces_the_earlier_successor(store):
    clock = Clock()
    provider, client, tokens, _ = paired(store, clock)
    first = run(provider.load_refresh_token(client, tokens.refresh_token))
    second = run(provider.exchange_refresh_token(client, first, ["radio"]))
    clock.at += 10
    restarted = remote_auth.PairingProvider(store, BASE + "/pair", clock=clock)  # memory is gone
    retry = run(restarted.load_refresh_token(client, tokens.refresh_token))
    third = run(restarted.exchange_refresh_token(client, retry, ["radio"]))
    assert third.refresh_token != second.refresh_token
    assert live_refresh_tokens(store, clock.at) == 1
    assert run(restarted.load_access_token(second.access_token)) is None
    assert run(restarted.load_access_token(third.access_token)) is not None
    # the successor that gave way turns up after all: two parties hold tokens, so it all ends
    assert run(restarted.load_refresh_token(client, second.refresh_token)) is None
    assert run(restarted.load_access_token(third.access_token)) is None
    assert run(restarted.load_refresh_token(client, third.refresh_token)) is None
    assert remote_auth.overview(store, clock.at)["pairings"] == []


def test_a_replaced_refresh_token_coming_back_later_ends_the_pairing(store):
    clock = Clock()
    provider, client, tokens, _ = paired(store, clock)
    first = run(provider.load_refresh_token(client, tokens.refresh_token))
    second = run(provider.exchange_refresh_token(client, first, ["radio"]))
    clock.at += remote_auth.REFRESH_REUSE_GRACE + 1  # long after: it can only be a copy
    assert run(provider.load_refresh_token(client, tokens.refresh_token)) is None
    assert run(provider.load_access_token(second.access_token)) is None
    assert run(provider.load_refresh_token(client, second.refresh_token)) is None
    assert remote_auth.overview(store, clock.at)["pairings"] == []


def test_another_client_cannot_use_someone_elses_tokens(store):
    clock = Clock()
    provider, client, tokens, _ = paired(store, clock)
    other = client_info(client_id="other")
    run(provider.register_client(other))
    assert run(provider.load_refresh_token(other, tokens.refresh_token)) is None
    held = run(provider.load_refresh_token(client, tokens.refresh_token))
    with pytest.raises(TokenError):
        run(provider.exchange_refresh_token(other, held, ["radio"]))
    # ...and that attempt did not end the real owner's pairing
    assert run(provider.load_access_token(tokens.access_token)) is not None


def test_revoking_one_token_ends_its_whole_pairing(store):
    clock = Clock()
    provider, client, tokens, _ = paired(store, clock)
    held = run(provider.load_refresh_token(client, tokens.refresh_token))
    run(provider.revoke_token(held))
    assert run(provider.load_access_token(tokens.access_token)) is None
    assert run(provider.load_refresh_token(client, tokens.refresh_token)) is None


# --- on the Mac ---------------------------------------------------------------------------------


def test_pair_command_makes_a_code_for_the_waiting_request(store, monkeypatch, capsys):
    from applemusic_mcp.radio import cli

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    assert cli.main(["remote", "pair"]) == 1  # nothing is waiting: no code is made
    assert "还没有等待中的连接请求" in capsys.readouterr().out
    assert remote_auth.pairing_state(store) == "none"

    provider = remote_auth.PairingProvider(store, BASE + "/pair")
    client = client_info()
    run(provider.register_client(client))
    params = AuthorizationParams(
        state="s", scopes=["radio"], code_challenge=CHALLENGE, redirect_uri=CALLBACK,
        redirect_uri_provided_explicitly=True,
    )  # fmt: skip
    first = parse_qs(urlparse(run(provider.authorize(client, params))).query)["txn"][0]
    assert cli.main(["remote", "pair"]) == 0
    shown = capsys.readouterr().out
    assert remote_auth.request_number(txn_hash(first)) in shown
    code = re.search(r"\d{4}-\d{4}", shown).group()
    assert remote_auth.check_pairing_code(store, first, code) is True

    second = parse_qs(urlparse(run(provider.authorize(client, params))).query)["txn"][0]
    assert cli.main(["remote", "pair"]) == 1  # two are waiting: say which one
    listing = capsys.readouterr().out
    assert "--request" in listing and remote_auth.request_number(txn_hash(second)) in listing
    number = remote_auth.request_number(txn_hash(second))
    if number != remote_auth.request_number(txn_hash(first)):
        assert cli.main(["remote", "pair", "--request", number.lower()]) == 0
        code = re.search(r"\d{4}-\d{4}", capsys.readouterr().out).group()
        assert remote_auth.check_pairing_code(store, first, code) is False
        assert remote_auth.check_pairing_code(store, second, code) is True

    assert cli.main(["remote", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["is_public"] is False and status["waiting_requests"] == 2
    assert cli.main(["remote", "revoke"]) == 0
    assert json.loads(capsys.readouterr().out) == {"pairings_ended": 0}
    assert remote_auth.waiting_requests(store) == []


def test_a_confirmation_is_short_lived(store, monkeypatch):
    from applemusic_mcp import safe_server as safe

    now = [1_800_000_000.0]
    monkeypatch.setattr(safe.time, "time", lambda: now[0])
    token = safe._confirm_token(store, "library_remove", "900")
    assert safe._confirmed(store, "library_remove", "900", token)
    assert not safe._confirmed(store, "library_remove", "901", token)
    assert not safe._confirmed(store, "rollback", "900", token)
    now[0] += safe.CONFIRM_WINDOW  # the next window still accepts it
    assert safe._confirmed(store, "library_remove", "900", token)
    now[0] += safe.CONFIRM_WINDOW  # after that it has to be previewed again
    assert not safe._confirmed(store, "library_remove", "900", token)
