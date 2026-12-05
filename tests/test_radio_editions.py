import datetime as dt

import pytest
import tomllib

from applemusic_mcp.radio import config, editions, feedback
from applemusic_mcp.radio.store import Store
from applemusic_mcp.radio.webclient import WebError
from tests.radio_helpers import NOW, FakeAccount, add_track, set_storefront

DAY = "2026-11-10"


@pytest.fixture
def settings():
    return config.validate(tomllib.loads(config.DEFAULT_TEXT))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        for i in range(1, 41):
            add_track(db, i, plays=5 + i, last_played="2026-11-05T00:00:00Z")
        db.execute(
            "INSERT INTO catalog_tracks(catalog_id, name, artist, fetched_at) VALUES('900','Fresh One','New Band',?)",
            (NOW,),
        )
    set_storefront(s)
    return s


def make(store, status="ready", ids=("1", "2", "900"), theme="commute", day=DAY, title="雨停之后"):
    return editions.record(
        store,
        theme=theme,
        day=day,
        origin="dj",
        status=status,
        title=title,
        description="周二，路面还没干。",
        track_ids=list(ids),
        reasons={"1": "开场"},
        context={"day": {"date": day}},
        run_info={"turns": 4},
    )


# --- configuration ----------------------------------------------------------------------


def test_default_config_matches_what_the_user_chose(settings):
    themes = settings["themes"]
    assert settings["mode"] == "trial" and settings["dj_model"] == "sonnet"
    assert {k: (t["program"], t["refresh"], t["tracks"]) for k, t in themes.items()} == {
        "commute": ("通勤电台", "07:00", 20),
        "lunch": ("午休电台", "11:30", 15),
        "night": ("深夜电台", "21:30", 25),
        "special": ("特别放送", "06:30", 20),
    }
    assert (themes["commute"]["min_tracks"], themes["commute"]["max_tracks"]) == (17, 23)
    assert themes["special"]["occasions_only"] and not themes["night"]["occasions_only"]
    assert settings["weather"] == {
        "enabled": True,
        "name": "东京",
        "latitude": 35.68,
        "longitude": 139.76,
    }


def test_config_file_is_created_then_respected(tmp_path):
    file = tmp_path / "cfg" / "config.toml"
    assert config.load(file)["mode"] == "trial" and file.exists()
    file.write_text(
        file.read_text(encoding="utf-8").replace('tracks = 20\nscene = "早上', 'tracks = 12\nscene = "早上')
        + '\n[[anniversaries]]\ndate = "03-14"\nname = "纪念日"\n[[anniversaries]]\ndate = "bad"\nname = "x"\n',
        encoding="utf-8",
    )
    loaded = config.load(file)
    assert loaded["themes"]["commute"]["tracks"] == 12
    assert loaded["anniversaries"] == [{"date": "03-14", "name": "纪念日"}]
    config.set_mode("live", file)
    assert config.load(file)["mode"] == "live" and "通勤电台" in file.read_text(encoding="utf-8")
    config.set_mode("trial", file)
    assert config.load(file)["mode"] == "trial"


@pytest.mark.parametrize(
    "broken, message",
    [
        ('mode = "wild"', "mode"),
        ('[themes.x]\nprogram = "A"\nrefresh = "7am"\n', "refresh"),
        ('[themes.x]\nprogram = "A｜B"\nrefresh = "07:00"\n', "program"),
        ('[themes.x]\nprogram = "A"\nrefresh = "07:00"\ntracks = 500\n', "tracks"),
        ('[themes.BAD]\nprogram = "A"\nrefresh = "07:00"\n', "theme key"),
        ('mode = "trial"', "at least one theme"),
    ],
)
def test_config_rejects_bad_values(tmp_path, broken, message):
    file = tmp_path / "config.toml"
    file.write_text(broken, encoding="utf-8")
    with pytest.raises(config.ConfigError, match=message):
        config.load(file)
    file.write_text("not [ toml")
    with pytest.raises(config.ConfigError, match="cannot read"):
        config.load(file)


