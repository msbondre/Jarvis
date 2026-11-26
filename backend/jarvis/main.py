"""FastAPI application factory."""

import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from jarvis import __version__
from jarvis.api import chat, health
from jarvis.brain.chat import Brain
from jarvis.core.config import Settings, get_settings
from jarvis.core.errors import JarvisError
from jarvis.core.logging import setup_logging
from jarvis.db.database import init_db
from jarvis.services.ollama import OllamaService
from jarvis.services.ollama import make_client as make_ollama_client

logger = logging.getLogger("jarvis")


def create_app(
    settings: Settings | None = None,
    ollama_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """`ollama_transport` lets tests substitute a mocked Ollama; production leaves it None."""
    settings = settings or get_settings()
    setup_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.started_at = time.time()
        version = init_db(settings.database_path)
        client = make_ollama_client(settings, ollama_transport)
        app.state.ollama_client = client
        app.state.ollama = OllamaService(client, settings)
        app.state.brain = Brain(app.state.ollama, settings)
        logger.info("%s %s started (db schema v%s)", settings.app_name, __version__, version)

        status = await app.state.ollama.status()
        if not status["ok"]:
            logger.warning("Ollama not reachable at %s (%s)", status["url"], status.get("error"))
        elif not status["model_available"]:
            logger.warning(
                "Ollama is up but model '%s' is not installed. Run: ollama pull %s",
                settings.ollama_model,
                settings.ollama_model,
            )
        else:
            logger.info("Ollama ready, model '%s' available", settings.ollama_model)
        yield
        await client.aclose()
        logger.info("%s stopped", settings.app_name)

    app = FastAPI(title=f"{settings.app_name} API", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(JarvisError)
    async def jarvis_error_handler(request: Request, exc: JarvisError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    app.include_router(health.router, prefix="/api")
    app.include_router(chat.router, prefix="/api")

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
