"""Natural-language date/time parsing (English) for reminders and tasks. No dependencies.

Works on NAIVE LOCAL datetimes (the user's wall clock): `now` in, a local `due` out. The caller converts to UTC
for storage, which lets the operating system apply the right daylight-saving rules for that date, and keeps
every function here deterministic and testable.

Understands, for example:
  in 10 minutes | in an hour | in half an hour | in 2 days | 30 minutes from now
  today at 5pm | tonight | this evening | tomorrow morning | tomorrow at 9:30 | day after tomorrow at noon
  at 5pm | at 17:30 | at noon | at midnight | at 7 (picks the next 7 o'clock)
  Friday | next Monday | on Friday at 3pm | next week
  December 3rd at 10am | 3 December | 2026-12-03 14:00
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5,
    "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
    "forty five": 45, "forty-five": 45, "sixty": 60,
}
_NUM = r"(?:\d+(?:\.\d+)?|half an?|(?:forty[ -]five|" + "|".join(k for k in _NUMBER_WORDS if " " not in k and "-" not in k) + r"))"
_UNIT = r"(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)"
_PARTS_OF_DAY = {"morning": 9, "afternoon": 15, "evening": 18, "night": 21}

_RE_REL = re.compile(rf"\b(?:in\s+(?:about\s+|around\s+)?(?P<n>{_NUM})\s*{_UNIT}|(?P<n2>{_NUM})\s*{_UNIT.replace('unit', 'unit2')}\s+from\s+now)\b", re.I)
_RE_DAYWORD = re.compile(r"\b(?P<w>day after tomorrow|tomorrow|today|tonight|this (?:morning|afternoon|evening)|next week)\b", re.I)
_RE_WEEKDAY = re.compile(rf"\b(?:(?P<mod>next|this|on)\s+)?(?P<d>{'|'.join(_WEEKDAYS)})\b", re.I)
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
_RE_MD = re.compile(rf"\b(?:on\s+)?(?:the\s+)?(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>{_MON})\b(?:\s*,?\s+(?P<y>\d{{4}}))?", re.I)
_RE_MDY = re.compile(rf"\b(?:on\s+)?(?P<mon>{_MON})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?:\s*,?\s+(?P<y>\d{{4}}))?", re.I)
_RE_ISO = re.compile(r"\b(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})\b")
_RE_T_AMPM = re.compile(r"(?:\b(?:at|@)\s*)?\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap])\.?m\b\.?", re.I)
_RE_T_24 = re.compile(r"(?:\b(?:at|@)\s*)?\b(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)\b(?!\s*[ap]\.?m)", re.I)
_RE_T_WORD = re.compile(r"(?:\bat\s+)?\b(?P<w>noon|midday|midnight)\b", re.I)
_RE_T_OCLOCK = re.compile(r"\b(?:at\s+)?(?P<h>\d{1,2})\s*o'?clock\b", re.I)
_RE_T_BARE = re.compile(r"\bat\s+(?P<h>\d{1,2})\b(?!\s*(?:st|nd|rd|th|:|%|\d))", re.I)
_RE_PART = re.compile(r"\b(?P<pre>in the\s+|at\s+)?(?P<p>morning|afternoon|evening|night)\b", re.I)
# words that glue a time phrase to the rest of the sentence; removed together with the phrase
_CONNECTORS = re.compile(r"\b(?:at|on|by|in the|in|for|around|about)\s*$", re.I)


@dataclass
class When:
    due: datetime | None  # naive local time; None => a day was given but no time of day (needs_time)
    spans: list[tuple[int, int]] = field(default_factory=list)  # parts of the text that were the time phrase
    relative: bool = False  # "in 10 minutes" (as opposed to a clock time)
    has_time: bool = True  # an explicit time of day was given
    rolled: bool = False  # only a time was given and it had passed today, so tomorrow was assumed
    phrase: str = ""

    @property
    def needs_time(self) -> bool:
        return self.due is None


def _num(token: str) -> float:
    t = token.lower().strip()
    if t.startswith("half"):
        return 0.5
    if t in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[t])
    return float(t)


def _delta(n: float, unit: str) -> timedelta:
    u = unit.lower()
    if u.startswith("sec"):
        return timedelta(seconds=n)
    if u.startswith("min"):
        return timedelta(minutes=n)
    if u.startswith(("hour", "hr")):
        return timedelta(hours=n)
    if u.startswith("day"):
        return timedelta(days=n)
    return timedelta(weeks=n)


def _at(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _find_time(text: str):
    """Returns (spans, kind, hour, minute|None) for the first explicit time of day, or None."""
    m = _RE_T_AMPM.search(text)
    if m and 1 <= int(m["h"]) <= 12:
        h = int(m["h"]) % 12 + (12 if m["ap"].lower() == "p" else 0)
        return [m.span()], "exact", h, int(m["m"] or 0)
    m = _RE_T_24.search(text)
    if m:
        return [m.span()], "exact", int(m["h"]), int(m["m"])
    m = _RE_T_WORD.search(text)
    if m:
        return [m.span()], "exact", 0 if m["w"].lower() == "midnight" else 12, 0
    m = _RE_T_OCLOCK.search(text) or _RE_T_BARE.search(text)
    if m and 1 <= int(m["h"]) <= 12:
        return [m.span()], "bare", int(m["h"]), 0
    return None


def parse_when(text: str, now: datetime) -> When | None:
    """Find a date/time phrase in `text`. None if there isn't one."""
    now = now.replace(microsecond=0)

    # ---- relative: "in 10 minutes", "2 hours from now"
    r = _RE_REL.search(text)
    if r:
        n = _num(r["n"] or r["n2"])
        unit = r["unit"] or r["unit2"]
        delta = _delta(n, unit)
        due = now + delta
        spans = [r.span()]
        has_time = True
        if delta >= timedelta(days=1):  # "in 2 days at 5pm": the clock time refines a day-level answer
            t = _find_time(text)
            if t:
                due = _at(due, t[2] if t[1] == "exact" else _bare_hour(t[2]), t[3] or 0)
                spans += t[0]
            else:
                has_time = False
        return When(due=due, spans=spans, relative=True, has_time=has_time, phrase=text[r.start():r.end()])

    spans: list[tuple[int, int]] = []
    date: datetime | None = None
    partday: int | None = None
    default_hour: int | None = None
    explicit_day_word: str | None = None

    # ---- a calendar date
    iso = _RE_ISO.search(text)
    md = _RE_MD.search(text) or _RE_MDY.search(text)
    if iso:
        try:
            date = datetime(int(iso["y"]), int(iso["mo"]), int(iso["d"]))
            spans.append(iso.span())
            default_hour = 9
        except ValueError:
            return None
    elif md:
        mon = _MONTHS[md["mon"].lower()]
        year = int(md["y"]) if md["y"] else now.year
        try:
            date = datetime(year, mon, int(md["d"]))
        except ValueError:
            return None
        if not md["y"] and date.date() < now.date():
            date = date.replace(year=year + 1)  # "March 5" said in November means next March
        spans.append(md.span())
        default_hour = 9

    # ---- a day word / weekday
    if date is None:
        dw = _RE_DAYWORD.search(text)
        wd = _RE_WEEKDAY.search(text)
        if dw:
            w = dw["w"].lower()
            explicit_day_word = w
            spans.append(dw.span())
            if w == "today":
                date = now
            elif w == "tonight":
                date, partday = now, 20
            elif w.startswith("this "):
                date, partday = now, _PARTS_OF_DAY[w.split()[1]]
            elif w == "tomorrow":
                date, default_hour = now + timedelta(days=1), 9
            elif w == "day after tomorrow":
                date, default_hour = now + timedelta(days=2), 9
            elif w == "next week":
                date, default_hour = now + timedelta(days=7), 9
        elif wd:
            spans.append(wd.span())
            target = _WEEKDAYS.index(wd["d"].lower())
            ahead = (target - now.weekday()) % 7
            date = now + timedelta(days=ahead)
            default_hour = 9
            explicit_day_word = "weekday:" + (wd["mod"] or "").lower() + ("" if ahead else ":today")

    # ---- a time of day
    t = _find_time(text)
    hour = minute = None
    if t:
        spans += t[0]
        hour, minute = (t[2], t[3] or 0) if t[1] == "exact" else (None, 0)
        bare = t[2] if t[1] == "bare" else None
    else:
        bare = None
    part = _RE_PART.search(text)
    if part and date is None and not part["pre"]:
        part = None  # a bare "morning" ("say good morning") is not a time; it needs "in the" or a day word
    if part and not t:
        spans.append(part.span())
        partday = _PARTS_OF_DAY[part["p"].lower()]
    elif part and t and t[1] == "bare":
        # "at 9 in the evening" resolves the am/pm of a bare hour
        spans.append(part.span())
        bare_pm = part["p"].lower() in ("afternoon", "evening", "night")
        hour = (bare % 12) + (12 if bare_pm else 0)
        bare = None
    elif part and t and t[1] == "exact" and part.span() not in spans and part["p"].lower() in ("morning", "afternoon", "evening", "night"):
        spans.append(part.span())  # "9am in the morning": harmless redundancy, drop it from the title

    if date is None and hour is None and bare is None and partday is None:
        return None  # nothing time-like

    rolled = False
    if date is None:
        # only a time of day: today if it is still ahead, otherwise tomorrow
        if partday is not None and hour is None and bare is None:
            hour = partday
        if bare is not None:
            hour = _next_bare_hour(bare, now)
        cand = _at(now, hour, minute or 0)
        if cand <= now:
            cand += timedelta(days=1)
            rolled = True
        return When(due=cand, spans=_merge(spans), has_time=True, rolled=rolled, phrase=_phrase(text, spans))

    # a date (or day word) was given
    if hour is None and bare is not None:
        hour = _bare_hour(bare)
    if hour is None and partday is not None:
        hour = partday
    if hour is None:
        hour = default_hour
    if hour is None:  # e.g. just "today": a day but no time
        return When(due=None, spans=_merge(spans), has_time=False, phrase=_phrase(text, spans))

    due = _at(date, hour, minute or 0)
    if explicit_day_word and explicit_day_word.startswith("weekday:") and due <= now:
        due += timedelta(days=7)  # "Friday at 3pm" said on Friday evening means next Friday
    return When(due=due, spans=_merge(spans), has_time=(t is not None or partday is not None), phrase=_phrase(text, spans))


