"""Daily cover renderer: real off-screen renders into tmp_path (macOS only; no network,
no AppleScript, no Music.app)."""

import datetime as dt
import hashlib
import itertools
import math
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

if sys.platform != "darwin":
    pytest.skip("cover rendering needs macOS Quartz/AppKit", allow_module_level=True)
objc = pytest.importorskip("objc", reason="pyobjc is needed for off-screen rendering")
Q = pytest.importorskip("Quartz", reason="pyobjc Quartz is needed for off-screen rendering")
AppKit = pytest.importorskip("AppKit", reason="pyobjc AppKit is needed to draw text")

from applemusic_mcp.radio import cover  # noqa: E402

DAY = dt.date(2026, 11, 10)
SHOWS = {
    "commute": "通勤电台",
    "lunch": "午休电台",
    "evening": "傍晚电台",
    "night": "深夜电台",
    "special": "特别放送",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="module", autouse=True)
def _offscreen_available():
    """Skip (not fake a pass) when this session cannot create an off-screen bitmap context."""
    cs = Q.CGColorSpaceCreateWithName(Q.kCGColorSpaceSRGB)
    ctx = Q.CGBitmapContextCreate(None, 8, 8, 8, 32, cs, Q.kCGImageAlphaNoneSkipLast)
    if ctx is None:
        pytest.skip("CoreGraphics could not create an off-screen bitmap context here")
    if AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False) is None:
        pytest.skip("AppKit could not wrap an off-screen context for text drawing here")


def _render(tmp_path, name="cover.png", **overrides):
    kwargs = dict(
        theme="commute",
        program="通勤电台",
        day=DAY,
        weekday_zh="周二",
        weather_zh="晴",
        weather_code=0,
    )
    kwargs.update(overrides)
    return cover.render_cover(tmp_path / name, **kwargs)


def _chunks(data: bytes):
    assert data[:8] == PNG_SIGNATURE
    pos, chunks = 8, []
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])
        assert crc == zlib.crc32(kind + body), f"bad CRC on {kind!r}"
        chunks.append((kind, body))
        pos += 12 + length
    return chunks


def test_png_is_1200_square_rgb_without_alpha(tmp_path):
    info = _render(tmp_path)
    data = Path(info["path"]).read_bytes()

    chunks = _chunks(data)
    kinds = [kind for kind, _ in chunks]
    assert kinds == [b"IHDR", b"sRGB", b"IDAT", b"IEND"]
    assert b"tRNS" not in kinds
    width, height, depth, colour_type, _, _, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    assert (width, height) == (1200, 1200)
    assert depth == 8 and colour_type == 2 and interlace == 0  # 8-bit truecolour, no alpha
    raw = zlib.decompress(chunks[2][1])
    assert len(raw) == 1200 * (1 + 1200 * 3)  # filter byte + RGB per row

    assert len(data) < 1_500_000
    assert info == {
        "path": str(tmp_path / "cover.png"),
        "width": 1200,
        "height": 1200,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    # atomic write leaves no temp file (conftest's autouse audit fixture owns tmp_path/.cache)
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["cover.png"]


def test_same_inputs_give_identical_bytes(tmp_path):
    first = _render(tmp_path, "a.png", seed="x")
    second = _render(tmp_path, "b.png", seed="x")
    assert first["sha256"] == second["sha256"]
    assert Path(first["path"]).read_bytes() == Path(second["path"]).read_bytes()


def test_identical_bytes_in_a_separate_process(tmp_path):
    """Daily runs are separate launchd processes: the bytes must not depend on the session."""
    here = _render(tmp_path, "here.png", seed="proc")
    src = str(Path(cover.__file__).resolve().parents[2])
    code = (
        "import datetime, sys\n"
        "from applemusic_mcp.radio.cover import render_cover\n"
        "info = render_cover(sys.argv[1], theme='commute', program='通勤电台',\n"
        "    day=datetime.date(2026, 11, 10), weekday_zh='周二', weather_zh='晴',\n"
        "    weather_code=0, seed='proc')\n"
        "print(info['sha256'])\n"
    )
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": src}
    out = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "there.png")],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert out.stdout.strip() == here["sha256"]


