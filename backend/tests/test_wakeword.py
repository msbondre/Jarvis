"""Phase 6 tests: wake word. The ONNX models are faked (score = how loud the last 80 ms chunk was) so the
streaming logic, detector, WebSocket protocol and safety rules are tested deterministically; one test at the
end runs the REAL models on real synthesized speech when they are installed."""

import http.server
import io
import logging
import threading
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from jarvis.core.config import Settings
from jarvis.main import create_app
from jarvis.services.wakeword import CHUNK, WARMUP_FRAMES, WakeDetector, WakeStream, WakeWord, _download

LOUD, QUIET = 20000, 100


def pcm(amp: int, chunks: int = 1) -> bytes:
    """`chunks` x 80 ms of constant-amplitude 'audio' as 16-bit little-endian PCM."""
    return np.full(CHUNK * chunks, amp, dtype="<i2").tobytes()


class FakeModels:
    """Stands in for the three ONNX models: the 'score' is 1.0 when the latest 80 ms chunk is loud."""

    frames = 16

    def melspec(self, p):
        rows = max(1, (len(p) - 400) // 160 + 1)  # like the real mel model: ~1 row per 10 ms
        return np.full((rows, 32), float(np.abs(p[-CHUNK:]).max()), np.float32)

    def embed(self, windows):
        return np.repeat(windows[:, -1, 0:1], 96, axis=1).astype(np.float32)

    def score(self, features):
        return 1.0 if features[-1, 0] > 10000 else 0.0


def make(tmp_path, factory=lambda s, m: FakeModels(), **settings) -> TestClient:
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "stt",
                 tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake", **settings)
    return TestClient(create_app(s, wake_models_factory=factory))


def settle(ws, frames: list[bytes]) -> list[dict]:
    """Send frames, then a ping; return every message that arrived before the pong (i.e. the events)."""
    for f in frames:
        ws.send_bytes(f)
    ws.send_json({"type": "ping"})
    out = []
    while True:
        m = ws.receive_json()
        if m["type"] == "pong":
            return out
        out.append(m)


def warmed(ws) -> None:
    settle(ws, [pcm(QUIET)] * (WARMUP_FRAMES + 2))


# ================================================================== config
def test_defaults_are_safe_and_documented():
    s = Settings()
    assert (s.wake_model, s.wake_threshold, s.wake_patience) == ("hey_jarvis", 0.5, 1)
    assert s.wake_ack == "chime" and s.wake_barge_in is False
    assert s.wake_strict_threshold > s.wake_threshold  # speaking => a higher bar


@pytest.mark.parametrize("bad", [{"wake_threshold": 0.0}, {"wake_threshold": 1.5}, {"wake_patience": 0}, {"wake_cooldown_seconds": -1}])
def test_settings_are_validated(bad):
    with pytest.raises(ValidationError):
        Settings(**bad)


# ============================================================ stream (chunking)
def test_stream_chunks_into_80ms_and_keeps_the_remainder():
    st = WakeStream(FakeModels())
    assert st.feed(np.zeros(1000, np.int16)) == []  # not a whole chunk yet
    assert len(st.feed(np.zeros(280, np.int16))) == 1  # 1000 + 280 = one chunk
    assert len(st.feed(np.zeros(CHUNK * 3 + 7, np.int16))) == 3  # 7 samples stay pending
    assert len(st.feed(np.zeros(CHUNK - 7, np.int16))) == 1  # ...and complete the next one


def test_first_predictions_are_zeroed_while_buffers_fill():
    st = WakeStream(FakeModels())
    scores = st.feed(np.full(CHUNK * (WARMUP_FRAMES + 3), LOUD, np.int16))
    assert scores[:WARMUP_FRAMES] == [0.0] * WARMUP_FRAMES  # like the reference implementation
    assert all(s == 1.0 for s in scores[WARMUP_FRAMES:])


def test_stream_reset_forgets_everything():
    st = WakeStream(FakeModels())
    st.feed(np.zeros(500, np.int16))
    st.feed(np.full(CHUNK * 8, LOUD, np.int16))
    st.reset()
    assert st.feed(np.full(CHUNK * 3, LOUD, np.int16)) == [0.0, 0.0, 0.0]  # back in warm-up, pending cleared


# ================================================================ detector
class Scripted:
    """A fake stream that yields prepared scores, one per feed() call."""

    def __init__(self, scores):
        self.scores, self.resets = list(scores), 0

    def feed(self, _):
        return [self.scores.pop(0)]

    def reset(self):
        self.resets += 1


def run(det, n):
    return [e for _ in range(n) for e in det.feed(np.zeros(1))[1]]


def test_detector_threshold_and_cooldown():
    det = WakeDetector(Scripted([0.1, 0.9, 0.95, 0.99, 0.2, 0.9, 0.9, 0.9, 0.9]), 0.5, 0.85, 1, cooldown_seconds=0.24)  # 3 frames
    events = run(det, 9)
    # Frames are numbered from 1. 0.9 at frame 2 fires; frames 3-5 (0.95, 0.99, 0.2) are the 3-frame cooldown,
    # so the loud 0.95 and 0.99 cannot fire again; 0.9 at frame 6 fires a second time.
    assert [e.frame for e in events] == [2, 6]


def test_detector_patience_needs_consecutive_frames():
    det = WakeDetector(Scripted([0.9, 0.1, 0.9, 0.9, 0.9]), 0.5, 0.85, 2, cooldown_seconds=0)
    assert [e.frame for e in run(det, 5)] == [4]  # a single loud frame is ignored; two in a row fire


def test_strict_mode_raises_the_bar():
    det = WakeDetector(Scripted([0.7, 0.7, 0.9]), 0.5, 0.85, 1, cooldown_seconds=0)
    det.strict = True
    assert [e.frame for e in run(det, 3)] == [3]  # 0.7 passes the normal bar but not the strict one


def test_reset_clears_state_and_adds_quiet_time():
    s = Scripted([0.9, 0.9, 0.9, 0.9, 0.9, 0.9])
    det = WakeDetector(s, 0.5, 0.85, 1, cooldown_seconds=0.08)  # 1 frame cooldown
    det.feed(np.zeros(1))
    det.reset(quiet_seconds=0.24)  # 3 frames of enforced quiet
    assert s.resets == 1
    assert [e.frame for e in run(det, 5)] == [5]  # frames 2,3,4 suppressed; 5 fires


# ==================================================================== API
def test_status_reports_configuration(tmp_path):
    with make(tmp_path, wake_model="alexa", wake_threshold=0.6) as c:
        s = c.get("/api/wake/status").json()
    assert s["enabled"] is True and s["model"] == "alexa" and s["phrase"] == "Alexa" and s["threshold"] == 0.6
    assert s["loaded"] is False and s["in_use"] is False  # nothing loaded or listening until a window asks
    assert s["listen_timeout_seconds"] == 6.0 and s["silence_seconds"] == 1.2 and s["ack"] == "chime"
    assert {m["id"]: m["phrase"] for m in s["models"]} == {
        "alexa": "Alexa", "hey_jarvis": "Hey Jarvis", "hey_mycroft": "Hey Mycroft", "hey_rhasspy": "Hey Rhasspy"}
    assert all(m["downloaded"] is False for m in s["models"])  # empty model dir in this test


def test_custom_model_phrase(tmp_path):
    with make(tmp_path, wake_model_path=tmp_path / "computer_v1.onnx", wake_phrase="Computer") as c:
        s = c.get("/api/wake/status").json()
    assert s["model"] == "custom" and s["phrase"] == "Computer"
    assert "custom" in [m["id"] for m in s["models"]]


def test_a_window_can_pick_another_wake_word(tmp_path):
    asked = []
    with make(tmp_path, factory=lambda s, m: asked.append(m) or FakeModels()) as c:
        with c.websocket_connect("/api/wake/ws?model=alexa") as ws:
            assert ws.receive_json()["phrase"] == "Alexa"
        with c.websocket_connect("/api/wake/ws") as ws:  # no ?model= -> the configured default
            assert ws.receive_json()["phrase"] == "Hey Jarvis"
        with c.websocket_connect("/api/wake/ws?model=alexa") as ws:
            ws.receive_json()
    assert asked == ["alexa", "hey_jarvis", "alexa"]  # only one model is kept in memory at a time


@pytest.mark.parametrize("bad", ["../../etc/passwd", "hey_siri", "custom"])
def test_unknown_or_unconfigured_model_requests_are_refused(tmp_path, bad):
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", wake_model_dir=tmp_path / "w")
    with TestClient(create_app(s)) as c, c.websocket_connect(f"/api/wake/ws?model={bad}") as ws:
        err = ws.receive_json()["error"]
    assert err["code"] == "wake_unavailable"


def test_nothing_loads_until_someone_connects(tmp_path):
    loads = []
    with make(tmp_path, factory=lambda s, m: loads.append(1) or FakeModels()) as c:
        c.get("/api/wake/status")
        assert loads == []
        with c.websocket_connect("/api/wake/ws") as ws:
            ws.receive_json()
        assert loads == [1]


# ============================================================= websocket
def test_websocket_detects_the_wake_word(tmp_path):
    with make(tmp_path) as c, c.websocket_connect("/api/wake/ws") as ws:
        ready = ws.receive_json()
        assert ready == {"type": "ready", "model": "hey_jarvis", "phrase": "Hey Jarvis", "threshold": 0.5, "sample_rate": 16000, "chunk": 1280}
        warmed(ws)
        assert settle(ws, [pcm(QUIET)] * 5) == []  # background noise: nothing
        events = settle(ws, [pcm(LOUD)])
        assert [e["type"] for e in events] == ["wake"] and events[0]["score"] == 1.0


def test_cooldown_prevents_double_triggers(tmp_path):
    with make(tmp_path, wake_cooldown_seconds=2.0) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        warmed(ws)
        assert len(settle(ws, [pcm(LOUD)] * 10)) == 1  # 10 loud frames in a row = one wake, not ten


def test_reset_message_suppresses_the_stale_phrase(tmp_path):
    with make(tmp_path, wake_cooldown_seconds=0.08) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        warmed(ws)
        assert len(settle(ws, [pcm(LOUD)])) == 1
        ws.send_json({"type": "reset", "quiet_seconds": 0.0})
        # after a reset the buffers are cold again, so loud audio stays in warm-up and cannot re-trigger at once
        assert settle(ws, [pcm(LOUD)] * WARMUP_FRAMES) == []


def test_strict_message_raises_the_bar(tmp_path):
    class Half(FakeModels):
        def score(self, features):  # a constant 0.7 for loud audio
            return 0.7 if features[-1, 0] > 10000 else 0.0

    with make(tmp_path, factory=lambda s, m: Half(), wake_cooldown_seconds=0) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        warmed(ws)
        ws.send_json({"type": "strict", "on": True})
        assert settle(ws, [pcm(LOUD)] * 3) == []  # 0.7 < strict 0.85
        ws.send_json({"type": "strict", "on": False})
        assert len(settle(ws, [pcm(LOUD)])) >= 1


def test_odd_sized_and_tiny_frames_are_tolerated(tmp_path):
    with make(tmp_path) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        assert settle(ws, [b"\x00", b"", b"\x01\x02\x03", pcm(QUIET)[:-1]]) == []  # no crash, no event


def test_garbage_control_messages_are_ignored(tmp_path):
    with make(tmp_path) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        for junk in ("not json", "[]", '{"type": "dance"}', '{"type": "reset", "quiet_seconds": "abc"}'):
            ws.send_text(junk)
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_oversized_frame_closes_with_an_error(tmp_path):
    with make(tmp_path) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        ws.send_bytes(b"\x00" * (64 * 1024 + 2))
        assert ws.receive_json()["error"]["code"] == "frame_too_large"


# ----------------------------------------------------- one listener at a time
def test_second_window_is_refused_until_the_first_leaves(tmp_path):
    with make(tmp_path) as c:
        with c.websocket_connect("/api/wake/ws") as first:
            assert first.receive_json()["type"] == "ready"
            assert c.get("/api/wake/status").json()["in_use"] is True
            with c.websocket_connect("/api/wake/ws") as second:
                msg = second.receive_json()
                assert msg["type"] == "error" and msg["error"]["code"] == "wake_in_use"
        # first closed -> slot is free again
        with c.websocket_connect("/api/wake/ws") as third:
            assert third.receive_json()["type"] == "ready"
        assert c.get("/api/wake/status").json()["in_use"] is False


def test_slot_is_released_when_the_session_ends_abnormally(tmp_path):
    """Oversized frame, or the model crashing mid-stream: the client gets an error and the slot is freed."""

    class Crashy(FakeModels):
        calls = 0

        def score(self, features):
            Crashy.calls += 1
            if Crashy.calls > WARMUP_FRAMES + 2:
                raise RuntimeError("onnx exploded")
            return 0.0

    with make(tmp_path, factory=lambda s, m: Crashy()) as c:
        with c.websocket_connect("/api/wake/ws") as ws:
            ws.receive_json()
            for _ in range(WARMUP_FRAMES + 6):
                ws.send_bytes(pcm(QUIET))
                ws.send_json({"type": "ping"})
                m = ws.receive_json()  # either the crash report or the pong
                if m["type"] == "error":
                    assert m["error"]["code"] == "wake_failed" and "RuntimeError" in m["error"]["message"]
                    break
            else:
                pytest.fail("the model crash was never reported")
        assert c.get("/api/wake/status").json()["in_use"] is False  # slot freed
        Crashy.calls = -10**6  # healthy again
        with c.websocket_connect("/api/wake/ws") as ws:
            assert ws.receive_json()["type"] == "ready"


# ----------------------------------------------------------------- failures
def test_disabled_feature_refuses_to_listen(tmp_path):
    with make(tmp_path, wake_enabled=False) as c, c.websocket_connect("/api/wake/ws") as ws:
        assert ws.receive_json()["error"]["code"] == "wake_disabled"


def test_model_failure_is_reported_clearly_and_not_stuck(tmp_path):
    attempts = []

    def factory(s, m):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("no network")
        return FakeModels()

    with make(tmp_path, factory=factory) as c:
        with c.websocket_connect("/api/wake/ws") as ws:
            err = ws.receive_json()["error"]
        assert err["code"] == "wake_unavailable" and "internet" in err["message"] and "hey_jarvis" in err["message"]
        with c.websocket_connect("/api/wake/ws") as ws:  # the failure didn't leak the slot, and it can recover
            assert ws.receive_json()["type"] == "ready"


def test_offline_mode_message(tmp_path):
    # real factory + empty model dir + offline => a clear message instead of a download
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", wake_model_dir=tmp_path / "empty", wake_local_files_only=True)
    c = TestClient(create_app(s))
    with c, c.websocket_connect("/api/wake/ws") as ws:
        err = ws.receive_json()["error"]
    assert err["code"] == "wake_unavailable" and "offline mode" in err["message"]
    assert not (tmp_path / "empty").exists() or not any((tmp_path / "empty").iterdir())  # nothing downloaded


# ------------------------------------------------------------------ security
def test_foreign_websites_cannot_open_the_socket(tmp_path):
    with make(tmp_path) as c:
        with pytest.raises(WebSocketDisconnect), c.websocket_connect("/api/wake/ws", headers={"origin": "https://evil.example"}):
            pass
        assert c.get("/api/wake/status").json()["in_use"] is False  # and it did not take the slot


@pytest.mark.parametrize("origin", ["http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:8000"])
def test_jarvis_own_origins_are_allowed(tmp_path, origin):
    with make(tmp_path) as c, c.websocket_connect("/api/wake/ws", headers={"origin": origin}) as ws:
        assert ws.receive_json()["type"] == "ready"


# ------------------------------------------------------------------ privacy
def test_no_audio_is_written_or_logged(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger="jarvis"), make(tmp_path) as c, c.websocket_connect("/api/wake/ws") as ws:
        ws.receive_json()
        warmed(ws)
        settle(ws, [pcm(LOUD)] * 3)
    leaked = [p for p in tmp_path.rglob("*") if p.suffix in {".wav", ".raw", ".pcm", ".webm", ".ogg", ".mp3"}]
    assert leaked == []
    assert "wake session opened" in caplog.text and "wake session closed" in caplog.text
    assert "20000" not in caplog.text and "\\x20" not in caplog.text  # no sample data in logs


# ===================================================================== download
class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def test_download_is_atomic_and_leaves_no_partial_file(tmp_path):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "model.onnx").write_bytes(b"x" * 200_000)
    handler = lambda *a, **k: _Quiet(*a, directory=str(src), **k)  # noqa: E731
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        dest = tmp_path / "out" / "model.onnx"
        _download(f"http://127.0.0.1:{srv.server_address[1]}/model.onnx", dest)
        assert dest.read_bytes() == b"x" * 200_000
        assert not list(dest.parent.glob("*.part"))
        with pytest.raises(Exception):
            _download(f"http://127.0.0.1:{srv.server_address[1]}/missing.onnx", tmp_path / "out" / "missing.onnx")
        assert not (tmp_path / "out" / "missing.onnx").exists() and not list((tmp_path / "out").glob("*.part"))
    finally:
        srv.shutdown()


