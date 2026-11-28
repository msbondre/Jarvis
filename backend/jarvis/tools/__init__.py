"""The tool system: base types, the permission-enforcing registry, and the built-in tool sets."""

from jarvis.tools.registry import ToolRegistry


def build_registry(settings) -> ToolRegistry:
    # imported here, not at the top: the tool sets import jarvis.tools.base, so importing them while this package is
    # still loading would make the import order matter (a circular import)
    from jarvis.automation.tools import automation_tools
    from jarvis.integrations.google import google_tools
    from jarvis.tools.builtin import builtin_tools
    from jarvis.tools.web import web_tools

    reg = ToolRegistry(settings)
    for tool in [*builtin_tools(), *web_tools(), *google_tools(), *automation_tools()]:
        reg.register(tool)
    return reg
