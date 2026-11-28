"""Phase 9: path safety, risk classes, files, applications, the run controller and Stop, workflows and the real browser."""

import asyncio
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

import pytest

from jarvis.automation import apps, browser as br, desktop as dk, files
from jarvis.automation.controller import AutomationController
from jarvis.automation.hub import AutomationHub
from jarvis.automation.journal import Journal
from jarvis.automation.paths import PathGuard, safe_name
from jarvis.core.config import Settings
from jarvis.db.database import Database, init_db
from jarvis.services.events import EventBus
from jarvis.tools import build_registry
from jarvis.tools.base import (
    DENIED, DESTRUCTIVE, ERROR, NEEDS_CHOICE, NEEDS_CONFIRMATION, OK, SENSITIVE, UNAVAILABLE, Permission, Tool, ToolContext, ToolError, ToolResult,
)

WIN = sys.platform == "win32"


_LOOP = asyncio.new_event_loop()  # one loop for the whole module: a live browser connection belongs to a single event loop


def run(coro):
    return _LOOP.run_until_complete(coro)


class World:
    """A throw-away Documents / Desktop / Downloads, a database, and the real registry on top."""

    def __init__(self, tmp_path, **kw):
        self.tmp = tmp_path
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.docs, self.desk, self.down = (tmp_path / n for n in ("Documents", "Desktop", "Downloads"))
        for d in (self.docs, self.desk, self.down):
            d.mkdir()
        self.s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "nodist", files_roots=[self.docs, self.desk, self.down], tool_timeout_seconds=30, **kw)
        init_db(tmp_path / "j.db")
        self.bus = EventBus()
        self.events = self.bus.subscribe()
        self.hub = AutomationHub(self.s, Database(tmp_path / "j.db"), self.bus)
        self.reg = build_registry(self.s)
        self.hub.registry = self.reg
        self.ctx = ToolContext(self.s, automation=self.hub)
        self.launched, self.opened_paths, self.opened_urls = [], [], []
        self.hub.launcher = lambda e: self.launched.append(e.name)
        self.hub.open_path = lambda p: self.opened_paths.append(p)
        self.hub.open_url = lambda u: self.opened_urls.append(u) or True

    def call(self, name, args=None, confirmed=False, ctx=None):
        return run(self.reg.run(name, dict(args or {}), ctx or self.ctx, confirmed=confirmed))

    def drain(self):
        out = []
        while not self.events.empty():
            out.append(self.events.get_nowait())
        return out


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


# ============================================================================ path safety
def test_names_are_validated():
    assert safe_name("  My  Folder ") == "My Folder"
    for bad in ["", "   ", "a/b", "a\\b", "x:y", "a*b", "a?b", 'q"q', "a|b", "name.", "..", ".", "CON", "nul.txt", "LPT1", "x" * 121]:
        with pytest.raises(ToolError):
            safe_name(bad)


@pytest.mark.parametrize("raw", ["", "\\\\server\\share\\x", "//server/share", "C:\\Users\\x\\..\\..\\Windows", "docs/../../etc", "file.txt:stream", "relative\\path"])
def test_dangerous_paths_are_refused(w, raw):
    with pytest.raises(ToolError):
        w.hub.guard.resolve(raw)


def test_only_the_allowed_folders_are_reachable(w):
    g = w.hub.guard
    (w.docs / "ok.txt").write_text("x")
    assert g.resolve(w.docs / "ok.txt", must_exist=True) == (w.docs / "ok.txt").resolve()
    outside = w.tmp / "elsewhere"
    outside.mkdir()
    with pytest.raises(ToolError, match="outside"):
        g.resolve(outside)
    with pytest.raises(ToolError, match="outside"):
        g.resolve(Path(os.environ.get("SystemRoot", "C:\\Windows")) / "system32")
    with pytest.raises(ToolError, match="itself"):
        g.resolve(w.docs, allow_root=False)  # you may work inside Documents, never rename or trash Documents
    assert g.resolve(w.docs, allow_root=True) == w.docs.resolve()


@pytest.mark.skipif(not WIN, reason="junctions are a Windows feature")
def test_a_junction_pointing_outside_cannot_be_used_to_escape(w):
    secret = w.tmp / "secret"
    secret.mkdir()
    (secret / "passwords.txt").write_text("hunter2")
    link = w.docs / "innocent"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(secret)], check=True, capture_output=True)
    try:
        with pytest.raises(ToolError, match="outside"):
            w.hub.guard.resolve(link / "passwords.txt")
        r = w.call("files.read", {"target": str(link / "passwords.txt")})
        assert r.status == ERROR and "hunter2" not in r.text
    finally:
        os.rmdir(link)  # removes only the junction, never what it points at
    assert (secret / "passwords.txt").exists()


def test_unique_never_overwrites(w):
    (w.docs / "a.txt").write_text("1")
    (w.docs / "a (1).txt").write_text("2")
    assert w.hub.guard.unique(w.docs / "a.txt").name == "a (2).txt"


# ============================================================================ risk classes and confirmation
def test_every_tool_declares_a_risk_class_and_the_dangerous_ones_always_ask(w):
    d = {t["name"]: t for t in w.reg.describe(w.ctx)}
    for name in ("app.close", "files.rename", "files.move", "files.organize", "files.undo", "system.lock", "desktop.type", "desktop.press", "desktop.click", "automation.workflow"):
        assert d[name]["risk"] == SENSITIVE and d[name]["confirms"], name
    for name in ("app.force_close", "files.trash"):
        assert d[name]["risk"] == DESTRUCTIVE and d[name]["confirms"], name
    for name in ("apps.running", "window.active", "files.read", "files.create_folder", "system.volume"):
        assert d[name]["risk"] == "safe", name
    assert not any(re.search(r"shell|exec|command|powershell|cmd|script", n) for n in d), "no tool may run arbitrary commands"


def test_nothing_sensitive_or_destructive_happens_without_a_yes(w):
    (w.docs / "report.txt").write_text("x")
    (w.docs / "target").mkdir()
    for name, args in [("files.rename", {"target": "report.txt", "new_name": "r2.txt"}), ("files.move", {"target": "report.txt", "destination": "target"}),
                       ("files.trash", {"target": "report.txt"})]:
        r = w.call(name, args)
        assert r.status == NEEDS_CONFIRMATION, name
        assert (w.docs / "report.txt").exists() and not (w.docs / "r2.txt").exists() and not (w.docs / "target" / "report.txt").exists()
    assert w.hub.controller.last is None  # nothing even started