def test_loader_downloads_only_what_is_missing(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr("jarvis.services.wakeword._download", lambda url, dest: got.append(dest.name) or dest.write_bytes(b"x"))
    monkeypatch.setattr("jarvis.services.wakeword.WakeModels", lambda *p: FakeModels())
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", wake_model_dir=tmp_path / "w")
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "melspectrogram.onnx").write_bytes(b"already here")
    WakeWord(s)._load_models(s, "hey_jarvis")
    assert sorted(got) == ["embedding_model.onnx", "hey_jarvis_v0.1.onnx"]


def test_unknown_model_name_is_a_clear_error(tmp_path):
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", wake_model="hey_siri", wake_model_dir=tmp_path / "w")
    with TestClient(create_app(s)) as c, c.websocket_connect("/api/wake/ws") as ws:
        err = ws.receive_json()["error"]
    assert err["code"] == "wake_unavailable" and "unknown wake model" in err["message"]


# ============================================== REAL models on real speech
_REAL = Settings().wake_model_dir
_VOICE = Settings().tts_model_dir / "en_GB-alan-medium.onnx"
_have_real = all((_REAL / f).exists() for f in ("melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx")) and _VOICE.exists()


def _say(text: str) -> np.ndarray:
    """Real Piper speech, resampled 22.05 kHz -> 16 kHz, with lead/tail silence."""
    from piper import PiperVoice

    v = PiperVoice.load(_VOICE)
    x = np.concatenate([np.frombuffer(c.audio_int16_bytes, dtype="<i2") for c in v.synthesize(text)]).astype(np.float32)
    x = np.interp(np.linspace(0, len(x) - 1, int(len(x) * 16000 / v.config.sample_rate)), np.arange(len(x)), x)
    return np.concatenate([np.zeros(16000), x, np.zeros(16000)]).astype("<i2")


