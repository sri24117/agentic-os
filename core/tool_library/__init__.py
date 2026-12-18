"""Built-in tools, registered on the shared `registry`.

Import this package once (the app does) and every agent can name these tools.
Week 2 adds the hero's read_goals and log_note here; later weeks add the
helpers' tools in their own modules.
"""

from core.tools import ToolRegistry

registry = ToolRegistry()

from core.tool_library import tasks  # noqa: E402,F401  (registers on import)

__all__ = ["registry"]