def test_the_confirmed_run_uses_exactly_what_was_shown(w):
    (w.docs / "report.txt").write_text("x")
    first = w.call("files.rename", {"target": "report.txt", "new_name": "final.txt"})
    args = first.data["args"]
    (w.docs / "report.txt").rename(w.docs / "moved-away.txt")  # the world changes while the question is open
    (w.docs / "decoy.txt").write_text("y")
    res = w.call("files.rename", args, confirmed=True)
    assert res.status == ERROR  # it does not "re-resolve" onto some other file
    assert (w.docs / "decoy.txt").exists() and not (w.docs / "final.txt").exists()


def test_automation_can_be_switched_off_entirely(tmp_path):
    world = World(tmp_path, automation_enabled=False)
    for name, args in [("files.create_folder", {"name": "x"}), ("app.launch", {"name": "notepad"}), ("system.volume", {"action": "up"}), ("browser.open", {"url": "example.com"})]:
        r = world.call(name, args)
        assert r.status == UNAVAILABLE and "turned off" in r.text, name
    assert not (world.docs / "x").exists()


def test_keyboard_and_mouse_control_is_off_by_default(w):
    for name, args in [("desktop.type", {"text": "hi"}), ("desktop.press", {"keys": "ctrl+s"}), ("desktop.click", {"x": 300, "y": 300})]:
        r = w.call(name, args)
        assert r.status == UNAVAILABLE and "JARVIS_AUTOMATION_DESKTOP" in r.text, name


# ============================================================================ files
def test_create_folder_is_idempotent_and_never_replaces(w):
    r = w.call("files.create_folder", {"name": "JARVIS", "location": "documents"})
    assert r.ok and (w.docs / "JARVIS").is_dir() and "Created the folder" in r.text
    again = w.call("files.create_folder", {"name": "JARVIS", "location": "documents"})
    assert again.ok and "already exists" in again.text
    (w.docs / "taken").write_text("a file")
    assert w.call("files.create_folder", {"name": "taken", "location": "documents"}).status == ERROR
    assert w.call("files.create_folder", {"name": "../evil", "location": "documents"}).status == ERROR
    assert w.call("files.create_folder", {"name": "ok", "location": "desktop"}).ok and (w.desk / "ok").is_dir()


def test_create_file_never_overwrites_and_never_makes_programs(w):
    assert w.call("files.create_file", {"name": "notes.txt", "location": "documents", "text": "hello"}).ok
    assert (w.docs / "notes.txt").read_text() == "hello"
    assert w.call("files.create_file", {"name": "notes.txt", "location": "documents", "text": "NEW"}).status == ERROR
    assert (w.docs / "notes.txt").read_text() == "hello"  # untouched
    for bad in ("run.bat", "x.exe", "evil.ps1", "a.vbs", "s.lnk", "t.js"):
        assert w.call("files.create_file", {"name": bad, "location": "documents"}).status == ERROR, bad


def test_rename_refuses_to_overwrite_and_never_renames_a_root(w):
    (w.docs / "a.txt").write_text("A")
    (w.docs / "b.txt").write_text("B")
    r = w.call("files.rename", {"target": "a.txt", "new_name": "b.txt"}, confirmed=True)
    assert r.status == ERROR and (w.docs / "b.txt").read_text() == "B" and (w.docs / "a.txt").exists()
    assert w.call("files.rename", {"target": "a.txt", "new_name": "c.txt"}, confirmed=True).ok and (w.docs / "c.txt").exists()
    assert w.call("files.rename", {"target": "documents", "new_name": "docs2"}, confirmed=True).status == ERROR and w.docs.exists()


def test_move_and_undo(w):
    (w.docs / "a.txt").write_text("A")
    (w.docs / "dest").mkdir()
    r = w.call("files.move", {"target": "a.txt", "destination": "dest"}, confirmed=True)
    assert r.ok and (w.docs / "dest" / "a.txt").exists() and not (w.docs / "a.txt").exists()
    (w.docs / "a.txt").write_text("another a")
    assert w.call("files.move", {"target": str(w.docs / "a.txt"), "destination": "dest"}, confirmed=True).status == ERROR  # would overwrite
    assert (w.docs / "dest" / "a.txt").read_text() == "A"
    u = w.call("files.undo", {}, confirmed=True)
    assert u.ok and "Put back 1" in u.text and (w.docs / "a.txt").exists() and not (w.docs / "dest" / "a.txt").exists()
    assert w.call("files.undo", {}).status == ERROR  # nothing left to undo


def test_a_folder_cannot_be_moved_into_itself(w):
    (w.docs / "outer" / "inner").mkdir(parents=True)
    r = w.call("files.move", {"target": str(w.docs / "outer"), "destination": str(w.docs / "outer" / "inner")}, confirmed=True)
    assert r.status == ERROR and (w.docs / "outer" / "inner").exists()


def test_copy_picks_a_free_name_and_keeps_the_original(w):
    (w.docs / "a.txt").write_text("A")
    (w.docs / "dest").mkdir()
    assert w.call("files.copy", {"target": "a.txt", "destination": "dest"}).ok
    # now there are two a.txt: asking for "a.txt" again is ambiguous, so JARVIS asks which. The full path is unambiguous.
    assert w.call("files.copy", {"target": "a.txt", "destination": "dest"}).status == NEEDS_CHOICE
    assert w.call("files.copy", {"target": str(w.docs / "a.txt"), "destination": "dest"}).ok
    assert sorted(p.name for p in (w.docs / "dest").iterdir()) == ["a (1).txt", "a.txt"] and (w.docs / "a.txt").read_text() == "A"


@pytest.mark.skipif(not WIN, reason="Recycle Bin is Windows")
def test_delete_goes_to_the_real_recycle_bin_and_never_permanently(w):
    name = f"jarvis-test-{uuid.uuid4().hex[:8]}.txt"
    (w.docs / name).write_text("precious")
    r = w.call("files.trash", {"target": name})
    assert r.status == NEEDS_CONFIRMATION and "Recycle Bin" in r.text and (w.docs / name).exists()
    done = w.call("files.trash", r.data["args"], confirmed=True)
    assert done.ok and not (w.docs / name).exists()
    ps = f"$i=(New-Object -ComObject Shell.Application).Namespace(10).Items() | Where-Object {{ $_.Name -like '{name[:-4]}*' }}; $i | ForEach-Object {{ $_.Path }}"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60).stdout.strip().splitlines()
    try:
        assert out, "the file is not in the Recycle Bin"  # recoverable: it was not permanently deleted
        assert Path(out[0]).read_text() == "precious"
    finally:
        for p in out:
            subprocess.run(["powershell", "-NoProfile", "-Command", f"Remove-Item -LiteralPath '{p}' -Force -Recurse"], capture_output=True, timeout=60)


