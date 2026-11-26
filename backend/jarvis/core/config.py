"""Central configuration. Every value can be overridden with a JARVIS_* env var or .env file."""

from functools import lru_cache
from pathlib import Path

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
    log_level: str = "INFO"

    data_dir: Path = PROJECT_ROOT / "data"
    database_filename: str = "jarvis.db"

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: float = 3.0

    # Built web UI served by the backend (shared by browser and desktop shell).
    frontend_dist: Path = PROJECT_ROOT / "frontend" / "dist"
    # Extra origins allowed for the Vite dev server.
    cors_origins: list[str] = ["http://127.0.0.1:5173", "http://localhost:5173"]

    @property
    def database_path(self) -> Path:
        return self.data_dir / self.database_filename

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
