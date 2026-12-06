"""The DJ's briefing: everything known about today and about the listener, in one
read. Giving it in a single call keeps a run short, cheap and steady.

Read-only. The only outside request is the weather forecast, cached per day.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
from typing import Optional

from . import editions, feedback, focus, pool, report
from .store import Store, set_meta

logger = logging.getLogger(__name__)
WEEKDAYS = "周一 周二 周三 周四 周五 周六 周日".split()
RULES = [
    "曲数以 target_tracks 为准，必须在 track_range 之内。",
    "每首歌只能出现一次，必须能在这个地区播放。",
    "听众拉黑的歌和歌手不能出现。",
]
ADVICE = [
    "now.focus 有内容时：先用 radio_library 搜听众的资料库，再用 radio_search 找库外的。",
    "pool 是参考，不是限制：可以用 radio_search / radio_tracks 自己找歌。",
    "pool 里库外的歌（discovery）在 source 里写了来历：常听歌手的新作、和他相近的歌手、"
    "常听歌手还没收的歌，或别的听众常和他喜欢的某首歌一起听的歌。可以用，但库外的歌不要只从这里拿。",
    "每期至少有一首库外的歌是你自己想到的：凭你对这位听众常听的歌手、作品和风格的了解，"
    "想到他多半会喜欢的歌或歌手，用 radio_search 确认曲库里有再用。想不到合适的就不硬加。",
    "他从没播放过的歌算新歌（pool 里带 new 的，库外的歌多半也是），每期最多 edition.new_limit 首"
    "——按交稿曲数的五分之一算，你自己想到的、和 now.focus 有关的新歌都算在内，超过会被退回。"
    "新歌放在中段，不放前三首；它们会被加进他的资料库，要选得值得。",
    "edition.new_picks 是电台从带 new 的候选里抽签定下的新歌（为了以后能公平比较哪种新歌他更爱听），"
    "请都用上、放在中段；新歌名额剩下的那一首留给你自己想到的歌。抽到的歌如果不能播放，"
    "或和这一期的气氛实在不搭，可以不用，但不要拿别的新歌替它。",
    "尽量不要和 recent_editions、today_elsewhere 里的歌重复。",
    "电台自己刚放过的歌不要再放，不管听众听没听到：还挂在某一档歌单上的、近三天放过的、"
    "14 天里放了三次以上的（听众自己另外在听的除外）、"
    "一个月里三次在顺着听时被略过的（点过星的除外），都在歇着。"
    "pool 里已经没有这些歌；用 radio_library、radio_search、"
    "radio_tracks 找来的歌如果带 resting，就是在歇着的，换一首。aired_days_ago / aired_14d "
    "只是电台自己的播出记录，供参考；played_days_ago 只说明听众多久没听，不说明电台多久没放。",
    "recent_editions 里已上线的那几期，每首歌带着 result（starred 点了星、played 听了、"
    "skipped 被跳过、not_played 没播到）；listening_lately 汇总了最近各档的情况。"
    "被跳过、被移除的那一类少选，点星和留下的方向可以多走；没播到不说明什么。",
    "常被跳过的歌（skip_prone）少用；很久没听的老歌（rediscover）可以带一两首回来。",
    "曲序要像一档节目：有开场、有起伏、有收尾，不要把同一位歌手连着放。",
]


def day_facts(day: dt.date, anniversaries=()) -> dict:
    """Calendar facts for the day. Falls back to the bare date if the almanac
    module is unavailable, so a briefing never fails for lack of trivia."""
    try:
        from . import almanac

        return almanac.day_facts(day, anniversaries)
    except Exception:
        return {
            "date": day.isoformat(),
            "weekday": day.weekday(),
            "weekday_zh": WEEKDAYS[day.weekday()],
            "is_weekend": day.weekday() >= 5,
            "occasions": [],
            "upcoming": [],
        }


def weather_for(store: Store, config: dict, day: dt.date) -> Optional[dict]:
    """Today's forecast, fetched at most once per day. None when disabled or unavailable."""
    spot = config.get("weather") or {}
    if not spot.get("enabled") or spot.get("latitude") is None or spot.get("longitude") is None:
        return None
    key = f"weather:{day.isoformat()}"
    cached = store.get_meta(key)
    if cached:
        return json.loads(cached)
    try:
        from . import weather

        report = weather.forecast(float(spot["latitude"]), float(spot["longitude"]), day)
    except Exception:
        return None
    report["place"] = spot.get("name") or ""
    with store.tx() as db:
        set_meta(db, key, json.dumps(report, ensure_ascii=False))
        db.execute(
            "DELETE FROM meta WHERE key LIKE 'weather:%' AND key < ?",
            (f"weather:{day - dt.timedelta(days=14)}",),
        )
    return report


