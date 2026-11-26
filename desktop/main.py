"""JARVIS desktop shell (Windows): a native window around the same backend + web UI.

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

from jarvis.core.config import get_settings  # noqa: E402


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
        uvicorn.Config("jarvis.main:app", host=settings.host, port=settings.port, log_level="warning")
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

    webview.create_window(settings.app_name, url, width=1100, height=720, min_size=(480, 400))
    webview.start()
    if server:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
