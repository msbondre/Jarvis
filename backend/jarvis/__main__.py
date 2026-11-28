"""Run the backend:  python -m jarvis"""

import uvicorn

from jarvis.core import lifecycle
from jarvis.core.config import get_settings


class Server(uvicorn.Server):
    """uvicorn with one addition: long-lived streams are told to end the moment shutdown starts."""

    def handle_exit(self, sig, frame) -> None:
        lifecycle.shutting_down.set()
        super().handle_exit(sig, frame)


def main() -> None:
    settings = get_settings()
    settings.check_bind()
    # timeout_graceful_shutdown: the web UI always keeps a live-events stream open, and uvicorn would otherwise wait
    # forever for it to close, so Ctrl+C would hang. After 3 s open streams are cancelled and JARVIS exits cleanly.
    Server(uvicorn.Config("jarvis.main:app", host=settings.host, port=settings.port, log_level="info", timeout_graceful_shutdown=3)).run()


if __name__ == "__main__":
    main()
