"""Phase 4 tests: text-to-speech. The Piper voice is mocked (a fake engine that returns tones);
WAV containers, NDJSON streaming, validation and error handling are all real."""

import asyncio
import base64
import io
import json
import math
import struct
import threading
import time
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app
from jarvis.services.speech_text import CODE_NOTE, clean_for_speech
from jarvis.services.tts import VOICE_ID

RATE = 22_050


def tone(seconds: float = 0.2) -> bytes:
    n = int(RATE * seconds)
    return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / RATE))) for i in range(n))


class FakeEngine:
    """One tone chunk per sentence, like Piper. Records what it was asked to say."""

    def __init__(self, voice_id: str, delay: float = 0.0, fail_after: int | None = None):
        self.voice_id = voice_id
        self.sample_rate = RATE
        self.delay, self.fail_after = delay, fail_after
        self.calls: list[tuple[str, float]] = []
        self.active = 0
        self.max_active = 0

    def synthesize(self, text: str, speed: float):
        self.calls.append((text, speed))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            sentences = [s for s in text.replace("!", ".").replace("?", ".").split(".") if s.strip()]
            for i, _ in enumerate(sentences):
                if self.fail_after is not None and i >= self.fail_after:
                    raise RuntimeError("voice crashed")
                if self.delay:
                    time.sleep(self.delay)
                yield tone(0.2)
        finally:
            self.active -= 1


class Harness:
    def __init__(self, tmp_path, **overrides):
        self.loads: list[str] = []
        self.engines: dict[str, FakeEngine] = {}
        self.engine_kwargs = overrides.pop("engine_kwargs", {})
        self.factory_error: Exception | None = overrides.pop("factory_error", None)
        self.settings = Settings(
            data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "stt",
            tts_model_dir=tmp_path / "voices", **overrides,
        )

    def factory(self, settings, voice_id):
        self.loads.append(voice_id)
        if self.factory_error:
            raise self.factory_error
        return self.engines.setdefault(voice_id, FakeEngine(voice_id, **self.engine_kwargs))

    def client(self) -> TestClient:
        return TestClient(create_app(self.settings, tts_engine_factory=self.factory))


def parse_ndjson(text: str) -> list[dict]:
    """Parse the SSE body (`data: {json}` frames separated by blank lines)."""
    return [json.loads(f[len("data: "):]) for f in text.split("\n\n") if f.startswith("data: ")]


def wav_info(data: bytes) -> tuple[int, int, int]:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getframerate(), w.getnchannels(), w.getnframes()


# ============================================================== text cleaning
def test_markdown_is_removed():
    out = clean_for_speech("# Title\n\nSome **bold** and *italic* and `code` text.\n- one\n- two\n1. first")
    assert out == "Title. Some bold and italic and code text. one. two. first."


def test_links_urls_and_emoji():
    out = clean_for_speech("See [the docs](https://example.com/x) or https://example.com/y 🎉 now!")
    assert "https" not in out and "example.com" not in out and "🎉" not in out
    assert out.startswith("See the docs or link")


def test_code_blocks_are_replaced_by_one_note():
    text = "Here is the code:\n```python\nprint('hi')\nx = 1\n```\nAnd more:\n```js\nlet y=2\n```\nDone."
    out = clean_for_speech(text)
    assert "print" not in out and "let y" not in out
    assert out.count(CODE_NOTE) == 1
    assert out.endswith("Done.")


def test_unterminated_code_fence_is_swallowed():
    out = clean_for_speech("Look:\n```python\nprint('never closed')")
    assert "print" not in out and CODE_NOTE in out


def test_table_and_snake_case_survive():
    out = clean_for_speech("| name | age |\n|---|---|\n| Tony | 48 |\nUse my_variable_name here.")
    assert "Tony" in out and "---" not in out and "|" not in out
    assert "my_variable_name" in out  # underscores inside words are kept


def test_nothing_speakable_gives_empty():
    assert clean_for_speech("```\ncode only\n```") == CODE_NOTE
    assert clean_for_speech("---\n***\n🎉🎉") == ""
    assert clean_for_speech("   \n \n") == ""


