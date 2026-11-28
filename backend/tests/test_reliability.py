"""Failure handling and clean shutdown."""

import logging
import time
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.core.config import Settings
from jarvis.main import create_app
from test_automation import World, make_xlsx
from test_chat import fake_ollama


def settings(tmp_path, **kw):
    docs = tmp_path / "Documents"
    docs.mkdir(exist_ok=True)
    return Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", files_roots=[docs], **kw)


def test_a_spreadsheet_that_tries_an_entity_expansion_attack_is_refused_quickly(tmp_path):
    w = World(tmp_path)
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "lol"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
        '<!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;"><!ENTITY e "&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;"><!ENTITY f "&e;&e;&e;&e;&e;&e;&e;&e;&e;&e;">]>'
        "<sst xmlns='x'><si><t>&f;</t></si></sst>"
    )
    with zipfile.ZipFile(w.docs / "evil.xlsx", "w") as z:
        z.writestr("xl/sharedStrings.xml", bomb)
        z.writestr("xl/worksheets/sheet1.xml", "<worksheet xmlns='x'><sheetData/></worksheet>")
    t0 = time.perf_counter()
    r = w.call("files.read", {"target": "evil.xlsx"})
    assert r.status == "error" and "unsafe XML" in r.text and time.perf_counter() - t0 < 1.0
    assert w.call("files.search_content", {"words": ["lol"]}).data["count"] == 0  # and content search skips it quietly
    make_xlsx(w.docs / "good.xlsx", [["Item", "Cost"], ["Rent", "1200"]])
    assert "Rent\t1200" in w.call("files.read", {"target": "good.xlsx"}).text  # normal spreadsheets are unaffected


def test_an_unexpected_server_error_is_a_clean_json_answer_never_a_stack_trace(tmp_path, caplog):
    app = create_app(settings(tmp_path), httpx.MockTransport(fake_ollama()))

    @app.get("/api/boom")
    async def boom():
        raise ValueError("secret value C:\\Users\\someone\\private.txt token=abc123")

    with TestClient(app, raise_server_exceptions=False) as c, caplog.at_level(logging.ERROR, logger="jarvis"):
        r = c.get("/api/boom")
        assert r.status_code == 500 and r.json() == {"error": {"code": "internal_error", "message": "Something went wrong inside JARVIS. The details are in the log."}}
        assert "abc123" not in r.text and "Traceback" not in r.text and "private.txt" not in r.text
        assert "abc123" not in caplog.text  # not in the log either: type and route only
        assert "unhandled ValueError on GET /api/boom" in caplog.text
        assert c.get("/api/ping").status_code == 200  # and the server carries on


def test_a_damaged_database_stops_startup_with_a_clear_instruction(tmp_path, caplog):
    (tmp_path / "jarvis.db").write_bytes(b"this is definitely not a sqlite database" * 50)
    app = create_app(settings(tmp_path), httpx.MockTransport(fake_ollama()))
    with caplog.at_level(logging.CRITICAL, logger="jarvis"):
        with pytest.raises(RuntimeError, match="Database problem"):
            with TestClient(app):
                pass
    assert "restore.ps1" in caplog.text and "backups" in caplog.text  # tells the user how to recover
    assert (tmp_path / "jarvis.db").read_bytes().startswith(b"this is definitely")  # and it did not touch their file


def test_shutdown_releases_the_database_file(tmp_path):
    with TestClient(create_app(settings(tmp_path), httpx.MockTransport(fake_ollama()))) as c:
        c.post("/api/memories", json={"text": "I like tea"})
        assert c.get("/api/memories").json()["count"] == 1
    moved = tmp_path / "moved.db"
    (tmp_path / "jarvis.db").rename(moved)  # fails on Windows if any connection still holds the file
    moved.rename(tmp_path / "jarvis.db")
    with TestClient(create_app(settings(tmp_path), httpx.MockTransport(fake_ollama()))) as c:
        assert c.get("/api/memories").json()["items"][0]["text"] == "You like tea"  # and nothing was lost


def test_shutdown_stops_a_running_automation_and_the_scheduler(tmp_path):
    with TestClient(create_app(settings(tmp_path), httpx.MockTransport(fake_ollama()))) as c:
        hub = c.app.state.automation
        sched = c.app.state.scheduler
        hub.controller.begin("Long job", ["x"])
        run = hub.controller.current
        assert hub.controller.running
        for _ in range(40):
            if sched.running:
                break
            time.sleep(0.05)
        assert sched.running
    assert run.status == "stopped" and run.abort.is_set()  # closing JARVIS ends whatever it was doing
    assert not sched.running


