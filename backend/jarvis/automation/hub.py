"""The AutomationHub: everything computer control needs, built once and shared through ToolContext."""

import os
import webbrowser
from pathlib import Path
from typing import Any, Callable

from jarvis.automation import apps
from jarvis.automation.browser import Browser
from jarvis.automation.controller import AutomationController
from jarvis.automation.journal import Journal
from jarvis.automation.paths import PathGuard
from jarvis.tools.builtin import default_roots


def _open_path(path: str) -> None:
    os.startfile(path)  # noqa: S606 - a path already validated against the allowed folders and file types


def _open_url(url: str) -> bool:
    return webbrowser.open(url, new=2)


class AutomationHub:
    def __init__(self, settings: Any, db: Any, bus: Any = None):
        self.settings = settings
        roots = [Path(p) for p in settings.files_roots] or default_roots()
        self.guard = PathGuard(roots)
        self.catalog = apps.AppCatalog(settings.apps_extra)
        self.journal = Journal(db)
        self.controller = AutomationController(bus, self.journal)
        self.browser = Browser(settings, settings.data_dir)
        self.launch_wait = 6.0  # seconds to look for the new window before saying we can't see it
        self.registry: Any = None  # set after the registry exists: workflows run their steps through it
        self._desktop: Any = None
        # replaceable in tests, so most of the suite never starts a real program or opens a real window
        self.launcher: Callable[[apps.AppEntry], None] = apps.launch
        self.open_path: Callable[[str], None] = _open_path
        self.open_url: Callable[[str], bool] = _open_url

    @property
    def desktop(self):
        if self._desktop is None:
            from jarvis.automation.desktop import Desktop

            self._desktop = Desktop()
        return self._desktop

    def disabled(self, kind: str) -> str | None:
        """Why this kind of control can't be used right now (None = usable)."""
        s = self.settings
        if not s.automation_enabled:
            return "Computer control is turned off (JARVIS_AUTOMATION_ENABLED=false)."
        if not s.is_loopback:
            return "Computer control is disabled while JARVIS accepts connections from other computers."
        if kind == "browser" and not s.automation_browser:
            return "Browser automation is turned off (JARVIS_AUTOMATION_BROWSER=false)."
        if kind == "desktop" and not s.automation_desktop:
            return "Keyboard and mouse control is off. Turn it on with JARVIS_AUTOMATION_DESKTOP=true if you want it."
        if kind == "files" and not self.guard.roots:
            return "There are no folders I may work in. Set JARVIS_FILES_ROOTS."
        return None

    async def close(self) -> None:
        self.controller.stop()
        await self.browser.close()
