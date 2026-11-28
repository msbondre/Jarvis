"""Explicit commands ("remember that...", "remind me to...", "forget...") handled by code, never by the language model.

Why: a model can say "Done, I've set your reminder" without anything having been saved. Here the text of every
reply is produced *after* the database call succeeded (or failed), so JARVIS can only claim what really happened.
Destructive commands ask for a spoken/typed "yes" first. Anything not recognised returns None and goes to the model.
"""

import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from jarvis.brain.facts import fact_from_statement, words
from jarvis.core.errors import JarvisError, SensitiveContentError
from jarvis.core.timeutil import from_db, local, to_db
from jarvis.services.memory import MemoryService
from jarvis.services.tasks import Task, TaskService
from jarvis.services.timeparse import describe, parse_duration, parse_when, strip_when

PENDING_TTL = 120.0  # seconds a question ("Forget that? yes/no") stays open
SHOW_LIMIT = 8

_YES = re.compile(r"^(?:yes|yeah|yep|yup|sure|ok|okay|confirm(?:ed)?|do it|go ahead|please do|correct|affirmative|i do|that'?s right)\b", re.I)
_NO = re.compile(r"^(?:no|nope|nah|cancel|stop|don'?t|do not|never ?mind|negative|abort|leave it)\b", re.I)
_LEAD = re.compile(r"^(?:(?:hey|ok|okay|hi)[ ,]+)?(?:jarvis[ ,]+)?(?:please[ ,]+)?(?:(?:can|could|would|will) you(?: please)?[ ,]+)?", re.I)

_SNOOZE = re.compile(r"^(?:snooze(?:\s+(?:it|that|this|the reminder|the alarm))?|remind me (?:again|later)|ask me again)\b\s*(?:for|by|in)?\s*(?P<d>.*)$", re.I)
_REMIND = re.compile(r"^(?:remind me|set (?:me )?(?:a |an )?reminder|create (?:a |an )?reminder|add (?:a |an )?reminder|new reminder)\s*(?:to|about|that|for|of|:)?\s*(?P<x>.*)$", re.I)
_REMEMBER = re.compile(r"^(?:remember|memori[sz]e|make a note|keep in mind|save (?:this|that) (?:to|in|as) (?:your )?memory)\s*(?:that|this|:|,|-)?\s*(?P<x>.*)$", re.I)
_RECALL = re.compile(
    r"^(?:what (?:do|did|have) you (?:remember|know|learn(?:ed|t)?|saved?|stored?)(?: about (?P<who>.+))?|"
    r"(?:show|list|tell) (?:me )?(?:all )?(?:my |your |the )?(?:saved )?memor(?:y|ies)|what(?:'s| is) in (?:your |my )?memory)$",
    re.I,
)
_FORGET = re.compile(r"^(?:forget|(?:delete|remove|erase|clear) (?:the |my |your )?memor(?:y|ies))\s*(?:about|that|of|:)?\s*(?P<x>.+)$", re.I)
_TASK_ADD = re.compile(
    r"^(?:(?:add|create|make|new)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:task|to-?do)\s*(?:to|:|called|named|for|-)?\s*(?P<x>.+)|"
    r"add\s+(?P<y>.+?)\s+to\s+(?:my\s+)?(?:to-?do|task)s?(?:\s+list)?)$",
    re.I,
)
_LIST = re.compile(
    r"^(?:what(?:'s| is| are)(?: on)?|show|list|tell me|do i have|any)\s*(?:me\s+)?(?:all\s+)?(?:any\s+|the\s+|my\s+|upcoming\s+|open\s+|pending\s+)*"
    r"(?P<k>overdue(?:\s+(?:tasks?|reminders?|items?))?|tasks?(?:\s+list)?|to-?dos?(?:\s+list)?|reminders?)(?:\s+(?:do i have|i have|are there))?(?:\s+(?:today|now|left))?$",
    re.I,
)
_COMPLETE = re.compile(
    r"^(?:mark\s+(?P<a>.+?)\s+(?:as\s+)?(?:done|complete(?:d)?|finished)|"
    r"(?:complete|finish|tick off|check off)\s+(?:the\s+|my\s+)?(?:task\s+|reminder\s+|to-?do\s+)?(?P<b>.+)|"
    r"i(?:'ve| have)\s+(?:finished|completed|done)\s+(?P<c>.+))$",
    re.I,
)
_DONE_THAT = re.compile(r"^(?:done|that'?s done|it'?s done|mark (?:it|that|this) (?:as )?(?:done|complete(?:d)?)|complete (?:it|that|this))$", re.I)
_DELETE_TASK = re.compile(r"^(?:delete|remove|cancel|clear)\s+(?:the\s+|my\s+)?(?P<k>task|reminder|to-?do)s?\s*(?:to\s+|about\s+|called\s+|named\s+|:)?\s*(?P<x>.+)$", re.I)
_CLEAR_DONE = re.compile(r"^(?:delete|remove|clear)\s+(?:all\s+)?(?:the\s+|my\s+)?(?:completed|finished|done)\s+(?P<k>tasks|reminders|items)$", re.I)
_EVERYTHING = re.compile(r"^(?:everything|all(?: of)? (?:it|that|them|my memories|memories)|everything (?:you (?:know|remember|have)|about me).*|all (?:you (?:know|remember) )?about me)$", re.I)
_QUESTIONISH = re.compile(r"^(?:when|how|what|why|who|where|whether|if|me\b|you\b)", re.I)
_THIS = re.compile(r"^(?:this|that|it|that one|the last one|what i just (?:said|told you))$", re.I)