@pytest.mark.skipif(not _have_real, reason="wake-word models or Piper voice not downloaded")
def test_real_models_hear_hey_jarvis_but_not_other_things():
    from jarvis.services.wakeword import WakeModels

    models = WakeModels(_REAL / "melspectrogram.onnx", _REAL / "embedding_model.onnx", _REAL / "hey_jarvis_v0.1.onnx")

    def triggers(audio: np.ndarray) -> int:
        det = WakeDetector(WakeStream(models), 0.5, 0.85, 1, 2.0)
        return sum(len(det.feed(audio[i : i + CHUNK])[1]) for i in range(0, len(audio) - CHUNK + 1, CHUNK))

    assert triggers(_say("Hey Jarvis.")) == 1
    assert triggers(_say("What is the capital of France?")) == 0
    assert triggers(_say("Hello there, how are you doing today?")) == 0
    assert triggers(np.zeros(16000 * 5, "<i2")) == 0
    assert triggers(np.random.default_rng(1).normal(0, 3000, 16000 * 5).astype("<i2")) == 0  # loud white noise


# ----------------------------------------------------------------- the speech models are prepared when hands-free starts
def _speech_app(tmp_path, stt_factory, tts_factory, downloaded=True):
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", stt_model_dir=tmp_path / "stt", tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake")
    if downloaded:  # what a real one-time download leaves on disk
        (s.stt_model_dir / f"models--Systran--faster-whisper-{s.stt_model}").mkdir(parents=True)
        s.tts_model_dir.mkdir(parents=True)
        (s.tts_model_dir / f"{s.tts_voice}.onnx").write_bytes(b"x")
        (s.tts_model_dir / f"{s.tts_voice}.onnx.json").write_text("{}")
    return create_app(s, stt_model_factory=stt_factory, tts_engine_factory=tts_factory, wake_models_factory=lambda st, m: FakeModels())


