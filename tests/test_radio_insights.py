import pytest

from applemusic_mcp import safe_server as safe
from applemusic_mcp.radio import insights, local
from applemusic_mcp.radio.store import Store

T0, T1 = "2026-11-10T04:00:00Z", "2026-11-10T04:05:00Z"


def track(pid, plays, **over):
    row = dict(
        persistent_id=pid,
        database_id=1,
        name="Song " + pid,
        artist="Artist",
        album="Album",
        album_artist="Artist",
        genre="Pop",
        duration_s=200.0,
        year=2020,
        date_added="2024-01-01T00:00:00Z",
        cloud_status="subscription",
        track_class="sharedTrack",
        played_count=plays,
        played_date="2026-11-01T00:00:00Z",
        skipped_count=0,
        skipped_date=None,
        rating=0,
        rating_kind="computed",
        favorited=0,
        disliked=0,
    )
    row.update(over)
    return row


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "radio"))
    s = Store()
    local.apply_snapshot(s, [track("A", 5), track("B", 40, favorited=1), track("C", 0)], T0)
    local.apply_snapshot(
        s,
        [
            track("A", 6, played_date="2026-11-10T04:03:00Z"),
            track("B", 40, favorited=1),
            track("C", 0),
        ],
        T1,
    )
    with s.tx() as db:
        db.execute(
            "INSERT INTO track_links VALUES('A','i.1','111','name_artist_album',1.0,?)", (T1,)
        )
        db.execute(
            "INSERT INTO replay_summaries VALUES('year-2026','year',2026,NULL,'{\"topSongCount\": 120}',?)",
            (T1,),
        )
        db.execute(
            "INSERT INTO replay_summaries VALUES('month-2026-10','month',2026,10,'{\"listenTimeInMinutes\": 2357}',?)",
            (T1,),
        )
        db.execute(
            "INSERT INTO replay_items VALUES('year-2026','song',1,'111','Song A','Artist',167,NULL,?,?)",
            (T0, T1),
        )
        db.execute(
            "INSERT INTO replay_items VALUES('month-2026-10','artist',1,'9','Band',NULL,61,237,?,?)",
            (T0, T1),
        )
    return s


def test_overview(store):
    out = insights.overview(store)
    assert out["local"]["tracks"] == 3 and out["local"]["lifetime_plays"] == 46
    assert out["local"]["collecting_since"] == T0 and out["local"]["last_collected"] == T1
    assert out["events_by_source"] == {"mac_delta/play": 1}
    assert out["web"]["replay_periods"] == ["year-2026", "month-2026-10"]


def test_top_tracks_orders_by_lifetime_plays_and_skips_unplayed(store):
    out = insights.top_tracks(store, 10)
    assert [(t["name"], t["plays"]) for t in out["tracks"]] == [("Song B", 40), ("Song A", 6)]
    assert out["tracks"][0]["favorited"] is True and out["tracks"][1]["catalog_id"] == "111"
    assert out["as_of"] == T1


def test_recent_plays_window_and_catalog_join(store):
    out = insights.recent_plays(store, days=1, now="2026-11-10T12:00:00Z")
    (event,) = out["events"]
    assert (event["name"], event["at"], event["time_exact"], event["catalog_id"]) == (
        "Song A",
        "2026-11-10T04:03:00Z",
        True,
        "111",
    )
    assert insights.recent_plays(store, days=1, now="2026-11-20T00:00:00Z")["events"] == []


def test_replay_latest_month_and_missing(store):
    latest = insights.replay(store)
    assert latest["period"] == "year-2026" and latest["songs"][0]["plays"] == 167
    assert latest["attributes"] == {"topSongCount": 120} and "note" not in latest
    month = insights.replay(store, "month-2026-10")
    assert month["artists"][0]["minutes"] == 237 and month["songs"] == [] and "note" in month
    missing = insights.replay(store, "year-1999")
    assert missing["code"] == "PERIOD_NOT_STORED" and "year-2026" in missing["available"]


def test_tool_validates_input_and_reads_the_same_data(store):
    assert safe.music_insights()["local"]["tracks"] == 3
    assert safe.music_insights(action="top_tracks", limit=1)["tracks"][0]["name"] == "Song B"
    assert safe.music_insights(action="replay", period="month-2026-10")["period"] == "month-2026-10"
    assert safe.music_insights(action="recent_plays", days=365)["events"]
    assert safe.music_insights(action="drop_tables") == {
        "status": "error",
        "code": "INVALID_ACTION",
    }
    assert safe.music_insights(limit=0)["code"] == "INVALID_RANGE"
    assert safe.music_insights(days=9999)["code"] == "INVALID_RANGE"
    assert (
        safe.music_insights(action="replay", period="year-2026; DROP TABLE x")["code"]
        == "INVALID_PERIOD"
    )


def test_tool_hides_internal_errors(store, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("/Users/someone/private/path")

    monkeypatch.setattr(safe.insights, "overview", broken)
    assert safe.music_insights() == {"status": "error", "code": "LOCAL_OPERATION_FAILED"}
