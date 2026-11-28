"""Backup / restore, the health check and the one-time model download: the tools that make JARVIS safe to live with."""

import json
import socket
import sqlite3
import threading
import zipfile
from pathlib import Path

import pytest

from jarvis import doctor, maintenance, prefetch
from jarvis.core.config import Settings, get_settings
from jarvis.db.database import Database, init_db
from jarvis.maintenance import MaintenanceError
from jarvis.services.memory import MemoryService
from jarvis.services.tasks import TaskService


def settings(tmp_path, **kw) -> Settings:
    with socket.socket() as sk:  # a port nothing listens on, so "is JARVIS running?" is false
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    return Settings(data_dir=tmp_path / "data", frontend_dist=tmp_path / "dist", port=port, files_roots=[], **kw)


def populated(tmp_path, **kw):
    s = settings(tmp_path, **kw)
    init_db(s.database_path)
    db = Database(s.database_path)
    MemoryService(db, s).add("My sister's name is Priya")
    TaskService(db).add("task", "Buy milk")
    return s, db


def counts(db):
    return db.one("SELECT (SELECT COUNT(*) FROM memories) AS m, (SELECT COUNT(*) FROM tasks) AS t")


# ====================================================================================== backup and restore
def test_a_backup_restores_exactly_what_was_saved_and_keeps_a_safety_copy(tmp_path):
    s, db = populated(tmp_path)
    archive = maintenance.backup(s)
    assert archive.parent == maintenance.backups_dir(s) and archive.name.startswith("jarvis-backup-")
    with zipfile.ZipFile(archive) as z:
        manifest = json.loads(z.read("manifest.json"))
    assert manifest["app"] == "JARVIS" and manifest["schema_version"] == maintenance.LATEST and manifest["secrets"] == []

    db.all("SELECT 1")
    with db.tx() as c:  # life goes on: the data is changed and damaged after the backup
        c.execute("DELETE FROM memories")
        c.execute("INSERT INTO tasks (kind, title, created_at, updated_at) VALUES ('task','later','x','x')")
    assert dict(counts(db)) == {"m": 0, "t": 2}
    db.close()

    result = maintenance.restore(s, archive)
    assert result["previous_data_saved_to"]
    after = Database(s.database_path)
    assert dict(counts(after)) == {"m": 1, "t": 1}  # exactly the backed-up state
    assert MemoryService(after, s).find()[0].text == "Your sister's name is Priya"
    after.close()

    # the restore itself can be undone: the state it replaced was kept
    maintenance.restore(s, Path(result["previous_data_saved_to"]))
    again = Database(s.database_path)
    assert dict(counts(again)) == {"m": 0, "t": 2}
    again.close()


def test_a_backup_taken_while_jarvis_is_writing_is_consistent(tmp_path):
    s, db = populated(tmp_path)
    stop = threading.Event()

    def writer():
        d = Database(s.database_path)
        i = 0
        while not stop.is_set():
            with d.tx() as c:
                c.execute("INSERT INTO tasks (kind, title, created_at, updated_at) VALUES ('task',?,'x','x')", (f"t{i}",))
            i += 1
        d.close()

    t = threading.Thread(target=writer)
    t.start()
    try:
        archives = [maintenance.backup(s, dest=tmp_path / f"b{i}") for i in range(3)]
    finally:
        stop.set()
        t.join()
    for a in archives:
        with zipfile.ZipFile(a) as z:
            f = tmp_path / "check.db"
            f.write_bytes(z.read("jarvis.db"))
        ok, version = maintenance._integrity_and_version(f)
        assert ok and version == maintenance.LATEST  # a consistent snapshot every time, never a torn file
    db.close()


def test_secrets_are_only_included_when_asked(tmp_path):
    s, db = populated(tmp_path)
    (s.data_dir / "secrets").mkdir()
    (s.data_dir / "secrets" / "google_refresh.bin").write_bytes(b"encrypted-blob")
    with zipfile.ZipFile(maintenance.backup(s)) as z:
        assert "secrets/google_refresh.bin" not in z.namelist()
    with_secrets = maintenance.backup(s, include_secrets=True, dest=tmp_path / "s")
    with zipfile.ZipFile(with_secrets) as z:
        assert "secrets/google_refresh.bin" in z.namelist()
    (s.data_dir / "secrets" / "google_refresh.bin").unlink()
    db.close()
    maintenance.restore(s, with_secrets)
    assert (s.data_dir / "secrets" / "google_refresh.bin").read_bytes() == b"encrypted-blob"


