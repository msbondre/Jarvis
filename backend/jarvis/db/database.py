"""SQLite foundation: connections, an atomic forward-only migration runner, and pre-migration backups.

All persistent data (conversations, memories, tasks/reminders) lives in ONE local SQLite file under data/.
Schema changes are append-only entries in MIGRATIONS - never edit a released migration.
"""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("jarvis.db")

# ----------------------------------------------------------------------------- migrations
_V1_CONVERSATIONS = """
CREATE TABLE conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT 'New conversation',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'done' CHECK (status IN ('done', 'stopped', 'error')),
    created_at      TEXT NOT NULL
);
CREATE INDEX idx_messages_conversation ON messages(conversation_id);
CREATE INDEX idx_conversations_updated ON conversations(updated_at DESC);
"""

_V2_MEMORIES = """
CREATE TABLE memories (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    text             TEXT NOT NULL,
    category         TEXT NOT NULL DEFAULT 'note',
    slot             TEXT,             -- normalised "what this is about" (e.g. name, location, favorite:colour)
    value            TEXT,             -- the value of that slot
    source           TEXT NOT NULL DEFAULT 'manual',   -- explicit | suggested | auto | manual
    previous_text    TEXT,             -- what this memory said before it was last changed
    conversation_id  TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    last_used_at     TEXT,
    use_count        INTEGER NOT NULL DEFAULT 0
);
-- At most ONE memory per slot: the database itself prevents two contradictory answers to "what is my name?".
CREATE UNIQUE INDEX uq_memories_slot ON memories(slot) WHERE slot IS NOT NULL;

CREATE VIRTUAL TABLE memories_fts USING fts5(
    text, content='memories', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER memories_au AFTER UPDATE OF text ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

_V3_TASKS = """
CREATE TABLE tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    kind             TEXT NOT NULL CHECK (kind IN ('task', 'reminder')),
    title            TEXT NOT NULL,
    notes            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
    due_at           TEXT,             -- UTC, "YYYY-MM-DDTHH:MM:SSZ"
    remind_at        TEXT,             -- when to notify (starts equal to due_at; a snooze moves it)
    notified_at      TEXT,             -- set once the notification has fired
    notify           INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    completed_at     TEXT,
    conversation_id  TEXT,
    CHECK (kind != 'reminder' OR due_at IS NOT NULL)   -- a reminder without a time makes no sense
);
CREATE INDEX idx_tasks_status_due ON tasks(status, due_at);
CREATE INDEX idx_tasks_pending_notify ON tasks(remind_at) WHERE status = 'open' AND notified_at IS NULL AND notify = 1;
"""

_V4_AUTOMATION = """
CREATE TABLE automation_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    tool     TEXT NOT NULL,
    risk     TEXT NOT NULL,
    status   TEXT NOT NULL,
    summary  TEXT NOT NULL,        -- what was done, never typed text or file contents
    run_id   TEXT
);
CREATE INDEX idx_automation_log_at ON automation_log(at);
CREATE TABLE file_moves (          -- every move JARVIS made, so "undo" can put it back
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    batch    TEXT NOT NULL,
    src      TEXT NOT NULL,
    dst      TEXT NOT NULL,
    at       TEXT NOT NULL,
    undone_at TEXT
);
CREATE INDEX idx_file_moves_batch ON file_moves(batch);
"""

# (version, sql). Append only - never edit a released migration.
MIGRATIONS: list[tuple[int, str]] = [
    (1, _V1_CONVERSATIONS),
    (2, _V2_MEMORIES),
    (3, _V3_TASKS),
    (4, _V4_AUTOMATION),
]


# ----------------------------------------------------------------------------- connections
def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Database:
    """Opens a short-lived connection per operation (a few tenths of a millisecond): simple, thread-safe, and
    nothing is ever left open between calls - so a crash or restart can't lose or lock anything."""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A transaction: committed if the block succeeds, rolled back if it raises."""
        conn = connect(self.path)
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        conn = connect(self.path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        rows = self.all(sql, params)
        return rows[0] if rows else None


# ----------------------------------------------------------------------------- migrations
def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
    return int(row["v"])


def backup_database(path: Path, keep: int, version: int) -> Path | None:
    """Copy the database (SQLite's online backup API: consistent even in WAL mode) before changing its schema."""
    if keep <= 0 or not path.exists():
        return None
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{path.stem}-v{version}-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = connect(path)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    for old in sorted(folder.glob(f"{path.stem}-v*.db"), key=lambda p: p.stat().st_mtime, reverse=True)[keep:]:
        old.unlink(missing_ok=True)
    logger.info("Database backed up to %s before migrating", dest.name)
    return dest


def init_db(path: Path, backups_to_keep: int = 3) -> int:
    """Create the DB if needed and apply pending migrations, each one atomically. Returns the schema version.

    Each migration runs as ONE transaction together with its bookkeeping row, so a failure half-way leaves the
    database exactly as it was (and the app refuses to start rather than run on a half-migrated schema)."""
    conn = connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.commit()
        current = schema_version(conn)
        pending = [(v, sql) for v, sql in sorted(MIGRATIONS) if v > current]
        if pending and current > 0:
            backup_database(path, backups_to_keep, current)  # only when there is real data worth protecting
        for version, sql in pending:
            try:
                conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\nINSERT INTO schema_migrations (version) VALUES ({int(version)});\nCOMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # no transaction was open
                logger.error("Migration %s FAILED and was rolled back", version)
                raise
            logger.info("Applied migration %s", version)
        return schema_version(conn)
    finally:
        conn.close()


def check_db(path: Path) -> dict:
    """Health probe: open the DB and run a trivial query."""
    try:
        conn = connect(path)
        try:
            conn.execute("SELECT 1").fetchone()
            version = schema_version(conn)
        finally:
            conn.close()
        return {"ok": True, "path": str(path), "schema_version": int(version)}
    except sqlite3.Error as exc:
        return {"ok": False, "path": str(path), "error": str(exc)}