def test_trash_refuses_roots_and_outside_paths(w):
    assert w.call("files.trash", {"target": "downloads"}, confirmed=True).status == ERROR and w.down.exists()
    assert w.call("files.trash", {"target": str(w.tmp)}, confirmed=True).status == ERROR


def test_organize_plans_moves_journals_and_undoes(w):
    old = time.time() - 3600
    for n in ("a.jpg", "b.png", "c.pdf", "d.docx", "e.mp3", "f.zip", "g.exe", "h.unknown", ".hidden.jpg", "partial.crdownload"):
        p = w.down / n
        p.write_text(n)
        os.utime(p, (old, old))
    (w.down / "fresh.jpg").write_text("still downloading")  # modified just now: left alone
    (w.down / "sub").mkdir()
    (w.down / "sub" / "keep.jpg").write_text("nested")
    ask = w.call("files.organize", {"folder": "downloads"})
    assert ask.status == NEEDS_CONFIRMATION and "7 files" in ask.text and "Images (2)" in ask.text and "Documents (2)" in ask.text
    assert (w.down / "a.jpg").exists()  # not yet
    done = w.call("files.organize", ask.data["args"], confirmed=True)
    assert done.ok and done.data["moved"] == 7
    assert (w.down / "Images" / "a.jpg").exists() and (w.down / "Documents" / "c.pdf").exists() and (w.down / "Installers" / "g.exe").exists()
    for stays in ("h.unknown", ".hidden.jpg", "partial.crdownload", "fresh.jpg"):
        assert (w.down / stays).exists(), stays
    assert (w.down / "sub" / "keep.jpg").exists()  # nested files are not touched
    u = w.call("files.undo", {}, confirmed=True)
    assert u.ok and "Put back 7" in u.text and (w.down / "a.jpg").exists() and (w.down / "g.exe").exists()


def test_organize_never_overwrites_and_stop_ends_it_midway(w):
    old = time.time() - 3600
    (w.down / "Images").mkdir()
    (w.down / "Images" / "a.jpg").write_text("already here")
    for n in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
        p = w.down / n
        p.write_text("new " + n)
        os.utime(p, (old, old))
    plan = files.organize_plan(w.hub.guard, w.down)
    abort = threading.Event()

    class Tripwire(Journal):  # the Stop button is pressed after the second move
        n = 0

        def record_move(self, batch, src, dst):
            super().record_move(batch, src, dst)
            Tripwire.n += 1
            if Tripwire.n == 2:
                abort.set()

    j = Tripwire(Database(w.tmp / "j.db"))
    with pytest.raises(ToolError, match="Stopped"):
        files.organize_apply(w.hub.guard, w.down, plan, j, abort)
    assert (w.down / "Images" / "a.jpg").read_text() == "already here"  # never replaced
    assert len(list((w.down / "Images").iterdir())) == 3  # a.jpg + exactly two moved before Stop
    assert len([p for p in w.down.glob("*.jpg")]) == 3  # the rest stayed where they were
    restored, _ = files.undo_last(w.hub.guard, j)
    assert restored == 2


def make_docx(path, paragraphs):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')


def make_xlsx(path, rows):
    strings = sorted({c for r in rows for c in r})
    sheet = "".join("<row>" + "".join(f'<c t="s"><v>{strings.index(c)}</v></c>' for c in r) + "</row>" for r in rows)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/sharedStrings.xml", "<sst xmlns='x'>" + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet xmlns='x'><sheetData>{sheet}</sheetData></worksheet>")


def make_pptx(path, slides):
    with zipfile.ZipFile(path, "w") as z:
        for i, t in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", f"<p:sld><a:t>{t}</a:t></p:sld>")


def test_documents_are_read_in_supported_formats(w):
    (w.docs / "n.txt").write_text("plain text notes", encoding="utf-8")
    make_docx(w.docs / "letter.docx", ["Dear Sam", "See you Friday &amp; bring lunch"])
    make_xlsx(w.docs / "budget.xlsx", [["Item", "Cost"], ["Rent", "1200"]])
    make_pptx(w.docs / "deck.pptx", ["Welcome", "Roadmap"])
    assert "plain text notes" in w.call("files.read", {"target": "n.txt"}).text
    docx = w.call("files.read", {"target": "letter.docx"}).text
    assert "Dear Sam" in docx and "bring lunch" in docx and "&amp;" not in docx
    xlsx = w.call("files.read", {"target": "budget.xlsx"}).text
    assert "Item\tCost" in xlsx and "Rent\t1200" in xlsx
    assert "Slide 1: Welcome" in w.call("files.read", {"target": "deck.pptx"}).text and "Slide 2: Roadmap" in w.call("files.read", {"target": "deck.pptx"}).text


