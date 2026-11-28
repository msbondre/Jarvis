"""Phase 8: the tool registry and permissions, the built-in tools, internet search, Google, and the intent router."""

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from jarvis.brain import router
from jarvis.core.config import Settings
from jarvis.db.database import Database, init_db
from jarvis.integrations import google as g
from jarvis.services.memory import MemoryService
from jarvis.services.tasks import TaskService
from jarvis.tools import build_registry
from jarvis.tools.base import DENIED, ERROR, NEEDS_CONFIRMATION, OK, UNAVAILABLE, Permission, Tool, ToolContext, ToolError, ToolResult
from jarvis.tools.registry import ToolRegistry
from jarvis.tools import web as webmod

UTC = timezone.utc


def settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", **kw)


def run(coro):
    return asyncio.run(coro)


# ======================================================================== registry & permissions
def reg_with(tmp_path, *tools, **kw):
    s = settings(tmp_path, **kw)
    r = ToolRegistry(s)
    for t in tools:
        r.register(t)
    return r, ToolContext(s)


def test_a_tool_runs_and_reports_timing(tmp_path):
    r, ctx = reg_with(tmp_path, Tool("x.ok", "d", Permission.READ_LOCAL, lambda c, a: ToolResult(OK, "fine", "hi")))
    res = run(r.run("x.ok", {}, ctx))
    assert res.ok and res.text == "hi" and res.ms >= 0 and res.brief("x.ok") == {"tool": "x.ok", "status": "ok", "summary": "fine", "ms": res.ms}


def test_unknown_tools_and_duplicates(tmp_path):
    r, ctx = reg_with(tmp_path, Tool("x.ok", "d", Permission.READ_LOCAL, lambda c, a: ToolResult(OK, "", "")))
    assert run(r.run("nope", {}, ctx)).status == ERROR
    with pytest.raises(ValueError):
        r.register(Tool("x.ok", "d", Permission.READ_LOCAL, lambda c, a: None))


def test_tools_can_be_switched_off_globally_or_one_by_one(tmp_path):
    t = Tool("x.ok", "d", Permission.READ_LOCAL, lambda c, a: ToolResult(OK, "", "ran"))
    r, ctx = reg_with(tmp_path, t, tools_disabled=["x.ok"])
    assert run(r.run("x.ok", {}, ctx)).status == DENIED
    r, ctx = reg_with(tmp_path, t, tools_enabled=False)
    assert run(r.run("x.ok", {}, ctx)).status == DENIED
    assert r.describe(ctx)[0]["available"] is False


def test_an_unavailable_tool_says_why_and_never_runs(tmp_path):
    ran = []
    t = Tool("x.u", "d", Permission.EXTERNAL_READ, lambda c, a: ran.append(1), unavailable=lambda c: "not configured")
    r, ctx = reg_with(tmp_path, t)
    res = run(r.run("x.u", {}, ctx))
    assert res.status == UNAVAILABLE and res.text == "not configured" and ran == []


def test_external_writes_always_need_confirmation_even_if_the_tool_forgot_to_ask(tmp_path):
    ran = []
    t = Tool("x.w", "d", Permission.EXTERNAL_WRITE, lambda c, a: (ran.append(1), ToolResult(OK, "", "done"))[1], prompt=lambda a: "Do the thing?")
    r, ctx = reg_with(tmp_path, t)
    first = run(r.run("x.w", {"a": 1}, ctx))
    assert first.status == NEEDS_CONFIRMATION and "Do the thing?" in first.text and ran == []  # nothing happened yet
    assert run(r.run("x.w", {"a": 1}, ctx, confirmed=True)).ok and ran == [1]
    assert r.describe(ctx)[0]["confirms"] is True


def test_a_confirm_predicate_decides_per_call(tmp_path):
    t = Tool("x.c", "d", Permission.NETWORK, lambda c, a: ToolResult(OK, "", "ran"), confirm=lambda c, a: not a.get("explicit"))
    r, ctx = reg_with(tmp_path, t)
    assert run(r.run("x.c", {"explicit": False}, ctx)).status == NEEDS_CONFIRMATION
    assert run(r.run("x.c", {"explicit": True}, ctx)).ok