# ================================================================= synth API
def test_synthesize_returns_valid_wav(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Good evening. How can I help you?"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    rate, channels, frames = wav_info(r.content)
    assert (rate, channels) == (RATE, 1)
    assert int(r.headers["X-Chunks"]) == 2
    # 2 sentences x (0.2 s tone + 0.12 s pause)
    assert frames / rate == pytest.approx(2 * 0.32, abs=0.02)
    assert float(r.headers["X-Audio-Duration"]) == pytest.approx(frames / rate, abs=0.01)


def test_settings_defaults_and_overrides(tmp_path):
    assert (Settings().tts_voice, Settings().tts_speed, Settings().tts_enabled) == ("en_GB-alan-medium", 1.0, True)
    h = Harness(tmp_path, tts_voice="en_US-lessac-medium", tts_speed=1.2)
    with h.client() as c:
        c.post("/api/tts/synthesize", json={"text": "Hello there."})
        c.post("/api/tts/synthesize", json={"text": "Hello there.", "voice": "en_GB-alan-medium", "speed": 0.8})
    assert h.loads == ["en_US-lessac-medium", "en_GB-alan-medium"]
    assert h.engines["en_US-lessac-medium"].calls[0][1] == 1.2  # configured default speed
    assert h.engines["en_GB-alan-medium"].calls[0][1] == 0.8  # per-request override


def test_markdown_is_cleaned_before_reaching_the_voice(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        c.post("/api/tts/synthesize", json={"text": "**Sure.** Here:\n```py\nsecret_code()\n```"})
    spoken = h.engines["en_GB-alan-medium"].calls[0][0]
    assert "secret_code" not in spoken and "*" not in spoken and CODE_NOTE in spoken


def test_voice_loaded_once_and_lazily(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        assert h.loads == []
        c.post("/api/tts/synthesize", json={"text": "One."})
        c.post("/api/tts/synthesize", json={"text": "Two."})
    assert h.loads == ["en_GB-alan-medium"]


def test_only_two_voices_stay_cached(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        for v in ("en_GB-alan-medium", "en_US-lessac-medium", "en_US-ryan-high", "en_GB-alan-medium"):
            c.post("/api/tts/synthesize", json={"text": "Hi.", "voice": v})
    # alan was evicted when ryan loaded, so it had to be loaded again
    assert h.loads == ["en_GB-alan-medium", "en_US-lessac-medium", "en_US-ryan-high", "en_GB-alan-medium"]


# ===================================================================== stream
def test_stream_yields_one_wav_per_sentence_then_done(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        r = c.post("/api/tts/stream", json={"text": "First one. Second one! Third one?"})
    assert r.status_code == 200
    # Must be SSE: browsers on some machines buffer any other content type until the response ends.
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    lines = parse_ndjson(r.text)
    chunks, done = lines[:-1], lines[-1]
    assert [c["index"] for c in chunks] == [0, 1, 2]
    for c in chunks:
        rate, channels, frames = wav_info(base64.b64decode(c["audio"]))
        assert (rate, channels) == (RATE, 1) and c["sample_rate"] == RATE
        assert c["duration"] == pytest.approx(frames / rate, abs=0.01)
    assert done["done"] is True and done["chunks"] == 3
    assert done["duration"] == pytest.approx(sum(c["duration"] for c in chunks), abs=0.01)


def test_long_text_streams_all_sentences_in_order(tmp_path):
    h = Harness(tmp_path)
    text = " ".join(f"This is sentence number {i}." for i in range(150))  # ~4.5k chars
    with h.client() as c:
        r = c.post("/api/tts/stream", json={"text": text})
    lines = parse_ndjson(r.text)
    assert lines[-1]["chunks"] == 150
    assert [x["index"] for x in lines[:-1]] == list(range(150))


def test_stream_error_before_first_chunk_is_an_http_error(tmp_path):
    h = Harness(tmp_path, factory_error=OSError("no network"))
    with h.client() as c:
        r = c.post("/api/tts/stream", json={"text": "Hello."})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "tts_unavailable"


def test_stream_error_midway_is_reported_in_band(tmp_path):
    h = Harness(tmp_path, engine_kwargs={"fail_after": 1})
    with h.client() as c:
        r = c.post("/api/tts/stream", json={"text": "One. Two. Three."})
    assert r.status_code == 200  # headers already sent when it broke
    lines = parse_ndjson(r.text)
    assert lines[0]["index"] == 0
    assert lines[-1]["error"]["code"] == "synthesis_failed"
    assert not any(x.get("done") for x in lines)


def test_synthesis_failure_on_first_sentence_returns_500(tmp_path):
    h = Harness(tmp_path, engine_kwargs={"fail_after": 0})
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hello."})
    assert r.status_code == 500 and r.json()["error"]["code"] == "synthesis_failed"


# =============================================================== validation
def test_disabled_returns_503_and_status_says_so(tmp_path):
    h = Harness(tmp_path, tts_enabled=False)
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hello."})
        s = c.get("/api/tts/status").json()
    assert r.status_code == 503 and r.json()["error"]["code"] == "tts_disabled"
    assert s["enabled"] is False
    assert h.loads == []


@pytest.mark.parametrize("text", ["🎉🎉", "---", "   "])
def test_nothing_to_speak_is_422(tmp_path, text):
    h = Harness(tmp_path)
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": text})
    assert r.status_code == 422
    assert h.loads == []


def test_missing_or_empty_text_rejected(tmp_path):
    h = Harness(tmp_path)
    with h.client() as c:
        assert c.post("/api/tts/synthesize", json={}).status_code == 422
        assert c.post("/api/tts/synthesize", json={"text": ""}).status_code == 422


def test_text_too_long_is_413(tmp_path):
    h = Harness(tmp_path, tts_max_chars=100)
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "word " * 50})
    assert r.status_code == 413 and r.json()["error"]["code"] == "text_too_long"
    assert h.loads == []


@pytest.mark.parametrize("voice", ["../../etc/passwd", "en_GB-alan", "alan-medium", "en_GB-alan-medium/../x", "x"])
def test_bad_voice_ids_rejected_before_touching_disk_or_network(tmp_path, voice):
    h = Harness(tmp_path)
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hello.", "voice": voice})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_voice"
    assert h.loads == []


def test_voice_id_pattern_accepts_real_piper_ids():
    for v in ("en_GB-alan-medium", "en_US-lessac-medium", "en_US-ryan-high", "en_GB-northern_english_male-medium"):
        assert VOICE_ID.match(v)


@pytest.mark.parametrize("speed", [0.1, 0.49, 2.01, 10])
def test_speed_bounds(tmp_path, speed):
    h = Harness(tmp_path)
    with h.client() as c:
        assert c.post("/api/tts/synthesize", json={"text": "Hi.", "speed": speed}).status_code == 422


# ============================================================ engine failures
def test_voice_load_failure_online_and_offline_messages(tmp_path):
    h = Harness(tmp_path, factory_error=OSError("x"))
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hi."})
    assert r.status_code == 503 and "internet" in r.json()["error"]["message"]
    h2 = Harness(tmp_path, factory_error=FileNotFoundError("x"), tts_local_files_only=True)
    with h2.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hi."})
    assert "offline mode" in r.json()["error"]["message"]


def test_piper_not_installed_returns_503(tmp_path):
    h = Harness(tmp_path, factory_error=ImportError("no piper"))
    with h.client() as c:
        r = c.post("/api/tts/synthesize", json={"text": "Hi."})
    assert r.status_code == 503 and "not installed" in r.json()["error"]["message"]


def test_failed_load_can_recover(tmp_path):
    h = Harness(tmp_path, factory_error=OSError("flaky"))
    with h.client() as c:
        assert c.post("/api/tts/synthesize", json={"text": "Hi."}).status_code == 503
        h.factory_error = None
        assert c.post("/api/tts/synthesize", json={"text": "Hi."}).status_code == 200


# ================================================================= status
def test_status_lists_installed_voices(tmp_path):
    h = Harness(tmp_path)
    voices = tmp_path / "voices"
    voices.mkdir()
    for v in ("en_GB-alan-medium", "en_US-lessac-medium"):
        (voices / f"{v}.onnx").write_bytes(b"x")
        (voices / f"{v}.onnx.json").write_text("{}")
    (voices / "en_US-ryan-high.onnx").write_bytes(b"x")  # no json -> incomplete, not listed
    with h.client() as c:
        s = c.get("/api/tts/status").json()
        assert s["voices"] == ["en_GB-alan-medium", "en_US-lessac-medium"]
        assert s["voice"] == "en_GB-alan-medium" and s["voice_downloaded"] is True
        assert s["loaded"] is False and s["installed"] is True and s["enabled"] is True
        c.post("/api/tts/synthesize", json={"text": "Hi."})
        s2 = c.get("/api/tts/status").json()
    assert s2["loaded"] is True and s2["sample_rate"] == RATE


def test_text_and_audio_never_logged(tmp_path, caplog):
    secret = "the secret launch code is 12345"
    h = Harness(tmp_path)
    with caplog.at_level("DEBUG", logger="jarvis"), h.client() as c:
        c.post("/api/tts/synthesize", json={"text": secret + "."})
    assert any("synthesized" in r.getMessage() for r in caplog.records)
    assert "12345" not in caplog.text and "secret launch" not in caplog.text


# ============================================================== concurrency
async def test_synthesis_does_not_block_event_loop(tmp_path):
    h = Harness(tmp_path, engine_kwargs={"delay": 0.4})
    app = create_app(h.settings, tts_engine_factory=h.factory)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            task = asyncio.create_task(c.post("/api/tts/synthesize", json={"text": "One. Two. Three."}))
            await asyncio.sleep(0.2)  # a (blocking) 0.4 s sentence is now in flight
            t0 = time.perf_counter()
            ping = await c.get("/api/ping")
            elapsed = time.perf_counter() - t0
            resp = await task
    assert ping.status_code == 200 and elapsed < 0.3
    assert resp.status_code == 200


async def test_concurrent_requests_are_serialized_on_the_engine(tmp_path):
    h = Harness(tmp_path, engine_kwargs={"delay": 0.05})
    app = create_app(h.settings, tts_engine_factory=h.factory)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            rs = await asyncio.gather(
                *[c.post("/api/tts/synthesize", json={"text": "A. B. C."}) for _ in range(4)]
            )
    assert all(r.status_code == 200 for r in rs)
    assert h.engines["en_GB-alan-medium"].max_active == 1  # never two syntheses at once


async def test_abandoned_stream_releases_the_lock(tmp_path):
    """If the client walks away mid-reply, the next request must not hang."""
    h = Harness(tmp_path)
    app = create_app(h.settings, tts_engine_factory=h.factory)
    async with app.router.lifespan_context(app):
        tts = app.state.tts
        stream = tts.stream("One. Two. Three. Four. Five.")
        await anext(stream)  # take one sentence, then abandon
        await stream.aclose()
        result = await asyncio.wait_for(tts.synthesize("Hello again."), timeout=5)
    assert result.chunks == 1
    assert h.engines["en_GB-alan-medium"].active == 0


async def test_cancel_mid_synthesis_is_clean(tmp_path):
    """Regression: a client that disconnects while a worker thread is mid-sentence must not crash
    the cleanup ('generator already executing'), and the next request must not overlap the lingering
    thread nor hang."""
    h = Harness(tmp_path, engine_kwargs={"delay": 0.3})
    app = create_app(h.settings, tts_engine_factory=h.factory)
    async with app.router.lifespan_context(app):
        tts = app.state.tts

        async def consume():
            async for _ in tts.stream("One. Two. Three. Four. Five."):
                pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.45)  # a worker thread is now inside sentence two
        task.cancel()
        with pytest.raises(asyncio.CancelledError):  # not ValueError("generator already executing")
            await task
        # The lock is only released once the lingering thread has finished its sentence...
        result = await asyncio.wait_for(tts.synthesize("Hello again."), timeout=5)
    engine = h.engines["en_GB-alan-medium"]
    assert result.chunks == 1
    assert engine.max_active == 1  # ...so the two syntheses never overlapped
    assert engine.active == 0  # and the abandoned generator was closed


# ======================================================== integration w/ chat
def test_chat_reply_can_be_spoken(tmp_path):
    """Chat answer -> /api/tts/stream: the voice receives exactly the (cleaned) reply text."""

    def ollama(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
        return httpx.Response(200, json={"model": "qwen2.5:1.5b", "done": True,
                                         "message": {"role": "assistant", "content": "The capital of France is **Paris**."}})

    h = Harness(tmp_path)
    app = create_app(h.settings, httpx.MockTransport(ollama), tts_engine_factory=h.factory)
    with TestClient(app) as c:
        reply = c.post("/api/chat", json={"messages": [{"role": "user", "content": "Capital of France?"}]}).json()
        speech = c.post("/api/tts/stream", json={"text": reply["message"]["content"]})
    assert speech.status_code == 200 and parse_ndjson(speech.text)[-1]["done"] is True
    assert h.engines["en_GB-alan-medium"].calls[0][0] == "The capital of France is Paris."


# ================================================== real Piper (skipped if absent)
REAL_VOICE = Settings().tts_model_dir / "en_GB-alan-medium.onnx"


@pytest.mark.skipif(not REAL_VOICE.exists(), reason="Piper voice not downloaded")
def test_real_piper_voice_produces_speech(tmp_path):
    settings = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "s")
    with TestClient(create_app(settings)) as c:
        r = c.post("/api/tts/synthesize", json={"text": "Good evening. How can I help you today?"})
    assert r.status_code == 200
    rate, channels, frames = wav_info(r.content)
    assert rate == 22050 and channels == 1
    assert 2.0 < frames / rate < 8.0  # plausible duration for ~40 characters
    with wave.open(io.BytesIO(r.content), "rb") as w:
        samples = struct.unpack(f"<{w.getnframes()}h", w.readframes(w.getnframes()))
    assert max(abs(s) for s in samples) > 3000  # actually audible, not silence
