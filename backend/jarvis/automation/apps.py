"""Windows applications and windows.

Launching never runs text from a chat: a request is matched against a catalogue of real applications (your Start Menu
shortcuts, a few built-ins, and whatever you add in JARVIS_APPS_EXTRA) and only a catalogue entry is started, with no
shell and no arguments. Closing is graceful (the app is asked to close, so it can offer to save); forcing a process to
end is a separate, destructive action. JARVIS itself and core Windows processes are protected.
"""

import ctypes
import os
import re
import subprocess
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from jarvis.tools.base import ToolError

WM_CLOSE = 0x0010

# Programs that give a shell or change the system: still launchable, but only after you confirm.
_RESTRICTED = re.compile(r"powershell|command prompt|\bcmd\b|windows terminal|terminal|regedit|registry|\bwsl\b|bash|task scheduler|services|computer management|\bmmc\b|device manager|group policy", re.I)
_SKIP_SHORTCUT = re.compile(r"uninstall|readme|release notes|\bhelp\b|documentation|license|website|manual|what's new", re.I)
_PROTECTED = {"explorer.exe", "winlogon.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe", "smss.exe", "system", "dwm.exe", "svchost.exe",
              "taskhostw.exe", "sihost.exe", "fontdrvhost.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "ctfmon.exe", "msedgewebview2.exe"}

BUILTIN = {  # spoken name -> executable that ships with Windows
    "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe", "file explorer": "explorer.exe", "explorer": "explorer.exe",
    "task manager": "taskmgr.exe", "snipping tool": "snippingtool.exe", "wordpad": "wordpad.exe",
}
ALIASES = {  # spoken name -> words to look for in Start Menu names
    "chrome": "google chrome", "edge": "microsoft edge", "browser": "microsoft edge", "vscode": "visual studio code", "vs code": "visual studio code",
    "code": "visual studio code", "word": "word", "excel": "excel", "powerpoint": "powerpoint", "outlook": "outlook", "teams": "teams",
}


def _user32():
    u = ctypes.windll.user32
    u.GetForegroundWindow.restype = wintypes.HWND
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    return u


def _exe_of(pid: int) -> str:
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return os.path.basename(buf.value) if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(h)


@dataclass
class Win:
    hwnd: int
    pid: int
    title: str
    exe: str

    def brief(self) -> dict:
        return {"title": self.title, "app": self.exe, "pid": self.pid}


def _win(hwnd: int) -> Win | None:
    u = _user32()
    n = u.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return None
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(hwnd, buf, n + 1)
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return Win(int(hwnd), int(pid.value), buf.value, _exe_of(pid.value))


def active_window() -> Win | None:
    if sys.platform != "win32":
        return None
    h = _user32().GetForegroundWindow()
    return _win(h) if h else None


def list_windows() -> list[Win]:
    """Visible top-level windows that have a title (what you'd see in the taskbar), excluding tool windows."""
    if sys.platform != "win32":
        return []
    u, out = _user32(), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if u.IsWindowVisible(hwnd) and not (u.GetWindowLongW(hwnd, -20) & 0x80):  # WS_EX_TOOLWINDOW
            w = _win(hwnd)
            if w and w.exe:
                out.append(w)
        return True

    u.EnumWindows(cb, 0)
    return [w for w in out if w.title not in ("Program Manager", "Settings") or w.exe.lower() != "explorer.exe"]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower().replace("&", " and ")).strip()


@dataclass
class AppEntry:
    name: str
    target: str  # a .lnk shortcut or an executable
    restricted: bool = False