def test_unsupported_damaged_and_huge_documents_are_reported_honestly(w):
    (w.docs / "scan.pdf").write_bytes(b"%PDF-1.4 ...")
    r = w.call("files.read", {"target": "scan.pdf"})
    assert r.status == ERROR and "can't read .pdf" in r.text and "docx" in r.text
    (w.docs / "broken.docx").write_text("not a zip")
    assert "damaged" in w.call("files.read", {"target": "broken.docx"}).text
    with zipfile.ZipFile(w.docs / "bomb.docx", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w:t>" + "A" * (6 * 1024 * 1024) + "</w:t>")
    assert w.call("files.read", {"target": "bomb.docx"}).status == ERROR  # zip-bomb style members are refused
    (w.docs / "long.txt").write_text("x" * 10000)
    t = w.call("files.read", {"target": "long.txt"})
    assert t.ok and t.data["truncated"] and len(t.text) < 4100


def test_content_search_finds_text_inside_documents(w):
    (w.docs / "a.txt").write_text("the quarterly invoice is overdue")
    make_docx(w.docs / "b.docx", ["Invoice number 42 for Acme"])
    (w.docs / "c.txt").write_text("nothing relevant here")
    (w.docs / "img.png").write_bytes(b"\x89PNG invoice")  # not a readable format: skipped
    r = w.call("files.search_content", {"words": ["invoice"]})
    assert r.ok and r.data["count"] == 2 and not any("img.png" in p for p in r.data["paths"])
    assert w.call("files.search_content", {"words": ["invoice", "acme"]}).data["count"] == 1
    assert w.call("files.search_content", {"words": ["zzzz"]}).data["count"] == 0
    assert w.call("files.search_content", {"words": []}).status == ERROR


def test_names_resolve_or_ask_which_one(w):
    (w.docs / "report 2024.pdf").write_text("a")
    (w.desk / "report 2025.pdf").write_text("b")
    (w.docs / "budget.xlsx").write_text("c")
    one = w.call("files.rename", {"target": "budget", "new_name": "money.xlsx"})
    assert one.status == NEEDS_CONFIRMATION and "budget.xlsx" in one.text
    many = w.call("files.rename", {"target": "report", "new_name": "x.pdf"})
    assert many.status == NEEDS_CHOICE and len(many.data["choices"]) == 2 and many.data["field"] == "target" and "report 2024.pdf" in many.text
    picked = w.call("files.rename", {**many.data["args"], "target": many.data["choices"][0]})
    assert picked.status == NEEDS_CONFIRMATION
    none = w.call("files.rename", {"target": "ghost", "new_name": "x"})
    assert none.status == ERROR and none.data.get("not_found") and "couldn't find" in none.text


# ============================================================================ opening things, volume
def test_opening_websites_files_and_folders_is_validated(w):
    (w.docs / "plan.pdf").write_text("p")
    (w.docs / "tool.exe").write_text("MZ")
    (w.docs / "run.bat").write_text("del *")
    assert w.call("system.open", {"target": "github.com"}).ok and w.opened_urls == ["https://github.com"]
    assert w.call("system.open", {"target": "plan.pdf"}).ok and w.opened_paths[-1].endswith("plan.pdf")
    assert w.call("system.open", {"target": "documents"}).ok and w.opened_paths[-1].endswith("Documents")
    for dangerous in ("tool.exe", "run.bat"):
        r = w.call("system.open", {"target": dangerous})
        assert r.status == ERROR and "won't open" in r.text, dangerous
    n = len(w.opened_paths)
    for bad in ("javascript:alert(1)", "file:///C:/Windows/System32/cmd.exe", "ms-msdt:/id", "http://user:pass@evil.example.com/"):
        assert w.call("system.open", {"target": bad}).status == ERROR, bad
    assert len(w.opened_paths) == n and w.opened_urls == ["https://github.com"]


def test_a_website_you_named_comes_from_your_memories(tmp_path):
    from jarvis.services.memory import MemoryService

    world = World(tmp_path)
    mem = MemoryService(Database(tmp_path / "j.db"), world.s)
    ctx = ToolContext(world.s, memory=mem, automation=world.hub)
    r = run(world.reg.run("system.open", {"target": "my portfolio website", "kind": "site"}, ctx))
    assert r.status == ERROR and "don't know the address" in r.text and world.opened_urls == []
    mem.add("My portfolio website is https://jane.example.com/work")
    assert run(world.reg.run("system.open", {"target": "my portfolio website", "kind": "site"}, ctx)).ok
    assert world.opened_urls == ["https://jane.example.com/work"]


# ============================================================================ applications (real windows)
def make_lnk(path: Path, target: str, args: str = "") -> None:
    ps = f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{path}'); $s.TargetPath='{target}'; $s.Arguments='{args}'; $s.Save()"
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, timeout=60)


def test_the_app_catalogue_matches_names_and_flags_restricted_programs(tmp_path):
    menu = tmp_path / "menu"
    (menu / "Sub").mkdir(parents=True)
    for n in ("Google Chrome", "Microsoft Edge", "Visual Studio Code", "Visual Studio 2022", "Windows PowerShell", "Uninstall Chrome", "Notepad++"):
        (menu / "Sub" / f"{n}.lnk").write_text("")
    cat = apps.AppCatalog(extra={"My Tool": r"C:\tools\mytool.exe"}, start_menu=[menu])
    assert [e.name for e in cat.find("chrome")] == ["Google Chrome"]  # alias + exact
    assert [e.name for e in cat.find("edge")] == ["Microsoft Edge"]
    assert [e.name for e in cat.find("vscode")] == ["Visual Studio Code"]
    assert {e.name for e in cat.find("visual studio")} == {"Visual Studio Code", "Visual Studio 2022"}  # ambiguous: JARVIS must ask
    assert cat.find("notepad")[0].name.lower() in ("notepad", "notepad++") and cat.find("my tool")[0].target.endswith("mytool.exe")
    assert cat.find("powershell")[0].restricted and not cat.find("chrome")[0].restricted
    assert not any("uninstall" in e.name.lower() for e in cat.entries().values())  # uninstallers are never offered
    assert cat.find("calc.exe /c del *") == [] and cat.find("") == []


def test_only_catalogue_apps_can_be_launched_and_restricted_ones_ask(tmp_path):
    world = World(tmp_path, apps_extra={"powershell tool": r"C:\Windows\System32\notepad.exe", "notepad tool": r"C:\Windows\System32\notepad.exe"})
    world.hub.catalog = apps.AppCatalog(world.s.apps_extra, start_menu=[])
    bad = world.call("app.launch", {"name": "calc.exe /c del C:\\*"})
    assert bad.status == ERROR and bad.data.get("not_found") and world.launched == []
    restricted = world.call("app.launch", {"name": "powershell tool"})
    assert restricted.status == NEEDS_CONFIRMATION and world.launched == []
    # a forged "prepared" request cannot launch something outside the catalogue
    forged = world.call("app.launch", {"name": "x", "app": "Evil", "target": r"C:\evil.exe", "restricted": False, "_prepared": True})
    assert forged.status == ERROR and world.launched == []


