"""workspace_log — Per-task checkpoint log with slug.

Creates a timestamped, slugged checkpoint note in the agent's log folder.
One file per task — each entry is an independent Obsidian note (linkable,
taggable, graph-able, no merge conflicts across agents).

Filename format: agents/<agent>/log/YYYY-MM-DDTHHmm-<slug>.md
Frontmatter: tags: [log, checkpoint], date, agent, status
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wstools.registry import registry, tool_error

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_VAULT_ROOT = os.path.expanduser("~/.hermes/agent-workspace")
MAX_SLUG_LENGTH = 60
# YAML-safe: these chars are replaced with hyphens in slugs
SLUG_STRIP_RE = re.compile(r"[^a-z0-9\s-]")
SLUG_COLLAPSE_RE = re.compile(r"[-\s]+")


def _get_vault_root() -> str:
    """Resolve the vault root path.

    Checks env var HERMES_WORKSPACE_VAULT_ROOT first, then falls
    back to the default location.
    """
    return os.environ.get("HERMES_WORKSPACE_VAULT_ROOT", DEFAULT_VAULT_ROOT)


def _check_vault_exists() -> bool:
    """Check-fn for the tool registry: tool is available when vault exists."""
    return os.path.isdir(_get_vault_root())


def _slugify(summary: str, max_length: int = MAX_SLUG_LENGTH) -> str:
    """Derive a URL/filesystem-friendly slug from a one-line summary.

    - Lowercase
    - Replace spaces with hyphens
    - Strip non-alphanumeric chars (except hyphens)
    - Collapse runs of hyphens/whitespace
    - Truncate to max_length (at word boundary if possible)
    - Strip leading/trailing hyphens
    """
    slug = summary.lower().strip()
    slug = SLUG_STRIP_RE.sub(" ", slug)
    slug = SLUG_COLLAPSE_RE.sub("-", slug)
    slug = slug.strip("-")

    if len(slug) <= max_length:
        return slug

    # Truncate at word boundary
    truncated = slug[:max_length]
    last_hyphen = truncated.rfind("-")
    if last_hyphen > max_length // 2:
        return truncated[:last_hyphen]

    return truncated


def _now_iso() -> str:
    """Return current local time as ISO 8601 string (seconds precision).

    Uses system local timezone for human-facing log timestamps.
    """
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _timestamp_prefix() -> str:
    """Return YYYY-MM-DDTHHmm prefix for filename."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M")


def _yaml_scalar(s: str) -> str:
    """Return s as an unquoted YAML scalar, quoting only when necessary.

    YAML flow-style sequences: `[log, checkpoint]` is preferred.
    We only quote scalars that contain `[`, `]`, `,`, `{`, `}`, `#`, `&`,
    `*`, `!`, `|`, `>`, `%`, `@`, backtick, or spaces (which would be
    interpreted as separators in flow style).
    """
    if not s:
        return '""'
    need_quote = False
    for ch in s:
        if ch in "[]{},#&*!|>%@` " or ch == '"' or ch == "'":
            need_quote = True
            break
    if s[0] in " \t\n" or s[-1] in " \t\n":
        need_quote = True

    if not need_quote:
        return s

    # Use single-quoted style (only '' needs escaping)
    escaped = s.replace("'", "''")
    return f"'{escaped}'"


def _render_frontmatter(agent: str, summary: str, status: str, date_str: str) -> str:
    """Render the YAML frontmatter block."""
    return (
        "---\n"
        f"tags: [{_yaml_scalar('log')}, {_yaml_scalar('checkpoint')}]\n"
        f"date: {date_str}\n"
        f"agent: {_yaml_scalar(agent)}\n"
        f"status: {_yaml_scalar(status)}\n"
        "---\n"
    )


def _render_body(
    summary: str,
    decisions: list[str],
    facts_learned: list[str],
    projects_touched: list[str],
) -> str:
    """Render the markdown body."""
    lines = [f"# {summary}\n"]

    if decisions:
        lines.append("## Decisions\n")
        for d in decisions:
            lines.append(f"- {d}\n")
        lines.append("")

    if facts_learned:
        lines.append("## Facts Learned\n")
        for f in facts_learned:
            lines.append(f"- {f}\n")
        lines.append("")

    if projects_touched:
        lines.append("## Projects Touched\n")
        for p in projects_touched:
            lines.append(f"- {p}\n")
        lines.append("")

    return "".join(lines)


