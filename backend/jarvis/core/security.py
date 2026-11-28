"""Protection for the local API.

JARVIS has no login: it relies on being reachable only from this computer's own JARVIS window. That is only true if
other WEBSITES cannot talk to it either. A page you visit can send requests to http://127.0.0.1:8000 from your browser
(cross-site request forgery), or make its own domain resolve to 127.0.0.1 (DNS rebinding). Two checks close both:

  * Host header: must be this machine (127.0.0.1, localhost, ::1 or an address you listed). A rebinding attacker's
    requests still carry THEIR domain in Host, so they are refused.
  * Origin header on anything that changes state (POST, PUT, PATCH, DELETE): if a browser sent one it must be a JARVIS
    page (same origin, or a dev origin you listed). A forged cross-site request carries the attacker's Origin.
    Programs that send no Origin at all (scripts, curl) are not browsers on another site, so they are unaffected.

Also: security headers on every response, and a Content-Security-Policy on the web UI itself.
"""

import json
from urllib.parse import urlparse

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

CSP = (
    "default-src 'self'; script-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; "
    "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'"
)
HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-resource-policy", b"same-origin"),
]


def hostname_of(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if h.startswith("["):  # [::1]:8000
        return h[1:].split("]")[0]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class LocalOnlyGuard:
    """Pure ASGI middleware (it also covers WebSockets, which Starlette's BaseHTTPMiddleware does not)."""

    def __init__(self, app, allowed_hosts: list[str] | None = None, allowed_origins: list[str] | None = None):
        self.app = app
        self.hosts = LOOPBACK | {hostname_of(h) for h in (allowed_hosts or [])}
        self.origins = {o.rstrip("/").lower() for o in (allowed_origins or [])}

    def _origin_ok(self, origin: str, host_header: str) -> bool:
        o = origin.rstrip("/").lower()
        if o in self.origins:
            return True
        # same origin: the page was served by THIS server (its Origin names the very host the request was sent to)
        p = urlparse(o)
        return p.scheme in ("http", "https") and p.netloc == host_header.strip().lower() and hostname_of(host_header) in self.hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        problem = None
        if hostname_of(host) not in self.hosts:
            problem = ("forbidden_host", "This address isn't allowed. JARVIS only answers requests addressed to this computer.")
        elif scope["type"] == "http" and scope["method"] in UNSAFE:
            origin = headers.get("origin")
            if origin is not None and origin != "null" and not self._origin_ok(origin, host):
                problem = ("forbidden_origin", "Requests from other websites aren't allowed.")
            elif origin == "null" or (origin is None and headers.get("sec-fetch-site") == "cross-site"):
                problem = ("forbidden_origin", "Requests from other websites aren't allowed.")
        if problem:
            if scope["type"] == "websocket":
                await receive()
                return await send({"type": "websocket.close", "code": 1008})
            body = json.dumps({"error": {"code": problem[0], "message": problem[1]}}).encode()
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *HEADERS]})
            return await send({"type": "http.response.body", "body": body})
        if scope["type"] == "websocket":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                hs = list(message.get("headers", []))
                names = {k.lower() for k, _ in hs}
                hs += [(k, v) for k, v in HEADERS if k not in names]
                if b"content-type" in names and any(k.lower() == b"content-type" and v.startswith(b"text/html") for k, v in hs):
                    hs.append((b"content-security-policy", CSP.encode()))
                message = {**message, "headers": hs}
            await send(message)

        await self.app(scope, receive, send_with_headers)
