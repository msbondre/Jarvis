"""Local speech-to-text with faster-whisper.

Everything runs on this machine. The (large) work is done in a worker thread so the FastAPI event
loop stays responsive, and transcriptions are serialized so two requests never fight over the CPU.
Transcript text and audio are never logged - only durations and sizes.

faster-whisper is imported lazily: the rest of the backend works even if it isn't installed.
"""

import asyncio
import importlib.util
import io
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.core.config import Settings
from jarvis.core.errors import (
    AudioTooLongError,
    AudioTooShortError,
    EmptyAudioError,
    SttUnavailableError,
    TranscriptionFailedError,
    UnsupportedAudioError,
)

logger = logging.getLogger("jarvis.stt")

SAMPLE_RATE = 16_000  # Whisper's native rate


@dataclass
class TranscriptionResult:
    text: str
    language: str | None
    language_probability: float | None
    duration_seconds: float
    processing_ms: int

    @property
    def no_speech(self) -> bool:
        return not self.text.strip()


def _load_whisper(settings: Settings) -> Any:
    from faster_whisper import WhisperModel

    settings.stt_model_dir.mkdir(parents=True, exist_ok=True)
    return WhisperModel(
        settings.stt_model,
        device=settings.stt_device,
        compute_type=settings.stt_compute_type,
        cpu_threads=settings.stt_cpu_threads,
        download_root=str(settings.stt_model_dir),
        local_files_only=settings.stt_local_files_only,
    )


def decode_audio_bytes(data: bytes) -> Any:
    """Decode any container/codec PyAV understands (wav, webm/opus, ogg, mp3, m4a...) to
    mono float32 @ 16 kHz. Raises UnsupportedAudioError for anything undecodable."""
    try:
        from faster_whisper.audio import decode_audio
    except ImportError as exc:
        raise SttUnavailableError(
            "faster-whisper is not installed. Run: pip install -r backend/requirements.txt"
        ) from exc
    try:
        audio = decode_audio(io.BytesIO(data), sampling_rate=SAMPLE_RATE)
    except Exception as exc:  # PyAV raises many different error types for bad input
        raise UnsupportedAudioError(
            "Could not decode the audio. Send a standard audio file (wav, webm, ogg, mp3, m4a)."
        ) from exc
    if len(audio) == 0:
        raise UnsupportedAudioError("The file contains no decodable audio.")
    return audio


class SpeechToText:
    def __init__(self, settings: Settings, model_factory: Callable[[Settings], Any] | None = None):
        self._settings = settings
        self._factory = model_factory or _load_whisper
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._busy = asyncio.Lock()

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        s = self._settings
        return {
            "installed": importlib.util.find_spec("faster_whisper") is not None,
            "model": s.stt_model,
            "model_downloaded": self._model_downloaded(),
            "loaded": self._model is not None,
            "device": s.stt_device,
            "compute_type": s.stt_compute_type,
            "language": s.stt_language or "auto",
            "local_files_only": s.stt_local_files_only,
        }

    def _model_downloaded(self) -> bool:
        """Best-effort check of the Hugging Face cache layout inside stt_model_dir."""
        d = self._settings.stt_model_dir
        name = self._settings.stt_model.replace("/", "--")
        try:
            return d.is_dir() and any(p.name.endswith(f"faster-whisper-{name}") for p in d.iterdir())
        except OSError:
            return False

    # ------------------------------------------------------------- model loading
    def _get_model(self) -> Any:
        with self._model_lock:
            if self._model is None:
                s = self._settings
                logger.info("Loading speech model '%s' (%s, %s)...", s.stt_model, s.stt_device, s.stt_compute_type)
                t0 = time.perf_counter()
                try:
                    self._model = self._factory(s)
                except ImportError as exc:
                    raise SttUnavailableError(
                        "faster-whisper is not installed. Run: pip install -r backend/requirements.txt"
                    ) from exc
                except Exception as exc:
                    logger.error("Speech model load failed: %s", type(exc).__name__)
                    hint = (
                        " It is not downloaded and offline mode (JARVIS_STT_LOCAL_FILES_ONLY) is on."
                        if s.stt_local_files_only
                        else " Check your internet connection for the one-time model download."
                    )
                    raise SttUnavailableError(
                        f"Could not load speech model '{s.stt_model}' ({type(exc).__name__}).{hint}"
                    ) from exc
                logger.info("Speech model loaded in %.1fs", time.perf_counter() - t0)
            return self._model

    def warm_up(self) -> None:
        """Load the model now (used when JARVIS_STT_PRELOAD=true). Never raises."""
        try:
            self._get_model()
        except SttUnavailableError as exc:
            logger.warning("Speech model preload failed: %s", exc.message)

    # ------------------------------------------------------------ transcription
    async def transcribe(self, data: bytes) -> TranscriptionResult:
        if not data:
            raise EmptyAudioError("No audio was received.")
        async with self._busy:  # one transcription at a time on this CPU
            return await asyncio.to_thread(self._transcribe_sync, data)

    def _transcribe_sync(self, data: bytes) -> TranscriptionResult:
        s = self._settings
        t0 = time.perf_counter()
        audio = decode_audio_bytes(data)
        duration = len(audio) / SAMPLE_RATE
        if duration < s.stt_min_audio_seconds:
            raise AudioTooShortError(
                f"Recording is too short ({duration:.1f}s). Hold the button a little longer."
            )
        if duration > s.stt_max_audio_seconds:
            raise AudioTooLongError(
                f"Recording is too long ({duration:.0f}s); the limit is {s.stt_max_audio_seconds:g}s."
            )

        model = self._get_model()
        try:
            segments, info = model.transcribe(
                audio,
                language=s.stt_language or None,
                beam_size=s.stt_beam_size,
                vad_filter=s.stt_vad_filter,
                condition_on_previous_text=False,
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
        except Exception as exc:
            logger.error("Transcription failed: %s", type(exc).__name__)
            raise TranscriptionFailedError(
                f"Speech recognition failed ({type(exc).__name__})."
            ) from exc

        result = TranscriptionResult(
            text=text,
            language=getattr(info, "language", None),
            language_probability=_round(getattr(info, "language_probability", None)),
            duration_seconds=round(duration, 2),
            processing_ms=round((time.perf_counter() - t0) * 1000),
        )
        logger.info(
            "transcribed audio=%.1fs bytes=%d chars=%d processing_ms=%d speed=%.1fx",
            duration, len(data), len(text), result.processing_ms,
            duration / max(result.processing_ms / 1000, 0.001),
        )
        return result


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 3)
