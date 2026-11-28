"""Phase 2 tests: chat API against a mocked Ollama (no real model needed)."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app

MODEL = "qwen2.5:1.5b"
FINAL_COUNTERS = {
    "total_duration": 2_000_000_000,
    "load_duration": 500_000_000,
    "prompt_eval_count": 20,
    "eval_count": 10,
    "eval_duration": 1_000_000_000,
}


def make_settings(tmp_path, **overrides) -> Settings:
    return Settings(data_dir=tmp_path, frontend_dist=tmp_path / "no-dist", **overrides)


def fake_ollama(calls: list | None = None, models: tuple = (MODEL,), reply: str = "Hello, sir."):
    """Mocked Ollama: /api/tags lists `models`; /api/chat records requests and answers."""
    calls = calls if calls is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in models]})
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        calls.append(body)
        if body["stream"]:
            words = reply.split(" ")
            lines = [
                {"model": MODEL, "message": {"role": "assistant", "content": w + " "}, "done": False}
                for w in words
            ]
            lines.append(
                {"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True, **FINAL_COUNTERS}
            )
            return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "message": {"role": "assistant", "content": reply},
                "done": True,
                **FINAL_COUNTERS,
            },
        )

    return handler


def client_for(tmp_path, handler, **overrides) -> TestClient:
    app = create_app(make_settings(tmp_path, **overrides), httpx.MockTransport(handler))
    return TestClient(app)


def user(text: str) -> dict:
    return {"role": "user", "content": text}


def parse_sse(text: str) -> list[dict]:
    return [json.loads(b[len("data: "):]) for b in text.split("\n\n") if b.startswith("data: ")]


# ----------------------------------------------------------------- success paths
def test_chat_success(tmp_path):
    calls: list = []
    with client_for(tmp_path, fake_ollama(calls)) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["message"] == {"role": "assistant", "content": "Hello, sir."}
    assert body["model"] == MODEL
    assert body["stats"]["completion_tokens"] == 10
    assert body["stats"]["tokens_per_second"] == 10.0
    assert body["stats"]["total_ms"] == 2000

    sent = calls[0]
    assert sent["model"] == MODEL  # from settings
    assert sent["stream"] is False
    assert sent["messages"][0]["role"] == "system"  # JARVIS system prompt prepended
    assert "JARVIS" in sent["messages"][0]["content"]
    assert sent["options"]["num_ctx"] == 4096


def test_conversation_context_forwarded_in_order(tmp_path):
    calls: list = []
    history = [
        user("My name is Tony."),
        {"role": "assistant", "content": "Nice to meet you, Tony."},
        user("What is my name?"),
    ]
    with client_for(tmp_path, fake_ollama(calls)) as client:
        assert client.post("/api/chat", json={"messages": history}).status_code == 200
    sent = calls[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert [m["content"] for m in sent[1:]] == [m["content"] for m in history]


def test_model_url_and_options_come_from_settings(tmp_path):
    calls: list = []
    with client_for(
        tmp_path,
        fake_ollama(calls, models=("other:1b",)),
        ollama_model="other:1b",
        system_prompt="Custom prompt.",
        chat_max_tokens=77,
    ) as client:
        client.post("/api/chat", json={"messages": [user("Hi")], "temperature": 0.1})
    assert calls[0]["model"] == "other:1b"
    assert calls[0]["messages"][0]["content"].startswith("Custom prompt.")  # followed by the capability rules and the date
    assert calls[0]["options"]["num_predict"] == 77
    assert calls[0]["options"]["temperature"] == 0.1


def test_stream_success(tmp_path):
    calls: list = []
    with client_for(tmp_path, fake_ollama(calls, reply="one two three")) as client:
        resp = client.post("/api/chat/stream", json={"messages": [user("Count")]})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    deltas = [e["content"] for e in events if e["type"] == "delta"]
    assert "".join(deltas).strip() == "one two three"
    assert events[-1]["type"] == "done"
    assert events[-1]["stats"]["completion_tokens"] == 10
    assert calls[0]["stream"] is True


# --------------------------------------------------------------- status / health
def test_chat_status_model_available(tmp_path):
    with client_for(tmp_path, fake_ollama()) as client:
        body = client.get("/api/chat/status").json()
    assert body["ok"] is True
    assert body["model"] == MODEL
    assert body["model_available"] is True


def test_chat_status_model_missing(tmp_path):
    with client_for(tmp_path, fake_ollama(models=("nomic-embed-text:latest",))) as client:
        body = client.get("/api/chat/status").json()
    assert body["ok"] is True
    assert body["model_available"] is False


def test_bare_model_name_matches_latest_tag(tmp_path):
    with client_for(tmp_path, fake_ollama(models=("llama3:latest",)), ollama_model="llama3") as client:
        assert client.get("/api/chat/status").json()["model_available"] is True


def test_health_ok_with_model_and_degraded_without(tmp_path):
    with client_for(tmp_path, fake_ollama()) as client:
        assert client.get("/api/health").json()["status"] == "ok"
    with client_for(tmp_path, fake_ollama(models=("x:1",))) as client:
        body = client.get("/api/health").json()
    assert body["status"] == "degraded"
    assert body["ollama"]["model_available"] is False


# ------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "payload",
    [
        {},  # missing messages
        {"messages": []},  # empty
        {"messages": [{"role": "user", "content": "   "}]},  # blank content
        {"messages": [{"role": "system", "content": "hack"}]},  # clients may not set system role
        {"messages": [{"role": "user", "content": "hi"}], "temperature": 5},  # out of range
    ],
)
def test_schema_validation_rejected(tmp_path, payload):
    with client_for(tmp_path, fake_ollama()) as client:
        assert client.post("/api/chat", json=payload).status_code == 422


def test_last_message_must_be_user(tmp_path):
    calls: list = []
    with client_for(tmp_path, fake_ollama(calls)) as client:
        resp = client.post(
            "/api/chat", json={"messages": [user("hi"), {"role": "assistant", "content": "yo"}]}
        )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_request"
    assert calls == []  # never reached Ollama


def test_configured_limits_enforced(tmp_path):
    with client_for(tmp_path, fake_ollama(), chat_max_message_chars=10, chat_max_messages=2) as client:
        too_long = client.post("/api/chat", json={"messages": [user("x" * 11)]})
        too_many = client.post(
            "/api/chat",
            json={"messages": [user("a"), {"role": "assistant", "content": "b"}, user("c")]},
        )
    assert too_long.status_code == 422 and "too long" in too_long.json()["error"]["message"]
    assert too_many.status_code == 422 and "Too many" in too_many.json()["error"]["message"]


def test_stream_validation_error_is_http_error(tmp_path):
    with client_for(tmp_path, fake_ollama()) as client:
        resp = client.post(
            "/api/chat/stream", json={"messages": [{"role": "assistant", "content": "x"}]}
        )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_request"


# ----------------------------------------------------------------------- errors
def raising(exc_type):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type("boom", request=request)

    return handler


def test_ollama_unavailable_returns_503(tmp_path):
    with client_for(tmp_path, raising(httpx.ConnectError)) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "ollama_unavailable"
    assert "Is it running" in resp.json()["error"]["message"]


def test_ollama_timeout_returns_504(tmp_path):
    with client_for(tmp_path, raising(httpx.ReadTimeout)) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 504
    assert resp.json()["error"]["code"] == "ollama_timeout"


def test_connection_dropped_returns_503(tmp_path):
    with client_for(tmp_path, raising(httpx.RemoteProtocolError)) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 503


def test_model_not_found_returns_404(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404, json={"error": f"model '{MODEL}' not found"})

    with client_for(tmp_path, handler) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "model_not_found"
    assert f"ollama pull {MODEL}" in err["message"]


def test_ollama_server_error_returns_502(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(500, json={"error": "out of memory"})

    with client_for(tmp_path, handler) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "ollama_error"


def test_malformed_ollama_response_returns_502(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(200, content=b"not json")

    with client_for(tmp_path, handler) as client:
        resp = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert resp.status_code == 502


def test_stream_connection_error_before_start_is_http_error(tmp_path):
    with client_for(tmp_path, raising(httpx.ConnectError)) as client:
        resp = client.post("/api/chat/stream", json={"messages": [user("Hi")]})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "ollama_unavailable"


def test_stream_error_mid_stream_is_reported_in_band(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        lines = [
            {"model": MODEL, "message": {"role": "assistant", "content": "Par"}, "done": False},
            {"error": "llama runner crashed"},
        ]
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    with client_for(tmp_path, handler) as client:
        resp = client.post("/api/chat/stream", json={"messages": [user("Hi")]})
    assert resp.status_code == 200  # headers were already sent
    events = parse_sse(resp.text)
    assert events[0] == {"type": "delta", "content": "Par"}
    assert events[-1]["type"] == "error"
    assert events[-1]["error"]["code"] == "ollama_error"


def test_status_when_ollama_down_does_not_raise(tmp_path):
    with client_for(tmp_path, raising(httpx.ConnectError)) as client:
        resp = client.get("/api/chat/status")
        health = client.get("/api/health").json()
    assert resp.status_code == 200
    assert resp.json()["ok"] is False and resp.json()["model_available"] is False
    assert health["status"] == "degraded"  # backend still healthy, Ollama is not


def test_message_content_never_logged(tmp_path, caplog):
    secret = "my-secret-passphrase-12345"
    with caplog.at_level("DEBUG", logger="jarvis"), client_for(tmp_path, fake_ollama()) as client:
        client.post("/api/chat", json={"messages": [user(secret)]})
    assert any("chat done" in r.getMessage() for r in caplog.records)
    assert secret not in caplog.text


# ------------------------------------------------------------------ concurrency
async def test_slow_chat_does_not_block_event_loop(tmp_path):
    """While a (mock) 0.6 s generation is in flight, other requests are served immediately."""

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": MODEL}]})
        await asyncio.sleep(0.6)
        return httpx.Response(
            200,
            json={"model": MODEL, "message": {"role": "assistant", "content": "slow"}, "done": True},
        )

    app = create_app(make_settings(tmp_path), httpx.MockTransport(slow_handler))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            chat_task = asyncio.create_task(c.post("/api/chat", json={"messages": [user("Hi")]}))
            await asyncio.sleep(0.1)  # chat request is now waiting on "Ollama"
            t0 = time.perf_counter()
            ping = await c.get("/api/ping")
            ping_elapsed = time.perf_counter() - t0
            chat_resp = await chat_task
    assert ping.status_code == 200 and ping_elapsed < 0.3
    assert chat_resp.status_code == 200 and chat_resp.json()["message"]["content"] == "slow"


def test_status_probes_are_shared_for_a_moment_so_a_down_ollama_is_not_hammered(tmp_path):
    probes = []

    def handler(request: httpx.Request) -> httpx.Response:
        probes.append(request.url.path)
        raise httpx.ConnectError("refused")

    with client_for(tmp_path, handler) as client:
        probes.clear()  # the startup probe is not what we are measuring
        client.app.state.ollama._status_cache = None
        first = client.get("/api/chat/status").json()
        second = client.get("/api/health").json()["ollama"]
        third = client.get("/api/chat/status").json()
    assert first["ok"] is False and second["ok"] is False and third["ok"] is False
    assert probes == ["/api/tags"]  # three status calls, ONE probe
