"""Regression checks for upstream test helpers that previously escaped isolation."""

import pytest

from applemusic_mcp import safari, safari_player
from tests import conftest


def test_safari_cookie_read_has_no_live_boundary():
    ok, message = safari.media_user_token()
    assert ok is False
    assert "Test-isolated Safari session" in message


def test_safari_player_alias_is_guarded():
    with pytest.raises(RuntimeError, match="Blocked real AppleScript"):
        safari_player.run_applescript("must never reach a native process")


def test_test_cleanup_is_opt_in(monkeypatch):
    monkeypatch.delenv("APPLEMUSIC_ALLOW_TEST_CLEANUP", raising=False)

    def forbidden():
        pytest.fail("Ordinary test cleanup must not inspect or mutate Music.app")

    monkeypatch.setattr(conftest.asc, "is_available", forbidden)
    conftest._sweep_test_debris()


def test_real_keychain_is_unreachable_from_tests():
    import keyring

    from applemusic_mcp import auth

    assert auth._keyring is not keyring
    assert isinstance(auth._keyring, conftest._MemoryKeyring)


def test_file_mode_never_deletes_a_keychain_entry(monkeypatch):
    """Regression: with APPLEMUSIC_NO_KEYRING=1 a token write went to a file and
    then deleted the same-named Keychain entry — the real token, once tokens moved
    into the Keychain."""
    from applemusic_mcp import auth

    deleted = []

    class Spy(conftest._MemoryKeyring):
        def delete_password(self, service, key):
            deleted.append((service, key))
            super().delete_password(service, key)

    spy = Spy()
    spy.items[("applemusic-mcp", "music_user_token")] = "the real one"
    monkeypatch.setattr(auth, "_keyring", spy)
    monkeypatch.setenv("APPLEMUSIC_NO_KEYRING", "1")
    monkeypatch.setattr(auth.sys, "platform", "darwin")

    auth.save_user_token("written by a test")
    auth.secret_set("harvested_token", "{}")

    assert deleted == []
    assert spy.items[("applemusic-mcp", "music_user_token")] == "the real one"
    assert auth.get_user_token() == "written by a test"  # the file, not the keychain


def test_no_background_dj_run_can_start_from_a_test():
    from applemusic_mcp import safe_server

    with pytest.raises(RuntimeError, match="Blocked"):
        safe_server._spawn_edition("night")
