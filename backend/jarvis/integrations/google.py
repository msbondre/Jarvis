"""Google Calendar and Gmail (read-only), through OAuth 2.0 with PKCE.

Security design:
  * No passwords, ever: you sign in on Google's own page and approve the scopes below.
  * The refresh token is encrypted with Windows DPAPI (your Windows account's key) before it touches the disk.
    On other systems it is kept in memory only. Access tokens live in memory only.
  * Tokens and the client secret are never returned by the API, logged, or put in prompts.
  * Reading needs the account to be connected; creating a calendar event is an EXTERNAL_WRITE tool, so the registry
    always asks you first. Sending mail is NOT implemented.
  * Every claim of success is based on Google's response (an event id), not on the request having been sent.
"""

import base64
import ctypes
import hashlib
import logging
import secrets
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from jarvis.core import tls
from jarvis.tools.base import OK, Permission, Tool, ToolContext, ToolError, ToolResult

logger = logging.getLogger("jarvis.google")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CAL_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
SCOPES = ["https://www.googleapis.com/auth/calendar.events", "https://www.googleapis.com/auth/gmail.readonly"]
STATE_TTL = 600.0


# ============================================================================ encrypted token storage
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data: bytes) -> tuple[_Blob, Any]:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))), buf


_ENTROPY = b"jarvis-google-token-v1"


def dpapi_protect(data: bytes) -> bytes:
    src, keep = _blob(data)
    ent, keep2 = _blob(_ENTROPY)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "JARVIS", ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI encryption failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    src, keep = _blob(data)
    ent, keep2 = _blob(_ENTROPY)
    out = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI decryption failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


class SecretStore:
    """Encrypted-at-rest secrets (Windows). Elsewhere: memory only, so nothing is ever written in the clear."""

    def __init__(self, folder: Path):
        self._dir = folder
        self._mem: dict[str, bytes] = {}

    @property
    def persistent(self) -> bool:
        return sys.platform == "win32"

    def save(self, name: str, value: str) -> None:
        self._mem[name] = value.encode()
        if self.persistent:
            self._dir.mkdir(parents=True, exist_ok=True)
            (self._dir / f"{name}.bin").write_bytes(dpapi_protect(value.encode()))

    def load(self, name: str) -> str | None:
        if name in self._mem:
            return self._mem[name].decode()
        f = self._dir / f"{name}.bin"
        if self.persistent and f.exists():
            try:
                v = dpapi_unprotect(f.read_bytes())
            except OSError:
                return None  # a different Windows account, or a damaged file: treat as not connected
            self._mem[name] = v
            return v.decode()
        return None

    def delete(self, name: str) -> None:
        self._mem.pop(name, None)
        (self._dir / f"{name}.bin").unlink(missing_ok=True)