def calendar_for(store: Store, config: dict, day: dt.date) -> list:
    try:
        from . import calendar_source

        return calendar_source.upcoming(store, config, day)
    except Exception:
        return []


def _named_tracks(store: Store, ids: list) -> list:
    if not ids:
        return []
    with store.read() as db:
        known = {
            r["catalog_id"]: r
            for r in db.execute(
                f"SELECT catalog_id, name, artist FROM catalog_tracks WHERE catalog_id IN "
                f"({','.join('?' for _ in ids)})",
                [str(x) for x in ids],
            )
        }
    return [
        {
            "id": str(x),
            "name": known[str(x)]["name"] if str(x) in known else None,
            "artist": known[str(x)]["artist"] if str(x) in known else None,
        }
        for x in ids
    ]


def _edition_entry(store: Store, edition: dict) -> dict:
    """An earlier edition for the DJ to look back on — with how it went, if it was
    on air."""
    entry = {
        "date": edition["edition_date"],
        "title": edition["title"],
        "description": edition["description"],
        "tracks": _named_tracks(store, edition["track_ids"]),
    }
    found = report.results(store, edition)
    if found:
        for track in entry["tracks"]:
            track["result"] = found["tracks"][track["id"]]["result"]
        entry["report"] = found["summary"]
    return entry


def recent_ids(store: Store, theme_key: str, day: dt.date, days: int = 3) -> list:
    """What this show played in its last few editions (for the repeat warning)."""
    seen: list = []
    for edition in editions.recent(store, theme_key, limit=days, before=day.isoformat()):
        seen += edition["track_ids"]
    return list(dict.fromkeys(seen))


def elsewhere_ids(store: Store, config: dict, theme_key: str, day: dt.date) -> list:
    """Songs the other shows already used in today's editions."""
    used: list = []
    for other in config["themes"]:
        if other == theme_key:
            continue
        today = editions.latest(store, other, day.isoformat(), statuses=("trial", "published"))
        if today:
            used += today["track_ids"]
    return list(dict.fromkeys(used))


SHORTEST = 8  # an edition is not cut below this, nor below half its configured length


def _picks_key(theme_key: str, day: dt.date) -> str:
    return f"newpicks:{day.isoformat()}:{brief_id(theme_key, day)}"


def keep_new_picks(store: Store, theme_key: str, day: dt.date, picks: dict) -> None:
    """Note the lottery's result for this edition (the same every time the brief is
    built: the draw is seeded). Never at the cost of the briefing."""
    try:
        with store.tx() as db:
            set_meta(db, _picks_key(theme_key, day), json.dumps(picks))
            db.execute(
                "DELETE FROM meta WHERE key LIKE 'newpicks:%' AND key < ?",
                (f"newpicks:{day - dt.timedelta(days=14)}",),
            )
    except Exception:
        pass


def new_picks_for(store: Store, theme_key: str, day: dt.date) -> Optional[dict]:
    try:
        raw = store.get_meta(_picks_key(theme_key, day))
        return json.loads(raw) if raw else None
    except Exception:
        return None


def taste_shadow(store: Store, config: dict, theme_key: str, day: dt.date, tracks: list) -> None:
    """Let the taste methods named in ``[taste] shadow`` score the pool on the side
    (``taste.shadow``). Off by default; never changes the pool, never at the cost of
    the briefing."""
    methods = (config.get("taste") or {}).get("shadow") or ()
    if not methods:
        return
    try:
        from .taste import shadow

        shadow.record(store, methods, day, brief_id(theme_key, day), tracks)
    except Exception as exc:
        logger.warning("taste shadow skipped (%s)", type(exc).__name__)


