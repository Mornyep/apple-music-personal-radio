"""The wrapper around the headless DJ.

launchd runs this; it decides which editions are due, starts a headless Claude
that can only read (see ``dj_server``), checks the draft it hands in, and — only
then, and only in live mode — writes the edition through ``editions.publish``.

The DJ never holds a write tool. If it fails twice, a rule-based stand-in edition
takes its place and the user is told.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from . import brief, dj_server, editions, focus, health, report, rules, system
from .config import SPECIAL_KINDS
from .store import Store, default_dir, utcnow
from .webclient import WebClient, WebError
from .writer import AccountWriter

RUN_TIMEOUT = 600  # seconds one headless run may take
RETRY_PAUSE = 60  # before the second attempt after a failed run
TITLE_MAX, DESCRIPTION_MAX = 20, 90
ALLOWED_TOOLS = ",".join(f"mcp__radio__{name}" for name in dj_server.TOOLS)
FATAL = {"CLAUDE_NOT_FOUND", "CODEX_NOT_FOUND", "USAGE_LIMIT", "NOT_LOGGED_IN"}  # a second try cannot help

SYSTEM_PROMPT = """\
你是一档私人电台的 DJ，只为一位听众做节目。每一期是一张歌单：你选歌、排顺序、起标题、写一两句开场白。

怎么工作
1. 先调用 radio_brief，从头到尾读完今天的情况和这位听众。简报的最后一项是 brief_id：交稿时把它的值原样填进 brief_id，它证明你读完了简报。如果 radio_brief 报错，或者内容没有到 brief_id 就断了，再调用一次；还是读不到，就把 brief_id 留空直接交稿，不要靠搜索结果硬凑一期——没读完简报的稿子不会被采用。
2. 需要时用 radio_library（搜听众自己的资料库）、radio_search 和 radio_tracks（搜整个曲库）自己找歌。brief 里的 pool 只是参考，不是限制。
3. 定稿前调用 radio_check，errors 必须为空；warnings 由你权衡，但 RECENTLY_AIRED 里列出的歌（正在歇着的）要换掉，NEW_IN_OPENING 点到的新歌要挪到中段，再查一次。
4. 按要求的格式交稿，不输出别的内容。

此刻
- brief 的 now.focus 是这位听众此刻在做、在追的事（正在参加的联动、在追的作品、今天要办的事）。它比一般口味优先。
- 有内容时，每期一共带三四首和它有关的歌：主题曲、片尾曲、角色歌、原声都算。now.focus 有几条都加在一起算，不是每条各三四首——同一部作品常常有好几条；上限写在 now.meaning 里，超过就会被退回。先用 radio_library 在他的资料库里找，再用 radio_search 找库外的。分散放在不同位置，不要连排，开头几首里最多一两首。
- 这些歌同样不重播：带 resting 的不用。没歇着的相关的歌不够时，一期只放一两首、甚至不放都可以——不要为了凑数重播，也不要为了凑数去库外硬找。
- 文字里可以点到它，但不要每期都提，也不要解释它是什么。
- 没有内容就照常做。

选歌
- 曲数以 target_tracks 为准，可以在 track_range 之内上下浮动一两首。
- 像真人排一档节目：有开场，有起伏，有收尾；同一位歌手不要连着放。
- 以这位听众的口味为主。他从没播放过的新歌每期最多 edition.new_limit 首（约五分之一，按交稿曲数算，超过会被退回），放在中段，不放在前三首；开头几首以他熟悉、常听的歌为主。很久没听的老歌可以带一两首回来。
- 电台刚放过的歌不要再放。搜索结果里带 resting 的歌正在歇着（还挂在某一档歌单上、近三天放过、14 天里放了三次以上、或一个月里三次在听众顺着听时被略过（点过星的除外）；听众自己另外在听的歌不受"三次以上"限制），不要用；aired_days_ago、aired_14d 是电台自己的播出记录，只作参考。听众的 plays、played_days_ago 说的是他自己的收听，不是电台有没有放过，"他最近听过"不是再放一遍的理由。
- 没听过的歌不要只从 pool 里拿。每期至少一首由你自己想到：凭你对他常听的歌手、作品和风格的了解，想到他多半会喜欢、资料库里却没有的歌，用 radio_search 确认曲库里有再放进来，它也算在新歌的名额里。想不到合适的就不硬加，没把握的歌不要拿来凑数。
- 结合今天（星期几、天气、季节、节日），但不要每首都点题。

