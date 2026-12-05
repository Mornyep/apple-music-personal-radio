"""Calendar: what is on the listener's own calendar in the next few days.

Read-only, and deliberately narrow: titles and start/end times of events in a
short window — no locations, notes, attendees or URLs. The DJ gets them as
background ("an exam tomorrow", "a trip on Saturday") and decides whether they
matter for the music.

Calendar.app is read through JavaScript for Automation because a launchd job has
no app bundle to hold an EventKit permission, while Automation permission works
for it (the same kind Music.app needs). It is slow — measured 2026-11-10 with 15
calendars and about 900 events: 70 s, and the same query has varied fourfold —
so the result is cached for the day. Reading whole property lists at once, or
filtering in the script instead of with ``whose``, was slower still (> 4 min).

Calendar.app's scripting interface lists a repeating event once, at its first
date, with its rule (an RFC 5545 RRULE). ``occurrences`` works out when such an
event falls in the window. It covers the plain rules — every n days / weeks /
months / years, weekly on given weekdays, "the 2nd Monday" — and returns None
for anything else, so an event with a rule it does not fully understand is left
out rather than guessed at. An occurrence that was moved or edited by hand is
not followed.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from typing import Optional

from .store import Store, set_meta

SCRIPT = """
function run(argv) {
  const app = Application('Calendar');
  const wasRunning = app.running();
  if (!wasRunning) { app.launch(); }
  const start = new Date(argv[0]), end = new Date(argv[1]);
  const out = [];
  app.calendars().forEach(cal => {
    try {
      const inWindow = {_and: [{startDate: {_lessThan: end}}, {endDate: {_greaterThan: start}}]};
      const repeating = {_and: [{recurrence: {_contains: 'FREQ='}}, {startDate: {_lessThan: end}}]};
      cal.events.whose({_or: [inWindow, repeating]})().forEach(e => {
        const item = {
          title: e.summary(), start: e.startDate(), end: e.endDate(), all_day: e.alldayEvent(),
          rule: String(e.recurrence() || '')
        };
        if (item.rule) { try { item.excluded = e.excludedDates(); } catch (err) {} }
        out.push(item);
      });
    } catch (err) {}
  });
  if (!wasRunning) { app.quit(); }
  return JSON.stringify(out);
}
"""
MAX_EVENTS = 12
RETRY_AFTER_FAILURE_HOURS = 6


def _run_script(script: str, *args: str) -> str:
    done = subprocess.run(
        ["osascript", "-l", "JavaScript", "-", *args],
        input=script, capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError("calendar script failed")
    return done.stdout


WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_KNOWN_PARTS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH", "BYMONTHDAY", "WKST"}
_MAX_STEPS = 20000


def _nth_weekday(year: int, month: int, nth: int, weekday: int) -> Optional[dt.date]:
    """The nth (1..5, or -1 for the last) given weekday of a month, if it exists."""
    if nth > 0:
        first = dt.date(year, month, 1)
        day = first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (nth - 1))
    else:
        nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
        last = nxt - dt.timedelta(days=1)
        day = last - dt.timedelta(days=(last.weekday() - weekday) % 7 + 7 * (-nth - 1))
    return day if day.month == month else None


def _parse_rule(rule: str) -> Optional[dict]:
    parts = {}
    for chunk in str(rule or "").strip().removeprefix("RRULE:").split(";"):
        key, sep, value = chunk.partition("=")
        if not sep or key in parts or key not in _KNOWN_PARTS or not value:
            return None
        parts[key] = value
    try:
        out = {
            "freq": parts["FREQ"],
            "interval": int(parts.get("INTERVAL", "1")),
            "count": int(parts["COUNT"]) if "COUNT" in parts else None,
            "until": None,
            "wkst": WEEKDAYS[parts.get("WKST", "MO")],
            "weekdays": None,
            "nth": None,
            "month": int(parts["BYMONTH"]) if "BYMONTH" in parts else None,
            "monthday": int(parts["BYMONTHDAY"]) if "BYMONTHDAY" in parts else None,
        }
        if "UNTIL" in parts:
            text = parts["UNTIL"]
            if re.fullmatch(r"\d{8}", text):
                last_day = dt.datetime.strptime(text, "%Y%m%d").date()
                out["until"] = dt.datetime.combine(last_day, dt.time.max).astimezone()
            elif re.fullmatch(r"\d{8}T\d{6}Z", text):
                stamp = dt.datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
                out["until"] = stamp.astimezone()
            else:
                return None
        if "BYDAY" in parts:
            days = parts["BYDAY"].split(",")
            if all(d in WEEKDAYS for d in days):
                out["weekdays"] = {WEEKDAYS[d] for d in days}
            else:
                match = re.fullmatch(r"(-1|[1-5])(MO|TU|WE|TH|FR|SA|SU)", parts["BYDAY"])
                if not match:
                    return None
                out["nth"] = (int(match.group(1)), WEEKDAYS[match.group(2)])
    except (KeyError, ValueError):
        return None
    if out["interval"] < 1 or (out["count"] is not None and out["count"] < 1):
        return None
    if out["month"] is not None and not 1 <= out["month"] <= 12:
        return None
    return out


def _dates(first: dt.date, r: dict):
    """Every date the rule produces from ``first`` on, in order, or None when the
    combination of parts is not one of the plain cases."""
    freq, step = r["freq"], r["interval"]
    plain = r["weekdays"] is None and r["nth"] is None
    if freq == "DAILY" and plain and r["month"] is None and r["monthday"] is None:
        return (first + dt.timedelta(days=i * step) for i in range(_MAX_STEPS))
    if freq == "WEEKLY" and r["nth"] is None and r["month"] is None and r["monthday"] is None:
        wanted = r["weekdays"] or {first.weekday()}
        week0 = first - dt.timedelta(days=(first.weekday() - r["wkst"]) % 7)

        def weekly():
            for i in range(_MAX_STEPS):
                day = first + dt.timedelta(days=i)
                if day.weekday() in wanted and ((day - week0).days // 7) % step == 0:
                    yield day

        return weekly()
    if freq == "MONTHLY" and r["weekdays"] is None and r["month"] is None:
        if r["nth"] is not None and r["monthday"] is not None:
            return None
        if r["monthday"] is not None and r["monthday"] != first.day:
            return None

        def monthly():
            for i in range(0, _MAX_STEPS, step):
                year, month = (
                    first.year + (first.month - 1 + i) // 12,
                    (first.month - 1 + i) % 12 + 1,
                )
                if r["nth"] is not None:
                    day = _nth_weekday(year, month, *r["nth"])
                else:
                    try:
                        day = dt.date(year, month, first.day)
                    except ValueError:  # no 31st (or 29th/30th) in this month
                        day = None
                if day is not None and day >= first:
                    yield day

        return monthly()
    if freq == "YEARLY" and r["weekdays"] is None and r["monthday"] is None:
        if r["month"] is not None and r["month"] != first.month and r["nth"] is None:
            return None
        if r["nth"] is not None and r["month"] is None:
            return None

        def yearly():
            for i in range(0, 400, step):
                year = first.year + i
                if r["nth"] is not None:
                    day = _nth_weekday(year, r["month"], *r["nth"])
                else:
                    try:
                        day = dt.date(year, first.month, first.day)
                    except ValueError:  # 29 February in a common year
                        day = None
                if day is not None and day >= first:
                    yield day

        return yearly()
    return None


def occurrences(first: dt.datetime, rule: str, start: dt.datetime, end: dt.datetime):
    """Local start times of a repeating event that begin before ``end`` and on or
    after ``start``, or None when the rule is not fully understood. ``first`` is
    the event's first start; all three are timezone-aware."""
    parsed = _parse_rule(rule)
    if parsed is None:
        return None
    first = first.astimezone()
    days = _dates(first.date(), parsed)
    if days is None:
        return None
    found, produced = [], 0
    for day in days:
        moment = dt.datetime.combine(day, first.time()).astimezone()
        if parsed["until"] is not None and moment > parsed["until"]:
            break
        if moment >= end:
            break
        produced += 1
        if moment >= start:
            found.append(moment)
        if parsed["count"] is not None and produced >= parsed["count"]:
            break
    return found