def _bare_hour(h: int) -> int:
    """'at 5' with a day given: 1-6 almost always means the afternoon/evening, 7-11 the morning, 12 noon."""
    if h == 12:
        return 12
    return h + 12 if 1 <= h <= 6 else h


def _next_bare_hour(h: int, now: datetime) -> int:
    """'at 7' with no day: the next time the clock reads 7 (am or pm)."""
    if h == 12:
        return 12
    if 1 <= h <= 6:
        return h + 12  # people don't mean 5 in the morning
    am, pm = h, h + 12
    return am if _at(now, am) > now else pm


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in sorted(set(spans)):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _phrase(text: str, spans: list[tuple[int, int]]) -> str:
    sp = _merge(spans)
    return " ".join(text[s:e].strip() for s, e in sp)


def strip_when(text: str, when: When) -> str:
    """The text with the time phrase (and the little words that introduced it) removed, tidied up."""
    out, last = [], 0
    for s, e in sorted(when.spans):
        before = text[last:s]
        before = _CONNECTORS.sub("", before.rstrip()) if before.strip() else before
        out.append(before)
        last = e
    out.append(text[last:])
    cleaned = " ".join("".join(out).split())
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    return cleaned.strip(" ,.;:-")


def parse_duration(text: str) -> timedelta | None:
    """'10 minutes', 'an hour', 'half an hour', '2 days' -> a timedelta (used for snoozing)."""
    m = re.search(rf"(?P<n>{_NUM})\s*{_UNIT}", text, re.I)
    if not m:
        return None
    return _delta(_num(m["n"]), m["unit"])


def describe(due: datetime, now: datetime) -> str:
    """How to say a due time out loud / show it: 'today at 5:00 PM', 'tomorrow at 9:00 AM', 'Friday at 3:00 PM'."""
    clock = due.strftime("%I:%M %p").lstrip("0")
    days = (due.date() - now.date()).days
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if 1 < days < 7:
        return f"{due.strftime('%A')} at {clock}"
    year = "" if due.year == now.year else f" {due.year}"
    return f"{due.strftime('%B')} {due.day}{year} at {clock}"