def test_nothing_to_back_up_and_damaged_data_are_reported_clearly(tmp_path):
    s = settings(tmp_path)
    with pytest.raises(MaintenanceError, match="no database"):
        maintenance.backup(s)
    s.data_dir.mkdir(parents=True)
    s.database_path.write_bytes(b"garbage" * 100)
    with pytest.raises(MaintenanceError, match="(integrity|damaged|can't)"):
        maintenance.backup(s)  # never makes a "backup" of damaged data
    assert not list(maintenance.backups_dir(s).glob("*.zip")) if maintenance.backups_dir(s).exists() else True


@pytest.mark.parametrize("make", ["missing", "not_a_zip", "no_manifest", "wrong_app", "no_db"])
def test_invalid_archives_are_refused_and_nothing_changes(tmp_path, make):
    s, db = populated(tmp_path)
    bad = tmp_path / "bad.zip"
    if make == "not_a_zip":
        bad.write_bytes(b"this is not a zip")
    elif make != "missing":
        with zipfile.ZipFile(bad, "w") as z:
            if make != "no_db":
                z.writestr("jarvis.db", b"x")
            if make == "wrong_app":
                z.writestr("manifest.json", json.dumps({"app": "SomethingElse"}))
            elif make == "no_db":
                z.writestr("manifest.json", json.dumps({"app": "JARVIS"}))
    db.close()
    before = s.database_path.read_bytes()
    with pytest.raises(MaintenanceError):
        maintenance.restore(s, bad)
    assert s.database_path.read_bytes() == before


def test_a_backup_with_a_damaged_database_is_refused(tmp_path):
    s, db = populated(tmp_path)
    db.close()
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("jarvis.db", b"SQLite format 3\x00" + b"\x00" * 100 + b"corrupt" * 50)
        z.writestr("manifest.json", json.dumps({"app": "JARVIS"}))
    before = s.database_path.read_bytes()
    with pytest.raises(MaintenanceError, match="damaged"):
        maintenance.restore(s, bad)
    assert s.database_path.read_bytes() == before


def test_a_backup_from_a_newer_jarvis_is_refused(tmp_path):
    s, db = populated(tmp_path)
    archive = maintenance.backup(s)
    db.close()
    src = tmp_path / "future.db"
    with zipfile.ZipFile(archive) as z:
        src.write_bytes(z.read("jarvis.db"))
    c = sqlite3.connect(src)
    c.execute(f"INSERT INTO schema_migrations (version) VALUES ({maintenance.LATEST + 5})")
    c.commit()
    c.close()
    future = tmp_path / "future.zip"
    with zipfile.ZipFile(future, "w") as z:
        z.write(src, "jarvis.db")
        z.writestr("manifest.json", json.dumps({"app": "JARVIS"}))
    with pytest.raises(MaintenanceError, match="newer JARVIS"):
        maintenance.restore(s, future)


def test_restore_refuses_while_jarvis_is_running(tmp_path):
    s, db = populated(tmp_path)
    archive = maintenance.backup(s)
    db.close()
    srv = socket.socket()
    srv.bind(("127.0.0.1", s.port))
    srv.listen(1)
    try:
        before = s.database_path.read_bytes()
        with pytest.raises(MaintenanceError, match="JARVIS is running"):
            maintenance.restore(s, archive)
        assert s.database_path.read_bytes() == before
    finally:
        srv.close()


def test_restore_discards_stale_journal_files_and_a_damaged_current_database_is_kept_aside(tmp_path):
    s, db = populated(tmp_path)
    archive = maintenance.backup(s)
    db.close()
    (s.data_dir / "jarvis.db-wal").write_bytes(b"stale")
    (s.data_dir / "jarvis.db-shm").write_bytes(b"stale")
    s.database_path.write_bytes(b"the current database is damaged" * 20)
    result = maintenance.restore(s, archive)
    assert not (s.data_dir / "jarvis.db-wal").read_bytes().startswith(b"stale") if (s.data_dir / "jarvis.db-wal").exists() else True
    kept = Path(result["previous_data_saved_to"])
    assert kept.name.startswith("damaged-") and kept.read_bytes().startswith(b"the current database")  # evidence preserved, not destroyed
    ok, _ = maintenance._integrity_and_version(s.database_path)
    assert ok


def test_a_crafted_archive_cannot_write_outside_the_data_folder(tmp_path):
    s, db = populated(tmp_path)
    archive = maintenance.backup(s)
    db.close()
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(evil, "w") as z:
        z.writestr("jarvis.db", src.read("jarvis.db"))
        z.writestr("manifest.json", src.read("manifest.json"))
        z.writestr("secrets/../../../escaped.bin", b"gotcha")
        z.writestr("secrets/ok.bin", b"fine")
    maintenance.restore(s, evil)
    assert not (tmp_path / "escaped.bin").exists() and not (s.data_dir.parent / "escaped.bin").exists() and not (s.data_dir / "escaped.bin").exists()
    assert (s.data_dir / "secrets" / "escaped.bin").read_bytes() == b"gotcha"  # only ever the file NAME, only ever inside secrets/