def brief_id(theme_key: str, day: dt.date) -> str:
    """A short mark that only somebody who read this edition's briefing can know.
    The DJ hands it back with its draft (``dj.OUTPUT_SCHEMA``); a draft without it
    was made blind and is refused. It is the LAST thing in a briefing (``build``), so
    that a briefing cut short — the client has also been seen to pass on only the
    beginning of a result that is too long — does not carry it. From 2026-11-12 to
    2026-11-19 the briefing had
    grown past what the DJ's client passes on, the DJ got an error instead, and
    nothing noticed: it kept handing in well-formed editions made from library
    searches alone — the same forty songs, in five shows, for a week."""
    return hashlib.sha256(f"brief/{theme_key}/{day.isoformat()}".encode()).hexdigest()[:8]


def track_plan(store: Store, theme_key: str, theme: dict) -> dict:
    """How long this edition should be.

    ``target`` and ``range`` are what the DJ is asked for and ``allowed`` what a
    draft is checked against; ``listening`` is ``report.reach`` — how many songs
    the listener usually hears — or None. Without it, and while it rests on other
    shows, everything is as configured. Once this show has a record of its own the
    target follows it: what is usually heard plus about a third (at least three
    songs) for the days the listener stays longer, never above the configured
    maximum and never below ``SHORTEST`` or half the configured length."""
    target, low, high = theme["tracks"], theme["min_tracks"], theme["max_tracks"]
    found = report.reach(store, theme_key, target)
    plan = {"target": target, "range": [low, high], "allowed": [low, high], "listening": found}
    if found and found["of"] == "this_show":
        heard = found["typical_heard"]
        floor = min(low, max(SHORTEST, math.ceil(target / 2)))
        aim = max(floor, min(high, heard + max(3, round(heard * 0.3))))
        spread = high - target
        shortest = max(floor, aim - spread)
        plan.update(
            target=aim,
            range=[shortest, min(high, aim + spread)],
            # a draft may be as short as the plan asks for, and no shorter: the
            # configured minimum only gives way as far as the listening record says
            allowed=[min(low, shortest), high],
        )
    return plan


def _listening(plan: dict) -> dict:
    """``report.reach`` in words for the DJ."""
    found = plan["listening"]
    own = found["of"] == "this_show"
    return {
        "typical_heard": found["typical_heard"],
        "basis": (
            f"这一档最近 {found['editions']} 期顺着听到第几首的中位数"
            if own
            else f"各档最近 {found['editions']} 期里被听到的比例，按这一档的曲数折算"
            "（这一档自己的记录还不够）"
        ),
        "meaning": "一期歌单一般从第一首顺着播，听众通常听到这么多首左右就停，"
        "排在这之后的歌多半播不到。"
        + ("target_tracks 已经按它调整过。" if own else "target_tracks 仍是原定的。"),
    }


def _now(store: Store, config: dict, day: dt.date, limit: Optional[int] = None) -> dict:
    """What the listener is into right now. ``limit`` is ``focus_limit`` for a daily
    edition, where the songs about all entries together are counted
    (``rules.check_draft``); a playlist made on the spot has none."""
    meaning = "听众此刻在做、在追的事。它比一般口味优先，每期带三四首和它有关的歌。"
    if limit is not None:
        amount = "三四首" if limit >= 4 else f"至多 {limit} 首"
        meaning = (
            f"听众此刻在做、在追的事。它比一般口味优先，每期一共带{amount}和它有关的歌——"
            f"focus 有几条都加在一起算，不是每条各带这么多；超过 {limit} 首的稿子会被退回。"
        )
    return {
        "meaning": meaning,
        "focus": [
            {k: f[k] for k in ("name", "keywords", "note", "until", "origin")}
            for f in focus.active(store, day)
        ],
        "calendar": calendar_for(store, config, day),
        "calendar_meaning": "听众日历上今天起几天的日程，只是背景。和听歌有关的"
        "（考试、出行、演出、纪念日）可以据此调整气氛或点一句；无关的忽略，不要念日程。",
    }