def test_errors_are_contained_and_do_not_leak_internals(tmp_path, caplog):
    def boom(c, a):
        raise RuntimeError("secret internal path C:\\Users\\x\\token=abc123")

    def friendly(c, a):
        raise ToolError("That folder doesn't exist.")

    r, ctx = reg_with(tmp_path, Tool("x.b", "d", Permission.READ_LOCAL, boom), Tool("x.f", "d", Permission.READ_LOCAL, friendly))
    bad = run(r.run("x.b", {}, ctx))
    assert bad.status == ERROR and "abc123" not in bad.text and "C:\\" not in bad.text and "nothing was done" in bad.text
    assert run(r.run("x.f", {}, ctx)).text == "That folder doesn't exist."
    assert "abc123" not in caplog.text  # not even in the logs


def test_a_slow_tool_is_stopped(tmp_path):
    async def slow(c, a):
        await asyncio.sleep(5)

    r, ctx = reg_with(tmp_path, Tool("x.s", "d", Permission.READ_LOCAL, slow), tool_timeout_seconds=0.2)
    t0 = time.time()
    res = run(r.run("x.s", {}, ctx))
    assert res.status == ERROR and "stopped" in res.text and time.time() - t0 < 2


def test_blocking_tools_run_off_the_event_loop_and_exactly_once(tmp_path):
    calls = []

    def blocking(c, a):
        calls.append(1)
        time.sleep(0.2)
        return ToolResult(OK, "", "x")

    r, ctx = reg_with(tmp_path, Tool("x.bl", "d", Permission.READ_LOCAL, blocking, blocking=True))

    async def go():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        tk = asyncio.create_task(ticker())
        await r.run("x.bl", {}, ctx)
        tk.cancel()
        return ticks

    assert run(go()) >= 5 and calls == [1]  # the loop kept ticking while it worked; it ran only once


def test_logs_record_the_tool_and_outcome_but_never_the_arguments(tmp_path, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="jarvis.tools")
    r, ctx = reg_with(tmp_path, Tool("x.ok", "d", Permission.READ_LOCAL, lambda c, a: ToolResult(OK, "", "")))
    run(r.run("x.ok", {"query": "my very private question"}, ctx))
    assert "x.ok -> ok" in caplog.text and "private" not in caplog.text


def test_the_real_registry_lists_every_tool_with_permissions(tmp_path):
    r = build_registry(settings(tmp_path))
    d = {t["name"]: t for t in r.describe(ToolContext(settings(tmp_path)))}
    assert set(d) >= {"datetime.now", "system.info", "files.search", "memory.search", "tasks.list", "web.search", "calendar.list", "calendar.create", "gmail.unread"}
    assert {"app.launch", "app.close", "files.trash", "browser.click", "desktop.type", "automation.workflow"} <= set(d)  # Phase 9
    assert d["calendar.create"]["permission"] == "external_write" and d["calendar.create"]["confirms"]
    assert d["web.search"]["permission"] == "network"
    assert d["calendar.list"]["available"] is False and "isn't set up" in d["calendar.list"]["reason"]
    assert d["files.search"]["available"] and d["datetime.now"]["available"]


# ======================================================================== built-in tools
def call(tmp_path, name, args, **kw):
    s = settings(tmp_path, **{k: v for k, v in kw.items() if k not in ("memory", "tasks")})
    return run(build_registry(s).run(name, args, ToolContext(s, kw.get("memory"), kw.get("tasks"))))


def test_datetime_is_the_real_clock(tmp_path):
    r = call(tmp_path, "datetime.now", {"what": "time"})
    assert r.ok and datetime.now().strftime("%Y") in call(tmp_path, "datetime.now", {"what": "date"}).text
    assert " AM" in r.text or " PM" in r.text


def test_system_info_reports_real_numbers(tmp_path):
    r = call(tmp_path, "system.info", {"topic": "all"})
    assert r.ok and "Processor:" in r.text and r.data["cores"] == os.cpu_count()
    if sys.platform == "win32":
        assert "Memory (RAM):" in r.text and r.data["ram_total"] > 1024**3 and 0 < r.data["ram_free"] < r.data["ram_total"]
        assert "Disk" in r.text and r.data["uptime_seconds"] > 0
    only = call(tmp_path, "system.info", {"topic": "cpu"})
    assert only.text.count("\n") == 0 and "Processor" in only.text
    assert call(tmp_path, "system.info", {"topic": "gpu"}).status == ERROR