def test_listing_backups(tmp_path):
    s, db = populated(tmp_path)
    assert maintenance.list_backups(s) == []
    a = maintenance.backup(s)
    (maintenance.backups_dir(s) / "jarvis-backup-broken.zip").write_bytes(b"nope")
    items = maintenance.list_backups(s)
    assert len(items) == 2 and {i["valid"] for i in items} == {True, False} and any(i["file"] == str(a) for i in items)
    db.close()


def test_the_command_line(tmp_path, monkeypatch, capsys):
    s, db = populated(tmp_path)
    db.close()
    monkeypatch.setenv("JARVIS_DATA_DIR", str(s.data_dir))
    monkeypatch.setenv("JARVIS_PORT", str(s.port))
    get_settings.cache_clear()
    try:
        assert maintenance.main(["backup"]) == 0 and "Backup written" in capsys.readouterr().out
        assert maintenance.main(["list"]) == 0 and "schema v4" in capsys.readouterr().out
        archive = maintenance.list_backups(get_settings())[0]["file"]
        assert maintenance.main(["restore", archive, "--yes"]) == 0 and "Restored" in capsys.readouterr().out
        assert maintenance.main(["restore", str(tmp_path / "nope.zip"), "--yes"]) == 2 and "can't find" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()


# ====================================================================================== the health check
def by_name(checks, prefix):
    return next(c for c in checks if c.name.startswith(prefix))


