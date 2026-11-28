"""Brain: one conversational turn.

    user message -> (1) explicit command?  yes -> handled by code (CommandHandler), the model is not involved
                 -> (2) a request for a tool (clock, files, system, tasks, web, Google...)?  yes -> the Agent runs it and
                        the reply is built from the tool's result; a web search is then summarised by the local model
                        from ONLY the retrieved results, with source links
                 -> (3) otherwise: system prompt + the few relevant memories -> Ollama
                 -> (4) honesty guard on the reply, optional fact suggestions, save to history

The client still sends the conversation so far (short-term context); long-term memory is looked up here, and only
the handful of memories relevant to this message go into the prompt, never the whole database.
"""

import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime

from jarvis.brain.agent import Agent, AgentTurn
from jarvis.brain.commands import GUARD_EXT, GUARD_NOTE, GUARD_WEB, CommandHandler, claim_kind
from jarvis.brain.router import is_time_sensitive
from jarvis.brain.facts import extract_facts, secret_reason, words
from jarvis.core.config import Settings
from jarvis.core.errors import ChatValidationError, JarvisError
from jarvis.services.conversations import ConversationStore
from jarvis.services.memory import MemoryService
from jarvis.services.ollama import ChatChunk, ChatResult, OllamaService

logger = logging.getLogger("jarvis.brain")

LEARNING_MODES = ("ask", "auto", "off")

# Extra prompt blocks are only added when the message needs them. Measured with the local qwen2.5:1.5b on "write a
# long story...": the plain prompt ended the reply early (a refusal) 1 time in 48, while adding a "you cannot ..."
# paragraph gave 2 in 16 and adding just the current date line gave 3 in 24. Small models are easily nudged by any
# extra instruction, so ordinary conversations get the plain prompt.
CAPABILITIES = (
    "If the user wants a reminder, alarm, task or note saved, you cannot do that yourself and must not say you did. "
    "The JARVIS app does it when the user says, for example, \"remind me to call mom at 5 PM\", "
    "\"add a task to buy milk\" or \"remember that I like tea\". Tell them to say it that way."
)
_TIMEISH = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|now|current(?:ly)?|date|time|clock|day|days|week|weeks|weekend|month|months|year|years|"
    r"hours?|minutes?|morning|afternoon|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday|deadline|birthday|ago|soon)\b",
    re.I,
)
_ACTIONISH = re.compile(
    r"\b(?:remind\w*|alarms?|timers?|schedul\w*|appointments?|calendar|notify|notification|tasks?|to-?dos?|remember|forget|memor(?:y|ies)|save|set up)\b",
    re.I,
)