# ============================================================================ OAuth + API calls
class GoogleAccount:
    def __init__(self, settings: Any, store: SecretStore, transport: httpx.AsyncBaseTransport | None = None):
        self._s, self._store, self._transport = settings, store, transport
        self._pending: dict[str, tuple[str, float]] = {}  # state -> (pkce verifier, expiry)
        self._access: tuple[str, float] | None = None
        self.last_error: str | None = None

    # ---- status (safe to show: no tokens)
    @property
    def configured(self) -> bool:
        return bool(self._s.google_client_id and self._s.google_client_secret)

    @property
    def authorized(self) -> bool:
        return self._store.load("google_refresh") is not None

    def status(self) -> dict:
        return {"configured": self.configured, "authorized": self.authorized, "scopes": SCOPES if self.authorized else [],
                "encrypted_at_rest": self._store.persistent, "redirect_uri": self.redirect_uri, "error": self.last_error}

    @property
    def redirect_uri(self) -> str:
        return self._s.public_base_url.rstrip("/") + "/api/integrations/google/callback"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=15.0, transport=self._transport, verify=False if self._transport is not None else tls.context())

    # ---- the consent flow
    def begin(self) -> str:
        if not self.configured:
            raise ToolError("Google isn't set up yet: add JARVIS_GOOGLE_CLIENT_ID and JARVIS_GOOGLE_CLIENT_SECRET (see the README).")
        now = time.monotonic()
        self._pending = {k: v for k, v in self._pending.items() if v[1] > now}
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
        self._pending[state] = (verifier, now + STATE_TTL)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {"response_type": "code", "client_id": self._s.google_client_id, "redirect_uri": self.redirect_uri, "scope": " ".join(SCOPES), "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"}
        return AUTH_URL + "?" + urlencode(q)

    async def complete(self, code: str, state: str) -> None:
        entry = self._pending.pop(state, None)
        if entry is None or entry[1] < time.monotonic():
            raise ToolError("This sign-in link is invalid or expired. Start again from Settings.")
        async with self._client() as c:
            r = await c.post(TOKEN_URL, data={"code": code, "client_id": self._s.google_client_id, "client_secret": self._s.google_client_secret,
                                              "redirect_uri": self.redirect_uri, "grant_type": "authorization_code", "code_verifier": entry[0]})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or "access_token" not in body:
            self.last_error = "Google refused the sign-in."
            raise ToolError("Google refused the sign-in. Check the client id/secret and that you approved access.")
        if not body.get("refresh_token"):
            raise ToolError("Google didn't give long-term access. Remove JARVIS under your Google account's third-party access and connect again.")
        self._store.save("google_refresh", body["refresh_token"])
        self._access = (body["access_token"], time.monotonic() + int(body.get("expires_in", 3600)) - 60)
        self.last_error = None
        logger.info("google connected")

    async def disconnect(self) -> None:
        token = self._store.load("google_refresh")
        self._store.delete("google_refresh")
        self._access = None
        if token:
            try:
                async with self._client() as c:
                    await c.post(REVOKE_URL, data={"token": token})
            except httpx.HTTPError:
                pass  # the local copy is gone either way; the user can also revoke it in their Google account
        logger.info("google disconnected")

    async def _token(self) -> str:
        if self._access and self._access[1] > time.monotonic():
            return self._access[0]
        refresh = self._store.load("google_refresh")
        if not refresh:
            raise ToolError("Google isn't connected. Open Settings, Connections, Connect Google.")
        async with self._client() as c:
            r = await c.post(TOKEN_URL, data={"client_id": self._s.google_client_id, "client_secret": self._s.google_client_secret,
                                              "refresh_token": refresh, "grant_type": "refresh_token"})
        if r.status_code != 200:
            if r.status_code in (400, 401):  # revoked or expired for good
                self._store.delete("google_refresh")
                self._access = None
            raise ToolError("Google access ended (it was revoked or expired). Connect Google again in Settings.")
        b = r.json()
        self._access = (b["access_token"], time.monotonic() + int(b.get("expires_in", 3600)) - 60)
        return self._access[0]

    async def api(self, method: str, url: str, **kw: Any) -> dict:
        try:
            token = await self._token()
            async with self._client() as c:
                r = await c.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
        except httpx.HTTPError as exc:
            raise ToolError("I couldn't reach Google. Are you online?") from exc
        if r.status_code == 401:
            self._access = None
            raise ToolError("Google rejected the access. Try again, or reconnect in Settings.")
        if r.status_code == 403:
            raise ToolError("Google says JARVIS doesn't have permission for that. Reconnect and approve all the requested access.")
        if r.status_code >= 400:
            raise ToolError(f"Google returned an error (HTTP {r.status_code}).")
        return r.json()


# ============================================================================ tools
def _unavailable(ctx: ToolContext) -> str | None:
    g = ctx.google
    if g is None or not g.configured:
        return "Google isn't set up. Add JARVIS_GOOGLE_CLIENT_ID and JARVIS_GOOGLE_CLIENT_SECRET (README: Google), then connect it in Settings."
    if not g.authorized:
        return "Google isn't connected yet. Open Settings, Connections, Connect Google."
    return None


def _rfc3339(d: datetime) -> str:
    return d.astimezone().isoformat(timespec="seconds")


