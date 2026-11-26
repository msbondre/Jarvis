"""FastAPI application factory."""

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from jarvis import __version__
from jarvis.api import health
from jarvis.core.config import Settings, get_settings
from jarvis.core.logging import setup_logging
from jarvis.db.database import init_db
from jarvis.services.ollama import make_client as make_ollama_client

logger = logging.getLogger("jarvis")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.started_at = time.time()
        version = init_db(settings.database_path)
        app.state.ollama_client = make_ollama_client(
            settings.ollama_base_url, settings.ollama_timeout_seconds
        )
        logger.info("%s %s started (db schema v%s)", settings.app_name, __version__, version)
        yield
        await app.state.ollama_client.aclose()
        logger.info("%s stopped", settings.app_name)

    app = FastAPI(title=f"{settings.app_name} API", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router, prefix="/api")

    # Serve the built web UI (same files power the browser and the desktop shell).
    dist = settings.frontend_dist
    if (dist / "index.html").exists():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(dist / "index.html")

    return app


app = create_app()
