import base64
import hashlib
import json
import os
import re
import stat
import time
from html.parser import HTMLParser
from itertools import count

import pytest

from applemusic_mcp.radio import dashboard, editions
from applemusic_mcp.radio.store import Store, set_meta
from tests.radio_helpers import add_track

NOW = "2026-11-12T03:00:00Z"
EVIL = "</script><img src=x onerror=alert(1)>"
SNEAKY = "<!--  -->&amp;"
_ids = count(1)


@pytest.fixture(autouse=True)
def tokyo():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Tokyo"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


def play(db, at, pid, n=1):
    db.execute(
        "INSERT INTO play_events(source, kind, persistent_id, occurred_at, time_exact, count, "
        "dedupe_key) VALUES('mac_delta','play',?,?,1,?,?)",
        (pid, at, n, next(_ids)),
    )


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db" / "radio.sqlite3")
    with s.tx() as db:
        set_meta(db, "local_baseline_at", "2026-11-01T15:00:00Z")
        add_track(db, 1, EVIL, EVIL, plays=3, added="2026-11-10T00:00:00Z")
        add_track(db, 2, SNEAKY, "Band", plays=40, locale="en-US")
        play(db, "2026-11-10T03:00:00Z", "P1", 3)
        play(db, "2026-11-11T03:00:00Z", "P2", 2)
        for sid, month in (("month-2026-9", 9), ("month-2026-10", 10)):
            db.execute(
                "INSERT INTO replay_summaries VALUES(?,?,?,?,?,?)",
                (sid, "month", 2026, month, '{"listenTimeInMinutes": 100}', NOW),
            )
            db.execute(
                "INSERT INTO replay_items VALUES(?,?,?,?,?,?,?,?,?,?)",
                (sid, "artist", 1, "a1", EVIL, None, 9, 30, None, None),
            )
        db.execute(
            "INSERT INTO replay_summaries VALUES('year-2026','year',2026,NULL,'{}',?)", (NOW,)
        )
        db.execute(
            "INSERT INTO replay_items VALUES('year-2026','song',1,'s1',?,?,5,NULL,NULL,NULL)",
            (EVIL, SNEAKY),
        )
    editions.record(
        s,
        theme="night",
        day="2026-11-10",
        origin="dj",
        status="trial",
        title=EVIL,
        description="",
        track_ids=["1"],
    )
    return s


class Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.scripts, self._in = [], [], None

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "script":
            self._in = dict(attrs)
            self.scripts.append([dict(attrs), ""])

    def handle_endtag(self, tag):
        if tag == "script":
            self._in = None

    def handle_data(self, data):
        if self._in is not None:
            self.scripts[-1][1] += data


def parse(text):
    parser = Collector()
    parser.feed(text)
    return parser


def test_render_writes_a_private_page(store, tmp_path):
    out = tmp_path / "out"
    out.mkdir(mode=0o755)
    os.chmod(out, 0o755)
    path = dashboard.render(store, out_dir=out, now=NOW)
    assert path == out / "index.html" and path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    assert [p.name for p in out.iterdir()] == ["index.html"]  # no temp file left behind


def test_default_location(store, tmp_path, monkeypatch):
    monkeypatch.setenv("APPLEMUSIC_RADIO_DIR", str(tmp_path / "home"))
    path = dashboard.render(store, now=NOW)
    assert path == tmp_path / "home" / "dashboard" / "index.html"
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_refuses_symlinks(store, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(RuntimeError):
        dashboard.render(store, out_dir=link, now=NOW)
    (real / "index.html").symlink_to(tmp_path / "elsewhere.html")
    with pytest.raises(RuntimeError):
        dashboard.render(store, out_dir=real, now=NOW)
    assert not (tmp_path / "elsewhere.html").exists()


def test_page_is_self_contained(store):
    text = dashboard.build(store, now=NOW)
    assert "http://" not in text and "https://" not in text
    parsed = parse(text)
    for tag, attrs in parsed.tags:
        assert "src" not in attrs, tag
        assert tag not in ("link", "iframe", "object", "embed", "img", "base", "form")
        assert not (tag == "a" and "href" in attrs)
    csp = next(
        a["content"] for t, a in parsed.tags if a.get("http-equiv") == "Content-Security-Policy"
    )
    assert "default-src 'none'" in csp and "connect-src" not in csp
    # the one executable script is allowed by its exact hash, nothing else
    (code,) = [body for attrs, body in parsed.scripts if "type" not in attrs]
    digest = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in csp


def test_hostile_names_cannot_break_the_page(store):
    text = dashboard.build(
        store,
        reviews=[{"kind": "week", "label": EVIL, "text": EVIL + "\n第二行", "created_at": NOW}],
        now=NOW,
    )
    assert text.count("</script>") == 2  # the data block and the script, nothing more
    assert "<img" not in text and "<!--" not in text
    assert " " not in text and " " not in text
    parsed = parse(text)
    assert [t for t, _ in parsed.tags].count("script") == 2
    assert not any(t == "img" for t, _ in parsed.tags)
    (data,) = [body for attrs, body in parsed.scripts if attrs.get("type") == "application/json"]
    payload = json.loads(data)  # still valid JSON, and the names arrive intact
    assert payload["week"]["top_songs"][0]["name"] == EVIL
    assert payload["timeline"]["years"][0]["songs"][0]["artist"] == SNEAKY
    assert payload["reviews"][0]["text"] == EVIL + "\n第二行"
    assert payload["editions"][0]["title"] == EVIL
    assert "&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;" in text  # shown as text


def test_reviews_block_only_when_given(store):
    without = dashboard.build(store, now=NOW)
    assert "DJ 的回顾" not in without
    page = dashboard.build(
        store,
        reviews=[
            {"kind": "month", "label": "2026年11月", "text": "这个月雨很多。", "created_at": NOW},
            "not a dict",
            {"kind": "week", "label": "空的", "text": "  "},
        ],
        now=NOW,
    )
    assert "DJ 的回顾" in page and "这个月雨很多。" in page and "空的" not in page


def test_output_is_deterministic(store, tmp_path):
    reviews = [{"kind": "week", "label": "本周", "text": "你好", "created_at": NOW}]
    first = dashboard.render(store, out_dir=tmp_path / "a", reviews=reviews, now=NOW)
    second = dashboard.render(store, out_dir=tmp_path / "b", reviews=reviews, now=NOW)
    assert first.read_bytes() == second.read_bytes()
    assert dashboard.build(store, now=NOW) == dashboard.build(store, now=NOW)


def test_page_content(store):
    text = dashboard.build(store, now=NOW)
    for heading in ("这周和这个月", "口味变化", "逐日播放", "资料库增长", "语言构成", "电台期次"):
        assert heading in text
    assert "2026年11月9日–11月15日" in text and "2026年11月" in text
    assert "部分覆盖" in text or "进行中" in text
    assert 'lang="zh-Hans"' in text and "prefers-color-scheme:dark" in text
    assert re.search(r'<meta name="viewport" content="width=device-width', text)
    assert "英语" in text and "日语" in text


def test_empty_database_renders(tmp_path):
    empty = Store(tmp_path / "empty.sqlite3")
    path = dashboard.render(empty, out_dir=tmp_path / "out", now=NOW)
    text = path.read_text(encoding="utf-8")
    assert "无逐日数据" in text and "还没有 Replay 月度数据" in text
    assert "http://" not in text and "https://" not in text


def test_embed_json_escapes_everything_dangerous():
    raw = dashboard.embed_json({"x": "</script><!--&  "})
    assert not re.search(r"[<>&  ]", raw)
    assert json.loads(raw) == {"x": "</script><!--&  "}
