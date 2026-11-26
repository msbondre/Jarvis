"""Run the backend:  python -m jarvis"""

import uvicorn

from jarvis.core.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run("jarvis.main:app", host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
