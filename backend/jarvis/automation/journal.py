"""The automation audit log and the move journal (SQLite, local). Records WHAT was done, never typed text or file contents."""

import uuid

from jarvis.core.timeutil import to_db, utcnow
from jarvis.db.database import Database


class Journal:
    def __init__(self, db: Database):
        self._db = db

    def log(self, tool: str, risk: str, status: str, summary: str, run_id: str | None = None) -> None:
        with self._db.tx() as c:
            c.execute("INSERT INTO automation_log (at, tool, risk, status, summary, run_id) VALUES (?,?,?,?,?,?)", (to_db(utcnow()), tool, risk, status, summary[:300], run_id))

    def recent(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self._db.all("SELECT at, tool, risk, status, summary, run_id FROM automation_log ORDER BY id DESC LIMIT ?", (max(1, min(limit, 500)),))]

    def new_batch(self) -> str:
        return uuid.uuid4().hex[:12]

    def record_move(self, batch: str, src: str, dst: str) -> None:
        with self._db.tx() as c:
            c.execute("INSERT INTO file_moves (batch, src, dst, at) VALUES (?,?,?,?)", (batch, src, dst, to_db(utcnow())))

    def last_batch(self) -> list[dict]:
        """The most recent batch that still has moves that were not undone, newest move first."""
        r = self._db.one("SELECT batch FROM file_moves WHERE undone_at IS NULL ORDER BY id DESC LIMIT 1")
        if r is None:
            return []
        return [dict(x) for x in self._db.all("SELECT id, src, dst FROM file_moves WHERE batch = ? AND undone_at IS NULL ORDER BY id DESC", (r["batch"],))]

    def mark_undone(self, move_id: int) -> None:
        with self._db.tx() as c:
            c.execute("UPDATE file_moves SET undone_at = ? WHERE id = ?", (to_db(utcnow()), move_id))
