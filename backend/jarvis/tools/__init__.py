"""The tool system: base types, the permission-enforcing registry, and the built-in tool sets."""

from jarvis.tools.builtin import builtin_tools
from jarvis.integrations.google import google_tools
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.web import web_tools


def build_registry(settings) -> ToolRegistry:
    reg = ToolRegistry(settings)
    for tool in [*builtin_tools(), *web_tools(), *google_tools()]:
        reg.register(tool)
    return reg