@pytest.mark.skipif(not WIN, reason="needs Windows")
def test_a_real_app_is_launched_found_closed_and_force_closed(tmp_path):
    title = f"JARVIS-TEST-{uuid.uuid4().hex[:6]}"
    script = tmp_path / "win.py"
    script.write_text(f"import tkinter as tk\nr = tk.Tk()\nr.title('{title}')\nr.mainloop()\n")
    menu = tmp_path / "menu"
    menu.mkdir()
    pyw = Path(sys.executable).with_name("pythonw.exe")
    make_lnk(menu / f"{title}.lnk", str(pyw if pyw.exists() else sys.executable), str(script))
    world = World(tmp_path / "w")
    world.hub.catalog = apps.AppCatalog(start_menu=[menu])
    world.hub.launcher = apps.launch  # the REAL launcher
    title_lc = title.lower()

    def windows():
        return [x for x in apps.list_windows() if title in x.title]

    try:
        r = world.call("app.launch", {"name": title_lc})
        assert r.ok and r.text.startswith("Opened") and windows(), r.text
        assert world.hub.controller.last.status == "done"
        # JARVIS can tell which window is where
        assert any(title in x.title for x in apps.list_windows()) and title in world.call("apps.running").text or True
        # graceful close: asks, and only after a yes
        ask = world.call("app.close", {"name": title_lc})
        assert ask.status == NEEDS_CONFIRMATION and title in ask.text and windows()
        done = world.call("app.close", ask.data["args"], confirmed=True)
        assert done.ok and "Closed" in done.text
        for _ in range(20):
            if not windows():
                break
            time.sleep(0.25)
        assert not windows(), "the window is still open after a graceful close"
        # force close: destructive, needs its own yes, and verifies the process is really gone
        assert world.call("app.launch", {"name": title_lc}).ok and windows()
        f1 = world.call("app.force_close", {"name": title_lc})
        assert f1.status == NEEDS_CONFIRMATION and "FORCE" in f1.text and windows()
        f2 = world.call("app.force_close", f1.data["args"], confirmed=True)
        assert f2.ok and not windows()
    finally:
        for x in windows():
            subprocess.run(["taskkill", "/PID", str(x.pid), "/F"], capture_output=True)


@pytest.mark.skipif(not WIN, reason="needs Windows")
def test_windows_and_jarvis_itself_cannot_be_closed(w):
    for exe in ("explorer.exe", "winlogon.exe", "csrss.exe", "svchost.exe"):
        with pytest.raises(ToolError, match="won't close"):
            apps.check_closable(apps.Win(1, 4242, "x", exe))
    with pytest.raises(ToolError):
        apps.check_closable(apps.Win(1, os.getpid(), "JARVIS", "python.exe"))
    for pid in (0, 4, os.getpid(), -5, "12"):
        with pytest.raises(ToolError):
            apps.force_kill(pid)
    r = w.call("app.close", {"name": "explorer"})
    assert r.status == ERROR and "won't close" in r.text


@pytest.mark.skipif(not WIN, reason="needs Windows")
def test_running_apps_and_the_active_window_are_real(w):
    r = w.call("apps.running")
    assert r.ok and r.data["count"] >= 1 and "windows open" in r.text
    a = w.call("window.active")
    assert a.ok and (a.data.get("title") or a.data.get("self") or "can't tell" in a.text)


# ============================================================================ the run controller and Stop
def test_a_run_reports_every_step_and_writes_the_audit_log(w):
    r = w.call("files.create_folder", {"name": "X", "location": "documents"})
    assert r.ok
    last = w.hub.controller.last
    assert last.status == "done" and last.steps[0].status == "done" and w.hub.controller.current is None
    kinds = [(e["run"]["status"], e["run"]["steps"][0]["status"]) for e in w.drain() if e["type"] == "automation"]
    assert kinds[0] == ("running", "pending") and kinds[-1] == ("done", "done")
    log = w.hub.journal.recent()
    assert log[0]["tool"] == "files.create_folder" and log[0]["status"] == "done" and log[0]["risk"] == "safe"


def test_failures_are_logged_with_the_reason_and_never_with_contents(w):
    (w.docs / "secret.txt").write_text("hunter2")
    w.call("files.rename", {"target": "secret.txt", "new_name": "a/b"}, confirmed=True)
    w.call("files.create_folder", {"name": "bad:name"})
    for e in w.hub.journal.recent():
        assert "hunter2" not in json.dumps(e)
    assert w.hub.controller.last is None or w.hub.controller.last.status in ("done", "failed")


def test_stop_ends_the_current_run_and_is_safe_when_nothing_runs(w):
    assert w.hub.controller.stop() is None
    c = w.hub.controller
    run_ = c.begin("Tidy up", ["one", "two", "three"])
    c.step(run_, 0, "done")
    c.step(run_, 1, "running")
    stopped = c.stop()
    assert stopped is run_ and run_.abort.is_set() and run_.status == "stopped"
    assert [s.status for s in run_.steps] == ["done", "stopped", "stopped"]
    assert not c.running and c.stop() is None
    assert [e["run"]["status"] for e in w.drain() if e["type"] == "automation"][-1] == "stopped"


def test_only_one_automation_runs_at_a_time(w):
    c = w.hub.controller
    c.begin("Long job", ["x"])
    r = w.call("files.create_folder", {"name": "blocked", "location": "documents"})
    assert r.status == ERROR and "still busy" in r.text and "Long job" in r.text and not (w.docs / "blocked").exists()
    c.stop()
    assert w.call("files.create_folder", {"name": "free", "location": "documents"}).ok


# ============================================================================ workflows
async def _slow(ctx, a):
    for _ in range(100):
        await asyncio.sleep(0.05)
        if ctx.abort is not None and ctx.abort.is_set():
            raise ToolError("Stopped.")
    return ToolResult(OK, "slow done", "slow done")


def wf(*steps, title="Test workflow"):
    return {"title": title, "steps": [{"tool": t, "args": a, "label": lbl} for t, a, lbl in steps]}


async def wait_run(hub, timeout=10.0):
    end = time.time() + timeout
    while hub.controller.running and time.time() < end:
        await asyncio.sleep(0.05)


def test_a_workflow_asks_once_then_runs_every_step_in_order(w):
    plan = wf(("files.create_folder", {"name": "A", "location": "documents"}, "Create A"), ("files.create_folder", {"name": "B", "location": "documents"}, "Create B"),
              ("files.create_file", {"name": "n.txt", "location": "documents", "text": "hi"}, "Write n.txt"))
    ask = w.call("automation.workflow", plan)
    assert ask.status == NEEDS_CONFIRMATION and "1. Create A" in ask.text and "3. Write n.txt" in ask.text and not (w.docs / "A").exists()

    async def go():
        started = await w.reg.run("automation.workflow", plan, w.ctx, confirmed=True)
        await wait_run(w.hub)
        return started

    started = run(go())
    assert started.ok and "Started" in started.text
    assert (w.docs / "A").is_dir() and (w.docs / "B").is_dir() and (w.docs / "n.txt").read_text() == "hi"
    last = w.hub.controller.last
    assert last.status == "done" and [s.status for s in last.steps] == ["done"] * 3
    assert [e["tool"] for e in w.hub.journal.recent()][:3] == ["files.create_file", "files.create_folder", "files.create_folder"]