class Brain:
    def __init__(
        self,
        ollama: OllamaService,
        settings: Settings,
        memory: MemoryService | None = None,
        conversations: ConversationStore | None = None,
        commands: CommandHandler | None = None,
        agent: Agent | None = None,
    ):
        self._ollama = ollama
        self._settings = settings
        self._memory = memory if settings.memory_enabled else None
        self._conversations = conversations if settings.history_enabled else None
        self._commands = commands
        self._agent = agent if settings.tools_enabled else None

    # ------------------------------------------------------------------ validation
    def _validate(self, messages: list[dict]) -> None:
        s = self._settings
        if not messages:
            raise ChatValidationError("messages must not be empty.")
        if len(messages) > s.chat_max_messages:
            raise ChatValidationError(f"Too many messages ({len(messages)}); the limit is {s.chat_max_messages}.")
        if messages[-1]["role"] != "user":
            raise ChatValidationError("The last message must have role 'user'.")
        for i, m in enumerate(messages):
            if len(m["content"]) > s.chat_max_message_chars:
                raise ChatValidationError(f"Message {i + 1} is too long ({len(m['content'])} characters); the limit is {s.chat_max_message_chars}.")

    # ------------------------------------------------------------------- the prompt
    def relevant_memories(self, messages: list[dict]) -> list:
        """The few memories that matter for this message (never the whole database)."""
        if self._memory is None:
            return []
        s = self._settings
        text = messages[-1]["content"]
        if len(words(text)) < 3 and len(messages) > 1:  # "and my brother?" - borrow the previous question for context
            prev = [m["content"] for m in messages[:-1] if m["role"] == "user"]
            text = (prev[-1] + " " + text) if prev else text
        found = self._memory.core() + self._memory.search(text, s.memory_context_limit)
        out, seen, used = [], set(), 0
        for m in found:
            if m.id in seen or used + len(m.text) > s.memory_context_chars:
                continue
            seen.add(m.id)
            used += len(m.text)
            out.append(m)
        return out

    def system_prompt(self, memories: list, now: datetime | None = None, user_text: str = "") -> str:
        now = now or datetime.now().astimezone()
        parts = [self._settings.system_prompt]
        action = bool(_ACTIONISH.search(user_text))
        if action:
            parts.append(CAPABILITIES)
        if action or _TIMEISH.search(user_text):
            parts.append("Current date and time: " + now.strftime("%A, %d %B %Y, %I:%M %p ") + (now.tzname() or ""))
        if memories:
            parts.append(
                "Things the user has asked JARVIS to remember (use only when relevant; don't recite them unprompted):\n"
                + "\n".join(f"- {m.text}" for m in memories)
            )
        return "\n\n".join(parts)

    def prepare(self, messages: list[dict], memories: list | None = None) -> list[dict]:
        """Validate and prepend the system prompt (kept for tests and simple callers)."""
        self._validate(messages)
        return [{"role": "system", "content": self.system_prompt(memories or [], user_text=messages[-1]["content"])}, *messages]

    # ----------------------------------------------------------------- persistence
    def _save(self, conversation_id: str | None, message_id: str, role: str, content: str, status: str = "done") -> None:
        if self._conversations is None or conversation_id is None or not content:
            return
        try:
            self._conversations.save_message(conversation_id, message_id, role, content, status)
        except Exception as exc:  # history is a convenience; it must never break a reply
            logger.warning("could not save message: %s", type(exc).__name__)

    # --------------------------------------------------------------------- one turn
    async def respond(
        self,
        messages: list[dict],
        temperature: float | None = None,
        *,
        conversation_id: str | None = None,
        message_id: str | None = None,
        reply_id: str | None = None,
        learning: str | None = None,
        use_memory: bool = True,
        save: bool = True,
        stream: bool = True,
        web: str | None = None,
    ) -> AsyncIterator[dict]:
        """Yields {"type": "delta"|"actions"|"suggestions"|"memories"|"done", ...}. Raises JarvisError if Ollama fails."""
        self._validate(messages)
        user_text = messages[-1]["content"]
        conv = conversation_id if save else None
        mode = learning if learning in LEARNING_MODES else self._settings.memory_learning

        # (1) an explicit command: answered by code, from what really happened
        cmd = self._commands.handle(user_text, conversation_id) if self._commands is not None else None
        if cmd is not None:
            if self._agent is not None:
                self._agent.reset_context(conversation_id)
            self._save(conv, message_id or "", "user", user_text)
            self._save(conv, reply_id or "", "assistant", cmd.reply)
            yield {"type": "delta", "content": cmd.reply}
            yield {"type": "actions", "actions": cmd.actions, "awaiting": cmd.awaiting}
            yield {"type": "done", "model": "jarvis-commands", "stats": {}, "source": "command", "message_id": reply_id}
            return

        # (2) a tool: JARVIS does the thing (or says exactly why it couldn't) and the reply comes from the result
        turn = await self._agent.handle(user_text, conversation_id, web, has_context=len(messages) > 1, use_memory=use_memory) if self._agent is not None else None
        if turn is not None and turn.synthesize is None:
            self._save(conv, message_id or "", "user", user_text)
            self._save(conv, reply_id or "", "assistant", turn.reply + _sources_text(turn.sources))
            yield {"type": "delta", "content": turn.reply}
            yield {"type": "tools", "tools": turn.tools, "awaiting": turn.awaiting, "choices": turn.choices}
            if turn.sources:
                yield {"type": "sources", "sources": turn.sources, "online": turn.source == "web"}
            yield {"type": "done", "model": "jarvis-tools", "stats": {}, "source": turn.source, "message_id": reply_id}
            return

        # (3) the language model. Ordinary chat gets the relevant memories; a web answer gets ONLY the search results
        # and the question: no memories and no conversation history ever go with an online lookup.
        if turn is not None:
            memories = []
            prompt = _web_prompt(turn)
        else:
            memories = self.relevant_memories(messages) if use_memory else []
            prompt = [{"role": "system", "content": self.system_prompt(memories, user_text=user_text)}, *messages]
        parts: list[str] = []
        status, saved_user = "stopped", False  # until it finishes cleanly
        try:
            async for chunk in self._chunks(prompt, temperature, stream):
                if not saved_user:  # only once the model has answered, so a failed request leaves no half-conversation
                    self._save(conv, message_id or "", "user", user_text)
                    saved_user = True
                    if turn is not None:
                        yield {"type": "tools", "tools": turn.tools, "awaiting": None}
                        yield {"type": "sources", "sources": turn.sources, "online": True}
                    if memories:
                        self._memory.touch([m.id for m in memories if m.slot != "name"])
                        yield {"type": "memories", "memories": [{"id": m.id, "text": m.text} for m in memories]}
                if chunk.done and turn is not None:
                    status = "done"
                    parts.append(_sources_text(turn.sources))  # saved with the reply so a reloaded conversation keeps its links
                    yield {"type": "done", "model": chunk.model, "stats": chunk.stats, "source": "web", "message_id": reply_id}
                    return
                if chunk.done:
                    full = "".join(parts)
                    note = {"web": GUARD_WEB, "action": GUARD_NOTE, "external": GUARD_EXT}.get(claim_kind(full) or "")
                    if note is None and is_time_sensitive(user_text):  # a time-sensitive question answered from built-in knowledge
                        note = _STALE_NOTE_OFF if self._web_off(web) else _STALE_NOTE
                    if note:
                        parts.append(note)
                        yield {"type": "delta", "content": note}
                    status = "done"
                    suggestions, actions = self._learn(user_text, mode, conversation_id)
                    if actions:
                        yield {"type": "actions", "actions": actions, "awaiting": None}
                    if suggestions:
                        yield {"type": "suggestions", "suggestions": suggestions}
                    yield {"type": "done", "model": chunk.model, "stats": chunk.stats, "source": "model", "message_id": reply_id}
                    return
                if chunk.delta:
                    parts.append(chunk.delta)
                    yield {"type": "delta", "content": chunk.delta}
        except JarvisError:
            status = "error"
            raise
        finally:
            text = "".join(parts)
            if saved_user and text:
                self._save(conv, reply_id or "", "assistant", text, status)

    def _web_off(self, requested: str | None) -> bool:
        return self._agent is None or self._agent.effective_web_mode(requested) == "off"

    async def _chunks(self, prompt: list[dict], temperature: float | None, stream: bool) -> AsyncIterator[ChatChunk]:
        if stream:
            async for chunk in self._ollama.chat_stream(prompt, temperature):
                yield chunk
        else:  # Ollama's one-shot call, exactly as before
            result = await self._ollama.chat(prompt, temperature)
            yield ChatChunk(delta=result.content)
            yield ChatChunk(done=True, model=result.model, stats=result.stats)

    async def reply(self, messages: list[dict], temperature: float | None = None, **kw) -> tuple[ChatResult, dict]:
        """The non-streaming flavour: runs the same turn and gathers it. Returns (result, extras)."""
        content, model, stats, extras = [], "", {}, {"actions": [], "suggestions": [], "memories": [], "tools": [], "sources": [], "source": "model"}
        async for ev in self.respond(messages, temperature, stream=False, **kw):
            t = ev["type"]
            if t == "delta":
                content.append(ev["content"])
            elif t == "done":
                model, stats, extras["source"] = ev["model"], ev["stats"], ev["source"]
            elif t in ("actions", "suggestions", "memories", "tools", "sources"):
                extras[t] = ev[t]
        return ChatResult("".join(content), model, stats), extras

    # ---------------------------------------------------------------------- learning
    def _learn(self, user_text: str, mode: str, conversation_id: str | None) -> tuple[list[dict], list[dict]]:
        """Facts the user stated in passing. 'ask' => suggestions to confirm; 'auto' => save the safe ones; 'off' => nothing.
        Secrets never get here, and sensitive facts (health...) are only ever suggested, never saved on their own."""
        if self._memory is None or mode == "off":
            return [], []
        suggestions, actions = [], []
        for fact in extract_facts(user_text):
            if secret_reason(fact.text):
                continue
            existing = self._memory.preview(fact)
            if existing is not None and existing.status == "duplicate":
                continue
            if mode == "auto" and not fact.sensitive:
                try:
                    r = self._memory.add(fact, source="auto", conversation_id=conversation_id)
                except JarvisError:
                    continue
                actions.append({"type": "memory_saved", "status": r.status, "memory": r.memory.to_dict(), "auto": True})
                continue
            suggestions.append(
                {
                    "text": fact.text, "category": fact.category, "sensitive": fact.sensitive,
                    "status": "update" if existing is not None else "new",
                    "previous": existing.previous if existing is not None else None,
                }
            )
        return suggestions, actions