def make_tree(root):
    (root / "docs" / "taxes").mkdir(parents=True)
    (root / "node_modules").mkdir()
    (root / ".hidden").mkdir()
    old = root / "docs" / "taxes" / "tax return 2023.pdf"
    new = root / "docs" / "tax summary.pdf"
    other = root / "docs" / "taxes" / "notes.txt"
    for f, content in ((old, "a"), (new, "bb"), (other, "c"), (root / "node_modules" / "tax.pdf", "x"), (root / ".hidden" / "tax.pdf", "x")):
        f.write_text(content)
    os.utime(old, (1_600_000_000, 1_600_000_000))
    return old, new


def test_file_search_finds_by_name_newest_first_and_skips_junk(tmp_path):
    root = tmp_path / "files"
    old, new = make_tree(root)
    r = call(tmp_path, "files.search", {"keywords": ["tax"], "ext": "pdf"}, files_roots=[root])
    assert r.ok and r.data["paths"] == [str(new), str(old)]  # newest first; node_modules and .hidden ignored
    assert call(tmp_path, "files.search", {"keywords": ["tax", "2023"]}, files_roots=[root]).data["paths"] == [str(old)]
    assert call(tmp_path, "files.search", {"keywords": [], "ext": "txt"}, files_roots=[root]).data["count"] == 1
    none = call(tmp_path, "files.search", {"keywords": ["zzz"]}, files_roots=[root])
    assert none.ok and none.data["count"] == 0 and "didn't find" in none.text


def test_file_search_validates_and_is_bounded(tmp_path):
    root = tmp_path / "files"
    make_tree(root)
    assert call(tmp_path, "files.search", {"keywords": []}, files_roots=[root]).status == ERROR  # nothing to look for
    assert call(tmp_path, "files.search", {"keywords": ["x"]}, files_roots=[tmp_path / "missing"]).status == ERROR  # no folders
    for i in range(30):
        (root / f"report{i}.txt").write_text("x")
    r = call(tmp_path, "files.search", {"keywords": ["report"]}, files_roots=[root], files_max_results=5)
    assert r.data["count"] == 30 and len(r.data["paths"]) == 5 and "and 25 more" in r.text


def test_file_search_never_leaves_its_roots_and_never_reads_contents(tmp_path):
    root, outside = tmp_path / "allowed", tmp_path / "secret"
    root.mkdir()
    outside.mkdir()
    (outside / "passwords.txt").write_text("hunter2")
    (root / "ok.txt").write_text("hunter2")
    r = call(tmp_path, "files.search", {"keywords": ["passwords"]}, files_roots=[root])
    assert r.data["count"] == 0
    r = call(tmp_path, "files.search", {"keywords": ["ok"]}, files_roots=[root])
    assert "hunter2" not in r.text and "hunter2" not in json.dumps(r.data)  # names, sizes and dates only


def test_memory_and_task_tools_wrap_the_existing_services(tmp_path):
    init_db(tmp_path / "jarvis.db")
    db = Database(tmp_path / "jarvis.db")
    s = settings(tmp_path)
    mem = MemoryService(db, s)
    mem.add("My sister's name is Priya", source="manual")
    assert call(tmp_path, "memory.search", {"query": "sister"}, memory=mem).data["texts"] == ["Your sister's name is Priya"]
    assert "don't have anything saved about dragons" in call(tmp_path, "memory.search", {"query": "dragons"}, memory=mem).text
    assert call(tmp_path, "memory.search", {"query": "x"}).status == ERROR  # memory off
    tasks = TaskService(db)
    now = datetime.now()
    tasks.add("task", "Pay rent", due=now.replace(hour=23, minute=0) if now.hour < 22 else now + timedelta(hours=1))
    tasks.add("task", "Far away", due=now + timedelta(days=30))
    tasks.add("task", "Undated")
    tasks.add("reminder", "Stretch", due=now + timedelta(days=1, minutes=1))
    assert [x for x in call(tmp_path, "tasks.list", {"kind": "task"}, tasks=tasks).data["ids"]] and call(tmp_path, "tasks.list", {"kind": "task"}, tasks=tasks).data["count"] == 3
    assert call(tmp_path, "tasks.list", {"kind": "task", "when": "today"}, tasks=tasks).data["count"] in (0, 1)
    assert call(tmp_path, "tasks.list", {"kind": "reminder", "when": "week"}, tasks=tasks).data["count"] == 1
    assert "no overdue" in call(tmp_path, "tasks.list", {"when": "overdue"}, tasks=tasks).text