def _window(when: str) -> tuple[datetime, datetime, str]:
    now = datetime.now().astimezone()
    sod = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if when == "tomorrow":
        return sod + timedelta(days=1), sod + timedelta(days=2), "tomorrow"
    if when == "week":
        return now, sod + timedelta(days=7), "in the next 7 days"
    return now, sod + timedelta(days=1), "for the rest of today"


async def _calendar_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    start, end, label = _window(args.get("when", "today"))
    body = await ctx.google.api("GET", CAL_URL, params={"timeMin": _rfc3339(start), "timeMax": _rfc3339(end), "singleEvents": "true", "orderBy": "startTime", "maxResults": 10})
    items = body.get("items", [])
    if not items:
        return ToolResult(OK, "no events", f"You have nothing on your calendar {label}.", data={"count": 0})
    lines = []
    for e in items:
        s = e.get("start", {})
        if "dateTime" in s:
            t = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00")).astimezone()
            when = t.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")
        else:
            when = f"{s.get('date', '?')} (all day)"
        lines.append(f"- {when}: {e.get('summary', '(no title)')}")
    return ToolResult(OK, f"{len(items)} event(s)", f"On your calendar {label}:\n" + "\n".join(lines), data={"count": len(items)})


def _calendar_prompt(a: dict[str, Any]) -> str:
    t = datetime.fromisoformat(a["start"])
    return f"Add “{a['title']}” to your Google Calendar on {t:%A %d %B at %I:%M %p} for {a.get('minutes', 60)} minutes?"


async def _calendar_create(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    title, minutes = args["title"], int(args.get("minutes", 60))
    start = datetime.fromisoformat(args["start"]).astimezone()  # naive = local time
    event = {"summary": title, "start": {"dateTime": _rfc3339(start)}, "end": {"dateTime": _rfc3339(start + timedelta(minutes=minutes))}}
    made = await ctx.google.api("POST", CAL_URL, json=event)
    if not made.get("id"):  # success only if Google says the event exists
        raise ToolError("Google didn't confirm the event, so I can't say it was added.")
    return ToolResult(OK, "event created", f"Done. “{title}” is on your calendar for {start:%A %d %B at %I:%M %p}.", data={"id": made["id"], "link": made.get("htmlLink")},
                      sources=[{"title": "Open in Google Calendar", "url": made["htmlLink"]}] if made.get("htmlLink") else [])


async def _gmail_unread(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    lst = await ctx.google.api("GET", GMAIL_URL, params={"q": "is:unread in:inbox", "maxResults": 5})
    msgs = lst.get("messages", [])
    total = lst.get("resultSizeEstimate", len(msgs))
    if not msgs:
        return ToolResult(OK, "no unread mail", "You have no unread mail in your inbox.", data={"count": 0})
    lines = []
    for m in msgs:
        d = await ctx.google.api("GET", f"{GMAIL_URL}/{m['id']}", params=[("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject")])
        h = {x["name"]: x["value"] for x in d.get("payload", {}).get("headers", [])}
        sender = h.get("From", "?").split("<")[0].strip(' "')
        lines.append(f"- {sender}: {h.get('Subject', '(no subject)')}")
    return ToolResult(OK, f"{len(msgs)} unread shown", f"You have about {total} unread. The latest {len(msgs)}:\n" + "\n".join(lines), data={"count": total})


def google_tools() -> list[Tool]:
    return [
        Tool("calendar.list", "Lists your Google Calendar events for today, tomorrow or this week.", Permission.EXTERNAL_READ, _calendar_list,
             {"when": "today | tomorrow | week"}, unavailable=_unavailable),
        Tool("calendar.create", "Adds an event to your Google Calendar (always asks you first).", Permission.EXTERNAL_WRITE, _calendar_create,
             {"title": "event title", "start": "local start time (ISO)", "minutes": "length in minutes"}, prompt=_calendar_prompt, unavailable=_unavailable),
        Tool("gmail.unread", "Shows the sender and subject of your latest unread Gmail (read-only; never opens or sends mail).", Permission.EXTERNAL_READ, _gmail_unread,
             unavailable=_unavailable),
    ]