# --- records ------------------------------------------------------------------------------


def test_revisions_and_recent_show_the_latest_per_day(store):
    first = make(store, status="trial", title="第一版")
    second = make(store, status="trial", title="第二版")
    make(store, status="trial", day="2026-11-09", title="昨天")
    make(store, status="failed", day="2026-11-08", title="没成")
    assert (editions.get(store, first)["revision"], editions.get(store, second)["revision"]) == (
        1,
        2,
    )
    assert [e["title"] for e in editions.recent(store, "commute")] == ["第二版", "昨天"]
    assert [e["title"] for e in editions.recent(store, "commute", before=DAY)] == ["昨天"]
    latest = editions.latest(store, "commute", DAY)
    assert latest["title"] == "第二版" and latest["track_ids"] == ["1", "2", "900"]
    assert latest["reasons"] == {"1": "开场"} and latest["context"] == {"day": {"date": DAY}}
    assert editions.latest(store, "night") is None and editions.get(store, 999) is None
    assert editions.display_name("通勤电台", " 雨停之后 ") == "通勤电台｜雨停之后"
    assert editions.display_name("通勤电台", "") == "通勤电台"


# --- managed playlists ------------------------------------------------------------------------


def test_playlists_are_created_once_and_a_deleted_one_is_reported(store, settings):
    account = FakeAccount()
    out = editions.ensure_playlists(store, account, settings)
    assert out == {
        "created": ["commute", "lunch", "night", "special"],
        "existing": [],
        "missing": [],
    }
    assert [w[2] for w in account.writes] == ["通勤电台", "午休电台", "深夜电台", "特别放送"]
    del account.playlists[editions.registry(store)["lunch"]["playlist_id"]]
    out = editions.ensure_playlists(store, account, settings)
    assert out["created"] == [] and out["missing"] == ["lunch"] and len(out["existing"]) == 3
    assert len(account.writes) == 4  # nothing recreated behind the user's back
    assert editions.forget_playlist(store, "lunch") and not editions.forget_playlist(store, "lunch")
    assert editions.ensure_playlists(store, account, settings)["created"] == ["lunch"]


# --- publishing ----------------------------------------------------------------------------------


@pytest.fixture
def live(store, settings):
    account = FakeAccount(library=[str(i) for i in range(1, 41)])
    editions.ensure_playlists(store, account, settings)
    account.writes.clear()
    return account


def test_publish_writes_only_its_own_playlist_and_verifies(store, settings, live):
    other = live.create_playlist("我自己的歌单")
    live.playlists[other]["tracks"] = ["7"]
    live.writes.clear()
    edition_id = make(store)
    out = editions.publish(store, live, settings, edition_id)
    target = editions.registry(store)["commute"]["playlist_id"]
    assert out["verified"] and out["name"] == "通勤电台｜雨停之后" and out["playlist_id"] == target
    assert {w[1] for w in live.writes} == {target}
    assert live.playlists[target]["tracks"] == ["1", "2", "900"]
    assert live.playlists[other] == {
        "name": "我自己的歌单",
        "description": "",
        "tracks": ["7"],
        "can_edit": True,
    }
    row = editions.get(store, edition_id)
    assert row["status"] == "published" and row["published_at"]
    assert row["snapshot"] == {
        "name": "通勤电台",
        "description": editions.PLAYLIST_NOTE,
        "track_ids": [],
    }


def test_publish_records_what_it_brought_into_the_library(store, settings, live):
    out = editions.publish(store, live, settings, make(store))
    assert out["added_to_library"] == ["900"]
    (pending,) = editions.pending_library_review(store)
    assert (pending["catalog_id"], pending["name"], pending["library_id"], pending["theme"]) == (
        "900",
        "Fresh One",
        "i.900",
        "commute",
    )
    editions.publish(store, live, settings, make(store, day="2026-11-11", title="第二天"))
    assert (
        len(editions.pending_library_review(store)) == 1
    )  # recorded once, and now it is in the library


