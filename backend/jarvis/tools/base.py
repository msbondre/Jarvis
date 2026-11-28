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
    FILES_WRITE = "files_write"  # creates / moves / renames / trashes files inside the allowed folders
    SYSTEM = "system_control"  # launches or closes applications, opens things, changes volume, locks the screen
    BROWSER = "browser"  # drives a browser that JARVIS itself started (separate profile)
    DESKTOP_INPUT = "desktop_input"  # moves the mouse / presses keys: the most powerful, off unless enabled

# How much harm an action can do. "sensitive" and "destructive" are ALWAYS confirmed first; nothing can switch that off.
SAFE, SENSITIVE, DESTRUCTIVE = "safe", "sensitive", "destructive"


# status values of a ToolResult
OK, ERROR, DENIED, UNAVAILABLE, NEEDS_CONFIRMATION = "ok", "error", "denied", "unavailable", "needs_confirmation"
NEEDS_CHOICE = "needs_choice"  # the request fits several things: JARVIS asks which one


class ToolError(Exception):
    """A failure whose message is safe and useful to show the user."""


class NotFound(ToolError):
    """The thing asked for (an app, a file) doesn't exist. Lets the caller tell this apart from a real failure."""


class Ambiguous(ToolError):
    """More than one thing fits. `choices` are shown numbered; the answer fills argument `field` and the tool runs again."""

    def __init__(self, message: str, choices: list[str], field: str):
        super().__init__(message)
        self.choices, self.field = choices, field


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
    automation: Any = None  # the AutomationHub: path guard, apps, browser, desktop input, run controller
    confirmed: bool = False  # set by the registry: the user already said yes to THIS action
    in_workflow: bool = False  # this step is part of a workflow that is already being tracked as one run
    abort: Any = None  # a threading.Event that the Stop button sets: long operations check it between steps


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
    risk: str = SAFE  # safe | sensitive | destructive
    timeout: float | None = None  # seconds; default JARVIS_TOOL_TIMEOUT_SECONDS
    label: Callable[[dict[str, Any]], str] | None = None  # a short human description of one call, for the status display
    # Runs BEFORE the confirmation question and may add facts to the arguments (sync or async): the window that is active
    # right now, whether a page button looks like "Buy", ... It marks the result with "_prepared" so the confirmed run
    # acts on exactly what the user was asked about instead of looking again.
    prepare: Callable[[ToolContext, dict[str, Any]], Any] | None = None

    def needs_confirmation(self, ctx: ToolContext, args: dict[str, Any]) -> bool:
        if self.permission == Permission.EXTERNAL_WRITE or self.risk in (SENSITIVE, DESTRUCTIVE):
            return True  # never optional
        return self.confirm(ctx, args) if callable(self.confirm) else bool(self.confirm)

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "permission": self.permission.value, "params": self.params,
                "risk": self.risk, "confirms": self.permission == Permission.EXTERNAL_WRITE or self.risk != SAFE or bool(self.confirm)}