@dataclass
class Pending:
    kind: str  # forget_memories | forget_all | delete_task | clear_done | reminder_when
    data: dict
    expires: float = field(default_factory=lambda: time.monotonic() + PENDING_TTL)
    attempts: int = 0


@dataclass
class CommandResult:
    reply: str
    actions: list[dict] = field(default_factory=list)  # what really happened: {"type": "memory_saved" | "task_created" | ...}
    awaiting: str | None = None  # "confirmation" | "time" when JARVIS asked a question


def _clean(text: str) -> str:
    t = " ".join(text.strip().split())
    t = _LEAD.sub("", t, count=1)
    return t.rstrip(" .!?,;")


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _quote(s: str, n: int = 90) -> str:
    return "“" + (s if len(s) <= n else s[: n - 1] + "…") + "”"


class CommandHandler:
    def __init__(self, memory: MemoryService | None, tasks: TaskService | None, scheduler=None, memory_enabled: bool = True, reminders_enabled: bool = True):
        self._mem, self._tasks, self._sched = memory, tasks, scheduler
        self._mem_on, self._rem_on = memory_enabled and memory is not None, reminders_enabled and tasks is not None
        self._pending: dict[str, Pending] = {}
        self._last_memory: dict[str, int] = {}

    # ---------------------------------------------------------------- entry point
    def handle(self, text: str, conversation_id: str | None = None) -> CommandResult | None:
        conv = conversation_id or "default"
        t = _clean(text)
        if not t:
            return None
        pending = self._pending.pop(conv, None)
        if pending and pending.expires < time.monotonic():
            pending = None
        if pending is not None:
            done = self._answer_pending(conv, pending, t)
            if done is not None:
                return done
        try:
            return self._route(conv, t)
        except JarvisError as exc:
            return CommandResult(f"I couldn't do that: {exc.message}")

    def has_pending(self, conversation_id: str | None) -> bool:
        p = self._pending.get(conversation_id or "default")
        return p is not None and p.expires >= time.monotonic()

    def _route(self, conv: str, t: str) -> CommandResult | None:
        if (m := _SNOOZE.match(t)) is not None:
            return self._snooze(m["d"])
        if (m := _CLEAR_DONE.match(t)):
            return self._ask_clear_done(conv, m["k"].lower())
        if (m := _DELETE_TASK.match(t)):
            return self._delete_task(conv, m["x"], m["k"].lower())
        if (m := _REMIND.match(t)):
            return self._remind(conv, m["x"].strip())
        if (m := _TASK_ADD.match(t)):
            return self._add_task(conv, (m["x"] or m["y"]).strip())
        if (m := _LIST.match(t)):
            return self._list_tasks(m["k"].lower())
        if (m := _COMPLETE.match(t)):
            return self._complete(m["a"] or m["b"] or m["c"], strict=not t.lower().startswith("i"))
        if _DONE_THAT.match(t):
            return self._complete_last()
        if (m := _REMEMBER.match(t)):
            if _QUESTIONISH.match(m["x"].strip()):  # "remember when we went to Paris?" is conversation, not an instruction
                return None
            return self._remember(conv, m["x"].strip())
        if (m := _RECALL.match(t)):
            return self._recall(m["who"])
        if (m := _FORGET.match(t)):
            return self._forget(conv, m["x"].strip())
        return None

    # --------------------------------------------------------------- confirmations
    def _answer_pending(self, conv: str, p: Pending, t: str) -> CommandResult | None:
        if p.kind == "reminder_when":
            if _NO.match(t):
                return CommandResult("Okay, I won't set that reminder.")
            now = local(self._tasks.now())
            w = parse_when(f"{p.data.get('phrase', '')} {t}".strip(), now)
            if w is not None and w.due is not None:
                return self._create_reminder(conv, p.data["title"], w.due, now)
            p.attempts += 1
            if p.attempts >= 2:
                return CommandResult("I still couldn't understand the time, so I haven't set the reminder. Try “remind me to … tomorrow at 9 AM”.")
            p.expires = time.monotonic() + PENDING_TTL
            self._pending[conv] = p
            return CommandResult("Sorry, I didn't get a time from that. Try “in 20 minutes”, “at 5 PM” or “tomorrow at 9 AM”.", awaiting="time")
        if _YES.match(t):
            return self._execute(conv, p)
        if _NO.match(t):
            return CommandResult("Okay, I've left everything as it was.", [{"type": "cancelled"}])
        return None  # something else entirely: the question simply lapses

    def _execute(self, conv: str, p: Pending) -> CommandResult:
        try:
            if p.kind == "forget_memories":
                ids = p.data["ids"]
                n = self._mem.delete_many(ids)
                return CommandResult(
                    "Done. I've forgotten that." if n == 1 else f"Done. I've forgotten those {n} memories.",
                    [{"type": "memory_deleted", "ids": ids}],
                )
            if p.kind == "forget_all":
                n = self._mem.delete_all()
                return CommandResult(f"Done. All {n} memories are deleted." if n else "There was nothing saved.", [{"type": "memory_deleted", "all": True}])
            if p.kind == "delete_task":
                t = self._tasks.delete(p.data["id"])
                return CommandResult(f"Done. I've deleted the {t.kind} {_quote(t.title)}.", [{"type": "task_deleted", "id": t.id}])
            if p.kind == "clear_done":
                n = self._tasks.delete_completed(p.data.get("kind"))
                return CommandResult(f"Done. {n} completed item{'s' if n != 1 else ''} removed.", [{"type": "task_deleted", "completed": True}])
        except JarvisError as exc:
            return CommandResult(f"I couldn't do that: {exc.message}")
        return CommandResult("Sorry, I lost track of what you wanted to confirm.")

    def _ask(self, conv: str, kind: str, data: dict, question: str) -> CommandResult:
        self._pending[conv] = Pending(kind, data)
        return CommandResult(question + " Say yes to confirm, or no to cancel.", awaiting="confirmation")

    # ------------------------------------------------------------------- memory
    def _need_memory(self) -> CommandResult | None:
        if not self._mem_on:
            return CommandResult("Memory is turned off (JARVIS_MEMORY_ENABLED=false), so I can't do that.")
        return None

    def _remember(self, conv: str, x: str) -> CommandResult:
        if (off := self._need_memory()) is not None:
            return off
        if not x or _THIS.match(x):
            return CommandResult("What would you like me to remember? Say it like “remember that my sister's name is Priya”.", awaiting=None)
        try:
            r = self._mem.add(fact_from_statement(x), source="explicit", conversation_id=None if conv == "default" else conv)
        except SensitiveContentError as exc:
            return CommandResult(exc.message)
        self._last_memory[conv] = r.memory.id
        act = {"type": "memory_saved", "status": r.status, "memory": r.memory.to_dict()}
        if r.status == "created":
            return CommandResult(f"Got it. I'll remember: {_quote(r.memory.text)}", [act])
        if r.status == "updated":
            return CommandResult(f"Updated. I had {_quote(r.previous or '')}; now I have {_quote(r.memory.text)}", [act])
        return CommandResult(f"I already remember that: {_quote(r.memory.text)}", [act])

    def _recall(self, who: str | None) -> CommandResult:
        if (off := self._need_memory()) is not None:
            return off
        about = (who or "").strip().rstrip("?.! ")
        if about.lower() in ("", "me", "myself", "us", "you", "i"):
            items = self._mem.find(limit=50)
            total = self._mem.count()
            if not items:
                return CommandResult("I don't have anything saved about you yet. Tell me something and say “remember that …”.")
            head = "Here is what I remember about you:"
        else:
            items = self._mem.search(about, 20) or self._mem.find(q=about, limit=50)
            total = len(items)
            if not items:
                return CommandResult(f"I don't have anything saved about {about}.")
            head = f"Here is what I remember about {about}:"
        lines = [f"{i}. {m.text}" for i, m in enumerate(items[:SHOW_LIMIT + 2], 1)]
        more = total - len(lines)
        tail = f"\n…and {more} more. Open the Memory tab to see them all." if more > 0 else ""
        return CommandResult(head + "\n" + "\n".join(lines) + tail)

    def _forget(self, conv: str, x: str) -> CommandResult:
        if (off := self._need_memory()) is not None:
            return off
        x = x.strip(" .!?")
        if _EVERYTHING.match(x):
            n = self._mem.count()
            if n == 0:
                return CommandResult("There's nothing saved to forget.")
            return self._ask(conv, "forget_all", {}, f"This will permanently delete all {n} things I remember about you.")
        if _THIS.match(x):
            mid = self._last_memory.get(conv)
            try:
                found = [self._mem.get(mid)] if mid else []
            except JarvisError:
                found = []
            if not found:
                return CommandResult("I'm not sure which memory you mean. Tell me what to forget, like “forget my favorite color”.")
        else:
            found = self._mem.search(x, 6) or self._mem.find(q=x, limit=6)
        if not found:
            return CommandResult(f"I couldn't find a memory matching {_quote(x)}. Say “what do you remember about me” to see them.")
        if len(found) > 1:
            lines = "\n".join(f"- {m.text}" for m in found[:5])
            return CommandResult(f"Several memories match:\n{lines}\nTell me which one to forget (use more of its words), or delete them in the Memory tab.")
        m = found[0]
        return self._ask(conv, "forget_memories", {"ids": [m.id]}, f"Forget {_quote(m.text)}?")

    # -------------------------------------------------------------------- tasks
    def _need_tasks(self) -> CommandResult | None:
        if not self._rem_on:
            return CommandResult("Tasks and reminders are turned off (JARVIS_REMINDERS_ENABLED=false), so I can't do that.")
        return None

    def _create_reminder(self, conv: str, title: str, due: datetime, now: datetime, assumed: bool = False) -> CommandResult:
        if due <= now:
            return CommandResult("That time has already passed, so I haven't set the reminder. Please give me a time in the future.")
        for t in self._tasks.find(kind="reminder", status="open"):
            if t.title.lower() == title.lower() and t.due_at == to_db(due):
                return CommandResult(f"You already have that reminder, {describe(due, now)}.")
        task = self._tasks.add("reminder", title, due=due, conversation_id=None if conv == "default" else conv)
        note = " You didn't give a time, so I assumed that one; say “edit” in the Reminders tab to change it." if assumed else ""
        return CommandResult(f"Okay. I've saved a reminder to {_lower_first(task.title)} {describe(due, now)}.{note}", [{"type": "task_created", "task": task.to_dict(self._tasks.now())}])

    def _remind(self, conv: str, x: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        now = local(self._tasks.now())
        when = parse_when(x, now) if x else None
        title = _cap(_clean_title(strip_when(x, when) if when else x))
        if not title:
            return CommandResult("What should I remind you about, and when? For example: “remind me to call mom at 5 PM”.")
        if when is not None and when.due is not None:
            return self._create_reminder(conv, title, when.due, now, assumed=not when.has_time)
        self._pending[conv] = Pending("reminder_when", {"title": title, "phrase": when.phrase if when else ""})
        return CommandResult(f"When should I remind you to {_lower_first(title)}? For example “in 20 minutes” or “tomorrow at 9 AM”.", awaiting="time")

    def _add_task(self, conv: str, x: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        now = local(self._tasks.now())
        when = parse_when(x, now)
        due = when.due if when is not None else None
        title = _cap(_clean_title(strip_when(x, when) if when else x))
        if not title:
            return CommandResult("What should the task be? For example: “add a task to buy milk”.")
        task = self._tasks.add("task", title, due=due, conversation_id=None if conv == "default" else conv)
        act = [{"type": "task_created", "task": task.to_dict(self._tasks.now())}]
        if due is not None:
            return CommandResult(f"Added the task {_quote(task.title)}, due {describe(due, now)}. (It won't notify you; ask for a reminder if you want that.)", act)
        note = " I didn't get a time of day, so it has no due date." if when is not None and when.needs_time else ""
        return CommandResult(f"Added the task {_quote(task.title)}.{note}", act)

    def _line(self, t: Task, now: datetime) -> str:
        due = f" ({'OVERDUE, was ' if t.overdue(self._tasks.now()) else 'due '}{describe(local(from_db(t.due_at)), now)})" if t.due_at else ""
        return f"{t.title}{due}"

    def _list_tasks(self, k: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        now = local(self._tasks.now())
        if k.startswith("overdue"):
            items, label = self._tasks.find(status="open", overdue=True), "overdue items"
            kind = "reminder" if "reminder" in k else "task" if "task" in k else None
            if kind:
                items = [t for t in items if t.kind == kind]
                label = f"overdue {kind}s"
        else:
            kind = "reminder" if k.startswith("reminder") else "task"
            items, label = self._tasks.find(kind=kind, status="open"), f"open {kind}s"
        if not items:
            return CommandResult(f"You have no {label}.")
        lines = [f"{i}. {self._line(t, now)}" for i, t in enumerate(items[:SHOW_LIMIT], 1)]
        more = len(items) - len(lines)
        tail = f"\n…and {more} more. Open the Tasks tab to see them all." if more > 0 else ""
        noun = label if len(items) != 1 else label.removesuffix("s")  # "1 open task", "2 open tasks"
        return CommandResult(f"You have {len(items)} {noun}:\n" + "\n".join(lines) + tail)

    def _match_open(self, query: str, kind: str | None = None) -> list[Task]:
        q = query.strip(" .!?")
        items = self._tasks.find(kind=kind, status="open")
        exact = [t for t in items if t.title.lower() == q.lower()]
        if exact:
            return exact[:1]
        sub = [t for t in items if q.lower() in t.title.lower()]
        if sub:
            return sub
        qw = set(words(q))
        if not qw:
            return []
        return [t for t in items if qw <= set(words(t.title))]

    def _complete(self, query: str, strict: bool) -> CommandResult | None:
        if (off := self._need_tasks()) is not None:
            return off if strict else None
        found = self._match_open(query)
        if not found:
            return CommandResult(f"I couldn't find an open task or reminder matching {_quote(query.strip())}.") if strict else None
        if len(found) > 1:
            lines = "\n".join(f"- {t.title}" for t in found[:5])
            return CommandResult(f"Several match:\n{lines}\nWhich one did you mean?")
        t = self._tasks.complete(found[0].id)
        return CommandResult(f"Nice. I've marked {_quote(t.title)} as done.", [{"type": "task_completed", "id": t.id}])

    def _complete_last(self) -> CommandResult | None:
        if not self._rem_on or self._sched is None or not self._sched.recent:
            return None  # "done" on its own is just conversation
        tid = self._sched.recent[-1]
        try:
            t = self._tasks.get(tid)
        except JarvisError:
            return None
        if t.status != "open":
            return None
        t = self._tasks.complete(tid)
        return CommandResult(f"Okay. I've marked {_quote(t.title)} as done.", [{"type": "task_completed", "id": t.id}])

    def _delete_task(self, conv: str, x: str, k: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        kind = "reminder" if k.startswith("reminder") else "task"
        found = self._match_open(x, kind) or [t for t in self._tasks.find(kind=kind, q=x, limit=5)]
        if not found:
            return CommandResult(f"I couldn't find a {kind} matching {_quote(x.strip())}.")
        if len(found) > 1:
            lines = "\n".join(f"- {t.title}" for t in found[:5])
            return CommandResult(f"Several {kind}s match:\n{lines}\nTell me which one (use more of its words), or delete it in the Tasks tab.")
        return self._ask(conv, "delete_task", {"id": found[0].id}, f"Delete the {kind} {_quote(found[0].title)}?")

    def _ask_clear_done(self, conv: str, k: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        kind = {"tasks": "task", "reminders": "reminder"}.get(k)
        n = len(self._tasks.find(kind=kind, status="done", limit=1000))
        if n == 0:
            return CommandResult("There are no completed items to clear.")
        return self._ask(conv, "clear_done", {"kind": kind}, f"Permanently delete {n} completed item{'s' if n != 1 else ''}?")

    def _snooze(self, rest: str) -> CommandResult:
        if (off := self._need_tasks()) is not None:
            return off
        target = None
        if self._sched is not None:
            for tid in reversed(self._sched.recent):
                try:
                    t = self._tasks.get(tid)
                except JarvisError:
                    continue
                if t.status == "open":
                    target = t
                    break
        if target is None:
            return CommandResult("There's no reminder to snooze right now.")
        delta = parse_duration(rest) if rest.strip() else None
        minutes = delta.total_seconds() / 60 if delta else 10
        t = self._tasks.snooze(target.id, minutes=minutes)
        now = local(self._tasks.now())
        return CommandResult(f"Snoozed {_quote(t.title)}. I'll remind you again {describe(local(from_db(t.due_at)), now)}.", [{"type": "task_snoozed", "task": t.to_dict(self._tasks.now())}])


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:] if s and not s[:2].isupper() else s


def _clean_title(s: str) -> str:
    t = " ".join(s.split()).strip(" ,.;:-")
    t = re.sub(r"^(?:to|that|about|for)\s+", "", t, flags=re.I)
    t = re.sub(r"^(?:i (?:need|have|want) to|i should)\s+", "", t, flags=re.I)
    t = re.sub(r"\s+(?:to|at|on|by|in|for)$", "", t, flags=re.I)
    return t.strip(" ,.;:-")


# --------------------------------------------------------------------------- honesty guard
_DONE = r"(?:set|created|saved|scheduled|stored|noted|recorded|logged|booked|added|remembered|deleted|removed|forgotten)"
_THING = r"(?:reminders?|tasks?|to-?do|memory|memories|alarms?|calendar|events?|appointments?|that|it|this)"
_CLAIM = re.compile(
    # "I've set a reminder", "I have saved that", "Done, I just added the task"
    rf"\bi(?:'ve|\s+have)?\s+(?:just\s+|now\s+|already\s+)?{_DONE}\b[^.\n]{{0,60}}?\b{_THING}\b"
    # "the reminder has been set", "your task is now saved"
    rf"|\b(?:reminder|task|alarm|event|appointment|memory)\s+(?:has been|have been|is now|was)\s+{_DONE}\b"
    # promises the app cannot keep on the model's say-so: "an alarm will go off", "I'll remind you", "you'll be notified"
    r"|\b(?:an?|the|your)\s+(?:alarm|reminder|notification|alert)\s+(?:will|is going to)\s+(?:go off|ring|sound|pop|appear|fire|remind|be (?:set|sent|created))"
    r"|\bi(?:'ll|\s+will)\s+(?:remind|notify|alert|ping|message|text|email|call)\s+you"
    r"|\bi(?:'ll|\s+will)\s+(?:remember|make a note|keep (?:that|this|it) in mind|save|set an?)\b"
    r"|\byou(?:'ll|\s+will)\s+(?:get|receive|be (?:notified|reminded|alerted))",
    re.I,
)
GUARD_NOTE = (
    "\n\n(Note: I haven't actually saved or scheduled anything. I only do that when you say things like "
    "“remind me to … at …”, “add a task …” or “remember that …”.)"
)


def claims_unsaved_action(reply: str) -> bool:
    return _CLAIM.search(reply) is not None


# claims about the internet or outside accounts that the model cannot back up
_WEB_CLAIM = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+)?(?:searched|checked|looked up|browsed|googled)\b[^.\n]{0,40}\b(?:web|online|internet|google|news|website)"
    r"|\baccording to (?:a |my |the )?(?:recent |latest |current )?(?:search|online|web|internet)"
    r"|\b(?:search|web) results? (?:show|say|indicate|suggest)",
    re.I,
)
_EXT_CLAIM = re.compile(
    r"\bi(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:sent|emailed|e-mailed|forwarded|replied)\b[^.\n]{0,50}\b(?:e-?mail|mail|message|to \w+)"
    r"|\bi(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:added|created|scheduled|booked)\b[^.\n]{0,50}\b(?:google calendar|calendar|invite)",
    re.I,
)
GUARD_WEB = "\n\n(Note: I didn't search the internet for this. It comes from my built-in knowledge, which may be out of date.)"
GUARD_EXT = "\n\n(Note: I haven't contacted any account or sent anything. JARVIS only does that when you ask directly and then confirm.)"


def claim_kind(reply: str) -> str | None:
    """'web' | 'external' | 'action' when the reply claims something that did not happen, else None."""
    if _WEB_CLAIM.search(reply):
        return "web"
    if _EXT_CLAIM.search(reply):
        return "external"
    return "action" if _CLAIM.search(reply) else None
