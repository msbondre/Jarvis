"""Chat endpoints: /api/chat, /api/chat/stream (SSE), /api/chat/status."""

import json
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from jarvis.core.errors import JarvisError
from jarvis.services.ollama import ChatChunk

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


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(
        min_length=1, description="Conversation so far; the last message must be from the user."
    )
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)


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


def _messages(body: ChatRequest) -> list[dict]:
    return [m.model_dump() for m in body.messages]


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("", response_model=ChatResponse)
async def chat(body: ChatRequest, request: Request) -> ChatResponse:
    result = await request.app.state.brain.reply(_messages(body), body.temperature)
    return ChatResponse(
        message=ChatMessage(role="assistant", content=result.content),
        model=result.model,
        stats=ChatStats(**result.stats),
    )


@router.post("/stream")
async def chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
    """Server-Sent Events. Each event is `data: {json}` with type delta | done | error."""
    stream = request.app.state.brain.reply_stream(_messages(body), body.temperature)

    # Pull the first chunk *before* answering so connection/model/validation problems
    # come back as proper HTTP errors instead of a 200 stream containing an error.
    try:
        first: ChatChunk | None = await anext(stream)
    except StopAsyncIteration:
        first = None

    async def events() -> AsyncIterator[str]:
        try:
            if first is not None:
                yield _sse_chunk(first)
            async for chunk in stream:
                yield _sse_chunk(chunk)
        except JarvisError as exc:  # failure after streaming began: report in-band
            yield _sse({"type": "error", "error": exc.to_dict()})
        finally:
            await stream.aclose()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse_chunk(chunk: ChatChunk) -> str:
    if chunk.done:
        return _sse({"type": "done", "model": chunk.model, "stats": chunk.stats})
    return _sse({"type": "delta", "content": chunk.delta})


@router.get("/status")
async def chat_status(request: Request) -> dict:
    """Ollama connection and whether the configured model is installed."""
    return await request.app.state.ollama.status()
