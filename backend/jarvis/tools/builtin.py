"""Built-in tools. They wrap capabilities JARVIS already has (memory, tasks) and add the clock, system information
and local file search. Every answer is rendered by code from real data, never improvised by the language model."""

import ctypes
import os
import platform
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jarvis import __version__
from jarvis.core.timeutil import from_db, local
from jarvis.services.timeparse import describe
from jarvis.tools.base import OK, Permission, Tool, ToolContext, ToolError, ToolResult


# ===================================================================== clock
def _datetime(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    now = datetime.now().astimezone()
    clock = now.strftime("%I:%M %p").lstrip("0")
    what = args.get("what", "both")
    day = now.strftime("%A, %d %B %Y").lstrip("0")
    text = {"time": f"It's {clock}.", "date": f"Today is {day}."}.get(what, f"It's {clock} on {day}.")
    return ToolResult(OK, f"{clock}, {day}", text, data={"iso": now.isoformat(), "timezone": now.tzname()})


# ===================================================================== system information
class _MemStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("avail", ctypes.c_ulonglong),
                ("ptotal", ctypes.c_ulonglong), ("pavail", ctypes.c_ulonglong), ("vtotal", ctypes.c_ulonglong), ("vavail", ctypes.c_ulonglong),
                ("vext", ctypes.c_ulonglong)]


class _PowerStatus(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


def _cpu_name() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return " ".join(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).split())
    except Exception:
        return platform.processor() or "unknown processor"