def test_repeated_renders_do_not_leak_memory(tmp_path):
    """A long-running caller must not grow by a bitmap per cover (PyObjC NSData/CFData leaks)."""
    src = str(Path(cover.__file__).resolve().parents[2])
    code = (
        "import datetime, resource, sys\n"
        "from applemusic_mcp.radio.cover import render_cover\n"
        "def draw(i):\n"
        "    render_cover(sys.argv[1], theme='commute', program='通勤电台',\n"
        "        day=datetime.date(2026, 1, 1) + datetime.timedelta(i), weekday_zh='周二',\n"
        "        weather_code=45)\n"
        "draw(0); draw(1)\n"
        "base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        "for i in range(2, 22):\n"
        "    draw(i)\n"
        "print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - base)\n"
    )
    env = {"HOME": os.environ.get("HOME", "/tmp"), "PYTHONPATH": src}
    out = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "leak.png")],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    growth_mb = int(out.stdout.strip()) / 1e6  # ru_maxrss is in bytes on macOS
    assert growth_mb < 40, f"20 renders grew the process by {growth_mb:.0f} MB"


def test_different_day_gives_different_bytes(tmp_path):
    a = _render(tmp_path, "a.png", day=dt.date(2026, 11, 10))
    b = _render(tmp_path, "b.png", day=dt.date(2026, 11, 11))
    assert a["sha256"] != b["sha256"]


def test_background_itself_varies_with_seed(tmp_path):
    """Same text, different seed: only the colour field can differ."""
    a = _render(tmp_path, "a.png", seed="one")
    b = _render(tmp_path, "b.png", seed="two")
    assert a["sha256"] != b["sha256"]


def test_different_theme_gives_different_bytes(tmp_path):
    shas = {_render(tmp_path, f"{t}.png", theme=t, program="电台")["sha256"] for t in SHOWS}
    assert len(shas) == len(SHOWS)


def test_weather_changes_colour_but_not_layout():
    clear = cover._draw("night", "深夜电台", DAY, "周二", None, 0, None, "")
    rain = cover._draw("night", "深夜电台", DAY, "周二", None, 63, None, "")
    assert cover._pixels(clear[0]) != cover._pixels(rain[0])
    assert [line[4] for line in clear[1]] == [line[4] for line in rain[1]]


def test_shows_are_distinguishable_by_colour():
    """Regression guard: mean colour of every show stays far from every other show."""

    def mean_rgb(theme, code, day):
        raw = cover._pixels(cover._draw(theme, "x", day, "周二", None, code, None, "")[0])
        samples = [(y * 1200 + x) * 4 for y in range(0, 1200, 40) for x in range(0, 1200, 40)]
        return tuple(sum(raw[i + c] for i in samples) / len(samples) for c in range(3))

    days = (dt.date(2026, 11, 10), dt.date(2026, 11, 11))
    means = {t: [mean_rgb(t, code, d) for code in (None, 0, 63, 73) for d in days] for t in SHOWS}
    for a, b in itertools.combinations(SHOWS, 2):
        closest = min(math.dist(p, q) for p in means[a] for q in means[b])
        assert closest > 35, f"{a} and {b} drift too close ({closest:.1f})"


@pytest.mark.parametrize("theme", [*SHOWS, "default"])
def test_contrast_guard_holds_for_every_weather(theme):
    for code in (None, 0, 2, 3, 45, 53, 63, 73, 95):
        for day in (dt.date(2026, 1, 1), dt.date(2026, 6, 15), dt.date(2026, 12, 31)):
            _, lines, contrast = cover._draw(
                theme, "通勤电台", day, "周四", "雷阵雨", code, "立冬", ""
            )
            for role, *_, target, _ in lines:
                assert contrast[role] >= target, (theme, code, day, role, contrast[role])


