import datetime as dt
import json

import pytest
import tomllib

from applemusic_mcp import safe_server as safe
from applemusic_mcp.radio import audio, brief, cli, config, feedback, pool
from applemusic_mcp.radio.store import Store
from tests.radio_helpers import NOW, add_track

DAY = dt.date(2026, 11, 12)
STAMP = "2026-11-11T12:00:00Z"
# A song one can walk to (120 a minute, both methods agree, even beat, loud).
WALK = {"tempo": 120.0, "tempo_second": 119.6, "steady": 0.97, "lufs": -7.5, "onset_rate": 4.2}


def isrc(i) -> str:
    return f"JPAB0{i:07d}"


def line(i, **values) -> str:
    return json.dumps({"isrc": isrc(i), "analysed_at": STAMP, "seconds": 90.0, **values})


def export(tmp_path, *lines, name="export.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    return Store()


def library(store, n=40):
    """n played songs, each with an ISRC; 1000-1009 are outside the library, each
    from an album of its own (pool.ALBUM_CAP)."""
    with store.tx() as db:
        for i in range(1, n + 1):
            add_track(db, i, plays=5 + i, last_played="2026-11-05T00:00:00Z")
        for i in range(1000, 1010):
            db.execute(
                "INSERT INTO catalog_tracks(catalog_id, name, artist, album, genres, fetched_at) "
                "VALUES(?,?,?,?,?,?)",
                (str(i), f"New {i}", "New Artist", f"LP {i}", "[]", NOW),
            )
            db.execute(
                "INSERT INTO discovery_tracks VALUES(?,?,?,?,?,?)",
                (str(i), "similar_artist", "77", "Mix", NOW, NOW),
            )
        for row in db.execute("SELECT catalog_id FROM catalog_tracks").fetchall():
            db.execute(
                "UPDATE catalog_tracks SET isrc=? WHERE catalog_id=?",
                (isrc(int(row[0])), row[0]),
            )


# --- what the measurements mean -----------------------------------------------------------


def test_tempo_is_trusted_when_two_methods_agree_or_differ_by_an_octave():
    assert audio.tempo_agreement({"tempo": 120.0, "tempo_second": 123.0}) == "same"
    assert audio.tempo_agreement({"tempo": 258.0, "tempo_second": 129.1}) == "octave"
    assert audio.tempo_agreement({"tempo": 64.0, "tempo_second": 128.5}) == "octave"
    assert audio.tempo_agreement({"tempo": 171.1, "tempo_second": 113.9}) is None  # 3:2
    assert audio.tempo_agreement({"tempo": 120.0, "tempo_second": None}) is None
    assert audio.tempo_agreement({"tempo": None, "tempo_second": 120.0}) is None
    assert audio.tempo_agreement({"tempo": 0, "tempo_second": 120.0}) is None
    # which method is called first makes no difference
    for a, b in ((100.0, 103.9), (100.0, 104.1), (100.0, 207.5), (100.0, 208.5)):
        there = audio.tempo_agreement({"tempo": a, "tempo_second": b})
        assert there == audio.tempo_agreement({"tempo": b, "tempo_second": a})
    assert audio.tempo_agreement({"tempo": 103.9, "tempo_second": 100.0}) == "same"
    assert audio.tempo_agreement({"tempo": 104.5, "tempo_second": 100.0}) is None
    # a plain number is given only when the methods found the same value
    assert audio.bpm({"tempo": 119.6, "tempo_second": 120.0}) == 120
    assert audio.bpm({"tempo": 258.0, "tempo_second": 129.1}) is None


def test_pace_folds_the_tempo_into_the_asked_range():
    assert audio.pace(WALK, 100, 135) == (120, "每拍一步")
    fast = {**WALK, "tempo": 258.0, "tempo_second": 129.1}
    assert audio.pace(fast, 100, 135) == (129, "两拍一步")
    slow = {**WALK, "tempo": 60.0, "tempo_second": 60.5}
    assert audio.pace(slow, 100, 135) == (120, "一拍两步")
    assert audio.pace({**WALK, "tempo": 150.0, "tempo_second": 150.0}, 100, 135) is None
    assert audio.pace({**WALK, "tempo": 150.0, "tempo_second": 150.0}, 150, 180) == (
        150,
        "每拍一步",
    )
    # the edges count, and the tempo is compared as measured, not rounded
    assert audio.pace({**WALK, "tempo": 100.0, "tempo_second": 100.0}, 100, 135)
    assert audio.pace({**WALK, "tempo": 99.9, "tempo_second": 99.9}, 100, 135) is None


def test_no_pace_for_an_uneven_beat_or_an_untrusted_tempo():
    assert audio.pace({**WALK, "steady": 0.89}, 100, 135) is None
    assert audio.pace({**WALK, "steady": None}, 100, 135) is None
    assert audio.pace({**WALK, "tempo_second": 80.0}, 100, 135) is None


def test_energy_levels():
    assert audio.energy({"lufs": -7.0, "onset_rate": 4.5}) == "lively"
    assert audio.energy({"lufs": -11.0, "onset_rate": 4.0}) == "mid"  # not quiet, not loud
    assert audio.energy({"lufs": -16.0, "onset_rate": 2.5}) == "calm"
    # loud but with few notes: the sum decides calm, loudness alone does not
    assert audio.energy({"lufs": -9.0, "onset_rate": 1.5}) == "calm"
    assert audio.energy({"lufs": None, "onset_rate": 3.0}) is None
    assert audio.energy({"lufs": -8.0}) is None


def test_facts_say_only_what_is_known():
    assert audio.facts(None) == {} and audio.facts({}) == {}
    assert audio.facts(WALK) == {"bpm": 120, "energy": "lively"}
    assert audio.facts(WALK, (100, 135)) == {
        "bpm": 120,
        "energy": "lively",
        "pace": 120,
        "stride": "每拍一步",
    }
    octave = {**WALK, "tempo": 240.0, "tempo_second": 120.0}
    assert audio.facts(octave, (100, 135)) == {
        "energy": "lively",
        "pace": 120,
        "stride": "两拍一步",
    }
    assert audio.facts({"tempo": 90.0, "tempo_second": 70.0}) == {}


def test_a_song_that_was_not_measured_never_fits():
    assert audio.fits(WALK, (100, 135), "lively") and audio.fits(WALK)
    assert not audio.fits(None, (100, 135)) and not audio.fits(None, None, "calm")
    assert not audio.fits(WALK, (150, 180)) and not audio.fits(WALK, None, "calm")
    assert not audio.fits({"lufs": -16.0, "onset_rate": 2.5}, (100, 135), "calm")


# --- import ----------------------------------------------------------------------------------


def test_import_takes_good_lines_and_refuses_bad_ones(store, tmp_path):
    path = export(
        tmp_path,
        line(1, **WALK, meter=4),
        line(2, tempo=None, lufs=-20.5),  # a clip without a beat is still worth its loudness
        line(10, tempo=18.2, tempo_second=72.1, lufs=-23.1),  # so is one with a meaningless one
        "",
        "not json",
        json.dumps({"isrc": "jpab00000003", "analysed_at": STAMP}),
        json.dumps({"isrc": isrc(4), "analysed_at": "yesterday"}),
        line(5, tempo=5000),
        line(6, steady=1.2),
        line(7, lufs=True),
        line(8, tempo="120"),
        '{"isrc": "%s", "analysed_at": "%s", "lufs": NaN}' % (isrc(9), STAMP),
        "[1, 2]",
    )
    out = audio.import_file(store, path)
    assert (out["lines"], out["accepted"], out["refused"], out["recordings"]) == (12, 3, 9, 3)
    assert [r["field"] for r in out["refusals"]] == [
        "json", "isrc", "analysed_at", "tempo", "steady", "lufs", "tempo", "lufs", "json"
    ]  # fmt: skip
    assert out["refusals"][0] == {"line": 5, "field": "json"}
    with store.read() as db:
        rows = {r["isrc"]: dict(r) for r in db.execute("SELECT * FROM audio_features")}
    assert rows[isrc(1)]["tempo"] == 120.0 and rows[isrc(1)]["meter"] == 4
    assert rows[isrc(1)]["analysed_at"] == STAMP and rows[isrc(1)]["imported_at"]
    assert rows[isrc(2)]["tempo"] is None and rows[isrc(2)]["lufs"] == -20.5
    assert audio.facts(rows[isrc(10)]) == {} and rows[isrc(10)]["lufs"] == -23.1


def test_a_newer_measurement_replaces_an_older_one_and_not_the_reverse(store, tmp_path):
    audio.import_file(store, export(tmp_path, line(1, tempo=100.0)))
    newer = json.dumps({"isrc": isrc(1), "analysed_at": "2026-11-11T13:00:00Z", "tempo": 140.0})
    older = json.dumps({"isrc": isrc(1), "analysed_at": "2026-01-01T00:00:00Z", "tempo": 60.0})
    out = audio.import_file(store, export(tmp_path, newer, older))
    assert (out["accepted"], out["stored"], out["recordings"]) == (2, 1, 1)
    audio.import_file(store, export(tmp_path, older, newer))  # again, other way round
    with store.read() as db:
        row = db.execute("SELECT tempo, analysed_at FROM audio_features").fetchone()
    assert tuple(row) == (140.0, "2026-11-11T13:00:00Z")


def test_a_stamp_must_be_a_real_moment_that_has_passed(store, tmp_path):
    def stamped(i, when):
        return json.dumps({"isrc": isrc(i), "analysed_at": when, "tempo": 100.0})

    out = audio.import_file(
        store,
        export(
            tmp_path,
            stamped(1, "2026-99-99T99:99:99Z"),  # no such day
            stamped(2, "9999-01-01T00:00:00Z"),  # not yet
            stamped(3, "٢٠٢٦-١١-١١T١٥:٠٠:٠٠Z"),  # digits, but not these
            stamped(4, "2026-11-11T15:00:00+09:00"),
            stamped(5, STAMP),
        ),
    )
    assert (out["accepted"], out["refused"], out["recordings"]) == (1, 4, 1)
    assert {r["field"] for r in out["refusals"]} == {"analysed_at"}
    # so a later measurement can always take the place of an earlier one
    later = stamped(5, "2026-11-11T12:00:01Z").replace("100.0", "101.0")
    assert audio.import_file(store, export(tmp_path, later))["stored"] == 1


def test_a_broken_line_is_refused_without_stopping_the_import_or_being_quoted(
    store, tmp_path, capsys
):
    library(store, 2)
    path = tmp_path / "broken.jsonl"
    lines = [
        b"\xff\xfe SECRET-ONE not utf-8",
        b'{"isrc": "%s", "analysed_at": "%s", "tempo": 1%s}' % (isrc(3).encode(), STAMP.encode(), b"0" * 400),
        b"[" * 100_000,
        b'{"isrc": "SECRET-TWO", "analysed_at": "%s"}' % STAMP.encode(),
        b'{"isrc": "%s", "analysed_at": "%s", "meter": 3.7}' % (isrc(4).encode(), STAMP.encode()),
        b'{"isrc": "%s", "analysed_at": "%s", "lufs": {"SECRET-THREE": 1}}' % (isrc(5).encode(), STAMP.encode()),
        line(1, **WALK).encode(),
    ]  # fmt: skip
    path.write_bytes(b"\n".join(lines) + b"\n")
    assert cli.main(["features", "import", str(path)]) == 0
    printed = capsys.readouterr()
    out = json.loads(printed.out)
    assert (out["lines"], out["accepted"], out["stored"], out["refused"]) == (7, 1, 1, 6)
    assert [r["field"] for r in out["refusals"]] == [
        "json",
        "tempo",
        "json",
        "isrc",
        "meter",
        "lufs",
    ]
    assert "SECRET" not in printed.out + printed.err


def test_an_unreadable_file_writes_nothing(store, tmp_path):
    with pytest.raises(OSError):
        audio.import_file(store, tmp_path / "missing.jsonl")
    assert audio.coverage(store)["recordings"] == 0


def test_measurements_reach_every_catalog_song_of_the_recording(store, tmp_path):
    library(store, 3)
    with store.tx() as db:  # songs 2 and 3 are the same recording on two albums
        db.execute("UPDATE catalog_tracks SET isrc=? WHERE catalog_id='3'", (isrc(2),))
    audio.import_file(store, export(tmp_path, line(2, **WALK), line(999, **WALK)))
    assert set(audio.load(store)) == {"2", "3"}
    out = audio.coverage(store)
    assert out["recordings"] == 2 and out["library_songs"] == 3 and out["measured"] == 2
    assert out["with_bpm"] == 2 and out["tempo_trusted"] == 2 and out["walking_pace"] == 2
    assert out["energy"] == {"calm": 0, "mid": 0, "lively": 2}


# --- the pool --------------------------------------------------------------------------------


def ids(out):
    return [t["id"] for t in out["tracks"]]


def test_without_measurements_the_pool_is_what_it_was(store, tmp_path):
    library(store)
    before = pool.candidate_pool(store, size=30, seed="s", now=NOW)
    assert not any({"bpm", "energy", "pace", "stride", "audio"} & set(t) for t in before["tracks"])
    assert set(before) == {"size", "seed", "buckets", "bucket_meaning", "tracks"}
    audio.import_file(store, export(tmp_path, *(line(i, **WALK) for i in range(1, 11))))
    after = pool.candidate_pool(store, size=30, seed="s", now=NOW)
    assert ids(after) == ids(before) and "filter" not in after  # the same draw
    assert after["fact_meaning"] == audio.FACT_MEANING
    for track in after["tracks"]:
        measured = track["in_library"] and int(track["id"]) <= 10
        assert ({"bpm": 120, "energy": "lively"}.items() <= track.items()) == measured
        assert "pace" not in track


def test_a_pace_keeps_the_pool_to_songs_measured_to_fit(store, tmp_path):
    library(store)
    quick = {**WALK, "tempo": 172.0, "tempo_second": 171.0}
    uneven = {**WALK, "steady": 0.5}
    audio.import_file(
        store,
        export(
            tmp_path,
            *(line(i, **WALK) for i in range(1, 9)),  # 1-8 walk
            *(line(i, **quick) for i in range(9, 13)),  # 9-12 run
            line(13, **uneven),
            line(1000, **WALK),  # outside the library, walkable
            line(1001, **quick),
        ),
    )
    out = pool.candidate_pool(store, size=30, seed="s", now=NOW, pace=(100, 135))
    assert set(ids(out)) == {*(str(i) for i in range(1, 9)), "1000"}
    assert out["filter"] == {
        "pace": [100, 135],
        "library_songs_that_fit": 8,
        "of_playable_library_songs": 40,
    }
    assert all(t["pace"] == 120 and t["stride"] == "每拍一步" for t in out["tracks"])
    run = pool.candidate_pool(store, size=30, seed="s", now=NOW, pace=(150, 180))
    assert set(ids(run)) == {"9", "10", "11", "12", "1001"}
    assert {t["pace"] for t in run["tracks"]} == {172}
    # the listener's blocks and what the caller excludes still apply
    feedback.block(store, {"catalog_id": "2", "name": "Song 2", "artist": "Artist"})
    with store.tx() as db:
        db.execute("UPDATE local_tracks SET disliked=1 WHERE persistent_id='P3'")
    less = pool.candidate_pool(
        store, size=30, seed="s", now=NOW, pace=(100, 135), exclude=["1", "1000"]
    )
    assert set(ids(less)) == {str(i) for i in range(4, 9)}
    assert less["filter"]["library_songs_that_fit"] == 5


def test_energy_keeps_the_pool_to_one_level(store, tmp_path):
    library(store)
    quiet = {"lufs": -18.0, "onset_rate": 2.0}
    audio.import_file(
        store,
        export(
            tmp_path,
            *(line(i, **quiet) for i in range(1, 6)),
            *(line(i, **WALK) for i in range(6, 12)),
            line(1002, **quiet),
        ),
    )
    calm = pool.candidate_pool(store, size=30, seed="s", now=NOW, energy="calm")
    assert set(ids(calm)) == {"1", "2", "3", "4", "5", "1002"}
    assert calm["filter"]["energy"] == "calm" and "pace" not in calm["filter"]
    assert all(t["energy"] == "calm" and "bpm" not in t for t in calm["tracks"])
    both = pool.candidate_pool(store, size=30, seed="s", now=NOW, pace=(100, 135), energy="lively")
    assert set(ids(both)) == {str(i) for i in range(6, 12)}
    nothing = pool.candidate_pool(store, size=30, seed="s", now=NOW, pace=(100, 135), energy="calm")
    assert nothing["size"] == 0 and nothing["filter"]["library_songs_that_fit"] == 0


def test_library_search_shows_the_facts(store, tmp_path):
    library(store, 5)
    audio.import_file(store, export(tmp_path, line(2, **WALK)))
    found = {t["id"]: t for t in pool.search_library(store, "Song", now=NOW)}
    assert found["2"]["bpm"] == 120 and "bpm" not in found["3"]


# --- the briefings and the tool --------------------------------------------------------------


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


def test_without_measurements_the_briefings_say_nothing_new(store, settings, monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    library(store)
    daily = brief.build(store, settings, "commute", DAY)
    assert daily["advice"] == brief.ADVICE and len(brief.ADVICE) == 11  # 10th: do not re-air; 11th: new-song lottery
    scene = brief.scene(store, settings, "散步", DAY)
    assert len(scene["advice"]) == 4
    said = json.dumps([daily, scene], ensure_ascii=False)
    assert "bpm" not in said and "fact_meaning" not in said and "energy" not in said


def test_scene_briefing_passes_the_filter_on(store, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    library(store)
    audio.import_file(store, export(tmp_path, *(line(i, **WALK) for i in range(1, 9))))
    plain = brief.scene(store, settings, "散步", DAY)
    assert "filter" not in plain["pool"] and plain["pool"]["size"] == 50  # 40 + 10 outside
    assert any("没测到" in text for text in plain["advice"])
    walk = brief.scene(store, settings, "散步", DAY, pace=(100, 135), energy="lively")
    assert walk["pool"]["filter"]["library_songs_that_fit"] == 8 and walk["pool"]["size"] == 8
    assert any("pool.filter" in text for text in walk["advice"])
    json.dumps(walk, ensure_ascii=False)


def test_daily_briefing_carries_the_facts_but_filters_nothing(
    store, settings, tmp_path, monkeypatch
):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    library(store)
    audio.import_file(store, export(tmp_path, *(line(i, **WALK) for i in range(1, 9))))
    out = brief.build(store, settings, "commute", DAY)
    assert "filter" not in out["pool"] and out["pool"]["size"] == 50
    assert sum("bpm" in t for t in out["pool"]["tracks"]) == 8
    assert any("bpm" in text for text in out["advice"])


def test_scene_tool_checks_the_new_arguments(store, tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    library(store)
    audio.import_file(store, export(tmp_path, *(line(i, **WALK) for i in range(1, 9))))
    out = safe.radio_scene(action="brief", scene_text="散步", pace_min=100, pace_max=135)
    assert out["status"] == "ok" and out["pool"]["filter"]["pace"] == [100, 135]
    assert safe.radio_scene(action="brief", scene_text="散步")["pool"]["size"] == 50
    calm = safe.radio_scene(action="brief", scene_text="写东西", energy="calm")
    assert calm["status"] == "ok" and calm["pool"]["filter"] == {
        "energy": "calm",
        "library_songs_that_fit": 0,
        "of_playable_library_songs": 40,
    }
    for bad in (
        {"pace_min": 100},
        {"pace_max": 135},
        {"pace_min": 135, "pace_max": 100},
        {"pace_min": 120, "pace_max": 120},
        {"pace_min": 20, "pace_max": 100},
        {"pace_min": 150, "pace_max": 400},
        {"energy": "loud"},
    ):
        assert safe.radio_scene(action="brief", scene_text="散步", **bad)["code"] == "INVALID_INPUT"


def test_features_command(store, tmp_path, capsys):
    library(store, 3)
    assert cli.main(["features", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["recordings"] == 0
    assert cli.main(["features", "import", str(export(tmp_path, line(1, **WALK), "x"))]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["accepted"], out["refused"], out["measured"]) == (1, 1, 1)
    assert cli.main(["features", "import", str(tmp_path / "missing.jsonl")]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "FILE_NOT_READABLE"
    with pytest.raises(SystemExit):
        cli.main(["features", "import"])
