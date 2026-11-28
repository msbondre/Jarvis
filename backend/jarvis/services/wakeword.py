"""Local wake-word detection ("Hey Jarvis") on openWakeWord's ONNX models.

Why our own thin pipeline instead of `pip install openwakeword`: the package's __init__ unconditionally
imports training-only helpers (scipy, scikit-learn) - 100+ MB and extra resident memory for code that
inference never runs. The *engine* is three small ONNX models (mel-spectrogram -> speech embedding ->
wake-word classifier) driven in 80 ms chunks; this module reproduces openWakeWord's streaming feature
pipeline on top of onnxruntime (already installed for speech recognition). It was verified frame by frame
against the reference package (see tests/test_wakeword.py and the Phase 6 notes in the README).

Privacy: audio arrives as 16 kHz mono 16-bit PCM from the user's own browser/desktop window on localhost,
is held only in a ~1 s in-memory buffer, and is never stored, logged or sent anywhere.
The pre-trained models are (c) their authors, licensed CC BY-NC-SA 4.0 (non-commercial) - fine for a
personal assistant; train your own model for commercial use.
"""

import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from jarvis.core.config import Settings
from jarvis.core.errors import WakeBusyError, WakeDisabledError, WakeUnavailableError

logger = logging.getLogger("jarvis.wake")

SAMPLE_RATE = 16_000
CHUNK = 1280  # 80 ms: the unit openWakeWord's models work in
MEL_CONTEXT = 160 * 3  # extra samples fed to the mel model so chunk edges are computed correctly
WARMUP_FRAMES = 5  # the reference zeroes the first predictions while its buffers fill
RELEASE_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
FEATURE_MODELS = ("melspectrogram", "embedding_model")

# id -> (file name without extension, phrase shown to the user). timer/weather are multi-class intent
# models, not wake words, so they are not offered.
MODELS: dict[str, tuple[str, str]] = {
    "hey_jarvis": ("hey_jarvis_v0.1", "Hey Jarvis"),
    "alexa": ("alexa_v0.1", "Alexa"),
    "hey_mycroft": ("hey_mycroft_v0.1", "Hey Mycroft"),
    "hey_rhasspy": ("hey_rhasspy_v0.1", "Hey Rhasspy"),
}


# --------------------------------------------------------------------------- models
def _session(path: Path) -> Any:
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1  # one thread: steady, low CPU; the work per 80 ms chunk is tiny
    opts.inter_op_num_threads = 1
    # The default memory arena keeps growing while streaming (+43 MB measured) for no speed benefit here;
    # without it the same models stay at +16 MB with identical speed (~2.2 ms per 80 ms chunk).
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    return ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])


class WakeModels:
    """The three ONNX sessions. Thread-safe to share (onnxruntime sessions are); streaming state lives in WakeStream."""

    def __init__(self, melspec: Path, embedding: Path, wake: Path):
        self._mel, self._emb, self._wake = _session(melspec), _session(embedding), _session(wake)
        self._mel_in = self._mel.get_inputs()[0].name
        self._emb_in = self._emb.get_inputs()[0].name
        self._wake_in = self._wake.get_inputs()[0].name
        shape = self._wake.get_inputs()[0].shape  # [1, n_frames, 96]
        self.frames = int(shape[1]) if isinstance(shape[1], int) else 16
        # Fail now (not on the first audio) if a custom model has the wrong shape.
        self.score(np.zeros((self.frames, 96), np.float32))

    def melspec(self, pcm: np.ndarray) -> np.ndarray:
        """int16 samples -> (frames, 32) mel features, scaled like the reference (x/10 + 2)."""
        out = self._mel.run(None, {self._mel_in: pcm.astype(np.float32)[None, :]})[0]
        return np.squeeze(out) / 10 + 2

    def embed(self, windows: np.ndarray) -> np.ndarray:
        """(n, 76, 32) mel windows -> (n, 96) embeddings."""
        x = windows.astype(np.float32)[..., None]
        out = self._emb.run(None, {self._emb_in: x})[0]
        return out.reshape(len(windows), 96)

    def score(self, features: np.ndarray) -> float:
        out = self._wake.run(None, {self._wake_in: features.astype(np.float32)[None, ...]})[0]
        return float(np.asarray(out).reshape(-1)[0])


