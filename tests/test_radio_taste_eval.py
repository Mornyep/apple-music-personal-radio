"""Replaying past editions: cascade labels, one play counted once, no leakage, and a
report that names nothing."""

import datetime as dt
import hashlib
import json
import re

import pytest

from applemusic_mcp.radio import cli, editions
from applemusic_mcp.radio.store import Store, set_meta
from applemusic_mcp.radio.taste import evaluate, registry
from applemusic_mcp.radio.taste.readonly import DatabaseNotFound, ReadOnlyStore
from tests.radio_helpers import NOW, add_track

BASE = dt.datetime(2026, 11, 12, 6, 0)
SECRET_NAME, SECRET_ARTIST = "ZebraSecretSong", "QuuxSecretArtist"


def stamp(hours: float) -> str:
    return (BASE + dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "radio.sqlite3")
    with store.tx() as db:
        set_meta(db, "local_baseline_at", NOW)
    return store


def on_air(store, theme, day, ids, published_at):
    edition_id = editions.record(
        store, theme=theme, day=day, origin="dj", status="ready", title=f"{SECRET_NAME} title",
        description="…", track_ids=[str(i) for i in ids],
    )  # fmt: skip
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET status='published', published_at=? WHERE id=?",
            (published_at, edition_id),
        )
    return edition_id


def songs(store, ids, plays=lambda cid: 0):
    with store.tx() as db:
        for cid in ids:
            add_track(db, cid, name=f"{SECRET_NAME} {cid}", artist=SECRET_ARTIST, plays=plays(cid))


def heard(store, cid, at, count=1):
    """A Music.app counter change for song ``cid`` (its counter already includes it)."""
    with store.tx() as db:
        db.execute(
            "INSERT INTO play_events(source, kind, persistent_id, occurred_at, count) "
            "VALUES('mac_delta', 'play', ?, ?, ?)",
            (f"P{cid}", at, count),
        )


def labels_of(store):
    found, counts = evaluate.cases(store)
    return {c.edition: c.labels for c in found}, counts


# ------------------------------------------------------------------ labels


def test_inside_the_listening_run_heard_is_1_and_passed_over_is_0_after_it_missing(store):
    ids = list(range(101, 109))
    songs(store, ids, plays=lambda cid: 1 if cid in (101, 102, 104, 105) else 0)
    first = on_air(store, "commute", "2026-11-12", ids, stamp(0))
    on_air(store, "commute", "2026-11-13", [999], stamp(24))
    for cid, h in ((101, 1), (102, 2), (104, 3), (105, 4)):
        heard(store, cid, stamp(h))
    got, counts = labels_of(store)
    assert got[first] == {"101": 1, "102": 1, "103": 0, "104": 1, "105": 1}  # 106-108 missing
    assert counts["slots"]["missing"] == 3 and counts["slots"]["labelled"] == 5
    assert counts["editions"]["still_on_air"] == 1  # the one after it


def test_an_edition_without_a_run_and_one_before_the_history_give_no_labels(store):
    ids = list(range(101, 107))
    songs(store, ids, plays=lambda cid: 1)
    lone = on_air(store, "commute", "2026-11-12", ids, stamp(0))
    on_air(store, "commute", "2026-11-13", [999], stamp(24))
    heard(store, 101, stamp(1))
    heard(store, 106, stamp(2))  # two songs, far apart: no run
    early = on_air(store, "night", "2026-11-01", [101], "2026-11-01T12:00:00Z")
    on_air(store, "night", "2026-11-02", [999], "2026-11-02T12:00:00Z")
    got, counts = labels_of(store)
    assert lone not in got and early not in got
    assert counts["editions"]["without_listening_run"] == 1
    assert counts["editions"]["before_history"] == 1


