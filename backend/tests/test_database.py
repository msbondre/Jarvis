"""Migrations: atomic, idempotent, backed up before changes, and the schema's own safety rules."""

import sqlite3
import time
from pathlib import Path

import pytest

from jarvis.db import database
from jarvis.db.database import Database, backup_database, connect, init_db, schema_version

LATEST = max(v for v, _ in database.MIGRATIONS)


def tables(path: Path) -> set[str]:
    c = connect(path)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type IN ('table')")}
    finally:
        c.close()


def test_fresh_database_gets_every_table(tmp_path):
    db = tmp_path / "j.db"
    assert init_db(db) == LATEST == 4
    assert {"conversations", "messages", "memories", "memories_fts", "tasks", "automation_log", "file_moves", "schema_migrations"} <= tables(db)
    assert not (tmp_path / "backups").exists()  # nothing worth backing up on a brand-new file


def test_running_migrations_twice_changes_nothing(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    assert init_db(db) == LATEST
    c = connect(db)
    assert [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version")] == [1, 2, 3, 4]
    c.close()


def test_the_real_phase1_database_upgrades(tmp_path):
    """Today's data/jarvis.db is an empty version-0 file (only the bookkeeping table)."""
    db = tmp_path / "j.db"
    c = connect(db)
    c.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    c.commit()
    c.close()
    assert init_db(db) == LATEST
    assert not (tmp_path / "backups").exists()


def test_upgrade_keeps_existing_data_and_makes_a_backup_first(tmp_path, monkeypatch):
    db = tmp_path / "j.db"
    monkeypatch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])  # an install that only knows version 1
    assert init_db(db) == 1
    d = Database(db)
    with d.tx() as c:
        c.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('c1', 'Hello', 't', 't')")
    monkeypatch.undo()
    assert init_db(db) == LATEST  # ...upgrading to the current schema
    assert d.one("SELECT title FROM conversations WHERE id='c1'")["title"] == "Hello"  # data survived
    backups = list((tmp_path / "backups").glob("j-v1-*.db"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])  # the backup is a real, complete copy of the pre-migration database
    assert old.execute("SELECT title FROM conversations").fetchone()[0] == "Hello"
    assert old.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
    old.close()


def test_backup_retention_keeps_only_the_newest(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    folder = tmp_path / "backups"
    folder.mkdir()
    for i in range(5):  # five old backups
        f = folder / f"j-v1-2020010{i}-000000.db"
        f.write_bytes(b"x")
        old = time.time() - 1000 + i
        import os
        os.utime(f, (old, old))
    backup_database(db, keep=2, version=3)
    left = sorted(p.name for p in folder.glob("*.db"))
    assert len(left) == 2 and any("-v3-" in n for n in left)  # the fresh one plus the newest old one


def test_backup_disabled_when_keep_is_zero(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    assert backup_database(db, keep=0, version=1) is None


def test_a_failing_migration_rolls_back_completely(tmp_path, monkeypatch):
    db = tmp_path / "j.db"
    init_db(db)
    bad = (99, "CREATE TABLE half_done (x INTEGER);\nINSERT INTO table_that_does_not_exist VALUES (1);")
    monkeypatch.setattr(database, "MIGRATIONS", [*database.MIGRATIONS, bad])
    with pytest.raises(sqlite3.OperationalError):
        init_db(db)
    assert "half_done" not in tables(db)  # the CREATE TABLE before the failure was undone
    c = connect(db)
    assert schema_version(c) == 4  # and the version was not advanced
    c.close()


def test_data_survives_a_restart(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    with Database(db).tx() as c:
        c.execute("INSERT INTO memories (text, created_at, updated_at) VALUES ('Your name is Tony', 't', 't')")
    # a "restart": nothing is held in memory, a brand-new object opens the same file
    assert Database(db).one("SELECT text FROM memories")["text"] == "Your name is Tony"
    init_db(db)  # and starting up again doesn't disturb it
    assert Database(db).one("SELECT COUNT(*) AS n FROM memories")["n"] == 1


def test_tx_rolls_back_on_error(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    d = Database(db)
    with pytest.raises(RuntimeError):
        with d.tx() as c:
            c.execute("INSERT INTO memories (text, created_at, updated_at) VALUES ('x', 't', 't')")
            raise RuntimeError("boom")
    assert d.one("SELECT COUNT(*) AS n FROM memories")["n"] == 0


# ---------------------------------------------------------------- schema safety rules
def test_two_memories_cannot_share_a_slot(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    d = Database(db)
    with d.tx() as c:
        c.execute("INSERT INTO memories (text, slot, created_at, updated_at) VALUES ('Your name is Tony', 'name', 't', 't')")
    with pytest.raises(sqlite3.IntegrityError):
        with d.tx() as c:
            c.execute("INSERT INTO memories (text, slot, created_at, updated_at) VALUES ('Your name is Tom', 'name', 't', 't')")
    with d.tx() as c:  # but any number of slot-less notes is fine
        c.execute("INSERT INTO memories (text, created_at, updated_at) VALUES ('a', 't', 't')")
        c.execute("INSERT INTO memories (text, created_at, updated_at) VALUES ('b', 't', 't')")


def test_a_reminder_must_have_a_time(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    with pytest.raises(sqlite3.IntegrityError):
        with Database(db).tx() as c:
            c.execute("INSERT INTO tasks (kind, title, created_at, updated_at) VALUES ('reminder', 'x', 't', 't')")
    with Database(db).tx() as c:  # a task may be undated
        c.execute("INSERT INTO tasks (kind, title, created_at, updated_at) VALUES ('task', 'x', 't', 't')")


def test_deleting_a_conversation_deletes_its_messages(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    d = Database(db)
    with d.tx() as c:
        c.execute("INSERT INTO conversations (id, created_at, updated_at) VALUES ('c', 't', 't')")
        c.execute("INSERT INTO messages (id, conversation_id, role, content, created_at) VALUES ('m1', 'c', 'user', 'hi', 't')")
        c.execute("DELETE FROM conversations WHERE id = 'c'")
    assert d.one("SELECT COUNT(*) AS n FROM messages")["n"] == 0


def test_full_text_index_follows_inserts_updates_and_deletes(tmp_path):
    db = tmp_path / "j.db"
    init_db(db)
    d = Database(db)

    def hits(q):
        return [r["text"] for r in d.all("SELECT m.text FROM memories_fts f JOIN memories m ON m.id = f.rowid WHERE memories_fts MATCH ?", (q,))]

    with d.tx() as c:
        c.execute("INSERT INTO memories (text, created_at, updated_at) VALUES ('My dog is called Rex', 't', 't')")
    assert hits("dog") == ["My dog is called Rex"]
    assert hits("dogs") == ["My dog is called Rex"]  # stemming
    with d.tx() as c:
        c.execute("UPDATE memories SET text = 'My cat is called Luna'")
    assert hits("dog") == [] and hits("cat") == ["My cat is called Luna"]
    with d.tx() as c:
        c.execute("DELETE FROM memories")
    assert hits("cat") == []