def test_weather_class_maps_wmo_codes_then_keywords():
    assert cover.weather_class(0) == "clear"
    assert cover.weather_class(2) == "partly"
    assert cover.weather_class(3) == "overcast"
    assert cover.weather_class(48) == "fog"
    assert cover.weather_class(55) == "drizzle"
    assert cover.weather_class(81) == "rain"
    assert cover.weather_class(86) == "snow"
    assert cover.weather_class(96) == "thunder"
    assert cover.weather_class(None, "雷阵雨") == "thunder"  # 雷 beats 雨
    assert cover.weather_class(None, "小雪转阴") == "snow"
    assert cover.weather_class(None, "晴") == "clear"
    assert cover.weather_class(None, "沙尘") is None
    assert cover.weather_class(None, None) is None
    assert cover.weather_class(0, "大雨") == "clear"  # the code wins when present


def test_fit_line_shrinks_then_truncates_without_overflow():
    short, size, _ = cover.fit_line("立冬", "subtitle", 1016)
    assert short == "立冬" and size == cover.ROLES["subtitle"][1]

    long_text = "献给所有在凌晨两点还醒着的人" * 5  # 70 characters
    cut, size, attr = cover.fit_line(long_text, "subtitle", 1016)
    assert cut.endswith("…") and long_text.startswith(cut[:-1])
    assert size == cover.ROLES["subtitle"][2]
    assert cover._width(attr) <= 1016

    medium = "深夜电台 · 给睡不着的你和窗外的雨"
    used, size, attr = cover.fit_line(medium, "program", 1016)
    assert used == medium  # shrinks before it ever cuts
    assert cover.ROLES["program"][2] <= size < cover.ROLES["program"][1]
    assert cover._width(attr) <= 1016

    for punctuated in ("周二 · " * 30, "一二三、" * 40, "立冬：" * 50):
        cut, _, attr = cover.fit_line(punctuated, "weekday", 600)
        assert cut.endswith("…") and cut[-2] not in cover._TRIM  # no "、…" or " …"
        assert cover._width(attr) <= 600


def test_missing_cjk_fonts_fall_back_to_the_system_cascade(tmp_path, monkeypatch):
    """Fonts are resolved by name; if PingFang/Hiragino vanish the system font still draws CJK."""
    _, normal, _ = cover._draw("special", "特别放送", DAY, "周二", "晴", 0, "立冬", "")
    missing = {weight: ("NoSuchFont-Bold", "AlsoMissing-W6") for weight in cover._CJK_FONTS}
    monkeypatch.setattr(cover, "_CJK_FONTS", missing)
    assert cover._font("program", 68).fontName() not in {"PingFangSC-Semibold", "HiraginoSans-W6"}

    _, fallback, contrast = cover._draw("special", "特别放送", DAY, "周二", "晴", 0, "立冬", "")
    widths = {line[0]: line[4][2] for line in normal}
    for role, attr, *_, rect, target, _ in fallback:
        assert rect[2] > 0.75 * widths[role], role
        assert contrast[role] >= target
        # the text system substitutes a real CJK face, not the LastResort "tofu" font
        fixed = AppKit.NSMutableAttributedString.alloc().initWithAttributedString_(attr)
        fixed.fixAttributesInRange_((0, fixed.length()))
        used = fixed.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)[0]
        assert "LastResort" not in used.fontName(), role
    assert _render(tmp_path, theme="special", subtitle="立冬")["bytes"] > 0


