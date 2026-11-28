"""`python -m jarvis.doctor` (or scripts\\doctor.ps1): checks that this computer is ready to run JARVIS, and says how to fix
what isn't. It never changes anything (the database is opened read-only; nothing is downloaded or started).

  FAIL  something that stops JARVIS from starting properly
  WARN  JARVIS runs, but a feature is unavailable or will download something the first time you use it
  OK    fine
"""

import importlib.util
import shutil
import socket
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from jarvis import __version__
from jarvis.core.config import Settings, get_settings
from jarvis.db.database import MIGRATIONS

OK, WARN, FAIL = "OK", "WARN", "FAIL"
LATEST = max(v for v, _ in MIGRATIONS)
REQUIRED = ["fastapi", "uvicorn", "httpx", "pydantic_settings", "websockets", "numpy", "onnxruntime", "faster_whisper", "piper", "av"]


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def _size(*paths: Path) -> str:
    total = 0
    for path in paths:
        if path.is_file():
            total += path.stat().st_size
        elif path.is_dir():
            total += sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return f"{total / 1024 ** 2:.0f} MB"


def run_checks(s: Settings, http_timeout: float = 2.0) -> list[Check]:
    out: list[Check] = []
    add = lambda *a: out.append(Check(*a))  # noqa: E731

    v = sys.version_info
    add("Python", OK if v >= (3, 11) else FAIL, f"{v.major}.{v.minor}.{v.micro}", "" if v >= (3, 11) else "Install Python 3.11 or newer from python.org, then re-run scripts\\setup.ps1")

    missing = [m for m in REQUIRED if importlib.util.find_spec(m) is None]
    add("Python packages", OK if not missing else FAIL, "all installed" if not missing else "missing: " + ", ".join(missing), "" if not missing else "Run scripts\\setup.ps1")
    has_webview = importlib.util.find_spec("webview") is not None
    add("Desktop window (pywebview)", OK if has_webview else WARN, "installed" if has_webview else "not installed (only the browser version will work)", "" if has_webview else "Run scripts\\setup.ps1 -Desktop")

    idx = s.frontend_dist / "index.html"
    add("Web interface", OK if idx.exists() else WARN, "built" if idx.exists() else "not built, so http://127.0.0.1:8000 will show nothing", "" if idx.exists() else "Run scripts\\setup.ps1 (needs Node.js)")

    try:
        s.data_dir.mkdir(parents=True, exist_ok=True)
        probe = s.data_dir / ".write-test"
        probe.write_text("x")
        probe.unlink()
        free = shutil.disk_usage(s.data_dir).free / 1024 ** 3
        add("Data folder", OK if free >= 2 else WARN, f"{s.data_dir} (writable, {free:.0f} GB free)", "" if free >= 2 else "Free some disk space: models and backups need room")
    except OSError as exc:
        add("Data folder", FAIL, f"{s.data_dir} is not writable ({type(exc).__name__})", "Choose another folder with JARVIS_DATA_DIR")

    db = s.database_path
    if not db.exists():
        add("Database", OK, "not created yet (it is created on first start)")
    else:
        try:
            conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
            try:
                ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                ver = int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0])
            finally:
                conn.close()
            if not ok:
                add("Database", FAIL, f"{db} FAILED the integrity check", "Run: python -m jarvis.maintenance list  then  restore <backup>  (data\\backups also holds automatic copies)")
            elif ver > LATEST:
                add("Database", FAIL, f"made by a newer JARVIS (version {ver}, this one understands {LATEST})", "Update JARVIS, or restore an older backup")
            else:
                add("Database", OK, f"healthy, schema v{ver}" + ("" if ver == LATEST else f" (will upgrade to v{LATEST} on start, with an automatic backup)"))
        except sqlite3.Error as exc:
            add("Database", FAIL, f"{db} can't be opened ({type(exc).__name__})", "Restore a backup: python -m jarvis.maintenance list")

    if s.is_loopback:
        add("Network exposure", OK, f"listening only on this computer ({s.host}:{s.port})")
    else:
        add("Network exposure", OK if s.allow_remote_access else FAIL, f"JARVIS_HOST={s.host}", "Use JARVIS_HOST=127.0.0.1 (JARVIS has no login)" if not s.allow_remote_access else "")

    try:
        running = httpx.get(f"http://127.0.0.1:{s.port}/api/ping", timeout=http_timeout).status_code == 200
    except httpx.HTTPError:
        running = False
    if running:
        add("Port " + str(s.port), OK, "JARVIS is already running here")
    else:
        with socket.socket() as sk:
            free_port = sk.connect_ex(("127.0.0.1", s.port)) != 0
        add("Port " + str(s.port), OK if free_port else WARN, "free" if free_port else "in use by another program", "" if free_port else "Set JARVIS_PORT to a free port")

    try:
        tags = httpx.get(s.ollama_base_url.rstrip("/") + "/api/tags", timeout=http_timeout).json()
        names = [m["name"] for m in tags.get("models", [])]
        want = s.ollama_model if ":" in s.ollama_model else s.ollama_model + ":latest"
        if want in names:
            add("Ollama", OK, f"running; model {s.ollama_model} installed")
        else:
            add("Ollama", WARN, f"running, but model {s.ollama_model} is not installed (chat won't work yet)", f"ollama pull {s.ollama_model}")
    except (httpx.HTTPError, ValueError, KeyError):
        add("Ollama", WARN, f"not reachable at {s.ollama_base_url} (chat won't work until it is running)", "Install Ollama from ollama.com, start it, then: ollama pull " + s.ollama_model)

    def models(name: str, paths: list[Path], present: bool, size: str, off: bool):
        if off:
            add(name, OK, "turned off in settings")
        elif present:
            add(name, OK, f"downloaded ({_size(*paths)})")
        else:
            add(name, WARN, f"not downloaded yet: it downloads (~{size}) the first time you use it", "Download now (needs internet once): scripts\\setup.ps1 -Models")

    from jarvis.services.stt import SpeechToText
    from jarvis.services.tts import TextToSpeech
    from jarvis.services.wakeword import WakeWord

    stt, tts, wake = SpeechToText(s, None), TextToSpeech(s, None), WakeWord(s, None)
    stt_dirs = [p for p in s.stt_model_dir.glob(f"*faster-whisper-{s.stt_model.replace('/', '--')}")] if s.stt_model_dir.is_dir() else []
    voice_files = [s.tts_model_dir / f"{s.tts_voice}.onnx", s.tts_model_dir / f"{s.tts_voice}.onnx.json"]
    models(f"Speech recognition model ({s.stt_model})", stt_dirs, stt._model_downloaded(), "140 MB", False)
    models(f"Voice ({s.tts_voice})", voice_files, s.tts_voice in tts.installed_voices(), "61 MB", not s.tts_enabled)
    models("Wake-word models", [s.wake_model_dir], wake.files_present(), "4 MB", not s.wake_enabled)
    ready = stt._model_downloaded() and (not s.tts_enabled or s.tts_voice in tts.installed_voices()) and (not s.wake_enabled or wake.files_present())
    add("Offline readiness", OK if ready else WARN, "everything needed is on disk: voice and chat work with no internet" if ready else "some models would download on first use (needs internet once)",
        "" if ready else "scripts\\setup.ps1 -Models   (then optionally set JARVIS_STT_LOCAL_FILES_ONLY / TTS / WAKE = true to forbid downloads)")

    edge = next((p for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe") if Path(p).is_file()), None)
    add("Browser for automation", OK if edge else WARN, edge or "Edge/Chrome not found (browser automation unavailable)", "" if edge else "Install Edge or Chrome, or set JARVIS_BROWSER_PATH")
    if sys.platform == "win32" and has_webview:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"):
                add("WebView2 runtime", OK, "installed")
        except OSError:
            add("WebView2 runtime", WARN, "not found (the desktop window needs it; Windows 11 includes it)", "Install the Evergreen WebView2 runtime from Microsoft")

    env = Path(__file__).resolve().parents[2] / ".env"
    add("Configuration", OK, ".env found" if env.exists() else "using the built-in defaults (copy .env.example to .env to change settings)")
    return out


def main() -> int:
    s = get_settings()
    checks = run_checks(s)
    width = max(len(c.name) for c in checks)
    print(f"JARVIS {__version__} on Windows: health check\n")
    for c in checks:
        print(f"[{c.status:4}] {c.name:<{width}}  {c.detail}")
        if c.fix and c.status != OK:
            print(f"       {'':<{width}}  -> {c.fix}")
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    print(f"\n{'Ready to run.' if not fails else 'NOT ready: fix the FAIL items above.'}  ({fails} failed, {warns} warnings)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
