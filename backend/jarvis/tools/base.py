"""The tool contract: what a tool is, what it returns, and what permission it needs.

A tool is a small, named capability (read the clock, search files, create a calendar event...). The registry runs it,
enforces the permission rules, and always returns a ToolResult, so the rest of JARVIS can say exactly what happened:
success only when the operation itself confirmed success.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Permission(StrEnum):
    READ_LOCAL = "read_local"  # reads data on this computer (clock, system info, files by name, memories, tasks)
    WRITE_LOCAL = "write_local"  # changes JARVIS's own data
    NETWORK = "network"  # sends something over the internet (a web search phrase)
    EXTERNAL_READ = "external_read"  # reads from a connected account (calendar, mail)
    EXTERNAL_WRITE = "external_write"  # changes a connected account: ALWAYS confirmed first


# status values of a ToolResult
OK, ERROR, DENIED, UNAVAILABLE, NEEDS_CONFIRMATION = "ok", "error", "denied", "unavailable", "needs_confirmation"


class ToolError(Exception):
    """A failure whose message is safe and useful to show the user."""


@dataclass
class ToolResult:
    status: str
    summary: str  # one short line shown in the UI as the tool's status chip
    text: str = ""  # the user-facing answer (rendered by code, not by the language model)
    data: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, str]] = field(default_factory=list)  # [{"title", "url"}] for online results
    ms: int = 0

    @property
    def ok(self) -> bool:
        return self.status == OK

    def brief(self, name: str) -> dict:
        """What the UI is told about this run (no payload: just the tool, the outcome and the timing)."""
        return {"tool": name, "status": self.status, "summary": self.summary, "ms": self.ms}


@dataclass
class ToolContext:
    """What a running tool may touch. Built per request; tools never reach for globals."""

    settings: Any
    memory: Any = None
    tasks: Any = None
    scheduler: Any = None
    google: Any = None
    conversation_id: str | None = None
    web_mode: str = "ask"  # effective internet setting for this request: off | ask | on
    http_transport: Any = None  # tests inject a mock transport


ToolFn = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult] | ToolResult]


@dataclass
class Tool:
    name: str  # "files.search"
    description: str  # shown by GET /api/tools
    permission: Permission
    run: ToolFn
    params: dict[str, str] = field(default_factory=dict)  # argument -> description
    blocking: bool = False  # run in a worker thread (file system walks, system calls)
    # True / a predicate: must the user say yes before this runs?
    confirm: bool | Callable[[ToolContext, dict[str, Any]], bool] = False
    # builds the question asked before running; also tells the user exactly what will happen
    prompt: Callable[[dict[str, Any]], str] | None = None
    # returns why the tool can't run right now (None = usable): "not configured", "internet search is off"...
    unavailable: Callable[[ToolContext], str | None] | None = None

    def needs_confirmation(self, ctx: ToolContext, args: dict[str, Any]) -> bool:
        if self.permission == Permission.EXTERNAL_WRITE:
            return True  # never optional
        return self.confirm(ctx, args) if callable(self.confirm) else bool(self.confirm)

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "permission": self.permission.value, "params": self.params,
                "confirms": self.permission == Permission.EXTERNAL_WRITE or bool(self.confirm)}
