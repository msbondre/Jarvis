"""The Phase 9 tools. Each one declares what it can do to the computer (its risk class) and builds its own confirmation
question; every argument is validated before anything happens. There is deliberately NO tool that runs a command line or
arbitrary code: the model can request these typed actions and nothing else."""

import asyncio
import ctypes
import dataclasses
import os
import re
import time
from pathlib import Path

from jarvis.automation import apps, files
from jarvis.automation import browser as br
from jarvis.automation.desktop import check_text, own_window, parse_keys
from jarvis.automation.paths import safe_name
from jarvis.tools.base import (
    DESTRUCTIVE, OK, SENSITIVE, Ambiguous, NotFound, Permission, Tool, ToolContext, ToolError, ToolResult,
)

OPENABLE = files.READABLE | {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".mp3", ".wav", ".mp4", ".mkv", ".mov", ".avi", ".doc", ".xls", ".ppt", ".odt", ".zip"}
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "appdata", "$recycle.bin", "site-packages"}
_FILL = {"the", "my", "a", "an", "file", "files", "folder", "folders", "named", "called", "document", "in", "on", "to", "of"}


def _hub(ctx: ToolContext):
    if ctx.automation is None:
        raise ToolError("Computer control isn't available.")
    return ctx.automation


def _gate(kind: str):
    return lambda ctx: ctx.automation.disabled(kind) if ctx.automation is not None else "Computer control isn't available."


core, filesgate, browsergate, desktopgate = _gate("core"), _gate("files"), _gate("browser"), _gate("desktop")


# ============================================================================ finding things by name
def find_paths(guard, words: list[str], kind: str = "any", seconds: float = 3.0, limit: int = 8) -> list[Path]:
    ws = [w.lower() for w in words]
    deadline, hits = time.monotonic() + seconds, []
    for root in guard.roots:
        stack = [root]
        while stack and time.monotonic() < deadline:
            try:
                it = os.scandir(stack.pop())
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        low = e.name.lower()
                        if low in _SKIP_DIRS or low.startswith("."):
                            continue
                        is_dir = e.is_dir(follow_symlinks=False)
                        if is_dir:
                            stack.append(Path(e.path))
                        if (kind == "folder" and not is_dir) or (kind == "file" and is_dir):
                            continue
                        if all(w in low for w in ws):
                            hits.append((e.stat(follow_symlinks=False).st_mtime, Path(e.path)))
                    except OSError:
                        continue
    hits.sort(key=lambda h: h[0], reverse=True)
    return [p for _, p in hits[:limit]]


def resolve_target(hub, spoken: str, kind: str = "any", field: str = "target") -> Path:
    s = str(spoken).strip().strip("\"'")
    if re.match(r"^[A-Za-z]:[\\/]", s):
        return hub.guard.resolve(s, must_exist=True)
    loc = hub.guard.location(re.sub(r"\s*folder$", "", s.lower()))
    if loc is not None:
        return loc
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", s.lower()) if w not in _FILL]
    if not words:
        raise ToolError("Tell me which file or folder.")
    hits = find_paths(hub.guard, words, kind)
    if not hits:
        raise NotFound(f"I couldn't find a {'file or folder' if kind == 'any' else kind} called “{s}” in {', '.join(r.name for r in hub.guard.roots)}.")
    exact = [p for p in hits if p.name.lower() == s.lower() or p.stem.lower() == s.lower()]
    if len(exact) == 1:
        return exact[0]
    if len(hits) == 1:
        return hits[0]
    raise Ambiguous("Which one did you mean?\n" + "\n".join(f"{i}. {p.name}  ({p.parent.name})" for i, p in enumerate(hits[:6], 1)), [str(p) for p in hits[:6]], field)


def _where(p: Path) -> str:
    return f"{p.name}" + (f" in {p.parent.name}" if p.parent.name else "")


# ============================================================================ applications and windows
def _app_prepare(ctx: ToolContext, a: dict) -> dict:
    hub = _hub(ctx)
    hits = hub.catalog.find(a.get("name", ""))
    if not hits:
        raise NotFound(f"I couldn't find an app called “{a.get('name', '')}”. I look at your Start Menu; you can add apps with JARVIS_APPS_EXTRA.")
    if len(hits) > 1 and _norm_eq(a["name"], hits[0].name) is False:
        raise Ambiguous("Which app did you mean?\n" + "\n".join(f"{i}. {e.name}" for i, e in enumerate(hits, 1)), [e.name for e in hits], "name")
    e = hits[0]
    return {**a, "app": e.name, "target": e.target, "restricted": e.restricted}


def _norm_eq(a: str, b: str) -> bool:
    return apps._norm(a) == apps._norm(b)