def system_snapshot() -> dict[str, Any]:
    """Raw facts about this computer (Windows APIs through ctypes/winreg: no extra packages)."""
    snap: dict[str, Any] = {"os": f"{platform.system()} {platform.release()} ({platform.version()})", "cpu": _cpu_name(),
                            "cores": os.cpu_count(), "python": platform.python_version(), "jarvis": __version__}
    if sys.platform == "win32":
        m = _MemStatus()
        m.length = ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            snap["ram_total"], snap["ram_free"] = int(m.total), int(m.avail)
        k32 = ctypes.windll.kernel32
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        snap["uptime_seconds"] = int(k32.GetTickCount64() // 1000)
        p = _PowerStatus()
        if k32.GetSystemPowerStatus(ctypes.byref(p)) and p.percent != 255:
            snap["battery_percent"], snap["on_ac"] = int(p.percent), bool(p.ac == 1)
    try:
        d = shutil.disk_usage(Path.home().anchor or "/")
        snap["disk_total"], snap["disk_free"] = d.total, d.free
        snap["disk_name"] = Path.home().anchor or "/"
    except OSError:
        pass
    return snap


def _system_info(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    topic = args.get("topic", "all")
    s = system_snapshot()
    lines: dict[str, str] = {}
    lines["os"] = f"Operating system: {s['os']}"
    lines["cpu"] = f"Processor: {s['cpu']} ({s['cores']} logical cores)"
    if "ram_total" in s:
        used = s["ram_total"] - s["ram_free"]
        lines["memory"] = f"Memory (RAM): {_gb(s['ram_total'])} total, {_gb(s['ram_free'])} free ({used / s['ram_total']:.0%} in use)"
    if "disk_total" in s:
        lines["disk"] = f"Disk {s['disk_name']}: {_gb(s['disk_total'])} total, {_gb(s['disk_free'])} free ({s['disk_free'] / s['disk_total']:.0%} free)"
    if "uptime_seconds" in s:
        up = timedelta(seconds=s["uptime_seconds"])
        lines["uptime"] = f"Up for {up.days} d {up.seconds // 3600} h {up.seconds % 3600 // 60} min since the last restart"
    if "battery_percent" in s:
        lines["battery"] = f"Battery: {s['battery_percent']}% ({'plugged in' if s['on_ac'] else 'on battery'})"
    elif topic == "battery":
        lines["battery"] = "No battery was detected (this looks like a desktop)."
    lines["software"] = f"JARVIS {s['jarvis']} on Python {s['python']}"
    if topic != "all":
        key = {"ram": "memory"}.get(topic, topic)
        if key not in lines:
            raise ToolError(f"I can't read “{topic}” information.")
        chosen = [lines[key]]
    else:
        chosen = [lines[k] for k in ("os", "cpu", "memory", "disk", "uptime", "battery") if k in lines]
    return ToolResult(OK, f"read {topic} info", "\n".join(chosen), data={k: v for k, v in s.items()})


# ===================================================================== local file search
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "$recycle.bin", "appdata", "site-packages", ".cache", ".idea", "system volume information"}
_EXT_WORDS = {"pdf": "pdf", "pdfs": "pdf", "docx": "docx", "word": "docx", "xlsx": "xlsx", "excel": "xlsx", "spreadsheet": "xlsx", "csv": "csv",
              "pptx": "pptx", "powerpoint": "pptx", "slides": "pptx", "txt": "txt", "png": "png", "jpg": "jpg", "jpeg": "jpg", "zip": "zip", "mp3": "mp3", "mp4": "mp4"}


def default_roots() -> list[Path]:
    home = Path.home()
    return [p for p in (home / "Documents", home / "Desktop", home / "Downloads") if p.is_dir()]


def search_roots(ctx: ToolContext) -> list[Path]:
    configured = [Path(p) for p in ctx.settings.files_roots]
    return [p.resolve() for p in (configured or default_roots()) if p.is_dir()]


def _find_files(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    words = [w.lower() for w in args.get("keywords", []) if w]
    ext = (args.get("ext") or "").lower().lstrip(".")
    if not words and not ext:
        raise ToolError("Tell me part of the file's name, or its type (like pdf).")
    roots = search_roots(ctx)
    if not roots:
        raise ToolError("There are no folders to search. Set JARVIS_FILES_ROOTS to the folders I may look in.")
    limit, deadline = ctx.settings.files_max_results, time.monotonic() + ctx.settings.files_search_seconds
    hits: list[tuple[float, Path, int]] = []
    scanned, truncated = 0, False
    for root in roots:
        stack = [root]
        while stack:
            if time.monotonic() > deadline or scanned > 300_000:
                truncated = True
                break
            try:
                it = os.scandir(stack.pop())
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if e.name.lower() in _SKIP_DIRS or e.name.startswith("."):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                            continue
                        scanned += 1
                        name = e.name.lower()
                        if ext and not name.endswith("." + ext):
                            continue
                        if all(w in name for w in words):
                            st = e.stat(follow_symlinks=False)
                            hits.append((st.st_mtime, Path(e.path), st.st_size))
                    except OSError:
                        continue
    hits.sort(key=lambda h: h[0], reverse=True)  # newest first
    what = " ".join(words + ([f".{ext}"] if ext else []))
    where = ", ".join(r.name for r in roots)
    if not hits:
        note = " (the search timed out before finishing, so it may be incomplete)" if truncated else ""
        return ToolResult(OK, "no files found", f"I didn't find any files matching “{what}” in {where}{note}.", data={"count": 0, "scanned": scanned})
    shown = hits[:limit]
    lines = [f"{i}. {p}  ({_size(sz)}, {datetime.fromtimestamp(m):%d %b %Y})" for i, (m, p, sz) in enumerate(shown, 1)]
    more = f"\n…and {len(hits) - limit} more." if len(hits) > limit else ""
    note = "\n(The search timed out, so there may be more.)" if truncated else ""
    return ToolResult(OK, f"{len(hits)} file(s) found", f"Found {len(hits)} file{'s' if len(hits) != 1 else ''} matching “{what}” (newest first):\n" + "\n".join(lines) + more + note,
                      data={"count": len(hits), "scanned": scanned, "paths": [str(p) for _, p, _ in shown]})


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# ===================================================================== memory (wraps MemoryService)
def _memory_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.memory is None:
        raise ToolError("Memory is turned off.")
    q = (args.get("query") or "").strip()
    items = (ctx.memory.search(q, 6) or ctx.memory.find(q=q, limit=6)) if q else ctx.memory.find(limit=8)
    if not items:
        return ToolResult(OK, "nothing saved", f"I don't have anything saved about {q}." if q else "I don't have anything saved about you yet.", data={"count": 0})
    return ToolResult(OK, f"{len(items)} memor{'y' if len(items) == 1 else 'ies'}", "\n".join(f"- {m.text}" for m in items), data={"count": len(items), "ids": [m.id for m in items], "texts": [m.text for m in items]})


# ===================================================================== tasks (wraps TaskService)
def _tasks_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.tasks is None:
        raise ToolError("Tasks and reminders are turned off.")
    kind, when = args.get("kind"), args.get("when")
    items = ctx.tasks.find(kind=kind, status="open", limit=200)
    now = local(ctx.tasks.now())
    today = now.date()
    label = {"today": "due today", "tomorrow": "due tomorrow", "week": "due in the next 7 days", "overdue": "overdue"}.get(when or "", "open")

    def keep(t) -> bool:
        if when == "overdue":
            return t.overdue(ctx.tasks.now())
        if when is None:
            return True
        if not t.due_at:
            return False
        d = local(from_db(t.due_at)).date()
        return {"today": d == today, "tomorrow": d == today + timedelta(days=1), "week": today <= d <= today + timedelta(days=7)}.get(when, True)

    items = [t for t in items if keep(t)]
    noun = {"task": "task", "reminder": "reminder"}.get(kind or "", "item")
    if not items:
        return ToolResult(OK, "none", f"You have no {label} {noun}s.", data={"count": 0})
    lines = []
    for i, t in enumerate(items[:10], 1):
        due = f" ({'OVERDUE, was ' if t.overdue(ctx.tasks.now()) else ''}{describe(local(from_db(t.due_at)), now)})" if t.due_at else ""
        lines.append(f"{i}. {t.title}{due}" + (" [reminder]" if t.kind == "reminder" and not kind else ""))
    more = f"\n…and {len(items) - 10} more. Open the Tasks tab to see them all." if len(items) > 10 else ""
    n = len(items)
    return ToolResult(OK, f"{n} {label}", f"You have {n} {label} {noun}{'s' if n != 1 else ''}:\n" + "\n".join(lines) + more, data={"count": n, "ids": [t.id for t in items]})


def builtin_tools() -> list[Tool]:
    return [
        Tool("datetime.now", "Tells the current local time and date.", Permission.READ_LOCAL, _datetime, {"what": "time | date | both"}),
        Tool("system.info", "Reads this computer's operating system, processor, memory, disk, uptime and battery.", Permission.READ_LOCAL, _system_info,
             {"topic": "all | memory | disk | cpu | os | uptime | battery"}, blocking=True),
        Tool("files.search", "Finds files by name (never opens or reads them) inside the folders you allowed.", Permission.READ_LOCAL, _find_files,
             {"keywords": "words that must appear in the file name", "ext": "optional file type, e.g. pdf"}, blocking=True),
        Tool("memory.search", "Looks up what you asked JARVIS to remember.", Permission.READ_LOCAL, _memory_search, {"query": "what to look up"}),
        Tool("tasks.list", "Lists your open tasks and reminders, optionally for today, tomorrow, this week or overdue.", Permission.READ_LOCAL, _tasks_list,
             {"kind": "task | reminder | (both)", "when": "today | tomorrow | week | overdue | (any)"}),
    ]
