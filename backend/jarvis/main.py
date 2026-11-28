"""FastAPI application factory."""

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from jarvis import __version__
from jarvis.api import assistant, automation as automation_api, chat, health, stt, tts, wake
from jarvis.api import tools as tools_api
from jarvis.brain.agent import Agent
from jarvis.automation.hub import AutomationHub
from jarvis.brain.chat import Brain
from jarvis.brain.commands import CommandHandler
from jarvis.core.config import Settings, get_settings
from jarvis.core.errors import JarvisError
from jarvis.core.logging import setup_logging
from jarvis.core.security import LocalOnlyGuard
from jarvis.db.database import Database, init_db
from jarvis.integrations.google import GoogleAccount, SecretStore
from jarvis.services.conversations import ConversationStore
from jarvis.services.events import EventBus
from jarvis.services.memory import MemoryService
from jarvis.services.scheduler import ReminderScheduler
from jarvis.services.tasks import TaskService
from jarvis.services.toast import WindowsToaster
from jarvis.services.ollama import OllamaService
from jarvis.services.ollama import make_client as make_ollama_client
from jarvis.services.stt import SpeechToText
from jarvis.services.tts import TextToSpeech
from jarvis.services.wakeword import WakeWord
from jarvis.tools import build_registry

logger = logging.getLogger("jarvis")


def create_app(
    settings: Settings | None = None,
    ollama_transport: httpx.AsyncBaseTransport | None = None,
    stt_model_factory: Callable[[Settings], Any] | None = None,
    tts_engine_factory: Callable[[Settings, str], Any] | None = None,
    wake_models_factory: Callable[[Settings, str], Any] | None = None,
    notifier: Any | None = None,
    web_transport: httpx.AsyncBaseTransport | None = None,
    google_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """The optional arguments let tests substitute a mocked Ollama / speech model / voice / wake-word model;
    production leaves them None."""
    settings = settings or get_settings()
    setup_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.started_at = time.time()
        try:
            version = init_db(settings.database_path, settings.backup_keep)
        except sqlite3.DatabaseError as exc:  # corrupt or not a database: say what to do instead of a stack trace
            logger.critical("The database %s can't be opened (%s). Restore a copy from %s (scripts\\restore.ps1) or move the file away to start fresh.",
                            settings.database_path, type(exc).__name__, settings.database_path.parent / "backups")
            raise RuntimeError(f"Database problem: {settings.database_path} can't be opened. See the log for how to recover.") from exc
        db = Database(settings.database_path)
        st = app.state
        st.memory = MemoryService(db, settings) if settings.memory_enabled else None
        st.tasks = TaskService(db) if settings.reminders_enabled else None
        st.conversations = ConversationStore(db) if settings.history_enabled else None
        st.bus = EventBus()
        st.toaster = notifier if notifier is not None else WindowsToaster(enabled=settings.reminder_toast)
        st.scheduler = (
            ReminderScheduler(st.tasks, st.bus, st.toaster, settings.reminder_poll_seconds, settings.reminder_late_seconds) if st.tasks else None
        )
        st.commands = CommandHandler(st.memory, st.tasks, st.scheduler, settings.memory_enabled, settings.reminders_enabled)
        scheduler_task = asyncio.create_task(st.scheduler.run()) if st.scheduler else None
        client = make_ollama_client(settings, ollama_transport)
        app.state.ollama_client = client
        app.state.ollama = OllamaService(client, settings)
        st.google = GoogleAccount(settings, SecretStore(settings.data_dir / "secrets"), google_transport)
        st.registry = build_registry(settings)
        st.automation = AutomationHub(settings, db, st.bus)
        st.automation.registry = st.registry
        st.agent = Agent(st.registry, settings, st.memory, st.tasks, st.scheduler, st.google, web_transport, st.automation) if settings.tools_enabled else None
        app.state.brain = Brain(app.state.ollama, settings, st.memory, st.conversations, st.commands, st.agent)
        app.state.stt = SpeechToText(settings, stt_model_factory)
        if settings.stt_preload:
            asyncio.create_task(asyncio.to_thread(app.state.stt.warm_up))
        app.state.tts = TextToSpeech(settings, tts_engine_factory)
        if settings.tts_preload:
            asyncio.create_task(asyncio.to_thread(app.state.tts.warm_up))
        app.state.wake = WakeWord(settings, wake_models_factory)  # loads nothing until a window enables listening
        logger.info("%s %s started (db schema v%s)", settings.app_name, __version__, version)

        async def report_ollama() -> None:  # in the background: a slow or absent Ollama must never delay JARVIS starting
            status = await app.state.ollama.status()
            if not status["ok"]:
                logger.warning("Ollama not reachable at %s (%s)", status["url"], status.get("error"))
            elif not status["model_available"]:
                logger.warning("Ollama is up but model '%s' is not installed. Run: ollama pull %s", settings.ollama_model, settings.ollama_model)
            else:
                logger.info("Ollama ready, model '%s' available", settings.ollama_model)

        ollama_report = asyncio.create_task(report_ollama())
        yield
        ollama_report.cancel()
        await st.automation.close()  # stops any running automation and closes the automated browser
        if scheduler_task is not None:
            scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler_task
        await client.aclose()
        db.close()  # releases the database file (it would otherwise stay locked until the process ends)
        logger.info("%s stopped", settings.app_name)

    app = FastAPI(title=f"{settings.app_name} API", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # added last = outermost: checked before anything else (Host + Origin rules, security headers; see core/security.py)
    app.add_middleware(LocalOnlyGuard, allowed_hosts=settings.allowed_hosts, allowed_origins=settings.cors_origins)
    if not settings.is_loopback:
        logger.warning("JARVIS is listening on %s, not only on this computer. The API has NO login. Computer control is disabled.", settings.host)

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
        # never leak a stack trace (paths, code, data) to the client; the log records what failed and where, not the content
        logger.error("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "Something went wrong inside JARVIS. The details are in the log."}})

    @app.exception_handler(JarvisError)
    async def jarvis_error_handler(request: Request, exc: JarvisError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    app.include_router(health.router, prefix="/api")
    app.include_router(chat.router, prefix="/api")
    app.include_router(stt.router, prefix="/api")
    app.include_router(tts.router, prefix="/api")
    app.include_router(wake.router, prefix="/api")
    app.include_router(assistant.router, prefix="/api")
    app.include_router(tools_api.router, prefix="/api")
    app.include_router(automation_api.router, prefix="/api")

    # Serve the built web UI (same files power the browser and the desktop shell).
    dist = settings.frontend_dist
    if (dist / "index.html").exists():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(dist / "index.html")

    return app


_app: FastAPI | None = None


def __getattr__(name: str):
    """`uvicorn jarvis.main:app` builds the application on first use. Merely importing this module (tests, tools, scripts)
    must have no side effects: it used to configure logging against your real data folder and open its log file."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
