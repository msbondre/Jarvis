"""Phase 3 tests: speech-to-text API. Audio containers are real (decoded by PyAV);
only the Whisper model itself is mocked."""

import asyncio
import io
import json
import math
import struct
import time
import wave
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app

RATE = 16_000


# ------------------------------------------------------------------ audio helpers
def wav_bytes(seconds: float = 1.0, freq: float | None = 440.0, rate: int = RATE) -> bytes:
    """Mono 16-bit PCM WAV: a sine tone (freq) or digital silence (freq=None)."""
    n = int(seconds * rate)
    frames = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)) if freq else 0)
        for i in range(n)
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def webm_opus_bytes(seconds: float = 1.0) -> bytes:
    """What MediaRecorder produces in Chrome/Edge: WebM container with Opus audio (48 kHz)."""
    import av
    import numpy as np

    rate = 48_000
    t = np.arange(int(seconds * rate)) / rate
    pcm = (12000 * np.sin(2 * math.pi * 440 * t)).astype(np.int16).reshape(1, -1)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="webm") as container:
        stream = container.add_stream("libopus", rate=rate)
        stream.layout = "mono"
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate, frame_size=960)
        frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
        frame.sample_rate = rate
        for f in [*resampler.resample(frame), *resampler.resample(None)]:
            container.mux(stream.encode(f))
        container.mux(stream.encode(None))
    return buf.getvalue()


# ----------------------------------------------------------------- fake Whisper
class FakeModel:
    def __init__(self, text: str = "what is the capital of france", delay: float = 0.0, fail: bool = False):
        self.text, self.delay, self.fail = text, delay, fail
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append({"samples": len(audio), **kwargs})
        if self.delay:
            time.sleep(self.delay)  # blocking on purpose: must not freeze the event loop
        if self.fail:
            raise RuntimeError("decoder exploded")
        segments = [SimpleNamespace(text=f" {self.text} ")] if self.text else []
        return iter(segments), SimpleNamespace(language="en", language_probability=0.987)


def make_client(tmp_path, model: FakeModel | None = None, factory=None, **overrides) -> tuple[TestClient, dict]:
    loads = {"count": 0}

    def default_factory(settings):
        loads["count"] += 1
        return model or FakeModel()

    settings = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "no-dist",
                        stt_model_dir=tmp_path / "models", **overrides)
    app = create_app(settings, stt_model_factory=factory or default_factory)
    return TestClient(app), loads


def post_audio(client: TestClient, data: bytes, content_type: str = "audio/wav"):
    return client.post("/api/stt/transcribe", content=data, headers={"Content-Type": content_type})


# --------------------------------------------------------------------- success
def test_transcribe_wav_success(tmp_path):
    model = FakeModel()
    client, _ = make_client(tmp_path, model)
    with client:
        resp = post_audio(client, wav_bytes(1.5))
    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "what is the capital of france"
    assert body["no_speech"] is False
    assert body["language"] == "en" and body["language_probability"] == 0.987
    assert body["duration_seconds"] == pytest.approx(1.5, abs=0.05)
    assert isinstance(body["processing_ms"], int)
    # Model received 16 kHz float samples of the right length
    assert model.calls[0]["samples"] == pytest.approx(1.5 * RATE, abs=RATE * 0.05)


def test_transcribe_webm_opus_like_a_browser(tmp_path):
    """Real MediaRecorder output format must decode (this is the main integration risk)."""
    client, _ = make_client(tmp_path)
    with client:
        resp = post_audio(client, webm_opus_bytes(1.0), "audio/webm;codecs=opus")
    assert resp.status_code == 200, resp.text
    assert resp.json()["duration_seconds"] == pytest.approx(1.0, abs=0.15)


def test_non_16k_wav_is_resampled(tmp_path):
    model = FakeModel()
    client, _ = make_client(tmp_path, model)
    with client:
        assert post_audio(client, wav_bytes(1.0, rate=44_100)).status_code == 200
    assert model.calls[0]["samples"] == pytest.approx(RATE, abs=RATE * 0.05)


