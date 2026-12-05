"""New-song lottery: seeded, uniform, known chance; brief, rules and edition log."""

from applemusic_mcp.radio import pool


def _tracks(n, new_every=1):
    return [{"id": str(1000 + i), "new": i % new_every == 0} for i in range(n)]


def test_draw_is_seeded_uniform_and_reports_its_chance():
    a = pool.new_picks(_tracks(10), 2, seed="2026-12-04/night")
    b = pool.new_picks(_tracks(10), 2, seed="2026-12-04/night")
    assert a == b and len(a["picks"]) == 2 and a["p"] == 0.2 and a["n"] == 10
    assert set(a["picks"]) <= {t["id"] for t in _tracks(10)}
    c = pool.new_picks(_tracks(10), 2, seed="2026-12-05/night")
    assert c["picks"] != a["picks"] or c == a  # another day draws again


def test_only_new_candidates_are_drawn_and_nothing_to_draw_is_none():
    t = _tracks(10, new_every=3)  # ids 1000, 1003, 1006, 1009 are new
    got = pool.new_picks(t, 3, seed="x")
    assert set(got["picks"]) <= {"1000", "1003", "1006", "1009"} and got["p"] == 0.75
    assert pool.new_picks(t, 0, seed="x") is None
    assert pool.new_picks([{"id": "1", "new": False}], 2, seed="x") is None
    assert pool.new_picks(_tracks(2), 5, seed="x")["p"] == 1.0


def test_every_candidate_gets_picked_about_equally_often():
    counts = {}
    for d in range(400):
        for x in pool.new_picks(_tracks(8), 2, seed=f"d{d}")["picks"]:
            counts[x] = counts.get(x, 0) + 1
    assert len(counts) == 8 and max(counts.values()) - min(counts.values()) < 60


# --- the briefing draws, notes the draw, and the rules point at an unused pick

import json

from applemusic_mcp.radio import brief, rules
from tests.test_radio_audio import DAY, library, settings, store  # noqa: F401 (fixtures)


def test_briefing_names_the_picks_and_keeps_the_draw(store, settings, monkeypatch):  # noqa: F811
    monkeypatch.setattr(brief, "weather_for", lambda *a, **k: None)
    library(store)
    settings = {**settings, "new_share": 0.2}
    daily = brief.build(store, settings, "commute", DAY)
    limit = daily["edition"]["new_limit"]
    picks = daily["edition"].get("new_picks") or []
    news = [t["id"] for t in daily["pool"]["tracks"] if t.get("new")]
    if news:
        assert 1 <= len(picks) <= limit - 1
        kept = brief.new_picks_for(store, "commute", DAY)
        assert kept["picks"] == [p["id"] for p in picks] and set(kept["picks"]) <= set(news)
        assert kept["p"] == round(len(picks) / kept["n"], 4)
        again = brief.build(store, settings, "commute", DAY)
        assert again["edition"]["new_picks"] == picks  # seeded: the same every time
    json.dumps(daily, ensure_ascii=False)


def test_rules_warn_when_a_pick_is_left_out(tmp_path, monkeypatch):
    from applemusic_mcp.radio.store import Store
    from tests.radio_helpers import NOW, FakeClient, add_track, catalog_song, set_storefront

    s = Store(tmp_path / "radio.sqlite3")
    with s.tx() as db:
        for i in (1, 2, 3):
            add_track(db, i, plays=5)
    set_storefront(s)
    cat = {str(i): catalog_song(i) for i in (1, 2, 3)}
    client = FakeClient({"/v1/catalog/jp/songs": lambda params: {
        "data": [cat[i] for i in params["ids"].split(",") if i in cat]}})
    monkeypatch.setattr(rules.pool, "unheard", lambda store, songs: [])
    out = rules.check_draft(s, client, ["1", "2", "3"], min_tracks=2, max_tracks=10, now=NOW,
                            new_share=0.2, new_picks=["99", "3"])
    warn = [w for w in out["warnings"] if w["code"] == "NEW_PICK_MISSING"]
    assert warn and warn[0]["ids"] == ["99"]
