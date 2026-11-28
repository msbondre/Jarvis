"""The agent: runs the router's plan through the tool registry and turns the outcome into an honest reply.

  message -> pending question? (yes/no, or the missing detail) -> router -> tool registry -> reply

Every sentence about what happened is built from the ToolResult: JARVIS says "done" only when the tool reported success,
and says why when it did not. Confirmations and clarifications are remembered per conversation for a short time.
"""

import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from jarvis.brain import router
from jarvis.brain.commands import _NO, _YES, _clean
from jarvis.brain.router import Plan
from jarvis.core.timeutil import local
from jarvis.services.timeparse import parse_when
from jarvis.tools.base import DENIED, ERROR, NEEDS_CHOICE, NEEDS_CONFIRMATION, OK, UNAVAILABLE, ToolContext, ToolResult
from jarvis.tools.registry import ToolRegistry

PENDING_TTL = 120.0
# The emergency stop, spoken or typed. It is checked FIRST and only while an automation is actually running.
_STOP = re.compile(r"^(?:stop|cancel|abort|halt|emergency stop|kill it)(?: (?:the )?(?:automation|that|it|everything|all|now|what you(?:'re| are) doing))?$", re.I)
MAX_CONVERSATIONS = 200


@dataclass
class AgentTurn:
    reply: str = ""
    tools: list[dict] = field(default_factory=list)  # what ran and how it went: [{"tool","status","summary","ms"}]
    sources: list[dict] = field(default_factory=list)  # links for online answers
    awaiting: str | None = None  # "confirmation" | "clarification" | "choice"
    choices: list[str] = field(default_factory=list)  # for "choice": what to pick from (shown as buttons)
    synthesize: dict | None = None  # web results for the local model to summarise: {"query", "hits"}
    source: str = "tool"  # "tool" | "web"


@dataclass
class _Pending:
    kind: str  # confirm | clarify | choose
    plan: Plan
    fill: str = ""  # choose: the argument the answer fills
    choices: list[str] = field(default_factory=list)  # choose: the full values behind the numbered list
    expires: float = field(default_factory=lambda: time.monotonic() + PENDING_TTL)
    attempts: int = 0


