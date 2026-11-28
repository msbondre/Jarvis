"""Windows desktop notifications, raised by the backend so a reminder reaches you even when no JARVIS window is open.

Uses the Windows toast API through the Windows PowerShell that ships with the OS (no extra software, no
registry change). The toast appears under PowerShell's own app name; that is the price of needing no installer.
Text is passed through environment variables, never spliced into the script, so reminder text can't inject code.
The outcome of the last attempt is recorded and shown in the UI: JARVIS only claims what it actually saw succeed.
"""

import base64
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Protocol

logger = logging.getLogger("jarvis.toast")

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$title = [System.Security.SecurityElement]::Escape($env:JARVIS_TOAST_TITLE)
$body  = [System.Security.SecurityElement]::Escape($env:JARVIS_TOAST_BODY)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast scenario='reminder'><visual><binding template='ToastGeneric'><text>$title</text><text>$body</text></binding></visual></toast>")
$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show((New-Object Windows.UI.Notifications.ToastNotification $xml))
"""
_ENCODED = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")


class Notifier(Protocol):
    def notify(self, title: str, body: str) -> None: ...


class WindowsToaster:
    def __init__(self, enabled: bool = True, timeout: float = 20.0):
        self.enabled = enabled
        self._timeout = timeout
        self.last: dict = {"ok": None, "at": None, "error": None}  # None = never tried

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32" and shutil.which("powershell") is not None

    @property
    def active(self) -> bool:
        return self.enabled and self.supported()

    def send(self, title: str, body: str) -> bool:
        """Show a toast and wait for the result (used by the 'send a test notification' button)."""
        if not self.supported():
            self.last = {"ok": False, "at": time.time(), "error": "Windows notifications are not available on this system."}
            return False
        env = {**os.environ, "JARVIS_TOAST_TITLE": title[:120], "JARVIS_TOAST_BODY": body[:400]}
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", _ENCODED],
                env=env, capture_output=True, text=True, timeout=self._timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ok = proc.returncode == 0
            err = None if ok else (proc.stderr.strip().splitlines() or ["PowerShell failed"])[0][:200]
        except (OSError, subprocess.SubprocessError) as exc:
            ok, err = False, f"{type(exc).__name__}"
        self.last = {"ok": ok, "at": time.time(), "error": err}
        logger.info("windows toast %s", "shown" if ok else f"FAILED ({err})")
        return ok

    def notify(self, title: str, body: str) -> None:
        """Fire and forget (a toast takes ~1.5 s to start PowerShell; never make the scheduler wait for it)."""
        if self.active:
            threading.Thread(target=self.send, args=(title, body), daemon=True, name="jarvis-toast").start()