def test_publish_refuses_when_the_playlist_is_gone_or_unregistered(store, settings, live):
    edition_id = make(store)
    target = editions.registry(store)["commute"]["playlist_id"]
    live.playlists[target]["can_edit"] = False
    with pytest.raises(editions.EditionError, match="MANAGED_PLAYLIST_GONE"):
        editions.publish(store, live, settings, edition_id)
    del live.playlists[target]
    with pytest.raises(editions.EditionError, match="MANAGED_PLAYLIST_GONE"):
        editions.publish(store, live, settings, edition_id)
    editions.forget_playlist(store, "commute")
    with pytest.raises(editions.EditionError, match="NO_MANAGED_PLAYLIST"):
        editions.publish(store, live, settings, edition_id)
    assert live.writes == [] and editions.get(store, edition_id)["status"] == "ready"
    with pytest.raises(editions.EditionError, match="EDITION_NOT_FOUND"):
        editions.publish(store, live, settings, 12345)
    with pytest.raises(editions.EditionError, match="EMPTY_EDITION"):
        editions.publish(store, live, settings, make(store, ids=(), theme="night"))


def test_a_failed_write_leaves_the_edition_unpublished_with_its_snapshot(store, settings, live):
    edition_id = make(store)
    live.fail_on = "details"
    with pytest.raises(WebError):
        editions.publish(store, live, settings, edition_id)
    row = editions.get(store, edition_id)
    assert row["status"] == "ready" and row["snapshot"]["name"] == "通勤电台"


def test_mismatch_after_writing_is_reported_not_hidden(store, settings, live):
    edition_id = make(store)
    original = live.replace_tracks
    live.replace_tracks = lambda pid, ids: original(pid, list(ids)[:-1])  # the account drops a song
    out = editions.publish(store, live, settings, edition_id)
    assert out["verified"] is False and out["checks"]["tracks_in_order"] is False
    assert editions.get(store, edition_id)["status"] == "published_unverified"


def test_rollback_restores_the_previous_edition(store, settings, live):
    editions.publish(store, live, settings, make(store, title="第一期"))
    second = make(store, day="2026-11-11", ids=("5", "6"), title="第二期")
    editions.publish(store, live, settings, second)
    target = editions.registry(store)["commute"]["playlist_id"]
    out = editions.rollback(store, live, settings, "commute")
    assert out["verified"] and out["restored_name"] == "通勤电台｜第一期"
    assert live.playlists[target]["tracks"] == ["1", "2", "900"]
    assert editions.get(store, second)["status"] == "rolled_back"
    with pytest.raises(
        editions.EditionError, match="NO_EARLIER_STATE"
    ):  # the first edition had an empty playlist before it
        editions.rollback(store, live, settings, "commute")
    with pytest.raises(editions.EditionError, match="NOTHING_TO_ROLL_BACK"):
        editions.rollback(store, live, settings, "night")


# --- the stand-in ------------------------------------------------------------------------------------


def test_stand_in_is_honest_and_respects_blocks(store, settings):
    feedback.block(store, {"catalog_id": "40", "name": "Song 40", "artist": "Artist"})
    draft = editions.stand_in(
        store, settings["themes"]["lunch"], dt.date(2026, 11, 10), exclude=["39"]
    )
    ids = [t["id"] for t in draft["tracks"]]
    assert draft["title"] == "11月10日" and "DJ 请假" in draft["description"]
    assert len(ids) == 15 and len(set(ids)) == 15 and not {"40", "39"} & set(ids)
    assert all(t["reason"].startswith("规则代班") for t in draft["tracks"])


# --- reading editions back ---------------------------------------------------------------------