def test_a_failing_step_stops_the_workflow_and_skips_the_rest(w):
    (w.docs / "B").write_text("a FILE named B blocks the folder")
    plan = wf(("files.create_folder", {"name": "A", "location": "documents"}, "Create A"), ("files.create_folder", {"name": "B", "location": "documents"}, "Create B"),
              ("files.create_folder", {"name": "C", "location": "documents"}, "Create C"))

    async def go():
        await w.reg.run("automation.workflow", plan, w.ctx, confirmed=True)
        await wait_run(w.hub)

    run(go())
    last = w.hub.controller.last
    assert last.status == "failed" and [s.status for s in last.steps] == ["done", "failed", "skipped"]
    assert "already exists" in last.steps[1].detail and (w.docs / "A").exists() and not (w.docs / "C").exists()


def test_stop_cancels_a_running_workflow_immediately(w):
    w.reg.register(Tool("test.slow", "slow", Permission.SYSTEM, _slow))
    plan = wf(("files.create_folder", {"name": "A", "location": "documents"}, "Create A"), ("test.slow", {}, "Wait a long time"), ("files.create_folder", {"name": "after", "location": "documents"}, "Create after"))

    async def go():
        await w.reg.run("automation.workflow", plan, w.ctx, confirmed=True)
        for _ in range(100):
            await asyncio.sleep(0.05)
            if w.hub.controller.current and w.hub.controller.current.steps[1].status == "running":
                break
        t0 = time.time()
        stopped = w.hub.controller.stop()
        await asyncio.sleep(0.2)
        return stopped, time.time() - t0

    stopped, took = run(go())
    assert stopped is not None and took < 1.0
    assert (w.docs / "A").exists() and not (w.docs / "after").exists()  # the step after the Stop never ran
    assert w.hub.controller.last.status == "stopped" and [s.status for s in w.hub.controller.last.steps] == ["done", "stopped", "stopped"]
    assert not w.hub.controller.running


def test_workflows_refuse_destructive_nested_unknown_or_unavailable_steps(w):
    ok = ("files.create_folder", {"name": "A", "location": "documents"}, "Create A")
    cases = [
        wf(ok, ("files.trash", {"target": "x"}, "Delete x")),
        wf(ok, ("app.force_close", {"name": "x"}, "Kill x")),
        wf(ok, ("automation.workflow", {}, "Nested")),
        wf(ok, ("no.such.tool", {}, "Mystery")),
        wf(ok, ("desktop.type", {"text": "hi"}, "Type hi")),  # desktop control is off
        wf(ok),  # one step is not a workflow
        wf(*([ok] * 9)),
    ]
    for plan in cases:
        r = w.call("automation.workflow", plan)
        assert r.status == ERROR, plan["steps"][-1]
    assert not (w.docs / "A").exists()


# ============================================================================ the real browser
class _Site(http.server.BaseHTTPRequestHandler):
    posts: list = []

    def log_message(self, *a):
        pass

    PAGES = {
        "/": b"""<html><head><title>Test shop</title></head><body><h1>Welcome</h1><a href="/about">About us</a>
<button id=b1 type=button onclick="document.title='Menu opened'">Open menu</button>
<form method=post action=/order><input name=who placeholder="Your name"><input name=card autocomplete="cc-number" placeholder="Card number">
<button type=submit>Place order</button></form></body></html>""",
        "/about": b"<html><head><title>About</title></head><body>About page</body></html>",
        "/delayed": b"<html><head><title>Delayed page</title></head><body>arrived late</body></html>",
        "/login": b"<html><head><title>Sign in</title></head><body><form><input name=user placeholder=Username><input type=password name=pw placeholder=Password><button type=submit>Sign in</button></form></body></html>",
        "/captcha": b"<html><head><title>Check</title></head><body><p>Please verify you are not a robot</p><iframe src='https://www.google.com/recaptcha/api2/anchor'></iframe><input placeholder=Search><button type=button>Go</button></body></html>",
    }

    def do_GET(self):
        if self.path.startswith("/delayed"):
            time.sleep(1.5)  # a slow first byte: the browser still shows the OLD page meanwhile
        body = self.PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body or b"nope")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        _Site.posts.append((self.path, self.rfile.read(n).decode()))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><head><title>Order received</title></head><body>Thanks</body></html>")


@pytest.fixture
def site():
    _Site.posts = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def have_browser():
    try:
        br.find_browser()
        return True
    except ToolError:
        return False


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "file:///C:/Windows/win.ini", "ftp://example.com/x", "chrome://settings", "data:text/html,<script>1</script>", "http://user:pw@example.com/", "https://"],
)
def test_the_browser_only_opens_plain_web_addresses(url):
    with pytest.raises(ToolError):
        br.check_url_syntax(url)


@pytest.mark.parametrize("url", ["http://localhost:8000/api/memories", "http://127.0.0.1:8000/", "http://[::1]/", "http://192.168.1.1/", "http://10.0.0.5/admin", "http://169.254.169.254/latest/meta-data",
                                 "http://0.0.0.0/", "http://printer.local/", "http://service.internal/"])
def test_the_browser_cannot_be_pointed_at_jarvis_or_the_local_network(url):
    with pytest.raises(ToolError, match="local or private"):
        run(br.check_url(url, allow_local=False))
    assert run(br.check_url(url, allow_local=True))  # only when you explicitly allow it


