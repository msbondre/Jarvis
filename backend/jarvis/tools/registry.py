"""The tool registry: discovery plus the one place where permissions are enforced."""

import asyncio
import inspect
import logging
import time
from typing import Any

from jarvis.tools.base import DENIED, ERROR, NEEDS_CONFIRMATION, UNAVAILABLE, Tool, ToolContext, ToolError, ToolResult

logger = logging.getLogger("jarvis.tools")


class ToolRegistry:
    def __init__(self, settings: Any):
        self._s = settings
        self._tools: dict[str, Tool] = {}

    # -------------------------------------------------------------- discovery
    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def disabled_reason(self, tool: Tool) -> str | None:
        if not self._s.tools_enabled:
            return "Tools are turned off (JARVIS_TOOLS_ENABLED=false)."
        if tool.name in self._s.tools_disabled:
            return f"The {tool.name} tool is turned off (JARVIS_TOOLS_DISABLED)."
        return None

    def describe(self, ctx: ToolContext) -> list[dict]:
        """Every tool with whether it can run right now and why not."""
        out = []
        for t in sorted(self._tools.values(), key=lambda x: x.name):
            reason = self.disabled_reason(t) or (t.unavailable(ctx) if t.unavailable else None)
            out.append({**t.spec(), "available": reason is None, "reason": reason})
        return out

    # -------------------------------------------------------------- execution
    async def run(self, name: str, args: dict[str, Any], ctx: ToolContext, *, confirmed: bool = False) -> ToolResult:
        """Run a tool. Never raises: every outcome (ok / error / denied / unavailable / needs_confirmation) is a ToolResult."""
        t0 = time.perf_counter()
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(ERROR, "unknown tool", f"I don't have a tool called {name}.")

        def done(r: ToolResult) -> ToolResult:
            r.ms = int((time.perf_counter() - t0) * 1000)
            logger.info("tool %s -> %s (%d ms)", name, r.status, r.ms)  # name, outcome, time: never the arguments
            return r

        reason = self.disabled_reason(tool)
        if reason:
            return done(ToolResult(DENIED, "turned off", reason))
        reason = tool.unavailable(ctx) if tool.unavailable else None
        if reason:
            return done(ToolResult(UNAVAILABLE, "unavailable", reason))
        if tool.needs_confirmation(ctx, args) and not confirmed:
            q = tool.prompt(args) if tool.prompt else f"Run {name}?"
            return done(ToolResult(NEEDS_CONFIRMATION, "waiting for your confirmation", q + " Say yes to confirm, or no to cancel.", data={"tool": name, "args": args}))
        try:
            if tool.blocking:  # file-system walks etc.: off the event loop, so the server stays responsive
                result = await asyncio.wait_for(asyncio.to_thread(tool.run, ctx, args), self._s.tool_timeout_seconds)
            else:
                value = tool.run(ctx, args)
                result = await asyncio.wait_for(value, self._s.tool_timeout_seconds) if inspect.isawaitable(value) else value
            return done(result)
        except TimeoutError:
            return done(ToolResult(ERROR, "timed out", f"That took longer than {self._s.tool_timeout_seconds:g} seconds, so I stopped it."))
        except ToolError as exc:
            return done(ToolResult(ERROR, "failed", str(exc)))
        except Exception as exc:  # a tool bug must never take the chat down, nor leak internals
            logger.warning("tool %s crashed: %s", name, type(exc).__name__)
            return done(ToolResult(ERROR, "failed unexpectedly", "That tool failed unexpectedly, so nothing was done."))

