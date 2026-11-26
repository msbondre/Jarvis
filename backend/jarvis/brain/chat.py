"""Brain: validates a conversation, adds JARVIS's system prompt and delegates to Ollama.

The server is stateless in Phase 2: the client sends the conversation so far on every request.
Persistent memory is a later phase.
"""

from collections.abc import AsyncIterator

from jarvis.core.config import Settings
from jarvis.core.errors import ChatValidationError
from jarvis.services.ollama import ChatChunk, ChatResult, OllamaService


class Brain:
    def __init__(self, ollama: OllamaService, settings: Settings):
        self._ollama = ollama
        self._settings = settings

    def prepare(self, messages: list[dict]) -> list[dict]:
        """Validate client messages against configured limits and prepend the system prompt."""
        s = self._settings
        if not messages:
            raise ChatValidationError("messages must not be empty.")
        if len(messages) > s.chat_max_messages:
            raise ChatValidationError(
                f"Too many messages ({len(messages)}); the limit is {s.chat_max_messages}."
            )
        if messages[-1]["role"] != "user":
            raise ChatValidationError("The last message must have role 'user'.")
        for i, m in enumerate(messages):
            if len(m["content"]) > s.chat_max_message_chars:
                raise ChatValidationError(
                    f"Message {i + 1} is too long ({len(m['content'])} characters); "
                    f"the limit is {s.chat_max_message_chars}."
                )
        return [{"role": "system", "content": s.system_prompt}, *messages]

    async def reply(self, messages: list[dict], temperature: float | None = None) -> ChatResult:
        return await self._ollama.chat(self.prepare(messages), temperature)

    async def reply_stream(
        self, messages: list[dict], temperature: float | None = None
    ) -> AsyncIterator[ChatChunk]:
        async for chunk in self._ollama.chat_stream(self.prepare(messages), temperature):
            yield chunk