def test_detail_lists_songs_in_order_with_reasons(store):
    make(store, status="trial")
    out = editions.detail(store, "commute")
    assert (out["title"], out["status"], out["date"]) == ("雨停之后", "trial", DAY)
    assert [(t["position"], t["id"], t["name"], t["in_library"]) for t in out["tracks"]] == [
        (1, "1", "Song 1", True),
        (2, "2", "Song 2", True),
        (3, "900", "Fresh One", False),
    ]
    assert out["tracks"][0]["reason"] == "开场" and out["tracks"][1]["reason"] == ""
    assert editions.detail(store, "night") is None
    assert editions.detail(store, "commute", "1999-01-01") is None


def test_radio_editions_tool(store, monkeypatch, tmp_path):
    from applemusic_mcp import safe_server as safe

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    make(store, status="trial")
    make(store, status="trial", theme="night", title="灯关掉一盏")
    listed = safe.radio_editions()
    assert listed["mode"] == "trial" and listed["shows"]["commute"] == "通勤电台"
    assert {(e["theme"], e["title"], e["tracks"]) for e in listed["editions"]} == {
        ("commute", "雨停之后", 3),
        ("night", "灯关掉一盏", 3),
    }
    assert [e["theme"] for e in safe.radio_editions(theme="night")["editions"]] == ["night"]
    shown = safe.radio_editions(action="show", theme="commute")
    assert shown["program"] == "通勤电台" and shown["tracks"][2]["name"] == "Fresh One"
    assert safe.radio_editions(action="show", theme="lunch")["code"] == "NO_EDITION"
    assert safe.radio_editions(action="show", theme="nope")["code"] == "UNKNOWN_THEME"
    assert (
        safe.radio_editions(action="show", theme="commute", date="yesterday")["code"]
        == "INVALID_INPUT"
    )
    assert safe.radio_editions(action="erase")["code"] == "INVALID_INPUT"


# --- reviewing what the radio brought into the library, and the control tool ----------------------


def test_review_only_touches_songs_the_radio_brought_in(store, settings, live):
    editions.publish(store, live, settings, make(store))  # brings 900 into the library
    out = editions.review_decide(store, live, ["900", "1", "555"], "remove")
    assert out["done"] == ["900"] and {s["id"] for s in out["skipped"]} == {"1", "555"}
    assert ("remove", "i.900") in live.writes and len(
        [w for w in live.writes if w[0] == "remove"]
    ) == 1
    assert editions.pending_library_review(store) == []
    assert (
        editions.review_decide(store, live, ["900"], "remove")["skipped"][0]["why"]
        == "not_in_review_list"
    )
    with pytest.raises(editions.EditionError, match="INVALID_DECISION"):
        editions.review_decide(store, live, ["900"], "wipe")


def test_keep_and_failed_removal(store, settings, live):
    editions.publish(store, live, settings, make(store))
    live.fail_on = "remove"
    out = editions.review_decide(store, live, ["900"], "remove")
    assert out["done"] == [] and out["skipped"] == [{"id": "900", "why": "HTTP_500"}]
    assert len(editions.pending_library_review(store)) == 1  # still waiting: nothing was marked
    assert editions.review_decide(store, None, ["900"], "keep")["done"] == ["900"]
    assert editions.pending_library_review(store) == []


@pytest.fixture
def control(store, live, monkeypatch):
    from applemusic_mcp import safe_server as safe

    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(store.path.parent))
    monkeypatch.setenv("APPLE_MUSIC_ENABLE_WRITES", "true")
    started = []
    monkeypatch.setattr(safe, "_spawn_edition", started.append)
    monkeypatch.setattr(safe, "AccountWriter", lambda **kw: live)
    safe.started = started
    return safe


def removes(live):
    return [w for w in live.writes if w[0] == "remove"]


def test_redo_starts_one_edition_in_the_background(control, monkeypatch):
    assert control.radio_control(action="redo", theme="night")["status"] == "started"
    assert control.started == ["night"]
    assert control.radio_control(action="redo", theme="nope")["code"] == "UNKNOWN_THEME"
    assert control.radio_control(action="erase")["code"] == "INVALID_INPUT"
    monkeypatch.setattr(control.radio_cli, "lock_held", lambda name: True)
    assert control.radio_control(action="redo", theme="night")["status"] == "busy"
    assert control.started == ["night"]  # nothing was started a second time


