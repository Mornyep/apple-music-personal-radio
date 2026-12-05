"""A local dashboard: one self-contained ``index.html`` with the week and month
reviews and the long timeline of the listener's taste.

The page is opened straight from disk (``file://``). It makes no request of any
kind: styles, script and charts are inline, the data is embedded as JSON, and a
Content-Security-Policy forbids loading anything else. Every name in it comes
from outside (song titles, artist names, DJ text), so all of it is escaped on the
way into HTML, and the embedded JSON cannot close its ``<script>`` element.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import json
import os
import time
from pathlib import Path
from typing import Iterable, Optional

from . import review, websync
from .store import Store, default_dir, utcnow

PAGE = "index.html"
KIND_LABELS = {"week": "本周", "month": "本月"}
LANGUAGES = {
    "ja": "日语",
    "en": "英语",
    "zh": "中文",
    "ko": "韩语",
    "zxx": "无人声 / 器乐",
    "de": "德语",
    "fr": "法语",
    "es": "西班牙语",
    "it": "意大利语",
    "la": "拉丁语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "unknown": "未知",
}
VERDICTS = {"love": "喜欢", "block": "别再推"}


# --- escaping -----------------------------------------------------------------------


def esc(value) -> str:
    """Text or attribute value, safe anywhere in HTML."""
    if value is None:
        return ""
    text = html.escape(str(value), quote=True)
    return text.replace("\u2028", "&#x2028;").replace("\u2029", "&#x2029;")


def embed_json(data) -> str:
    """JSON that can sit inside ``<script type="application/json">``: no ``<``,
    ``>`` or ``&`` survives (so neither ``</script>`` nor ``<!--`` can appear),
    and U+2028/U+2029 are escaped as well."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for raw, safe in (
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("&", "\\u0026"),
        (" ", "\\u2028"),
        (" ", "\\u2029"),
    ):
        text = text.replace(raw, safe)
    return text


def _num(value) -> str:
    return "–" if value is None else f"{value:,}"


def _md(day: str) -> str:
    d = dt.date.fromisoformat(day)
    return f"{d.month}月{d.day}日"


def _lang(code: Optional[str]) -> str:
    code = code or "unknown"
    return LANGUAGES.get(code) or LANGUAGES.get(code.split("-")[0].lower()) or code


def _local_time(stamp: Optional[str]) -> str:
    if not stamp:
        return ""
    try:
        moment = dt.datetime.fromtimestamp(websync.epoch(stamp[:19] + "Z"))
    except (ValueError, OverflowError):
        return str(stamp)
    return f"{moment.year}年{moment.month}月{moment.day}日 {moment:%H:%M}"


