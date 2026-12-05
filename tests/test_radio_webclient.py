import logging

import pytest

from applemusic_mcp import auth
from applemusic_mcp.radio import webclient
from applemusic_mcp.radio.webclient import WebClient, WebError

USER = "SENTINEL-USER-TOKEN-do-not-leak-0123456789"
DEV = "SENTINEL-DEV-TOKEN-do-not-leak-0123456789"


class Response:
    def __init__(self, status=200, body=None, text="", raises=False):
        self.status_code, self._body, self.text, self._raises = status, body, text, raises

    def json(self):
        if self._raises:
            raise ValueError("not json " + USER)
        return self._body


class Session:
    def __init__(self, *responses, error=None):
        self.responses, self.error, self.calls, self.methods = list(responses), error, [], []

    def request(self, method, url, **kwargs):
        self.methods.append(method)
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self.responses.pop(0)


@pytest.fixture(autouse=True)
def tokens(monkeypatch):
    monkeypatch.setattr(auth, "resolve_web_token", lambda: DEV)
    monkeypatch.setattr(auth, "get_user_token", lambda: USER)


def test_get_sends_tokens_only_as_headers_to_the_fixed_host():
    session = Session(Response(body={"data": []}))
    client = WebClient(session=session)
    assert client.get("/v1/me/storefront", {"limit": 1}) == {"data": []}
    url, kwargs = session.calls[0]
    assert url == "https://amp-api.music.apple.com/v1/me/storefront"
    assert kwargs["headers"]["Music-User-Token"] == USER
    assert kwargs["headers"]["Authorization"] == f"Bearer {DEV}"
    assert kwargs["allow_redirects"] is False and kwargs["timeout"] == webclient.TIMEOUT
    assert USER not in url and USER not in str(kwargs["params"])


@pytest.mark.parametrize(
    "path",
    ["https://evil.example/v1/x", "/v2/me", "v1/me", "/v1/x?next=https://evil.example", None],
)
def test_unsafe_paths_are_refused_before_any_request(path):
    session = Session()
    with pytest.raises(WebError, match="UNSAFE_PATH"):
        WebClient(session=session).get(path)
    assert session.calls == []


def test_next_link_with_query_is_accepted():
    session = Session(Response(body={"data": [1]}))
    WebClient(session=session).get("/v1/me/recent/played/tracks?offset=30")
    assert session.calls[0][0].endswith("/v1/me/recent/played/tracks?offset=30")


@pytest.mark.parametrize(
    "status, code",
    [
        (401, "SESSION_EXPIRED"),
        (403, "SESSION_EXPIRED"),
        (429, "THROTTLED"),
        (500, "HTTP_500"),
        (404, "HTTP_404"),
        (302, "HTTP_302"),
    ],
)
def test_status_codes_become_short_codes(status, code):
    body_with_secret = f'{{"errors": "{USER}"}}'
    client = WebClient(session=Session(Response(status=status, text=body_with_secret)))
    with pytest.raises(WebError) as info:
        client.get("/v1/me/storefront")
    assert info.value.code == code
    assert USER not in str(info.value) and DEV not in str(info.value)


def test_transport_error_text_is_not_propagated():
    boom = RuntimeError(f"connection failed with headers Music-User-Token={USER}")
    client = WebClient(session=Session(error=boom))
    with pytest.raises(WebError) as info:
        client.get("/v1/me/storefront")
    assert str(info.value) == "REQUEST_FAILED"
    assert info.value.__cause__ is None and info.value.__suppress_context__ is True


def test_invalid_json_and_non_object_bodies():
    with pytest.raises(WebError, match="INVALID_RESPONSE") as info:
        WebClient(session=Session(Response(raises=True))).get("/v1/me/storefront")
    assert USER not in str(info.value)
    with pytest.raises(WebError, match="INVALID_RESPONSE"):
        WebClient(session=Session(Response(body=[1, 2]))).get("/v1/me/storefront")


def test_budget_is_enforced_without_sending():
    session = Session(Response(body={}), Response(body={}))
    client = WebClient(session=session, budget=1)
    client.get("/v1/me/storefront")
    with pytest.raises(WebError, match="BUDGET_EXHAUSTED"):
        client.get("/v1/me/storefront")
    assert len(session.calls) == 1 and client.requests == 1


