"""Health-check endpoints."""

import platform
import time

from fastapi import APIRouter, Request

from jarvis import __version__
from jarvis.db.database import check_db

router = APIRouter(tags=["health"])


@router.get("/ping")
async def ping() -> dict:
    """Cheap liveness probe (no DB / Ollama access) for launchers and watchdogs."""
    return {"pong": True}


@router.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    database = check_db(settings.database_path)
    ollama = await request.app.state.ollama.status()

    # "ok" needs the DB plus Ollama with the configured model installed. A missing Ollama or
    # model only degrades (the rest of the backend still works).
    if not database["ok"]:
        status = "error"
    elif not (ollama["ok"] and ollama["model_available"]):
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "app": settings.app_name,
        "version": __version__,
        "uptime_seconds": round(time.time() - request.app.state.started_at, 1),
        "system": {
            "platform": platform.system(),
            "python": platform.python_version(),
        },
        "database": database,
        "ollama": ollama,
    }
