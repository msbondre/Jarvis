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


# ===================================================================================== computer control (Phase 9)
_LOC = r"(?:\s+(?:on|in|inside|under|into)\s+(?:my\s+|the\s+)?(?P<loc>desktop|documents|downloads)(?:\s+folder)?)?"
_URL = r"(?:https?://\S+|(?:\d{1,3}(?:\.\d{1,3}){3}|localhost)(?::\d+)?(?:/\S*)?|[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev|app|ai|co|edu|gov|in|uk|de|fr|info|me|tv|xyz|us|ca|au)\b(?:/\S*)?)"
_OPEN_URL = re.compile(rf"^(?:open|visit)\s+(?:the\s+)?(?P<u>{_URL})$", re.I)
_GOTO_URL = re.compile(rf"^(?:go to|browse to|navigate to|take me to|open in the browser)\s+(?P<u>{_URL})$", re.I)
_OPEN_SITE = re.compile(r"^(?:open|visit|go to)\s+(?:my\s+)?(?P<w>[\w' -]+?)\s+(?:website|site|web ?page)$", re.I)
_OPEN_FOLDER = re.compile(r"^open\s+(?:my\s+|the\s+)?(?P<f>[\w .-]+?)\s+folder$|^open\s+(?:my\s+)?(?P<g>downloads|documents|desktop)$", re.I)
_OPEN_FILE = re.compile(r"^open\s+(?:the\s+|my\s+)?(?:file\s+)?(?P<f>[\w .'-]+\.[A-Za-z0-9]{2,5})$|^open\s+(?:the\s+|my\s+)file\s+(?P<g>.+)$", re.I)
_OPEN_APP = re.compile(r"^(?P<v>open|launch|start|run|fire up)\s+(?:the\s+|my\s+)?(?P<x>[\w .+#&'-]+?)(?:\s+(?:app|application|program))?$", re.I)
_CLOSE_BROWSER = re.compile(r"^close\s+(?:the\s+)?(?:automated\s+|jarvis\s+)?browser$|^close the (?:automated|jarvis) browser$", re.I)
_CLOSE_APP = re.compile(r"^(?P<force>force\s+(?:close|quit|exit)|kill|end)\s+(?:the\s+)?(?P<x>[\w .+#&'-]+?)(?:\s+(?:app|application|program|window))?$|^(?:close|quit|exit)\s+(?:the\s+|my\s+)?(?P<y>[\w .+#&'-]+?)(?:\s+(?:app|application|program|window))?$", re.I)
_RUNNING = re.compile(r"^(?:what|which)\b.*\b(?:apps?|programs?|applications?|windows)\b.*\b(?:running|open|opened)\b$|^what(?:'s| is) (?:running|open)$|^list (?:the )?(?:running|open) (?:apps|programs|windows)$", re.I)
_ACTIVE = re.compile(r"^(?:what|which)(?:'s| is)? (?:window|app|application|program)\b.*\b(?:active|am i (?:in|using|on)|focused|in front|on top)\b$|^what(?:'s| is) the active (?:window|app)$|^what am i (?:looking at|working in|using)$", re.I)
_VOLUME = re.compile(r"^(?:turn |set |make )?(?:the )?(?:volume|sound) (?P<d>up|down)$|^(?:turn )?(?P<d2>up|down) the (?:volume|sound)$|^(?P<m>mute|unmute)(?: (?:the )?(?:sound|volume|audio|computer|pc))?$|^make it (?P<d3>louder|quieter)$", re.I)
_LOCK = re.compile(r"^lock (?:the |my )?(?:computer|pc|screen|laptop|workstation)$", re.I)
_MKDIR = re.compile(rf"^(?:create|make|add|new)\s+(?:a\s+|an\s+)?(?:new\s+)?folder\s+(?:named|called)?\s*[\"']?(?P<n>[^\"']+?)[\"']?{_LOC}$", re.I)
_MKFILE = re.compile(rf"^(?:create|make|new)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:text\s+|empty\s+)?file\s+(?:named|called)?\s*[\"']?(?P<n>[^\"']+?)[\"']?{_LOC}$", re.I)
_RENAME = re.compile(r"^rename\s+(?:the\s+|my\s+)?(?:file\s+|folder\s+)?[\"']?(?P<a>.+?)[\"']?\s+to\s+[\"']?(?P<b>.+?)[\"']?$", re.I)
_MOVE = re.compile(r"^move\s+(?:the\s+|my\s+)?(?:file\s+|folder\s+)?[\"']?(?P<a>.+?)[\"']?\s+(?:to|into)\s+(?:my\s+|the\s+)?(?P<b>.+?)(?:\s+folder)?$", re.I)
_COPY = re.compile(r"^copy\s+(?:the\s+|my\s+)?(?:file\s+|folder\s+)?[\"']?(?P<a>.+?)[\"']?\s+(?:to|into)\s+(?:my\s+|the\s+)?(?P<b>.+?)(?:\s+folder)?$", re.I)
_TRASH = re.compile(r"^(?:delete|remove|trash|get rid of)\s+(?:the\s+|my\s+)?(?:(?P<k>file|folder)\s+)?[\"']?(?P<a>.+?)[\"']?$", re.I)
_READ = re.compile(r"^(?:read|show me|display|summari[sz]e|what(?:'s| is) in)\s+(?:the\s+|my\s+)?(?:file\s+|document\s+)?[\"']?(?P<a>[\w .'\\:/-]+\.(?:txt|md|csv|json|log|docx|xlsx|pptx|xml|html|py|js|ini|yaml|yml|sql|rtf|pdf|doc|xls|ppt|odt|png|jpe?g|gif|zip|mp3|mp4|exe|bat|ps1))[\"']?$", re.I)
_CONTENT = re.compile(r"^(?:find|search)\s+(?:my\s+)?(?:files|documents|notes)\s+(?:containing|that contain|with the (?:word|text|words)|mentioning|about the words?)\s+[\"']?(?P<q>.+?)[\"']?$", re.I)
_ORGANIZE = re.compile(r"^(?:organi[sz]e|clean up|tidy(?: up)?|sort)\s+(?:the\s+|my\s+)?(?:files\s+)?(?:in\s+|on\s+)?(?:the\s+|my\s+)?(?P<f>downloads|documents|desktop)(?:\s+folder)?$", re.I)
_UNDO = re.compile(r"^undo\s+(?:that|the last(?: file)?(?: move| change| organi[sz]e)?|the (?:organi[sz]e|move|file move))$|^undo$", re.I)
_B_READ = re.compile(r"^(?:what(?:'s| is) on (?:the |this )?(?:page|website|site|screen)|read (?:the |this )?(?:page|website|site)|what can i click)$", re.I)
_B_TYPE = re.compile(r"^(?:type|enter|fill in|put)\s+[\"“'](?P<t>.+?)[\"”']\s+(?:in|into)\s+(?:the\s+)?(?P<f>.+?)\s+(?:field|box|bar|input|textbox)(?P<s>\s+and\s+(?:press enter|submit|search))?$|^(?:type|enter|fill in|put)\s+(?P<t2>.+?)\s+(?:in|into)\s+(?:the\s+)?(?P<f2>[\w ]+?)\s+(?:field|box|bar|input|textbox)(?P<s2>\s+and\s+(?:press enter|submit|search))?$", re.I)
_D_CLICK_XY = re.compile(r"^click\s+(?:at|on)?\s*\(?(?P<x>\d{1,5})\s*[, ]\s*(?P<y>\d{1,5})\)?$", re.I)
_B_CLICK = re.compile(r"^(?:click|press|tap|select)\s+(?:on\s+)?(?:the\s+)?(?:number\s+|item\s+|#)?[\"“']?(?P<x>.+?)[\"”']?(?:\s+(?:button|link|tab))?$", re.I)
_D_TYPE = re.compile(r"^type\s+(?:out\s+)?(?:[\"“'](?P<q>.+?)[\"”']|(?P<t>.+?))(?:\s+(?:into|in)\s+(?:the\s+)?(?:active window|current window|this window|notepad|it))?$", re.I)
_D_PRESS = re.compile(r"^press\s+(?:the\s+)?(?P<k>(?:ctrl|control|alt|shift|enter|tab|esc|escape|backspace|delete|space|home|end|page ?up|page ?down|up|down|left|right|f\d{1,2}|[a-z0-9])(?:\s*\+\s*[\w]+){0,3})(?:\s+key)?$", re.I)
_FILE_VERB_WORDS = re.compile(r"\b(?:file|folder)\b|\.\w{2,5}$", re.I)
_NOT_APP = re.compile(r"^(?:a|an|up|about|over|out|off|now|again|the day|my day|with|by|talking|working|learning|doing|using)\b", re.I)


