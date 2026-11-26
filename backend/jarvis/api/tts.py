"""Text-to-speech endpoints: /api/tts/stream (SSE), /api/tts/synthesize (WAV), /api/tts/status."""

import base64
import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from jarvis.core.errors import JarvisError
from jarvis.services.tts import SpeechChunk

router = APIRouter(prefix="/tts", tags=["speech"])


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, description="Text to speak (Markdown is cleaned for speech).")
    voice: str | None = Field(default=None, description="Piper voice id; default from settings.")
    speed: float | None = Field(default=None, ge=0.5, le=2.0, description="1.0 = normal.")


def _event(payload: dict) -> str:
    """One Server-Sent Event. SSE (text/event-stream) rather than NDJSON on purpose: browsers on some
    machines (security software / network filters) buffer every other content type until the response
    ends, which would delay the first spoken word until the whole reply was synthesized. Measured
    on this machine: SSE delivers the first sentence in ~10 ms, NDJSON only at the very end."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _chunk_event(chunk: SpeechChunk) -> str:
    return _event(
        {
            "index": chunk.index,
            "sample_rate": chunk.sample_rate,
            "duration": chunk.duration,
            "audio": base64.b64encode(chunk.wav).decode("ascii"),  # a complete WAV file
        }
    )


@router.post("/stream")
async def stream(body: SpeakRequest, request: Request) -> StreamingResponse:
    """Server-Sent Events, one event per sentence: data: {index, sample_rate, duration, audio(base64 WAV)},
    then data: {"done": true, ...}. A failure after streaming began is a final data: {"error": {...}}."""
    sentences = request.app.state.tts.stream(body.text, body.voice, body.speed)

    # Pull the first sentence *before* answering so validation / voice problems come back as
    # proper HTTP errors instead of a 200 stream that contains an error.
    try:
        first: SpeechChunk | None = await anext(sentences)
    except StopAsyncIteration:
        first = None

    async def events() -> AsyncIterator[str]:
        t0 = time.perf_counter()
        count, total = 0, 0.0
        try:
            if first is not None:
                count, total = 1, first.duration
                yield _chunk_event(first)
            async for chunk in sentences:
                count += 1
                total += chunk.duration
                yield _chunk_event(chunk)
            yield _event(
                {
                    "done": True,
                    "chunks": count,
                    "duration": round(total, 3),
                    "processing_ms": round((time.perf_counter() - t0) * 1000),
                }
            )
        except JarvisError as exc:
            yield _event({"error": exc.to_dict()})
        finally:
            await sentences.aclose()  # releases the synthesis lock if the client went away

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/synthesize")
async def synthesize(body: SpeakRequest, request: Request) -> Response:
    """The whole utterance as one audio/wav file."""
    result = await request.app.state.tts.synthesize(body.text, body.voice, body.speed)
    return Response(
        content=result.wav,
        media_type="audio/wav",
        headers={
            "X-Audio-Duration": str(result.duration),
            "X-Chunks": str(result.chunks),
            "X-Processing-Ms": str(result.processing_ms),
        },
    )


@router.get("/status")
async def tts_status(request: Request) -> dict:
    """Voice output enabled? Piper installed? voices downloaded / loaded? active settings."""
    return request.app.state.tts.status()