class Agent:
    def __init__(self, registry: ToolRegistry, settings: Any, memory=None, tasks=None, scheduler=None, google=None, http_transport=None, hub=None):
        self._hub = hub
        self._reg, self._s = registry, settings
        self._memory, self._tasks, self._sched, self._google, self._transport = memory, tasks, scheduler, google, http_transport
        self._pending: dict[str, _Pending] = {}
        self._last: OrderedDict[str, Plan] = OrderedDict()

    def context(self, conversation_id: str | None = None, web_mode: str | None = None) -> ToolContext:
        mode = "off" if self._s.web_search == "off" else (web_mode or self._s.web_search)
        return ToolContext(self._s, self._memory, self._tasks, self._sched, self._google, conversation_id, mode, self._transport, automation=self._hub)

    def effective_web_mode(self, requested: str | None) -> str:
        return self.context(None, requested).web_mode

    # ----------------------------------------------------------------------- entry point
    def reset_context(self, conversation_id: str | None) -> None:
        """Forget what the last tool request was: a follow-up may only refer to the turn right before it."""
        self._last.pop(conversation_id or "default", None)

    async def handle(
        self, text: str, conversation_id: str | None, web_mode: str | None = None, has_context: bool = False, use_memory: bool = True
    ) -> AgentTurn | None:
        turn = await self._handle(text, conversation_id, web_mode, has_context, use_memory)
        if turn is None:  # an ordinary chat turn: "and Italy?" now follows THAT, not some older tool request
            self.reset_context(conversation_id)
        return turn

    async def _handle(self, text: str, conversation_id: str | None, web_mode: str | None, has_context: bool, use_memory: bool) -> AgentTurn | None:
        conv = conversation_id or "default"
        ctx = self.context(conversation_id, web_mode)
        t = _clean(text)
        if not t:
            return None
        if self._hub is not None and _STOP.match(t) and self._hub.controller.running:
            run = self._hub.controller.stop()  # before anything else: nothing may delay the Stop
            self._pending.pop(conv, None)
            return AgentTurn(f"Stopped: {run.title}." if run else "Nothing is running.", [{"tool": "automation.stop", "status": "ok", "summary": "stopped", "ms": 0}])
        pending = self._pending.pop(conv, None)
        if pending is not None and pending.expires < time.monotonic():
            pending = None

        plan: Plan | None = None
        if pending is not None:
            if pending.kind == "choose":
                if _NO.match(t):
                    return AgentTurn("Okay, never mind.")
                pick = _pick(pending.choices, t)
                if pick is None:
                    pending.attempts += 1
                    if pending.attempts >= 2:
                        return AgentTurn("I couldn't tell which one you meant, so I've dropped that request.")
                    pending.expires = time.monotonic() + PENDING_TTL
                    self._pending[conv] = pending
                    return AgentTurn("Please say the number of the one you mean.", awaiting="choice", choices=[_short(c) for c in pending.choices])
                return await self._execute(conv, ctx, replace(pending.plan, args={**pending.plan.args, pending.fill: pick}))
            if pending.kind == "confirm":
                if _YES.match(t):
                    return await self._execute(conv, ctx, pending.plan, confirmed=True)
                if _NO.match(t):
                    return AgentTurn("Okay, I won't do that.", [{"tool": pending.plan.tool, "status": "cancelled", "summary": "cancelled by you", "ms": 0}])
                # anything else: the question lapses and the message is handled normally
            else:  # clarify: this message is the missing detail
                if _NO.match(t):
                    return AgentTurn("Okay, never mind.")
                plan = self._fill(pending.plan, t)
                plan.explicit = pending.plan.explicit
                if plan.ask:
                    pending.plan, pending.attempts = plan, pending.attempts + 1
                    if pending.attempts >= 2:
                        return AgentTurn("I still don't have what I need, so I've dropped that request.")
                    pending.expires = time.monotonic() + PENDING_TTL
                    self._pending[conv] = pending
                    return AgentTurn(plan.ask, awaiting="clarification")

        if plan is None:
            plan = router.route(t, self._last.get(conv))
        if plan is None:
            return None
        if plan.say:
            return AgentTurn(plan.say)
        if plan.ask:
            self._pending[conv] = _Pending("clarify", plan)
            return AgentTurn(plan.ask, awaiting="clarification")

        # Looking things up in memory honours the user's switch (and a server with memory off): the question simply
        # goes to the model, which then does not see the memories either.
        if plan.tool == "memory.search" and (not use_memory or ctx.memory is None):
            return None
        tool = self._reg.get(plan.tool)
        # Inferred (not asked-for) plans never speak up when they can't act: ordinary conversation carries on instead.
        if not plan.explicit and (tool is None or self._reg.disabled_reason(tool) or (plan.tool == "web.search" and ctx.web_mode == "off")):
            return None
        return await self._execute(conv, ctx, plan, has_context=has_context)

    # --------------------------------------------------------------------------- running
    async def _execute(self, conv: str, ctx: ToolContext, plan: Plan, confirmed: bool = False, has_context: bool = False) -> AgentTurn | None:
        result = await self._reg.run(plan.tool, plan.args, ctx, confirmed=confirmed)
        chip = [result.brief(plan.tool)]
        if result.status == NEEDS_CONFIRMATION:
            # the confirmed run must act on exactly what the user was just shown (the window, the file, the button)
            self._pending[conv] = _Pending("confirm", replace(plan, args=result.data.get("args", plan.args)))
            return AgentTurn(result.text, chip, awaiting="confirmation")
        if result.status == NEEDS_CHOICE:
            self._pending[conv] = _Pending("choose", replace(plan, args=result.data.get("args", plan.args)), result.data["field"], result.data["choices"])
            return AgentTurn(result.text + "\nSay the number.", chip, awaiting="choice", choices=[_short(c) for c in result.data["choices"]])
        if result.status == ERROR and result.data.get("not_found") and not plan.explicit:
            return None  # "start my day" is not an app launch: let the conversation carry on
        if result.status == OK:
            if plan.args.get("grounded") and not result.data.get("texts") and has_context:
                # Nothing saved, but the question follows earlier messages: the answer may be IN the conversation
                # ("My name is Tony." ... "What is my name?"), so the model answers with that context instead of us
                # claiming we know nothing.
                return None
            self._remember(conv, plan)
            if plan.synthesize and result.data.get("hits"):
                return AgentTurn("", chip, result.sources, synthesize={"query": result.data["query"], "hits": result.data["hits"]}, source="web")
            return AgentTurn(self._render(plan, result), chip, result.sources, source="web" if plan.tool == "web.search" else "tool")
        if result.status in (DENIED, UNAVAILABLE):
            return AgentTurn(result.text, chip)
        assert result.status == ERROR
        return AgentTurn(f"I couldn't do that. {result.text}", chip)

    def _remember(self, conv: str, plan: Plan) -> None:
        self._last[conv] = plan
        self._last.move_to_end(conv)
        while len(self._last) > MAX_CONVERSATIONS:
            self._last.popitem(last=False)

    @staticmethod
    def _render(plan: Plan, result: ToolResult) -> str:
        if plan.tool == "memory.search" and plan.args.get("grounded"):
            texts = result.data.get("texts") or []
            if not texts:
                return "I don't have that saved yet. You can tell me with “remember that …”."
            return (texts[0].rstrip(".") + ".") if len(texts) == 1 else "Here is what I have saved:\n" + "\n".join(f"- {x}" for x in texts)
        return result.text

    # ------------------------------------------------------------------ clarifying answers
    def _fill(self, plan: Plan, text: str) -> Plan:
        args = dict(plan.args)
        if plan.missing == "query":
            args["query"] = text
            return Plan(plan.tool, args, plan.explicit, plan.synthesize)
        if plan.missing == "keywords":
            p = router._file_plan(text + " file") or Plan("files.search", {"keywords": [], "ext": None})
            if p.ask:
                return Plan(plan.tool, args, ask=p.ask, missing="keywords")
            return Plan(plan.tool, {"keywords": p.args["keywords"], "ext": p.args["ext"]}, plan.explicit)
        if plan.missing == "title":
            args["title"] = text[:1].upper() + text[1:]
            return Plan(plan.tool, args, ask=f"What day and time is “{args['title']}”?", missing="start") if "start" not in args else Plan(plan.tool, args)
        if plan.missing == "start":
            when = parse_when(text, local(datetime.now().astimezone()))
            if when is None or when.due is None:
                return Plan(plan.tool, args, ask="Sorry, I didn't get a date and time from that. Try “tomorrow at 3 pm”.", missing="start")
            args["start"] = when.due.isoformat(timespec="minutes")
            return Plan(plan.tool, args)
        return plan


def _short(choice: str) -> str:
    """A path in a list of choices is shown as just its name."""
    return re.split(r"[\\/]", choice)[-1] if re.match(r"^[A-Za-z]:[\\/]", choice) else choice


_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6}


def _pick(choices: list[str], text: str) -> str | None:
    t = text.strip().lower().rstrip(".")
    m = re.fullmatch(r"(?:number |option |no\.? |the )?(\d+)(?:st|nd|rd|th)?(?: one)?", t)
    n = int(m[1]) if m else _ORDINALS.get(t.replace(" one", "").replace("the ", ""))
    if n is not None:
        return choices[n - 1] if 1 <= n <= len(choices) else None
    hits = [c for c in choices if t and t in _short(c).lower()]
    return hits[0] if len(hits) == 1 else None