文字——最要紧的是不像机器写的
- 全部用简体中文写。歌名、歌手名保持原文，除此之外不夹日文假名或英文单词。
- title：这一期的标题，不含节目名，14 个字以内。不要和 recent_editions 的标题重复，也不要沿用同一个句式。
- description：一到两句开场白，60 字以内。像主持人开口的第一句话：具体、平常，带一点今天的细节（天气、星期几、或者点到某一首歌）。
- 不用这些词和腔调：治愈、陪伴、旅程、邂逅、时光、心灵、沉浸、氛围感、温柔地、让我们、为你、愿你。不用感叹号，不用表情符号，不用排比和对仗，不讲道理，不总结人生。
- 遵守 brief 里的 voice。
- reason：每首歌一句，说清为什么选它、为什么放在这个位置，是写给听众本人看的，二十字上下。
- 说到听众的习惯时只用 brief 里给出的事实（plays、played_days_ago、favorited 等），不要自己推算日期，拿不准就不说。
- 不要替听众假设身份和日程（比如上班、上学、加班），brief 的 now 里写了才说。
"""

# ``language`` in config.toml. Absent or DEFAULT_LANGUAGE: SYSTEM_PROMPT exactly as it
# is. Anything else: system_prompt adds a section after it. The tags named in the
# default config get their own name; any other value is passed on as written.
DEFAULT_LANGUAGE = "zh-Hans"
# Other ways people write Simplified Chinese: they must not switch the prompt either.
_DEFAULT_LANGUAGE_ALIASES = {"zh-hans", "zh-cn", "zh-sg", "zh", "简体中文", "中文"}
LANGUAGE_NAMES = {"zh-hant": "繁體中文", "ja": "日本語", "ko": "한국어", "en": "English"}


def system_prompt(config: dict) -> str:
    """The DJ's system prompt for this configuration."""
    language = config.get("language")
    if not language or language.lower() in _DEFAULT_LANGUAGE_ALIASES:
        return SYSTEM_PROMPT
    name = LANGUAGE_NAMES.get(language.lower(), language)
    label = name if name == language else f"{name}（{language}）"
    return SYSTEM_PROMPT + (
        "\n语言\n"
        f"- 这位听众用{label}。上面「文字」里「全部用简体中文写」那一条不再适用：title、"
        f"description、每首歌的 reason，以及其他所有给听众看的文字，都用{label}写。"
        "歌名、歌手名照旧保持原文。\n"
        "- 简报（radio_brief）、各个工具的返回和退稿意见仍然是中文，那是写给你看的；"
        "不要因为它们是中文就改用中文写。\n"
        f"- 上面那张中文的禁用词表，换成{label}里同类的套话和腔调，同样不用。其余要求照旧。\n"
        "- 上面的字数照旧是目标。硬上限按字符算，空格和标点也算："
        f"title 最多 {TITLE_MAX} 个字符，description 最多 {DESCRIPTION_MAX} 个字符，"
        "超过会被退回；用字母拼写的语言要写得更短。\n"
    )


OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["brief_id", "title", "description", "tracks"],
    "properties": {
        "brief_id": {"type": "string"},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tracks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "reason"],
                "properties": {"id": {"type": "string"}, "reason": {"type": "string"}},
            },
        },
    },
}


def claude_binary() -> Optional[str]:
    chosen = os.environ.get("APPLEMUSIC_RADIO_CLAUDE")
    candidates = (
        [chosen]
        if chosen
        else [
            str(Path.home() / ".local/bin/claude"),
            str(Path.home() / ".local/bin/claude.exe"),
            shutil.which("claude"),
        ]
    )
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def user_prompt(theme: dict, day: dt.date, feedback: str = "") -> str:
    text = f"请制作「{theme['program']}」{day.isoformat()} 这一期。"
    if feedback:
        text += f"\n上一稿没有通过检查：{feedback}\n请修正后重新交稿。"
    return text


