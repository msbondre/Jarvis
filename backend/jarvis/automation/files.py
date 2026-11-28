"""File and folder automation. Nothing here overwrites or permanently deletes anything:
  * create / copy / move / rename refuse (or pick a free name) rather than replace an existing file;
  * "delete" sends the item to the Recycle Bin, so it can be restored;
  * organizing is planned first, journalled move by move, and can be undone.
Every path is validated by PathGuard before it is touched, and long operations check the Stop flag between items.
"""

import ctypes
import html
import os
import re
import shutil
import time
import zipfile
from ctypes import wintypes
from pathlib import Path
from threading import Event
from xml.etree import ElementTree as ET

from jarvis.automation.journal import Journal
from jarvis.automation.paths import PathGuard
from jarvis.tools.base import ToolError

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".xml", ".html", ".htm", ".ini", ".yaml", ".yml", ".py", ".js", ".ts", ".css", ".sql", ".rtf"}
OFFICE_EXT = {".docx", ".xlsx", ".pptx"}
READABLE = TEXT_EXT | OFFICE_EXT
# files JARVIS will not create, because opening them could run code
RISKY_EXT = {".exe", ".bat", ".cmd", ".com", ".scr", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".msp", ".lnk", ".url", ".reg", ".hta", ".dll", ".jar", ".pyw", ".sh"}
MAX_READ_BYTES = 20 * 1024 * 1024
MAX_MEMBER = 5 * 1024 * 1024
MAX_TEXT_SEARCH = 2 * 1024 * 1024

CATEGORIES = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".svg", ".tiff"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".ppt", ".pptx", ".xls", ".xlsx", ".csv"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Installers": {".exe", ".msi", ".msix"},
}
_PARTIAL = {".crdownload", ".part", ".tmp", ".download", ".partial"}


def _stopped(abort: Event | None) -> None:
    if abort is not None and abort.is_set():
        raise ToolError("Stopped.")


# ===================================================================== reading
def _zip_member(z: zipfile.ZipFile, name: str) -> bytes:
    data = z.open(name).read(MAX_MEMBER + 1)
    if len(data) > MAX_MEMBER:
        raise ToolError("That document is too large to read safely.")
    return data


def _safe_xml(data: bytes) -> ET.Element:
    """Parse XML from a document we did not write. Real Office files never contain a DTD or entity declarations;
    an attacker's does (to expand a few bytes into gigabytes), so anything that has one is refused outright."""
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data.upper():
        raise ToolError("That document contains unsafe XML, so I won't open it.")
    return ET.fromstring(data)  # noqa: S314 - DTD/entities were refused above


def read_document(path: Path, max_chars: int = 4000) -> tuple[str, bool]:
    """(text, truncated). Plain-text types, .docx, .xlsx and .pptx. Other formats (pdf, images) are not supported."""
    ext = path.suffix.lower()
    if ext not in READABLE:
        raise ToolError(f"I can't read {ext or 'that kind of'} files yet. I can read: " + ", ".join(sorted(e.lstrip('.') for e in READABLE)) + ".")
    if path.stat().st_size > MAX_READ_BYTES:
        raise ToolError("That file is too big to read here.")
    if ext in TEXT_EXT:
        text = path.read_bytes()[: max_chars * 4 + 4].decode("utf-8", errors="replace")
    else:
        try:
            with zipfile.ZipFile(path) as z:
                text = _office_text(z, ext)
        except zipfile.BadZipFile as exc:
            raise ToolError("That document looks damaged, so I can't read it.") from exc
    text = text.strip()
    return text[:max_chars], len(text) > max_chars