def test_one_play_is_not_counted_in_two_editions_on_air_at_once(store):
    a_ids = [101, 102, 103, 104, 105, 106, 107]
    songs(store, [*a_ids, 201, 202], plays=lambda cid: 1 if cid in (101, 102, 103, 107) else 0)
    a = on_air(store, "commute", "2026-11-12", a_ids, stamp(0))
    on_air(store, "commute", "2026-11-13", [999], stamp(24))
    # another show, on air at the same time, also has song 107
    b = on_air(store, "night", "2026-11-12", [201, 107, 202], stamp(2))
    on_air(store, "night", "2026-11-13", [998], stamp(26))
    for cid, h in ((101, 1), (102, 2), (103, 3), (107, 5)):
        heard(store, cid, stamp(h))
    got, counts = labels_of(store)
    # Without the rule, the play of 107 would stretch A's run to position 7 and make
    # 104-106 "passed over"; it would also count as heard in B.
    assert got[a] == {"101": 1, "102": 1, "103": 1}
    assert "107" not in got.get(b, {})
    assert counts["slots"]["concurrent"] == 0  # 107 lies outside A's run now, so it is missing
    # Inside a run it is left out (not a negative), and counted as such.
    songs(store, [301, 302, 303, 304])
    c = on_air(store, "lunch", "2026-11-14", [301, 107, 302, 303], stamp(49))
    on_air(store, "lunch", "2026-11-15", [997], stamp(73))
    d = on_air(store, "evening", "2026-11-14", [107], stamp(50))
    on_air(store, "evening", "2026-11-15", [996], stamp(74))
    with store.tx() as db:
        db.execute("UPDATE local_tracks SET played_count=1 WHERE persistent_id IN ('P301','P302','P303')")
    for cid, h in ((301, 51), (302, 53), (303, 54)):
        heard(store, cid, stamp(h))
    got, counts = labels_of(store)
    assert got[c] == {"301": 1, "302": 1, "303": 1}
    assert counts["slots"]["concurrent"] == 1 and d not in got


def test_the_same_song_under_another_id_on_air_elsewhere_is_concurrent_too(store):
    ids = [101, 102, 103, 104]
    songs(store, ids, plays=lambda cid: 1)
    with store.tx() as db:  # 902 is 102 under another catalog id
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES(?,?,?,?)",
            ("902", f"{SECRET_NAME} 102", SECRET_ARTIST, NOW),
        )
    a = on_air(store, "commute", "2026-11-12", ids, stamp(0))
    on_air(store, "commute", "2026-11-13", [999], stamp(24))
    on_air(store, "night", "2026-11-12", [902], stamp(1))
    on_air(store, "night", "2026-11-13", [998], stamp(25))
    for cid, h in ((101, 1), (102, 2), (103, 3), (104, 4)):
        heard(store, cid, stamp(h))
    got, _ = labels_of(store)
    assert got[a] == {"101": 1, "103": 1, "104": 1}


# ------------------------------------------------------------------ scoring


def season(store, editions_count=6, theme="commute", before=20):
    """Back-to-back editions of one show, eight songs each. The songs at positions
    1, 3, 5 and 6 were played ``before`` times before and are heard; the new ones at
    2 and 4 are passed over; 7 and 8 come after the run."""
    out = []
    for e in range(editions_count):
        base = 1000 + 100 * e
        ids = [base + i for i in range(1, 9)]
        heard_ids = [ids[0], ids[2], ids[4], ids[5]]  # positions 1, 3, 5, 6
        songs(store, ids, plays=lambda cid, h=heard_ids: before + 1 if cid in h else 0)
        out.append(on_air(store, theme, f"2026-11-{12 + e:02d}", ids, stamp(24 * e)))
        for k, cid in enumerate(heard_ids):
            heard(store, cid, stamp(24 * e + 1 + k))
    on_air(store, theme, "2026-11-30", [999], stamp(24 * editions_count))
    return out


def test_a_full_report_with_enough_data(store):
    season(store)
    result = evaluate.evaluate(store, ["play_count", "artist_beta"], resamples=200)
    group = result["groups"]["all"]
    assert group["status"] == "ok" and group["editions"] == group["informative_editions"] == 6
    assert group["positives"] == 24 and group["negatives"] == 12 and group["span_days"] == 5
    assert group["pairs"] == 48
    plays = group["methods"]["play_count"]
    assert plays == {"auc": 1.0, "ci95": [1.0, 1.0], "tied_share": 0.0}
    # never-played songs at the cut: only the passed-over ones here
    assert result["groups"]["new"]["positives"] == 0
    assert result["groups"]["new"]["status"] == "insufficient_data"
    assert result["groups"]["new"]["methods"]["play_count"] == {"auc": None, "ci95": None}
    assert result["schema"] == evaluate.SCHEMA


