"""SQLite foundation: connection helper and a tiny forward-only migration runner.

Phase 1 only creates the migration bookkeeping table. Feature tables (conversations,
memory, reminders...) are added by later phases as new entries in MIGRATIONS.
"""

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger("jarvis.db")

# (version, sql). Append only - never edit a released migration.
MIGRATIONS: list[tuple[int, str]] = []


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path: Path) -> int:
    """Create the DB if needed and apply pending migrations. Returns schema version."""
    conn = connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
        for version, sql in sorted(MIGRATIONS):
            if version in applied:
                continue
            with conn:
                conn.executescript(sql)
                conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
            logger.info("Applied migration %s", version)
        row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
        return int(row["v"])
    finally:
        conn.close()


def check_db(path: Path) -> dict:
    """Health probe: open the DB and run a trivial query."""
    try:
        conn = connect(path)
        try:
            conn.execute("SELECT 1").fetchone()
            version = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
            ).fetchone()["v"]
        finally:
            conn.close()
        return {"ok": True, "path": str(path), "schema_version": int(version)}
    except sqlite3.Error as exc:
        return {"ok": False, "path": str(path), "error": str(exc)}
