"""Long-term memory: facts about the user, kept in the local SQLite file.

Principles
  * Nothing is remembered unless the user asked ("remember that ...") or approved a suggestion - not every message.
  * One memory per *slot* (e.g. `location`): a newer answer REPLACES the old one (the old text is kept as
    `previous_text`) instead of leaving two contradictory memories. The database enforces this with a unique index.
  * Duplicates are detected and ignored.
  * Retrieval is full-text search (SQLite FTS5, with stemming) over the memory text - nothing leaves the machine.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime

from jarvis.brain.facts import Fact, fact_from_statement, fts_query, secret_reason, similar, words
from jarvis.core.config import Settings
from jarvis.core.errors import InvalidInputError, LimitReachedError, NotFoundError, SensitiveContentError
from jarvis.core.timeutil import to_db, utcnow
from jarvis.db.database import Database

CATEGORIES = ("personal", "preference", "work", "relationship", "health", "note")
SOURCES = ("explicit", "suggested", "auto", "manual")


class MemoryConflictError(InvalidInputError):
    code = "memory_conflict"
    status_code = 409


@dataclass
class Memory:
    id: int
    text: str
    category: str
    slot: str | None
    value: str | None
    source: str
    previous_text: str | None
    conversation_id: str | None
    created_at: str
    updated_at: str
    last_used_at: str | None
    use_count: int

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("value")
        return d


@dataclass
class MemoryResult:
    status: str  # created | updated | duplicate
    memory: Memory
    previous: str | None = None  # what an updated memory said before


def _row(r: sqlite3.Row) -> Memory:
    return Memory(**{k: r[k] for k in Memory.__dataclass_fields__})  # type: ignore[arg-type]


class MemoryService:
    def __init__(self, db: Database, settings: Settings, clock: Callable[[], datetime] = utcnow):
        self._db = db
        self._s = settings
        self._clock = clock

    def _now(self) -> str:
        return to_db(self._clock())

    # ------------------------------------------------------------------ validation
    def _check_text(self, text: str, allow_sensitive: bool) -> str:
        t = " ".join(text.split())
        if not t:
            raise InvalidInputError("A memory can't be empty.")
        if len(t) > self._s.memory_max_text_chars:
            raise InvalidInputError(f"That's too long to remember ({len(t)} characters; the limit is {self._s.memory_max_text_chars}).")
        reason = secret_reason(t)
        if reason and not allow_sensitive:
            raise SensitiveContentError(f"I won't store that because {reason}. Credentials and card numbers are safer in a password manager.")
        return t[:1].upper() + t[1:]  # consistent sentence case, whether it was said, typed or edited

    # ---------------------------------------------------------------------- queries
    def get(self, memory_id: int) -> Memory:
        r = self._db.one("SELECT * FROM memories WHERE id = ?", (memory_id,))
        if r is None:
            raise NotFoundError(f"There is no memory with id {memory_id}.")
        return _row(r)

    def count(self) -> int:
        return int(self._db.one("SELECT COUNT(*) AS n FROM memories")["n"])

    def find(self, *, category: str | None = None, q: str | None = None, limit: int = 200, offset: int = 0) -> list[Memory]:
        sql, params = "SELECT * FROM memories WHERE 1=1", []
        if category:
            sql += " AND category = ?"
            params.append(category)
        if q and q.strip():
            sql += " AND lower(text) LIKE ? ESCAPE '\\'"
            params.append("%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?"
        params += [max(1, min(limit, 1000)), max(0, offset)]
        return [_row(r) for r in self._db.all(sql, tuple(params))]

    def search(self, query: str, limit: int = 5) -> list[Memory]:
        """The memories most relevant to `query` (best first). Used to give the model context."""
        fq = fts_query(query)
        if not fq or limit <= 0:
            return []
        try:
            rows = self._db.all(
                "SELECT m.*, bm25(memories_fts) AS rank FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid "
                "WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?",
                (fq, 30),
            )
        except sqlite3.OperationalError:
            return []
        qwords = set(words(query))
        scored = []
        for r in rows:
            overlap = len(qwords & set(words(r["text"]))) or 1  # synonyms matched through FTS count as one
            scored.append((-overlap / max(1, len(qwords)), r["rank"], _row(r)))
        # keep memories that share a reasonable fraction of the question's content words
        scored = [s for s in scored if -s[0] >= 0.34]
        scored.sort(key=lambda s: (s[0], s[1]))
        return [m for _, _, m in scored[:limit]]

    def core(self) -> list[Memory]:
        """A tiny always-relevant profile (the user's name), so JARVIS can address them naturally."""
        r = self._db.one("SELECT * FROM memories WHERE slot = 'name'")
        return [_row(r)] if r else []

    def touch(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._db.tx() as c:
            c.executemany("UPDATE memories SET use_count = use_count + 1, last_used_at = ? WHERE id = ?", [(self._now(), i) for i in ids])

    # ---------------------------------------------------------------------- writes
    def _find_equivalent(self, fact: Fact) -> Memory | None:
        if fact.slot:
            r = self._db.one("SELECT * FROM memories WHERE slot = ?", (fact.slot,))
            return _row(r) if r else None
        for m in self.search(fact.text, 20):  # slot-less notes: look for a near-identical one
            if m.slot is None and similar(m.text, fact.text):
                return m
        return None

    def preview(self, fact: Fact) -> MemoryResult | None:
        """What adding `fact` would do, without doing it: None = new; else duplicate/updated with the existing memory."""
        existing = self._find_equivalent(fact)
        if existing is None:
            return None
        if similar(existing.text, fact.text):
            return MemoryResult("duplicate", existing)
        return MemoryResult("updated", existing, previous=existing.text)

    def add(
        self,
        fact: Fact | str,
        *,
        source: str = "manual",
        category: str | None = None,
        conversation_id: str | None = None,
        allow_sensitive: bool = False,
    ) -> MemoryResult:
        if isinstance(fact, str):
            fact = fact_from_statement(fact)
        text = self._check_text(fact.text, allow_sensitive)
        cat = category if category in CATEGORIES else (fact.category if fact.category in CATEGORIES else "note")
        existing = self._find_equivalent(fact)
        now = self._now()
        if existing is not None:
            if similar(existing.text, text):
                return MemoryResult("duplicate", existing)
            with self._db.tx() as c:  # a newer answer to the same question: replace, remembering what it was
                c.execute(
                    "UPDATE memories SET text=?, value=?, category=?, source=?, previous_text=?, conversation_id=?, updated_at=? WHERE id=?",
                    (text, fact.value, cat, source, existing.text, conversation_id, now, existing.id),
                )
            return MemoryResult("updated", self.get(existing.id), previous=existing.text)
        if self.count() >= self._s.memory_max_items:
            raise LimitReachedError(f"The memory is full ({self._s.memory_max_items} items). Delete some before adding more.")
        try:
            with self._db.tx() as c:
                cur = c.execute(
                    "INSERT INTO memories (text, category, slot, value, source, conversation_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (text, cat, fact.slot, fact.value, source, conversation_id, now, now),
                )
                new_id = cur.lastrowid
        except sqlite3.IntegrityError:  # lost a race for the slot: treat it as an update of the winner
            return self.add(fact, source=source, category=category, conversation_id=conversation_id, allow_sensitive=allow_sensitive)
        return MemoryResult("created", self.get(int(new_id)))

    def update(self, memory_id: int, *, text: str | None = None, category: str | None = None, allow_sensitive: bool = False) -> Memory:
        current = self.get(memory_id)
        if category is not None and category not in CATEGORIES:
            raise InvalidInputError(f"category must be one of: {', '.join(CATEGORIES)}.")
        new_text, slot, value = current.text, current.slot, current.value
        if text is not None and " ".join(text.split()) != current.text:
            new_text = self._check_text(text, allow_sensitive)
            fact = fact_from_statement(new_text)  # an edit may turn a note into a recognised fact (or back)
            slot, value = (fact.slot, fact.value) if fact.slot else (None, None)
        try:
            with self._db.tx() as c:
                c.execute(
                    "UPDATE memories SET text=?, slot=?, value=?, category=?, previous_text=?, source=?, updated_at=? WHERE id=?",
                    (
                        new_text, slot, value, category or current.category,
                        current.text if new_text != current.text else current.previous_text,
                        "manual" if new_text != current.text else current.source, self._now(), memory_id,
                    ),
                )
        except sqlite3.IntegrityError:
            other = self._db.one("SELECT text FROM memories WHERE slot = ? AND id != ?", (slot, memory_id))
            raise MemoryConflictError(f"Another memory already covers that: \"{other['text'] if other else slot}\". Edit or delete that one instead.") from None
        return self.get(memory_id)

    def delete(self, memory_id: int) -> Memory:
        m = self.get(memory_id)
        with self._db.tx() as c:
            c.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return m

    def delete_many(self, ids: list[int]) -> int:
        if not ids:
            return 0
        with self._db.tx() as c:
            cur = c.executemany("DELETE FROM memories WHERE id = ?", [(i,) for i in ids])
            return cur.rowcount if cur.rowcount >= 0 else len(ids)

    def delete_all(self) -> int:
        with self._db.tx() as c:
            n = c.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            c.execute("DELETE FROM memories")
        return int(n)

    def export(self) -> list[dict]:
        return [m.to_dict() for m in self.find(limit=1000)]
