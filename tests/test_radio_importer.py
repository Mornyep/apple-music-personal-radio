import zipfile

import pytest

from applemusic_mcp.radio import importer
from applemusic_mcp.radio.store import Store

ACTIVITY = (
    "Event Start Timestamp,Event End Timestamp,Song Name,Artist Name,Album Name,"
    "Play Duration Milliseconds,Media Duration In Milliseconds,End Reason Type,Event Type,"
    "Media Type,Device Identifier\n"
    "2025-03-01T10:00:00.123Z,2025-03-01T10:03:20Z,Song A,Artist,Album,200000,200000,"
    "NATURAL_END_OF_TRACK,PLAY_END,AUDIO,dev1\n"
    "2025-03-01T10:04:00Z,,Song B,Artist,Album,5000,240000,TRACK_SKIPPED_FORWARDS,PLAY_END,AUDIO,dev1\n"
    "2025-03-01T10:05:00Z,,Short Jingle,Artist,Album,20000,25000,NATURAL_END_OF_TRACK,PLAY_END,AUDIO,dev1\n"
    "2025-03-01T10:06:00Z,,Song C,Artist,Album,0,200000,,PLAY_END,AUDIO,dev1\n"
    "2025-03-01T10:07:00Z,,Song D,Artist,Album,100000,200000,,LYRIC_DISPLAY,AUDIO,dev1\n"
    "2025-03-01T10:08:00Z,,A Video,Artist,Album,100000,200000,,PLAY_END,VIDEO,dev1\n"
    ",,No Time,Artist,Album,100000,200000,,PLAY_END,AUDIO,dev1\n"
)
DAILY = (
    "Country,Track Identifier,Media type,Date Played,Hours,Play Duration Milliseconds,"
    "End Reason Type,Source Type,Play Count,Skip Count,Track Description\n"
    'Japan,1234567890,AUDIO,20250301,"8, 9",400000,NATURAL_END_OF_TRACK,IPHONE,2,1,Artist - Song A\n'
    "Japan,,AUDIO,20250302,10,1000,,IPHONE,0,3,Solo Title\n"
    "Japan,555,AUDIO,2025-13-99,10,1000,,IPHONE,1,0,Bad - Date\n"
)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "radio.sqlite3")


def events(store):
    with store.read() as db:
        return [dict(r) for r in db.execute("SELECT * FROM play_events ORDER BY occurred_at, kind")]


def test_activity_rows_become_exact_events(store, tmp_path):
    path = tmp_path / "Apple Music Play Activity.csv"
    path.write_text(ACTIVITY, encoding="utf-8-sig")
    out = importer.import_history(store, path)
    (report,) = out["files"]
    assert out["status"] == "ok" and report["kind"] == "activity"
    assert (report["rows_total"], report["rows_imported"]) == (7, 3)
    assert report["skipped_other_event"] == 1 and report["skipped_video"] == 1
    assert report["skipped_zero_length"] == 1 and report["skipped_incomplete"] == 1
    assert "Device Identifier" in report["unused_headers"] and report["missing"] == [
        "received",
        "catalog_id",
    ]
    rows = events(store)
    assert [(r["name"], r["kind"], r["time_exact"]) for r in rows] == [
        ("Song A", "play", 1),
        ("Song B", "skip", 1),
        ("Short Jingle", "play", 1),
    ]
    assert (
        rows[0]["occurred_at"] == "2025-03-01T10:00:00Z" and rows[0]["source"] == "privacy_export"
    )
    assert rows[0]["duration_ms"] == 200000 and rows[1]["end_reason"] == "TRACK_SKIPPED_FORWARDS"


