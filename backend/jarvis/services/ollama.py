"""Async Ollama service: status checks, chat and streaming chat.

All I/O goes through one shared httpx.AsyncClient (non-blocking). Every failure is mapped to a
JarvisError subclass so callers never see raw httpx exceptions. Message *content* is never
logged (privacy) - only metadata such as model, message count, token counts and timings.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from jarvis.core.config import Settings
from jarvis.core.tls import verify_for
from jarvis.core.errors import (
    OllamaError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)

logger = logging.getLogger("jarvis.ollama")


def make_client(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Build the shared client once (creating one per request reloads the Windows cert store).

    `transport` exists so tests can inject a mocked Ollama.
    """
    timeout = httpx.Timeout(
        connect=settings.ollama_timeout_seconds,
        read=settings.ollama_chat_timeout_seconds,
        write=10.0,
        pool=5.0,
    )
    return httpx.AsyncClient(base_url=settings.ollama_base_url, timeout=timeout, transport=transport, verify=verify_for(settings.ollama_base_url))


@dataclass
class ChatResult:
    content: str
    model: str
    stats: dict = field(default_factory=dict)


@dataclass
class ChatChunk:
    delta: str = ""
    done: bool = False
    model: str = ""
    stats: dict = field(default_factory=dict)


def model_installed(name: str, installed: list[str]) -> bool:
    """Ollama lists 'qwen2.5:1.5b' / 'nomic-embed-text:latest'; a bare name means ':latest'."""
    if name in installed:
        return True
    return ":" not in name and f"{name}:latest" in installed


def _stats(data: dict) -> dict:
    """Condense Ollama's final-chunk counters (nanoseconds) into friendly numbers."""
    eval_count = data.get("eval_count")
    eval_ns = data.get("eval_duration")
    tps = round(eval_count / (eval_ns / 1e9), 2) if eval_count and eval_ns else None
    return {
        "total_ms": round(data.get("total_duration", 0) / 1e6),
        "load_ms": round(data.get("load_duration", 0) / 1e6),
        "prompt_tokens": data.get("prompt_eval_count"),
        "completion_tokens": eval_count,
        "tokens_per_second": tps,
    }