def _listener(store: Store, taste: dict) -> dict:
    lists = taste.get("by_circle") or taste  # with a series' characters counted as one
    return {
        "library": taste["library"],
        "top_artists": lists["top_artists"][:10],
        "genres": taste["genres"][:6],
        "languages": taste["languages"],
        "recent_months": lists["months"][:3],
        "rising_artists": lists["rising_artists"],
        "fading_artists": lists["fading_artists"],
        **(
            {
                "circles": {
                    "meaning": "总是一起署名的歌手，多半是同一部作品的角色或同一个企划的成员，"
                    "上面几项里各算作一个（名字是其中听得最多的一位加「等 n 位」）。"
                    "albums 是这一组里听得最多的专辑，通常看得出是哪部作品。",
                    "list": [{**c, "members": c["members"][:8]} for c in taste["circles"][:8]],
                }
            }
            if taste.get("circles")
            else {}
        ),
        "skip_prone": taste["skip_prone"][:8],
        "loved": [f"{p['name']} / {p['artist']}" for p in taste["feedback"]["loved"]],
        "blocked": [
            p["artist"] if p["scope"] == "artist" else f"{p['name']} / {p['artist']}"
            for p in feedback.listing(store)
            if p["verdict"] == "block"
        ],
    }


def build(store: Store, config: dict, theme_key: str, day: dt.date, pool_size: int = 80) -> dict:
    theme = config["themes"][theme_key]
    facts = day_facts(day, config.get("anniversaries") or ())
    earlier = editions.recent(store, theme_key, limit=5, before=day.isoformat())
    elsewhere = elsewhere_ids(store, config, theme_key, day)
    # also left out of the pool: songs skipped (or passed over) the last time they were on air
    avoid = (
        set(recent_ids(store, theme_key, day))
        | set(elsewhere)
        | report.resting(store, shows=config["themes"])
    )
    taste = pool.taste(store)
    candidates = pool.candidate_pool(
        store,
        size=pool_size,
        seed=f"{day.isoformat()}/{theme_key}",
        exclude=avoid,
        # what any show aired lately is left out
        exposure=report.exposure(store, shows=config["themes"]),
    )
    plan = track_plan(store, theme_key, theme)
    share = config.get("new_share")
    picks = None
    if share is not None:  # which candidates the listener never played (pool.unheard)
        new = set(pool.unheard(store, candidates["tracks"]))
        for track in candidates["tracks"]:
            if track["id"] in new:
                track["new"] = True
        # all new-song slots but one are filled by lot; the last is the DJ's own idea
        picks = pool.new_picks(
            candidates["tracks"],
            pool.new_limit(plan["target"], share) - 1,
            seed=f"{day.isoformat()}/{theme_key}",
        )
        if picks:
            keep_new_picks(store, theme_key, day, picks)
    taste_shadow(store, config, theme_key, day, candidates["tracks"])
    return {
        "edition": {
            "theme": theme_key,
            "program": theme["program"],
            "date": day.isoformat(),
            "refresh_time": theme["refresh"],
            "scene": theme["scene"],
            "target_tracks": plan["target"],
            "track_range": plan["range"],
            **({"new_limit": pool.new_limit(plan["target"], share)} if share is not None else {}),
            **({"new_picks": _named_tracks(store, picks["picks"])} if picks else {}),
            **({"listening": _listening(plan)} if plan["listening"] else {}),
            "playlist_name_will_be": editions.display_name(theme["program"], "<你写的标题>"),
        },
        "day": {**facts, "weather": weather_for(store, config, day)},
        "now": _now(store, config, day, config.get("focus_limit")),
        "voice": theme["voice"],
        "rules": RULES,
        "advice": ADVICE
        + ([REACH_ADVICE] if plan["listening"] else [])
        + ([MEASURED_ADVICE] if "fact_meaning" in candidates else []),
        "listener": _listener(store, taste),
        "recent_editions": [_edition_entry(store, e) for e in earlier],
        "listening_lately": report.lately(
            store, {key: spec["program"] for key, spec in config["themes"].items()}
        ),
        "today_elsewhere": _named_tracks(store, list(dict.fromkeys(elsewhere))),
        "pool": candidates,
        "brief_id": brief_id(theme_key, day),  # last on purpose: see ``brief_id``
    }