def _office_text(z: zipfile.ZipFile, ext: str) -> str:
    names = z.namelist()
    if ext == ".docx":
        xml = _zip_member(z, "word/document.xml").decode("utf-8", errors="replace")
        return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml)))
    if ext == ".pptx":
        slides = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
        return "\n\n".join(f"Slide {i}: " + " ".join(re.findall(r"<a:t>([^<]*)</a:t>", _zip_member(z, n).decode("utf-8", errors="replace"))) for i, n in enumerate(slides, 1))
    shared = []  # .xlsx
    if "xl/sharedStrings.xml" in names:
        root = _safe_xml(_zip_member(z, "xl/sharedStrings.xml"))
        shared = ["".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")) for si in root if si.tag.endswith("}si")]
    sheet = next((n for n in sorted(names) if n.startswith("xl/worksheets/sheet")), None)
    if sheet is None:
        return ""
    rows = []
    for row in _safe_xml(_zip_member(z, sheet)).iter():
        if row.tag.endswith("}row"):
            cells = []
            for c in row:
                v = next((x.text for x in c if x.tag.endswith("}v")), "") or ""
                cells.append(shared[int(v)] if c.get("t") == "s" and v.isdigit() and int(v) < len(shared) else v)
            rows.append("\t".join(cells))
    return "\n".join(rows)


def find_by_content(roots: list[Path], words: list[str], abort: Event | None, seconds: float, limit: int = 10) -> tuple[list[tuple[Path, str]], int, bool]:
    """Files whose TEXT contains every word (readable formats only). Returns (hits, files_looked_at, timed_out)."""
    deadline, hits, looked = time.monotonic() + seconds, [], 0
    ws = [w.lower() for w in words]
    for root in roots:
        stack = [root]
        while stack:
            _stopped(abort)
            if time.monotonic() > deadline:
                return hits, looked, True
            try:
                it = os.scandir(stack.pop())
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if e.name.startswith(".") or e.name.lower() in {"node_modules", ".git", "__pycache__", "appdata"}:
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                            continue
                        p = Path(e.path)
                        if p.suffix.lower() not in READABLE or e.stat().st_size > MAX_TEXT_SEARCH:
                            continue
                        looked += 1
                        text, _ = read_document(p, 200_000)
                        low = text.lower()
                        if all(w in low for w in ws):
                            i = low.find(ws[0])
                            hits.append((p, " ".join(text[max(0, i - 40): i + 80].split())))
                            if len(hits) >= limit:
                                return hits, looked, False
                    except (OSError, ToolError):
                        continue
    return hits, looked, False


# ===================================================================== creating, renaming, moving, copying
def create_folder(guard: PathGuard, parent: Path, name: str) -> tuple[Path, bool]:
    target = guard.child(parent, name)
    if target.exists():
        if target.is_dir():
            return target, False  # already there: nothing changed
        raise ToolError(f"A file called “{target.name}” already exists there.")
    target.mkdir(parents=False)
    return target, True


def create_file(guard: PathGuard, parent: Path, name: str, text: str = "") -> Path:
    target = guard.child(parent, name)
    if target.suffix.lower() in RISKY_EXT:
        raise ToolError(f"I won't create {target.suffix} files: they can run programs.")
    if len(text) > 100_000:
        raise ToolError("That's too much text for me to write into a new file.")
    with open(target, "x", encoding="utf-8") as f:  # "x": fails instead of overwriting
        f.write(text)
    return target


def rename(guard: PathGuard, src: Path, new_name: str) -> Path:
    guard.resolve(src, must_exist=True, allow_root=False)
    dst = guard.child(src.parent, new_name)
    if dst.exists():
        raise ToolError(f"“{dst.name}” already exists, so I haven't renamed anything.")
    src.rename(dst)
    return dst


def move(guard: PathGuard, src: Path, dest_folder: Path, journal: Journal | None = None, batch: str | None = None) -> Path:
    guard.resolve(src, must_exist=True, allow_root=False)
    folder = guard.resolve(dest_folder, must_exist=True)
    if not folder.is_dir():
        raise ToolError(f"“{folder.name}” isn't a folder.")
    dst = guard.resolve(folder / src.name)
    if dst.exists():
        raise ToolError(f"“{src.name}” already exists in {folder.name}, so I haven't moved it.")
    if src.is_dir() and guard.contains(folder) and (folder == src or str(folder).lower().startswith(str(src).lower() + os.sep)):
        raise ToolError("A folder can't be moved into itself.")
    src.rename(dst) if src.drive.lower() == dst.drive.lower() else shutil.move(str(src), str(dst))
    if journal and batch:
        journal.record_move(batch, str(src), str(dst))
    return dst