async def _app_launch(ctx: ToolContext, a: dict) -> ToolResult:
    hub = _hub(ctx)
    entry = next((e for e in hub.catalog.entries().values() if e.target == a.get("target") and e.name == a.get("app")), None)
    if entry is None:  # never launch something that isn't in the catalogue
        raise ToolError("That isn't an app I know how to start.")
    before = {w.hwnd for w in await asyncio.to_thread(apps.list_windows)}
    await asyncio.to_thread(hub.launcher, entry)
    deadline = time.monotonic() + hub.launch_wait
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        if ctx.abort is not None and ctx.abort.is_set():
            raise ToolError("Stopped.")
        new = [w for w in await asyncio.to_thread(apps.list_windows) if w.hwnd not in before]
        if new:
            return ToolResult(OK, f"opened {entry.name}", f"Opened {entry.name}.", data={"windows": [w.brief() for w in new[:3]]})
    return ToolResult(OK, f"asked Windows to start {entry.name}", f"I asked Windows to start {entry.name}, but I can't see its window yet. It may still be loading.", data={"windows": []})


def _app_close_prepare(ctx: ToolContext, a: dict) -> dict:
    wins = apps.matching_windows(a.get("name", ""))
    if not wins:
        raise NotFound(f"I don't see {a.get('name', 'that app')} running.")
    for w in wins:
        apps.check_closable(w)  # JARVIS itself and core Windows processes are never offered
    exes = sorted({w.exe for w in wins})
    if len(exes) > 1:
        raise Ambiguous("Several apps match:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(exes, 1)) + "\nWhich one?", exes, "name")
    return {**a, "exe": exes[0], "shown": apps.friendly(wins[0]), "hwnds": [w.hwnd for w in wins], "pids": sorted({w.pid for w in wins}), "titles": [w.title[:60] for w in wins[:3]]}


def _app_close(ctx: ToolContext, a: dict) -> ToolResult:
    sent = 0
    live = {w.hwnd: w for w in apps.list_windows()}
    for h in a["hwnds"]:
        w = live.get(h)
        if w is not None and w.exe == a["exe"]:
            apps.close_window(w)
            sent += 1
    if not sent:
        return ToolResult(OK, "already closed", f"{a['shown']} doesn't have any open windows any more.")
    time.sleep(1.0)
    left = [w for w in apps.list_windows() if w.hwnd in a["hwnds"]]
    if left:
        return ToolResult(OK, "asked to close", f"I asked {a['shown']} to close. It's still open, probably asking whether to save your work.")
    return ToolResult(OK, f"closed {a['shown']}", f"Closed {a['shown']}.")


def _force_run(ctx: ToolContext, a: dict) -> ToolResult:
    for pid in a["pids"]:
        apps.force_kill(int(pid))
    time.sleep(0.8)
    left = [w for w in apps.list_windows() if w.pid in a["pids"]]
    if left:
        raise ToolError(f"{a['shown']} is still running, so I can't say it was ended.")
    return ToolResult(OK, f"ended {a['shown']}", f"Ended {a['shown']}. Anything unsaved in it is gone.")


def _running(ctx: ToolContext, a: dict) -> ToolResult:
    groups: dict[str, list[str]] = {}
    for w in apps.list_windows():
        groups.setdefault(w.exe, []).append(w.title)
    if not groups:
        return ToolResult(OK, "none", "I don't see any open windows.", data={"count": 0})
    lines = [f"- {exe.rsplit('.', 1)[0]}: {len(t)} window{'s' if len(t) != 1 else ''}" for exe, t in sorted(groups.items(), key=lambda kv: kv[0].lower())][:20]
    return ToolResult(OK, f"{len(groups)} apps", f"These apps have windows open ({len(groups)}):\n" + "\n".join(lines), data={"count": len(groups), "apps": sorted(groups)})


def _active(ctx: ToolContext, a: dict) -> ToolResult:
    w = apps.active_window()
    if w is None:
        return ToolResult(OK, "no active window", "I can't tell which window is active right now.")
    if own_window(w):
        return ToolResult(OK, "JARVIS", "The active window is JARVIS itself.", data={"app": w.exe, "self": True})
    return ToolResult(OK, w.exe, f"You're in {w.exe.rsplit('.', 1)[0]}: “{w.title}”.", data=w.brief())


# ============================================================================ opening things, volume, lock
_URLISH = re.compile(r"https?://[^\s]+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev|app|ai|co|edu|gov|in|uk|de|fr|info|me|tv|xyz|us|ca|au)\b(?:/[^\s]*)?", re.I)


def _open_prepare(ctx: ToolContext, a: dict) -> dict:
    hub = _hub(ctx)
    t = str(a.get("target", "")).strip()
    if a.get("kind") == "site":
        texts = []
        if ctx.memory is not None:
            texts = [m.text for m in (ctx.memory.search(t, 6) or ctx.memory.find(q=t, limit=6))]
        m = next((_URLISH.search(x) for x in texts if _URLISH.search(x)), None)
        if not m:
            raise ToolError(f"I don't know the address of “{t}”. Tell me, or say “remember that {t} is https://…” and I'll open it from then on.")
        url, _ = br.check_url_syntax(m.group(0))
        return {**a, "url": url}
    if _URLISH.fullmatch(t) or re.match(r"^https?://", t, re.I):
        url, _ = br.check_url_syntax(t)
        return {**a, "url": url}
    p = resolve_target(hub, t, "any")
    if p.is_file() and p.suffix.lower() not in OPENABLE:
        raise ToolError(f"I won't open {p.suffix or 'that kind of'} files: opening them could run a program.")
    return {**a, "path": str(p)}


def _open_run(ctx: ToolContext, a: dict) -> ToolResult:
    hub = _hub(ctx)
    if a.get("url"):
        if not hub.open_url(a["url"]):
            raise ToolError("Windows couldn't open your browser.")
        return ToolResult(OK, "opened in your browser", f"Opened {a['url']} in your browser.")
    p = hub.guard.resolve(a["path"], must_exist=True)  # re-checked at the moment of use
    if p.is_file() and p.suffix.lower() not in OPENABLE:
        raise ToolError("I won't open that kind of file.")
    hub.open_path(str(p))
    return ToolResult(OK, f"opened {p.name}", f"Opened {_where(p)}.")


def _volume(ctx: ToolContext, a: dict) -> ToolResult:
    action = a.get("action")
    code, steps, word = {"up": (0xAF, 5, "Turned the volume up"), "down": (0xAE, 5, "Turned the volume down"), "mute": (0xAD, 1, "Toggled mute"), "unmute": (0xAD, 1, "Toggled mute")}.get(action, (None, 0, ""))
    if code is None:
        raise ToolError("I can turn the volume up or down, or mute it.")
    k = ctypes.windll.user32
    for _ in range(steps):
        k.keybd_event(code, 0, 0, 0)
        k.keybd_event(code, 0, 2, 0)
    return ToolResult(OK, word.lower(), word + ("." if steps == 1 else " a few steps (Windows doesn't tell me the exact level)."))


def _lock(ctx: ToolContext, a: dict) -> ToolResult:
    if not ctypes.windll.user32.LockWorkStation():
        raise ToolError("Windows didn't lock the screen.")
    return ToolResult(OK, "locked", "Locked the computer.")


# ============================================================================ files and folders
def _parent(hub, a: dict) -> Path:
    loc = (a.get("location") or "documents").lower()
    p = hub.guard.location(loc) or (hub.guard.roots[0] if hub.guard.roots else None)
    if p is None:
        raise ToolError("There is no folder I may create things in.")
    return p


def _mkdir_prepare(ctx, a):
    hub = _hub(ctx)
    return {**a, "parent": str(_parent(hub, a)), "name": safe_name(a.get("name", ""))}


def _mkdir(ctx, a):
    hub = _hub(ctx)
    p, made = files.create_folder(hub.guard, Path(a["parent"]), a["name"])
    return ToolResult(OK, "folder created" if made else "already there", f"Created the folder “{p.name}” in {p.parent.name}." if made else f"The folder “{p.name}” already exists in {p.parent.name}; nothing changed.", data={"path": str(p)})


def _mkfile(ctx, a):
    hub = _hub(ctx)
    p = files.create_file(hub.guard, _parent(hub, a), a["name"], a.get("text", ""))
    return ToolResult(OK, "file created", f"Created {_where(p)}.", data={"path": str(p)})


def _target_prepare(kind: str = "any"):
    def prep(ctx, a):
        hub = _hub(ctx)
        p = resolve_target(hub, a["target"], kind, "target")
        if hub.guard.is_root(p) and a.get("_op") != "read":
            raise ToolError(f"I won't change the {p.name} folder itself, only what's inside it.")
        return {**a, "path": str(p), "name_shown": p.name}
    return prep


def _rename_prepare(ctx, a):
    a = _target_prepare()(ctx, a)
    new = safe_name(a.get("new_name", ""))
    p = Path(a["path"])
    if new.lower() == p.name.lower():
        raise ToolError("It already has that name.")
    return {**a, "new_name": new}


def _rename(ctx, a):
    hub = _hub(ctx)
    dst = files.rename(hub.guard, Path(a["path"]), a["new_name"])
    return ToolResult(OK, "renamed", f"Renamed “{a['name_shown']}” to “{dst.name}”.")


def _dest_prepare(ctx, a):
    a = _target_prepare()(ctx, a)
    hub = _hub(ctx)
    dest = resolve_target(hub, a["destination"], "folder", "destination")
    if not dest.is_dir():
        raise ToolError(f"“{dest.name}” isn't a folder.")
    return {**a, "dest_path": str(dest)}


def _move(ctx, a):
    hub = _hub(ctx)
    batch = hub.journal.new_batch()
    dst = files.move(hub.guard, Path(a["path"]), Path(a["dest_path"]), hub.journal, batch)
    return ToolResult(OK, "moved", f"Moved “{a['name_shown']}” into {dst.parent.name}. Say “undo” to put it back.")


def _copy(ctx, a):
    hub = _hub(ctx)
    dst = files.copy(hub.guard, Path(a["path"]), Path(a["dest_path"]))
    return ToolResult(OK, "copied", f"Copied “{a['name_shown']}” into {dst.parent.name}" + (f" as “{dst.name}”." if dst.name != a["name_shown"] else "."))


def _trash_prepare(ctx, a):
    a = _target_prepare()(ctx, a)
    p = Path(a["path"])
    return {**a, "is_dir": p.is_dir(), "count": sum(1 for _ in p.rglob("*")) if p.is_dir() else 0}


def _trash(ctx, a):
    hub = _hub(ctx)
    files.trash(hub.guard, Path(a["path"]))
    return ToolResult(OK, "moved to the Recycle Bin", f"Moved “{a['name_shown']}” to the Recycle Bin. You can restore it from there.")


def _read_prepare(ctx, a):
    hub = _hub(ctx)
    p = resolve_target(hub, a["target"], "file", "target")
    if p.is_dir():
        raise ToolError("That's a folder, not a document.")
    return {**a, "path": str(p)}


def _read(ctx, a):
    hub = _hub(ctx)
    p = hub.guard.resolve(a["path"], must_exist=True)
    text, cut = files.read_document(p)
    if not text:
        return ToolResult(OK, "empty", f"“{p.name}” has no readable text in it.")
    return ToolResult(OK, f"read {p.name}", f"{p.name}:\n{text}" + ("\n…(shortened)" if cut else ""), data={"chars": len(text), "truncated": cut})


def _search_content(ctx, a):
    hub = _hub(ctx)
    words = [w for w in a.get("words", []) if w]
    if not words:
        raise ToolError("What should I look for inside the files?")
    hits, looked, timed_out = files.find_by_content(hub.guard.roots, words, ctx.abort, ctx.settings.files_search_seconds * 2)
    what = " ".join(words)
    if not hits:
        return ToolResult(OK, "nothing found", f"No readable file contains “{what}” (I looked inside {looked} text, Word, Excel and PowerPoint files)." + (" The search timed out." if timed_out else ""), data={"count": 0})
    lines = [f"{i}. {p}\n   …{snip}…" for i, (p, snip) in enumerate(hits, 1)]
    return ToolResult(OK, f"{len(hits)} file(s)", f"Files containing “{what}”:\n" + "\n".join(lines), data={"count": len(hits), "paths": [str(p) for p, _ in hits]})


def _organize_prepare(ctx, a):
    hub = _hub(ctx)
    folder = resolve_target(hub, a.get("folder", "downloads"), "folder", "folder")
    plan = files.organize_plan(hub.guard, folder)
    if not plan:
        raise ToolError(f"There's nothing to organize in {folder.name}: no loose files of a type I recognise (files still downloading are left alone).")
    return {**a, "path": str(folder), "name_shown": folder.name, "summary": {k: len(v) for k, v in plan.items()}, "total": sum(len(v) for v in plan.values())}


def _organize(ctx, a):
    hub = _hub(ctx)
    folder = Path(a["path"])
    plan = files.organize_plan(hub.guard, folder)  # looked at again now: files may have changed since you were asked
    moved, skipped, batch = files.organize_apply(hub.guard, folder, plan, hub.journal, ctx.abort)
    return ToolResult(OK, f"moved {moved} files", f"Organized {a['name_shown']}: moved {moved} file{'s' if moved != 1 else ''} into subfolders" + (f" ({skipped} couldn't be moved and stayed put)" if skipped else "") + ". Say “undo” to put them all back.", data={"moved": moved, "skipped": skipped, "batch": batch})


def _undo_prepare(ctx, a):
    last = _hub(ctx).journal.last_batch()
    if not last:
        raise ToolError("There's nothing of mine to undo.")
    return {**a, "count": len(last)}


def _undo(ctx, a):
    hub = _hub(ctx)
    restored, failed = files.undo_last(hub.guard, hub.journal)
    return ToolResult(OK, f"restored {restored}", f"Put back {restored} file{'s' if restored != 1 else ''}." + (f" {failed} couldn't be restored (moved or removed since)." if failed else ""))


# ============================================================================ the automated browser
CAPTCHA_MSG = "This page is asking for a CAPTCHA or human check. I won't try to get past it. Please complete it yourself in the browser window, then tell me to continue."


async def _b_open(ctx, a):
    hub = _hub(ctx)
    url = await br.check_url(a.get("url", ""), ctx.settings.automation_allow_local_urls)
    await hub.browser.open()
    await hub.browser.goto(url)
    snap = await hub.browser.snapshot()
    if not snap["url"].startswith(("http://", "https://")):
        raise ToolError("The page didn't load (the browser shows an error page). Check the address and your connection.")
    try:  # a redirect must not end up somewhere we would have refused
        await br.check_url(snap["url"], ctx.settings.automation_allow_local_urls)
    except ToolError:
        await hub.browser.goto("about:blank")
        raise ToolError("That page redirected somewhere I don't open (a local or private address), so I went back.") from None
    return ToolResult(OK, f"opened {urlhost(snap['url'])}", _page_text(snap, f"Opened “{snap['title'] or snap['url']}”."), data={"url": snap["url"], "title": snap["title"], "elements": len(snap["elements"])})


def urlhost(u: str) -> str:
    return (re.sub(r"^https?://", "", u).split("/")[0]) or u


def _page_text(snap: dict, head: str) -> str:
    notes = []
    if snap["captcha"]:
        notes.append(CAPTCHA_MSG)
    elif snap["login"]:
        notes.append("This page has a sign-in form. I never type passwords: sign in yourself in the browser window if you want to.")
    return head + (" " + " ".join(notes) if notes else "")


async def _b_read(ctx, a):
    hub = _hub(ctx)
    if not hub.browser.is_open:
        raise ToolError("The browser isn't open. Ask me to go to a website first.")
    snap = await hub.browser.snapshot()
    items = [f"{e['i']}. {e['label'] or '(unlabelled)'}  [{e['type'] or e['tag']}]" for e in snap["elements"][:25]]
    body = f"{snap['title'] or snap['url']} ({urlhost(snap['url'])})\n{snap['text'][:600]}" + ("\n\nThings I can click or fill:\n" + "\n".join(items) if items else "")
    return ToolResult(OK, f"read {urlhost(snap['url'])}", _page_text(snap, body), data={"elements": snap["elements"][:25]})


def _pick(snap: dict, target: str, want_fields: bool) -> dict:
    t = str(target).strip()
    m = re.match(r"^#?(\d+)(?::|$)", t)
    els = [e for e in snap["elements"] if (not want_fields or e["tag"] in ("input", "textarea")) and (e["type"] not in ("hidden",))]
    if m:
        hit = next((e for e in snap["elements"] if e["i"] == int(m.group(1))), None)
        if hit is None:
            raise NotFound(f"There's no item number {m.group(1)} on this page.")
        return hit
    low = t.lower()
    exact = [e for e in els if (e["label"] or "").lower() == low]
    near = exact or [e for e in els if low and low in (e["label"] or "").lower()]
    if not near:
        raise NotFound(f"I can't see {'a field' if want_fields else 'a button or link'} called “{t}” on this page. Say “what's on the page” to see the options.")
    if len(near) > 1:
        raise Ambiguous("Which one?\n" + "\n".join(f"{e['i']}. {e['label'] or '(unlabelled)'}  [{e['type'] or e['tag']}]" for e in near[:6]), [f"{e['i']}: {e['label']}" for e in near[:6]], "target")
    return near[0]


async def _b_click_prepare(ctx, a):
    hub = _hub(ctx)
    if not hub.browser.is_open:
        raise ToolError("The browser isn't open. Ask me to go to a website first.")
    snap = await hub.browser.snapshot()
    if snap["captcha"]:
        raise ToolError(CAPTCHA_MSG)
    e = _pick(snap, a["target"], False)
    return {**a, "index": e["i"], "label": e["label"], "risky": bool(e["risky"]), "submits": bool(e["submit"])}


async def _b_click(ctx, a):
    hub = _hub(ctx)
    snap = await hub.browser.snapshot()
    cur = next((e for e in snap["elements"] if e["i"] == a["index"]), None)
    if cur is None or (cur["label"] or "") != (a["label"] or ""):
        raise ToolError("The page changed since I looked, so I didn't click anything. Ask again.")
    if not await hub.browser.click(a["index"]):
        raise ToolError("I couldn't click that.")
    await asyncio.sleep(1.0)
    now = await hub.browser.snapshot()
    return ToolResult(OK, f"clicked {a['label'][:30]}", _page_text(now, f"Clicked “{a['label']}”. The page now shows “{now['title'] or now['url']}”."), data={"url": now["url"]})


async def _b_type_prepare(ctx, a):
    hub = _hub(ctx)
    if not hub.browser.is_open:
        raise ToolError("The browser isn't open. Ask me to go to a website first.")
    text = str(a.get("text", ""))
    if not text or len(text) > 300:
        raise ToolError("Give me between 1 and 300 characters to type.")
    snap = await hub.browser.snapshot()
    if snap["captcha"]:
        raise ToolError(CAPTCHA_MSG)
    e = _pick(snap, a["target"], True)
    if e["secret"]:
        raise ToolError("I never type passwords or card details. Please type that one yourself in the browser window.")
    if e["tag"] not in ("input", "textarea"):
        raise ToolError("That isn't a place I can type into.")
    return {**a, "index": e["i"], "label": e["label"], "risky": bool(a.get("submit")), "n": len(text)}


async def _b_type(ctx, a):
    hub = _hub(ctx)
    snap = await hub.browser.snapshot()
    cur = next((e for e in snap["elements"] if e["i"] == a["index"]), None)
    if cur is None or cur["secret"] or (cur["label"] or "") != (a["label"] or ""):
        raise ToolError("The page changed since I looked, so I didn't type anything. Ask again.")
    if not await hub.browser.type_text(a["index"], a["text"], bool(a.get("submit"))):
        raise ToolError("I couldn't type there.")
    if a.get("submit"):
        await asyncio.sleep(1.0)
    return ToolResult(OK, f"typed {a['n']} characters", f"Typed {a['n']} characters into “{a['label']}”" + (" and pressed Enter." if a.get("submit") else "."))


async def _b_close(ctx, a):
    await _hub(ctx).browser.close()
    return ToolResult(OK, "browser closed", "Closed the automated browser.")


# ============================================================================ keyboard and mouse
def _desk_prepare(ctx, a):
    w = apps.active_window()
    if w is None:
        raise ToolError("I can't tell which window is active.")
    if own_window(w):
        raise ToolError("The active window is JARVIS itself. Switch to the app you want me to use (or ask me to open it first) and ask again.")
    return {**a, "hwnd": w.hwnd, "window": w.title[:70], "app": w.exe.rsplit(".", 1)[0]}


def _type_prepare(ctx, a):
    check_text(a.get("text", ""))
    return _desk_prepare(ctx, a)


def _press_prepare(ctx, a):
    parse_keys(a.get("keys", ""))
    return _desk_prepare(ctx, a)


def _desk_type(ctx, a):
    n = _hub(ctx).desktop.type_text(a["text"], int(a["hwnd"]), ctx.abort)
    return ToolResult(OK, f"typed {n} characters", f"Typed {n} characters into {a['app']}.")


def _desk_press(ctx, a):
    _hub(ctx).desktop.press(a["keys"], int(a["hwnd"]), ctx.abort)
    return ToolResult(OK, f"pressed {a['keys']}", f"Pressed {a['keys']} in {a['app']}.")


def _desk_click(ctx, a):
    _hub(ctx).desktop.click(int(a["x"]), int(a["y"]), int(a["hwnd"]), ctx.abort, a.get("button", "left"), bool(a.get("double")))
    return ToolResult(OK, "clicked", f"Clicked at {a['x']}, {a['y']} in {a['app']}.")


# ============================================================================ multi-step workflows
async def _wf_prepare(ctx, a):
    hub = _hub(ctx)
    steps = a.get("steps") or []
    if not (2 <= len(steps) <= 8):
        raise ToolError("A workflow needs between 2 and 8 steps.")
    for s in steps:
        t = hub.registry.get(s["tool"]) if hub.registry else None
        if t is None or s["tool"].startswith("automation."):
            raise ToolError("That workflow contains something I can't run.")
        if t.risk == DESTRUCTIVE:
            raise ToolError("Deleting or force-closing can't be part of a workflow: ask me for that on its own so I can confirm it by itself.")
        why = t.unavailable(ctx) if t.unavailable else None
        if why:
            raise ToolError(why)
    return a


async def _workflow(ctx, a):
    hub = _hub(ctx)
    steps = a["steps"]
    if hub.controller.running:
        raise ToolError(f"I'm still busy with “{hub.controller.current.title}”. Say stop to cancel it first.")
    run = hub.controller.begin(a.get("title", "Workflow"), [s["label"] for s in steps])
    run.task = asyncio.create_task(_run_steps(hub, ctx, run, steps))
    return ToolResult(OK, "started", f"Started: {run.title} ({len(steps)} steps). I'll show each step; say stop to cancel.", data={"run": run.id})


async def _run_steps(hub, ctx: ToolContext, run, steps: list[dict]) -> None:
    ctrl = hub.controller
    fg_before: int | None = None
    wait_focus = False
    try:
        for i, st in enumerate(steps):
            if run.abort.is_set():
                return
            ctrl.step(run, i, "running")
            tool = hub.registry.get(st["tool"])
            if st["tool"].startswith("desktop.") and wait_focus:
                ok = await _wait_new_foreground(fg_before)
                if not ok:
                    ctrl.step(run, i, "failed", "I couldn't tell the app came to the front, so I didn't type anything.", st["tool"], tool.risk)
                    ctrl.finish(run, "failed")
                    return
            if st["tool"] in ("app.launch", "system.open", "browser.open"):
                w = apps.active_window()
                fg_before, wait_focus = (w.hwnd if w else None), st["tool"] != "browser.open"
            sub = dataclasses.replace(ctx, in_workflow=True, abort=run.abort)
            res = await hub.registry.run(st["tool"], dict(st["args"]), sub, confirmed=True)
            if run.abort.is_set():
                return
            if not res.ok:
                reason = res.text if res.status == "error" else "this step needs your input, so I stopped. Ask for it on its own."
                ctrl.step(run, i, "failed", reason[:200], st["tool"], tool.risk)
                ctrl.finish(run, "failed")
                return
            ctrl.step(run, i, "done", res.text[:160], st["tool"], tool.risk)
        ctrl.finish(run, "done")
    except asyncio.CancelledError:
        raise
    except Exception:
        ctrl.finish(run, "failed")


async def _wait_new_foreground(before: int | None, seconds: float = 8.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        w = await asyncio.to_thread(apps.active_window)
        if w is not None and w.hwnd != before and not own_window(w):
            return True
        await asyncio.sleep(0.25)
    return False


def _steps_prompt(a: dict) -> str:
    return "Here is what I'll do:\n" + "\n".join(f"{i}. {s['label']}" for i, s in enumerate(a["steps"], 1)) + "\nI'll stop at the first step that fails."


# ============================================================================ the catalogue
def automation_tools() -> list[Tool]:
    P = Permission
    return [
        Tool("app.launch", "Starts an application from your Start Menu (never a command line).", P.SYSTEM, _app_launch, {"name": "the app's name"}, prepare=_app_prepare, unavailable=core,
             confirm=lambda c, a: bool(a.get("restricted")), prompt=lambda a: f"{a['app']} gives access to system tools or a command line. Open it?", label=lambda a: f"Open {a.get('app') or a.get('name')}"),
        Tool("app.close", "Asks an application to close (it can offer to save first).", P.SYSTEM, _app_close, {"name": "the app's name"}, blocking=True, risk=SENSITIVE, timeout=20, unavailable=core,
             prepare=_app_close_prepare, prompt=lambda a: f"Close {a['shown']} ({len(a['hwnds'])} window{'s' if len(a['hwnds']) != 1 else ''}: {', '.join(a['titles'])})? Unsaved work in it could be lost.",
             label=lambda a: f"Close {a.get('shown') or a.get('name')}"),
        Tool("app.force_close", "Ends an application's process immediately.", P.SYSTEM, _force_run, {"name": "the app's name"}, blocking=True, risk=DESTRUCTIVE, timeout=20, unavailable=core,
             prepare=_app_close_prepare, prompt=lambda a: f"FORCE-end {a['shown']}? It will stop immediately and everything unsaved in it is lost.", label=lambda a: f"Force-close {a.get('shown') or a.get('name')}"),
        Tool("apps.running", "Lists the applications that have windows open.", P.READ_LOCAL, _running, blocking=True, unavailable=core),
        Tool("window.active", "Says which window you're in right now.", P.READ_LOCAL, _active, blocking=True, unavailable=core),
        Tool("system.open", "Opens a website, file or folder with its normal program.", P.SYSTEM, _open_run, {"target": "address, file or folder"}, prepare=_open_prepare, unavailable=core,
             blocking=True, label=lambda a: f"Open {a.get('url') or a.get('name_shown') or a.get('target')}"),
        Tool("system.volume", "Turns the volume up or down, or mutes it.", P.SYSTEM, _volume, {"action": "up | down | mute"}, blocking=True, unavailable=core, label=lambda a: f"Volume {a.get('action')}"),
        Tool("system.lock", "Locks the computer.", P.SYSTEM, _lock, blocking=True, risk=SENSITIVE, unavailable=core, prompt=lambda a: "Lock the computer now?", label=lambda a: "Lock the computer"),
        Tool("files.create_folder", "Creates a folder (never replaces anything).", P.FILES_WRITE, _mkdir, {"name": "folder name", "location": "desktop | documents | downloads"}, prepare=_mkdir_prepare,
             blocking=True, unavailable=filesgate, label=lambda a: f"Create folder {a.get('name')}"),
        Tool("files.create_file", "Creates a new text file (never replaces a file, never a program).", P.FILES_WRITE, _mkfile, {"name": "file name", "location": "folder", "text": "optional contents"},
             blocking=True, unavailable=filesgate, label=lambda a: f"Create file {a.get('name')}"),
        Tool("files.rename", "Renames a file or folder.", P.FILES_WRITE, _rename, {"target": "which one", "new_name": "the new name"}, prepare=_rename_prepare, blocking=True, risk=SENSITIVE, unavailable=filesgate,
             prompt=lambda a: f"Rename “{a['name_shown']}” to “{a['new_name']}”?", label=lambda a: f"Rename {a.get('name_shown')}"),
        Tool("files.move", "Moves a file or folder into another folder (never overwrites).", P.FILES_WRITE, _move, {"target": "which one", "destination": "the folder"}, prepare=_dest_prepare, blocking=True,
             risk=SENSITIVE, unavailable=filesgate, prompt=lambda a: f"Move “{a['name_shown']}” into {Path(a['dest_path']).name}? You'll be able to undo it.", label=lambda a: f"Move {a.get('name_shown')}"),
        Tool("files.copy", "Copies a file or folder into another folder (never overwrites).", P.FILES_WRITE, _copy, {"target": "which one", "destination": "the folder"}, prepare=_dest_prepare, blocking=True,
             unavailable=filesgate, label=lambda a: f"Copy {a.get('name_shown')}"),
        Tool("files.trash", "Moves a file or folder to the Recycle Bin (never a permanent delete).", P.FILES_WRITE, _trash, {"target": "which one"}, prepare=_trash_prepare, blocking=True, risk=DESTRUCTIVE,
             unavailable=filesgate, prompt=lambda a: f"Move “{a['name_shown']}”" + (f" and the {a['count']} items inside it" if a.get("is_dir") else "") + " to the Recycle Bin? You can restore it from there.",
             label=lambda a: f"Trash {a.get('name_shown')}"),
        Tool("files.read", "Reads a text, Word, Excel or PowerPoint document.", P.READ_LOCAL, _read, {"target": "which file"}, prepare=_read_prepare, blocking=True, unavailable=filesgate),
        Tool("files.search_content", "Finds files whose text contains words (text, Word, Excel, PowerPoint).", P.READ_LOCAL, _search_content, {"words": "words to look for"}, blocking=True, timeout=40,
             unavailable=filesgate, label=lambda a: "Search inside files"),
        Tool("files.organize", "Sorts the loose files in a folder into Images, Documents, Videos, Audio, Archives and Installers subfolders.", P.FILES_WRITE, _organize, {"folder": "downloads | documents | desktop"},
             prepare=_organize_prepare, blocking=True, risk=SENSITIVE, timeout=120, unavailable=filesgate,
             prompt=lambda a: f"I'll move {a['total']} files in {a['name_shown']} into subfolders: " + ", ".join(f"{k} ({v})" for k, v in a["summary"].items()) + ". Nothing is overwritten and you can undo it.",
             label=lambda a: f"Organize {a.get('name_shown') or a.get('folder')}"),
        Tool("files.undo", "Puts back the files moved by the last organize or move.", P.FILES_WRITE, _undo, prepare=_undo_prepare, blocking=True, risk=SENSITIVE, unavailable=filesgate,
             prompt=lambda a: f"Put back the {a['count']} file{'s' if a['count'] != 1 else ''} from the last move?", label=lambda a: "Undo the last file move"),
        Tool("browser.open", "Opens a website in the automated browser.", P.BROWSER, _b_open, {"url": "address"}, timeout=40, unavailable=browsergate, label=lambda a: f"Go to {a.get('url')}"),
        Tool("browser.read", "Reads the current page and lists what can be clicked or filled.", P.BROWSER, _b_read, unavailable=browsergate, label=lambda a: "Read the page"),
        Tool("browser.click", "Clicks a button or link on the page (asks first if it submits, buys or sends).", P.BROWSER, _b_click, {"target": "its text or number"}, prepare=_b_click_prepare, timeout=30,
             unavailable=browsergate, confirm=lambda c, a: bool(a.get("risky")),
             prompt=lambda a: f"Click “{a['label']}”? " + ("It submits a form. " if a.get("submits") else "") + "That could send information, buy something or make a change.", label=lambda a: f"Click {a.get('label') or a.get('target')}"),
        Tool("browser.type", "Types into a field on the page (never passwords or card details).", P.BROWSER, _b_type, {"target": "the field", "text": "what to type", "submit": "press Enter after"}, prepare=_b_type_prepare,
             timeout=30, unavailable=browsergate, confirm=lambda c, a: bool(a.get("risky")), prompt=lambda a: f"Type {a['n']} characters into “{a['label']}” and press Enter? That submits the form.",
             label=lambda a: f"Type into {a.get('label') or a.get('target')}"),
        Tool("browser.close", "Closes the automated browser.", P.BROWSER, _b_close, unavailable=browsergate, label=lambda a: "Close the browser"),
        Tool("desktop.type", "Types text into the window you are in (keyboard control must be enabled).", P.DESKTOP_INPUT, _desk_type, {"text": "what to type"}, prepare=_type_prepare, blocking=True, risk=SENSITIVE, timeout=60,
             unavailable=desktopgate, prompt=lambda a: f"Type {len(a['text'])} characters into {a['app']} (“{a['window']}”)?", label=lambda a: f"Type into {a.get('app')}"),
        Tool("desktop.press", "Presses a key or shortcut in the window you are in.", P.DESKTOP_INPUT, _desk_press, {"keys": "like ctrl+s"}, prepare=_press_prepare, blocking=True, risk=SENSITIVE, unavailable=desktopgate,
             prompt=lambda a: f"Press {a['keys']} in {a['app']} (“{a['window']}”)?", label=lambda a: f"Press {a.get('keys')}"),
        Tool("desktop.click", "Clicks the mouse at a screen position in the window you are in.", P.DESKTOP_INPUT, _desk_click, {"x": "pixels from the left", "y": "pixels from the top"}, prepare=_desk_prepare,
             blocking=True, risk=SENSITIVE, unavailable=desktopgate, prompt=lambda a: f"Click at {a['x']}, {a['y']} in {a['app']} (“{a['window']}”)?", label=lambda a: f"Click at {a.get('x')}, {a.get('y')}"),
        Tool("automation.workflow", "Runs several steps in order, stopping at the first failure. Always confirmed once.", P.SYSTEM, _workflow, {"steps": "the steps"}, prepare=_wf_prepare, risk=SENSITIVE,
             unavailable=core, prompt=_steps_prompt, label=lambda a: a.get("title", "Workflow")),
    ]
