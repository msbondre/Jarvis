"""Chat endpoints: /api/chat, /api/chat/stream (SSE), /api/chat/status."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from jarvis.core.errors import JarvisError

router = APIRouter(prefix="/chat", tags=["chat"])


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str

    @field_validator("content")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("content must not be blank")
        return v


_ID = r"^[A-Za-z0-9_-]{8,64}$"


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(
        min_length=1, description="Conversation so far; the last message must be from the user."
    )
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    conversation_id: str | None = Field(default=None, pattern=_ID, description="Saves the turn into this conversation (if history is on).")
    message_id: str | None = Field(default=None, pattern=_ID)
    learning: Literal["ask", "auto", "off"] | None = Field(default=None, description="How to treat facts the user mentions; default from settings.")
    memory: bool = Field(default=True, description="Use saved memories as context for this reply.")
    save: bool = Field(default=True, description="Save this turn to history.")
    web: Literal["off", "ask", "on"] | None = Field(default=None, description="Internet search for this request; the server setting can only be tightened, never loosened.")


class ChatStats(BaseModel):
    total_ms: int | None = None
    load_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens_per_second: float | None = None


class ChatResponse(BaseModel):
    message: ChatMessage
    model: str
    stats: ChatStats
    source: str = "model"  # "command" when JARVIS handled it itself (memory / reminders / tasks)
    actions: list[dict] = []
    suggestions: list[dict] = []
    memories_used: list[dict] = []
    tools: list[dict] = []  # tools that ran: [{"tool", "status", "summary", "ms"}]
    sources: list[dict] = []  # links, for answers that came from the internet


def _messages(body: ChatRequest) -> list[dict]:
    return [m.model_dump() for m in body.messages]


def _turn(body: ChatRequest) -> dict:
    return {
        "conversation_id": body.conversation_id,
        "message_id": body.message_id or uuid.uuid4().hex,
        "reply_id": uuid.uuid4().hex,
        "learning": body.learning,
        "use_memory": body.memory,
        "save": body.save,
        "web": body.web,
    }


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("", response_model=ChatResponse)
async def chat(body: ChatRequest, request: Request) -> ChatResponse:
    result, extra = await request.app.state.brain.reply(_messages(body), body.temperature, **_turn(body))
    return ChatResponse(
        message=ChatMessage(role="assistant", content=result.content),
        model=result.model,
        stats=ChatStats(**result.stats),
        source=extra["source"],
        actions=extra["actions"],
        suggestions=extra["suggestions"],
        memories_used=extra["memories"],
        tools=extra["tools"],
        sources=extra["sources"],
    )


@router.post("/stream")
async def chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
    """Server-Sent Events. Each event is `data: {json}` with type delta | actions | suggestions | memories | tools | sources | done | error."""
    stream = request.app.state.brain.respond(_messages(body), body.temperature, **_turn(body))

    # Pull the first event *before* answering so connection/model/validation problems
    # come back as proper HTTP errors instead of a 200 stream containing an error.
    try:
        first: dict | None = await anext(stream)
    except StopAsyncIteration:
        first = None

    async def events() -> AsyncIterator[str]:
        try:
            if first is not None:
                yield _sse(first)
            async for event in stream:
                yield _sse(event)
        except JarvisError as exc:  # failure after streaming began: report in-band
            yield _sse({"type": "error", "error": exc.to_dict()})
        finally:
            await stream.aclose()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/status")
async def chat_status(request: Request) -> dict:
    """Ollama connection and whether the configured model is installed."""
    return await request.app.state.ollama.status()