# ======================================================================== internet search
DDG_HTML = """<html><body>
<div class="result"><h2 class="result__title"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpython&amp;rut=abc">Python <b>Language</b></a></h2>
<a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpython">Python is a programming language &amp; more.</a></div>
<div class="result result--ad"><a class="result__a" href="//duckduckgo.com/y.js?ad_provider=x">Buy things</a><a class="result__snippet">ad</a></div>
<div class="result"><a class="result__a" href="https://other.org/doc">Docs</a><a class="result__snippet" href="x">Official docs.</a></div>
</body></html>"""


def web_ctx(tmp_path, handler, mode="on", **kw):
    s = settings(tmp_path, **kw)
    return s, ToolContext(s, web_mode=mode, http_transport=httpx.MockTransport(handler))


def test_duckduckgo_results_are_parsed_with_real_links_and_ads_dropped(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, text=DDG_HTML)

    s, ctx = web_ctx(tmp_path, handler)
    res = run(build_registry(s).run("web.search", {"query": "python language", "explicit": True}, ctx))
    assert res.ok and [x["url"] for x in res.sources] == ["https://example.com/python", "https://other.org/doc"]
    assert res.sources[0]["title"] == "Python Language" and "programming language & more" in res.text
    assert "duckduckgo.com" in str(seen[0].url) and parse_qs(urlparse(str(seen[0].url)).query) == {"q": ["python language"]}  # only the phrase


def test_the_provider_chain_falls_back_and_says_which_one_answered(tmp_path):
    def handler(req):
        if "duckduckgo" in str(req.url):
            return httpx.Response(503)
        return httpx.Response(200, json={"query": {"search": [{"title": "Python (programming language)", "snippet": "A <span class=\"searchmatch\">high-level</span> language"}]}})

    s, ctx = web_ctx(tmp_path, handler, web_contact="me@example.com")
    res = run(build_registry(s).run("web.search", {"query": "python", "explicit": True}, ctx))
    assert res.ok and res.data["provider"] == "wikipedia" and res.sources[0]["url"] == "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert "high-level language" in res.text and "<span" not in res.text