def test_missing_login_is_a_code_not_a_traceback(monkeypatch):
    def missing():
        raise FileNotFoundError("Music user token not found")

    monkeypatch.setattr(auth, "get_user_token", missing)
    session = Session()
    with pytest.raises(WebError, match="LOGIN_REQUIRED"):
        WebClient(session=session).get("/v1/me/storefront")
    assert session.calls == []


def test_nothing_is_logged_with_tokens(caplog):
    caplog.set_level(logging.DEBUG)
    client = WebClient(session=Session(Response(status=500, text=USER), Response(body={})))
    with pytest.raises(WebError):
        client.get("/v1/me/storefront")
    client.get("/v1/me/storefront")
    assert USER not in caplog.text and DEV not in caplog.text


def test_client_has_no_write_methods():
    assert not any(hasattr(WebClient, verb) for verb in ("post", "put", "patch", "delete"))


# --- the account writer -----------------------------------------------------------------


def test_writer_favourite_and_unfavourite_are_the_verified_calls():
    from applemusic_mcp.radio.writer import AccountWriter

    session = Session(Response(status=202), Response(status=204))
    for response in session.responses:
        response.content = b""
    writer = AccountWriter(session=session)
    writer.favorite("6831689093")
    writer.unfavorite("6831689093")
    assert session.methods == ["POST", "DELETE"]
    for url, kwargs in session.calls:
        assert url == "https://amp-api.music.apple.com/v1/me/favorites"
        assert kwargs["params"] == {"ids[songs]": "6831689093"}
        assert kwargs["allow_redirects"] is False


@pytest.mark.parametrize("bad", ["", "abc", "12 34", "1;DROP", None, "i.abc"])
def test_writer_refuses_anything_that_is_not_a_catalog_id(bad):
    from applemusic_mcp.radio.writer import AccountWriter

    session = Session()
    writer = AccountWriter(session=session)
    for operation in (writer.favorite, writer.unfavorite, writer.is_favorite):
        with pytest.raises(WebError, match="INVALID_SONG_ID"):
            operation(bad)
    assert session.calls == []


def test_writer_reads_back_state():
    from applemusic_mcp.radio.writer import AccountWriter

    rated = {"data": [{"id": "1", "attributes": {"value": 1}}]}
    in_lib = {"data": [{"id": "1", "relationships": {"library": {"data": [{"id": "i.1"}]}}}]}
    not_in = {"data": [{"id": "1", "relationships": {"library": {"data": []}}}]}
    writer = AccountWriter(
        session=Session(
            Response(body=rated), Response(status=404), Response(body=in_lib), Response(body=not_in)
        )
    )
    assert writer.is_favorite("1") is True and writer.is_favorite("1") is False
    assert writer.in_library("1", "jp") is True and writer.in_library("1", "jp") is False
    with pytest.raises(WebError, match="STOREFRONT_UNAVAILABLE"):
        writer.in_library("1", "../x")


def test_writer_has_only_named_operations():
    from applemusic_mcp.radio.writer import AccountWriter

    public = {n for n in dir(AccountWriter) if not n.startswith("_")}
    assert public == {
        "get",
        "favorite",
        "unfavorite",
        "is_favorite",
        "in_library",
        "in_library_ids",
        "create_playlist",
        "replace_tracks",
        "update_details",
        "playlist_state",
        "remove_library_song",
        "library_favorite",  # a read: is the library copy of a song starred
    }


def test_remove_library_song_takes_one_library_id_only():
    from applemusic_mcp.radio.writer import AccountWriter

    response = Response(status=204)
    response.content = b""
    session = Session(response)
    writer = AccountWriter(session=session)
    writer.remove_library_song("i.AbCdEf123")
    url, _ = session.calls[0]
    assert session.methods == ["DELETE"] and url.endswith("/v1/me/library/songs/i.AbCdEf123")
    for bad in (
        "1440857781",
        "i.x",
        "p.AbCdEf123",
        "i.AbCdEf123/../x",
        "",
        None,
        "i.AbCdEf123?x=1",
    ):
        with pytest.raises(WebError, match="INVALID_LIBRARY_ID"):
            writer.remove_library_song(bad)
    assert len(session.calls) == 1
