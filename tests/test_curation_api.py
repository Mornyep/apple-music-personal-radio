from unittest.mock import Mock

import pytest

from applemusic_mcp import auth
from applemusic_mcp.curation import CurationError
from applemusic_mcp.curation_api import AppleCurationAPI


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(auth, "get_user_token", lambda: "private-user-token")
    monkeypatch.setattr(auth, "get_developer_token", lambda: "private-dev-token")
    return AppleCurationAPI(session=Mock())


def response(data, status=200):
    return Mock(status_code=status, json=lambda: data)


def test_create_is_one_ordered_post(api):
    api.session.request.return_value = response({"data": [{"id": "p.result"}]}, 201)
    assert api.create({"name": "Night", "description": "", "song_ids": ["2", "1"]}) == "p.result"
    call = api.session.request.call_args
    assert call.args[0] == "POST"
    assert call.kwargs["allow_redirects"] is False
    assert call.kwargs["json"]["attributes"]["isPublic"] is False
    assert call.kwargs["json"]["relationships"]["tracks"]["data"] == [
        {"id": "2", "type": "songs"},
        {"id": "1", "type": "songs"},
    ]


def test_account_storefront_and_ordered_resolution(api):
    api.session.request.side_effect = [
        response({"data": [{"id": "jp"}]}),
        response(
            {
                "data": [
                    {"id": x, "type": "songs", "attributes": {"playParams": {"id": x}}}
                    for x in ["2", "1"]
                ]
            }
        ),
    ]
    assert [x["id"] for x in api.resolve(["1", "2"])] == ["1", "2"]
    assert "/catalog/jp/" in api.session.request.call_args.args[1]


def metadata():
    return response(
        {
            "data": [
                {
                    "id": "p.result",
                    "attributes": {
                        "name": "Night",
                        "description": {"standard": "Sequence"},
                        "isPublic": False,
                    },
                }
            ]
        }
    )


def tracks(song_id, next_path=None):
    body = {
        "data": [{"type": "library-songs", "attributes": {"playParams": {"catalogId": song_id}}}]
    }
    if next_path:
        body["next"] = next_path
    return response(body)


def test_readback_paginates_in_order(api):
    api.session.request.side_effect = [
        metadata(),
        tracks("2", "/v1/me/library/playlists/p.result/tracks?offset=1"),
        tracks("1"),
    ]
    assert api.read("p.result") == {
        "name": "Night",
        "description": "Sequence",
        "song_ids": ["2", "1"],
        "complete": True,
        "is_public": False,
    }


def test_partial_page_never_becomes_empty_success(api):
    api.session.request.side_effect = [metadata(), tracks("2", "/v1/next"), response({}, 500)]
    with pytest.raises(CurationError, match="APPLE_HTTP_500"):
        api.read("p.result")


def test_credentials_never_follow_foreign_pagination(api):
    api.session.request.side_effect = [metadata(), tracks("2", "https://evil.example/v1/steal")]
    with pytest.raises(CurationError, match="UNSAFE_API_URL"):
        api.read("p.result")
    assert api.session.request.call_count == 2


@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
def test_http_errors_no_retry_and_no_body_leak(api, status):
    api.session.request.return_value = response({"secret": "private-user-token"}, status)
    with pytest.raises(CurationError, match=f"APPLE_HTTP_{status}"):
        api.create({"name": "N", "description": "", "song_ids": ["1"]})
    assert api.session.request.call_count == 1


def test_missing_track_identity_fails_closed(api):
    api.session.request.side_effect = [metadata(), response({"data": [{"type": "library-songs"}]})]
    with pytest.raises(CurationError, match="CATALOG_ID_UNAVAILABLE"):
        api.read("p.result")
