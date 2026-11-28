"""Tasks and reminders, persisted in the local SQLite file.

  task      a to-do item; may have a due date (and may optionally notify)
  reminder  something that must notify at an exact time (so it always has one)

"Overdue" is computed from the clock when read (an open item whose due time has passed), never stored, so it can
never go stale. A notification fires at most once (`notified_at`); changing the time or snoozing re-arms it.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from jarvis.core.errors import InvalidInputError, NotFoundError
from jarvis.core.timeutil import from_db, to_db, utcnow
from jarvis.db.database import Database

KINDS = ("task", "reminder")
_UNSET = object()


@dataclass
class Task:
    id: int
    kind: str
    title: str
    notes: str
    status: str
    due_at: str | None
    remind_at: str | None
    notified_at: str | None
    notify: bool
    created_at: str
    updated_at: str
    completed_at: str | None
    conversation_id: str | None

    def overdue(self, now: datetime) -> bool:
        return self.status == "open" and self.due_at is not None and from_db(self.due_at) < now

    def to_dict(self, now: datetime | None = None) -> dict:
        d = asdict(self)
        d["overdue"] = self.overdue(now or utcnow())
        return d


def _row(r: sqlite3.Row) -> Task:
    d = {k: r[k] for k in Task.__dataclass_fields__}
    d["notify"] = bool(d["notify"])
    return Task(**d)  # type: ignore[arg-type]


class TaskService:
    def __init__(self, db: Database, clock: Callable[[], datetime] = utcnow):
        self._db = db
        self._clock = clock

    def now(self) -> datetime:
        return self._clock()

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _title(title: str) -> str:
        t = " ".join(title.split())
        if not t:
            raise InvalidInputError("A title is required.")
        if len(t) > 200:
            raise InvalidInputError(f"That title is too long ({len(t)} characters; the limit is 200).")
        return t

    @staticmethod
    def _notes(notes: str) -> str:
        n = notes.strip()
        if len(n) > 2000:
            raise InvalidInputError("Notes are too long (2000 characters at most).")
        return n

    # --------------------------------------------------------------------- reading
    def get(self, task_id: int) -> Task:
        r = self._db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if r is None:
            raise NotFoundError(f"There is no task or reminder with id {task_id}.")
        return _row(r)

    def find(
        self, *, kind: str | None = None, status: str | None = None, q: str | None = None,
        overdue: bool | None = None, limit: int = 300,
    ) -> list[Task]:
        sql, params = "SELECT * FROM tasks WHERE 1=1", []
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if status:
            sql += " AND status = ?"
            params.append(status)
        if q and q.strip():
            sql += " AND lower(title || ' ' || notes) LIKE ? ESCAPE '\\'"
            params.append("%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if overdue is True:
            sql += " AND status = 'open' AND due_at IS NOT NULL AND due_at < ?"
            params.append(to_db(self.now()))
        # open items first, soonest due first (undated last); finished ones most recent first
        sql += " ORDER BY (status = 'done'), CASE WHEN status='open' THEN (due_at IS NULL) END, " \
               "CASE WHEN status='open' THEN due_at END, completed_at DESC, id DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        rows = [_row(r) for r in self._db.all(sql, tuple(params))]
        return [t for t in rows if overdue is not False or not t.overdue(self.now())]

    def counts(self) -> dict:
        now = to_db(self.now())
        r = self._db.one(
            "SELECT "
            " SUM(kind='task' AND status='open') AS tasks_open, SUM(kind='task' AND status='done') AS tasks_done,"
            " SUM(kind='reminder' AND status='open') AS reminders_open, SUM(kind='reminder' AND status='done') AS reminders_done,"
            " SUM(status='open' AND due_at IS NOT NULL AND due_at < ?) AS overdue FROM tasks",
            (now,),
        )
        return {k: int(r[k] or 0) for k in r.keys()}

    # --------------------------------------------------------------------- writing
    def add(
        self, kind: str, title: str, *, due: datetime | None = None, notes: str = "", notify: bool | None = None,
        conversation_id: str | None = None,
    ) -> Task:
        """`due` may be naive (local wall-clock) or aware."""
        if kind not in KINDS:
            raise InvalidInputError("kind must be 'task' or 'reminder'.")
        title, notes = self._title(title), self._notes(notes)
        if kind == "reminder":
            if due is None:
                raise InvalidInputError("A reminder needs a date and time.")
            notify = True
        else:
            notify = bool(notify)
            if notify and due is None:
                raise InvalidInputError("A task needs a due date and time before it can notify you.")
        due_s = to_db(due) if due is not None else None
        now = to_db(self.now())
        with self._db.tx() as c:
            cur = c.execute(
                "INSERT INTO tasks (kind, title, notes, due_at, remind_at, notify, created_at, updated_at, conversation_id) VALUES (?,?,?,?,?,?,?,?,?)",
                (kind, title, notes, due_s, due_s if notify else None, int(notify), now, now, conversation_id),
            )
            new_id = cur.lastrowid
        return self.get(int(new_id))

    def update(self, task_id: int, *, title: str | None = None, notes: str | None = None, due: object = _UNSET, notify: bool | None = None) -> Task:
        """`due=None` clears the due date (tasks only); leave it out to keep it."""
        cur = self.get(task_id)
        new_title = self._title(title) if title is not None else cur.title
        new_notes = self._notes(notes) if notes is not None else cur.notes
        due_s, notified = cur.due_at, cur.notified_at
        if due is not _UNSET:
            if due is None:
                if cur.kind == "reminder":
                    raise InvalidInputError("A reminder can't lose its time. Delete it instead.")
                due_s = None
            else:
                due_s = to_db(due)  # type: ignore[arg-type]
            notified = None  # a new time re-arms the notification
        new_notify = cur.notify if notify is None else (True if cur.kind == "reminder" else bool(notify))
        if new_notify and due_s is None:
            raise InvalidInputError("A task needs a due date and time before it can notify you.")
        remind = due_s if new_notify else None
        with self._db.tx() as c:
            c.execute(
                "UPDATE tasks SET title=?, notes=?, due_at=?, remind_at=?, notified_at=?, notify=?, updated_at=? WHERE id=?",
                (new_title, new_notes, due_s, remind, notified if new_notify else None, int(new_notify), to_db(self.now()), task_id),
            )
        return self.get(task_id)

    def complete(self, task_id: int) -> Task:
        t = self.get(task_id)
        if t.status == "done":
            return t
        now = to_db(self.now())
        with self._db.tx() as c:
            c.execute("UPDATE tasks SET status='done', completed_at=?, updated_at=? WHERE id=?", (now, now, task_id))
        return self.get(task_id)

    def reopen(self, task_id: int) -> Task:
        self.get(task_id)
        with self._db.tx() as c:
            c.execute("UPDATE tasks SET status='open', completed_at=NULL, updated_at=? WHERE id=?", (to_db(self.now()), task_id))
        return self.get(task_id)

    def snooze(self, task_id: int, until: datetime | None = None, minutes: float = 10) -> Task:
        """Move an open reminder (or notifying task) to a later time and re-arm its notification."""
        t = self.get(task_id)
        if t.status != "open":
            raise InvalidInputError("Only open items can be snoozed.")
        if not t.notify:
            raise InvalidInputError("Only reminders (or tasks set to notify) can be snoozed.")
        target = to_db(until) if until is not None else to_db(self.now() + timedelta(minutes=minutes))
        with self._db.tx() as c:
            c.execute("UPDATE tasks SET due_at=?, remind_at=?, notified_at=NULL, updated_at=? WHERE id=?", (target, target, to_db(self.now()), task_id))
        return self.get(task_id)

    def delete(self, task_id: int) -> Task:
        t = self.get(task_id)
        with self._db.tx() as c:
            c.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return t

    def delete_many(self, ids: list[int]) -> int:
        if not ids:
            return 0
        with self._db.tx() as c:
            cur = c.executemany("DELETE FROM tasks WHERE id = ?", [(i,) for i in ids])
            return cur.rowcount if cur.rowcount >= 0 else len(ids)

    def delete_completed(self, kind: str | None = None) -> int:
        with self._db.tx() as c:
            if kind:
                return c.execute("DELETE FROM tasks WHERE status='done' AND kind=?", (kind,)).rowcount
            return c.execute("DELETE FROM tasks WHERE status='done'").rowcount

    # -------------------------------------------------------------- notifications
    def due_for_notification(self) -> list[Task]:
        rows = self._db.all(
            "SELECT * FROM tasks WHERE status='open' AND notify=1 AND notified_at IS NULL AND remind_at IS NOT NULL AND remind_at <= ? ORDER BY remind_at, id",
            (to_db(self.now()),),
        )
        return [_row(r) for r in rows]

    def mark_notified(self, task_id: int) -> bool:
        """Atomically claim a notification: True for exactly one caller, so a reminder can never fire twice."""
        with self._db.tx() as c:
            return c.execute("UPDATE tasks SET notified_at=? WHERE id=? AND notified_at IS NULL", (to_db(self.now()), task_id)).rowcount == 1
