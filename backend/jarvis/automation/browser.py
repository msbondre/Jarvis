"""Browser automation through the Chrome DevTools Protocol (Edge or Chrome, no extra packages).

JARVIS starts its OWN browser with its OWN empty profile (data/browser-profile): it never touches your real browser, your
cookies or your saved passwords. If a site needs you to sign in, you do that yourself in that window. Hard rules:
  * http/https only, no credentials inside URLs, and no localhost / private-network addresses unless you allow them
    (otherwise a web page could be steered at JARVIS's own API or your router)
  * never types into password or payment fields, and never tries to get past a CAPTCHA or human check: it stops and tells you
  * clicking anything that submits a form or looks like a purchase/send/delete is flagged so the tool layer asks you first
"""

import asyncio
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import websockets

from jarvis.tools.base import ToolError

RISKY_LABEL = re.compile(r"\b(buy|purchase|pay|order|checkout|check out|place order|confirm|submit|send|delete|remove|subscribe|sign ?up|register|donate|book|transfer|publish|post|apply|install)\b", re.I)
CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

SNAPSHOT_JS = r"""(() => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const label = e => (e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder || e.getAttribute('title') || e.name || e.id || '').trim().replace(/\s+/g, ' ').slice(0, 80);
  document.querySelectorAll('[data-jv]').forEach(e => e.removeAttribute('data-jv'));
  const els = [...document.querySelectorAll('a[href],button,input,select,textarea,[role=button],[role=link],[onclick]')].filter(vis).slice(0, 80);
  const out = els.map((e, i) => {
    e.setAttribute('data-jv', String(i + 1));
    const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
    const hint = ((e.getAttribute('autocomplete') || '') + ' ' + (e.name || '') + ' ' + (e.id || '')).toLowerCase();
    const inForm = !!e.closest('form');
    return { i: i + 1, tag, type, label: label(e),
      submit: (tag === 'button' && (type === '' || type === 'submit') && inForm) || (tag === 'input' && (type === 'submit' || type === 'image')),
      secret: type === 'password' || /cc-|card|cvv|cvc|iban|\bssn\b|social/.test(hint),
      href: tag === 'a' ? e.href : '' };
  });
  const body = (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').trim();
  const frames = [...document.querySelectorAll('iframe')].map(f => f.src || '').join(' ');
  const captcha = /recaptcha|hcaptcha|captcha|turnstile|challenge-platform/i.test(frames) || /(verify (that )?you('| a)re (not a robot|human)|are you a robot|captcha|security check)/i.test(body.slice(0, 3000));
  return { url: location.href, title: document.title, text: body.slice(0, 1500), elements: out, captcha, login: !!document.querySelector('input[type=password]') };
})()"""


def _blocked_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified


def check_url_syntax(url: str) -> tuple[str, str]:
    """(clean url, host) or ToolError. Syntax rules only: no network access here."""
    u = (url or "").strip()
    # "javascript:alert(1)", "data:text/html,...", "mailto:x" have a scheme but no "//": refuse them, don't dress them up as hosts
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u) and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d+(?:/|$))", u):
        raise ToolError("I only open http and https addresses.")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
        # a bare "localhost:3000" or "127.0.0.1:8080" is a local site and speaks plain http; everything else defaults to https
        local = re.match(r"^(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-fA-F:]+\])(?::\d+)?(?:/|$)", u, re.I)
        u = ("http://" if local else "https://") + u
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        raise ToolError("I only open http and https addresses.")
    if not p.hostname:
        raise ToolError("That doesn't look like a web address.")
    if p.username or p.password:
        raise ToolError("I won't open addresses that contain a username or password.")
    if len(u) > 2000:
        raise ToolError("That address is too long.")
    return u, p.hostname


async def check_url(url: str, allow_local: bool) -> str:
    u, host = check_url_syntax(url)
    if allow_local:
        return u
    h = host.lower().rstrip(".")
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan")):
        raise ToolError("The automated browser doesn't open local or private-network addresses.")
    try:
        try:
            ips = [str(ipaddress.ip_address(host.strip("[]")))]  # an address typed directly
        except ValueError:
            ips = [i[4][0] for i in await asyncio.to_thread(socket.getaddrinfo, host, None)]  # a name: check what it points to
    except OSError as exc:
        raise ToolError(f"I couldn't find “{host}”. Is it spelled right, and are you online?") from exc
    if any(_blocked_ip(ip.split("%")[0]) for ip in ips):
        raise ToolError("The automated browser doesn't open local or private-network addresses.")
    return u


def find_browser(configured: str = "") -> str:
    for c in ([configured] if configured else []) + CANDIDATES:
        if c and Path(c).is_file():
            return c
    found = shutil.which("msedge") or shutil.which("chrome")
    if found:
        return found
    raise ToolError("I couldn't find Edge or Chrome. Set JARVIS_BROWSER_PATH to the browser's .exe.")


