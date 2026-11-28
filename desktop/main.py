"""JARVIS desktop shell (Windows): a native window around the same backend + web UI.

Same UI and backend as the browser version (nothing is duplicated): this only adds a native window.
Run from the project root:  backend\\.venv\\Scripts\\python.exe desktop\\main.py
Options:  --check   start backend, verify /api/health, exit (no window; used for testing)
"""

import argparse
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from jarvis.core import lifecycle  # noqa: E402
from jarvis.core.config import get_settings  # noqa: E402


def attach_console_log() -> bool:
    """Under pythonw.exe (the no-console launch) there is no stdout/stderr, and libraries that print or log to them
    (uvicorn's log setup calls stderr.isatty()) crash at start-up with nothing to read. Give them a log file instead.
    Returns True when there was no console (so a fatal error should be shown in a dialog)."""
    if sys.stdout is not None and sys.stderr is not None:
        return False
    logs = get_settings().data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stream = open(logs / "desktop-console.log", "a", buffering=1, encoding="utf-8", errors="replace")  # noqa: SIM115 - lives for the whole process
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream
    return True


def show_fatal(message: str) -> None:
    """A dialog for the no-console launch, where a printed error would never be seen."""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "JARVIS could not start", 0x10)
    except Exception:  # noqa: BLE001 - nothing more can be done
        pass


def backend_up(url: str) -> bool:
    try:
        return httpx.get(f"{url}/api/ping", timeout=1.0).status_code == 200
    except httpx.HTTPError:
        return False


def start_backend(settings) -> uvicorn.Server | None:
    """Start the API in a background thread unless one is already running."""
    url = f"http://{settings.host}:{settings.port}"
    if backend_up(url):
        return None
    server = uvicorn.Server(
        uvicorn.Config("jarvis.main:app", host=settings.host, port=settings.port, log_level="warning", timeout_graceful_shutdown=3)
    )
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):  # wait up to ~10 s
        if backend_up(url):
            return server
        time.sleep(0.2)
    raise RuntimeError("Backend failed to start")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="verify backend and exit")
    args = parser.parse_args()

    settings = get_settings()
    settings.check_bind()
    url = f"http://{settings.host}:{settings.port}"
    server = start_backend(settings)

    if args.check:
        print(httpx.get(f"{url}/api/health", timeout=5).json()["status"])
        if server:
            server.should_exit = True
        return 0

    try:
        import webview  # pywebview; uses the built-in Edge WebView2 runtime on Windows
    except ImportError:
        print("pywebview not installed. Run: backend\\.venv\\Scripts\\pip install -r desktop\\requirements.txt")
        return 1

    webview.create_window(
        settings.app_name,
        url,
        width=1240,
        height=820,
        min_size=(760, 560),
        background_color="#04070d",  # same as the UI, so there is no white flash while it loads
        text_select=True,  # pywebview blocks selecting text by default; users need to copy replies
    )
    # A persistent profile (not pywebview's default private mode) so the microphone permission
    # decision and the user's voice settings survive restarts. Kept in data/ (git-ignored).
    webview.start(private_mode=False, storage_path=str(settings.data_dir / "webview"))
    if server:
        lifecycle.shutting_down.set()
        server.should_exit = True
    return 0


def run() -> int:
    windowless = attach_console_log()
    try:
        return main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - last line of defence: say what went wrong instead of vanishing
        import traceback

        traceback.print_exc()
        if windowless:
            log = get_settings().data_dir / "logs" / "desktop-console.log"
            show_fatal(f"{type(exc).__name__}: {exc}\n\nDetails: {log}\nTo diagnose, run scripts\\doctor.ps1")
        return 1


if __name__ == "__main__":
    sys.exit(run())