def _sha256(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


# --- pieces -------------------------------------------------------------------------


def _song_list(items: Iterable[dict], count_key: str = "plays", unit: str = "次") -> str:
    rows = []
    for index, item in enumerate(items, 1):
        name = item.get("name") or "（未知歌曲）"
        artist = item.get("artist") or ""
        rows.append(
            f'<li><span class="rank">{index}</span><span class="who"><b>{esc(name)}</b>'
            f"<small>{esc(artist)}</small></span>"
            f'<span class="n">{_num(item.get(count_key))}{unit}</span></li>'
        )
    return f'<ol class="list">{"".join(rows)}</ol>' if rows else ""


def _artist_list(items: Iterable[dict]) -> str:
    rows = [
        f'<li><span class="rank">{i}</span><span class="who"><b>{esc(a["artist"])}</b></span>'
        f'<span class="n">{_num(a["plays"])}次</span></li>'
        for i, a in enumerate(items, 1)
    ]
    return f'<ol class="list">{"".join(rows)}</ol>' if rows else ""


def _block(title: str, body: str, note: str = "") -> str:
    if not body:
        return ""
    small = f'<p class="note">{esc(note)}</p>' if note else ""
    return f'<div class="block"><h4>{esc(title)}</h4>{body}{small}</div>'


def _badge(coverage: dict) -> str:
    if coverage["status"] == "none":
        return '<span class="badge none">无逐日数据</span>'
    if coverage["status"] == "complete":
        return '<span class="badge ok">记录完整</span>'
    if coverage["unknown_days_before_data"] or coverage["first_day_partial"]:
        return '<span class="badge part">部分覆盖</span>'
    return '<span class="badge part">进行中</span>'


def _why(song: dict) -> str:
    parts = []
    if "added_in_period" in song["why"] and song.get("added"):
        parts.append(f"{_md(song['added'])}加入")
    if "first_play_in_period" in song["why"] and song.get("first_play"):
        parts.append(f"{_md(song['first_play'])}第一次听")
    return "，".join(parts)


def _new_list(items: list) -> str:
    rows = [
        f'<li><span class="rank">{i}</span><span class="who"><b>{esc(s["name"] or "（未知歌曲）")}'
        f'</b><small>{esc(s["artist"] or "")}{" · " if s["artist"] else ""}{esc(_why(s))}'
        f'</small></span><span class="n">{_num(s["plays"])}次</span></li>'
        for i, s in enumerate(items, 1)
    ]
    return f'<ol class="list">{"".join(rows)}</ol>' if rows else ""


def _comparison(cmp: dict) -> str:
    if not cmp["available"]:
        return f'<p class="muted">{esc(cmp["reason"])}</p>'
    change = cmp["totals_change"]
    sign = "+" if change["plays"] > 0 else ""
    lines = [
        f'<p>播放次数比{esc(cmp["previous"]["label"])}'
        f'<b class="delta">{sign}{_num(change["plays"])}</b></p>'
    ]
    for title, key in (("多听了", "rising_artists"), ("少听了", "falling_artists")):
        items = cmp[key] or []
        if items:
            names = "、".join(
                f'{esc(d["artist"])}（{"+" if d["change"] > 0 else ""}{d["change"]}）'
                for d in items
            )
            lines.append(f'<p><span class="muted">{title}</span> {names}</p>')
    if not cmp["fair"]:
        lines.append(f'<p class="note">{esc(cmp["reason"])}</p>')
    return "".join(lines)


def _editions_list(items: list) -> str:
    rows = [
        f'<li><span class="date">{esc(_md(e["date"]))}</span><span class="who"><b>'
        f'{esc(e["title"] or "（无标题）")}</b><small>{esc(e["program"])} · '
        f'{esc(e["status_label"])}</small></span></li>'
        for e in items
    ]
    return f'<ul class="list plain">{"".join(rows)}</ul>' if rows else ""


def _replay_block(rp: dict) -> str:
    if not rp.get("available"):
        return f'<p class="note">{esc(rp.get("note"))}</p>'
    head = (
        f'<p class="muted">{esc(rp["source"])} · 约 {_num(rp.get("minutes"))} 分钟 · '
        f'{_num(rp.get("unique_songs"))} 首歌</p>'
    )
    artists = _song_list(
        [{"name": a["name"], "artist": "", "plays": a["plays"]} for a in rp["top_artists"][:5]]
    )
    albums = _song_list(rp["top_albums"][:5])
    firsts = _song_list(rp["year_songs_first_played_this_month"][:5])
    return (
        head
        + _block("Replay 歌手榜", artists)
        + _block("Replay 专辑榜", albums)
        + _block("本月第一次出现在年度歌曲榜里", firsts, rp["note"])
    )


def _card(data: dict) -> str:
    kind = KIND_LABELS.get(data["kind"], data["kind"])
    totals, coverage = data["totals"], data["coverage"]
    has_daily = coverage["status"] != "none"
    kpis = ""
    if has_daily:
        kpis = (
            '<dl class="kpis">'
            f'<div><dt>播放</dt><dd>{_num(totals["plays"])}</dd></div>'
            f'<div><dt>歌曲</dt><dd>{_num(totals["songs"])}</dd></div>'
            f'<div><dt>有播放的天</dt><dd>{_num(totals["active_days"])}</dd></div>'
            f'<div><dt>约分钟</dt><dd>{_num(totals["minutes_estimated"])}</dd></div>'
            "</dl>"
        )
    prefs = "".join(
        f'<li><span class="who"><b>{esc(p["name"] or p["artist"] or "")}</b>'
        f'<small>{esc(VERDICTS.get(p["verdict"], p["verdict"]))}'
        f'{" · 已撤回" if p["revoked"] else ""}</small></span></li>'
        for p in data["preferences"]
    )
    adds = data["radio"]["library_adds"]
    adds_html = ""
    if adds:
        rows = "".join(
            f'<li><span class="rank">{i}</span><span class="who"><b>{esc(a["name"] or "")}</b>'
            f'<small>{esc(a["artist"] or "")}</small></span><span class="n">'
            + (f'{_num(a["plays_since"])}次' if a["plays_since"] is not None else "次数未知")
            + "</span></li>"
            for i, a in enumerate(adds, 1)
        )
        adds_html = f'<ol class="list">{rows}</ol>'

    library = data["library_added"]
    body = [
        _block("听得最多", _song_list(data["top_songs"][:5])),
        _block("歌手", _artist_list(data["top_artists"][:5])),
        _block("新宠", _new_list(data["new_favorites"][:5]), data["new_favorites_basis"]),
        _block(
            "资料库新增",
            f'<p>加入了 <b>{_num(library["count"])}</b> 首</p>' if library["count"] else "",
        ),
        _block("和上一期比", _comparison(data["comparison"]) if has_daily else ""),
        _block("跳过较多", _song_list(data["skips"][:5], "skips")),
        _block("电台播出", _editions_list(data["radio"]["editions"])),
        _block(
            "电台带进资料库的歌",
            adds_html,
            "数字是加入之后的播放次数；“次数未知”是还没和本机曲目对上。",
        ),
        _block("你说过", f'<ul class="list plain">{prefs}</ul>' if prefs else ""),
    ]
    if "replay" in data:
        body.append(_block("Replay 月度汇总", _replay_block(data["replay"])))
    return (
        f'<article class="card"><header><p class="eyebrow">{esc(kind)}</p>'
        f'<h3>{esc(data["label"])}</h3>{_badge(coverage)}</header>'
        f'<p class="note">{esc(coverage["note"])}</p>{kpis}{"".join(body)}</article>'
    )


def _rank_class(rank: Optional[int]) -> str:
    if rank is None:
        return "h0"
    if rank == 1:
        return "h1"
    if rank <= 3:
        return "h2"
    if rank <= 5:
        return "h3"
    if rank <= 10:
        return "h4"
    return "h5"


def _heatmap(tl: dict) -> str:
    grid = tl["artist_ranks"]
    months = grid["months"]
    if not months or not grid["artists"]:
        return '<p class="muted">还没有 Replay 月度数据。</p>'
    years: list = []
    for month in months:
        year = month[:4]
        if years and years[-1][0] == year:
            years[-1][1] += 1
        else:
            years.append([year, 1])
    head_years = "".join(f'<th colspan="{n}" class="yr">{esc(y)}</th>' for y, n in years)
    head_months = "".join(f'<th class="mo">{int(m[5:])}</th>' for m in months)
    rows = []
    for r, artist in enumerate(grid["artists"]):
        cells = "".join(
            f'<td class="{_rank_class(rank)}" data-r="{r}" data-c="{c}"'
            + (f' aria-label="{esc(months[c])} 第{rank}名">' if rank else ">")
            + "</td>"
            for c, rank in enumerate(artist["ranks"])
        )
        rows.append(
            f'<tr><th scope="row" title="{esc(artist["name"])}">{esc(artist["name"])}</th>'
            f"{cells}</tr>"
        )
    legend = "".join(
        f'<span><i class="{cls}"></i>{label}</span>'
        for cls, label in (
            ("h1", "第 1"),
            ("h2", "2–3"),
            ("h3", "4–5"),
            ("h4", "6–10"),
            ("h5", "11–20"),
            ("h0", "未进前 20"),
        )
    )
    return (
        f'<div class="legend">{legend}</div><div class="scroll"><table class="heat">'
        f'<thead><tr><th class="corner"></th>{head_years}</tr>'
        f'<tr><th class="corner"></th>{head_months}</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def _shifts(tl: dict, count: int = 12) -> str:
    items = []
    for shift in reversed(tl["shifts"][-count:]):
        parts = []
        if shift["entered"]:
            names = "、".join(esc(a["name"]) for a in shift["entered"][:5])
            parts.append(f'<p><span class="tag up">新进前十</span>{names}</p>')
        if shift["left"]:
            names = "、".join(esc(a["name"]) for a in shift["left"][:5])
            parts.append(f'<p><span class="tag down">掉出前二十</span>{names}</p>')
        if not parts:
            parts.append('<p class="muted">前十没有新面孔</p>')
        y, m = shift["month"].split("-")
        top = esc(shift["number_one"] or "–")
        items.append(
            f'<li><div class="when">{int(y)}年{int(m)}月</div><div class="what">'
            f'<p class="lead">第一名 <b>{top}</b></p>{"".join(parts)}</div></li>'
        )
    return f'<ol class="shifts">{"".join(items)}</ol>' if items else ""


def _bars(values: list, tips: list, labels: list, height: int = 150) -> str:
    """A single-series column chart as inline SVG (no xmlns needed inside HTML)."""
    width, top, bottom, left = 640, 22, 26, 4
    plot_w, plot_h = width - left * 2, height - top - bottom
    peak = max(values) if values else 0
    n = max(len(values), 1)
    step = plot_w / n
    bar = max(min(step - 2, 28), 1.5)
    shapes = []
    for i, (value, tip) in enumerate(zip(values, tips)):
        h = (value / peak * plot_h) if peak else 0
        x = left + i * step + (step - bar) / 2
        y = top + plot_h - h
        bar_rect = (
            f'<rect class="bar" x="{x:.1f}" y="{y:.1f}" width="{bar:.1f}" '
            f'height="{h:.1f}" rx="{min(2, bar / 2):.1f}"></rect>'
            if h > 0
            else ""
        )
        shapes.append(
            f'<g data-tip="{esc(tip)}"><rect class="hit" x="{left + i * step:.1f}" y="{top}" '
            f'width="{step:.1f}" height="{plot_h}"></rect>{bar_rect}</g>'
        )
    ticks = "".join(
        f'<text class="tick" x="{min(max(left + i * step + step / 2, 24), width - 24):.1f}" '
        f'y="{height - 6}" text-anchor="middle">{esc(label)}</text>'
        for i, label in enumerate(labels)
        if label
    )
    axis_y = top + plot_h
    base = f'<line class="axis" x1="{left}" x2="{width - left}" y1="{axis_y}" y2="{axis_y}"></line>'
    peak_label = (
        f'<text class="tick" x="{left}" y="{top - 6}">最高 {_num(peak)}</text>' if peak else ""
    )
    inner = base + "".join(shapes) + ticks + peak_label
    return f'<svg class="chart" viewBox="0 0 {width} {height}" role="img">{inner}</svg>'


def _daily(tl: dict) -> str:
    days = tl["daily"]
    if not days:
        return '<p class="muted">还没有逐日播放记录。</p>'
    first = dt.date.fromisoformat(days[0]["day"])
    last = dt.date.fromisoformat(days[-1]["day"])
    span = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    known = {d["day"]: d for d in days}
    values, tips, labels = [], [], []
    for i, day in enumerate(span):
        entry = known.get(day.isoformat(), {"plays": 0, "skips": 0})
        values.append(entry["plays"])
        tips.append(
            f"{day.month}月{day.day}日 · 播放 {entry['plays']} 次 · 跳过 {entry['skips']} 次"
        )
        labels.append(f"{day.month}/{day.day}" if i in (0, len(span) - 1) else "")
    note = (
        f'<p class="note">逐日记录从 {esc(_md(tl["data_from"]))} 开始，目前有 {len(span)} 天；'
        "更早的日子没有逐日数据。</p>"
        if tl.get("data_from")
        else ""
    )
    return _bars(values, tips, labels) + note


def _growth(tl: dict) -> str:
    rows = tl["library_growth"]
    if not rows:
        return '<p class="muted">还没有资料库数据。</p>'
    values = [r["added"] for r in rows]
    tips, labels = [], []
    for i, r in enumerate(rows):
        y, m = r["month"].split("-")
        tips.append(f"{int(y)}年{int(m)}月 · 加入 {r['added']} 首 · 累计 {r['total']} 首")
        labels.append(y if i == 0 or m == "01" else "")
    total = rows[-1]["total"]
    peak = max(rows, key=lambda r: (r["added"], r["month"]))
    py, pm = peak["month"].split("-")
    lead = (
        f'<p class="stat"><b>{_num(total)}</b> 首 <span class="muted">最多的一个月是 '
        f'{int(py)}年{int(pm)}月（{_num(peak["added"])} 首）</span></p>'
    )
    return (
        lead
        + _bars(values, tips, labels)
        + f'<p class="note">{esc(tl["library_growth_basis"])}</p>'
    )


def _languages(tl: dict) -> str:
    langs = tl["languages"]

    def rows(items: list) -> str:
        shown, rest = items[:6], items[6:]
        if rest:
            shown = shown + [
                {
                    "locale": "其他",
                    "count": sum(i["count"] for i in rest),
                    "share": round(sum(i["share"] for i in rest), 3),
                }
            ]
        out = []
        for item in shown:
            label = item["locale"] if item["locale"] == "其他" else _lang(item["locale"])
            pct = item["share"] * 100
            out.append(
                f'<li><span class="lname">{esc(label)}</span><span class="track">'
                f'<span class="fill" style="width:{pct:.1f}%"></span></span>'
                f'<span class="n">{pct:.1f}%</span></li>'
            )
        return f'<ul class="langs">{"".join(out)}</ul>'

    if not langs["by_plays"]:
        return '<p class="muted">还没有资料库数据。</p>'
    return (
        '<div class="two">'
        f'<div><h4>按累计播放</h4>{rows(langs["by_plays"])}</div>'
        f'<div><h4>按歌曲数</h4>{rows(langs["by_songs"])}</div></div>'
        f'<p class="note">{esc(langs["basis"])}</p>'
    )


def _years(tl: dict) -> str:
    cols = [
        f'<div><h4>{esc(y["year"])} 年</h4>{_song_list(y["songs"][:10])}</div>'
        for y in reversed(tl["years"])
        if y["songs"]
    ]
    return f'<div class="years">{"".join(cols)}</div>' if cols else ""


def _archive(items: list) -> str:
    if not items:
        return '<p class="muted">还没有期次。</p>'
    rows = "".join(
        f'<tr><td class="date">{esc(e["date"])}</td><td>{esc(e["program"])}</td>'
        f'<td class="title">{esc(e["title"] or "（无标题）")}</td>'
        f'<td class="status">{esc(e["status_label"])}</td></tr>'
        for e in items
    )
    return (
        '<div class="scroll"><table class="archive"><thead><tr><th>日期</th><th>节目</th>'
        f"<th>标题</th><th>状态</th></tr></thead><tbody>{rows}</tbody></table></div>"
    )


def _clean_reviews(reviews) -> list:
    out = []
    for item in reviews or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        out.append(
            {
                "kind": str(item.get("kind") or ""),
                "label": str(item.get("label") or ""),
                "text": text,
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return out


def _reviews(items: list) -> str:
    if not items:
        return ""
    articles = "".join(
        f'<article class="dj"><header><p class="eyebrow">'
        f'{esc(KIND_LABELS.get(r["kind"], r["kind"]))}</p><h3>{esc(r["label"])}</h3>'
        f'<time>{esc(_local_time(r["created_at"]) or r["created_at"])}</time></header>'
        f'<p class="say">{esc(r["text"])}</p></article>'
        for r in items
    )
    return '<section id="dj"><h2>DJ 的回顾</h2><div class="cards">' f"{articles}</div></section>"


# --- page ---------------------------------------------------------------------------

STYLE = """
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;
--muted:#6f6d68;--grid:#e1e0d9;--axis:#c3c2b7;--border:rgba(11,11,11,.10);--bar:#2a78d6;
--h1:#104281;--h2:#256abf;--h3:#5598e7;--h4:#9ec5f4;--h5:#dbe9fb;--h0:#efeee9;
--ok:#006300;--part:#8a5a00;--up:#006300;--down:#a33a3a}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;
--ink:#f0efec;--ink2:#c3c2b7;--muted:#9a988f;--grid:#2c2c2a;--axis:#383835;
--border:rgba(255,255,255,.10);--bar:#3987e5;--h1:#cde2fb;--h2:#86b6ef;--h3:#3987e5;
--h4:#1c5cab;--h5:#163d6b;--h0:#242423;--ok:#0ca30c;--part:#e0a030;--up:#0ca30c;
--down:#e66767}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.55 system-ui,-apple-system,
"PingFang SC","Hiragino Sans","Segoe UI",sans-serif}
main{max-width:1120px;margin:0 auto;padding:32px 16px 48px}
h1{font-size:22px;font-weight:600;margin:0}
h2{font-size:17px;font-weight:600;margin:0 0 4px}
h3{font-size:17px;font-weight:600;margin:2px 0 0}
h4{font-size:13px;font-weight:600;color:var(--ink2);margin:0 0 6px}
p{margin:0}
section{margin-top:40px}
.sub,.muted{color:var(--muted)}
.sub{margin-top:4px;font-size:13px}
.desc{color:var(--ink2);font-size:13px;margin-bottom:14px}
.note{color:var(--muted);font-size:12px;margin-top:6px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:16px}
.card,.panel,.dj{background:var(--surface);border:1px solid var(--border);border-radius:12px;
padding:20px;min-width:0}
.card header,.dj header{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px}
.card header h3,.dj header h3{flex:1 1 auto}
.eyebrow{width:100%;font-size:12px;color:var(--muted);letter-spacing:.04em}
.badge{font-size:12px;padding:1px 8px;border-radius:999px;border:1px solid currentColor}
.badge.ok{color:var(--ok)}.badge.part{color:var(--part)}.badge.none{color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:16px 0 4px}
.kpis div{min-width:0}
.kpis dt{font-size:12px;color:var(--muted)}
.kpis dd{margin:0;font-size:24px;font-weight:600}
.block{margin-top:18px;padding-top:14px;border-top:1px solid var(--grid)}
.list{list-style:none;margin:0;padding:0}
.list li{display:flex;align-items:baseline;gap:10px;padding:4px 0}
.list .rank,.list .date{width:1.4em;flex:none;color:var(--muted);font-size:12px;
font-variant-numeric:tabular-nums}
.list .date{width:auto;min-width:3.6em}
.list .who{flex:1 1 auto;min-width:0;display:flex;flex-direction:column}
.list .who b{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.list .who small{color:var(--muted);font-size:12px;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.n{flex:none;color:var(--ink2);font-size:13px;font-variant-numeric:tabular-nums}
.delta{margin-left:6px}
.block p+p{margin-top:4px}
.panel+.panel{margin-top:16px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:16px}
.grid2 .panel+.panel{margin-top:0}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}
.legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--ink2);
margin-bottom:10px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{width:12px;height:12px;border-radius:3px;display:inline-block}
.heat{border-collapse:separate;border-spacing:2px;font-size:12px}
.heat th{font-weight:400;color:var(--muted)}
.heat th[scope=row]{position:sticky;left:0;z-index:1;background:var(--surface);text-align:left;
max-width:9.5em;min-width:6em;padding-right:8px;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap;color:var(--ink)}
.heat .corner{position:sticky;left:0;z-index:1;background:var(--surface)}
.heat .yr{text-align:left;color:var(--ink2);border-left:1px solid var(--axis);padding-left:3px}
.heat .mo{font-size:9px;width:16px}
.heat td{width:16px;height:16px;min-width:16px;border-radius:3px;padding:0}
.h0{background:var(--h0)}.h1{background:var(--h1)}.h2{background:var(--h2)}
.h3{background:var(--h3)}.h4{background:var(--h4)}.h5{background:var(--h5)}
.heat td:not(.h0):hover,.heat td:focus{outline:2px solid var(--ink);outline-offset:0}
.shifts{list-style:none;margin:0;padding:0}
.shifts li{display:grid;grid-template-columns:6.5em 1fr;gap:12px;padding:10px 0;
border-top:1px solid var(--grid)}
.shifts li:first-child{border-top:0}
.when{color:var(--ink2);font-size:13px;font-variant-numeric:tabular-nums}
.what p{font-size:13px;margin-top:3px}
.what .lead{margin-top:0;font-size:14px}
.tag{display:inline-block;font-size:11px;margin-right:6px;color:var(--muted)}
.tag.up{color:var(--up)}.tag.down{color:var(--down)}
.chart{display:block;width:100%;height:auto;margin-top:8px}
.chart .bar{fill:var(--bar)}
.chart .hit{fill:transparent}
.chart g:hover .hit{fill:var(--grid)}
.chart .axis{stroke:var(--axis);stroke-width:1}
.chart .tick{fill:var(--muted);font-size:15px}
.stat{font-size:14px}.stat b{font-size:22px;font-weight:600;margin-right:2px}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:16px}
.langs{list-style:none;margin:0;padding:0}
.langs li{display:grid;grid-template-columns:7.5em 1fr 3.6em;align-items:center;gap:8px;
padding:3px 0;font-size:13px}
.lname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.track{height:8px;border-radius:4px;background:var(--h0);overflow:hidden}
.fill{display:block;height:100%;background:var(--bar);border-radius:4px}
.years{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:16px}
.archive{width:100%;border-collapse:collapse;font-size:13px}
.archive th{text-align:left;font-weight:500;color:var(--muted);padding:6px 8px;
border-bottom:1px solid var(--grid)}
.archive td{padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
.archive .date{white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--ink2)}
.archive .status{white-space:nowrap;color:var(--muted)}
.dj time{font-size:12px;color:var(--muted)}
.say{margin-top:12px;white-space:pre-wrap;line-height:1.75}
footer{margin-top:48px;color:var(--muted);font-size:12px}
footer p+p{margin-top:4px}
#tip{position:fixed;z-index:10;pointer-events:none;max-width:280px;padding:6px 9px;
border-radius:6px;background:var(--ink);color:var(--page);font-size:12px;line-height:1.4}
#tip[hidden]{display:none}
@media (max-width:560px){main{padding-top:24px}.kpis{grid-template-columns:repeat(2,1fr)}
.kpis dd{font-size:20px}.card,.panel,.dj{padding:16px}.shifts li{grid-template-columns:1fr;gap:2px}}
"""

SCRIPT = """
(function(){
var data=JSON.parse(document.getElementById('radio-data').textContent);
var grid=data.timeline.artist_ranks,months=data.timeline.months;
var tip=document.getElementById('tip');
function cellText(el){
  var r=+el.getAttribute('data-r'),c=+el.getAttribute('data-c');
  var a=grid.artists[r];if(!a)return '';
  var rank=a.ranks[c],m=grid.months[c],plays=null;
  var month=months[c];
  if(month){for(var i=0;i<month.artists.length;i++){
    if(month.artists[i].id===a.id){plays=month.artists[i].plays;break;}}}
  var t=m+' · '+a.name+' · ';
  t+=rank?('第 '+rank+' 名'):'未进前 20';
  if(plays!=null)t+=' · '+plays+' 次';
  return t;
}
function text(el){
  if(el.hasAttribute('data-r'))return cellText(el);
  return el.getAttribute('data-tip')||'';
}
function show(el,x,y){
  var t=text(el);if(!t){hide();return;}
  tip.textContent=t;tip.hidden=false;
  var w=tip.offsetWidth,h=tip.offsetHeight;
  var left=Math.min(x+12,window.innerWidth-w-8),top=y-h-10;
  if(top<8)top=y+16;
  tip.style.left=Math.max(8,left)+'px';tip.style.top=top+'px';
}
function hide(){tip.hidden=true;}
function target(e){
  var el=e.target;
  while(el&&el!==document.body){
    if(el.hasAttribute&&(el.hasAttribute('data-tip')||el.hasAttribute('data-r')))return el;
    el=el.parentNode;}
  return null;
}
document.addEventListener('pointermove',function(e){
  var el=target(e);if(el)show(el,e.clientX,e.clientY);else hide();});
document.addEventListener('pointerleave',hide);
document.addEventListener('scroll',hide,true);
document.addEventListener('focusin',function(e){
  var el=target(e);if(!el){hide();return;}
  var b=el.getBoundingClientRect();show(el,b.left,b.top);});
})();
"""


def _page(payload: dict, generated: str) -> str:
    week, month, tl = payload["week"], payload["month"], payload["timeline"]
    script = SCRIPT.strip()
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_sha256(script)}'; img-src data:; base-uri 'none'; "
        "form-action 'none'"
    )
    months = tl["months"]
    span = ""
    if months:
        a, b = months[0]["month"].split("-"), months[-1]["month"].split("-")
        span = f"{int(a[0])}年{int(a[1])}月到{int(b[0])}年{int(b[1])}月，"
    grid = tl["artist_ranks"]
    body = [
        "<header>",
        "<h1>收听回顾</h1>",
        f'<p class="sub">生成于 {esc(generated)} · 数据只在这台 Mac 上</p>',
        "</header>",
        _reviews(payload["reviews"]),
        '<section id="now"><h2>这周和这个月</h2>',
        '<p class="desc">逐日播放记录从采集开始那天才有；之前的日子是“不知道”，不是“没听”。</p>',
        f'<div class="cards">{_card(week)}{_card(month)}</div></section>',
        '<section id="taste"><h2>口味变化</h2>',
        f'<p class="desc">{esc(span)}每个月 Replay 歌手榜里的排名。'
        f'一行是一位歌手：进过某个月前五的 {grid["candidates"]} 位里，'
        f'上榜月份最多的 {grid["shown"]} 位，按第一次进前十的时间排。</p>',
        f'<div class="panel">{_heatmap(tl)}</div>',
        f'<div class="panel"><h4>每个月的变化</h4>{_shifts(tl)}</div>',
        "</section>",
        '<section id="numbers"><div class="grid2">',
        f'<div class="panel"><h2>逐日播放</h2>{_daily(tl)}</div>',
        f'<div class="panel"><h2>资料库增长</h2>{_growth(tl)}</div>',
        "</div>",
        f'<div class="panel"><h2>语言构成</h2>{_languages(tl)}</div>',
        "</section>",
    ]
    years = _years(tl)
    if years:
        body.append(
            '<section id="years"><h2>每年听得最多的歌</h2>'
            '<p class="desc">Apple Music Replay 年度歌曲榜</p>'
            f'<div class="panel">{years}</div></section>'
        )
    body += [
        '<section id="archive"><h2>电台期次</h2>',
        f'<div class="panel">{_archive(payload["editions"])}</div></section>',
        "<footer>",
        f'<p>{esc(tl["sources"]["months"])}；{esc(tl["sources"]["years"])}。</p>',
        "<p>逐日播放来自本机采集；分钟数是播放次数乘歌曲时长的估算。这个页面不连网。</p>",
        "</footer>",
    ]
    return (
        "<!doctype html>\n"
        '<html lang="zh-Hans"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{esc(csp)}">'
        '<meta name="referrer" content="no-referrer">'
        '<meta name="color-scheme" content="light dark">'
        f"<title>收听回顾</title><style>{STYLE.strip()}</style></head>"
        f'<body><main>{"".join(body)}</main><div id="tip" role="tooltip" hidden></div>'
        f'<script type="application/json" id="radio-data">{embed_json(payload)}</script>'
        f"<script>{script}</script></body></html>\n"
    )


def build(store: Store, reviews=None, now: Optional[str] = None) -> str:
    """The page as text (nothing is written)."""
    now = now or utcnow()
    payload = {
        "generated_at": now,
        "week": review.summary(store, "week", now=now),
        "month": review.summary(store, "month", now=now),
        "timeline": review.timeline(store, now=now),
        "editions": review.edition_archive(store),
        "reviews": _clean_reviews(reviews),
    }
    return _page(payload, _local_time(now))


def _write_private(path: Path, text: str) -> None:
    directory = path.parent
    if directory.is_symlink():
        raise RuntimeError("UNSAFE_DASHBOARD_PATH")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    if path.is_symlink():
        raise RuntimeError("UNSAFE_DASHBOARD_PATH")
    temp = directory / f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        if temp.exists():
            temp.unlink()
        raise
    os.chmod(path, 0o600)


def render(
    store: Store, out_dir: Optional[Path] = None, reviews=None, now: Optional[str] = None
) -> Path:
    """Write the dashboard and return the path of its ``index.html``. The folder
    is private to the user (0700) and so is the page (0600)."""
    target = Path(out_dir) if out_dir else default_dir() / "dashboard"
    path = target / PAGE
    _write_private(path, build(store, reviews=reviews, now=now))
    return path


__all__ = ["build", "embed_json", "esc", "render"]