class WakeStream:
    """One live audio stream: keeps the rolling buffers and turns 80 ms chunks into wake-word scores."""

    def __init__(self, models: WakeModels):
        self._m = models
        self.reset()

    def reset(self) -> None:
        self._pending = np.zeros(0, np.int16)  # samples that don't fill a chunk yet
        self._raw = np.zeros(0, np.int16)  # the last (CHUNK + MEL_CONTEXT) samples
        self._mel = np.ones((76, 32), np.float32)
        # Warm the embedding buffer with fixed noise, as the reference does, so the first chunks have context.
        noise = np.random.default_rng(0).integers(-1000, 1000, SAMPLE_RATE * 4, dtype=np.int16)
        self._feat = self._embed_clip(noise)
        self._frames = 0

    def _embed_clip(self, pcm: np.ndarray) -> np.ndarray:
        spec = self._m.melspec(pcm)
        windows = [spec[i : i + 76] for i in range(0, spec.shape[0], 8) if spec[i : i + 76].shape[0] == 76]
        return self._m.embed(np.array(windows))

    def feed(self, pcm: np.ndarray) -> list[float]:
        """Add int16 samples; returns one score per completed 80 ms chunk."""
        self._pending = np.concatenate([self._pending, pcm])
        scores: list[float] = []
        while len(self._pending) >= CHUNK:
            chunk, self._pending = self._pending[:CHUNK], self._pending[CHUNK:]
            scores.append(self._step(chunk))
        return scores

    def _step(self, chunk: np.ndarray) -> float:
        self._raw = np.concatenate([self._raw, chunk])[-(CHUNK + MEL_CONTEXT) :]
        self._mel = np.vstack([self._mel, self._m.melspec(self._raw)])[-970:]
        self._feat = np.vstack([self._feat, self._m.embed(self._mel[-76:][None])])[-120:]
        self._frames += 1
        score = self._m.score(self._feat[-self._m.frames :])
        return 0.0 if self._frames <= WARMUP_FRAMES else score


# ------------------------------------------------------------------------- detector
@dataclass
class WakeEvent:
    score: float
    frame: int  # index of the 80 ms chunk (since the stream started / was reset)


class WakeDetector:
    """Turns raw scores into wake events: threshold + patience (consecutive frames) + cooldown (no re-triggers)."""

    def __init__(self, stream: WakeStream, threshold: float, strict_threshold: float, patience: int, cooldown_seconds: float):
        self._stream = stream
        self.threshold, self.strict_threshold, self.patience = threshold, strict_threshold, patience
        self.cooldown_frames = int(round(cooldown_seconds * SAMPLE_RATE / CHUNK))
        self.strict = False  # True while JARVIS is speaking: a higher bar, so its own voice can't trigger it
        self._run = 0
        self._cooldown = 0
        self._n = 0
        self.max_score = 0.0

    def feed(self, pcm: np.ndarray) -> tuple[list[float], list[WakeEvent]]:
        scores = self._stream.feed(pcm)
        events: list[WakeEvent] = []
        for s in scores:
            self._n += 1
            self.max_score = max(self.max_score, s)
            if self._cooldown > 0:
                self._cooldown -= 1
                self._run = 0
                continue
            self._run = self._run + 1 if s >= (self.strict_threshold if self.strict else self.threshold) else 0
            if self._run >= self.patience:
                events.append(WakeEvent(round(s, 3), self._n))
                self._run = 0
                self._cooldown = self.cooldown_frames
        return scores, events

    def reset(self, quiet_seconds: float = 0.0) -> None:
        """Forget buffered audio (e.g. after a command, so the old 'Hey Jarvis' can't re-trigger)."""
        self._stream.reset()
        self._run = 0
        self._cooldown = max(self.cooldown_frames, int(round(quiet_seconds * SAMPLE_RATE / CHUNK)))


# ------------------------------------------------------------------------- service
def _download(url: str, dest: Path) -> None:
    parsed = urllib.parse.urlparse(url)
    if not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"))):  # loopback http is fine (tests)
        raise ValueError("model downloads must use https")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=30) as resp, open(part, "wb") as f:  # noqa: S310 (fixed https URL)
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    os.replace(part, dest)  # atomic: never leaves a half-downloaded model in place


class WakeSession:
    """What the WebSocket handler uses. Closing it frees the single listener slot."""

    def __init__(self, service: "WakeWord", detector: WakeDetector):
        self._service = service
        self.detector = detector
        self._closed = False
        self.frames = 0
        self.infer_seconds = 0.0
        self.model_id = ""
        self.phrase = ""

    def feed(self, data: bytes) -> list[WakeEvent]:
        if len(data) % 2:
            data = data[:-1]  # a torn sample can't be used
        t0 = time.perf_counter()
        scores, events = self.detector.feed(np.frombuffer(data, dtype="<i2"))
        self.infer_seconds += time.perf_counter() - t0
        self.frames += len(scores)
        return events

    def reset(self, quiet_seconds: float = 0.0) -> None:
        self.detector.reset(quiet_seconds)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        avg_ms = self.infer_seconds / max(self.frames, 1) * 1000
        logger.info("wake session closed: chunks=%d avg_infer_ms=%.1f max_score=%.2f", self.frames, avg_ms, self.detector.max_score)
        self._service._release()