def test_wikipedia_is_skipped_without_your_own_contact_and_never_gets_an_invented_one(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(503) if "duckduckgo" in str(req.url) else httpx.Response(200, json={"query": {"search": []}})

    s, ctx = web_ctx(tmp_path, handler)
    res = run(build_registry(s).run("web.search", {"query": "python", "explicit": True}, ctx))
    assert res.status == ERROR and "wikipedia: ToolError" in res.text and not any("wikipedia" in str(r.url) for r in seen)  # never even contacted
    s2, ctx2 = web_ctx(tmp_path, handler, web_contact="me@example.com")
    run(build_registry(s2).run("web.search", {"query": "python", "explicit": True}, ctx2))
    wiki = [r for r in seen if "wikipedia" in str(r.url)][0]
    assert wiki.headers["user-agent"] == "JARVIS-local-assistant/0.1 (me@example.com)"  # exactly the contact YOU supplied


def test_searxng_is_used_only_when_configured(tmp_path):
    def handler(req):
        assert str(req.url).startswith("http://127.0.0.1:8888/search")
        return httpx.Response(200, json={"results": [{"title": "T", "url": "https://t.example/x", "content": "c"}]})

    s, ctx = web_ctx(tmp_path, handler, web_providers=["searxng"], searxng_url="http://127.0.0.1:8888")
    assert run(build_registry(s).run("web.search", {"query": "q", "explicit": True}, ctx)).data["provider"] == "searxng"
    s2, ctx2 = web_ctx(tmp_path, handler, web_providers=["searxng"])
    assert run(build_registry(s2).run("web.search", {"query": "q", "explicit": True}, ctx2)).status == ERROR


def test_when_every_provider_fails_the_error_is_honest(tmp_path):
    s, ctx = web_ctx(tmp_path, lambda req: httpx.Response(500))
    res = run(build_registry(s).run("web.search", {"query": "python", "explicit": True}, ctx))
    assert res.status == ERROR and "couldn't reach" in res.text and "online" in res.text


def test_no_results_is_reported_as_no_results_not_an_error(tmp_path):
    s, ctx = web_ctx(tmp_path, lambda req: httpx.Response(200, text="<html></html>") if "duck" in str(req.url) else httpx.Response(200, json={"query": {"search": []}}))
    res = run(build_registry(s).run("web.search", {"query": "qwertyzzz", "explicit": True}, ctx))
    assert res.ok and "found nothing" in res.text and res.sources == []


@pytest.mark.parametrize("bad", ["my password is hunter2", "card number 4111 1111 1111 1111", "sk-abcdefghijklmnopqrstuvwxyz1234567890", "", "   ", "x" * 300])
def test_unsafe_or_empty_search_phrases_are_refused_before_anything_is_sent(tmp_path, bad):
    sent = []
    s, ctx = web_ctx(tmp_path, lambda req: sent.append(req) or httpx.Response(200, text=DDG_HTML))
    res = run(build_registry(s).run("web.search", {"query": bad, "explicit": True}, ctx))
    assert res.status == ERROR and sent == []


def test_internet_modes(tmp_path):
    sent = []
    h = lambda req: sent.append(1) or httpx.Response(200, text=DDG_HTML)  # noqa: E731
    reg = build_registry(settings(tmp_path))
    # off: never connects, whoever asks and however they ask
    _, off = web_ctx(tmp_path, h, mode="off")
    for explicit in (True, False):
        r = run(reg.run("web.search", {"query": "python", "explicit": explicit}, off))
        assert r.status == UNAVAILABLE and "turned off" in r.text
    assert sent == []
    # server-side off beats a client asking for "on"
    s, hard = web_ctx(tmp_path, h, mode="on", web_search="off")
    assert run(build_registry(s).run("web.search", {"query": "python", "explicit": True}, hard)).status == UNAVAILABLE and sent == []
    # ask: an inferred search waits for a yes; an explicit "search the web for" does not
    _, ask = web_ctx(tmp_path, h, mode="ask")
    first = run(reg.run("web.search", {"query": "python news", "explicit": False}, ask))
    assert first.status == NEEDS_CONFIRMATION and "Only that phrase is sent" in first.text and sent == []
    assert run(reg.run("web.search", {"query": "python", "explicit": True}, ask)).ok and len(sent) == 1
    # on: inferred searches run by themselves
    _, on = web_ctx(tmp_path, h, mode="on")
    assert run(reg.run("web.search", {"query": "python news", "explicit": False}, on)).ok and len(sent) == 2


# ======================================================================== Google
CLIENT = dict(google_client_id="cid.apps.googleusercontent.com", google_client_secret="s3cret-value")


def google(tmp_path, handler=None, **kw):
    s = settings(tmp_path, **CLIENT, **kw)
    store = g.SecretStore(tmp_path / "secrets")
    acct = g.GoogleAccount(s, store, httpx.MockTransport(handler) if handler else None)
    return s, store, acct


def connect(acct, tmp_path):
    """Run the whole consent flow against a fake Google token endpoint."""
    url = acct.begin()
    state = parse_qs(urlparse(url).query)["state"][0]
    run(acct.complete("auth-code", state))


TOKEN_HANDLER_CALLS: list = []


def fake_google(req):
    url = str(req.url)
    TOKEN_HANDLER_CALLS.append((req.method, url.split("?")[0]))
    if url.startswith(g.TOKEN_URL):
        form = parse_qs(req.content.decode())
        if form["grant_type"] == ["authorization_code"]:
            assert form["code_verifier"] and form["code"] == ["auth-code"]
            return httpx.Response(200, json={"access_token": "ACCESS-1", "refresh_token": "REFRESH-1", "expires_in": 3600})
        assert form["refresh_token"] == ["REFRESH-1"]
        return httpx.Response(200, json={"access_token": "ACCESS-2", "expires_in": 3600})
    if url.startswith(g.REVOKE_URL):
        return httpx.Response(200)
    assert req.headers["authorization"].startswith("Bearer ACCESS-")
    if url.startswith(g.CAL_URL) and req.method == "GET":
        return httpx.Response(200, json={"items": [{"summary": "Standup", "start": {"dateTime": "2030-01-01T09:30:00+00:00"}}, {"summary": "Holiday", "start": {"date": "2030-01-02"}}]})
    if url.startswith(g.CAL_URL) and req.method == "POST":
        body = json.loads(req.content)
        return httpx.Response(200, json={"id": "evt1", "htmlLink": "https://calendar.google.com/event?eid=1", "summary": body["summary"]})
    if url.startswith(g.GMAIL_URL + "/m1"):
        return httpx.Response(200, json={"payload": {"headers": [{"name": "From", "value": "\"Ann Lee\" <ann@x.com>"}, {"name": "Subject", "value": "Lunch?"}]}})
    if url.startswith(g.GMAIL_URL):
        return httpx.Response(200, json={"messages": [{"id": "m1"}], "resultSizeEstimate": 3})
    return httpx.Response(404)


def test_google_is_off_until_configured_and_connected(tmp_path):
    s = settings(tmp_path)
    acct = g.GoogleAccount(s, g.SecretStore(tmp_path / "secrets"))
    assert acct.status()["configured"] is False and acct.status()["authorized"] is False
    with pytest.raises(ToolError, match="isn't set up"):
        acct.begin()
    reg = build_registry(s)
    for name in ("calendar.list", "calendar.create", "gmail.unread"):
        r = run(reg.run(name, {"when": "today", "title": "x", "start": "2030-01-01T10:00"}, ToolContext(s, google=acct), confirmed=True))
        assert r.status == UNAVAILABLE and "isn't set up" in r.text  # it never pretends to work
    s2, _, acct2 = google(tmp_path)
    r = run(build_registry(s2).run("calendar.list", {}, ToolContext(s2, google=acct2)))
    assert r.status == UNAVAILABLE and "isn't connected yet" in r.text


def test_the_sign_in_link_uses_pkce_state_and_only_the_needed_scopes(tmp_path):
    _, _, acct = google(tmp_path)
    q = parse_qs(urlparse(acct.begin()).query)
    assert q["code_challenge_method"] == ["S256"] and q["code_challenge"][0] and q["state"][0] and q["response_type"] == ["code"]
    assert q["redirect_uri"] == ["http://127.0.0.1:8000/api/integrations/google/callback"]
    scopes = q["scope"][0].split()
    assert scopes == ["https://www.googleapis.com/auth/calendar.events", "https://www.googleapis.com/auth/gmail.readonly"]  # no mail-sending scope
    assert "s3cret-value" not in acct.begin()  # the client secret never goes in a link


def test_a_bad_or_reused_state_is_rejected(tmp_path):
    _, _, acct = google(tmp_path, fake_google)
    with pytest.raises(ToolError, match="invalid or expired"):
        run(acct.complete("auth-code", "forged"))
    url = acct.begin()
    state = parse_qs(urlparse(url).query)["state"][0]
    run(acct.complete("auth-code", state))
    with pytest.raises(ToolError):
        run(acct.complete("auth-code", state))  # single use


def test_tokens_are_stored_encrypted_and_never_shown(tmp_path):
    _, store, acct = google(tmp_path, fake_google)
    connect(acct, tmp_path)
    st = acct.status()
    assert st["authorized"] and "REFRESH-1" not in json.dumps(st) and "ACCESS-1" not in json.dumps(st) and "s3cret" not in json.dumps(st)
    if sys.platform == "win32":
        raw = (tmp_path / "secrets" / "google_refresh.bin").read_bytes()
        assert b"REFRESH-1" not in raw and len(raw) > 20  # encrypted with the Windows account key
        assert g.SecretStore(tmp_path / "secrets").load("google_refresh") == "REFRESH-1"  # and survives a restart
    else:
        assert not (tmp_path / "secrets").exists()  # elsewhere: memory only, nothing written


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")
def test_dpapi_round_trip_is_real():
    blob = g.dpapi_protect(b"hello refresh token")
    assert b"hello" not in blob and g.dpapi_unprotect(blob) == b"hello refresh token"
    with pytest.raises(OSError):
        g.dpapi_unprotect(blob[:-3] + b"xyz")  # tampering is detected


def test_calendar_and_gmail_read_through_the_account(tmp_path):
    s, _, acct = google(tmp_path, fake_google)
    connect(acct, tmp_path)
    reg, ctx = build_registry(s), ToolContext(s, google=acct)
    cal = run(reg.run("calendar.list", {"when": "today"}, ctx))
    assert cal.ok and "Standup" in cal.text and "Holiday" in cal.text and "(all day)" in cal.text
    mail = run(reg.run("gmail.unread", {}, ctx))
    assert mail.ok and "Ann Lee: Lunch?" in mail.text and "about 3 unread" in mail.text


def test_creating_an_event_needs_a_yes_and_claims_success_only_with_googles_id(tmp_path):
    s, _, acct = google(tmp_path, fake_google)
    connect(acct, tmp_path)
    reg, ctx = build_registry(s), ToolContext(s, google=acct)
    posts_before = sum(1 for m, _ in TOKEN_HANDLER_CALLS if m == "POST" and "calendar" in _)
    args = {"title": "Lunch with Sam", "start": "2030-03-04T13:00", "minutes": 45}
    ask = run(reg.run("calendar.create", args, ctx))
    assert ask.status == NEEDS_CONFIRMATION and "Lunch with Sam" in ask.text and "45 minutes" in ask.text
    assert sum(1 for m, _ in TOKEN_HANDLER_CALLS if m == "POST" and "calendar" in _) == posts_before  # nothing was sent yet
    done = run(reg.run("calendar.create", args, ctx, confirmed=True))
    assert done.ok and "Lunch with Sam" in done.text and done.sources[0]["url"].startswith("https://calendar.google.com")

    s2, _, acct2 = google(tmp_path / "b", lambda r: httpx.Response(200, json={"access_token": "A", "expires_in": 3600, "refresh_token": "R"}) if str(r.url).startswith(g.TOKEN_URL) else httpx.Response(200, json={}))
    connect(acct2, tmp_path)
    res = run(build_registry(s2).run("calendar.create", args, ToolContext(s2, google=acct2), confirmed=True))
    assert res.status == ERROR and "didn't confirm" in res.text  # no event id back: no claim of success


def test_google_failures_are_explained(tmp_path):
    def handler(req):
        if str(req.url).startswith(g.TOKEN_URL):
            form = parse_qs(req.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "expires_in": 1})
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(403)

    s, store, acct = google(tmp_path, handler)
    connect(acct, tmp_path)
    acct._access = None
    r = run(build_registry(s).run("calendar.list", {}, ToolContext(s, google=acct)))
    assert r.status == ERROR and "Connect Google again" in r.text
    assert acct.authorized is False  # a revoked grant is forgotten, not retried forever