class Browser:
    def __init__(self, settings, data_dir: Path):
        self._s, self._profile = settings, Path(data_dir) / "browser-profile"
        self._proc: subprocess.Popen | None = None
        self._port = 0
        self._ws: Any = None
        self._id = 0
        self._lock = asyncio.Lock()
        self._last = time.monotonic()
        self._watcher: asyncio.Task | None = None

    @property
    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    async def open(self) -> None:
        if self.is_open and self._ws is not None:
            return
        await self.close()
        exe = find_browser(self._s.browser_path)
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            self._port = sk.getsockname()[1]
        self._profile.mkdir(parents=True, exist_ok=True)
        args = [exe, f"--remote-debugging-port={self._port}", f"--user-data-dir={self._profile}", "--no-first-run", "--no-default-browser-check",
                "--disable-sync", "--disable-extensions", "--window-size=1100,800"]
        if self._s.browser_headless:
            args.append("--headless=new")
        self._proc = subprocess.Popen(args + ["about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # list args: no shell
        async with httpx.AsyncClient(timeout=2.0, verify=False) as c:  # plain http to the browser on 127.0.0.1: no TLS to set up
            for _ in range(60):
                try:
                    pages = [t for t in (await c.get(f"http://127.0.0.1:{self._port}/json/list")).json() if t.get("type") == "page"]
                    if pages:
                        self._ws = await websockets.connect(pages[0]["webSocketDebuggerUrl"], max_size=16 * 1024 * 1024, open_timeout=5)
                        self._last = time.monotonic()
                        self._watcher = asyncio.create_task(self._close_when_idle())
                        return
                except (httpx.HTTPError, OSError, ValueError, KeyError):
                    pass
                if self._proc.poll() is not None:
                    break
                await asyncio.sleep(0.25)
        await self.close()
        raise ToolError("The browser didn't start in time.")

    async def _close_when_idle(self) -> None:
        """A forgotten automated browser holds hundreds of MB: close it after JARVIS_BROWSER_IDLE_MINUTES without use."""
        limit = self._s.browser_idle_minutes * 60
        while self.is_open:
            await asyncio.sleep(min(30.0, max(0.5, limit / 4)))
            if time.monotonic() - self._last > limit:
                await self.close()
                return

    async def close(self) -> None:
        watcher, self._watcher = self._watcher, None
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
        ws, proc, self._ws = self._ws, self._proc, None
        self._proc = None
        if ws is not None:
            try:
                await asyncio.wait_for(ws.send(json.dumps({"id": 9999, "method": "Browser.close"})), 2)
                await ws.close()
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait, 3), 4)
            except Exception:
                proc.terminate()

    async def _cdp(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        if self._ws is None or not self.is_open:
            raise ToolError("The browser isn't open. Ask me to go to a website first.")
        self._last = time.monotonic()
        async with self._lock:
            self._id += 1
            mid = self._id
            try:
                await self._ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                loop = asyncio.get_running_loop()
                end = loop.time() + timeout
                while True:
                    msg = json.loads(await asyncio.wait_for(self._ws.recv(), max(0.1, end - loop.time())))
                    if msg.get("id") == mid:
                        if "error" in msg:
                            raise ToolError("The browser refused that action.")
                        return msg.get("result", {})
            except (TimeoutError, websockets.ConnectionClosed, OSError) as exc:
                raise ToolError("The browser stopped responding.") from exc

    async def evaluate(self, js: str) -> Any:
        r = await self._cdp("Runtime.evaluate", {"expression": js, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise ToolError("The page didn't allow that.")
        return r.get("result", {}).get("value")

    async def goto(self, url: str) -> None:
        try:
            before = await self.evaluate("location.href")
        except ToolError:
            before = ""
        nav = await self._cdp("Page.navigate", {"url": url})
        if nav.get("errorText"):
            raise ToolError("The page couldn't be loaded (" + str(nav["errorText"]).replace("net::ERR_", "").replace("_", " ").lower() + ").")
        waited = 0
        for _ in range(80):
            await asyncio.sleep(0.25)
            waited += 1
            try:
                state, here = await self.evaluate("[document.readyState, location.href]")
            except ToolError:
                continue  # mid-navigation: the old page is gone, try again
            # right after Page.navigate the OLD page still says "complete": only believe it once the address has changed
            # (or, for a reload of the same address, after a short grace period)
            if state == "complete" and (here != before or waited >= 4):
                return
        raise ToolError("The page took too long to load.")

    async def snapshot(self) -> dict:
        snap = await self.evaluate(SNAPSHOT_JS)
        if not isinstance(snap, dict):
            raise ToolError("I couldn't read that page.")
        for e in snap["elements"]:
            e["risky"] = bool(e["submit"] or (e["tag"] in ("button", "a", "input") and RISKY_LABEL.search(e["label"] or "")))
        return snap

    async def click(self, index: int) -> bool:
        return bool(await self.evaluate(f"(() => {{ const e = document.querySelector('[data-jv=\"{int(index)}\"]'); if (!e) return false; e.scrollIntoView({{block: 'center'}}); e.click(); return true; }})()"))

    async def type_text(self, index: int, text: str, submit: bool = False) -> bool:
        ok = await self.evaluate(f"(() => {{ const e = document.querySelector('[data-jv=\"{int(index)}\"]'); if (!e) return false; e.scrollIntoView({{block: 'center'}}); e.focus(); if (e.select) e.select(); return true; }})()")
        if not ok:
            return False
        await self._cdp("Input.insertText", {"text": text})
        if submit:
            for kind in ("keyDown", "keyUp"):
                await self._cdp("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r" if kind == "keyDown" else ""})
        return True
