"""Wake-word endpoints: GET /api/wake/status and the WebSocket /api/wake/ws.

The WebSocket protocol (all audio stays on this computer):
  connect to        /api/wake/ws[?model=hey_jarvis|alexa|hey_mycroft|hey_rhasspy|custom]   (default: JARVIS_WAKE_MODEL)
  server -> client  {"type": "ready", "model", "phrase", "threshold", "sample_rate": 16000, "chunk": 1280}
  client -> server  binary frames: 16 kHz mono 16-bit little-endian PCM (any size; 1280 samples = 80 ms is ideal)
  server -> client  {"type": "wake", "score": 0.97}                      when the wake word is heard
  client -> server  {"type": "reset", "quiet_seconds": 0.7}              forget buffered audio (after a command)
  client -> server  {"type": "strict", "on": true}                       raise the bar while JARVIS is speaking
  client -> server  {"type": "ping"}  ->  {"type": "pong"}
  server -> client  {"type": "error", "error": {"code", "message"}}      then the socket closes
Only one listener is allowed at a time (a second window gets code "wake_in_use").
"""

import asyncio
import json
import logging

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect

from jarvis.core.errors import JarvisError

logger = logging.getLogger("jarvis.wake")
router = APIRouter(prefix="/wake", tags=["wake word"])

MAX_FRAME_BYTES = 64 * 1024  # 2 s of audio; real frames are 2.5 KB


_BACKGROUND: set[asyncio.Task] = set()


async def _warm_speech(state) -> None:
    # Only models that are ALREADY on disk: this must never start a download behind the user's back.
    for service, on_disk in ((state.stt, "model_downloaded"), (state.tts, "voice_downloaded")):
        try:
            if not service.status().get(on_disk):
                continue
            await asyncio.to_thread(service.warm_up)
        except Exception as exc:  # noqa: BLE001 - best effort: voice still loads on first use if this fails
            logger.info("speech warm-up skipped: %s", type(exc).__name__)


@router.get("/status")
async def wake_status(request: Request) -> dict:
    """Is the wake word available, which model/phrase, is a window listening, and the command-capture timings."""
    return request.app.state.wake.status()


def _origin_allowed(ws: WebSocket) -> bool:
    """Browsers don't apply CORS to WebSockets, so without this check ANY web page the user visits could
    open this socket. Allow only JARVIS's own origins (and non-browser clients, which send no Origin)."""
    origin = ws.headers.get("origin")
    if origin is None:
        return True
    s = ws.app.state.settings
    allowed = set(s.cors_origins) | {f"http://{h}:{s.port}" for h in (s.host, "127.0.0.1", "localhost")}
    return origin in allowed


@router.websocket("/ws")
async def wake_ws(ws: WebSocket) -> None:
    if not _origin_allowed(ws):
        logger.warning("wake socket refused: foreign origin")
        await ws.close(code=1008)
        return
    await ws.accept()
    wake = ws.app.state.wake
    requested = ws.query_params.get("model") or None  # ?model=alexa picks another wake word for this window
    try:
        session = await asyncio.to_thread(wake.open_session, requested)  # may load / download the models
    except JarvisError as exc:
        await ws.send_json({"type": "error", "error": exc.to_dict()})
        await ws.close(code=1011)
        return

    try:
        # Hands-free means a spoken command is coming: load the speech-recognition and voice models NOW, in the background,
        # so the first command doesn't wait ~5 s for them (measured: 4.5 s + 1.3 s of one-time loading). Nothing is loaded
        # unless you turn hands-free on, and a failure here can never affect listening.
        warm = asyncio.create_task(_warm_speech(ws.app.state))
        _BACKGROUND.add(warm)  # keep a reference: a task nobody holds can be garbage-collected mid-run
        warm.add_done_callback(_BACKGROUND.discard)
        await ws.send_json(
            {
                "type": "ready",
                "model": session.model_id,
                "phrase": session.phrase,
                "threshold": wake.status()["threshold"],
                "sample_rate": 16000,
                "chunk": 1280,
            }
        )
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is not None:
                if len(data) > MAX_FRAME_BYTES:
                    await ws.send_json({"type": "error", "error": {"code": "frame_too_large", "message": "Audio frame too large."}})
                    break
                try:
                    # Run inline, not in a worker thread: one 80 ms chunk is ~2.4 ms of work, far too small to
                    # justify a thread hop 12.5 times a second (measured: that hop costs more CPU than the model).
                    events = session.feed(data)
                except Exception as exc:  # a model/runtime failure: tell the client, don't crash the handler
                    logger.error("wake inference failed: %s", type(exc).__name__)
                    await ws.send_json(
                        {"type": "error", "error": {"code": "wake_failed", "message": f"Wake-word detection failed ({type(exc).__name__})."}}
                    )
                    break
                for ev in events:
                    await ws.send_json({"type": "wake", "score": ev.score})
                continue
            text = msg.get("text")
            if text is None:
                continue
            try:
                ctl = json.loads(text)
            except ValueError:
                continue
            kind = ctl.get("type") if isinstance(ctl, dict) else None
            if kind == "reset":
                try:
                    quiet = min(max(float(ctl.get("quiet_seconds", 0.7)), 0.0), 10.0)
                except (TypeError, ValueError):  # a bad value must not be able to kill the listener
                    quiet = 0.7
                await asyncio.to_thread(session.reset, quiet)
            elif kind == "strict":
                session.detector.strict = bool(ctl.get("on"))
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except RuntimeError:  # the socket was closed while we were sending
        pass
    finally:
        session.close()  # frees the single-listener slot, whatever happened
