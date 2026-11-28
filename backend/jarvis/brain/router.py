"""Intent detection: natural wording -> which tool, with which arguments.

Deterministic on purpose. A 1.5B local model is unreliable at choosing tools, and a wrong guess here means a wrong
action or an unwanted internet request, so the router uses explicit patterns, asks a clarifying question when a needed
detail is missing, and returns None (plain conversation) when it isn't sure. Follow-ups ("and tomorrow?") are resolved
against the previous plan in the same conversation.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from jarvis.brain.commands import _clean
from jarvis.brain.facts import words
from jarvis.services.timeparse import parse_duration, parse_when, strip_when
from jarvis.tools.builtin import _EXT_WORDS


@dataclass
class Plan:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    explicit: bool = True  # the user plainly asked for this (matters for the internet: implicit needs consent)
    synthesize: bool = False  # web: have the local model write the answer from the results
    ask: str | None = None  # a clarifying question to ask instead of running
    missing: str | None = None  # which argument that question is about
    say: str | None = None  # a fixed honest reply (a request JARVIS can't do), instead of running anything


_WHEN = re.compile(r"\b(today|tonight|tomorrow|this week|next 7 days|overdue)\b", re.I)


def _when(text: str, default: str | None = None) -> str | None:
    m = _WHEN.search(text)
    if not m:
        return default
    return {"today": "today", "tonight": "today", "tomorrow": "tomorrow", "this week": "week", "next 7 days": "week", "overdue": "overdue"}[m[1].lower()]


# ---------------------------------------------------------------------------------- patterns
_TIME = re.compile(r"^(?:what(?:'s| is)? (?:the )?(?:current )?time(?: is it)?(?: now| right now)?|what time is it(?: now| right now)?|tell me the time|got the time)$", re.I)
_DATE = re.compile(r"^(?:what(?:'s| is)? (?:the )?(?:today's |current )?date(?: today)?|what day(?: of the week)? is (?:it|today)(?: today)?|what is today's date|today's date)$", re.I)

_SYS_ALL = re.compile(r"\b(?:system (?:info|information|specs|status)|(?:my|this) (?:computer|pc|laptop|machine)(?:'s)? (?:specs|specifications|info)|what are my specs|how(?:'s| is) my (?:computer|pc|laptop) (?:doing|running))\b", re.I)
_SYS_TOPICS = [
    ("memory", re.compile(r"\b(?:ram|free memory|memory (?:usage|left|available|is free)|how much memory)\b|\bmemory\b.*\b(?:computer|pc|laptop|machine)\b|\b(?:computer|pc|laptop|machine)\b.*\bmemory\b", re.I)),
    ("disk", re.compile(r"\b(?:disk|storage|hard drive|drive space|c: drive|space (?:left|free))\b", re.I)),
    ("cpu", re.compile(r"\b(?:cpu|processor)\b", re.I)),
    ("battery", re.compile(r"\bbattery\b", re.I)),
    ("uptime", re.compile(r"\buptime\b|how long has (?:my|this) (?:computer|pc|laptop)\b.*\b(?:on|running|up)\b", re.I)),
]
_SYS_Q = re.compile(r"^(?:how|what|which|check|show|tell|do i|is|are|give)\b", re.I)
# a question about THIS computer, not about computers in general ("what is a computer processor" is just conversation)
_SYS_SELF = re.compile(r"\b(?:my|this|do i|i have|am i|does this|on this|is my|are my|have i)\b", re.I)

_FILE_VERB = re.compile(r"^(?:find|search(?: for)?|look for|locate|where(?:'s| is| are)|show me|do i have)\s+(?P<rest>.+)$", re.I)
_FILE_NOUN = re.compile(r"\b(?:files?|documents?|docs?|folders?|pdfs?|docx|spreadsheets?|xlsx|csv|presentations?|powerpoint|slides|photos?|pictures?|images?|resume|cv|invoices?|receipts?|downloads?)\b", re.I)
_FILE_PLACE = re.compile(r"\b(?:on|in) my (?:computer|pc|laptop|documents|downloads|desktop)\b", re.I)
_FILE_FILL = {"my", "the", "a", "an", "called", "named", "about", "for", "on", "in", "computer", "pc", "laptop", "file", "files", "document", "documents", "doc", "docs",
              "folder", "folders", "any", "some", "with", "of", "that", "i", "have", "do", "is", "are", "where", "desktop", "downloads", "please", "photo", "photos",
              "picture", "pictures", "image", "images", "presentation", "presentations", "me", "show", "find", "search", "look", "locate", "to", "from", "this", "it"}

_TASK_PATTERNS = [
    re.compile(r"^what(?:'s| is| do i have| have i got)? (?:on my (?:plate|agenda|to-?do list|schedule|list)|(?:i )?(?:have )?to do|due|coming up)(?: (?P<w>today|tomorrow|this week))?$", re.I),
    re.compile(r"^(?:do i have|have i got|is there) (?:anything|something|any (?:tasks?|reminders?|to-?dos?))(?: (?:due|to do|planned|scheduled|on))?(?: (?P<w>today|tomorrow|this week|overdue))?$", re.I),
    re.compile(r"^what do i (?:have|need) to do(?: (?P<w>today|tomorrow|this week))?$", re.I),
    re.compile(r"^what(?:'s| is) due (?P<w>today|tomorrow|this week)$", re.I),
    re.compile(r"^what(?:'s| is) (?:my |on my )?(?:schedule|plan)(?: for)? (?P<w>today|tomorrow|this week)$", re.I),
]

_MEM_ASK = re.compile(r"^(?:do you (?:remember|know)|did i (?:tell|mention|say))\s+(?P<q>.*\b(?:my|me|i)\b.*)$", re.I)
# "what's my favourite colour", "who is my sister", "where do I live": short questions that are about the user
_MEM_PERSONAL = re.compile(r"^(?:(?:what(?:'s| is| are| was)|who(?:'s| is| are)|when is|where is|which)\b(?:\W+\w+){0,6}?\W+my\b.*|where do i (?:live|work)|how old am i|what do i (?:like|love|hate|prefer))$", re.I)

_CAL_ADD = re.compile(r"^(?:add|put|create|schedule|book|set up)\s+(?P<x>.+?)\s+(?:to|on|in|into) my (?:google )?calendar\b(?P<rest>.*)$", re.I)
_CAL_SCHED = re.compile(r"^(?:schedule|book|set up)\s+(?:a |an )?(?P<x>(?:meeting|call|appointment|lunch|dinner|event|interview|catch-?up)\b.*)$", re.I)
_CAL_LIST = re.compile(r"^(?:what(?:'s| is| do i have)?|show me|check|any|do i have|am i|have i got|is there)\b.*\b(?:calendar|meetings?|appointments?|events?)\b", re.I)
_GMAIL = re.compile(r"\b(?:unread|new)\s+(?:e-?mails?|mail|messages?)\b|^(?:check|read|show)\s+(?:me )?(?:my\s+)?(?:e-?mails?|mail|inbox|gmail)\b|^do i have (?:any )?(?:new )?(?:e-?mails?|mail)\b", re.I)
_MAIL_SEND = re.compile(r"^(?:send|write|compose|draft|reply to|forward)\s+(?:an?\s+|the\s+)?(?:e-?mail|mail|message)\b", re.I)

_WEB_EXPLICIT = [
    re.compile(r"^(?:search|google|look up|lookup|find out|check|browse)\s+(?:the\s+)?(?:web|internet|online|google)\b\s*(?:for|about|on)?\s*(?P<q>.*)$", re.I),
    re.compile(r"^(?:google|bing|duckduckgo)\s+(?P<q>.+)$", re.I),
    re.compile(r"^(?:search for|search|look up|lookup)\s+(?P<q>.+?)\s+(?:online|on the (?:web|internet)|on google)$", re.I),
    re.compile(r"^(?:web|internet) search\s*(?:for|about|on)?\s*(?P<q>.*)$", re.I),
]
_WEB_IMPLICIT_VERB = re.compile(r"^(?:search for|look up|lookup)\s+(?P<q>.+)$", re.I)
_CURRENT = re.compile(
    r"\b(?:latest|news|current(?:ly)?|right now|today's|tonight's|this week's|weather|forecast|stock price|share price|exchange rate|scores?|who won|"
    r"who is the (?:current )?(?:president|prime minister|ceo)|release date|just (?:released|announced)|breaking|trending|price of|"
    r"how much (?:is|does|are) .{1,40} cost|what happened)\b", re.I)
_NOT_CURRENT = re.compile(r"^(?:write|compose|tell me (?:a|the) (?:story|joke)|translate|explain how|draft|create a story|imagine|summari[sz]e)\b", re.I)
_FOLLOW = re.compile(r"^(?:and|what about|how about|also|then|same for)\s+(?P<x>.+)$", re.I)
_BARE_WHEN = re.compile(r"^(?P<w>today|tomorrow|this week|overdue)$", re.I)


def is_time_sensitive(text: str) -> bool:
    """A question whose right answer changes over time, which the local model cannot know."""
    t = _clean(text)
    return bool(_CURRENT.search(t)) and not _NOT_CURRENT.match(t) and not _FILE_VERB.match(t)


def _file_plan(rest: str) -> Plan | None:
    if not (_FILE_NOUN.search(rest) or _FILE_PLACE.search(rest)):
        return None
    ext = next((_EXT_WORDS[w.lower()] for w in re.findall(r"[A-Za-z]+", rest) if w.lower() in _EXT_WORDS), None)
    kws = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", rest.lower()) if w not in _FILE_FILL and w not in _EXT_WORDS]
    p = Plan("files.search", {"keywords": kws, "ext": ext})
    if not kws and not ext:
        p.ask, p.missing = "What is the file called, or what type is it (like pdf)?", "keywords"
    return p


def route(text: str, previous: Plan | None = None, now: datetime | None = None) -> Plan | None:
    """The plan for this message, or None for ordinary conversation."""
    t = _clean(text)
    if not t:
        return None
    now = now or datetime.now()

    # ---- follow-ups first: "and tomorrow?", "what about reminders?", "and pdfs?"
    if previous is not None:
        m = _FOLLOW.match(t) or _BARE_WHEN.match(t)
        if m:
            x = (m.groupdict().get("x") or m.group("w")).strip()
            f = _follow_up(previous, x)
            if f is not None:
                return f

    if _TIME.match(t):
        return Plan("datetime.now", {"what": "time"})
    if _DATE.match(t):
        return Plan("datetime.now", {"what": "date"})

    # ---- explicit requests about services JARVIS can't fully do
    if _MAIL_SEND.match(t):
        return Plan("gmail.send", say="I can't send email. JARVIS can only read the sender and subject of your unread Gmail, and only after you connect Google. Sending mail isn't supported yet.")

    # ---- the internet, when explicitly asked
    for rx in _WEB_EXPLICIT:
        m = rx.match(t)
        if m:
            q = m["q"].strip()
            p = Plan("web.search", {"query": q, "explicit": True}, synthesize=True)
            if not q:
                p.ask, p.missing = "What should I search for?", "query"
            return p

    # ---- google
    if (m := _CAL_ADD.match(t)) or (m := _CAL_SCHED.match(t)):
        return _calendar_plan(m["x"] + " " + (m.groupdict().get("rest") or ""), now)
    if _GMAIL.search(t):
        return Plan("gmail.unread")
    if _CAL_LIST.match(t) and not re.search(r"\b(?:add|put|create)\b", t, re.I):
        return Plan("calendar.list", {"when": _when(t, "today") if _when(t) != "overdue" else "today"})

    # ---- this computer
    if _SYS_ALL.search(t):
        return Plan("system.info", {"topic": "all"})
    if _SYS_Q.match(t) and _SYS_SELF.search(t):
        for topic, rx in _SYS_TOPICS:
            if rx.search(t):
                return Plan("system.info", {"topic": topic})

    # ---- files
    if (m := _FILE_VERB.match(t)):
        p = _file_plan(m["rest"])
        if p:
            return p

    # ---- tasks & reminders, in natural words
    for rx in _TASK_PATTERNS:
        m = rx.match(t)
        if m:
            w = (m.groupdict().get("w") or "").lower()
            return Plan("tasks.list", {"when": {"this week": "week"}.get(w, w or None)})

    # ---- what JARVIS knows about the user (answers from memory, or says it has nothing: never invented)
    if (m := _MEM_ASK.match(t)):
        return Plan("memory.search", {"query": m["q"]})
    if _MEM_PERSONAL.match(t) and len(t.split()) <= 9 and not _CURRENT.search(t):
        return Plan("memory.search", {"query": t, "grounded": True})

    # ---- current information: asks first unless the user turned automatic search on
    if (m := _WEB_IMPLICIT_VERB.match(t)):
        return Plan("web.search", {"query": m["q"].strip(), "explicit": False}, explicit=False, synthesize=True)
    if is_time_sensitive(t):
        return Plan("web.search", {"query": t, "explicit": False}, explicit=False, synthesize=True)
    return None


def _follow_up(prev: Plan, x: str) -> Plan | None:
    tool, args = prev.tool, dict(prev.args)
    xl = x.lower()
    if tool == "tasks.list":
        if re.search(r"\breminders?\b", xl):
            args["kind"] = "reminder"
        elif re.search(r"\btasks?\b|\bto-?dos?\b", xl):
            args["kind"] = "task"
        w = _when(xl)
        if w:
            args["when"] = w
        return replace(prev, args=args, ask=None, missing=None) if (args != prev.args) else None
    if tool == "calendar.list":
        w = _when(xl)
        return Plan("calendar.list", {"when": {"overdue": "today"}.get(w, w)}) if w else None
    if tool == "files.search":
        ext = next((_EXT_WORDS[w.lower()] for w in re.findall(r"[A-Za-z]+", x) if w.lower() in _EXT_WORDS), None)
        kws = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", xl) if w not in _FILE_FILL and w not in _EXT_WORDS]
        if not ext and not kws:
            return None
        return Plan("files.search", {"keywords": kws or args.get("keywords", []), "ext": ext or (None if kws else args.get("ext"))})
    if tool == "system.info":
        for topic, rx in _SYS_TOPICS:
            if rx.search(xl):
                return Plan("system.info", {"topic": topic})
        return None
    if tool == "memory.search":
        return Plan("memory.search", {"query": x}) if len(words(x)) >= 1 else None
    if tool == "web.search":
        return Plan("web.search", {"query": x, "explicit": False}, explicit=False, synthesize=True)
    return None


def _calendar_plan(text: str, now: datetime) -> Plan:
    when = parse_when(text, now)
    title = " ".join((strip_when(text, when) if when else text).split())
    title = re.sub(r"\bfor \d+(?:\.\d+)?\s*(?:minutes?|mins?|hours?|hrs?)\b", "", title, flags=re.I).strip(" ,.-")
    title = re.sub(r"^(?:a|an|the)\s+", "", title, flags=re.I)
    dur = parse_duration(text[text.lower().find("for "):]) if re.search(r"\bfor \d", text, re.I) else None
    args: dict[str, Any] = {"title": title[:1].upper() + title[1:], "minutes": int(dur.total_seconds() // 60) if dur else 60}
    if not title:
        return Plan("calendar.create", args, ask="What should the event be called?", missing="title")
    if when is None or when.due is None:
        return Plan("calendar.create", args, ask=f"What day and time is “{args['title']}”?", missing="start")
    args["start"] = when.due.isoformat(timespec="minutes")
    return Plan("calendar.create", args)