def test_settings_drive_recognition_options(tmp_path):
    model = FakeModel()
    client, _ = make_client(tmp_path, model, stt_language="", stt_beam_size=2, stt_vad_filter=False)
    with client:
        post_audio(client, wav_bytes())
    call = model.calls[0]
    assert call["language"] is None  # "" = auto-detect
    assert call["beam_size"] == 2
    assert call["vad_filter"] is False


def test_default_settings_are_cpu_friendly():
    s = Settings()
    assert (s.stt_model, s.stt_device, s.stt_compute_type, s.stt_language) == ("base.en", "cpu", "int8", "en")


def test_model_loaded_once_and_lazily(tmp_path):
    client, loads = make_client(tmp_path)
    with client:
        assert client.get("/api/stt/status").json()["loaded"] is False
        assert loads["count"] == 0  # nothing loaded until first use
        post_audio(client, wav_bytes())
        post_audio(client, wav_bytes())
        assert loads["count"] == 1
        assert client.get("/api/stt/status").json()["loaded"] is True


def test_no_speech_returns_empty_text_not_error(tmp_path):
    client, _ = make_client(tmp_path, FakeModel(text=""))
    with client:
        resp = post_audio(client, wav_bytes(1.0, freq=None))
    assert resp.status_code == 200
    assert resp.json()["text"] == "" and resp.json()["no_speech"] is True


# ----------------------------------------------------------------------- status
def test_status_reports_configuration(tmp_path):
    client, _ = make_client(tmp_path, stt_model="small.en", stt_language="")
    with client:
        body = client.get("/api/stt/status").json()
    assert body["model"] == "small.en"
    assert body["device"] == "cpu" and body["compute_type"] == "int8"
    assert body["language"] == "auto"
    assert body["installed"] is True
    assert body["model_downloaded"] is False


def test_status_detects_downloaded_model(tmp_path):
    (tmp_path / "models" / "models--Systran--faster-whisper-base.en").mkdir(parents=True)
    client, _ = make_client(tmp_path)
    with client:
        assert client.get("/api/stt/status").json()["model_downloaded"] is True


# ---------------------------------------------------------- missing / invalid audio
def test_missing_audio_empty_body(tmp_path):
    client, loads = make_client(tmp_path)
    with client:
        resp = post_audio(client, b"")
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "empty_audio"
    assert loads["count"] == 0


@pytest.mark.parametrize(
    "payload,ctype",
    [
        (b"this is definitely not audio" * 50, "audio/wav"),
        (json.dumps({"audio": "nope"}).encode(), "application/json"),
        (b"\x00" * 4096, "audio/webm"),
        (wav_bytes(1.0)[:30], "audio/wav"),  # truncated header
    ],
)
def test_invalid_audio_rejected(tmp_path, payload, ctype):
    client, loads = make_client(tmp_path)
    with client:
        resp = post_audio(client, payload, ctype)
    assert resp.status_code == 415, resp.text
    assert resp.json()["error"]["code"] == "unsupported_audio"
    assert loads["count"] == 0  # never reached the model


def test_audio_too_short(tmp_path):
    client, _ = make_client(tmp_path)
    with client:
        resp = post_audio(client, wav_bytes(0.1))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "audio_too_short"


def test_audio_too_long(tmp_path):
    client, _ = make_client(tmp_path, stt_max_audio_seconds=1.0)
    with client:
        resp = post_audio(client, wav_bytes(2.0))
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "audio_too_long"


def test_upload_too_large_by_content_length(tmp_path):
    client, loads = make_client(tmp_path, stt_max_audio_bytes=1000)
    with client:
        resp = post_audio(client, wav_bytes(1.0))  # ~32 KB
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "audio_too_large"
    assert loads["count"] == 0