def _loc(m) -> str | None:
    return (m.groupdict().get("loc") or "").lower() or None


def _desktop_or_files_plan(t: str) -> Plan | None:
    if (m := _OPEN_URL.match(t)):
        return Plan("system.open", {"target": m["u"]})
    if (m := _GOTO_URL.match(t)):
        return Plan("browser.open", {"url": m["u"]})
    if _CLOSE_BROWSER.match(t):
        return Plan("browser.close")
    if (m := _OPEN_SITE.match(t)):
        return Plan("system.open", {"target": "my " + m["w"].strip() + " website" if not m["w"].lower().startswith("my ") else m["w"], "kind": "site"})
    if (m := _OPEN_FOLDER.match(t)):
        return Plan("system.open", {"target": (m["f"] or m["g"]).strip()})
    if (m := _OPEN_FILE.match(t)):
        return Plan("system.open", {"target": (m["f"] or m["g"]).strip()})
    if _ORGANIZE.match(t):
        return Plan("files.organize", {"folder": _ORGANIZE.match(t)["f"].lower()})
    if _UNDO.match(t):
        return Plan("files.undo")
    if (m := _MKDIR.match(t)):
        return Plan("files.create_folder", {"name": m["n"].strip(), "location": _loc(m)})
    if (m := _MKFILE.match(t)):
        return Plan("files.create_file", {"name": m["n"].strip(), "location": _loc(m)})
    if (m := _RENAME.match(t)):
        return Plan("files.rename", {"target": m["a"].strip(), "new_name": m["b"].strip()})
    if (m := _COPY.match(t)):
        return Plan("files.copy", {"target": m["a"].strip(), "destination": m["b"].strip()})
    if (m := _MOVE.match(t)):
        return Plan("files.move", {"target": m["a"].strip(), "destination": m["b"].strip()})
    if (m := _READ.match(t)):
        return Plan("files.read", {"target": m["a"].strip()})
    if (m := _CONTENT.match(t)):
        return Plan("files.search_content", {"words": [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", m["q"]) if w.lower() not in _FILE_FILL | {"word", "words", "text", "the", "that", "contain", "containing"}]})
    if (m := _TRASH.match(t)) and (m["k"] or _FILE_VERB_WORDS.search(m["a"])):
        return Plan("files.trash", {"target": m["a"].strip()})
    if _LOCK.match(t):
        return Plan("system.lock")
    if (m := _VOLUME.match(t)):
        d = (m["d"] or m["d2"] or {"louder": "up", "quieter": "down"}.get((m["d3"] or "").lower()) or m["m"] or "").lower()
        return Plan("system.volume", {"action": d})
    if _RUNNING.match(t):
        return Plan("apps.running")
    if _ACTIVE.match(t):
        return Plan("window.active")
    if _B_READ.match(t):
        return Plan("browser.read")
    if (m := _B_TYPE.match(t)):
        return Plan("browser.type", {"target": (m["f"] or m["f2"]).strip(), "text": (m["t"] or m["t2"]).strip(), "submit": bool(m["s"] or m["s2"])})
    if (m := _D_CLICK_XY.match(t)):
        return Plan("desktop.click", {"x": int(m["x"]), "y": int(m["y"])})
    if (m := _D_PRESS.match(t)):
        return Plan("desktop.press", {"keys": re.sub(r"\s+", "", m["k"]).replace("pageup", "pageup")})
    if (m := _D_TYPE.match(t)):
        return Plan("desktop.type", {"text": (m["q"] or m["t"]).strip()})
    if (m := _CLOSE_APP.match(t)):
        x = (m["x"] or m["y"]).strip()
        return Plan("app.force_close" if m["force"] else "app.close", {"name": x})
    if (m := _B_CLICK.match(t)) and not re.match(r"^(?:the )?(?:mic|microphone|send|stop|cancel)\b", m["x"], re.I):
        return Plan("browser.click", {"target": m["x"].strip()})
    if (m := _OPEN_APP.match(t)) and not _NOT_APP.match(m["x"]) and len(m["x"].split()) <= 4:
        verb = m["v"].lower()
        return Plan("app.launch", {"name": m["x"].strip()}, explicit=verb in ("open", "launch"))
    return None


def _label(p: Plan) -> str:
    a = p.args
    return {
        "app.launch": lambda: f"Open {a.get('name')}", "system.open": lambda: f"Open {a.get('target') or a.get('url')}", "browser.open": lambda: f"Go to {a.get('url')}",
        "desktop.type": lambda: f"Type “{str(a.get('text'))[:30]}”", "desktop.press": lambda: f"Press {a.get('keys')}", "desktop.click": lambda: f"Click at {a.get('x')}, {a.get('y')}",
        "files.create_folder": lambda: f"Create the folder {a.get('name')}", "files.create_file": lambda: f"Create the file {a.get('name')}", "browser.click": lambda: f"Click {a.get('target')}",
        "browser.type": lambda: f"Type into {a.get('target')}", "files.copy": lambda: f"Copy {a.get('target')}", "files.move": lambda: f"Move {a.get('target')}", "files.rename": lambda: f"Rename {a.get('target')}",
        "browser.read": lambda: "Read the page",
    }.get(p.tool, lambda: p.tool)()


_WORKFLOW_OK = {"app.launch", "system.open", "browser.open", "browser.click", "browser.type", "browser.read", "desktop.type", "desktop.press", "desktop.click", "files.create_folder", "files.create_file",
                "files.copy", "files.move", "files.rename"}
_SPLIT = re.compile(r"\s*,?\s+(?:and then|then|after that|afterwards)\s+|\s+and\s+(?=(?:open|launch|start|type|press|click|go to|browse to|create|copy|move|rename)\b)", re.I)


def workflow_plan(t: str) -> Plan | None:
    """'open notepad and then type hello' -> one confirmed, tracked workflow. Only when EVERY part is a clear action."""
    if _B_TYPE.match(t):  # "type X into the search box and press enter" is ONE action
        return None
    parts = [x.strip() for x in _SPLIT.split(t) if x and x.strip()]
    if len(parts) < 2 or len(parts) > 8:
        return None
    steps = []
    for part in parts:
        p = _desktop_or_files_plan(_clean(part))
        if p is None or p.tool not in _WORKFLOW_OK or p.ask:
            return None
        steps.append({"tool": p.tool, "args": p.args, "label": _label(p)})
    return Plan("automation.workflow", {"steps": steps, "title": " → ".join(s["label"] for s in steps)[:90]})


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

    # ---- controlling the computer: several steps first, then single actions
    wf = workflow_plan(t)
    if wf is not None:
        return wf
    ctl = _desktop_or_files_plan(t)
    if ctl is not None:
        return ctl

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
