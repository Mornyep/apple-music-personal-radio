"""Radio configuration: one TOML file on this Mac, outside the repository.

The file is created with defaults on first use and is meant to be edited by
hand: themes can be added, removed or retimed, and personal dates live under
``[[anniversaries]]``. It holds no credentials.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import tomllib

from .store import default_dir

FILE_NAME = "config.toml"
DJ_BACKENDS = ("claude", "codex")

DEFAULT_TEXT = """\
# Apple Music 电台配置。只在本机，不进 git，不含任何密钥。改完保存即可，下次运行生效。

# trial：DJ 照常选歌写文案，但只存在本地，不改 Apple Music。
# live ：写入下面各主题对应的受管歌单。
mode = "trial"
dj_model = "sonnet"
# DJ 由谁来跑："claude"（Claude Code，默认）或 "codex"（OpenAI Codex CLI，试验中）。
# 用 codex 时 dj_model 要换成 Codex 的模型名，或者删掉那一行用 Codex 自己的默认。
# dj_backend = "codex"
# 标题、开场白等给听众看的文字用什么语言写。不写或写 "zh-Hans" 是简体中文；
# 也可以写 "zh-Hant"、"ja"、"ko"、"en"，或一个简短的语言名。
# language = "ja"

[weather]
enabled = true
name = "东京"
latitude = 35.68
longitude = 139.76

# 读本机「日历」App 里今天起几天内的日程（只读标题和起止时间），给 DJ 当背景。
[calendar]
enabled = true
days = 3

# 封面要靠本机「音乐」App 传上去。open_music = true：要传封面而「音乐」没开时，
# 在后台悄悄打开它；传完后，如果是电台打开的、又没在放歌，就再关上。
# false：等你自己打开「音乐」时再补传。
[cover]
open_music = false

# 每个主题是一张固定歌单，每天换一期。歌单显示名 = 「节目名｜当天标题」。
# tracks 是曲数的中心值，DJ 可以上下浮动 tolerance 首。refresh 是本机时间。
[themes.commute]
program = "通勤电台"
refresh = "07:00"
tracks = 20
scene = "早上出门、通勤路上。人刚醒，需要一点一点提起精神。"
voice = "清醒、轻快、话不多，像一个已经喝过咖啡的朋友。可以提一句天气或星期几。"

[themes.lunch]
program = "午休电台"
refresh = "11:30"
tracks = 15
scene = "午饭前后的休息时间。可以分心，适合换换口味。"
voice = "随意、松弛，带一点闲聊感，可以有一句轻微的调侃。"

[themes.night]
program = "深夜电台"
refresh = "21:30"
tracks = 25
scene = "晚上回到自己的时间，直到睡前。音量会慢慢调低。"
voice = "安静、克制、短句。不煽情，不说教。"

# 只在节日、换季、纪念日当天出新的一期；其余日子保留上一期。
[themes.special]
program = "特别放送"
refresh = "06:30"
tracks = 20
occasions_only = true
scene = "今天是个特别的日子。围绕这个日子选歌，不必每首都点题。"
voice = "点到为止地提这个日子，像老朋友记得你的习惯，不堆砌祝福语。"