def test_removing_from_the_library_needs_the_previewed_confirmation(control, store, settings, live):
    editions.publish(store, live, settings, make(store))  # brings 900 into the library
    listed = control.radio_editions(action="library_adds")["songs"]
    assert [s["catalog_id"] for s in listed] == ["900"] and listed[0]["plays_since"] is None

    first = control.radio_control(action="library_remove", song_ids=["900", "1"])
    assert first["status"] == "needs_confirmation" and first["not_in_list"] == ["1"]
    assert [s["catalog_id"] for s in first["will_remove_from_library"]] == ["900"]
    assert first["also_leaves_playlists"] == {"通勤电台": ["900"]}  # it is in the show on air
    assert removes(live) == [] and len(editions.pending_library_review(store)) == 1

    wrong = control.radio_control(action="library_remove", song_ids=["900"], confirm_token="0" * 16)
    assert wrong["status"] == "needs_confirmation" and removes(live) == []
    done = control.radio_control(
        action="library_remove", song_ids=["900", "1"], confirm_token=first["confirm_token"]
    )
    assert (
        done["status"] == "ok"
        and done["done"] == ["900"]
        and removes(live) == [("remove", "i.900")]
    )
    again = control.radio_control(
        action="library_remove", song_ids=["900"], confirm_token=first["confirm_token"]
    )
    assert again["code"] == "NOT_IN_REVIEW_LIST" and len(removes(live)) == 1


def test_a_confirmation_only_covers_the_songs_that_were_shown(control, store, settings, live):
    editions.publish(store, live, settings, make(store))
    with store.tx() as db:
        db.execute(
            "INSERT INTO radio_library_adds(catalog_id, library_id, name, artist, theme, "
            "edition_id, added_at) VALUES('901','i.901','B','b','night',1,?)",
            (NOW,),
        )
    token = control.radio_control(action="library_remove", song_ids=["900"])["confirm_token"]
    widened = control.radio_control(
        action="library_remove", song_ids=["900", "901"], confirm_token=token
    )
    assert widened["status"] == "needs_confirmation" and removes(live) == []


def test_library_tool_input_and_switches(control, store, settings, live, monkeypatch):
    editions.publish(store, live, settings, make(store))
    assert control.radio_control(action="library_remove")["code"] == "SONG_IDS_REQUIRED"
    assert (
        control.radio_control(action="library_keep", song_ids=["i.abc"])["code"] == "INVALID_INPUT"
    )
    bad = control.radio_control(action="library_remove", song_ids=["900"], confirm_token="zz")
    assert bad["code"] == "INVALID_INPUT"
    monkeypatch.delenv("APPLE_MUSIC_ENABLE_WRITES")
    assert (
        control.radio_control(action="library_remove", song_ids=["900"])["code"]
        == "WRITES_DISABLED"
    )
    assert control.radio_control(action="library_keep", song_ids=["900"])["done"] == ["900"]
    assert removes(live) == [] and editions.pending_library_review(store) == []