def _workspace_log_handler(args: dict, **kw) -> dict:
    """Handle a workspace_log tool call.

    Required args:
        agent: str — agent name (e.g. "hermes")
        summary: str — one-line summary (becomes the slug)

    Optional args:
        decisions: list[str] — design choices, config changes
        facts_learned: list[str] — new durable knowledge
        projects_touched: list[str] — files under projects/ or shared/
        status: str — "done" | "blocked" | "carry-over" (default "done")
    """
    agent = args.get("agent", "")
    summary = args.get("summary", "")
    decisions = args.get("decisions", [])
    facts_learned = args.get("facts_learned", [])
    projects_touched = args.get("projects_touched", [])
    status = args.get("status", "done")

    # Validate required fields
    if not agent:
        return tool_error("'agent' is required (e.g. 'hermes')")
    if not summary:
        return tool_error("'summary' is required (one-line description)")
    if status not in ("done", "blocked", "carry-over"):
        return tool_error(
            f"Invalid status '{status}'. Must be 'done', 'blocked', or 'carry-over'."
        )
    # Reject agent names that try to escape via path manipulation
    if ".." in agent or "/" in agent or "\\" in agent:
        return tool_error(
            f"Invalid agent name '{agent}'. Agent names must be simple "
            "identifiers (no path separators or '..')."
        )

    vault_root = _get_vault_root()
    if not os.path.isdir(vault_root):
        return tool_error(
            f"Vault root does not exist: {vault_root}. "
            "Bootstrap the workspace first or set HERMES_WORKSPACE_VAULT_ROOT."
        )

    # Build slug and filename
    slug = _slugify(summary)
    if not slug:
        return tool_error(f"Summary produced empty slug: '{summary}'")

    timestamp_prefix = _timestamp_prefix()
    filename = f"{timestamp_prefix}-{slug}.md"
    date_str = _now_iso()

    # Build full path: agents/<agent>/log/<filename>
    log_dir = Path(vault_root) / "agents" / agent / "log"
    log_file = log_dir / filename

    # Validate path is within vault (path sandboxing)
    try:
        log_file.resolve().relative_to(Path(vault_root).resolve())
    except ValueError:
        return tool_error(
            f"Resolved path '{log_file}' escapes vault root '{vault_root}'. "
            "Check agent name for '..' or absolute path components."
        )

    # Create log directory if it doesn't exist
    log_dir.mkdir(parents=True, exist_ok=True)

    # Render the note
    frontmatter = _render_frontmatter(agent, summary, status, date_str)
    body = _render_body(summary, decisions, facts_learned, projects_touched)
    content = frontmatter + "\n" + body

    # Write the file
    log_file.write_text(content, encoding="utf-8")

    # Return result
    vault_relative = str(log_file.relative_to(Path(vault_root).resolve()))

    from wstools.registry import tool_result as _tool_result

    return _tool_result(
        {"log_file": vault_relative,
         "log_file_absolute": str(log_file.resolve()),
         "created": True,
         "slug": slug},
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

WORKSPACE_LOG_SCHEMA = {
    "name": "workspace_log",
    "description": (
        "Create a per-task checkpoint log entry in the Agent Workspace vault. "
        "Writes a timestamped, slugged markdown note to "
        "agents/<agent>/log/YYYY-MM-DDTHHmm-<slug>.md with YAML frontmatter "
        "(tags: [log, checkpoint], date, agent, status). "
        "Call this after completing a task — before your final response — to "
        "record what you accomplished, decided, and learned."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "agent": {
                "type": "string",
                "description": "Agent name, e.g. 'hermes'. Determines the log folder: agents/<agent>/log/",
            },
            "summary": {
                "type": "string",
                "description": "One-line description of what was accomplished. Also becomes the filename slug (lowercase, hyphenated, ≤60 chars).",
            },
            "decisions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Design choices, configuration changes, conventions established during this task.",
                "default": [],
            },
            "facts_learned": {
                "type": "array",
                "items": {"type": "string"},
                "description": "New durable knowledge discovered during the task (API quirks, environment details, tool behaviors).",
                "default": [],
            },
            "projects_touched": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Project files/folders created or modified (e.g. 'projects/workspace-plugin').",
                "default": [],
            },
            "status": {
                "type": "string",
                "enum": ["done", "blocked", "carry-over"],
                "description": "Task outcome. 'done' = completed, 'blocked' = needs human input, 'carry-over' = incomplete, continue tomorrow.",
                "default": "done",
            },
        },
        "required": ["agent", "summary"],
    },
}

registry.register(
    name="workspace_log",
    toolset="workspace",
    schema=WORKSPACE_LOG_SCHEMA,
    handler=_workspace_log_handler,
    check_fn=_check_vault_exists,
    emoji="📝",
)