_STALE_NOTE = (
    "\n\n(Note: this comes from my built-in knowledge, which may be out of date, and I didn't check the internet. "
    "Say \"search the web for ...\" if you want current information.)"
)
_STALE_NOTE_OFF = (
    "\n\n(Note: this comes from my built-in knowledge, which may be out of date. Internet search is turned off, "
    "so I can't check current information. You can turn it on in Settings.)"
)

WEB_SYSTEM = (
    "You are JARVIS. Answer the user's question using ONLY the numbered web search results below, which were retrieved "
    "from the internet just now. Be concise (2 to 4 sentences) and cite the results you use like [1]. If the results do "
    "not contain the answer, say so plainly. Do not add facts that are not in the results."
)


def _web_prompt(turn: AgentTurn) -> list[dict]:
    hits = turn.synthesize["hits"]  # type: ignore[index]
    block = "\n\n".join(f"[{i}] {h['title']}\n{h['snippet'][:400]}" for i, h in enumerate(hits, 1))
    return [
        {"role": "system", "content": f"{WEB_SYSTEM}\n\nWeb results:\n{block}"},
        {"role": "user", "content": turn.synthesize["query"]},  # type: ignore[index]
    ]


def _sources_text(sources: list[dict]) -> str:
    return ("\n\nSources:\n" + "\n".join(f"{i}. {s['title']} - {s['url']}" for i, s in enumerate(sources, 1))) if sources else ""