# Added to a briefing only when it says how far the listener usually gets. The opening
# is mostly familiar favourites, new songs in the middle: the user's decision of
# 2026-12-04 (it used to say to put new songs and focus songs first).
REACH_ADVICE = (
    "edition.listening 说了听众通常听到第几首。前 typical_heard 首以他熟悉、常听的歌为主，"
    "和 now.focus 有关的歌在这里最多一两首，新歌放在中段、不放前三首；"
    "排在后面的，是听得久的时候才会播到的。"
)
# Added to a briefing only when its pool carries measurements (pool.fact_meaning).
MEASURED_ADVICE = (
    "有的歌带 bpm（速度）和 energy（calm 安静稀疏、mid 居中、lively 响），是从试听片段测出来的，"
    "排曲序时可以参考；没有这两项只是没测到，不代表不合适。"
)
SCENE_TRACKS = (5, 50)
# Kept in step with the wording rules in dj.SYSTEM_PROMPT: here the writer is the
# model in the listener's chat, so the rules travel with the briefing.
SCENE_WRITING = [
    "全部用简体中文写。歌名、歌手名保持原文，除此之外不夹日文假名或英文单词。",
    "title：歌单的名字，14 个字以内，不含「｜」。像随手给歌单起的名字，不是口号。",
    "description：一到两句，60 字以内。具体、平常，"
    "带一点此刻的细节（天气、星期几，或点到某一首歌）。",
    "不用这些词和腔调：治愈、陪伴、旅程、邂逅、时光、心灵、沉浸、氛围感、温柔地、让我们、为你、愿你。"
    "不用感叹号，不用表情符号，不用排比和对仗，不讲道理。",
    "说到听众的习惯时只用这份简报里的事实；不替听众假设身份和日程。",
]


def scene(
    store: Store,
    config: dict,
    text: str,
    day: dt.date,
    minutes: int = 45,
    pool_size: int = 80,
    pace=None,
    energy: Optional[str] = None,
) -> dict:
    """Briefing for a playlist made on the spot: the listener describes a scene in
    a chat and the model there picks the songs. ``pace`` and ``energy`` keep the
    pool to songs measured to fit (see ``pool.candidate_pool``)."""
    target = max(8, min(40, round(minutes / 4)))
    taste = pool.taste(store)
    candidates = pool.candidate_pool(
        store, size=pool_size, seed=f"{day.isoformat()}/scene/{text}", pace=pace, energy=energy
    )
    with store.read() as db:
        earlier = [
            r["name"]
            for r in db.execute(
                "SELECT name FROM scene_playlists ORDER BY created_at DESC LIMIT 12"
            )
        ]
    return {
        "scene": {
            "text": text,
            "date": day.isoformat(),
            "minutes": minutes,
            "target_tracks": target,
            "track_range": [max(SCENE_TRACKS[0], target - 4), min(SCENE_TRACKS[1], target + 6)],
        },
        "day": {
            **day_facts(day, config.get("anniversaries") or ()),
            "weather": weather_for(store, config, day),
        },  # fmt: skip
        "now": _now(store, config, day),
        "rules": RULES[1:],
        "advice": [
            "先按场景定气氛和曲序，再从 pool 和听众的资料库里选；库外的新歌几首就够。",
            "不在资料库的歌会被加进听众的资料库，所以新歌要选得值得。",
            "常被跳过的歌（skip_prone）少用；同一位歌手不要连着放。",
            "定稿前用 radio_scene 的 check 核对，errors 必须为空。",
            *(
                [
                    "pool 里的歌都测过、符合这次要的步频或能量（见 pool.filter）。"
                    "从别处找来的歌没有这层保证，要用就少用几首。"
                ]
                if pace or energy
                else [MEASURED_ADVICE]
                if "fact_meaning" in candidates
                else []
            ),
        ],
        "cover": {
            "meaning": "歌单会自动得到一张封面：歌单名做大标题，配色和图形由你在建歌单时选。",
            "look": {
                "cool": "冷色，冬天、雨天、安静",
                "warm": "暖色，午后、咖啡、秋天",
                "night": "深夜",
                "fresh": "清晨、春天、散步",
                "vivid": "运动、开车、热闹",
                "calm": "中性，专注、学习",
                "festive": "圣诞",
            },
            "motif": {"snow": "雪（冬天）", "tree": "圣诞树", "none": "不加图形"},
            "default": "两项都可以写 auto，由歌单名和场景里的字眼决定。",
        },
        "writing": SCENE_WRITING,
        "listener": _listener(store, taste),
        "earlier_scene_playlists": earlier,
        "pool": candidates,
    }
