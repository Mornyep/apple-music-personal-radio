import pytest

from applemusic_mcp import safe_server as safe


def test_capabilities_does_not_claim_live_acceptance():
    result = safe.music_capabilities()
    assert not result["live_account_verified"]


@pytest.mark.parametrize(
    "function,kwargs",
    [
        (safe.music_library, {"action": "remove"}),
        (safe.music_catalog, {"action": "delete"}),
        (safe.music_discover, {"action": "reset"}),
        (safe.music_playlist_result, {"plan_id": "x", "action": "create"}),
        (safe.music_playback, {"action": "delete"}),
    ],
)
def test_no_mutation_escape(function, kwargs):
    assert "error" in str(function(**kwargs)).lower()


def test_read_limit_and_export_boundary(monkeypatch):
    seen = []
    monkeypatch.setattr(safe.upstream, "library", lambda **kw: seen.append(kw) or "ok")
    assert safe.music_library(limit=0).startswith("Error")
    assert not seen
    assert safe.music_library(limit=10) == "ok"
    assert seen[0]["format"] == "json"
    assert "export" not in seen[0]


def test_native_playback_does_not_call_library_writes(monkeypatch):
    monkeypatch.setattr(safe.asc, "play_playlist", lambda name: (True, "accepted"))
    result = safe.music_playback(action="playlist", name="Night")
    assert result["status"] == "command_returned"
    assert not result["audible_playback_verified"]


def test_opaque_backend_errors(monkeypatch):
    def unavailable():
        raise RuntimeError("token=do-not-expose")

    monkeypatch.setattr(safe, "service", unavailable)
    assert safe.music_plan_playlist("N", "", ["1"], "long-key-1") == {
        "status": "error",
        "code": "LOCAL_OPERATION_FAILED",
    }