def test_rollback_tool_previews_then_acts(control, store, settings, live, monkeypatch):
    assert control.radio_control(action="rollback", theme="commute")["code"] == "NOT_LIVE"  # trial
    monkeypatch.setattr(control.radio_config, "load", lambda: {**settings, "mode": "live"})
    nothing = control.radio_control(action="rollback", theme="commute")
    assert nothing["code"] == "NOTHING_TO_ROLL_BACK"
    first_id = make(store)
    editions.publish(store, live, settings, first_id)
    second_id = make(store, ids=("2", "3"), title="第二期", day="2026-11-11")
    editions.publish(store, live, settings, second_id)
    writes_before = len(live.writes)

    preview = control.radio_control(action="rollback", theme="commute")
    assert preview["status"] == "needs_confirmation" and preview["edition_id"] == second_id
    assert preview["takes_back"]["title"] == "第二期" and len(live.writes) == writes_before
    done = control.radio_control(
        action="rollback", theme="commute", confirm_token=preview["confirm_token"]
    )
    assert done["status"] == "ok" and done["rolled_back_edition"] == second_id and done["verified"]
    target = editions.registry(store)["commute"]["playlist_id"]
    assert live.playlists[target]["tracks"] == ["1", "2", "900"]
    assert live.playlists[target]["name"] == "通勤电台｜雨停之后"
    # the same token cannot take a second step back: the latest edition is a different one now
    stale = control.radio_control(
        action="rollback", theme="commute", confirm_token=preview["confirm_token"]
    )
    assert stale["code"] == "NO_EARLIER_STATE"  # the first edition started from an empty playlist
    assert editions.get(store, first_id)["status"] == "published"


def test_plays_since_counts_only_after_the_song_arrived(store, settings, live):
    editions.publish(store, live, settings, make(store))
    with store.tx() as db:
        added = db.execute("SELECT added_at FROM radio_library_adds").fetchone()["added_at"]
        for when, n in (("2020-01-01T10:00:00+00:00", 5), (added, 2)):
            db.execute(
                "INSERT INTO play_events(catalog_id, kind, count, occurred_at, source, time_exact) "
                "VALUES('900','play',?,?,'recent',1)",
                (n, when),
            )
    assert editions.pending_library_review(store)[0]["plays_since"] == 2


def test_rollback_takes_back_what_was_published_last_not_the_highest_revision(
    store, settings, live
):
    # Found on the live account: a day's revision 3 was published, then revision 1 on top of it.
    first = make(store, ids=("4", "5"), title="第一版")
    second = make(store, ids=("1", "2", "3"), title="第二版")
    assert editions.get(store, second)["revision"] > editions.get(store, first)["revision"]
    editions.publish(store, live, settings, second)
    with store.tx() as db:  # on the real account two publishes are never in the same second
        db.execute("UPDATE editions SET published_at='2020-01-01T00:00:00Z' WHERE id=?", (second,))
    editions.publish(store, live, settings, first)
    assert editions.on_air(store, "commute")["id"] == first
    assert editions.rollback_preview(store, "commute")["edition_id"] == first
    done = editions.rollback(store, live, settings, "commute")
    target = editions.registry(store)["commute"]["playlist_id"]
    assert done["rolled_back_edition"] == first and done["verified"]
    assert live.playlists[target]["tracks"] == ["1", "2", "3"]
    assert live.playlists[target]["name"] == "通勤电台｜第二版"
    assert editions.on_air(store, "commute")["id"] == second
    assert editions.on_air(store, "night") is None


def test_plays_since_finds_a_song_the_mac_has_not_linked_yet(store, settings, live):
    """Found on the real library: a song the radio brought in sits in Music.app
    without a catalog link at first, and its plays are recorded under the local track."""
    editions.publish(store, live, settings, make(store))
    (row,) = editions.pending_library_review(store)
    assert row["plays_since"] is None  # no local copy yet: unknown, not zero
    with store.tx() as db:
        added = db.execute("SELECT added_at FROM radio_library_adds").fetchone()["added_at"]
        db.execute(
            "INSERT INTO local_tracks(persistent_id, name, artist, first_seen, last_seen) "
            "VALUES('PIDFRESH', 'Fresh One', 'New Band', ?, ?)",
            (added, added),
        )
    assert editions.pending_library_review(store)[0]["plays_since"] == 0  # there, never played
    with store.tx() as db:
        db.execute(
            "INSERT INTO play_events(persistent_id, kind, count, occurred_at, source, time_exact) "
            "VALUES('PIDFRESH', 'play', 3, ?, 'mac_delta', 1)",
            (added,),
        )
    assert editions.pending_library_review(store)[0]["plays_since"] == 3
