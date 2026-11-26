"""Minimal Ollama adapter. Phase 1: reachability + installed-model listing only.

Chat/generation belongs to Phase 2 (Core AI Brain).
"""

import httpx


def make_client(base_url: str, timeout: float) -> httpx.AsyncClient:
    """Build the shared client once (creating it per request reloads the Windows cert store)."""
    return httpx.AsyncClient(base_url=base_url, timeout=timeout)


async def check_ollama(client: httpx.AsyncClient) -> dict:
    """Probe the local Ollama server. Never raises - returns a status dict."""
    url = str(client.base_url).rstrip("/")
    try:
        resp = await client.get("/api/tags")
        resp.raise_for_status()
        models = [m["name"] for m in resp.json().get("models", [])]
        return {"ok": True, "url": url, "models": models}
    except (httpx.HTTPError, ValueError) as exc:
        return {"ok": False, "url": url, "models": [], "error": type(exc).__name__}