def test_a_fresh_install_is_ready_apart_from_optional_downloads(tmp_path):
    checks = doctor.run_checks(settings(tmp_path, stt_model_dir=tmp_path / "stt", tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake"), http_timeout=0.3)
    assert by_name(checks, "Python").status == doctor.OK and by_name(checks, "Python packages").status == doctor.OK
    assert by_name(checks, "Database").status == doctor.OK and "not created yet" in by_name(checks, "Database").detail
    assert by_name(checks, "Network exposure").status == doctor.OK
    assert by_name(checks, "Ollama").status in (doctor.OK, doctor.WARN)
    assert not [c for c in checks if c.status == doctor.FAIL]


def test_missing_models_warn_and_explain_how_to_download_them(tmp_path):
    checks = doctor.run_checks(settings(tmp_path, stt_model_dir=tmp_path / "stt", tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake"), http_timeout=0.3)
    for prefix in ("Speech recognition", "Voice", "Wake-word"):
        c = by_name(checks, prefix)
        assert c.status == doctor.WARN and "downloads" in c.detail and "setup.ps1 -Models" in c.fix
    assert by_name(checks, "Offline readiness").status == doctor.WARN


def test_a_damaged_or_too_new_database_fails_the_check(tmp_path):
    s = settings(tmp_path)
    s.data_dir.mkdir(parents=True)
    s.database_path.write_bytes(b"not a database" * 50)
    c = by_name(doctor.run_checks(s, http_timeout=0.3), "Database")
    assert c.status == doctor.FAIL and "maintenance" in c.fix
    s.database_path.unlink()
    init_db(s.database_path)
    conn = sqlite3.connect(s.database_path)
    conn.execute("INSERT INTO schema_migrations (version) VALUES (99)")
    conn.commit()
    conn.close()
    assert by_name(doctor.run_checks(s, http_timeout=0.3), "Database").status == doctor.FAIL


def test_the_check_never_modifies_the_database(tmp_path):
    s, db = populated(tmp_path)
    db.close()
    before = s.database_path.read_bytes()
    doctor.run_checks(s, http_timeout=0.3)
    assert s.database_path.read_bytes() == before


def test_exposing_jarvis_to_the_network_fails_the_check_unless_explicitly_allowed(tmp_path):
    assert by_name(doctor.run_checks(settings(tmp_path, host="0.0.0.0"), http_timeout=0.3), "Network").status == doctor.FAIL
    assert by_name(doctor.run_checks(settings(tmp_path, host="0.0.0.0", allow_remote_access=True), http_timeout=0.3), "Network").status == doctor.OK


def test_ollama_states_are_distinguished(tmp_path):
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        names = ["other:1b"]

        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"models": [{"name": n} for n in self.names]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        c = by_name(doctor.run_checks(settings(tmp_path, ollama_base_url=url), http_timeout=1), "Ollama")
        assert c.status == doctor.WARN and "not installed" in c.detail and "ollama pull qwen2.5:1.5b" in c.fix
        H.names = ["qwen2.5:1.5b"]
        assert by_name(doctor.run_checks(settings(tmp_path, ollama_base_url=url), http_timeout=1), "Ollama").status == doctor.OK
    finally:
        srv.shutdown()
    down = by_name(doctor.run_checks(settings(tmp_path, ollama_base_url="http://127.0.0.1:9"), http_timeout=0.3), "Ollama")
    assert down.status == doctor.WARN and "not reachable" in down.detail and "ollama.com" in down.fix


def test_the_doctor_command_prints_a_report_and_sets_the_exit_code(tmp_path, monkeypatch, capsys):
    s = settings(tmp_path)
    monkeypatch.setenv("JARVIS_DATA_DIR", str(s.data_dir))
    monkeypatch.setenv("JARVIS_PORT", str(s.port))
    monkeypatch.setenv("JARVIS_OLLAMA_BASE_URL", "http://127.0.0.1:9")
    get_settings.cache_clear()
    try:
        assert doctor.main() == 0
        out = capsys.readouterr().out
        assert "health check" in out and "[OK" in out and "[WARN" in out and "-> " in out and "Ready to run" in out
        s.data_dir.mkdir(parents=True, exist_ok=True)
        s.database_path.write_bytes(b"broken" * 100)
        assert doctor.main() == 1 and "NOT ready" in capsys.readouterr().out
    finally:
        get_settings.cache_clear()


# ====================================================================================== the one-time downloads
def test_prefetch_skips_what_is_already_on_disk(tmp_path):
    s = settings(tmp_path, stt_model_dir=tmp_path / "stt", tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake")
    (s.stt_model_dir / "models--Systran--faster-whisper-base.en").mkdir(parents=True)
    s.tts_model_dir.mkdir()
    (s.tts_model_dir / f"{s.tts_voice}.onnx").write_bytes(b"x")
    (s.tts_model_dir / f"{s.tts_voice}.onnx.json").write_text("{}")
    s.wake_model_dir.mkdir()
    for n in ("melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx"):
        (s.wake_model_dir / n).write_bytes(b"x")
    lines = []
    assert prefetch.prefetch(s, True, True, True, say=lines.append) == 0
    assert len([ln for ln in lines if "already downloaded" in ln]) == 3 and not any("downloading" in ln for ln in lines)


def test_prefetch_in_offline_mode_downloads_nothing_and_says_so(tmp_path):
    s = settings(tmp_path, stt_model_dir=tmp_path / "stt", tts_model_dir=tmp_path / "tts", wake_model_dir=tmp_path / "wake",
                 stt_local_files_only=True, tts_local_files_only=True, wake_local_files_only=True)
    lines = []
    failures = prefetch.prefetch(s, True, True, True, say=lines.append)
    assert failures == 3 and sum("FAILED" in ln for ln in lines) == 3
    assert not any(tmp_path.joinpath(d).exists() and any(tmp_path.joinpath(d).iterdir()) for d in ("stt", "tts", "wake"))  # offline: nothing was written


def test_prefetch_respects_features_that_are_turned_off(tmp_path):
    s = settings(tmp_path, tts_enabled=False, wake_enabled=False, stt_model_dir=tmp_path / "stt", stt_local_files_only=True)
    lines = []
    prefetch.prefetch(s, False, True, True, say=lines.append)
    assert lines == []  # voice and wake are off: nothing to do


# ====================================================================================== the no-console desktop launch
def test_desktop_start_works_with_no_console(tmp_path):
    """pythonw.exe gives a program no stdout/stderr. uvicorn's log setup used to crash on that, so the desktop app vanished silently."""
    import subprocess
    import sys

    code = (
        "import sys, importlib.util\n"
        "sys.stdout = None; sys.stderr = None\n"
        "spec = importlib.util.spec_from_file_location('jarvis_desktop', r'%s')\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "assert m.attach_console_log() is True\n"
        "import uvicorn\n"
        "uvicorn.Config('jarvis.main:app', log_level='warning')\n"
        "print('logged-ok')\n"
    ) % (Path(__file__).resolve().parents[2] / "desktop" / "main.py")
    env = {**__import__("os").environ, "JARVIS_DATA_DIR": str(tmp_path / "data")}
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60, cwd=str(Path(__file__).resolve().parents[1]))
    assert r.returncode == 0, r.stderr[-800:]
    assert "logged-ok" in (tmp_path / "data" / "logs" / "desktop-console.log").read_text()