def test_hands_free_prepares_speech_recognition_and_voice_in_the_background(tmp_path):
    import time as _time

    from test_stt import FakeModel
    from test_tts import FakeEngine

    stt_loads, tts_loads = [], []
    app = _speech_app(tmp_path, lambda st: stt_loads.append(1) or FakeModel(), lambda st, v: tts_loads.append(v) or FakeEngine(v))
    with TestClient(app) as c:
        assert not c.app.state.stt.status()["loaded"] and stt_loads == [] and tts_loads == []  # a plain startup loads nothing
        with c.websocket_connect("/api/wake/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            for _ in range(60):
                if stt_loads and tts_loads:
                    break
                _time.sleep(0.05)
            assert stt_loads == [1] and len(tts_loads) == 1  # the user is about to speak: both models are loading now
            assert c.app.state.stt.status()["loaded"]
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}  # and listening works normally meanwhile


def test_hands_free_never_starts_a_download_to_prepare_speech(tmp_path):
    import time as _time

    from test_stt import FakeModel
    from test_tts import FakeEngine

    stt_loads, tts_loads = [], []
    app = _speech_app(tmp_path, lambda st: stt_loads.append(1) or FakeModel(), lambda st, v: tts_loads.append(v) or FakeEngine(v), downloaded=False)
    with TestClient(app) as c, c.websocket_connect("/api/wake/ws") as ws:
        assert ws.receive_json()["type"] == "ready"
        _time.sleep(0.5)
        assert stt_loads == [] and tts_loads == []  # models not on disk: nothing is fetched or loaded behind the user's back
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_a_failing_speech_loader_never_breaks_listening(tmp_path):
    from test_tts import FakeEngine

    def broken(settings):
        raise RuntimeError("model file is damaged")

    app = _speech_app(tmp_path, broken, lambda st, v: FakeEngine(v))
    with TestClient(app) as c, c.websocket_connect("/api/wake/ws") as ws:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}  # the wake-word session is unaffected


def test_model_downloads_refuse_plain_http_to_the_internet(tmp_path):
    for bad in ("http://example.com/m.onnx", "ftp://example.com/m.onnx", "file:///C:/Windows/win.ini"):
        with pytest.raises(ValueError, match="https"):
            _download(bad, tmp_path / "m.onnx")
    assert not (tmp_path / "m.onnx").exists()