def test_chinese_and_overlong_text_render_inside_the_canvas(tmp_path):
    subtitle = "春节特别节目：" + "新年第一首歌，" * 40
    info = _render(
        tmp_path,
        theme="special",
        program="特别放送 · 二〇二七年春节特别篇 · 很长很长的节目名",
        subtitle=subtitle,
        weather_zh="雷阵雨伴有冰雹",
        weather_code=99,
    )
    assert info["bytes"] > 0

    _, lines, _ = cover._draw(
        "special", "特别放送 · 很长很长的节目名" * 3, DAY, "周二", "晴", 0, subtitle, ""
    )
    rects = {role: rect for role, _, _, _, rect, _, _ in lines}
    assert set(rects) == {"program", "subtitle", "weekday", "date"}
    for role, (x, y, w, h) in rects.items():
        assert cover.MARGIN - 1 <= x and x + w <= 1200 - cover.MARGIN + 1, role
        assert 0 <= y and y + h <= 1200, role
    # vertical order without overlap: program > subtitle > date > weekday
    order = ["program", "subtitle", "date", "weekday"]
    for upper, lower in zip(order, order[1:]):
        assert rects[upper][1] > rects[lower][1] + rects[lower][3], (upper, lower)


@pytest.mark.parametrize("day", [dt.date(2027, 1, 1), dt.date(2026, 12, 31)])
def test_single_and_double_digit_dates_fit(day):
    _, lines, _ = cover._draw("lunch", "午休电台", day, "周五", None, None, None, "")
    (date_rect,) = [rect for role, _, _, _, rect, _, _ in lines if role == "date"]
    x, _, w, _ = date_rect
    assert x + w <= 1200 - cover.MARGIN


def test_unknown_theme_falls_back_to_the_neutral_palette(tmp_path):
    jazz = _render(tmp_path, "jazz.png", theme="jazz", program="爵士之夜")
    default = _render(tmp_path, "default.png", theme="default", program="爵士之夜")
    assert jazz["sha256"] == default["sha256"]
    padded = _render(tmp_path, "padded.png", theme="  Night ")
    night = _render(tmp_path, "night.png", theme="night")
    assert padded["sha256"] == night["sha256"]


def test_demo_cases_cover_every_show_and_edge_case():
    stems = [stem for stem, _ in cover._demo_cases()]
    for theme in SHOWS:
        assert sum(stem.startswith(f"{theme}-") for stem in stems) >= 3
    for edge in ("edge-long-subtitle", "edge-0101-no-weather", "edge-1231-thunder"):
        assert edge in stems
    assert "edge-unknown-theme" in stems


def test_demo_cli_writes_pngs(tmp_path, monkeypatch, capsys):
    one = next(iter(cover._demo_cases()))
    monkeypatch.setattr(cover, "_demo_cases", lambda: iter([one]))
    assert cover.main(["--demo", str(tmp_path / "demo")]) == 0
    written = list((tmp_path / "demo").glob("*.png"))
    assert [p.stem for p in written] == [one[0]]
    assert written[0].read_bytes()[:8] == PNG_SIGNATURE
    assert one[0] in capsys.readouterr().out


# --- scene covers and drawn motifs ----------------------------------------------------------------


def test_scene_cover_is_a_png_and_the_same_every_time(tmp_path):
    kwargs = dict(title="冬天的晚上", mood="cool", motif="snow", footer="11.10 · 周二", seed="p.x")
    one = cover.render_scene_cover(tmp_path / "a.png", **kwargs)
    two = cover.render_scene_cover(tmp_path / "b.png", **kwargs)
    assert one["sha256"] == two["sha256"] and (one["width"], one["height"]) == (1200, 1200)
    other = cover.render_scene_cover(tmp_path / "c.png", **{**kwargs, "seed": "p.y"})
    assert other["sha256"] != one["sha256"]  # another playlist, another picture
    plain = cover.render_scene_cover(tmp_path / "d.png", **{**kwargs, "motif": None})
    assert plain["sha256"] != one["sha256"]


