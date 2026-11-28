"""Path safety: every file operation JARVIS performs goes through here.

A path is accepted only if, after resolving symlinks and junctions, it lies inside one of the allowed folders (default:
Documents, Desktop, Downloads). Traversal ("..") is refused outright, as are UNC/network paths, alternate data streams,
Windows device names and the allowed folders themselves (you can work *inside* Downloads, but not rename or trash Downloads).
"""

import os
import re
from pathlib import Path

from jarvis.tools.base import ToolError

_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME = 120


def safe_name(name: str) -> str:
    """A single file or folder name: no separators, no device names, no tricks."""
    n = " ".join(str(name).split()).strip()
    if not n:
        raise ToolError("That name is empty.")
    if len(n) > MAX_NAME:
        raise ToolError(f"That name is too long ({len(n)} characters; the limit is {MAX_NAME}).")
    if _BAD_CHARS.search(n):
        raise ToolError('A name can\'t contain any of  < > : " / \\ | ? *')
    if n.endswith((".", " ")) or n in (".", ".."):
        raise ToolError("A name can't end with a dot or a space.")
    if n.split(".")[0].lower() in _RESERVED:
        raise ToolError(f"“{n}” is a reserved Windows name.")
    return n


class PathGuard:
    def __init__(self, roots: list[Path]):
        self._roots = [Path(r).resolve() for r in roots if Path(r).is_dir()]

    @property
    def roots(self) -> list[Path]:
        return list(self._roots)

    def location(self, word: str) -> Path | None:
        """'desktop' / 'documents' / 'downloads' -> that folder, if it is one of the allowed ones."""
        w = word.lower().strip()
        return next((r for r in self._roots if r.name.lower() == w), None)

    @staticmethod
    def _key(p: Path) -> str:
        return os.path.normcase(str(p))

    def contains(self, p: Path) -> bool:
        k = self._key(p)
        return any(k == self._key(r) or k.startswith(self._key(r) + os.sep) for r in self._roots)

    def is_root(self, p: Path) -> bool:
        return any(self._key(p) == self._key(r) for r in self._roots)

    def resolve(self, raw: str | os.PathLike, *, must_exist: bool = False, allow_root: bool = True) -> Path:
        """The real, absolute path, or a ToolError saying why it isn't allowed."""
        s = str(raw).strip().strip('"')
        if not s or "\x00" in s:
            raise ToolError("That path is empty.")
        if s.startswith(("\\\\", "//")):
            raise ToolError("Network (UNC) paths aren't allowed.")
        if re.search(r"(^|[\\/])\.\.([\\/]|$)", s):
            raise ToolError("Paths containing “..” aren't allowed.")
        if re.search(r"(?<!^[A-Za-z]):", s):  # a colon anywhere except right after the drive letter (alternate data streams)
            raise ToolError("That path isn't valid.")
        p = Path(s)
        if not p.is_absolute():
            raise ToolError("I need a full path inside one of my allowed folders.")
        real = p.resolve(strict=False)  # follows symlinks and junctions that already exist
        if not self._roots:
            raise ToolError("There are no allowed folders. Set JARVIS_FILES_ROOTS.")
        if not self.contains(real):
            raise ToolError("That is outside the folders I'm allowed to use (" + ", ".join(r.name for r in self._roots) + ").")
        if not allow_root and self.is_root(real):
            raise ToolError(f"I won't change the {real.name} folder itself, only what is inside it.")
        if must_exist and not real.exists():
            raise ToolError(f"“{real.name}” doesn't exist.")
        return real

    def child(self, folder: Path, name: str) -> Path:
        return self.resolve(folder / safe_name(name))

    def unique(self, target: Path) -> Path:
        """target, or 'name (1).ext', 'name (2).ext'... so nothing is ever overwritten."""
        if not target.exists():
            return target
        for i in range(1, 1000):
            cand = target.with_name(f"{target.stem} ({i}){target.suffix}")
            if not cand.exists():
                return cand
        raise ToolError("Too many files with that name already exist.")
