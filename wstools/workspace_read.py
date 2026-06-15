#!/usr/bin/env python3
"""
workspace_read — read a markdown note from the Agent Workspace vault.

Returns parsed YAML frontmatter + markdown body. Optionally resolves
[[wikilinks]] to display text. Body is truncated at 8000 characters.

The vault lives at get_hermes_home() / "agent-workspace".  This tool is
read-only — it never modifies files on disk.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

def _resolve_vault_root() -> Path:
    return Path(os.getenv("AGENT_WORKSPACE_VAULT_ROOT",
                          os.path.expanduser("~/.hermes/agent-workspace")))
from wstools.registry import registry, tool_error, tool_result

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_VAULT_ROOT: Path | None = None
_MAX_BODY_CHARS: int = 8000
_TRUNCATION_MARKER: str = "\n\n… [body truncated at 8 000 characters]"

# Wikilink pattern: [[target]] or [[target|alias]]
_WIKILINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")


def _vault_root() -> Path:
    """Lazy-resolve the vault root so it always respects the current
    HERMES_HOME (which may differ across profiles / dispatcher spawns)."""
    global _VAULT_ROOT
    if _VAULT_ROOT is None:
        _VAULT_ROOT = _resolve_vault_root()
    return _VAULT_ROOT


# ---------------------------------------------------------------------------
# Path resolution (inline — will be extracted to lib/vault.py)
# ---------------------------------------------------------------------------

def _resolve_vault_path(rel_path: str) -> Path:
    """Resolve a vault-relative path to an absolute path, sandboxed inside
    the vault root.  Auto-appends ``.md`` when no extension is given.
    Raises ``ValueError`` when the resolved path escapes the vault."""
    clean = rel_path.lstrip("/").strip()
    if not clean.endswith(".md"):
        clean += ".md"

    vault = _vault_root().resolve()
    resolved = (vault / clean).resolve()

    if not str(resolved).startswith(str(vault) + "/") and resolved != vault:
        raise ValueError(f"Path escapes vault root: {rel_path!r}")
    return resolved


# ---------------------------------------------------------------------------
# Frontmatter parsing (inline — will be extracted to lib/frontmatter.py)
# ---------------------------------------------------------------------------

def _parse_frontmatter(raw: str) -> Tuple[Dict[str, Any], str]:
    """Split ``---``-delimited YAML frontmatter from the markdown body.

    Returns ``(frontmatter, body)``.  When there is no frontmatter block
    the returned dict is empty and *body* is the full file content."""
    text = raw.lstrip("\ufeff")  # strip BOM just in case
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, raw

    rest = text[3:].lstrip("\n")
    end = rest.find("\n---")
    if end == -1:
        return {}, raw

    fm_block = rest[:end]
    body = rest[end + 4 :].lstrip("\n")

    try:
        import yaml

        fm = yaml.safe_load(fm_block)
        if fm is None:
            fm = {}
    except Exception:
        # Graceful fallback: return raw frontmatter block as a single
        # key so the caller can still see *something*.
        return {"_raw_frontmatter": fm_block}, body

    return fm if isinstance(fm, dict) else {"_value": fm}, body


# ---------------------------------------------------------------------------
# JSON serialization helper
# ---------------------------------------------------------------------------

def _json_safe(obj: Any) -> Any:
    """Recursively convert values to JSON-serializable types.
    Handles datetime, date, Path, and other common YAML-origin types."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    # Numbers, strings, bools, None pass through unchanged
    return obj


# ---------------------------------------------------------------------------
# Wikilink resolution (inline — will be extracted to lib/wikilinks.py)
# ---------------------------------------------------------------------------