def test_upload_too_large_when_streamed_without_content_length(tmp_path):
    client, _ = make_client(tmp_path, stt_max_audio_bytes=1000)

    def chunks():
        for _ in range(10):
            yield b"x" * 500

    with client:
        resp = client.post("/api/stt/transcribe", content=chunks())  # chunked, no length
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "audio_too_large"


# ------------------------------------------------------------------------ errors
def test_model_load_failure_returns_503(tmp_path):
    def broken_factory(settings):
        raise OSError("no network")

    client, _ = make_client(tmp_path, factory=broken_factory)
    with client:
        resp = post_audio(client, wav_bytes())
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "stt_unavailable"
    assert "base.en" in err["message"] and "internet" in err["message"]


def test_model_load_failure_offline_mode_message(tmp_path):
    def broken_factory(settings):
        raise OSError("not cached")

    client, _ = make_client(tmp_path, factory=broken_factory, stt_local_files_only=True)
    with client:
        resp = post_audio(client, wav_bytes())
    assert resp.status_code == 503 and "offline mode" in resp.json()["error"]["message"]


def test_missing_faster_whisper_returns_503(tmp_path):
    def missing(settings):
        raise ImportError("No module named faster_whisper")

    client, _ = make_client(tmp_path, factory=missing)
    with client:
        resp = post_audio(client, wav_bytes())
    assert resp.status_code == 503
    assert "not installed" in resp.json()["error"]["message"]


def test_transcription_failure_returns_500(tmp_path):
    client, _ = make_client(tmp_path, FakeModel(fail=True))
    with client:
        resp = post_audio(client, wav_bytes())
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "transcription_failed"


def test_failed_model_load_can_recover(tmp_path):
    attempts = {"n": 0}

    def flaky(settings):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("temporary")
        return FakeModel()

    client, _ = make_client(tmp_path, factory=flaky)
    with client:
        assert post_audio(client, wav_bytes()).status_code == 503
        assert post_audio(client, wav_bytes()).status_code == 200


def test_transcript_and_audio_never_logged(tmp_path, caplog):
    secret = "my secret launch code is 12345"
    client, _ = make_client(tmp_path, FakeModel(text=secret))
    with caplog.at_level("DEBUG", logger="jarvis"), client:
        post_audio(client, wav_bytes())
    assert any("transcribed" in r.getMessage() for r in caplog.records)
    assert secret not in caplog.text


# ------------------------------------------------- integration: voice -> chat API
def test_transcript_can_be_sent_to_chat_api(tmp_path):
    """Speak -> transcript -> existing /api/chat -> Ollama receives the spoken words."""
    seen: list[dict] = []

    def ollama(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(
            200, json={"model": "qwen2.5:1.5b", "done": True,
                       "message": {"role": "assistant", "content": "Paris."}},
        )

    settings = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "m")
    app = create_app(settings, httpx.MockTransport(ollama), lambda s: FakeModel("What is the capital of France?"))
    with TestClient(app) as client:
        text = post_audio(client, wav_bytes()).json()["text"]
        reply = client.post("/api/chat", json={"messages": [{"role": "user", "content": text}]})
    assert reply.status_code == 200 and reply.json()["message"]["content"] == "Paris."
    assert seen[0]["messages"][-1] == {"role": "user", "content": "What is the capital of France?"}


# ------------------------------------------------------------------ concurrency
async def test_transcription_does_not_block_event_loop(tmp_path):
    """A 0.7 s blocking model call runs in a worker thread; other requests stay instant."""
    settings = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "m")
    app = create_app(settings, stt_model_factory=lambda s: FakeModel(delay=0.7))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            task = asyncio.create_task(
                c.post("/api/stt/transcribe", content=wav_bytes(), headers={"Content-Type": "audio/wav"})
            )
            await asyncio.sleep(0.25)  # model call is now in flight
            t0 = time.perf_counter()
            ping = await c.get("/api/ping")
            elapsed = time.perf_counter() - t0
            resp = await task
    assert ping.status_code == 200 and elapsed < 0.3
    assert resp.status_code == 200
