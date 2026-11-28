"""Internet search: a provider chain behind one tool.

Privacy rules, enforced here and not left to callers:
  * The ONLY thing that leaves the computer is the search phrase. Never memories, never conversation history.
  * A phrase that looks like a credential or card number is refused before anything is sent.
  * "off" never connects. "ask" connects only after you say yes (or explicitly asked to search the web). "on" may search
    by itself when a question needs current information.
Results are labelled with their source links so online information is never mistaken for the model's own knowledge.
"""

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import httpx

from jarvis.brain.facts import secret_reason
from jarvis.core import tls
from jarvis.tools.base import OK, Permission, Tool, ToolContext, ToolError, ToolResult

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JARVIS-local-search"  # generic: carries nothing about you
MAX_QUERY = 200


@dataclass
class Hit:
    title: str
    url: str
    snippet: str = ""


def clean_query(q: str) -> str:
    q = " ".join(q.split()).strip(" ?!.,;:")
    if not q:
        raise ToolError("What should I search for?")
    if len(q) > MAX_QUERY:
        raise ToolError(f"That search phrase is too long ({len(q)} characters; the limit is {MAX_QUERY}).")
    reason = secret_reason(q)
    if reason:
        raise ToolError(f"I won't send that to a search engine because {reason}.")
    return q


# ----------------------------------------------------------------------------- providers
class _DdgParser(HTMLParser):
    """Reads DuckDuckGo's plain-HTML results page: <a class="result__a"> (title+link) and <a class="result__snippet">."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hits: list[Hit] = []
        self._field: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag != "a":
            return
        a = dict(attrs)
        cls = a.get("class") or ""
        if "result__a" in cls.split():
            self._field, self._buf = "title", []
            self.hits.append(Hit("", _ddg_url(a.get("href") or "")))
        elif "result__snippet" in cls.split() and self.hits:
            self._field, self._buf = "snippet", []

    def handle_data(self, data: str) -> None:
        if self._field:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._field and self.hits:
            text = " ".join("".join(self._buf).split())
            if self._field == "title":
                self.hits[-1].title = text
            else:
                self.hits[-1].snippet = text
            self._field = None


def _ddg_url(href: str) -> str:
    if "uddg=" in href:  # DuckDuckGo wraps every link in a redirect
        target = parse_qs(urlparse(href if "://" in href else "https:" + href).query).get("uddg", [""])[0]
        return target
    return href


async def _duckduckgo(c: httpx.AsyncClient, q: str, n: int, ctx: ToolContext) -> list[Hit]:
    r = await c.get("https://html.duckduckgo.com/html/", params={"q": q})
    r.raise_for_status()
    p = _DdgParser()
    p.feed(r.text)
    ok = [h for h in p.hits if h.title and h.url.startswith(("http://", "https://")) and "duckduckgo.com/y.js" not in h.url]
    return ok[:n]


async def _wikipedia(c: httpx.AsyncClient, q: str, n: int, ctx: ToolContext) -> list[Hit]:
    # Wikimedia blocks clients that don't identify a contact. JARVIS never invents one (that would identify you to a
    # third party): use your own, set in JARVIS_WEB_CONTACT, or this provider is skipped.
    contact = ctx.settings.web_contact.strip()
    if not contact:
        raise ToolError("Wikipedia needs your own contact in JARVIS_WEB_CONTACT")
    r = await c.get("https://en.wikipedia.org/w/api.php", params={"action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": n},
                    headers={"User-Agent": f"JARVIS-local-assistant/0.1 ({contact})", "Accept": "application/json"})
    r.raise_for_status()
    out = []
    for item in r.json().get("query", {}).get("search", []):
        title = item["title"]
        snippet = html.unescape(re.sub(r"<[^>]+>", "", item.get("snippet", "")))
        out.append(Hit(title, "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="()_,'"), snippet))
    return out


async def _searxng(c: httpx.AsyncClient, q: str, n: int, ctx: ToolContext) -> list[Hit]:
    base = ctx.settings.searxng_url.rstrip("/")
    if not base:
        raise ToolError("SearXNG is not configured (JARVIS_SEARXNG_URL).")
    r = await c.get(base + "/search", params={"q": q, "format": "json"})
    r.raise_for_status()
    return [Hit(x.get("title", ""), x.get("url", ""), x.get("content", "")) for x in r.json().get("results", []) if x.get("url", "").startswith("http")][:n]


PROVIDERS = {"duckduckgo": _duckduckgo, "wikipedia": _wikipedia, "searxng": _searxng}


# ----------------------------------------------------------------------------- the tool
async def _web_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    q = clean_query(args.get("query", ""))
    s = ctx.settings
    errors: list[str] = []
    empty = failed = False  # a provider answered with nothing / a provider could not be reached
    async with httpx.AsyncClient(timeout=s.web_timeout_seconds, headers={"User-Agent": USER_AGENT}, follow_redirects=True, transport=ctx.http_transport,
                                 verify=False if ctx.http_transport is not None else tls.context()) as c:  # verified TLS, built once and shared
        for name in s.web_providers:
            fn = PROVIDERS.get(name)
            if fn is None:
                errors.append(f"{name}: unknown provider")
                continue
            try:
                hits = await fn(c, q, s.web_max_results, ctx)
            except ToolError as exc:  # skipped: not configured (no SearXNG address, no Wikipedia contact...)
                errors.append(f"{name}: {type(exc).__name__}")
                continue
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                errors.append(f"{name}: {type(exc).__name__}")
                failed = True
                continue
            if hits:
                lines = [f"{i}. {h.title}" + (f" - {h.snippet}" if h.snippet else "") + f"\n   {h.url}" for i, h in enumerate(hits, 1)]
                return ToolResult(OK, f"{len(hits)} result(s) from {name}", "\n".join(lines),
                                  data={"query": q, "provider": name, "hits": [h.__dict__ for h in hits]},
                                  sources=[{"title": h.title, "url": h.url} for h in hits])
            errors.append(f"{name}: no results")
            empty = True
    if empty and not failed:  # a provider really answered "nothing found" and none broke
        return ToolResult(OK, "no results", f"The web search for “{q}” found nothing.", data={"query": q, "hits": []})
    raise ToolError("I couldn't reach any internet search provider (" + ", ".join(errors) + "). Are you online?")


def _needs_consent(ctx: ToolContext, args: dict[str, Any]) -> bool:
    return ctx.web_mode == "ask" and not args.get("explicit")


def _unavailable(ctx: ToolContext) -> str | None:
    if ctx.web_mode == "off" or ctx.settings.web_search == "off":
        return "Internet search is turned off. Turn it on in Settings (Web search) to use it."
    return None


def web_tools() -> list[Tool]:
    return [
        Tool(
            "web.search", "Searches the internet for current information. Sends only the search phrase.", Permission.NETWORK, _web_search,
            {"query": "the search phrase", "explicit": "true if the user explicitly asked to search the web"},
            confirm=_needs_consent,
            prompt=lambda a: f"That needs the internet. Search the web for “{a.get('query', '')}”? Only that phrase is sent to the search provider, nothing from your memories or this chat.",
            unavailable=_unavailable,
        )
    ]
