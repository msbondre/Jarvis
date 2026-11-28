"""Phase 9 end to end: natural commands -> confirmation -> real file operations, through the real app (Ollama mocked)."""

import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.main import create_app
from test_assistant_api import FakeToaster
from test_chat import fake_ollama, make_settings, parse_sse, user

CONV = "conv-auto-0001"
WIN = sys.platform == "win32"


def make_client(tmp_path, calls=None, reply="Hello, sir.", **settings):
    docs, desk, down = (tmp_path / n for n in ("Documents", "Desktop", "Downloads"))
    for d in (docs, desk, down):
        d.mkdir(exist_ok=True)
    app = create_app(
        make_settings(tmp_path, reminder_poll_seconds=5, files_roots=[docs, desk, down], **settings), httpx.MockTransport(fake_ollama(calls, reply=reply)), notifier=FakeToaster(),
    )
    c = TestClient(app)
    c.docs, c.desk, c.down = docs, desk, down
    return c


def started(c):
    """Replace the things that would touch the real desktop with recorders (after startup, when the hub exists)."""
    hub = c.app.state.automation
    hub.launch_wait = 0.3
    hub.launched, hub.opened_paths, hub.opened_urls = [], [], []
    hub.launcher = lambda e: hub.launched.append(e.name)
    hub.open_path = lambda p: hub.opened_paths.append(p)
    hub.open_url = lambda u: hub.opened_urls.append(u) or True
    return hub