def test_too_little_data_says_so_instead_of_a_number(store):
    season(store, editions_count=2)
    group = evaluate.evaluate(store, ["play_count"], resamples=50)["groups"]["all"]
    assert group["status"] == "insufficient_data" and group["pairs"] == 16
    assert group["methods"]["play_count"] == {"auc": None, "ci95": None}


def test_editions_without_pairs_do_not_count_towards_enough_data(store):
    season(store, editions_count=2)  # the only editions with both outcomes
    for e in range(8):  # eight more where everything in the run was heard
        ids = [3000 + 10 * e + i for i in range(1, 5)]
        songs(store, ids, plays=lambda cid: 1)
        on_air(store, "night", f"2026-12-{e + 1:02d}", ids, stamp(24 * (20 + e)))
        for k, cid in enumerate(ids):
            heard(store, cid, stamp(24 * (20 + e) + 1 + k))
    on_air(store, "night", "2026-12-28", [999], stamp(24 * 30))
    group = evaluate.evaluate(store, ["play_count"], resamples=20)["groups"]["all"]
    assert group["editions"] == 10 and group["positives"] >= 10 and group["negatives"] < 10
    assert group["informative_editions"] == 2 and group["status"] == "insufficient_data"


def test_a_method_that_ties_every_pair_gives_no_number(store):
    season(store, before=0)  # nobody had played any of these songs: play_count is 0 for all
    result = evaluate.evaluate(store, ["play_count"], resamples=20)
    for group in ("all", "new"):
        assert result["groups"][group]["status"] == "ok"
        assert result["groups"][group]["methods"]["play_count"] == {
            "status": "constant_scores", "auc": None, "ci95": None, "tied_share": 1.0,
        }  # fmt: skip


@pytest.fixture
def scratch_method():
    added = []

    def add(name, fn):
        registry.register(name, fn)
        added.append(name)

    yield add
    for name in added:
        registry._METHODS.pop(name, None)


def test_a_method_sees_only_what_happened_before_the_edition_went_out(store, scratch_method):
    published = season(store, editions_count=2)
    seen = []

    def spy(snapshot, candidates, rng):
        """Records what it was shown."""
        seen.append(
            (snapshot.as_of, max((e.at for e in snapshot.events()), default=""),
             [snapshot.facts(s).plays for s in candidates])
        )  # fmt: skip
        return [0.0 for _ in candidates]

    scratch_method("test_spy", spy)
    evaluate.evaluate(store, ["test_spy"], resamples=10)
    with store.read() as db:
        starts = [db.execute("SELECT published_at FROM editions WHERE id=?", (i,)).fetchone()[0]
                  for i in published]  # fmt: skip
    assert [s[0] for s in seen] == starts  # drafted "now", after these test publications
    for as_of, latest, plays in seen:
        assert latest < as_of
        # every song's counter is rolled back past this edition's own plays: the heard
        # ones show 20, not 21
        assert set(plays) <= {0, 20}


def test_the_history_is_cut_when_the_edition_was_drafted_not_when_it_went_out(
    store, scratch_method
):
    published = season(store, editions_count=1)
    drafted = stamp(-2)
    with store.tx() as db:
        db.execute("UPDATE editions SET created_at=? WHERE id=?", (drafted, published[0]))
        # publishing put song 1002 into the library, between drafting and going out;
        # the collector and the cloud sync only noticed it afterwards
        db.execute(
            "UPDATE local_tracks SET date_added=?, first_seen=? WHERE persistent_id='P1002'",
            (stamp(-1), stamp(3)),
        )
        db.execute("UPDATE library_songs SET first_seen=? WHERE catalog_id='1002'", (stamp(3),))
    seen = []

    def spy(snapshot, candidates, rng):
        seen.append((snapshot.as_of, snapshot.facts(candidates[1]).in_library,
                     {f.id for f in snapshot.songs()}))  # fmt: skip
        return [0.0 for _ in candidates]

    scratch_method("test_spy_cut", spy)
    evaluate.evaluate(store, ["test_spy_cut"], resamples=10)
    as_of, in_library, known = seen[0]
    assert as_of == drafted and not in_library and "1002" not in known


