"""Health-check endpoint."""

import platform
import time

from fastapi import APIRouter, Request

from jarvis import __version__
from jarvis.db.database import check_db
from jarvis.services.ollama import check_ollama

router = APIRouter(tags=["health"])


@router.get("/ping")
async def ping() -> dict:
    """Cheap liveness probe (no DB / Ollama access) for launchers and watchdogs."""
    return {"pong": True}


@router.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    database = check_db(settings.database_path)
    ollama = await check_ollama(request.app.state.ollama_client)

    # Backend is "ok" when the DB works; a missing Ollama only degrades (AI brain is Phase 2).
    if not database["ok"]:
        status = "error"
    elif not ollama["ok"]:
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