def copy(guard: PathGuard, src: Path, dest_folder: Path) -> Path:
    guard.resolve(src, must_exist=True)
    folder = guard.resolve(dest_folder, must_exist=True)
    dst = guard.unique(guard.resolve(folder / src.name))
    if src.is_dir():
        if sum(f.stat().st_size for f in src.rglob("*") if f.is_file()) > 500 * 1024 * 1024:
            raise ToolError("That folder is bigger than 500 MB: I won't copy it.")
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)
    return dst


# ===================================================================== the Recycle Bin (never a permanent delete)
class _ShFileOp(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]


def trash(guard: PathGuard, path: Path) -> None:
    """Move to the Recycle Bin (restorable). Raises if Windows didn't do it, so nobody is told 'deleted' wrongly."""
    p = guard.resolve(path, must_exist=True, allow_root=False)
    op = _ShFileOp(None, 3, str(p) + "\0", None, 0x40 | 0x10 | 0x400 | 0x4, False, None, None)  # DELETE + ALLOWUNDO + silent
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code != 0 or op.fAnyOperationsAborted or p.exists():
        raise ToolError(f"Windows couldn't move “{p.name}” to the Recycle Bin (code {code}), so it is still there.")


# ===================================================================== organizing
def organize_plan(guard: PathGuard, folder: Path, limit: int = 500) -> dict[str, list[Path]]:
    """{category: [files]} for the files sitting directly in `folder`. Nothing is moved."""
    f = guard.resolve(folder, must_exist=True)
    if not f.is_dir():
        raise ToolError(f"“{f.name}” isn't a folder.")
    plan: dict[str, list[Path]] = {}
    now, n = time.time(), 0
    for e in sorted(os.scandir(f), key=lambda x: x.name.lower()):
        try:
            if e.is_dir(follow_symlinks=False) or e.name.startswith(".") or e.is_symlink():
                continue
            ext = Path(e.name).suffix.lower()
            if ext in _PARTIAL or now - e.stat().st_mtime < 120:  # probably still downloading
                continue
            cat = next((c for c, exts in CATEGORIES.items() if ext in exts), None)
            if cat:
                plan.setdefault(cat, []).append(Path(e.path))
                n += 1
                if n >= limit:
                    break
        except OSError:
            continue
    return plan


def organize_apply(guard: PathGuard, folder: Path, plan: dict[str, list[Path]], journal: Journal, abort: Event | None) -> tuple[int, int, str]:
    """Move each file into its category folder (never overwriting). Returns (moved, skipped, batch id for undo)."""
    f = guard.resolve(folder, must_exist=True)
    batch, moved, skipped = journal.new_batch(), 0, 0
    for cat, files in plan.items():
        for src in files:
            _stopped(abort)
            try:
                dest_dir = guard.child(f, cat)
                dest_dir.mkdir(exist_ok=True)
                target = guard.unique(guard.resolve(dest_dir / src.name))
                src.rename(target)
                journal.record_move(batch, str(src), str(target))
                moved += 1
            except (OSError, ToolError):
                skipped += 1  # in use, vanished, or not allowed: leave it where it is
    return moved, skipped, batch


def undo_last(guard: PathGuard, journal: Journal) -> tuple[int, int]:
    """Put back what the most recent batch moved. Returns (restored, could_not_restore)."""
    restored = failed = 0
    for m in journal.last_batch():
        src, dst = Path(m["src"]), Path(m["dst"])
        try:
            guard.resolve(src)
            guard.resolve(dst)
            if not dst.exists():
                raise ToolError("gone")
            back = guard.unique(src)
            dst.rename(back)
            journal.mark_undone(m["id"])
            restored += 1
        except (OSError, ToolError):
            journal.mark_undone(m["id"])  # don't offer an impossible undo again
            failed += 1
    return restored, failed