# 自己的日子写在这里，可以写多条：
# [[anniversaries]]
# date = "03-14"
# name = "某个纪念日"
"""

_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
# ``language``: a tag such as "ja" or a short name such as "Deutsch" (any script);
# letters, digits, spaces and hyphens only, at most 32 characters.
_LANGUAGE = re.compile(r"[^\W_][\w -]{0,31}")
# Occasions that are worth a special edition; plain solar terms are context only.
SPECIAL_KINDS = {"jp_holiday", "cn_festival", "season_change", "anniversary", "jp_seasonal"}
# Songs about "right now" an edition may have, all focus entries together, unless the
# file says otherwise. On by default because the user chose it on 2026-12-04: "所有此刻
# 加起来每期最多 4 首". ``focus_limit = 0`` in the file turns the limit off; at most
# FOCUS_LIMIT_MAX.
FOCUS_LIMIT, FOCUS_LIMIT_MAX = 4, 10
# Share of an edition that may be songs the listener has never played (pool.unheard),
# unless the file says otherwise — the user's decision of 2026-12-04: new songs about
# a fifth of an edition, the opening mostly familiar favourites (pool.new_limit).
NEW_SHARE = 0.2


class ConfigError(Exception):
    pass


def path() -> Path:
    return default_dir() / FILE_NAME


def load(file: Optional[Path] = None) -> dict:
    """Read and validate the configuration, creating the default file if absent."""
    file = Path(file) if file else path()
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        file.write_text(DEFAULT_TEXT, encoding="utf-8")
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise ConfigError(f"cannot read {file.name}: {type(exc).__name__}") from None
    return validate(raw)


def validate(raw: dict) -> dict:
    mode = raw.get("mode", "trial")
    if mode not in ("trial", "live"):
        raise ConfigError("mode must be 'trial' or 'live'")
    themes = {}
    for key, spec in (raw.get("themes") or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", key) or not isinstance(spec, dict):
            raise ConfigError(f"theme key {key!r} must be lowercase letters, digits or _")
        program = str(spec.get("program", "")).strip()
        refresh = str(spec.get("refresh", ""))
        tracks, tolerance = spec.get("tracks", 20), spec.get("tolerance", 3)
        if not 1 <= len(program) <= 30 or "｜" in program:
            raise ConfigError(f"themes.{key}.program must be 1–30 characters without '｜'")
        if not _TIME.fullmatch(refresh):
            raise ConfigError(f"themes.{key}.refresh must look like 07:00")
        if not isinstance(tracks, int) or not 5 <= tracks <= 50:
            raise ConfigError(f"themes.{key}.tracks must be between 5 and 50")
        if not isinstance(tolerance, int) or not 0 <= tolerance <= 10:
            raise ConfigError(f"themes.{key}.tolerance must be between 0 and 10")
        themes[key] = {
            "key": key,
            "program": program,
            "refresh": refresh,
            "tracks": tracks,
            "min_tracks": max(1, tracks - tolerance),
            "max_tracks": tracks + tolerance,
            "window_hours": float(spec.get("window_hours", 6)),
            "occasions_only": bool(spec.get("occasions_only", False)),
            "scene": str(spec.get("scene", "")).strip(),
            "voice": str(spec.get("voice", "")).strip(),
        }
    if not themes:
        raise ConfigError("at least one theme is required")
    repeat_limit = raw.get("repeat_limit")
    if repeat_limit is not None and not (
        isinstance(repeat_limit, (int, float))
        and not isinstance(repeat_limit, bool)
        and 0 <= repeat_limit <= 1
    ):
        raise ConfigError("repeat_limit must be a number between 0 and 1")
    focus_limit = raw.get("focus_limit", FOCUS_LIMIT)
    if not (
        isinstance(focus_limit, int)
        and not isinstance(focus_limit, bool)
        and 0 <= focus_limit <= FOCUS_LIMIT_MAX
    ):
        raise ConfigError(f"focus_limit must be a whole number between 0 and {FOCUS_LIMIT_MAX}")
    new_share = raw.get("new_share", NEW_SHARE)
    if not (
        isinstance(new_share, (int, float))
        and not isinstance(new_share, bool)
        and 0 <= new_share <= 1
    ):
        raise ConfigError("new_share must be a number between 0 and 1")
    taste = raw.get("taste", {})
    shadow = taste.get("shadow", []) if isinstance(taste, dict) else None
    if not isinstance(shadow, list) or not all(
        isinstance(m, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", m) for m in shadow
    ):
        raise ConfigError("taste.shadow must be a list of method names")
    backend = raw.get("dj_backend", "claude")
    if backend not in DJ_BACKENDS:
        raise ConfigError("dj_backend must be one of: " + ", ".join(DJ_BACKENDS))
    language = raw.get("language")
    if language is not None:
        if not isinstance(language, str) or not _LANGUAGE.fullmatch(language.strip()):
            raise ConfigError('language must be a short language tag or name, such as "ja" or "en"')
        language = language.strip()
    weather = raw.get("weather") or {}
    anniversaries = [
        {"date": str(a.get("date", "")), "name": str(a.get("name", "")).strip()}
        for a in raw.get("anniversaries") or []
        if isinstance(a, dict)
    ]
    return {
        "mode": mode,
        # Who runs the DJ (dj.run_headless), and with which of its models. Codex
        # has its own model names: without one it uses its default.
        "dj_backend": backend,
        "dj_model": str(raw.get("dj_model", "sonnet" if backend == "claude" else "")),
        # What the listener reads is written in this language (dj.system_prompt).
        # None: Simplified Chinese, the prompt as it has always been.
        "language": language,
        # Share of an edition that may be songs some show aired in the last three
        # days (rules.check_draft). Absent: such songs are warned about, not refused.
        "repeat_limit": float(repeat_limit) if repeat_limit is not None else None,
        # Songs about "right now" (focus) one edition may have, all entries together
        # (rules.check_draft); more and the draft is sent back. 0: no limit.
        "focus_limit": focus_limit or None,
        # Share of an edition that may be songs the listener never played
        # (rules.check_draft, pool.new_limit); more and the draft is sent back.
        "new_share": float(new_share),
        "themes": themes,
        "weather": {
            "enabled": bool(weather.get("enabled", False)),
            "name": str(weather.get("name", "")),
            "latitude": weather.get("latitude"),
            "longitude": weather.get("longitude"),
        },
        "calendar": {
            "enabled": bool((raw.get("calendar") or {}).get("enabled", False)),
            "days": min(7, max(1, int((raw.get("calendar") or {}).get("days", 3)))),
        },
        # Covers are put on through Music.app. open_music: open it in the
        # background when a cover is due and it is closed (quit again afterwards
        # if it was opened for that). Off: covers wait until Music.app is open.
        "cover": {"open_music": bool((raw.get("cover") or {}).get("open_music", False))},
        "anniversaries": [a for a in anniversaries if re.fullmatch(r"\d\d-\d\d", a["date"])],
        # checked where it is used (radio/remote.py); absent means "local only"
        "remote": dict(raw.get("remote") or {}) if isinstance(raw.get("remote"), dict) else {},
        # Taste methods that score each briefing's pool on the side (radio/taste/shadow.py);
        # nothing they say reaches the pool, the briefing or the DJ. Empty: off.
        "taste": {"shadow": list(dict.fromkeys(shadow))},
    }


def set_mode(mode: str, file: Optional[Path] = None) -> None:
    """Switch between trial and live by rewriting only the ``mode = …`` line."""
    if mode not in ("trial", "live"):
        raise ConfigError("mode must be 'trial' or 'live'")
    file = Path(file) if file else path()
    load(file)
    text = file.read_text(encoding="utf-8")
    updated, count = re.subn(r'(?m)^mode\s*=\s*"[a-z]*"', f'mode = "{mode}"', text, count=1)
    file.write_text(updated if count else f'mode = "{mode}"\n' + text, encoding="utf-8")
