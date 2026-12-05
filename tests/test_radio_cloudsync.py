"""Sealed state bundles: round trip, wrong key, OAuth rows stay home."""

import sqlite3

import pytest

from applemusic_mcp.radio import cloudsync as cs


def _db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE editions (id INTEGER, title TEXT)")
    db.execute("INSERT INTO editions VALUES (1, '周五晴')")
    db.execute("CREATE TABLE oauth_tokens (token TEXT)")
    db.execute("INSERT INTO oauth_tokens VALUES ('secret')")
    db.commit()
    db.close()


def test_round_trip_keeps_data_and_drops_oauth(tmp_path):
    _db(tmp_path / "radio.sqlite3")
    (tmp_path / "config.toml").write_text('dj_model = "x"\n')
    key = cs.new_key()
    blob = cs.pack(tmp_path / "radio.sqlite3", tmp_path / "config.toml", key)
    assert blob.startswith(cs.MAGIC) and b"secret" not in blob and "周五晴".encode() not in blob
    out = tmp_path / "out"
    assert sorted(cs.unpack(blob, key, out)) == ["config.toml", "radio.sqlite3"]
    db = sqlite3.connect(out / "radio.sqlite3")
    assert db.execute("SELECT title FROM editions").fetchall() == [("周五晴",)]
    assert db.execute("SELECT count(*) FROM oauth_tokens").fetchone() == (0,)
    assert (out / "config.toml").read_text() == 'dj_model = "x"\n'


def test_wrong_key_and_tampering_are_refused(tmp_path):
    _db(tmp_path / "radio.sqlite3")
    blob = cs.pack(tmp_path / "radio.sqlite3", tmp_path / "missing.toml", cs.new_key())
    with pytest.raises(cs.BundleError, match="WRONG_KEY"):
        cs.unpack(blob, cs.new_key(), tmp_path / "a")
    key = cs.new_key()
    blob = bytearray(cs.pack(tmp_path / "radio.sqlite3", tmp_path / "missing.toml", key))
    blob[-1] ^= 1
    with pytest.raises(cs.BundleError):
        cs.unpack(bytes(blob), key, tmp_path / "b")
    with pytest.raises(cs.BundleError, match="NOT_A_BUNDLE"):
        cs.unpack(b"hello", key, tmp_path / "c")
    with pytest.raises(cs.BundleError, match="BAD_KEY"):
        cs.unpack(bytes(blob), "short", tmp_path / "d")
