"""Backup and recovery of your JARVIS data.

    python -m jarvis.maintenance backup [--include-secrets]    write data\\backups\\manual\\jarvis-backup-<time>.zip
    python -m jarvis.maintenance list                          show the backups that exist
    python -m jarvis.maintenance restore <backup.zip> [--yes]  put a backup back (stop JARVIS first)

What a backup holds: the database (memories, tasks, reminders, saved conversations, the automation log, the undo journal),
copied with SQLite's online-backup API so it is consistent even while JARVIS is running, plus a small manifest.
Optionally the encrypted Google sign-in (--include-secrets; it is encrypted for YOUR Windows account and only works there).
Not included, because they can be downloaded or recreated: speech/voice/wake-word models, logs, the automated browser's
profile. Before anything is replaced by a restore, the current database is saved first, so a restore can itself be undone.
"""

import argparse
import json
import socket
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from jarvis import __version__
from jarvis.core.config import Settings, get_settings
from jarvis.db.database import MIGRATIONS

LATEST = max(v for v, _ in MIGRATIONS)
MANIFEST = "manifest.json"


class MaintenanceError(Exception):
    """A problem with a clear, user-facing explanation."""


def backups_dir(settings: Settings) -> Path:
    return settings.database_path.parent / "backups" / "manual"


def _integrity_and_version(db: Path) -> tuple[bool, int]:
    """(file passes SQLite's integrity check, its schema version). Opened read-only: never changes the file."""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
            return ok, int(version)
        finally:
            conn.close()
    except sqlite3.Error:
        return False, 0