def test_disconnect_revokes_and_forgets(tmp_path):
    TOKEN_HANDLER_CALLS.clear()
    _, store, acct = google(tmp_path, fake_google)
    connect(acct, tmp_path)
    run(acct.disconnect())
    assert acct.authorized is False and store.load("google_refresh") is None
    assert not (tmp_path / "secrets" / "google_refresh.bin").exists()
    assert ("POST", g.REVOKE_URL) in TOKEN_HANDLER_CALLS


# ======================================================================== the router
@pytest.mark.parametrize(
    "text, tool, args",
    [
        ("what time is it", "datetime.now", {"what": "time"}),
        ("What's the date today?", "datetime.now", {"what": "date"}),
        ("what day is it", "datetime.now", {"what": "date"}),
        ("how much RAM do I have?", "system.info", {"topic": "memory"}),
        ("how much free space is left on my disk", "system.info", {"topic": "disk"}),
        ("what processor does this computer have", "system.info", {"topic": "cpu"}),
        ("what's my battery level", "system.info", {"topic": "battery"}),
        ("show me my system specs", "system.info", {"topic": "all"}),
        ("find my resume pdf", "files.search", {"keywords": ["resume"], "ext": "pdf"}),
        ("where is the budget spreadsheet", "files.search", {"keywords": ["budget"], "ext": "xlsx"}),
        ("search my files for invoice", "files.search", {"keywords": ["invoice"], "ext": None}),
        ("find tax documents on my computer", "files.search", {"keywords": ["tax"], "ext": None}),
        ("what do I have to do tomorrow", "tasks.list", {"when": "tomorrow"}),
        ("what's on my plate today?", "tasks.list", {"when": "today"}),
        ("do I have anything due this week", "tasks.list", {"when": "week"}),
        ("is there anything overdue", "tasks.list", {"when": "overdue"}),
        ("what's my sister called", "memory.search", {"query": "what's my sister called", "grounded": True}),
        ("do you remember my favourite colour", "memory.search", {"query": "my favourite colour"}),
        ("search the web for python tutorials", "web.search", {"query": "python tutorials", "explicit": True}),
        ("google best pizza in town", "web.search", {"query": "best pizza in town", "explicit": True}),
        ("look up rust language online", "web.search", {"query": "rust language", "explicit": True}),
        ("what's the weather today", "web.search", {"query": "what's the weather today", "explicit": False}),
        ("who won the match yesterday", "web.search", {"query": "who won the match yesterday", "explicit": False}),
        ("what's on my calendar tomorrow", "calendar.list", {"when": "tomorrow"}),
        ("do I have any meetings today", "calendar.list", {"when": "today"}),
        ("do I have any new emails", "gmail.unread", {}),
        ("check my inbox", "gmail.unread", {}),
    ],
)
def test_natural_requests_pick_the_right_tool(text, tool, args):
    p = router.route(text)
    assert p is not None and p.tool == tool and p.ask is None, f"{text!r} -> {p}"
    for k, v in args.items():
        assert p.args.get(k) == v, f"{text!r}: {k} = {p.args.get(k)!r}, wanted {v!r}"


