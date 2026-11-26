"""Local text-to-speech with Piper.

Everything runs on this machine. Synthesis happens in a worker thread (the event loop stays free),
and requests are serialized so two utterances never fight over the CPU. Audio is produced one
sentence at a time, so playback can start after the *first* sentence (~70 ms on this CPU) instead
of after the whole reply. Text and audio are never logged - only counts and timings.

piper is imported lazily: the rest of the backend works even if it isn't installed.
"""

import asyncio
import importlib.util
import io
import logging
import re
import threading
import time
import wave
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from typing import Any

from jarvis.core.config import Settings
from jarvis.core.errors import (
    EmptySpeechTextError,
    InvalidVoiceError,
    SpeechTextTooLongError,
    SynthesisFailedError,
    TtsDisabledError,
    TtsUnavailableError,
)
from jarvis.services.speech_text import clean_for_speech

logger = logging.getLogger("jarvis.tts")

# e.g. en_GB-alan-medium. Strict on purpose: the id becomes a file name and a download URL.
VOICE_ID = re.compile(r"^[a-z]{2,3}_[A-Z]{2}-[A-Za-z0-9_]+-(?:x_low|low|medium|high)$")
MAX_CACHED_VOICES = 2  # each loaded voice costs ~60-120 MB of RAM


@dataclass
class SpeechChunk:
    index: int
    wav: bytes
    duration: float
    sample_rate: int


@dataclass
class SpeechResult:
    wav: bytes
    duration: float
    chunks: int
    processing_ms: int