def _moment(value) -> dt.datetime:
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone()


def read_events(start: dt.datetime, end: dt.datetime) -> list:
    """Events overlapping [start, end), earliest first, as plain small dicts. A
    repeating event appears once for each time it falls in the window."""
    raw = json.loads(_run_script(SCRIPT, start.isoformat(), end.isoformat()))
    start, end = start.astimezone(), end.astimezone()
    events, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:60]
        try:
            begins, finishes = _moment(item["start"]), _moment(item["end"])
        except (KeyError, ValueError):
            continue
        if not title:
            continue
        all_day = bool(item.get("all_day"))
        if all_day:  # an all-day event ends at the following midnight, exclusive
            finishes -= dt.timedelta(seconds=1)
        length = max(finishes - begins, dt.timedelta(0))
        starts = [begins]
        if item.get("rule"):
            starts = occurrences(begins, item["rule"], start - length, end)
            if starts is None:
                continue
            skipped = set()
            for value in item.get("excluded") or []:
                try:
                    skipped.add(_moment(value).date() if all_day else _moment(value))
                except ValueError:
                    pass
            starts = [s for s in starts if (s.date() if all_day else s) not in skipped]
        for begins in starts:
            finishes = begins + length
            if not (begins < end and finishes >= start):
                continue
            event = {
                "title": title,
                "date": begins.date().isoformat(),
                "time": None if all_day else begins.strftime("%H:%M"),
                "until": finishes.date().isoformat() if finishes.date() != begins.date() else None,
                "all_day": all_day,
            }
            key = (event["title"], event["date"], event["time"], event["until"])
            if key not in seen:  # the same event often sits in two calendars
                seen.add(key)
                events.append(event)
    events.sort(key=lambda e: (e["date"], e["time"] or ""))
    return events[:MAX_EVENTS]


def upcoming(store: Store, config: dict, day: dt.date, now: Optional[dt.datetime] = None) -> list:
    """Today's and the next days' events, read at most once a day. Returns [] when
    the source is off or unreadable — a briefing never fails for lack of a calendar."""
    settings = config.get("calendar") or {}
    if not settings.get("enabled"):
        return []
    key = f"calendar:{day.isoformat()}"
    cached = store.get_meta(key)
    if cached:
        entry = json.loads(cached)
        if entry.get("ok") or (now or dt.datetime.now()).isoformat() < entry.get("retry_after", ""):
            return entry.get("events", [])
    start = dt.datetime.combine(day, dt.time(0, 0))
    try:
        events = read_events(start, start + dt.timedelta(days=int(settings.get("days", 3))))
        entry = {"ok": True, "events": events}
    except Exception:
        retry = (now or dt.datetime.now()) + dt.timedelta(hours=RETRY_AFTER_FAILURE_HOURS)
        entry = {"ok": False, "events": [], "retry_after": retry.isoformat()}
    with store.tx() as db:
        set_meta(db, key, json.dumps(entry, ensure_ascii=False))
        db.execute(
            "DELETE FROM meta WHERE key LIKE 'calendar:%' AND key < ?",
            (f"calendar:{day - dt.timedelta(days=7)}",),
        )
    return entry["events"]