def test_same_file_twice_and_overlapping_file_do_not_duplicate(store, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text(ACTIVITY)
    importer.import_history(store, path)
    again = importer.import_history(store, path)
    assert again["files"][0]["status"] == "already_imported"
    overlap = tmp_path / "b.csv"
    overlap.write_text(
        ACTIVITY + "2025-03-02T09:00:00Z,,Song Z,Artist,Album,180000,180000,,PLAY_END,AUDIO,d\n"
    )
    out = importer.import_history(store, overlap)
    assert out["files"][0]["rows_imported"] == 1 and len(events(store)) == 4


def test_dry_run_reports_without_writing(store, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text(ACTIVITY)
    out = importer.import_history(store, path, dry_run=True)
    report = out["files"][0]
    assert (
        report["dry_run"] is True and report["rows_prepared"] == 3 and report["rows_imported"] == 0
    )
    assert (report["first_event"], report["last_event"]) == (
        "2025-03-01T10:00:00Z",
        "2025-03-01T10:05:00Z",
    )
    assert events(store) == []
    with store.read() as db:
        assert db.execute("SELECT COUNT(*) FROM import_files").fetchone()[0] == 0


def test_daily_file_is_day_precision_with_its_own_source(store, tmp_path):
    path = tmp_path / "Apple Music - Play History Daily Tracks.csv"
    path.write_text(DAILY)
    out = importer.import_history(store, path)
    report = out["files"][0]
    assert (
        report["kind"] == "daily"
        and report["rows_imported"] == 3
        and report["skipped_incomplete"] == 1
    )
    rows = events(store)
    assert {r["source"] for r in rows} == {"privacy_export_daily"}
    play = next(r for r in rows if r["kind"] == "play")
    assert (play["catalog_id"], play["name"], play["artist"], play["count"]) == (
        "1234567890",
        "Song A",
        "Artist",
        2,
    )
    assert (play["occurred_at"], play["time_exact"]) == ("2025-03-01T12:00:00Z", 0)
    assert (play["window_start"], play["window_end"]) == (
        "2025-03-01T00:00:00Z",
        "2025-03-01T23:59:59Z",
    )
    solo = next(r for r in rows if r["name"] == "Solo Title")
    assert (solo["kind"], solo["count"], solo["artist"]) == ("skip", 3, None)


def test_folder_and_zip_sources_and_unknown_files(store, tmp_path):
    folder = tmp_path / "export" / "Apple Music Activity"
    folder.mkdir(parents=True)
    (folder / "Apple Music Play Activity.csv").write_text(ACTIVITY)
    (folder / "Something Else.csv").write_text("a,b\n1,2\n")
    out = importer.import_history(store, tmp_path / "export")
    assert [f["kind"] for f in out["files"]] == ["activity"] and out["ignored_files"] == [
        "Something Else.csv"
    ]

    archive = tmp_path / "export.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Apple Music Activity/Apple Music - Play History Daily Tracks.csv", DAILY)
    out = importer.import_history(store, archive)
    assert out["files"][0]["kind"] == "daily" and out["files"][0]["rows_imported"] == 3


def test_nested_zip_and_missing_path_are_explained(store, tmp_path):
    inner = tmp_path / "inner.zip"
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("x.csv", ACTIVITY)
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.write(inner, "Apple_Media_Services.zip")
    assert importer.import_history(store, outer) == {
        "status": "nested_zip",
        "unzip_first": ["Apple_Media_Services.zip"],
        "files": [],
    }
    assert importer.import_history(store, tmp_path / "nope.csv")["status"] == "not_found"


def test_unrecognised_csv_alone(store, tmp_path):
    path = tmp_path / "other.csv"
    path.write_text("a,b\n1,2\n")
    assert importer.import_history(store, path) == {
        "status": "nothing_recognised",
        "files": [],
        "ignored_files": ["other.csv"],
    }


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2025-03-01T10:00:00.123Z", "2025-03-01T10:00:00Z"),
        ("2025-03-01T19:00:00+09:00", "2025-03-01T10:00:00Z"),
        ("2025-03-01 10:00:00", "2025-03-01T10:00:00Z"),
        ("1740823200000", "2025-03-01T10:00:00Z"),
        ("1740823200", "2025-03-01T10:00:00Z"),
        ("", None),
        ("yesterday", None),
    ],
)
def test_parse_time(value, expected):
    assert importer.parse_time(value) == expected


def test_header_matching_ignores_case_and_punctuation():
    headers = ["event start timestamp", "SONG_NAME", "Play-Duration Milliseconds"]
    assert importer.detect(headers) == "activity"
    assert importer._columns(headers, importer.ACTIVITY_ALIASES) == {
        "start": "event start timestamp",
        "name": "SONG_NAME",
        "play_ms": "Play-Duration Milliseconds",
    }