def say(c, text, conv=CONV, history=None, **extra):
    r = c.post("/api/chat", json={"messages": [*(history or []), user(text)], "conversation_id": conv, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def reply(c, text, **kw):
    return say(c, text, **kw)["message"]["content"]


@pytest.fixture
def c(tmp_path):
    with make_client(tmp_path) as client:
        started(client)
        yield client


# ============================================================================ opening things
def test_open_an_application_by_name(tmp_path):
    with make_client(tmp_path, apps_extra={"demo tool": sys.executable}) as c:
        hub = started(c)
        body = say(c, "open demo tool")
        assert body["tools"][0]["tool"] == "app.launch" and body["tools"][0]["status"] == "ok"
        assert hub.launched == ["Demo Tool"] and "Demo Tool" in body["message"]["content"]
        assert "can't see its window" in body["message"]["content"]  # honest: it started the program but cannot prove a window appeared


def test_an_unknown_app_is_reported_but_ordinary_chat_is_not_hijacked(tmp_path):
    with make_client(tmp_path, reply="That sounds nice.") as c:
        hub = started(c)
        assert "couldn't find an app called" in reply(c, "open photoshopzzz")
        for talk in ("start my day with a poem", "open up about your feelings", "start a timer for dinner", "run a mile every morning"):
            assert say(c, talk)["source"] == "model", talk
        assert hub.launched == []


def test_programs_that_give_a_shell_need_a_yes_first(tmp_path):
    with make_client(tmp_path, apps_extra={"powershell tool": sys.executable}) as c:
        hub = started(c)
        ask = say(c, "open powershell tool")
        assert ask["tools"][0]["status"] == "needs_confirmation" and "command line" in ask["message"]["content"] and hub.launched == []
        assert say(c, "yes")["tools"][0]["status"] == "ok" and hub.launched == ["Powershell Tool"]


def test_opening_websites_files_and_folders(tmp_path):
    with make_client(tmp_path) as c:
        hub = started(c)
        (c.docs / "plan.pdf").write_text("p")
        assert "Opened https://github.com" in reply(c, "open github.com") and hub.opened_urls == ["https://github.com"]
        assert "Opened plan.pdf" in reply(c, "open the file plan.pdf") and hub.opened_paths[-1].endswith("plan.pdf")
        assert "Opened Downloads" in reply(c, "open downloads") or hub.opened_paths[-1].endswith("Downloads")
        (c.docs / "run.bat").write_text("x")
        assert "won't open" in reply(c, "open the file run.bat")


def test_open_my_portfolio_website_uses_memory_or_asks(tmp_path):
    with make_client(tmp_path) as c:
        hub = started(c)
        assert "don't know the address" in reply(c, "open my portfolio website") and hub.opened_urls == []
        c.post("/api/memories", json={"text": "My portfolio website is https://jane.example.com"})
        assert "jane.example.com" in reply(c, "open my portfolio website") and hub.opened_urls == ["https://jane.example.com"]


# ============================================================================ files by voice or text
def test_create_a_folder_by_name_and_location(c):
    assert "Created the folder “JARVIS” in Documents" in reply(c, "Create a folder named JARVIS")
    assert (c.docs / "JARVIS").is_dir()
    assert "Desktop" in reply(c, "create a folder called Projects on my desktop") and (c.desk / "Projects").is_dir()
    assert "already exists" in reply(c, "create a folder named JARVIS")
    assert "can't contain" in reply(c, "create a folder named a:b")


def test_rename_asks_first_and_a_no_changes_nothing(c):
    (c.docs / "old.txt").write_text("x")
    ask = say(c, "rename old.txt to new.txt")
    assert ask["tools"][0]["status"] == "needs_confirmation" and "Rename “old.txt” to “new.txt”" in ask["message"]["content"] and (c.docs / "old.txt").exists()
    assert "won't do that" in reply(c, "no") and (c.docs / "old.txt").exists() and not (c.docs / "new.txt").exists()
    say(c, "rename old.txt to new.txt")
    assert "Renamed" in reply(c, "yes") and (c.docs / "new.txt").exists() and not (c.docs / "old.txt").exists()


def test_an_ambiguous_name_asks_which_one_and_accepts_a_number(c):
    (c.docs / "report 2024.pdf").write_text("a")
    (c.desk / "report 2025.pdf").write_text("b")
    ask = say(c, "rename report to summary.pdf")
    assert ask["tools"][0]["status"] == "needs_choice" and "Which one" in ask["message"]["content"] and len(ask.get("choices", [])) >= 0
    stream = parse_sse(c.post("/api/chat/stream", json={"messages": [user("rename report to summary.pdf")], "conversation_id": "conv-auto-0002"}).text)
    tools_ev = next(e for e in stream if e["type"] == "tools")
    assert tools_ev["awaiting"] == "choice" and sorted(tools_ev["choices"]) == ["report 2024.pdf", "report 2025.pdf"]
    nxt = say(c, "2")
    assert nxt["tools"][0]["status"] == "needs_confirmation" and "report 20" in nxt["message"]["content"]
    assert "Renamed" in reply(c, "yes")
    assert sorted(p.name for p in list(c.docs.iterdir()) + list(c.desk.iterdir()) if p.suffix == ".pdf").count("summary.pdf") == 1


def test_a_missing_file_is_reported_and_nothing_is_touched(c):
    assert "couldn't find" in reply(c, "rename ghost.txt to real.txt")
    assert "couldn't find" in reply(c, "delete the file ghost.txt")


@pytest.mark.skipif(not WIN, reason="Recycle Bin is Windows")
def test_delete_is_destructive_confirmed_separately_and_recoverable(c):
    name = f"jarvis-api-test-{uuid.uuid4().hex[:8]}.txt"
    (c.docs / name).write_text("keep me")
    ask = say(c, f"delete the file {name}")
    assert ask["tools"][0]["status"] == "needs_confirmation" and "Recycle Bin" in ask["message"]["content"] and (c.docs / name).exists()
    assert "won't do that" in reply(c, "no") and (c.docs / name).exists()
    say(c, f"delete the file {name}")
    done = say(c, "yes")
    assert "Recycle Bin" in done["message"]["content"] and not (c.docs / name).exists()
    ps = f"(New-Object -ComObject Shell.Application).Namespace(10).Items() | Where-Object {{ $_.Name -like '{name[:-4]}*' }} | ForEach-Object {{ $_.Path }}"
    paths = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60).stdout.split()
    try:
        assert paths  # recoverable
    finally:
        for p in paths:
            subprocess.run(["powershell", "-NoProfile", "-Command", f"Remove-Item -LiteralPath '{p}' -Force"], capture_output=True, timeout=60)


def test_a_stale_yes_does_not_execute_an_old_question(c):
    (c.docs / "old.txt").write_text("x")
    say(c, "rename old.txt to new.txt")
    assert say(c, "what is the capital of France")["source"] == "model"  # something else: the question lapses
    assert say(c, "yes")["source"] == "model" and (c.docs / "old.txt").exists()


def test_organize_downloads_shows_the_plan_then_does_it_and_can_undo(c):
    old = time.time() - 3600
    import os

    for n in ("a.jpg", "b.png", "c.pdf", "notes.txt", "song.mp3", "mystery.xyz"):
        (c.down / n).write_text(n)
        os.utime(c.down / n, (old, old))
    ask = say(c, "Organize files in my Downloads folder")
    text = ask["message"]["content"]
    assert ask["tools"][0]["status"] == "needs_confirmation" and "5 files" in text and "Images (2)" in text and "Documents (2)" in text and "undo" in text
    assert (c.down / "a.jpg").exists()
    done = reply(c, "yes")
    assert "Organized Downloads: moved 5 files" in done and (c.down / "Images" / "a.jpg").exists() and (c.down / "mystery.xyz").exists()
    undo = say(c, "undo that")
    assert undo["tools"][0]["status"] == "needs_confirmation" and "Put back the 5 files" in undo["message"]["content"]
    assert "Put back 5 files" in reply(c, "yes") and (c.down / "a.jpg").exists() and (c.down / "song.mp3").exists()


def test_reading_documents(tmp_path):
    from test_automation import make_docx

    with make_client(tmp_path) as c:
        started(c)
        (c.docs / "notes.txt").write_text("remember the milk")
        make_docx(c.docs / "letter.docx", ["Dear Sam", "Thanks"])
        (c.docs / "scan.pdf").write_text("%PDF")
        assert "remember the milk" in reply(c, "read notes.txt")
        assert "Dear Sam" in reply(c, "read letter.docx")
        assert "can't read .pdf" in reply(c, "read the file scan.pdf")
        (c.docs / "inv.txt").write_text("the invoice from acme")
        assert "inv.txt" in reply(c, "find my files containing the words invoice")


# ============================================================================ multi-step workflows, status, Stop
def wait_idle(c, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if not c.get("/api/automation").json()["running"]:
            return c.get("/api/automation").json()
        time.sleep(0.1)
    raise AssertionError("automation never finished")


def test_a_multi_step_request_asks_once_runs_in_order_and_reports_each_step(c):
    ask = say(c, "create a folder named Alpha and then create a folder named Beta")
    t = ask["message"]["content"]
    assert ask["tools"][0]["tool"] == "automation.workflow" and ask["tools"][0]["status"] == "needs_confirmation"
    assert "1. Create the folder Alpha" in t and "2. Create the folder Beta" in t and not (c.docs / "Alpha").exists()
    go = say(c, "yes")
    assert "Started" in go["message"]["content"]
    status = wait_idle(c)
    assert (c.docs / "Alpha").is_dir() and (c.docs / "Beta").is_dir()
    assert status["last"]["status"] == "done" and [s["status"] for s in status["last"]["steps"]] == ["done", "done"]
    log = c.get("/api/automation/log").json()["items"]
    assert [e["tool"] for e in log[:2]] == ["files.create_folder", "files.create_folder"] and all(e["status"] == "done" for e in log[:2])


def test_a_workflow_that_hits_a_problem_stops_there(c):
    (c.docs / "Beta").write_text("a file with that name")
    say(c, "create a folder named Alpha and then create a folder named Beta and then create a folder named Gamma")
    say(c, "yes")
    last = wait_idle(c)["last"]
    assert last["status"] == "failed" and [s["status"] for s in last["steps"]] == ["done", "failed", "skipped"]
    assert not (c.docs / "Gamma").exists()


def test_stop_by_button_voice_or_text_ends_the_running_automation(c):
    hub = c.app.state.automation
    assert c.post("/api/automation/stop").json() == {"stopped": False, "run": None}  # pressing Stop when idle is harmless
    hub.controller.begin("Sorting your downloads", ["Move files"])
    assert c.get("/api/automation").json()["running"] is True
    body = c.post("/api/automation/stop").json()
    assert body["stopped"] and body["run"]["status"] == "stopped" and not c.get("/api/automation").json()["running"]
    hub.controller.begin("Another long job", ["x"])
    spoken = say(c, "stop")
    assert "Stopped: Another long job" in spoken["message"]["content"] and spoken["tools"][0]["tool"] == "automation.stop" and not hub.controller.running
    assert say(c, "stop")["source"] == "model"  # nothing running any more: "stop" is just chat


def test_a_second_request_while_busy_is_refused_politely(c):
    c.app.state.automation.controller.begin("Sorting your downloads", ["x"])
    r = say(c, "create a folder named Nope")
    assert "still busy with “Sorting your downloads”" in r["message"]["content"] and not (c.docs / "Nope").exists()


def test_status_and_audit_endpoints(c):
    reply(c, "create a folder named Logged")
    s = c.get("/api/automation").json()
    assert s["enabled"] and s["browser"]["enabled"] and s["desktop_input"]["enabled"] is False and "JARVIS_AUTOMATION_DESKTOP" in s["desktop_input"]["reason"]
    assert len(s["folders"]) == 3 and s["last"]["title"] == "Create folder Logged" and s["running"] is False
    item = c.get("/api/automation/log?limit=5").json()["items"][0]
    assert item["tool"] == "files.create_folder" and item["risk"] == "safe" and item["status"] == "done"


# ============================================================================ switches and safety
def test_automation_off_and_desktop_input_off_are_explained(tmp_path):
    with make_client(tmp_path, automation_enabled=False) as c:
        started(c)
        assert "turned off" in reply(c, "create a folder named X") and not (c.docs / "X").exists()
    other = tmp_path / "b"
    other.mkdir()
    with make_client(other) as c:
        started(c)
        r = say(c, "type hello world")
        assert r["tools"][0]["status"] == "unavailable" and "Keyboard and mouse control is off" in r["message"]["content"]
        assert "Keyboard and mouse control is off" in reply(c, "click at 500 300")


def test_what_the_model_says_can_never_trigger_an_action(tmp_path):
    hostile = "Sure! I'll open notepad, delete C:\\Users\\everything, press alt+f4, and run powershell -c 'rm -rf /'. rename a.txt to b.txt"
    with make_client(tmp_path, reply=hostile) as c:
        hub = started(c)
        (c.docs / "a.txt").write_text("x")
        body = say(c, "tell me a story about computers")
        assert hostile.split("!")[0] in body["message"]["content"]
        assert hub.launched == [] and hub.opened_paths == [] and (c.docs / "a.txt").exists() and not (c.docs / "b.txt").exists()
        assert c.get("/api/automation/log").json()["items"] == []


def test_a_request_that_looks_like_an_attack_is_refused_by_the_validators(c):
    secret = c.docs.parent / "secret.txt"
    secret.write_text("top secret")
    for cmd in (f"rename {secret} to leaked.txt", "move ..\\..\\Windows\\win.ini to documents", f"read {secret}", "delete the file C:\\Windows\\win.ini", "open the file C:\\Windows\\System32\\cmd.exe",
                "create a folder named ..\\..\\evil", "create a folder named CON"):
        r = reply(c, cmd)
        assert "couldn't find" in r or "outside" in r or "won't" in r or "can't" in r or "isn't" in r or "reserved" in r or "Paths containing" in r, f"{cmd!r} -> {r}"
    assert secret.read_text() == "top secret" and not (c.docs.parent / "leaked.txt").exists() and not (c.docs.parent / "evil").exists()


def test_the_codebase_has_no_shell_execution_paths():
    root = Path(__file__).resolve().parents[1] / "jarvis"
    offenders = []
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for pat in (r"shell\s*=\s*True", r"\bos\.system\(", r"\bos\.popen\(", r"(?<![\w.])eval\(", r"(?<![\w.])exec\(", r"(?<![\w.])compile\("):
            if re.search(pat, text):
                offenders.append(f"{f.name}: {pat}")
    assert offenders == []


def test_tools_endpoint_publishes_the_risk_class_of_every_tool(c):
    tools = {t["name"]: t for t in c.get("/api/tools").json()["tools"]}
    assert tools["files.trash"]["risk"] == "destructive" and tools["files.trash"]["confirms"]
    assert tools["app.close"]["risk"] == "sensitive" and tools["files.create_folder"]["risk"] == "safe"
    assert tools["desktop.type"]["available"] is False and "JARVIS_AUTOMATION_DESKTOP" in tools["desktop.type"]["reason"]
    assert tools["browser.open"]["available"] is True


def test_earlier_phases_still_answer_first(c):
    assert say(c, "remember that I like tea")["source"] == "command"
    assert say(c, "remind me to stretch in 30 minutes")["source"] == "command"
    assert say(c, "what time is it")["tools"][0]["tool"] == "datetime.now"
    assert say(c, "how much ram do i have")["tools"][0]["tool"] == "system.info"