def test_a_failing_method_is_reported_by_code_and_the_others_still_run(store, scratch_method):
    season(store)

    def broken(snapshot, candidates, rng):
        raise RuntimeError(f"{SECRET_NAME} went wrong")

    def short(snapshot, candidates, rng):
        return [1.0]

    scratch_method("test_broken", broken)
    scratch_method("test_short", short)
    result = evaluate.evaluate(store, ["test_broken", "test_short", "play_count"], resamples=20)
    methods = result["groups"]["all"]["methods"]
    assert methods["test_broken"] == {"status": "error", "error": "RuntimeError"}
    assert methods["test_short"] == {"status": "error", "error": "ValueError"}
    assert methods["play_count"]["auc"] == 1.0
    assert SECRET_NAME not in json.dumps(result)


# ------------------------------------------------------------------ privacy and the command


ALLOWED_TEXT = {
    evaluate.SCHEMA, evaluate.LABEL_RULE, "auc_within_edition",
    "percentile_bootstrap_over_editions", "ok", "insufficient_data", "error", "constant_scores",
}  # fmt: skip
DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}:\d{2}")


def leaves(value):
    """("key", k) for every dict key and ("value", v) for every other leaf."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield "key", key
            yield from leaves(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from leaves(inner)
    else:
        yield "value", value


def assert_names_nothing(result, secrets):
    text = json.dumps(result, ensure_ascii=False)
    for secret in secrets:
        assert secret not in text
    assert not DATE.search(text)
    for kind, leaf in leaves(result):
        if kind == "key":  # field and method names
            assert re.fullmatch(r"[a-z][a-z0-9_]*", leaf), leaf
        elif isinstance(leaf, str):  # the only words a report may hold
            assert leaf in ALLOWED_TEXT | {"RuntimeError", "ValueError"}, leaf
        else:
            assert leaf is None or isinstance(leaf, (bool, int, float)), leaf


def test_the_report_names_no_song_artist_id_date_or_path(store, tmp_path, capsys):
    published = season(store)
    secrets = [SECRET_NAME, SECRET_ARTIST, str(tmp_path), "commute", "1001", "1101"]
    secrets += [str(i) for i in published if i > 9]
    out = tmp_path / "report.json"
    assert cli.main(["taste", "eval", "--db", str(store.path), "--out", str(out),
                     "--resamples", "50"]) == 0  # fmt: skip
    printed = json.loads(capsys.readouterr().out)
    written = json.loads(out.read_text())
    assert printed == written and written["groups"]["all"]["status"] == "ok"
    methods = registry.names()
    assert set(written["groups"]["all"]["methods"]) == set(methods)
    assert_names_nothing(written, secrets)
    for value in ("1001", "1103", "1205"):  # catalog ids of this season, anywhere as text
        assert f'"{value}"' not in out.read_text()


def test_the_command_reads_only_and_never_creates_a_database(store, tmp_path, monkeypatch, capsys):
    season(store, editions_count=1)
    del store  # every connection of the writer is closed
    path = tmp_path / "radio.sqlite3"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    listing = sorted(p.name for p in tmp_path.iterdir())
    home = tmp_path / "default-home"
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(home))
    assert cli.main(["taste", "eval", "--db", str(path), "--resamples", "10"]) == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    # nothing new but SQLite's own side files of a WAL database, which a read-only
    # connection may create; the database file itself is byte for byte the same
    extra = {p.name for p in tmp_path.iterdir()} - set(listing)
    assert extra <= {"radio.sqlite3-wal", "radio.sqlite3-shm"}
    assert not home.exists()  # the default database was not created either
    capsys.readouterr()
    assert cli.main(["taste", "eval", "--resamples", "10"]) == 1  # no default database
    assert json.loads(capsys.readouterr().out)["code"] == "DATABASE_NOT_FOUND"
    assert not home.exists()
    assert cli.main(["taste", "eval", "--db", str(path), "--methods", "nope"]) == 2


def test_a_read_only_store_cannot_write(store):
    reader = ReadOnlyStore(store.path)
    with pytest.raises(Exception):
        with reader.tx() as db:
            set_meta(db, "x", "y")
    assert reader.get_meta("x") is None
    with pytest.raises(DatabaseNotFound):
        ReadOnlyStore(store.path.parent / "missing.sqlite3")


def test_taste_list_names_the_methods(capsys):
    assert cli.main(["taste", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [m["name"] for m in listed] == registry.names()