@pytest.mark.parametrize(
    "text",
    ["tell me a joke", "write a poem about the latest news", "what is the capital of France", "explain how photosynthesis works", "I like pizza", "thanks!", "hello",
     "how are you today", "what is the meaning of life", "find the derivative of x squared", "search for happiness in small things", "where is Paris",
     "what is it like when I run", "remember that my name is Tony", "what is a computer processor", "translate good morning to French", "how does memory work in the brain",
     "who is the best footballer of all time", "what is the speed of light"],
)
def test_ordinary_conversation_is_left_to_the_model(text):
    p = router.route(text)
    if p is not None:  # a web plan is acceptable ONLY for explicitly "search for ..." style wording, and it would ask first
        assert p.tool == "web.search" and p.explicit is False, f"{text!r} -> {p}"
    assert p is None or text.startswith("search for")


def test_the_model_is_never_asked_about_time_sensitive_things_it_cannot_know():
    assert router.is_time_sensitive("who won the match yesterday") and router.is_time_sensitive("what's the latest news about Mars")
    assert not router.is_time_sensitive("write a story about the latest trends") and not router.is_time_sensitive("what is the capital of France")


def test_sending_email_is_refused_honestly():
    p = router.route("send an email to Bob about the meeting")
    assert p.say and "can't send email" in p.say and p.tool == "gmail.send"


