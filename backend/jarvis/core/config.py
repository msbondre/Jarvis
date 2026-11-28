"""Central configuration. Every value can be overridden with a JARVIS_* env var or .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/jarvis/core/config.py -> project root is three levels above "backend"
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JARVIS_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "JARVIS"
    # Bind to loopback only: JARVIS never listens on the network by default (privacy).
    host: str = "127.0.0.1"
    port: int = 8000
    # JARVIS has no login, so it refuses to listen on anything but this computer unless you explicitly allow it. Allowing
    # it also switches computer control off, because anyone who can reach the API could otherwise drive your PC.
    allow_remote_access: bool = False
    allowed_hosts: list[str] = []  # extra Host names the API answers to (besides 127.0.0.1 / localhost / ::1)
    log_level: str = "INFO"

    data_dir: Path = PROJECT_ROOT / "data"
    database_filename: str = "jarvis.db"

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:1.5b"
    # Short timeout: connecting to Ollama and cheap probes (status / model list).
    ollama_timeout_seconds: float = 3.0
    # Long timeout: max wait for Ollama to produce output (model load + generation chunks).
    ollama_chat_timeout_seconds: float = 120.0
    ollama_keep_alive: str = "5m"  # how long Ollama keeps the model in RAM after a request
    ollama_num_ctx: int = 4096  # context window passed to the model

    # Chat behaviour
    system_prompt: str = (
        "You are JARVIS, a helpful personal AI assistant running entirely on the user's own "
        "computer. Be concise, accurate and friendly. If you do not know something, say so "
        "instead of guessing. Do not claim abilities you do not have."
    )
    chat_temperature: float = 0.7
    chat_max_tokens: int = 1024  # upper bound on generated tokens per reply
    chat_max_messages: int = 40  # max messages (history + new) accepted per request
    chat_max_message_chars: int = 8000  # max length of a single message

    # Speech-to-text (faster-whisper, runs fully on this machine)
    stt_model: str = "base.en"  # tiny.en (fastest) | base.en | small.en (most accurate, ~3x slower)
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"  # int8 is the fastest/lightest option on CPU
    stt_cpu_threads: int = 4  # 0 = library default
    stt_language: str = "en"  # "" = auto-detect (needs a multilingual model, e.g. base/small)
    stt_beam_size: int = 5
    stt_vad_filter: bool = True  # skip silence; also prevents hallucinated text on quiet audio
    stt_model_dir: Path = PROJECT_ROOT / "data" / "models" / "whisper"
    # True = never touch the network (model must already be downloaded)
    stt_local_files_only: bool = False
    stt_preload: bool = False  # load the model at startup instead of on first use
    stt_max_audio_bytes: int = 25_000_000
    stt_max_audio_seconds: float = 120.0
    stt_min_audio_seconds: float = 0.3

    # Text-to-speech (Piper, runs fully on this machine)
    tts_enabled: bool = True  # False = JARVIS answers in text only
    tts_voice: str = "en_GB-alan-medium"  # any Piper voice id, e.g. en_US-lessac-medium
    tts_speed: float = 1.0  # default speaking speed (0.5 slow ... 2.0 fast)
    tts_model_dir: Path = PROJECT_ROOT / "data" / "models" / "piper"
    # True = never touch the network (voice must already be downloaded)
    tts_local_files_only: bool = False
    tts_preload: bool = False  # load the default voice at startup instead of on first use
    tts_max_chars: int = 5000  # max text length per request
    tts_sentence_pause_seconds: float = 0.12  # short pause appended after each sentence

    # Wake word ("Hey Jarvis") - detected locally by openWakeWord's ONNX models. Listening itself is OFF until
    # the user switches it on in the UI; this flag only says whether the feature is available at all.
    wake_enabled: bool = True
    wake_model: str = "hey_jarvis"  # hey_jarvis | alexa | hey_mycroft | hey_rhasspy
    wake_model_path: Path | None = None  # a custom openWakeWord .onnx file; overrides wake_model
    wake_phrase: str = ""  # display name for a custom model (e.g. "Computer")
    wake_threshold: float = Field(default=0.5, ge=0.05, le=0.99)  # score needed to count as the wake word
    wake_strict_threshold: float = Field(default=0.85, ge=0.05, le=0.99)  # used while JARVIS is speaking (barge-in)
    wake_patience: int = Field(default=1, ge=1, le=10)  # consecutive 80 ms frames above the threshold
    wake_cooldown_seconds: float = Field(default=2.0, ge=0.0, le=30.0)  # ignore re-triggers after a detection
    wake_model_dir: Path = PROJECT_ROOT / "data" / "models" / "wakeword"
    wake_local_files_only: bool = False  # True = never download the models
    wake_ack: str = "chime"  # chime | voice | none: how JARVIS acknowledges the wake word
    wake_barge_in: bool = False  # allow the wake word to interrupt JARVIS while it is speaking
    # Hands-free command capture (used by the UI; the server only publishes the values)
    wake_listen_timeout_seconds: float = Field(default=6.0, ge=2.0, le=30.0)  # wait this long for the command to start
    wake_silence_seconds: float = Field(default=1.2, ge=0.4, le=5.0)  # this much silence ends the command
    wake_max_command_seconds: float = Field(default=20.0, ge=3.0, le=120.0)

    # Memory & personal assistant (everything is stored in the local SQLite file under data/)
    memory_enabled: bool = True  # False = JARVIS behaves exactly as before Phase 7 (no memory, no tasks, no history)
    history_enabled: bool = True  # save conversations so they survive a restart (the user can delete them any time)
    # How JARVIS treats personal facts it notices in conversation: ask = suggest and wait for a click (default),
    # auto = save automatically (never sensitive ones), off = never look for facts. "Remember that ..." always saves.
    memory_learning: str = "ask"
    memory_context_limit: int = Field(default=5, ge=0, le=20)  # at most this many memories are given to the model
    memory_context_chars: int = Field(default=900, ge=0, le=5000)  # ...and at most this many characters of them
    memory_max_items: int = Field(default=2000, ge=1)
    memory_max_text_chars: int = Field(default=500, ge=20, le=5000)
    reminders_enabled: bool = True  # the background scheduler that fires due reminders
    reminder_poll_seconds: float = Field(default=10.0, ge=0.2, le=300.0)
    reminder_late_seconds: float = Field(default=120.0, ge=0.0)  # a reminder this overdue when it fires is flagged "late"
    reminder_toast: bool = True  # also show a Windows notification (works with no JARVIS window open)
    backup_keep: int = Field(default=3, ge=0, le=50)  # database copies kept before migrations (data/backups)

    # --- Phase 8: tools, internet search, integrations ---
    tools_enabled: bool = True  # natural-language tool use (time, system info, file search, tasks, memory, web, Google)
    tools_disabled: list[str] = []  # tool names to switch off individually, e.g. ["files.search"]
    tool_timeout_seconds: float = Field(default=15.0, gt=0.0)
    files_roots: list[Path] = []  # folders local file search may look in; empty = your Documents, Desktop and Downloads
    files_search_seconds: float = Field(default=5.0, gt=0.0)
    files_max_results: int = Field(default=12, ge=1, le=100)
    # Internet: "off" = never; "ask" = only after you say yes (or when you explicitly say "search the web for ...");
    # "on" = also search by itself when a question needs current information.
    web_search: str = Field(default="ask", pattern="^(off|ask|on)$")
    web_providers: list[str] = ["duckduckgo", "wikipedia"]  # tried in this order; "searxng" needs JARVIS_SEARXNG_URL
    web_timeout_seconds: float = Field(default=8.0, gt=0.0)
    web_max_results: int = Field(default=5, ge=1, le=10)
    web_contact: str = ""  # YOUR email/URL; Wikipedia requires a contact in the User-Agent, so it is skipped without one
    searxng_url: str = ""  # your own SearXNG instance, e.g. http://127.0.0.1:8888
    # Google (Calendar + Gmail read-only). Optional: create an OAuth "Desktop app" client in Google Cloud Console.
    google_client_id: str = ""
    google_client_secret: str = ""  # read from env/.env only; never sent to the UI or logged
    public_base_url: str = "http://127.0.0.1:8000"  # where Google redirects back after you approve access

    # --- Phase 9: computer control. Everything is local; sensitive and destructive actions always ask first. ---
    automation_enabled: bool = True  # apps, files, opening things, volume/lock (master switch for all of Phase 9)
    automation_browser: bool = True  # a browser JARVIS starts itself, with its own empty profile (never yours)
    automation_desktop: bool = False  # JARVIS moving the mouse / pressing keys. OFF until you switch it on
    automation_allow_local_urls: bool = False  # the automated browser may open localhost / private addresses
    automation_step_timeout_seconds: float = Field(default=30.0, gt=0.0)
    apps_extra: dict[str, str] = {}  # applications you add yourself: {"my tool": "C:\\path\\tool.exe"}
    browser_path: str = ""  # override the Edge / Chrome that is found automatically
    browser_headless: bool = False  # hide the automated browser window
    browser_idle_minutes: float = Field(default=10.0, gt=0.0)  # the automated browser (~800 MB open) closes itself after this long unused

    # Built web UI served by the backend (shared by browser and desktop shell).
    frontend_dist: Path = PROJECT_ROOT / "frontend" / "dist"
    # Extra origins allowed for the Vite dev server.
    cors_origins: list[str] = ["http://127.0.0.1:5173", "http://localhost:5173"]

    @property
    def is_loopback(self) -> bool:
        return self.host.strip().lower() in ("127.0.0.1", "localhost", "::1")

    def check_bind(self) -> None:
        """Refuse to start listening on the network by accident (the API has no authentication)."""
        if not self.is_loopback and not self.allow_remote_access:
            raise SystemExit(
                f"Refusing to listen on {self.host}: JARVIS has no login, so anyone on your network could use it.\n"
                "Use JARVIS_HOST=127.0.0.1 (the default), or set JARVIS_ALLOW_REMOTE_ACCESS=true if you really mean it "
                "(computer control is then disabled)."
            )

    @property
    def database_path(self) -> Path:
        return self.data_dir / self.database_filename

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