def _resolve_wikilinks(body: str) -> str:
    """Expand ``[[wikilink]]`` syntax to display text.

    - ``[[path/to/note|Pretty Name]]`` → ``Pretty Name``
    - ``[[path/to/note]]`` → ``note`` (last path segment)
    - Nesting/pipes in the alias are preserved verbatim.
    """

    def _replacer(match: re.Match) -> str:
        inner = match.group(1).strip()
        # Split on the last ``|`` outside of brackets to avoid splitting
        # nested wikilinks that happen to contain a pipe in the alias.
        if "|" in inner:
            # Find the last pipe that isn't inside another `[[...]]`
            depth = 0
            cut = -1
            for i, ch in enumerate(inner):
                if inner[i : i + 2] == "[[":
                    depth += 1
                elif inner[i : i + 2] == "]]":
                    depth -= 1
                elif ch == "|" and depth == 0:
                    cut = i
            if cut >= 0:
                alias = inner[cut + 1 :].strip()
                return alias if alias else inner[:cut].split("/")[-1]

        # No alias — extract last path segment (filename without .md)
        target = inner.rsplit("/", 1)[-1]
        if target.endswith(".md"):
            target = target[:-3]
        return target.replace("-", " ")

    return _WIKILINK_RE.sub(_replacer, body)


# ---------------------------------------------------------------------------
# Tool handler
# ---------------------------------------------------------------------------

def _handle_workspace_read(
    path: str = "",
    resolve_links: bool = True,
    **_kw: Any,
) -> str:
    """Read a note from the vault and return frontmatter + body."""

    if not path.strip():
        return tool_error("'path' is required", path="", exists=False)

    # -- resolve path --
    try:
        file_path = _resolve_vault_path(path.strip())
    except ValueError as exc:
        return tool_error(str(exc), path=path.strip(), exists=False)

    if not file_path.is_file():
        # Be helpful: suggest nearby files
        parent = file_path.parent
        nearby: list[str] = []
        if parent.is_dir():
            for child in sorted(parent.iterdir()):
                if child.suffix == ".md":
                    nearby.append(child.name)
        hint = f" Found {len(nearby)} other .md file(s) in {parent.relative_to(_vault_root())}/." if nearby else ""
        return tool_error(
            f"Note not found: {path.strip()}{hint}",
            path=path.strip(),
            exists=False,
            nearby_files=nearby if nearby else None,
        )

    # -- read file --
    try:
        raw = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return tool_error(
            f"File is not valid UTF-8: {path.strip()}",
            path=path.strip(),
            exists=True,
        )

    total_lines = raw.count("\n") + (0 if raw.endswith("\n") else 1)

    # -- parse frontmatter --
    frontmatter, body = _parse_frontmatter(raw)

    # -- truncate if needed --
    truncated = False
    if len(body) > _MAX_BODY_CHARS:
        body = body[:_MAX_BODY_CHARS] + _TRUNCATION_MARKER
        truncated = True

    # -- resolve wikilinks --
    if resolve_links:
        body = _resolve_wikilinks(body)

    return json.dumps(
        _json_safe(
            {
                "success": True,
                "path": path.strip(),
                "frontmatter": frontmatter,
                "body": body,
                "total_lines": total_lines,
                "truncated": truncated,
                "exists": True,
            }
        ),
        ensure_ascii=False,
    )


def _check_requirements() -> bool:
    """The vault root always exists — nothing extra needed."""
    return True


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_WORKSPACE_READ_SCHEMA = {
    "name": "workspace_read",
    "description": (
        "Read a markdown note from the Agent Workspace vault at "
        "~/.hermes/agent-workspace/. Returns parsed YAML frontmatter "
        "plus the markdown body. Optionally resolves [[wikilinks]] to "
        "display text. Body is truncated at 8000 characters."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path to the note, e.g. "
                    "'shared/guides/agent-workspace-guide.md' or "
                    "'agents/hermes/agent' (.md is auto-appended)"
                ),
            },
            "resolve_links": {
                "type": "boolean",
                "description": (
                    "If true (default), expand [[wikilinks]] to display "
                    "text: [[path|alias]] → alias, [[path]] → filename"
                ),
                "default": True,
            },
        },
        "required": ["path"],
    },
}


# ---------------------------------------------------------------------------
# Register with the Hermes tool registry
# ---------------------------------------------------------------------------

registry.register(
    name="workspace_read",
    toolset="workspace",
    schema=_WORKSPACE_READ_SCHEMA,
    handler=lambda args, **kw: _handle_workspace_read(
        path=args.get("path", ""),
        resolve_links=args.get("resolve_links", True),
        **kw,
    ),
    check_fn=_check_requirements,
    description="Read a note from the Obsidian vault — returns frontmatter + body. Resolves [[wikilinks]].",
    emoji="📖",
)