def test_ollama_going_away_mid_conversation_is_reported_and_recovers(tmp_path):
    state = {"up": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if not state["up"]:
            raise httpx.ConnectError("refused")
        return fake_ollama()(request)

    with TestClient(create_app(settings(tmp_path), httpx.MockTransport(handler))) as c:
        body = {"messages": [{"role": "user", "content": "Hello there"}], "conversation_id": "conv-rel-0001"}
        assert c.post("/api/chat", json=body).status_code == 200
        state["up"] = False
        r = c.post("/api/chat", json=body)
        assert r.status_code == 503 and r.json()["error"]["code"] == "ollama_unavailable"
        assert "Ollama" in r.json()["error"]["message"] and c.get("/api/ping").status_code == 200  # JARVIS itself is fine
        assert c.post("/api/memories", json={"text": "I like tea"}).status_code == 201  # and memory still works with no model
        state["up"] = True
        c.app.state.ollama._status_cache = None
        assert c.post("/api/chat", json=body).status_code == 200  # back as soon as Ollama is


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="uses the Windows console Ctrl+Break")
def test_a_real_server_process_exits_promptly_and_cleanly_even_with_the_ui_connected(tmp_path):
    """Regression: with the web UI's always-open event stream, Ctrl+C used to hang forever (and keep the database locked)."""
    import os
    import signal
    import socket
    import subprocess
    import sys
    import threading

    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    docs = tmp_path / "Documents"
    docs.mkdir()
    env = {**os.environ, "JARVIS_DATA_DIR": str(tmp_path / "data"), "JARVIS_PORT": str(port), "JARVIS_FILES_ROOTS": f'["{docs.as_posix()}"]'}
    err = open(tmp_path / "err.txt", "w")
    proc = subprocess.Popen([sys.executable, "-m", "jarvis"], env=env, stdout=subprocess.DEVNULL, stderr=err, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            try:
                if httpx.get(base + "/api/ping", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.25)
        else:
            pytest.fail("the server never started")
        assert httpx.post(base + "/api/memories", json={"text": "I like tea"}).status_code == 201
        connected = threading.Event()

        def hold_stream():
            try:
                with httpx.stream("GET", base + "/api/events", timeout=None) as r:
                    connected.set()
                    for _ in r.iter_lines():
                        pass
            except httpx.HTTPError:
                pass

        threading.Thread(target=hold_stream, daemon=True).start()
        assert connected.wait(10)
        t0 = time.perf_counter()
        os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
        proc.wait(timeout=10)  # raises if it hangs
        took = time.perf_counter() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
        err.close()
    log = (tmp_path / "err.txt").read_text(errors="replace")
    assert took < 5, f"took {took:.1f} s to stop"
    assert "Traceback" not in log and "Exception in ASGI application" not in log and "JARVIS stopped" in log
    db = tmp_path / "data" / "jarvis.db"
    db.rename(tmp_path / "m.db")  # raises PermissionError if the process left the file locked
    (tmp_path / "m.db").rename(db)


def test_importing_the_app_module_has_no_side_effects(tmp_path):
    """It used to open the log file in your real data folder (and collide with a running JARVIS) just by being imported."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "JARVIS_DATA_DIR": str(tmp_path / "data")}
    code = "import jarvis.main, logging; print(len(logging.getLogger('jarvis').handlers))"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60, check=False)
    assert out.stdout.strip() == "0" and not (tmp_path / "data").exists(), out.stderr
    lazy = subprocess.run([sys.executable, "-c", "import jarvis.main as m; a = m.app; print(type(a).__name__, m.app is a)"], env=env, capture_output=True, text=True, timeout=60, check=False)
    assert lazy.stdout.split() == ["FastAPI", "True"], lazy.stderr  # `uvicorn jarvis.main:app` still works, built once on first use


def test_log_rotation_survives_another_process_holding_the_file(tmp_path):
    import logging

    from jarvis.core.logging import SafeRotatingFileHandler

    path = tmp_path / "jarvis.log"
    handler = SafeRotatingFileHandler(path, maxBytes=500, backupCount=2, encoding="utf-8")
    errors = []
    handler.handleError = lambda record: errors.append(record)  # the stock handler calls this on every line once rotation fails
    log = logging.getLogger("jarvis.test.rotation")
    log.propagate = False
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        with open(path, "rb"):  # "another process" holding the log open: renaming it now fails on Windows
            for i in range(40):
                log.info("line %d %s", i, "x" * 40)
        assert errors == []  # no error storm
        assert "line 39" in path.read_text(encoding="utf-8")  # and nothing was lost
    finally:
        log.removeHandler(handler)
        handler.close()
