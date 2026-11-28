"""Local API protection: other websites cannot drive JARVIS, it won't listen on the network by accident, and every
action that changes or closes something still requires its confirmation."""

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.core.security import hostname_of
from jarvis.main import create_app
from jarvis.tools.base import ERROR, NEEDS_CHOICE, NEEDS_CONFIRMATION, UNAVAILABLE, Permission
from test_chat import fake_ollama

LOCAL = "http://127.0.0.1:8000"
EVIL = "https://evil.example.com"


def make_client(tmp_path, **kw) -> TestClient:
    docs = tmp_path / "Documents"
    docs.mkdir(exist_ok=True)
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", files_roots=[docs], allowed_hosts=[], **kw)  # allowed_hosts=[]: no test-client exemption
    c = TestClient(create_app(s, httpx.MockTransport(fake_ollama())), base_url=LOCAL)
    c.docs = docs
    return c


@pytest.fixture
def c(tmp_path):
    with make_client(tmp_path) as client:
        yield client


CHAT = {"messages": [{"role": "user", "content": "create a folder named Pwned"}], "conversation_id": "conv-attack-0001"}


# ============================================================================ the Host header (DNS rebinding)
@pytest.mark.parametrize("host", ["127.0.0.1:8000", "127.0.0.1", "localhost:8000", "LOCALHOST:5173", "[::1]:8000"])
def test_requests_addressed_to_this_computer_are_answered(c, host):
    assert c.get("/api/ping", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example.com", "evil.example.com:8000", "127.0.0.1.evil.example.com", "localhost.evil.com", "192.168.1.20:8000", "10.0.0.5", "", "attacker.test:80"])
def test_a_rebound_domain_is_refused_before_anything_runs(c, host):
    r = c.get("/api/memories", headers={"host": host})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden_host"
    assert "memories" not in r.text.lower().replace("jarvis only answers", "")


def test_a_rebound_domain_cannot_read_or_change_anything(c):
    h = {"host": "rebind.attacker.com:8000", "origin": "http://rebind.attacker.com:8000"}  # after rebinding it even looks same-origin
    assert c.get("/api/conversations", headers=h).status_code == 403
    assert c.post("/api/chat", json=CHAT, headers=h).status_code == 403
    assert not (c.docs / "Pwned").exists()


def test_extra_hosts_can_be_allowed_explicitly(tmp_path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", files_roots=[docs], allowed_hosts=["jarvis.lan:8000"])
    with TestClient(create_app(s, httpx.MockTransport(fake_ollama())), base_url=LOCAL) as client:
        assert client.get("/api/ping", headers={"host": "jarvis.lan:8000"}).status_code == 200
        assert client.get("/api/ping", headers={"host": "other.lan:8000"}).status_code == 403


def test_hostname_parsing():
    assert [hostname_of(h) for h in ("a.com:80", "A.com", "[::1]:8000", "127.0.0.1:8000", "")] == ["a.com", "a.com", "::1", "127.0.0.1", ""]


# ============================================================================ the Origin header (cross-site forgery)
@pytest.mark.parametrize("method, path", [("post", "/api/chat"), ("post", "/api/chat/stream"), ("post", "/api/memories"), ("post", "/api/tasks"), ("delete", "/api/memories?confirm=true"),
                                          ("delete", "/api/conversations?confirm=true"), ("post", "/api/automation/stop"), ("post", "/api/assistant/test-notification"),
                                          ("post", "/api/integrations/google/connect"), ("delete", "/api/integrations/google"), ("patch", "/api/memories/1")])
def test_other_websites_cannot_change_anything(c, method, path):
    r = c.request(method.upper(), path, headers={"origin": EVIL, "content-type": "text/plain"}, content='{"x":1}')
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden_origin", (method, path)


def test_the_real_attack_a_malicious_page_asks_jarvis_to_act(c):
    """A page at evil.example.com does fetch('http://127.0.0.1:8000/api/chat', {method:'POST', body: ...}) with a
    text/plain body (which browsers send without any permission check), then sends 'yes' to confirm."""
    attack = {"content-type": "text/plain", "origin": EVIL, "sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"}
    import json

    first = c.post("/api/chat", content=json.dumps(CHAT), headers=attack)
    confirm = c.post("/api/chat", content=json.dumps({**CHAT, "messages": [{"role": "user", "content": "yes"}]}), headers=attack)
    assert first.status_code == 403 and confirm.status_code == 403
    assert not (c.docs / "Pwned").exists()
    assert c.get("/api/automation/log").json()["items"] == []  # nothing was even attempted


def test_a_request_with_a_null_origin_or_marked_cross_site_is_refused(c):
    assert c.post("/api/chat", json=CHAT, headers={"origin": "null"}).status_code == 403  # sandboxed iframes, file:// pages
    assert c.post("/api/chat", json=CHAT, headers={"sec-fetch-site": "cross-site"}).status_code == 403  # no Origin, but the browser says cross-site


@pytest.mark.parametrize("origin", [LOCAL, "http://localhost:8000", "http://127.0.0.1:5173", "http://localhost:5173"])
def test_jarvis_own_pages_and_the_dev_server_work(c, origin):
    host = origin.split("//")[1] if origin.endswith(":8000") else "127.0.0.1:8000"  # the Vite dev proxy forwards to :8000
    r = c.post("/api/chat", json=CHAT, headers={"origin": origin, "host": host})
    assert r.status_code == 200, (origin, r.text)


def test_programs_without_an_origin_header_still_work(c):
    assert c.post("/api/chat", json=CHAT).status_code == 200  # curl, scripts, the desktop shell's own checks
    assert (c.docs / "Pwned").is_dir()


def test_reading_from_another_site_gets_no_cors_permission(c):
    r = c.get("/api/memories", headers={"origin": EVIL})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}  # the browser will not hand the answer to that page
    pre = c.options("/api/chat", headers={"origin": EVIL, "access-control-request-method": "POST", "access-control-request-headers": "content-type"})
    assert "access-control-allow-origin" not in {k.lower() for k in pre.headers}


def test_the_wake_word_socket_checks_the_host_too(c):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/api/wake/ws", headers={"host": "evil.example.com"}):
            pass


# ============================================================================ headers
def test_security_headers_are_on_every_response(c):
    for r in (c.get("/api/ping"), c.get("/api/health"), c.get("/api/memories")):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"


def test_the_web_ui_gets_a_content_security_policy(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>JARVIS</title>")
    docs = tmp_path / "Documents"
    docs.mkdir()
    s = Settings(data_dir=tmp_path, frontend_dist=dist, files_roots=[docs], allowed_hosts=[])
    with TestClient(create_app(s, httpx.MockTransport(fake_ollama())), base_url=LOCAL) as client:
        page = client.get("/")
        csp = page.headers["content-security-policy"]
        assert page.status_code == 200 and "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
        assert "script-src 'self' blob:" in csp and "unsafe-eval" not in csp
        assert "content-security-policy" not in client.get("/api/ping").headers  # JSON answers don't need one


# ============================================================================ not listening on the network by accident
def test_binding_to_the_network_is_refused_without_an_explicit_opt_in():
    for host in ("0.0.0.0", "192.168.1.5", "::"):
        with pytest.raises(SystemExit, match="no login"):
            Settings(host=host).check_bind()
    for host in ("127.0.0.1", "localhost", "::1"):
        Settings(host=host).check_bind()  # fine
    Settings(host="0.0.0.0", allow_remote_access=True).check_bind()  # only if you explicitly say so


def test_computer_control_is_off_whenever_the_api_is_reachable_from_elsewhere(tmp_path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", files_roots=[docs], host="0.0.0.0", allow_remote_access=True, allowed_hosts=["testserver"])
    with TestClient(create_app(s, httpx.MockTransport(fake_ollama()))) as client:
        r = client.post("/api/chat", json=CHAT)
        assert "disabled while JARVIS accepts connections from other computers" in r.json()["message"]["content"]
        assert not (docs / "Pwned").exists()


# ============================================================================ confirmation can never be skipped
def _registry_world(tmp_path):
    from test_automation import World

    return World(tmp_path, automation_desktop=True)


def test_every_tool_that_changes_something_refuses_to_run_without_a_yes(tmp_path):
    """A systematic check over the WHOLE registry, not a hand-picked list: anything not 'safe' (or that writes to an
    account) must come back as 'needs confirmation' (or fail validation), never as a success, when no yes was given."""
    w = _registry_world(tmp_path)
    (w.docs / "victim.txt").write_text("keep")
    (w.docs / "dest").mkdir()
    args = {
        "app.close": {"name": "notepad"}, "app.force_close": {"name": "notepad"}, "system.lock": {}, "files.rename": {"target": "victim.txt", "new_name": "x.txt"},
        "files.move": {"target": "victim.txt", "destination": "dest"}, "files.trash": {"target": "victim.txt"}, "files.organize": {"folder": "documents"}, "files.undo": {},
        "desktop.type": {"text": "hi"}, "desktop.press": {"keys": "ctrl+s"}, "desktop.click": {"x": 400, "y": 400}, "calendar.create": {"title": "t", "start": "2031-01-01T10:00"},
        "automation.workflow": {"title": "t", "steps": [{"tool": "files.create_folder", "args": {"name": "A"}, "label": "a"}, {"tool": "files.create_folder", "args": {"name": "B"}, "label": "b"}]},
    }
    checked = []
    for t in w.reg._tools.values():
        needs = t.permission == Permission.EXTERNAL_WRITE or t.risk != "safe"
        if not needs:
            continue
        assert t.name in args, f"{t.name} is sensitive/destructive but this safety test has no example for it"
        r = w.call(t.name, args[t.name])
        assert r.status in (NEEDS_CONFIRMATION, ERROR, NEEDS_CHOICE, UNAVAILABLE), f"{t.name} ran without a yes: {r.status} {r.text}"
        checked.append(t.name)
    assert (w.docs / "victim.txt").read_text() == "keep" and not (w.docs / "A").exists() and w.hub.controller.last is None
    assert len(checked) >= 12


def test_confirmation_cannot_be_bypassed_by_marking_the_arguments_as_prepared(tmp_path):
    """The internal '_prepared' marker only skips re-checking facts; it must not skip the yes."""
    w = _registry_world(tmp_path)
    (w.docs / "victim.txt").write_text("keep")
    r = w.call("files.trash", {"target": "victim.txt", "path": str(w.docs / "victim.txt"), "name_shown": "victim.txt", "_prepared": True})
    assert r.status == NEEDS_CONFIRMATION and (w.docs / "victim.txt").exists()


# ============================================================================ TLS
def test_https_services_always_verify_certificates_and_local_http_skips_tls():
    import ssl

    from jarvis.core import tls
    from jarvis.services.ollama import make_client

    ctx = tls.context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname and tls.context() is ctx  # verified, built once, shared
    assert tls.verify_for("https://example.com") is ctx and tls.verify_for("HTTPS://example.com") is ctx
    assert tls.verify_for("http://127.0.0.1:11434") is False  # plain local http has no TLS to set up
    remote = make_client(Settings(ollama_base_url="https://ollama.example.com"))
    assert remote._transport._pool._ssl_context.verify_mode == ssl.CERT_REQUIRED  # a remote Ollama over https is still verified