class AppCatalog:
    def __init__(self, extra: dict[str, str] | None = None, start_menu: list[Path] | None = None):
        self._extra = {_norm(k): v for k, v in (extra or {}).items()}
        self._dirs = start_menu if start_menu is not None else [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        ]
        self._cache: dict[str, AppEntry] | None = None

    def entries(self) -> dict[str, AppEntry]:
        if self._cache is None:
            found: dict[str, AppEntry] = {}
            for d in self._dirs:
                if not d.is_dir():
                    continue
                for lnk in d.rglob("*.lnk"):
                    if _SKIP_SHORTCUT.search(lnk.stem):
                        continue
                    found.setdefault(_norm(lnk.stem), AppEntry(lnk.stem, str(lnk), bool(_RESTRICTED.search(lnk.stem))))
            for k, exe in BUILTIN.items():
                found.setdefault(k, AppEntry(k.title(), exe, False))
            for k, path in self._extra.items():
                found[k] = AppEntry(k.title(), path, bool(_RESTRICTED.search(k)))
            self._cache = found
        return self._cache

    def find(self, spoken: str) -> list[AppEntry]:
        """Best matches for what the user said: one entry = clear, several = ask which."""
        q = _norm(spoken)
        if not q:
            return []
        q = _norm(ALIASES.get(q, q))
        ents = self.entries()
        if q in ents:
            return [ents[q]]
        words = set(q.split())
        pre = [e for k, e in ents.items() if k.startswith(q)]
        hits = pre or [e for k, e in ents.items() if words <= set(k.split())]
        uniq = {e.name: e for e in hits}
        return sorted(uniq.values(), key=lambda e: len(e.name))[:6]


def launch(entry: AppEntry) -> None:
    """Start a catalogue entry exactly as double-clicking it would. No shell, no arguments."""
    t = entry.target
    try:
        if t.lower().endswith(".lnk") or os.path.basename(t) == t:  # a shortcut, or a Windows built-in on PATH
            if t.lower().endswith(".lnk"):
                os.startfile(t)  # noqa: S606 - a Start Menu shortcut chosen from the catalogue, not user text
            else:
                subprocess.Popen([t], close_fds=True, creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_PROCESS_GROUP
        else:
            if not Path(t).is_file():
                raise ToolError(f"{entry.name} isn't at {t} any more.")
            subprocess.Popen([t], close_fds=True, creationflags=0x00000008 | 0x00000200)
    except OSError as exc:
        raise ToolError(f"Windows couldn't start {entry.name} ({exc.strerror or type(exc).__name__}).") from exc


def _protected_pids() -> set[int]:
    """JARVIS's own process (and its parent, which may be the launcher) must never be closed by a voice command."""
    return {os.getpid(), os.getppid()}


def matching_windows(spoken: str) -> list[Win]:
    q = _norm(ALIASES.get(_norm(spoken), spoken))
    qw = set(q.split())
    wins = list_windows()
    by_exe = [w for w in wins if q and (q == _norm(w.exe.rsplit(".", 1)[0]) or q in _norm(w.exe.rsplit(".", 1)[0]))]
    if by_exe:  # the program's own name beats a window that merely mentions the word in its title
        return by_exe
    return [w for w in wins if q and (qw <= set(_norm(w.title).split()) or q in _norm(w.title))]


def friendly(w: "Win") -> str:
    """What to call this app to a person: Store apps all run inside ApplicationFrameHost, so use the window title there."""
    return w.title[:40] if w.exe.lower() == "applicationframehost.exe" else w.exe.rsplit(".", 1)[0]


def check_closable(w: Win) -> None:
    if w.pid in _protected_pids() or w.exe.lower() in _PROTECTED:
        raise ToolError(f"I won't close {w.exe}: it's part of Windows or of JARVIS itself.")


def close_window(w: Win) -> None:
    """Ask the window to close, like clicking its X (an app with unsaved work will offer to save)."""
    check_closable(w)
    if not _user32().PostMessageW(w.hwnd, WM_CLOSE, 0, 0):
        raise ToolError(f"Windows didn't let me close “{w.title}”.")


def force_kill(pid: int) -> None:
    if not isinstance(pid, int) or pid <= 4 or pid in _protected_pids():
        raise ToolError("I won't end that process.")
    exe = next((w.exe for w in list_windows() if w.pid == pid), "")
    if exe.lower() in _PROTECTED:
        raise ToolError(f"I won't end {exe}.")
    r = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, timeout=10, creationflags=0x08000000)  # list args, no shell
    if r.returncode != 0:
        raise ToolError("Windows couldn't end that process.")