def build_command(binary: str, config: dict, theme_key: str, day: dt.date, prompt: str) -> list:
    servers = {
        "mcpServers": {
            "radio": {
                "command": sys.executable,
                "args": ["-m", "applemusic_mcp.radio.dj_server"],
                "env": {
                    "APPLEMUSIC_RADIO_THEME": theme_key,
                    "APPLEMUSIC_RADIO_DATE": day.isoformat(),
                    **{k: v for k, v in os.environ.items() if k.startswith("APPLEMUSIC_")},
                },
            }
        }
    }
    return [
        binary, "-p", prompt,
        "--model", config["dj_model"],
        "--restricted",  # no user settings, hooks, plugins or global instructions
        "--strict-mcp-config", "--mcp-config", json.dumps(servers),
        "--tools", "",  # no built-in tools at all
        "--allowedTools", ALLOWED_TOOLS,
        "--permission-prompts", "none",  # anything else is refused, nobody is asked
        "--output-format", "json",
        "--json-schema", json.dumps(OUTPUT_SCHEMA),
        "--no-session-persistence",
        "--system-prompt", system_prompt(config),
    ]  # fmt: skip


def run_headless(config: dict, theme_key: str, day: dt.date, prompt: str) -> dict:
    """One headless DJ run. Returns ``{"ok": True, "draft", "info"}`` or
    ``{"ok": False, "code", "info"}`` — never raises for a failed run.
    Claude Code runs it unless ``dj_backend`` says otherwise."""
    if config.get("dj_backend") == "codex":
        from . import dj_codex

        return dj_codex.run(config, theme_key, day, prompt)
    binary = claude_binary()
    if not binary:
        return {"ok": False, "code": "CLAUDE_NOT_FOUND", "info": {}}
    workdir = default_dir() / "dj-workdir"
    workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = {
        **system.child_env(),
        **{k: v for k, v in os.environ.items() if k.startswith("APPLEMUSIC_")},
        # set only on the cloud runner, where the DJ signs in with a long-lived token
        **{k: os.environ[k] for k in ("CLAUDE_CODE_OAUTH_TOKEN",) if os.environ.get(k)},
    }
    try:
        done = subprocess.run(
            build_command(binary, config, theme_key, day, prompt),
            cwd=workdir, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=RUN_TIMEOUT, **system.quiet(),
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": "TIMEOUT", "info": {}}
    except Exception:
        return {"ok": False, "code": "LAUNCH_FAILED", "info": {}}
    try:
        output = json.loads(done.stdout)
    except Exception:
        return {"ok": False, "code": f"BAD_OUTPUT_EXIT_{done.returncode}", "info": {}}
    usage = output.get("usage") or {}
    info = {
        "models": list((output.get("modelUsage") or {}).keys()),
        "turns": output.get("num_turns"),
        "seconds": round((output.get("duration_ms") or 0) / 1000, 1),
        "nominal_cost_usd": output.get("total_cost_usd"),
        "input_tokens": sum(
            usage.get(k) or 0
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ),
        "output_tokens": usage.get("output_tokens"),
        "denied_tools": [d.get("tool_name") for d in output.get("permission_denials") or []],
    }
    if output.get("is_error") or done.returncode != 0:
        status = output.get("api_error_status")
        text = str(output.get("result") or "").lower()
        if status == 429 or "usage limit" in text or "rate limit" in text:
            return {"ok": False, "code": "USAGE_LIMIT", "info": info}
        if status == 401 or "login" in text:
            return {"ok": False, "code": "NOT_LOGGED_IN", "info": info}
        return {"ok": False, "code": f"DJ_ERROR_{status or done.returncode}", "info": info}
    draft = output.get("structured_output")
    if not isinstance(draft, dict):
        return {"ok": False, "code": "NO_DRAFT", "info": info}
    return {"ok": True, "draft": draft, "info": info}


BLIND = "brief_id 不对，说明没有读完 radio_brief 的内容：先调用 radio_brief，一直读到最后的 brief_id，再做这一期"
# An accepted edition with more than this share of songs that are still resting
# (and more than HEAVY_REPEATS of them) is reported to the owner.
HEAVY_SHARE, HEAVY_REPEATS = 0.3, 3


def _aired(store: Store, config: dict) -> Optional[dict]:
    """What the radio aired lately — or None if that cannot be worked out, so that
    neither the DJ's edition nor the stand-in fails for want of it."""
    try:
        return report.exposure(store, shows=config["themes"])
    except Exception:
        return None


# What the DJ was offered (``run_info["offered"]``): see ``dj_server.offer_codes``.
BUCKET_CODES, SOURCE_CODES = dj_server.BUCKET_CODES, dj_server.SOURCE_CODES
offer_codes = dj_server.offer_codes


def _briefing_size(store: Store, config: dict, theme_key: str, day: dt.date) -> tuple:
    """How large the briefing is that the DJ is about to be sent, and whether
    candidates had to be left out to make it fit — kept with the run, so that a
    briefing growing towards the limit is seen before it is lost again. Also
    returns the candidates it offers (``offer_codes``; None if it failed) — what the
    edition keeps if the DJ's own briefing was not noted."""
    try:
        told = dj_server.briefing(store, config, theme_key, day)
    except Exception as exc:
        return {"brief_error": type(exc).__name__}, None
    size = {
        "brief_chars": len(dj_server.text(told)),
        "pool_left_out": (told.get("pool") or {}).get("left_out", 0),
    }
    try:  # a ledger: never a reason not to make the edition
        offered = offer_codes(store, told)
    except Exception:
        offered = None
    return size, offered


def offer_log(codes: dict, picked, source: str = "sent") -> dict:
    """``run_info["offered"]``: ``pool``, the candidates in the order offered, each
    as its code and catalog id, separated by spaces; ``picked``, for every song of
    the edition the code of the candidate it was, or "search" for a song the DJ found
    itself; ``source``, "sent" when this is the briefing the DJ was sent
    (``dj_server.keep_offered``), or "rebuilt" when that was not noted and the
    wrapper's own copy, built before the run, stands in for it."""
    return {
        "pool": " ".join(code + catalog_id for catalog_id, code in codes.items()),
        "picked": " ".join(codes.get(str(x), "search") for x in picked),
        "source": source,
    }


def draft_problems(draft: dict, recent_titles=(), expected: Optional[str] = None) -> list:
    """Problems with the text and shape of a draft (the songs are checked by rules).
    With ``expected`` (``brief.brief_id``), a draft that does not hand it back was made
    without the briefing and is refused before anything else is looked at."""
    if expected is not None and str(draft.get("brief_id") or "").strip() != expected:
        return [BLIND]
    problems = []
    title = str(draft.get("title") or "").strip()
    description = str(draft.get("description") or "").strip()
    tracks = draft.get("tracks")
    if not title or len(title) > TITLE_MAX or editions.SEPARATOR in title or "\n" in title:
        problems.append(f"title 要有内容、不超过 {TITLE_MAX} 字、不含「｜」和换行")
    elif title in set(recent_titles):
        problems.append("title 和最近某一期重复了")
    if not description or len(description) > DESCRIPTION_MAX:
        problems.append(f"description 要有内容、不超过 {DESCRIPTION_MAX} 字")
    if not isinstance(tracks, list) or not all(isinstance(t, dict) and t.get("id") for t in tracks):
        problems.append("tracks 必须是带 id 的歌曲列表")
    return problems


def _log_run(
    store: Store, theme_key: str, day: dt.date, started: str, outcome: str, detail
) -> None:
    with store.tx() as db:
        db.execute(
            "INSERT INTO dj_runs(theme, edition_date, started_at, finished_at, outcome, detail) "
            "VALUES(?,?,?,?,?,?)",
            (theme_key, day.isoformat(), started, utcnow(), outcome,
             json.dumps(detail, ensure_ascii=False)),
        )  # fmt: skip


def _set_cover_fields(store: Store, edition_id: int, path, status: str) -> None:
    with store.tx() as db:
        db.execute(
            "UPDATE editions SET cover_path=COALESCE(?, cover_path), cover_status=? WHERE id=?",
            (str(path) if path else None, status, edition_id),
        )


def render_cover(store: Store, config: dict, edition_id: int) -> Optional[Path]:
    """Draw the day's cover for an edition. Best effort: an edition without a
    cover is still an edition, so any failure here is recorded and swallowed."""
    edition = editions.get(store, edition_id)
    try:
        from . import cover

        theme = config["themes"][edition["theme"]]
        day = dt.date.fromisoformat(edition["edition_date"])
        context = edition["context"] or {}
        facts, weather = context.get("day") or {}, context.get("weather") or {}
        occasions = [
            o.get("name") for o in facts.get("occasions") or [] if o.get("kind") in SPECIAL_KINDS
        ]
        folder = default_dir() / "covers"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for old in folder.glob("*.png"):  # keep two weeks of covers
            if time.time() - old.stat().st_mtime > 14 * 86400:
                old.unlink(missing_ok=True)
        path = folder / f"{edition['theme']}-{edition['edition_date']}-r{edition['revision']}.png"
        names = " ".join(str(o.get("name") or "") for o in facts.get("occasions") or [])
        christmas = edition["theme"] == "special" and any(
            word in names for word in ("クリスマス", "圣诞")
        )
        motif = "tree" if christmas else "auto"  # auto: snow on a snowy day, else nothing
        cover.render_cover(
            path,
            theme=edition["theme"],
            program=theme["program"],
            day=day,
            weekday_zh=facts.get("weekday_zh") or brief.WEEKDAYS[day.weekday()],
            weather_zh=weather.get("description"),
            weather_code=weather.get("code"),
            subtitle=occasions[0] if edition["theme"] == "special" and occasions else None,
            seed=edition["edition_date"],
            motif=motif,
        )
    except Exception:
        _set_cover_fields(store, edition_id, None, "render_failed")
        return None
    _set_cover_fields(store, edition_id, path, "rendered")
    return path


def apply_cover(store: Store, config: dict, edition_id: int, writer) -> str:
    """Put the rendered cover on the edition's playlist (live mode, on this Mac)."""
    edition = editions.get(store, edition_id)
    managed = editions.registry(store).get(edition["theme"])
    path = edition.get("cover_path")
    if not managed or not path or not os.path.isfile(path):
        return "no_cover"
    name = editions.display_name(config["themes"][edition["theme"]]["program"], edition["title"])
    try:
        from . import artwork

        status = artwork.set_cover(writer, managed["playlist_id"], name, Path(path))
    except Exception:
        status = "failed"
    _set_cover_fields(store, edition_id, None, status)
    return status


# A cover that has not reached the playlist yet. "no_cover"/"render_failed" are
# drawn again first.
COVER_WAITING = {
    "rendered", "music_not_running", "music_unresponsive", "not_found", "ambiguous",
    "script_failed",
    "unverified", "failed", "no_cover", "render_failed",
}  # fmt: skip


def covers_waiting(store: Store, config: dict, now: Optional[dt.datetime] = None) -> list:
    """Editions on air in the shows' playlists whose cover is not on them yet —
    Music.app was closed when they were published (every edition 12-01 to 12-04),
    the renamed playlist had not reached the Mac, or the cloud had not shown the
    picture in time. Spaced out and capped by ``artwork.retry_due``."""
    if config["mode"] != "live":
        return []
    from . import artwork

    now = now or dt.datetime.now(dt.timezone.utc)
    on_air = [editions.on_air(store, key) for key in config["themes"]]
    on_air = [e for e in on_air if e]
    artwork.forget_tries(store, "edition:", {f"edition:{e['id']}" for e in on_air})
    waiting = []
    for edition in on_air:
        status = edition.get("cover_status") or "rendered"
        if status not in COVER_WAITING and not status.startswith("failed"):
            continue
        if artwork.retry_due(store, f"edition:{edition['id']}", now):
            waiting.append(edition["id"])
    return waiting


def retry_cover(store: Store, config: dict, edition_id: int, writer) -> str:
    """Try once more to put an on-air edition's cover on its playlist."""
    from . import artwork

    edition = editions.get(store, edition_id)
    path = edition.get("cover_path")
    if not path or not os.path.isfile(path):
        render_cover(store, config, edition_id)
        edition = editions.get(store, edition_id)
        path = edition.get("cover_path")
    managed = editions.registry(store).get(edition["theme"])
    status = None
    if edition.get("cover_status") == "unverified" and managed and path and os.path.isfile(path):
        try:  # the cloud may simply have been slow last time
            if artwork.verify(writer, managed["playlist_id"], Path(path), attempts=1):
                status = "verified"
                _set_cover_fields(store, edition_id, None, status)
        except Exception:
            status = None
    if status is None:
        status = apply_cover(store, config, edition_id, writer)
    artwork.note_try(store, f"edition:{edition_id}", status)
    return status


def produce(
    store: Store,
    config: dict,
    theme_key: str,
    day: dt.date,
    *,
    origin: str = "dj",
    runner: Optional[Callable] = None,
    client=None,
    pause: Callable = time.sleep,
) -> dict:
    """Get an accepted edition from the DJ (two attempts) and store it. Storing is
    local; writing to Apple Music is ``deliver``'s job."""
    theme = config["themes"][theme_key]
    context = {"day": brief.day_facts(day, config.get("anniversaries") or ()),
               "weather": brief.weather_for(store, config, day)}  # fmt: skip
    recent_ids = brief.recent_ids(store, theme_key, day)
    elsewhere = brief.elsewhere_ids(store, config, theme_key, day)
    shortest, longest = brief.track_plan(store, theme_key, theme)["allowed"]
    aired = _aired(store, config)
    now_entries = focus.active(store, day)
    size, offered = _briefing_size(store, config, theme_key, day)
    if size.get("pool_left_out") or size.get("brief_error"):
        health.notify(
            health.TITLE,
            f"{theme['program']}的简报"
            + (
                f"生成出错（{size['brief_error']}）。"
                if size.get("brief_error")
                else f"超出长度预算，少给了 DJ {size['pool_left_out']} 首候选。"
            ),
        )
    titles = [e["title"] for e in editions.recent(store, theme_key, limit=14)]
    feedback, code = "", "NOT_RUN"
    for attempt in (1, 2):
        started = utcnow()
        dj_server.take_offered(store, theme_key, day)  # only this run's briefing counts
        result = (runner or run_headless)(config, theme_key, day, user_prompt(theme, day, feedback))
        if not result["ok"]:
            code = result["code"]
            _log_run(
                store,
                theme_key,
                day,
                started,
                f"failed:{code}",
                {**(result.get("info") or {}), **size},
            )
            if code in FATAL or attempt == 2:
                break
            pause(RETRY_PAUSE)
            continue
        draft = result["draft"]
        problems = draft_problems(draft, titles, brief.brief_id(theme_key, day))
        check = None
        if not problems:
            ids = [str(t["id"]) for t in draft["tracks"]]
            try:
                check = rules.check_draft(
                    store, client or WebClient(budget=6), ids, min_tracks=shortest,
                    max_tracks=longest, recent_ids=recent_ids,
                    elsewhere_ids=elsewhere, exposure=aired,
                    repeat_limit=config.get("repeat_limit"),
                    focus_entries=now_entries, focus_limit=config.get("focus_limit"),
                    new_share=config.get("new_share"),
                    new_picks=(brief.new_picks_for(store, theme_key, day) or {}).get("picks", ()),
                )  # fmt: skip
            except WebError as exc:
                code = f"CHECK_{exc.code}"
                _log_run(store, theme_key, day, started, f"failed:{code}", result["info"])
                break  # cannot verify the songs, so the draft cannot be accepted
            problems = [
                f"{e['code']}：{e['detail']} {' '.join(e['ids'])}".strip() for e in check["errors"]
            ]
        resting = next(
            (w["ids"] for w in (check or {}).get("warnings", []) if w["code"] == "RECENTLY_AIRED"),
            [],
        )
        if problems:
            code = "BRIEF_NOT_READ" if problems == [BLIND] else "REJECTED"
            feedback = "；".join(problems)
            _log_run(
                store, theme_key, day, started, "rejected",
                {"problems": problems, **result["info"], **size},
            )  # fmt: skip
            continue
        sent = dj_server.take_offered(store, theme_key, day)
        if sent is not None:
            offered_log = {"offered": offer_log(sent, ids)}
        elif offered is not None:
            offered_log = {"offered": offer_log(offered, ids, "rebuilt")}
        else:
            offered_log = {}
        lot = brief.new_picks_for(store, theme_key, day)
        if lot:  # the lottery and what became of it, for a fair comparison later
            offered_log["new_picks"] = {
                **lot, "used": [x for x in lot["picks"] if x in ids],
                "positions": {x: ids.index(x) + 1 for x in lot["picks"] if x in ids},
            }
        edition_id = editions.record(
            store, theme=theme_key, day=day.isoformat(), origin=origin,
            status="trial" if config["mode"] == "trial" else "ready",
            title=draft["title"].strip(), description=draft["description"].strip(),
            track_ids=ids, reasons={str(t["id"]): t.get("reason", "") for t in draft["tracks"]},
            context=context,
            run_info={**result["info"], **size, "attempt": attempt,
                      "warnings": [w["code"] for w in check["warnings"]],
                      "recently_aired": len(resting),
                      "minutes": check["total_minutes"], **offered_log},
        )  # fmt: skip
        _log_run(
            store, theme_key, day, started, "accepted",
            {"edition_id": edition_id, **result["info"], **size},
        )  # fmt: skip
        if len(resting) > max(HEAVY_REPEATS, HEAVY_SHARE * len(ids)):
            health.notify(
                health.TITLE,
                f"{theme['program']}这一期有 {len(resting)} 首（共 {len(ids)} 首）是电台刚放过的歌。",
            )
        render_cover(store, config, edition_id)
        return {"status": "accepted", "edition_id": edition_id, "attempt": attempt}
    return {"status": "failed", "code": code}


def stand_in(store: Store, config: dict, theme_key: str, day: dt.date, reason: str) -> dict:
    theme = config["themes"][theme_key]
    # skipped (or passed over) the last time they were on air
    resting = report.resting(store, shows=config["themes"])
    draft = editions.stand_in(
        store,
        theme,
        day,
        exclude=[*brief.recent_ids(store, theme_key, day), *resting],
        exposure=_aired(store, config),
        new_share=config.get("new_share"),
    )
    if len(draft["tracks"]) < 1:
        return {"status": "failed", "code": "EMPTY_POOL"}
    edition_id = editions.record(
        store, theme=theme_key, day=day.isoformat(), origin="fallback",
        status="trial" if config["mode"] == "trial" else "ready",
        title=draft["title"], description=draft["description"],
        track_ids=[t["id"] for t in draft["tracks"]],
        reasons={t["id"]: t["reason"] for t in draft["tracks"]},
        context={"day": brief.day_facts(day, config.get("anniversaries") or ())},
        run_info={"stand_in_because": reason},
    )  # fmt: skip
    _log_run(
        store, theme_key, day, utcnow(), "stand_in", {"edition_id": edition_id, "reason": reason}
    )
    render_cover(store, config, edition_id)
    return {"status": "stand_in", "edition_id": edition_id, "reason": reason}


def deliver(store: Store, config: dict, edition_id: int, writer=None) -> dict:
    """Write a stored edition to Apple Music — in live mode only."""
    if config["mode"] != "live":
        return {"status": "trial", "edition_id": edition_id}
    writer = writer or AccountWriter(budget=40, pause=0.2)
    try:
        outcome = editions.publish(store, writer, config, edition_id)
    except (WebError, editions.EditionError) as exc:
        return {"status": "publish_failed", "code": exc.code, "edition_id": edition_id}
    try:
        outcome["cover"] = apply_cover(store, config, edition_id, writer)
    except WebError as exc:  # the edition is published; only its picture is missing
        outcome["cover"] = f"failed:{exc.code}"
    return {"status": "published", **outcome}


def special_occasions(day: dt.date, config: dict) -> list:
    facts = brief.day_facts(day, config.get("anniversaries") or ())
    return [o for o in facts.get("occasions") or [] if o.get("kind") in SPECIAL_KINDS]


def due(store: Store, config: dict, now: dt.datetime) -> list:
    """Editions that should exist by now and do not: ``[(theme key, date)]``.

    A show is due from its refresh time until ``window_hours`` later (so a Mac
    that was asleep still gets its edition on waking, but a morning show is not
    produced in the evening). The window may run past midnight; the edition keeps
    the date of its refresh time."""
    pending = []
    for key, theme in config["themes"].items():
        hour, minute = (int(x) for x in theme["refresh"].split(":"))
        for day in (now.date(), now.date() - dt.timedelta(days=1)):
            start = dt.datetime.combine(day, dt.time(hour, minute))
            if not start <= now < start + dt.timedelta(hours=theme["window_hours"]):
                continue
            if editions.latest(store, key, day.isoformat()):
                continue
            if theme["occasions_only"]:
                occasions = special_occasions(day, config)
                last = editions.latest(store, key) or {}
                seen = {
                    o.get("key")
                    for o in ((last.get("context") or {}).get("day") or {}).get("occasions") or []
                }
                if not occasions or {o.get("key") for o in occasions} <= seen:
                    continue  # nothing special today, or the same occasion is still running
            pending.append((key, day))
    return pending


def run_due(store: Store, config: dict, now: Optional[dt.datetime] = None, **options) -> list:
    """Produce and deliver every due edition; then retry deliveries that failed."""
    now = now or dt.datetime.now()
    results = []
    pending = due(store, config, now)
    if pending:  # a sudden favourite in the listening data counts as "right now"
        try:
            focus.infer_from_listening(store, now.date())
        except Exception:
            pass
    for key, day in pending:
        program = config["themes"][key]["program"]
        outcome = produce(store, config, key, day, **options)
        if outcome["status"] != "accepted":
            reason = outcome.get("code", "UNKNOWN")
            outcome = stand_in(store, config, key, day, reason)
            if outcome["status"] == "stand_in":
                health.notify(health.TITLE, f"{program}今天由规则代班（DJ 没能交稿：{reason}）。")
            else:
                health.notify(health.TITLE, f"{program}今天没有更新（{reason}）。")
                results.append({"theme": key, "date": day.isoformat(), **outcome})
                continue
        delivered = deliver(store, config, outcome["edition_id"])
        if delivered["status"] == "publish_failed":
            health.notify(
                health.TITLE, f"{program}这一期没能写入 Apple Music（{delivered['code']}）。"
            )
        results.append(
            {"theme": key, "date": day.isoformat(), "edition": outcome["status"], **delivered}
        )
    if config["mode"] == "live":  # editions that were accepted but never reached the account
        with store.read() as db:
            waiting = [r[0] for r in db.execute(
                "SELECT id FROM editions WHERE status='ready' AND created_at > ? ORDER BY id",
                (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 12 * 3600)),),
            )]  # fmt: skip
        done = {r.get("edition_id") for r in results}
        for edition_id in waiting:
            if edition_id not in done:
                results.append({"retry": True, **deliver(store, config, edition_id)})
    try:  # once a week: look for events around what the listener is into
        from . import scout

        if scout.due(store, now):
            results.append({"scout": scout.run(store, config, now.date(), now=now)})
    except Exception:
        pass
    return results