def pcm_to_wav(pcm: bytes, sample_rate: int) -> bytes:
    """Wrap mono 16-bit PCM in a WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


class PiperEngine:
    """Thin adapter around piper.PiperVoice (also the interface tests substitute)."""

    def __init__(self, voice: Any):
        self._voice = voice
        self.sample_rate: int = voice.config.sample_rate

    def synthesize(self, text: str, speed: float) -> Iterator[bytes]:
        """Yield 16-bit mono PCM, one chunk per sentence."""
        from piper import SynthesisConfig

        cfg = SynthesisConfig(length_scale=1.0 / speed)  # length_scale > 1 = slower
        for chunk in self._voice.synthesize(text, cfg):
            yield chunk.audio_int16_bytes


def _load_piper(settings: Settings, voice_id: str) -> PiperEngine:
    from piper import PiperVoice

    settings.tts_model_dir.mkdir(parents=True, exist_ok=True)
    onnx = settings.tts_model_dir / f"{voice_id}.onnx"
    if not (onnx.exists() and onnx.with_suffix(".onnx.json").exists()):
        if settings.tts_local_files_only:
            raise FileNotFoundError(voice_id)
        from piper.download_voices import download_voice

        logger.info("Downloading voice '%s' (one-time)...", voice_id)
        download_voice(voice_id, settings.tts_model_dir)
    return PiperEngine(PiperVoice.load(onnx))


class TextToSpeech:
    def __init__(self, settings: Settings, engine_factory: Callable[[Settings, str], Any] | None = None):
        self._settings = settings
        self._factory = engine_factory or _load_piper
        self._engines: OrderedDict[str, Any] = OrderedDict()
        self._engine_lock = threading.Lock()
        self._busy = asyncio.Lock()

    # ------------------------------------------------------------------ status
    def installed_voices(self) -> list[str]:
        d = self._settings.tts_model_dir
        try:
            return sorted(
                p.stem for p in d.glob("*.onnx") if p.with_suffix(".onnx.json").exists() and VOICE_ID.match(p.stem)
            )
        except OSError:
            return []

    def status(self) -> dict:
        s = self._settings
        voices = self.installed_voices()
        loaded = s.tts_voice in self._engines
        return {
            "enabled": s.tts_enabled,
            "installed": importlib.util.find_spec("piper") is not None,
            "voice": s.tts_voice,
            "voice_downloaded": s.tts_voice in voices,
            "voices": voices,
            "speed": s.tts_speed,
            "loaded": loaded,
            "sample_rate": getattr(self._engines.get(s.tts_voice), "sample_rate", None),
            "max_chars": s.tts_max_chars,
            "local_files_only": s.tts_local_files_only,
        }

    # ---------------------------------------------------------------- engines
    def _get_engine(self, voice_id: str) -> Any:
        with self._engine_lock:
            if voice_id in self._engines:
                self._engines.move_to_end(voice_id)
                return self._engines[voice_id]
            logger.info("Loading voice '%s'...", voice_id)
            t0 = time.perf_counter()
            try:
                engine = self._factory(self._settings, voice_id)
            except ImportError as exc:
                raise TtsUnavailableError(
                    "Piper is not installed. Run: pip install -r backend/requirements.txt"
                ) from exc
            except Exception as exc:
                logger.error("Voice load failed: %s", type(exc).__name__)
                hint = (
                    " It is not downloaded and offline mode (JARVIS_TTS_LOCAL_FILES_ONLY) is on."
                    if self._settings.tts_local_files_only
                    else " Check the voice name and your internet connection for the one-time download."
                )
                raise TtsUnavailableError(
                    f"Could not load voice '{voice_id}' ({type(exc).__name__}).{hint}"
                ) from exc
            self._engines[voice_id] = engine
            while len(self._engines) > MAX_CACHED_VOICES:
                self._engines.popitem(last=False)
            logger.info("Voice '%s' loaded in %.2fs", voice_id, time.perf_counter() - t0)
            return engine

    def warm_up(self) -> None:
        """Load the default voice now (JARVIS_TTS_PRELOAD=true). Never raises."""
        if not self._settings.tts_enabled:
            return
        try:
            self._get_engine(self._settings.tts_voice)
        except TtsUnavailableError as exc:
            logger.warning("Voice preload failed: %s", exc.message)

    # ------------------------------------------------------------- validation
    def _prepare(self, text: str, voice: str | None, speed: float | None) -> tuple[str, str, float]:
        s = self._settings
        if not s.tts_enabled:
            raise TtsDisabledError("Voice output is disabled (JARVIS_TTS_ENABLED=false).")
        if len(text) > s.tts_max_chars:
            raise SpeechTextTooLongError(
                f"Text is too long ({len(text)} characters); the limit is {s.tts_max_chars}."
            )
        voice_id = voice or s.tts_voice
        if not VOICE_ID.match(voice_id):
            raise InvalidVoiceError(f"'{voice_id}' is not a valid voice id (example: en_GB-alan-medium).")
        spoken = clean_for_speech(text)
        if not spoken:
            raise EmptySpeechTextError("There is nothing to speak in this text.")
        return spoken, voice_id, speed if speed is not None else s.tts_speed

    # -------------------------------------------------------------- synthesis
    async def stream(
        self, text: str, voice: str | None = None, speed: float | None = None
    ) -> AsyncIterator[SpeechChunk]:
        """Yield one WAV chunk per sentence, as soon as each is ready."""
        spoken, voice_id, speed = self._prepare(text, voice, speed)
        # One synthesis at a time on this CPU. Acquired/released by hand (not `async with`) because
        # on cancellation the lock may only be released once the worker thread has really finished.
        await self._busy.acquire()
        gen: Any = None
        pending: asyncio.Future | None = None  # the worker-thread call currently in flight
        index, total = 0, 0.0
        t0 = time.perf_counter()
        try:
            engine = await asyncio.to_thread(self._get_engine, voice_id)
            rate = engine.sample_rate
            pause = b"\x00\x00" * int(rate * self._settings.tts_sentence_pause_seconds)
            gen = engine.synthesize(spoken, speed)
            while True:
                pending = asyncio.ensure_future(asyncio.to_thread(next, gen, None))
                try:
                    # shield: if *we* are cancelled the thread can't be interrupted anyway, so leave
                    # `pending` running and clean up when it finishes (see _finish below)
                    pcm = await asyncio.shield(pending)
                except Exception as exc:
                    logger.error("Synthesis failed: %s", type(exc).__name__)
                    raise SynthesisFailedError(f"Speech synthesis failed ({type(exc).__name__}).") from exc
                if pcm is None:
                    break
                pcm += pause
                duration = len(pcm) / 2 / rate
                total += duration
                yield SpeechChunk(index, pcm_to_wav(pcm, rate), round(duration, 3), rate)
                index += 1
        finally:
            # Synchronous only (no awaits): this must work even while the task is being cancelled.
            elapsed = time.perf_counter() - t0
            logger.info(
                "synthesized voice=%s chars=%d chunks=%d audio=%.1fs processing_ms=%d speed=%.1fx",
                voice_id, len(spoken), index, total, round(elapsed * 1000),
                total / max(elapsed, 0.001),
            )
            self._finish(gen, pending)

    def _finish(self, gen: Any, pending: "asyncio.Future | None") -> None:
        """Close the engine generator and release the lock - but only once no worker thread is still
        running inside the generator (closing it earlier raises 'generator already executing' and
        would let a second synthesis overlap the first)."""

        def close_and_release(done: "asyncio.Future | None" = None) -> None:
            if done is not None and not done.cancelled():
                done.exception()  # mark retrieved (avoids 'exception was never retrieved' warnings)
            try:
                if gen is not None:
                    gen.close()
            except Exception as exc:  # never let cleanup errors escape
                logger.warning("Voice generator cleanup failed: %s", type(exc).__name__)
            finally:
                self._busy.release()

        if pending is not None and not pending.done():
            pending.add_done_callback(close_and_release)  # runs on the event loop thread
        else:
            close_and_release()

    async def synthesize(
        self, text: str, voice: str | None = None, speed: float | None = None
    ) -> SpeechResult:
        """Whole utterance as a single WAV (concatenated sentences)."""
        t0 = time.perf_counter()
        pcm_parts: list[bytes] = []
        rate = 0
        count = 0
        async for chunk in self.stream(text, voice, speed):
            with wave.open(io.BytesIO(chunk.wav), "rb") as w:
                pcm_parts.append(w.readframes(w.getnframes()))
            rate = chunk.sample_rate
            count += 1
        if not count:
            raise SynthesisFailedError("The voice produced no audio.")
        pcm = b"".join(pcm_parts)
        return SpeechResult(
            wav=pcm_to_wav(pcm, rate),
            duration=round(len(pcm) / 2 / rate, 3),
            chunks=count,
            processing_ms=round((time.perf_counter() - t0) * 1000),
        )