def test_missing_details_become_clarifying_questions():
    assert router.route("search the web").ask == "What should I search for?"
    assert "file called" in router.route("find my files").ask
    p = router.route("add lunch to my calendar")
    assert p.tool == "calendar.create" and p.missing == "start" and "What day and time" in p.ask
    done = router.route("schedule a meeting with Sam tomorrow at 3pm for 30 minutes")
    assert done.tool == "calendar.create" and done.ask is None and done.args["minutes"] == 30 and done.args["start"].endswith("T15:00") and done.args["title"] == "Meeting with Sam"


def test_follow_ups_reuse_the_previous_request():
    tasks = router.route("what do I have to do today")
    assert router.route("and tomorrow?", tasks).args == {"when": "tomorrow"}
    assert router.route("what about reminders", tasks).args == {"when": "today", "kind": "reminder"}
    assert router.route("tomorrow", tasks).args["when"] == "tomorrow"
    files = router.route("find my resume pdf")
    assert router.route("and docx?", files).args == {"keywords": ["resume"], "ext": "docx"}
    assert router.route("what about invoices", files).args["keywords"] == ["invoices"]
    sysinfo = router.route("how much ram do i have")
    assert router.route("and the disk?", sysinfo).args == {"topic": "disk"}
    assert router.route("and tomorrow?") is None  # with nothing before it, there is nothing to follow


# ======================================================================== live internet (opt in: JARVIS_TEST_LIVE_WEB=1)
@pytest.mark.skipif(os.environ.get("JARVIS_TEST_LIVE_WEB") != "1", reason="uses the real internet; run with JARVIS_TEST_LIVE_WEB=1")
@pytest.mark.parametrize("provider", ["duckduckgo", "wikipedia"])
def test_live_providers_return_real_results(tmp_path, provider):
    contact = os.environ.get("JARVIS_TEST_WEB_CONTACT", "")
    if provider == "wikipedia" and not contact:
        pytest.skip("Wikipedia needs your own contact: set JARVIS_TEST_WEB_CONTACT")
    s = settings(tmp_path, web_providers=[provider], web_contact=contact)
    res = run(build_registry(s).run("web.search", {"query": "Python programming language", "explicit": True}, ToolContext(s, web_mode="on")))
    assert res.ok and res.data["provider"] == provider and len(res.sources) >= 2
    assert all(x["url"].startswith("https://") and x["title"] for x in res.sources)
    assert any("python" in (x["title"] + x["url"]).lower() for x in res.sources)
