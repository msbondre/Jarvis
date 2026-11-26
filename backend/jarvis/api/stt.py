"""Speech-to-text endpoints: /api/stt/transcribe, /api/stt/status.

Audio is uploaded as the raw request body (Content-Type: audio/webm, audio/wav, ...), which keeps
the backend free of multipart-form dependencies. Audio is processed in memory and never stored.
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from jarvis.core.errors import AudioTooLargeError

router = APIRouter(prefix="/stt", tags=["speech"])


class TranscriptionResponse(BaseModel):
    text: str
    no_speech: bool
    language: str | None = None
    language_probability: float | None = None
    duration_seconds: float
    processing_ms: int


async def _read_body_limited(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise AudioTooLargeError(f"Audio is too large; the limit is {limit // 1_000_000} MB.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:  # also covers chunked uploads with no Content-Length
            raise AudioTooLargeError(f"Audio is too large; the limit is {limit // 1_000_000} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/transcribe", response_model=TranscriptionResponse)
async def transcribe(request: Request) -> TranscriptionResponse:
    """Transcribe the uploaded audio (raw body). Returns `no_speech: true` for silence."""
    data = await _read_body_limited(request, request.app.state.settings.stt_max_audio_bytes)
    result = await request.app.state.stt.transcribe(data)
    return TranscriptionResponse(
        text=result.text,
        no_speech=result.no_speech,
        language=result.language,
        language_probability=result.language_probability,
        duration_seconds=result.duration_seconds,
        processing_ms=result.processing_ms,
    )


@router.get("/status")
async def stt_status(request: Request) -> dict:
    """Engine installed? model downloaded / loaded? and the active settings."""
    return request.app.state.stt.status()