def backup(settings: Settings, include_secrets: bool = False, dest: Path | None = None) -> Path:
    db = settings.database_path
    if not db.exists():
        raise MaintenanceError(f"There is no database to back up yet ({db}).")
    out_dir = dest or backups_dir(settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = out_dir / f"jarvis-backup-{stamp}.zip"
    n = 1
    while out.exists():  # two backups in the same second must never overwrite each other
        n += 1
        out = out_dir / f"jarvis-backup-{stamp}-{n}.zip"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "jarvis.db"
        try:
            src = sqlite3.connect(db, timeout=10)
            try:
                dst = sqlite3.connect(copy)
                try:
                    src.backup(dst)  # consistent snapshot, safe while JARVIS is writing
                finally:
                    dst.close()
            finally:
                src.close()
        except sqlite3.Error as exc:
            raise MaintenanceError("The database can't be read (it is damaged), so I did not make a backup of it. Restore an older backup instead.") from exc
        ok, version = _integrity_and_version(copy)
        if not ok:
            raise MaintenanceError("The database failed SQLite's integrity check, so I did not make a backup of damaged data. Restore an older backup instead.")
        files = {"jarvis.db": copy}
        secrets = db.parent / "secrets"
        included = []
        if include_secrets and secrets.is_dir():
            for f in secrets.glob("*.bin"):
                files[f"secrets/{f.name}"] = f
                included.append(f.name)
        manifest = {"app": "JARVIS", "app_version": __version__, "schema_version": version, "created": datetime.now().isoformat(timespec="seconds"), "secrets": included}
        part = out.with_suffix(".part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            for name, path in files.items():
                z.write(path, name)
            z.writestr(MANIFEST, json.dumps(manifest, indent=2))
        part.replace(out)  # never leaves a half-written backup under the real name
    return out


def list_backups(settings: Settings) -> list[dict]:
    folder = backups_dir(settings)
    items = []
    for f in sorted(folder.glob("jarvis-backup-*.zip"), reverse=True) if folder.is_dir() else []:
        try:
            with zipfile.ZipFile(f) as z:
                m = json.loads(z.read(MANIFEST))
        except (zipfile.BadZipFile, KeyError, ValueError):
            m = {}
        items.append({"file": str(f), "size_kb": round(f.stat().st_size / 1024), "created": m.get("created"), "schema_version": m.get("schema_version"), "valid": bool(m)})
    return items


def _server_running(settings: Settings) -> bool:
    try:
        with socket.create_connection((settings.host if settings.is_loopback else "127.0.0.1", settings.port), timeout=0.5):
            return True
    except OSError:
        return False


def restore(settings: Settings, archive: Path, force_running: bool = False) -> dict:
    archive = Path(archive)
    if not archive.is_file():
        raise MaintenanceError(f"I can't find the backup {archive}.")
    if _server_running(settings) and not force_running:
        raise MaintenanceError("JARVIS is running. Close it first (a restore replaces the database it is using).")
    try:
        z = zipfile.ZipFile(archive)
        manifest = json.loads(z.read(MANIFEST))
        names = z.namelist()
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise MaintenanceError("That isn't a valid JARVIS backup.") from exc
    if "jarvis.db" not in names or manifest.get("app") != "JARVIS":
        raise MaintenanceError("That isn't a valid JARVIS backup.")
    with z, tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / "jarvis.db"
        candidate.write_bytes(z.read("jarvis.db"))
        ok, version = _integrity_and_version(candidate)
        if not ok:
            raise MaintenanceError("The database inside that backup is damaged, so I did not restore it. Nothing was changed.")
        if version > LATEST:
            raise MaintenanceError(f"That backup was made by a newer JARVIS (database version {version}; this one understands up to {LATEST}). Update JARVIS first.")
        db = settings.database_path
        saved = None
        if db.exists():  # the safety net: what you have now is kept, so this restore can itself be undone
            if _integrity_and_version(db)[0]:
                saved = backup(settings)
            else:  # a damaged database can't be backed up properly; keep the file itself rather than destroy evidence
                saved = backups_dir(settings) / f"damaged-{datetime.now():%Y%m%d-%H%M%S}.db"
                saved.parent.mkdir(parents=True, exist_ok=True)
                db.replace(saved)
        db.parent.mkdir(parents=True, exist_ok=True)
        staged = db.with_name(db.name + ".restoring")
        staged.write_bytes(candidate.read_bytes())
        for suffix in ("-wal", "-shm"):  # stale journal files from the old database must not be applied to the new one
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        staged.replace(db)
        restored_secrets = []
        for name in names:
            if name.startswith("secrets/") and name.endswith(".bin"):
                target = db.parent / "secrets" / Path(name).name  # basename only: a crafted archive can't write elsewhere
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(archive) as zz:
                    target.write_bytes(zz.read(name))
                restored_secrets.append(target.name)
    return {"restored_from": str(archive), "schema_version": version, "previous_data_saved_to": str(saved) if saved else None, "secrets": restored_secrets}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m jarvis.maintenance", description="Back up and restore JARVIS data.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--include-secrets", action="store_true", help="also include the encrypted Google sign-in")
    sub.add_parser("list")
    r = sub.add_parser("restore")
    r.add_argument("archive")
    r.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    args = ap.parse_args(argv)
    s = get_settings()
    try:
        if args.cmd == "backup":
            out = backup(s, args.include_secrets)
            print(f"Backup written: {out}  ({out.stat().st_size // 1024} KB)")
        elif args.cmd == "list":
            items = list_backups(s)
            print("\n".join(f"{i['created'] or '?'}  {i['size_kb']:>6} KB  schema v{i['schema_version']}  {i['file']}" + ("" if i["valid"] else "  (NOT a valid backup)") for i in items) or "No manual backups yet.")
        else:
            if not args.yes and input(f"Replace your current JARVIS data with {args.archive}? Your current data is saved first. Type yes: ").strip().lower() != "yes":
                print("Cancelled; nothing was changed.")
                return 1
            result = restore(s, Path(args.archive))
            print(f"Restored. Your previous data was saved to: {result['previous_data_saved_to'] or '(there was none)'}")
    except MaintenanceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