class WakeWord:
    def __init__(self, settings: Settings, models_factory: Callable[[Settings, str], Any] | None = None):
        self._s = settings
        self._factory = models_factory or self._load_models
        self._models: dict[str, Any] = {}  # model id -> loaded sessions (only the one in use is kept)
        self._lock = threading.Lock()  # guards model loading and the single-listener slot
        self._active = False

    # ------------------------------------------------------------------ info
    @property
    def model_id(self) -> str:
        """The configured default: JARVIS_WAKE_MODEL, or "custom" when JARVIS_WAKE_MODEL_PATH is set."""
        return "custom" if self._s.wake_model_path else self._s.wake_model

    def phrase_of(self, model_id: str) -> str:
        if model_id == "custom":
            if self._s.wake_phrase:
                return self._s.wake_phrase
            return self._s.wake_model_path.stem.replace("_", " ").title() if self._s.wake_model_path else "Custom"
        return MODELS.get(model_id, (None, model_id))[1]

    @property
    def phrase(self) -> str:
        return self.phrase_of(self.model_id)

    def choices(self) -> list[str]:
        """Models a window may ask for: the built-in ones, plus "custom" when a custom file is configured."""
        return sorted(MODELS) + (["custom"] if self._s.wake_model_path else [])

    def _paths(self, model_id: str) -> tuple[Path, Path, Path]:
        d = self._s.wake_model_dir
        if model_id == "custom":
            wake = self._s.wake_model_path
            if wake is None:
                raise KeyError(model_id)
        else:
            wake = d / f"{MODELS[model_id][0]}.onnx"
        return d / "melspectrogram.onnx", d / "embedding_model.onnx", wake

    def files_present(self, model_id: str | None = None) -> bool:
        try:
            return all(p.exists() for p in self._paths(model_id or self.model_id))
        except KeyError:
            return False

    def status(self) -> dict:
        s = self._s
        return {
            "enabled": s.wake_enabled,
            "model": self.model_id,
            "phrase": self.phrase,
            "models": [{"id": m, "phrase": self.phrase_of(m), "downloaded": self.files_present(m)} for m in self.choices()],
            "model_downloaded": self.files_present(),
            "loaded": bool(self._models),
            "in_use": self._active,
            "threshold": s.wake_threshold,
            "cooldown_seconds": s.wake_cooldown_seconds,
            "ack": s.wake_ack,
            "barge_in": s.wake_barge_in,
            "listen_timeout_seconds": s.wake_listen_timeout_seconds,
            "silence_seconds": s.wake_silence_seconds,
            "max_command_seconds": s.wake_max_command_seconds,
            "local_files_only": s.wake_local_files_only,
        }

    # --------------------------------------------------------------- loading
    def _load_models(self, s: Settings, model_id: str) -> WakeModels:
        if model_id != "custom" and model_id not in MODELS:
            raise ValueError(f"unknown wake model '{model_id}' (choose one of: {', '.join(self.choices())})")
        paths = self._paths(model_id)
        for p in paths:
            if p.exists():
                continue
            if s.wake_local_files_only or (model_id == "custom" and p == s.wake_model_path):
                raise FileNotFoundError(p.name)
            logger.info("Downloading wake-word model %s (one-time)...", p.name)
            _download(RELEASE_URL + p.name, p)
        return WakeModels(*paths)

    def _get_models(self, model_id: str) -> Any:
        with self._lock:
            if model_id not in self._models:
                t0 = time.perf_counter()
                try:
                    loaded = self._factory(self._s, model_id)
                except Exception as exc:
                    logger.error("Wake model load failed: %s", type(exc).__name__)
                    hint = (
                        " It is not downloaded and offline mode (JARVIS_WAKE_LOCAL_FILES_ONLY) is on."
                        if self._s.wake_local_files_only
                        else " Check the model name and your internet connection for the one-time download."
                    )
                    raise WakeUnavailableError(
                        f"Could not load the wake-word model '{model_id}' ({type(exc).__name__}: {exc}).{hint}"
                    ) from exc
                self._models = {model_id: loaded}  # keep only the model in use: frees the previous one's memory
                logger.info("Wake-word model '%s' loaded in %.2fs", model_id, time.perf_counter() - t0)
            return self._models[model_id]

    def warm_up(self) -> None:
        try:
            self._get_models(self.model_id)
        except WakeUnavailableError as exc:
            logger.warning("Wake model preload failed: %s", exc.message)

    # ---------------------------------------------------------------- session
    def _release(self) -> None:
        with self._lock:
            self._active = False

    def open_session(self, model_id: str | None = None) -> WakeSession:
        """Blocking (loads/downloads models on first use): call from a worker thread."""
        if not self._s.wake_enabled:
            raise WakeDisabledError("The wake word is turned off on the server (JARVIS_WAKE_ENABLED=false).")
        model_id = model_id or self.model_id
        with self._lock:
            if self._active:
                raise WakeBusyError("The wake word is already listening in another JARVIS window. Close it there first.")
            self._active = True  # reserve the slot before the (slow) model load
        try:
            models = self._get_models(model_id)
            s = self._s
            detector = WakeDetector(WakeStream(models), s.wake_threshold, s.wake_strict_threshold, s.wake_patience, s.wake_cooldown_seconds)
        except Exception:
            self._release()
            raise
        logger.info("wake session opened (model=%s threshold=%.2f)", model_id, s.wake_threshold)
        session = WakeSession(self, detector)
        session.model_id = model_id
        session.phrase = self.phrase_of(model_id)
        return session
