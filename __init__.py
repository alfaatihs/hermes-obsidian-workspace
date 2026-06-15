"""
Agent Workspace plugin — Hermes plugin entry point.
"""

import os
import sys

_PLUGIN_ROOT = os.path.dirname(os.path.abspath(__file__))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)


def register(ctx):
    """Register all workspace tools with Hermes."""
    from wstools import registry as _reg

    original = _reg.registry.register

    def _bridge(*, name, toolset, schema, handler,
                check_fn=None, description="", emoji="", **kwargs):
        ctx.register_tool(
            name=name, toolset="workspace", schema=schema,
            handler=handler, check_fn=check_fn,
            description=description, emoji=emoji,
        )

    _reg.registry.register = _bridge

    try:
        import wstools.workspace_read      # noqa: F401
        import wstools.workspace_write     # noqa: F401
        import wstools.workspace_search    # noqa: F401
        import wstools.workspace_list      # noqa: F401
        import wstools.workspace_bootstrap # noqa: F401
        import wstools.workspace_log       # noqa: F401
        import wstools.workspace_daily_log # noqa: F401
    finally:
        _reg.registry.register = original