class OllamaService:
    def __init__(self, client: httpx.AsyncClient, settings: Settings):
        self._client = client
        self._settings = settings
        self._status_lock = asyncio.Lock()
        self._status_cache: tuple[float, dict] | None = None

    @property
    def model(self) -> str:
        return self._settings.ollama_model

    # ------------------------------------------------------------------ status
    STATUS_TTL = 1.5  # seconds: /api/health and /api/chat/status both probe, and the UI polls, so share one answer

    async def status(self) -> dict:
        """Connection + model availability. Never raises. Answers within STATUS_TTL seconds share one probe, which also
        keeps a stopped Ollama from making every status call wait out the connection timeout."""
        async with self._status_lock:
            cached = self._status_cache
            if cached is not None and time.monotonic() - cached[0] < self.STATUS_TTL:
                return dict(cached[1])
            fresh = await self._probe()
            self._status_cache = (time.monotonic(), fresh)
            return dict(fresh)

    async def _probe(self) -> dict:
        url = str(self._client.base_url).rstrip("/")
        result = {
            "ok": False,
            "url": url,
            "models": [],
            "model": self.model,
            "model_available": False,
        }
        try:
            resp = await self._client.get(
                "/api/tags", timeout=self._settings.ollama_timeout_seconds
            )
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            result["error"] = type(exc).__name__
            return result
        result.update(
            ok=True, models=models, model_available=model_installed(self.model, models)
        )
        return result

    # -------------------------------------------------------------------- chat
    def _payload(self, messages: list[dict], temperature: float | None, stream: bool) -> dict:
        s = self._settings
        return {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "keep_alive": s.ollama_keep_alive,
            "options": {
                "temperature": s.chat_temperature if temperature is None else temperature,
                "num_ctx": s.ollama_num_ctx,
                "num_predict": s.chat_max_tokens,
            },
        }

    async def chat(self, messages: list[dict], temperature: float | None = None) -> ChatResult:
        """Single, complete reply."""
        try:
            resp = await self._client.post(
                "/api/chat", json=self._payload(messages, temperature, stream=False)
            )
        except httpx.HTTPError as exc:
            raise self._map_transport_error(exc) from exc
        if resp.status_code != 200:
            raise self._map_status_error(resp.status_code, resp.content)
        try:
            data = resp.json()
            content = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaError("Ollama returned an unexpected response format.") from exc
        if "error" in data:
            raise self._map_error_text(str(data["error"]))
        result = ChatResult(content=content, model=data.get("model", self.model), stats=_stats(data))
        self._log_done(len(messages), result.stats, streamed=False)
        return result

    async def chat_stream(
        self, messages: list[dict], temperature: float | None = None
    ) -> AsyncIterator[ChatChunk]:
        """Yield ChatChunks as Ollama produces them; the last one has done=True."""
        try:
            async with self._client.stream(
                "POST", "/api/chat", json=self._payload(messages, temperature, stream=True)
            ) as resp:
                if resp.status_code != 200:
                    raise self._map_status_error(resp.status_code, await resp.aread())
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError as exc:
                        raise OllamaError("Ollama sent an unreadable streaming chunk.") from exc
                    if "error" in data:
                        raise self._map_error_text(str(data["error"]))
                    done = bool(data.get("done"))
                    stats = _stats(data) if done else {}
                    yield ChatChunk(
                        delta=(data.get("message") or {}).get("content", ""),
                        done=done,
                        model=data.get("model", self.model),
                        stats=stats,
                    )
                    if done:
                        self._log_done(len(messages), stats, streamed=True)
                        return
        except httpx.HTTPError as exc:
            raise self._map_transport_error(exc) from exc

    # ------------------------------------------------------------ error mapping
    def _map_transport_error(self, exc: httpx.HTTPError) -> OllamaError:
        if isinstance(exc, httpx.ConnectTimeout | httpx.ConnectError):
            err: OllamaError = OllamaUnavailableError(
                f"Cannot connect to Ollama at {self._client.base_url}. Is it running?"
            )
        elif isinstance(exc, httpx.TimeoutException):
            err = OllamaTimeoutError(
                f"Ollama did not respond within {self._settings.ollama_chat_timeout_seconds:g}s."
            )
        else:
            err = OllamaUnavailableError(
                f"Lost connection to Ollama ({type(exc).__name__})."
            )
        logger.warning("Ollama transport error: %s (%s)", type(exc).__name__, err.code)
        return err

    def _map_status_error(self, status: int, body: bytes) -> OllamaError:
        try:
            text = str(json.loads(body).get("error", ""))
        except (ValueError, AttributeError):
            text = body.decode("utf-8", "replace")[:200]
        if status == 404:
            return self._map_error_text(text or "model not found")
        err = OllamaError(f"Ollama returned HTTP {status}: {text}" if text else f"Ollama returned HTTP {status}.")
        logger.warning("Ollama HTTP error %s", status)
        return err

    def _map_error_text(self, text: str) -> OllamaError:
        if "not found" in text.lower():
            err: OllamaError = OllamaModelNotFoundError(
                f"Model '{self.model}' is not installed in Ollama. Run: ollama pull {self.model}"
            )
        else:
            err = OllamaError(f"Ollama error: {text}")
        logger.warning("Ollama reported an error (%s)", err.code)
        return err

    def _log_done(self, n_messages: int, stats: dict, streamed: bool) -> None:
        logger.info(
            "chat done model=%s messages=%d streamed=%s total_ms=%s tokens=%s tok/s=%s",
            self.model,
            n_messages,
            streamed,
            stats.get("total_ms"),
            stats.get("completion_tokens"),
            stats.get("tokens_per_second"),
        )
