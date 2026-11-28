"""Controlled mouse and keyboard input (Windows SendInput). Disabled unless JARVIS_AUTOMATION_DESKTOP=true.

Safety rules, enforced here:
  * input goes only to the window that was active when you asked (checked before it starts and every few characters);
    if focus moves anywhere else, JARVIS stops and says so, instead of typing into the wrong place
  * JARVIS never types into its own window, never uses the Windows key, and refuses system combinations
    (Alt+F4, Ctrl+Alt+Del, Ctrl+Shift+Esc)
  * the Stop button (or throwing the mouse into the top-left screen corner) ends input immediately
"""

import ctypes
import time
from ctypes import wintypes
from threading import Event

from jarvis.automation import apps
from jarvis.tools.base import ToolError

ULONG_PTR = ctypes.c_size_t
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x2, 0x4
MAX_TEXT = 500

VK = {"enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E, "space": 0x20, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, **{f"f{i}": 0x6F + i for i in range(1, 13)}}
MODS = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10}
BLOCKED = [{"alt", "f4"}, {"ctrl", "alt", "delete"}, {"ctrl", "shift", "esc"}, {"ctrl", "alt", "del"}]


class _Ki(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _Mi(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _Hi(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("ki", _Ki), ("mi", _Mi), ("hi", _Hi)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(*inputs: _Input) -> None:
    arr = (_Input * len(inputs))(*inputs)
    if ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_Input)) != len(inputs):
        raise ToolError("Windows blocked the input (a program running as administrator can't be controlled).")


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> _Input:
    i = _Input(1)
    i.u.ki = _Ki(vk, scan, flags, 0, 0)
    return i


def _mouse(flags: int) -> _Input:
    i = _Input(0)
    i.u.mi = _Mi(0, 0, 0, flags, 0, 0)
    return i


def own_window(w: "apps.Win | None") -> bool:
    return w is not None and (w.pid in apps._protected_pids() or "jarvis" in w.title.lower())


def parse_keys(spec: str) -> list[int]:
    """'ctrl+s' -> virtual-key codes. Refuses the Windows key and system combinations."""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts or len(parts) > 4:
        raise ToolError("Tell me which keys, like “ctrl+s” or “enter”.")
    if "win" in parts or "windows" in parts or "super" in parts:
        raise ToolError("I don't use the Windows key.")
    if any(set(parts) >= b for b in BLOCKED):
        raise ToolError(f"I won't press {spec}: it closes windows or opens system screens.")
    codes = []
    for p in parts:
        if p in MODS:
            codes.append(MODS[p])
        elif p in VK:
            codes.append(VK[p])
        elif len(p) == 1 and p.isalnum():
            codes.append(ord(p.upper()))
        else:
            raise ToolError(f"I don't know the key “{p}”.")
    return codes


def check_text(text: str) -> str:
    if not text or len(text) > MAX_TEXT:
        raise ToolError(f"Give me between 1 and {MAX_TEXT} characters to type.")
    return text


class Desktop:
    def __init__(self) -> None:
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # so mouse coordinates mean real screen pixels
        except (AttributeError, OSError):
            pass
        u = ctypes.windll.user32
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]

    # ---- guards
    def cursor(self) -> tuple[int, int]:
        p = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def failsafe(self) -> None:
        x, y = self.cursor()
        if x <= 2 and y <= 2:
            raise ToolError("Stopped: the mouse was thrown into the top-left corner.")

    def ensure_target(self, hwnd: int, abort: Event | None = None) -> None:
        """The window you meant must be the active one. If you pressed Yes in JARVIS, bring yours back first."""
        if abort is not None and abort.is_set():
            raise ToolError("Stopped.")
        self.failsafe()
        for attempt in range(8):
            cur = apps.active_window()
            if cur is not None and cur.hwnd == hwnd:
                return
            if attempt == 0:
                ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)  # a tap of Alt lets SetForegroundWindow succeed
                ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            time.sleep(0.15)
        cur = apps.active_window()
        raise ToolError(f"The active window isn't the one you meant (it is “{cur.title if cur else 'unknown'}”), so I didn't send any input.")

    # ---- actions
    def type_text(self, text: str, hwnd: int, abort: Event | None, delay: float = 0.008) -> int:
        check_text(text)
        self.ensure_target(hwnd, abort)
        n = 0
        for ch in text:
            if n % 8 == 0:
                self.ensure_target(hwnd, abort)  # focus moved or Stop pressed mid-way: stop right there
            if ch in "\r\n":
                _send(_key(0x0D), _key(0x0D, 0, KEYEVENTF_KEYUP))
            elif ch == "\t":
                _send(_key(0x09), _key(0x09, 0, KEYEVENTF_KEYUP))
            elif ord(ch) >= 32:
                data = ch.encode("utf-16-le")  # one UTF-16 unit at a time (surrogate pairs for emoji)
                for k in range(0, len(data), 2):
                    u = int.from_bytes(data[k:k + 2], "little")
                    _send(_key(0, u, KEYEVENTF_UNICODE), _key(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            n += 1
            time.sleep(delay)
        return n

    def press(self, spec: str, hwnd: int, abort: Event | None) -> None:
        codes = parse_keys(spec)
        self.ensure_target(hwnd, abort)
        for c in codes:
            _send(_key(c))
        for c in reversed(codes):
            _send(_key(c, 0, KEYEVENTF_KEYUP))

    def click(self, x: int, y: int, hwnd: int, abort: Event | None, button: str = "left", double: bool = False) -> None:
        u = ctypes.windll.user32
        vx, vy, vw, vh = (u.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        if not (vx + 5 <= x < vx + vw - 5 and vy + 5 <= y < vy + vh - 5):
            raise ToolError("That point is outside the screen (or in a corner I keep clear for the emergency stop).")
        if button not in ("left", "right"):
            raise ToolError("I can click with the left or right button.")
        self.ensure_target(hwnd, abort)
        u.SetCursorPos(x, y)
        down, up = (0x2, 0x4) if button == "left" else (0x8, 0x10)
        for _ in range(2 if double else 1):
            _send(_mouse(down), _mouse(up))
            time.sleep(0.05)