@pytest.mark.parametrize("mood", sorted(cover.SCENES))
@pytest.mark.parametrize("motif", [None, "snow", "tree"])
def test_scene_text_stays_readable_on_every_palette_and_motif(mood, motif):
    with objc.autorelease_pool():
        _, lines, contrast = cover._draw_scene(
            mood, "一个人过的平安夜也要听歌", "12.24 · 周四", "场景歌单", motif, "s"
        )
    for role, *_rest, rect, target, _top in lines:
        assert contrast[role] >= target, (mood, motif, role, contrast[role])
        assert rect[0] >= cover.MARGIN - 1 and rect[0] + rect[2] <= cover.SIZE - cover.MARGIN + 1


def test_title_is_set_large_and_broken_at_sensible_places():
    width = cover.SIZE - 2 * cover.MARGIN
    assert cover.fit_title("冬の夜、ひとり", width) == (200, ["冬の夜、", "ひとり"])
    # a separator next to the line break is dropped; inside a line it stays
    assert cover.fit_title("厨房电台 · 今晚开火", width) == (200, ["厨房电台", "今晚开火"])
    assert cover.fit_title("A · B", width)[1] == ["A · B"]
    size, rows = cover.fit_title("雨天", width)
    assert (size, rows) == (200, ["雨天"])
    size, rows = cover.fit_title("一个人过的平安夜也要听歌", width)
    assert len(rows) <= 3 and "".join(rows) == "一个人过的平安夜也要听歌" and size >= 120
    size, rows = cover.fit_title("Late night coding session", width)
    assert all(" " not in row or row == row.strip() for row in rows)
    assert "".join(rows).replace(" ", "") == "Latenightcodingsession"  # words are never split
    for row in cover.fit_title("周末、在家、打扫", width)[1]:
        assert row[0] not in "、，。"  # a line never starts with a closing mark
    size, rows = cover.fit_title("很长" * 40, width)
    assert size == cover.TITLE_SIZES[-1] and rows[-1].endswith("…") and len(rows) <= 3


def test_a_long_title_does_not_run_into_the_tree():
    from applemusic_mcp.radio import motifs

    _, _, _, box = motifs.tree_box(cover.SIZE)
    with objc.autorelease_pool():
        _, short, _ = cover._draw_scene("festive", "圣诞夜的客厅", "12.24", "场景歌单", "tree", "s")
        _, long, _ = cover._draw_scene(
            "festive", "一个人过的平安夜也要听歌", "12.24", "场景歌单", "tree", "s"
        )
    # the short name is set large, as chosen; it may brush the foot of the tree
    assert max(r[3] for role, *_x, r, _t, _z in short if role.startswith("title")) > 150
    for role, *_rest, rect, _target, _top in long:
        if role.startswith("title"):
            assert rect[0] + rect[2] <= box[0] + 100  # kept left of the tree


def test_the_tree_stands_upper_right():
    from applemusic_mcp.radio import motifs

    cx, foot, height, box = motifs.tree_box(1200)
    assert 850 < cx < 950 and foot > 500 and foot + height < 1100
    assert box[0] > 600 and box[0] + box[2] <= 1200


def test_daily_cover_gets_snow_only_when_it_snows(tmp_path):
    common = dict(
        theme="night", program="深夜电台", day=dt.date(2026, 1, 5), weekday_zh="周一", seed="s"
    )
    plain = cover.render_cover(tmp_path / "a.png", weather_zh="雪", weather_code=71, **common)
    snowy = cover.render_cover(
        tmp_path / "b.png", weather_zh="雪", weather_code=71, motif="auto", **common
    )
    dry = cover.render_cover(
        tmp_path / "c.png", weather_zh="晴", weather_code=0, motif="auto", **common
    )
    dry_plain = cover.render_cover(tmp_path / "d.png", weather_zh="晴", weather_code=0, **common)
    assert snowy["sha256"] != plain["sha256"] and dry["sha256"] == dry_plain["sha256"]
