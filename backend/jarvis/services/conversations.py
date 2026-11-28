"""Saved conversations (local SQLite). The user can see, rename and delete them; deleting is permanent."""

import re
import sqlite3
from collections.abc import Callable
from datetime import datetime

from jarvis.core.errors import InvalidInputError, NotFoundError
from jarvis.core.timeutil import to_db, utcnow
from jarvis.db.database import Database

_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_CONTENT = 30_000


def check_id(value: str, what: str = "id") -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise InvalidInputError(f"Invalid {what} (use 8-64 letters, digits, - or _).")
    return value


def make_title(text: str) -> str:
    t = " ".join(text.split())
    return (t[:43] + "…") if len(t) > 44 else (t or "New conversation")


class ConversationStore:
    def __init__(self, db: Database, clock: Callable[[], datetime] = utcnow):
        self._db = db
        self._clock = clock

    def _now(self) -> str:
        return to_db(self._clock())

    def exists(self, conversation_id: str) -> bool:
        return self._db.one("SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)) is not None

    def save_message(self, conversation_id: str, message_id: str, role: str, content: str, status: str = "done", title_hint: str = "") -> None:
        """Create the conversation on first use, then insert or update the message (so a reply can be saved as it ends)."""
        check_id(conversation_id, "conversation id")
        check_id(message_id, "message id")
        if role not in ("user", "assistant") or status not in ("done", "stopped", "error"):
            raise InvalidInputError("Invalid message role or status.")
        now = self._now()
        with self._db.tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO conversations (id, title, created_at, updated_at) VALUES (?,?,?,?)",
                (conversation_id, make_title(title_hint or content), now, now),
            )
            c.execute(
                "INSERT INTO messages (id, conversation_id, role, content, status, created_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET content=excluded.content, status=excluded.status "
                "WHERE messages.conversation_id = excluded.conversation_id",
                (message_id, conversation_id, role, content[:MAX_CONTENT], status, now),
            )
            c.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))

    def summaries(self, limit: int = 200) -> list[dict]:
        rows = self._db.all(
            "SELECT c.id, c.title, c.created_at, c.updated_at, COUNT(m.id) AS message_count "
            "FROM conversations c LEFT JOIN messages m ON m.conversation_id = c.id "
            "GROUP BY c.id HAVING COUNT(m.id) > 0 ORDER BY c.updated_at DESC, c.rowid DESC LIMIT ?",
            (max(1, min(limit, 1000)),),
        )
        return [dict(r) for r in rows]

    def get(self, conversation_id: str) -> dict:
        r = self._db.one("SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?", (conversation_id,))
        if r is None:
            raise NotFoundError("That conversation isn't saved.")
        msgs = self._db.all("SELECT id, role, content, status, created_at FROM messages WHERE conversation_id = ? ORDER BY rowid", (conversation_id,))
        return {**dict(r), "messages": [dict(m) for m in msgs]}

    def recent_messages(self, conversation_id: str, limit: int = 20) -> list[dict]:
        rows = self._db.all(
            "SELECT role, content FROM messages WHERE conversation_id = ? AND status != 'error' ORDER BY rowid DESC LIMIT ?", (conversation_id, limit)
        )
        return [dict(r) for r in reversed(rows)]

    def rename(self, conversation_id: str, title: str) -> dict:
        t = " ".join(title.split())
        if not t or len(t) > 120:
            raise InvalidInputError("A title must be 1-120 characters.")
        with self._db.tx() as c:
            if c.execute("UPDATE conversations SET title = ? WHERE id = ?", (t, conversation_id)).rowcount == 0:
                raise NotFoundError("That conversation isn't saved.")
        return self.get(conversation_id)

    def delete(self, conversation_id: str) -> bool:
        with self._db.tx() as c:
            return c.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,)).rowcount > 0

    def delete_all(self) -> int:
        with self._db.tx() as c:
            n = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            c.execute("DELETE FROM conversations")
        return int(n)

    def count(self) -> int:
        try:
            return int(self._db.one("SELECT COUNT(*) AS n FROM conversations")["n"])
        except sqlite3.Error:
            return 0
