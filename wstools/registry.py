"""tools/registry.py — Shared tool registry singleton.

All tool modules import ``registry`` from here and call
``registry.register(...)`` at module level.  The plugin's top-level
``register(ctx)`` function drains the collected registrations into
the Hermes plugin context.

Example::

    from wstools.registry import registry

    registry.register(
        name="my_tool",
        toolset="workspace",
        schema={...},
        handler=my_handler,
        check_fn=my_check,
        description="...",
        emoji="📝",
    )
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional


class _ToolRegistry:
    """Collects tool registrations for later dispatch to a plugin context."""

    def __init__(self) -> None:
        self._tools: List[Dict[str, Any]] = []

    def register(
        self,
        *,
        name: str,
        toolset: str,
        schema: Dict[str, Any],
        handler: Callable[..., str],
        check_fn: Optional[Callable[[], bool]] = None,
        description: str = "",
        emoji: str = "",
    ) -> None:
        """Register a tool.  Idempotent — re-registering the same *name*
        updates the existing entry."""
        # Remove any existing registration for this name
        self._tools = [t for t in self._tools if t["name"] != name]
        self._tools.append({
            "name": name,
            "toolset": toolset,
            "schema": schema,
            "handler": handler,
            "check_fn": check_fn,
            "description": description,
            "emoji": emoji,
        })

    def list_tools(self) -> List[Dict[str, Any]]:
        """Return all registered tool entries."""
        return list(self._tools)

    def drain(self) -> List[Dict[str, Any]]:
        """Return and clear all registrations.

        Called by the plugin's ``register(ctx)`` function at startup.
        """
        tools, self._tools = self._tools, []
        return tools

    def __len__(self) -> int:
        return len(self._tools)

    def __repr__(self) -> str:
        names = [t["name"] for t in self._tools]
        return f"<ToolRegistry {names}>"


# ---------------------------------------------------------------------------
# Tool response helpers
# ---------------------------------------------------------------------------

def tool_error(message: str, **extra) -> str:
    """Return a JSON error response string."""
    import json
    result = {"error": message}
    result.update(extra)
    return json.dumps(result, ensure_ascii=False)


def tool_result(data: dict, **extra) -> str:
    """Return a JSON success response string."""
    import json
    result = dict(data)
    result.update(extra)
    return json.dumps(result, ensure_ascii=False, default=str)


# Singleton — import this from every tool module.
registry = _ToolRegistry()