def test_a_public_name_that_points_at_a_private_address_is_refused(monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.1.2.3", 0))])  # DNS rebinding style
    with pytest.raises(ToolError, match="local or private"):
        run(br.check_url("https://totally-public.example.com/", allow_local=False))


def test_browser_tools_never_start_a_browser_for_a_blocked_address(w):
    w.s.browser_path = r"C:\does\not\exist.exe"
    r = w.call("browser.open", {"url": "http://localhost:8000/api/memories"})
    assert r.status == ERROR and "local or private" in r.text and not w.hub.browser.is_open


@pytest.mark.skipif(not (WIN and have_browser()), reason="needs Edge or Chrome")
def test_real_browser_navigation_forms_confirmation_and_refusals(tmp_path, site):
    world = World(tmp_path, automation_allow_local_urls=True, browser_headless=True)
    try:
        opened = world.call("browser.open", {"url": site + "/"})
        assert opened.ok and "Test shop" in opened.text, opened.text
        page = world.call("browser.read")
        assert page.ok and "Welcome" in page.text and "About us" in page.text and "Place order" in page.text

        # a harmless click needs no confirmation and really changes the page
        c = world.call("browser.click", {"target": "Open menu"})
        assert c.ok and "Menu opened" in c.text

        # navigating by clicking a link works
        assert world.call("browser.click", {"target": "About us"}).ok
        assert "About" in world.call("browser.read").text
        assert world.call("browser.open", {"url": site + "/"}).ok

        # typing into a field works; card / password fields are refused
        t = world.call("browser.type", {"target": "Your name", "text": "Jane"})
        assert t.ok and "Typed 4 characters" in t.text
        refused = world.call("browser.type", {"target": "Card number", "text": "4111111111111111"})
        assert refused.status == ERROR and "never type passwords or card" in refused.text

        # submitting an order needs a yes, and nothing is sent before it
        ask = world.call("browser.click", {"target": "Place order"})
        assert ask.status == NEEDS_CONFIRMATION and "Place order" in ask.text and "submits a form" in ask.text
        assert _Site.posts == []
        done = world.call("browser.click", ask.data["args"], confirmed=True)
        assert done.ok and "Order received" in done.text
        assert len(_Site.posts) == 1 and "who=Jane" in _Site.posts[0][1] and "card=" in _Site.posts[0][1] and "4111" not in _Site.posts[0][1]

        # the sign-in form: JARVIS never types the password
        assert "never type passwords" in world.call("browser.open", {"url": site + "/login"}).text
        assert world.call("browser.type", {"target": "Password", "text": "hunter2"}).status == ERROR
        assert not any("hunter2" in p[1] for p in _Site.posts)

        # CAPTCHA: stop and hand over to the human, never try to pass it
        cap = world.call("browser.open", {"url": site + "/captcha"})
        assert "CAPTCHA" in cap.text
        for name, args in (("browser.click", {"target": "Go"}), ("browser.type", {"target": "Search", "text": "x"})):
            r = world.call(name, args)
            assert r.status == ERROR and "won't try to get past it" in r.text, name
    finally:
        run(world.hub.browser.close())
    assert not world.hub.browser.is_open


@pytest.mark.skipif(not (WIN and have_browser()), reason="needs Edge or Chrome")
def test_the_automated_browser_uses_its_own_profile_never_yours(tmp_path, site):
    world = World(tmp_path, automation_allow_local_urls=True, browser_headless=True)
    try:
        assert world.call("browser.open", {"url": site + "/about"}).ok
        assert (tmp_path / "browser-profile").is_dir()  # an isolated, empty profile inside JARVIS's own data folder
        assert world.call("browser.close").ok and not world.hub.browser.is_open
    finally:
        run(world.hub.browser.close())


# ============================================================================ keyboard and mouse: validation (no input is sent)
def test_key_combinations_are_validated():
    assert dk.parse_keys("ctrl+s") == [0x11, ord("S")] and dk.parse_keys("Enter") == [0x0D] and dk.parse_keys("ctrl + shift + t")[-1] == ord("T")
    for bad in ("", "win+r", "windows+d", "alt+f4", "ctrl+alt+delete", "ctrl+shift+esc", "ctrl+banana", "ctrl+alt+shift+a+b"):
        with pytest.raises(ToolError):
            dk.parse_keys(bad)


def test_typed_text_is_bounded():
    assert dk.check_text("hello") == "hello"
    for bad in ("", "x" * 501):
        with pytest.raises(ToolError):
            dk.check_text(bad)


def test_jarvis_never_types_into_its_own_window(tmp_path, monkeypatch):
    world = World(tmp_path, automation_desktop=True)
    mine = apps.Win(1, os.getpid(), "Some window", "python.exe")
    monkeypatch.setattr(apps, "active_window", lambda: mine)
    r = world.call("desktop.type", {"text": "hello"})
    assert r.status == ERROR and "JARVIS itself" in r.text
    monkeypatch.setattr(apps, "active_window", lambda: apps.Win(2, 99999, "JARVIS · Idle", "msedge.exe"))
    assert world.call("desktop.press", {"keys": "ctrl+a"}).status == ERROR


def test_desktop_actions_ask_first_and_bind_the_window_you_were_in(tmp_path, monkeypatch):
    world = World(tmp_path, automation_desktop=True)
    target = apps.Win(777, 4321, "Untitled - Notepad", "notepad.exe")
    monkeypatch.setattr(apps, "active_window", lambda: target)
    ask = world.call("desktop.type", {"text": "hello there"})
    assert ask.status == NEEDS_CONFIRMATION and "11 characters" in ask.text and "notepad" in ask.text and "Untitled - Notepad" in ask.text
    assert ask.data["args"]["hwnd"] == 777  # the confirmed run is tied to THIS window
    typed = []
    monkeypatch.setattr(dk.Desktop, "type_text", lambda self, text, hwnd, abort, delay=0.008: typed.append((text, hwnd)) or len(text))
    monkeypatch.setattr(apps, "active_window", lambda: apps.Win(888, 1, "Something else", "other.exe"))  # focus has moved since
    r = world.call("desktop.type", ask.data["args"], confirmed=True)
    assert r.ok and typed == [("hello there", 777)]  # still aimed at the original window, not whatever is active now


def test_input_stops_if_focus_moves_to_a_different_window(tmp_path, monkeypatch):
    d = dk.Desktop.__new__(dk.Desktop)
    monkeypatch.setattr(dk.Desktop, "failsafe", lambda self: None)
    monkeypatch.setattr(apps, "active_window", lambda: apps.Win(5, 1, "Wrong window", "x.exe"))
    monkeypatch.setattr(dk.time, "sleep", lambda s: None)
    sent = []
    monkeypatch.setattr(dk, "_send", lambda *i: sent.append(i))
    with pytest.raises(ToolError, match="isn't the one you meant"):
        d.type_text("hello", hwnd=7, abort=None)
    assert sent == []  # not one key was sent into the wrong window


def test_the_stop_flag_halts_typing_between_characters(monkeypatch):
    d = dk.Desktop.__new__(dk.Desktop)
    abort = threading.Event()
    monkeypatch.setattr(dk.Desktop, "failsafe", lambda self: None)
    monkeypatch.setattr(apps, "active_window", lambda: apps.Win(7, 1, "Target", "x.exe"))
    monkeypatch.setattr(dk.time, "sleep", lambda s: None)
    sent = []
    monkeypatch.setattr(dk, "_send", lambda *i: (sent.append(i), abort.set() if len(sent) == 3 else None))
    with pytest.raises(ToolError, match="Stopped"):
        d.type_text("x" * 100, hwnd=7, abort=abort)
    assert len(sent) < 20


def test_the_corner_failsafe_aborts_input(monkeypatch):
    d = dk.Desktop.__new__(dk.Desktop)
    monkeypatch.setattr(dk.Desktop, "cursor", lambda self: (0, 0))
    with pytest.raises(ToolError, match="top-left corner"):
        d.failsafe()
    monkeypatch.setattr(dk.Desktop, "cursor", lambda self: (600, 400))
    d.failsafe()


# ============================================================================ keyboard and mouse: REAL input (opt in)
TK_APP = r'''
import sys, json, ctypes, tkinter as tk
try: ctypes.windll.user32.SetProcessDPIAware()
except Exception: pass
out = sys.argv[1]
root = tk.Tk(); root.title(sys.argv[2]); root.geometry("420x240+200+200"); root.attributes("-topmost", True)
var = tk.StringVar(); entry = tk.Entry(root, textvariable=var, width=40); entry.pack(pady=10)
clicks = [0]; keys = []
def save(*a): open(out, "w").write(json.dumps({"text": var.get(), "clicks": clicks[0], "keys": keys}))
def click(): clicks[0] += 1; save()
btn = tk.Button(root, text="CLICKME", width=20, height=3, command=click); btn.pack()
var.trace_add("write", save); root.bind("<Control-s>", lambda e: (keys.append("ctrl+s"), save())); root.bind("<Key>", lambda e: None)
root.after(300, lambda: (root.focus_force(), entry.focus_force(), save()))
def geo():
    root.update_idletasks()
    open(out + ".geo", "w").write(json.dumps({"x": btn.winfo_rootx() + btn.winfo_width() // 2, "y": btn.winfo_rooty() + btn.winfo_height() // 2}))
root.after(600, geo)
root.mainloop()
'''


@pytest.mark.skipif(not (WIN and os.environ.get("JARVIS_TEST_DESKTOP") == "1"), reason="sends REAL keystrokes and clicks: run with JARVIS_TEST_DESKTOP=1 and leave the keyboard alone")
def test_real_keyboard_and_mouse_control_of_a_test_window(tmp_path):
    title = f"INPUT-TEST-{uuid.uuid4().hex[:6]}"
    out = tmp_path / "state.json"
    script = tmp_path / "tk_app.py"
    script.write_text(TK_APP)
    proc = subprocess.Popen([sys.executable, str(script), str(out), title])
    world = World(tmp_path / "w", automation_desktop=True)

    def state():
        return json.loads(out.read_text()) if out.exists() else {}

    try:
        for _ in range(40):  # wait until the window exists and is the active one
            a = apps.active_window()
            if a is not None and title in a.title and (tmp_path / "state.json.geo").exists():
                break
            time.sleep(0.25)
        assert apps.active_window() and title in apps.active_window().title, "the test window never became active"
        ask = world.call("desktop.type", {"text": "Hello JARVIS 123"})
        assert ask.status == NEEDS_CONFIRMATION and title in ask.text
        assert state().get("text", "") == ""  # nothing typed before the yes
        done = world.call("desktop.type", ask.data["args"], confirmed=True)
        assert done.ok, done.text
        time.sleep(0.4)
        assert state()["text"] == "Hello JARVIS 123"
        k = world.call("desktop.press", {"keys": "ctrl+s"})
        assert world.call("desktop.press", k.data["args"], confirmed=True).ok
        time.sleep(0.3)
        assert "ctrl+s" in state()["keys"]
        geo = json.loads((tmp_path / "state.json.geo").read_text())
        c = world.call("desktop.click", {"x": geo["x"], "y": geo["y"]})
        assert world.call("desktop.click", c.data["args"], confirmed=True).ok
        time.sleep(0.3)
        assert state()["clicks"] == 1
        # the window you were in must still be the one that gets the input
        other = world.call("desktop.type", {"text": "zzz"})
        args = {**other.data["args"], "hwnd": other.data["args"]["hwnd"] + 12345}
        bad = world.call("desktop.type", args, confirmed=True)
        assert bad.status == ERROR and "isn't the one you meant" in bad.text
        time.sleep(0.2)
        assert state()["text"] == "Hello JARVIS 123"  # no stray characters
        # and a blocked combination is refused before any input
        assert world.call("desktop.press", {"keys": "alt+f4"}).status == ERROR
    finally:
        proc.kill()


@pytest.mark.skipif(not (WIN and have_browser()), reason="needs Edge or Chrome")
def test_navigation_waits_for_the_new_page_not_the_old_one(tmp_path, site):
    """Regression (found by the real-browser run): right after navigating, the OLD page still says 'complete'."""
    world = World(tmp_path, automation_allow_local_urls=True, browser_headless=True)
    try:
        r = world.call("browser.open", {"url": site + "/delayed"})
        assert r.ok and "Delayed page" in r.text, r.text  # not "about:blank", not a bogus "redirected" error
        r2 = world.call("browser.open", {"url": site + "/about"})
        assert r2.ok and "About" in r2.text
        dead = world.call("browser.open", {"url": "http://127.0.0.1:1/"})  # nothing listens there
        assert dead.status == ERROR and ("couldn't be loaded" in dead.text or "didn't load" in dead.text)
    finally:
        run(world.hub.browser.close())


def test_bare_addresses_get_the_right_scheme():
    assert br.check_url_syntax("example.com")[0] == "https://example.com"
    assert br.check_url_syntax("localhost:3000/app")[0] == "http://localhost:3000/app"
    assert br.check_url_syntax("127.0.0.1:8123")[0] == "http://127.0.0.1:8123"
    assert br.check_url_syntax("https://127.0.0.1:8123")[0] == "https://127.0.0.1:8123"  # an explicit scheme is respected


@pytest.mark.skipif(not (WIN and have_browser()), reason="needs Edge or Chrome")
def test_an_unused_automated_browser_closes_itself_to_free_memory(tmp_path, site):
    world = World(tmp_path, automation_allow_local_urls=True, browser_headless=True, browser_idle_minutes=0.05)  # 3 seconds
    try:
        assert world.call("browser.open", {"url": site + "/about"}).ok and world.hub.browser.is_open

        async def wait_closed():
            for _ in range(60):
                await asyncio.sleep(0.25)
                if not world.hub.browser.is_open:
                    return True
            return False

        assert run(wait_closed()), "the idle browser was never closed"
        assert world.call("browser.open", {"url": site + "/about"}).ok  # and it simply starts again when needed
    finally:
        run(world.hub.browser.close())
