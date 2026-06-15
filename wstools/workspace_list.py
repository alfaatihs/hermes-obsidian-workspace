#!/usr/bin/env python3
"""
workspace_list — List vault contents with smart views.

Lists folders, files, and metadata from the Agent Workspace vault at
~/.hermes/agent-workspace/. Smart views parse agent.md frontmatter, discover
projects, find guides by tag, and list tools/API references.

Registered as a Hermes tool via registry.register().
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Vault root ──────────────────────────────────────────────────────────────

VAULT_ROOT = Path.home() / ".hermes" / "agent-workspace"

# Top-level folder descriptions (for human-friendly listing)
FOLDER_NOTES: Dict[str, str] = {
    "agents": "Agent definitions — each subfolder is one agent with agent.md",
    "shared": "Shared resources: tools, guides, APIs, references",
    "log": "Daily and checkpoint logs",
    "inbox": "Incoming / unsorted notes",
    "archive": "Archived / inactive content",
}

# Directories to exclude from listing
EXCLUDED_DIRS = {".obsidian", ".stfolder", ".git", "__pycache__", ".trash"}
EXCLUDED_FILES = {"AGENTS.md", "CLAUDE.md", ".cursorrules", ".DS_Store"}


# ── Frontmatter parser ─────────────────────────────────────────────────────

_RE_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def parse_frontmatter(filepath: Path) -> Dict[str, Any]:
    """Parse YAML frontmatter from a markdown file.

    Returns an empty dict if no frontmatter is found or the file is unreadable.
    Uses a minimal inline parser to avoid a PyYAML dependency.
    """
    try:
        text = filepath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}

    m = _RE_FRONTMATTER.match(text)
    if not m:
        return {}

    raw = m.group(1)
    return _parse_yaml_simple(raw)


def _parse_yaml_simple(raw: str) -> Dict[str, Any]:
    """Minimal YAML parser for frontmatter. Handles scalars, inline lists, and multi-line lists.

    This is deliberately simple — it covers the workspace convention format
    (string scalars, inline lists like [a, b, c], multi-line lists,
    flat key: value pairs) without pulling in a full YAML library.
    """
    result: Dict[str, Any] = {}
    current_key: Optional[str] = None
    current_list: List[str] = []

    def _flush_list() -> None:
        nonlocal current_key, current_list
        if current_key is not None:
            result[current_key] = current_list
            current_key = None
            current_list = []

    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # List item continuation: "- value" or "  - value"
        if stripped.startswith("- "):
            item = stripped[2:].strip().strip("'\"")
            if current_key is not None:
                current_list.append(item)
            # If no current key, this is a stray list item — skip
            continue

        # Flush previous multi-line list if starting a new key
        if current_key is not None:
            _flush_list()

        # key: value (single line)
        if ":" in stripped:
            key, _, val = stripped.partition(":")
            key = key.strip()
            val = val.strip()

            # Empty value — might be a multi-line list following
            if val == "" or val == "|" or val == ">":
                current_key = key
                current_list = []
                continue

            # Inline list: [a, b, c] or [a,b,c]
            if val.startswith("[") and val.endswith("]"):
                inner = val[1:-1]
                items = [s.strip().strip("'\"") for s in inner.split(",") if s.strip()]
                result[key] = items
            # Quoted string
            elif (val.startswith('"') and val.endswith('"')) or (
                val.startswith("'") and val.endswith("'")
            ):
                result[key] = val[1:-1]
            else:
                # Try number
                try:
                    if "." in val:
                        result[key] = float(val)
                    else:
                        result[key] = int(val)
                except ValueError:
                    result[key] = val

    # Flush any remaining list
    _flush_list()

    return result


# ── Helpers ─────────────────────────────────────────────────────────────────

def _list_dir(target: Path, *, vault_relative: str = "") -> Dict[str, Any]:
    """List folders and files in a directory, skipping excluded items."""
    folders: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []

    if not target.is_dir():
        return {"folders": folders, "files": files}

    for entry in sorted(target.iterdir()):
        name = entry.name
        rel_path = f"{vault_relative}/{name}" if vault_relative else name

        if entry.is_dir():
            if name in EXCLUDED_DIRS or name.startswith("."):
                continue
            note = FOLDER_NOTES.get(name, "")
            index_path = entry / "_index.md"
            rel_index = f"{rel_path}/_index.md"
            folders.append(
                {
                    "name": name,
                    "note": note,
                    "index": rel_index if index_path.exists() else None,
                }
            )
        elif entry.is_file():
            if name in EXCLUDED_FILES:
                continue
            stat = entry.stat()
            info: Dict[str, Any] = {
                "name": name,
                "path": rel_path,
                "size": stat.st_size,
            }
            # Parse frontmatter for .md files
            if name.endswith(".md"):
                fm = parse_frontmatter(entry)
                if fm:
                    info["frontmatter"] = fm
            files.append(info)

    return {"folders": folders, "files": files}


def _vault_relative_parts(md_file: Path) -> Tuple[str, ...]:
    """Return path parts relative to the vault root for exclusion checks."""
    try:
        return md_file.relative_to(VAULT_ROOT).parts
    except ValueError:
        return md_file.parts


def _find_guides() -> List[Dict[str, Any]]:
    """Find all notes tagged 'guide' by scanning frontmatter across the vault."""
    guides: List[Dict[str, Any]] = []
    for md_file in VAULT_ROOT.rglob("*.md"):
        # Skip excluded dirs (relative to vault root, not absolute path)
        parts = _vault_relative_parts(md_file)
        if any(p in EXCLUDED_DIRS or (p.startswith(".") and p != "..") for p in parts):
            continue
        fm = parse_frontmatter(md_file)
        tags = fm.get("tags", [])
        if isinstance(tags, list) and "guide" in tags:
            guides.append(
                {
                    "name": md_file.stem,
                    "path": str(md_file.relative_to(VAULT_ROOT)),
                    "frontmatter": fm,
                    "size": md_file.stat().st_size,
                }
            )
    return guides


def _list_projects() -> List[Dict[str, Any]]:
    """List all projects/ subfolders across all agents.

    Returns each project folder with any _index.md or build plans found.
    """
    projects: List[Dict[str, Any]] = []
    agents_dir = VAULT_ROOT / "agents"
    if not agents_dir.is_dir():
        return projects

    for agent_dir in sorted(agents_dir.iterdir()):
        if not agent_dir.is_dir() or agent_dir.name.startswith(".") or agent_dir.name.startswith("_"):
            continue
        proj_dir = agent_dir / "projects"
        if not proj_dir.is_dir():
            continue
        for entry in sorted(proj_dir.iterdir()):
            if entry.is_dir() and not entry.name.startswith("."):
                # Find key files in the project folder
                key_files: List[str] = []
                for f in sorted(entry.iterdir()):
                    if f.is_file() and f.suffix == ".md":
                        key_files.append(f.name)
                projects.append(
                    {
                        "name": entry.name,
                        "agent": agent_dir.name,
                        "path": str(entry.relative_to(VAULT_ROOT)),
                        "files": key_files,
                    }
                )
    return projects


def _list_tools() -> List[Dict[str, Any]]:
    """List shared/tools/ with descriptions from frontmatter."""
    tools_dir = VAULT_ROOT / "shared" / "tools"
    if not tools_dir.is_dir():
        return []

    tools: List[Dict[str, Any]] = []
    for md_file in sorted(tools_dir.glob("*.md")):
        if md_file.name.startswith("_"):
            continue
        fm = parse_frontmatter(md_file)
        tools.append(
            {
                "name": md_file.stem,
                "path": str(md_file.relative_to(VAULT_ROOT)),
                "frontmatter": fm,
                "size": md_file.stat().st_size,
            }
        )
    return tools


def _list_apis() -> List[Dict[str, Any]]:
    """List shared/apis/ with base URLs from frontmatter."""
    apis_dir = VAULT_ROOT / "shared" / "apis"
    if not apis_dir.is_dir():
        return []

    apis: List[Dict[str, Any]] = []
    for md_file in sorted(apis_dir.glob("*.md")):
        if md_file.name.startswith("_"):
            continue
        fm = parse_frontmatter(md_file)
        apis.append(
            {
                "name": md_file.stem,
                "path": str(md_file.relative_to(VAULT_ROOT)),
                "frontmatter": fm,
                "base_url": fm.get("base_url", fm.get("url", "")),
                "size": md_file.stat().st_size,
            }
        )
    return apis


def _parse_agent(agent_dir: Path) -> Optional[Dict[str, Any]]:
    """Parse an agent folder, reading agent.md frontmatter."""
    agent_md = agent_dir / "agent.md"
    if not agent_md.exists():
        return None

    fm = parse_frontmatter(agent_md)

    # Find latest checkpoint log
    log_dir = agent_dir / "log"
    last_active = ""
    checkpoint_count = 0
    if log_dir.is_dir():
        log_files = sorted(
            [f for f in log_dir.glob("*.md") if not f.name.startswith("_")],
            reverse=True,
        )
        if log_files:
            checkpoint_count = len(log_files)
            latest = log_files[0]
            try:
                mtime = datetime.fromtimestamp(latest.stat().st_mtime)
                last_active = mtime.strftime("%Y-%m-%d")
            except OSError:
                pass

    return {
        "name": agent_dir.name,
        "path": str(agent_md.relative_to(VAULT_ROOT)),
        "status": fm.get("status", "unknown"),
        "model": fm.get("model", ""),
        "provider": fm.get("provider", ""),
        "role": fm.get("role", ""),
        "tools": fm.get("tools", []),
        "capabilities": fm.get("capabilities", []),
        "created": fm.get("created", ""),
        "last_active": last_active,
        "checkpoint_count": checkpoint_count,
    }


def _list_agents() -> List[Dict[str, Any]]:
    """List all agents by parsing their agent.md files."""
    agents_dir = VAULT_ROOT / "agents"
    if not agents_dir.is_dir():
        return []

    agents: List[Dict[str, Any]] = []
    for entry in sorted(agents_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        parsed = _parse_agent(entry)
        if parsed:
            agents.append(parsed)

    return agents


# ── Main handler ────────────────────────────────────────────────────────────

def workspace_list(
    path: str = "",
    type: str = "all",
) -> str:
    """List vault contents with optional smart views.

    Args:
        path: Vault-relative path to list. Empty string = vault root.
        type: Smart view mode — "all", "agents", "projects", "guides", "tools", "apis".

    Returns:
        JSON string with folders, files, and type-specific sections.
    """
    # Validate type
    valid_types = {"all", "agents", "projects", "guides", "tools", "apis"}
    if type not in valid_types:
        return json.dumps(
            {
                "error": f"Invalid type '{type}'. Must be one of: {', '.join(sorted(valid_types))}",
                "valid_types": sorted(valid_types),
            },
            ensure_ascii=False,
        )

    # Resolve target path
    clean_path = path.lstrip("/")
    target = VAULT_ROOT / clean_path if clean_path else VAULT_ROOT

    if not target.exists():
        return json.dumps(
            {
                "error": f"Path not found: {clean_path or '(vault root)'}",
                "vault_root": str(VAULT_ROOT),
            },
            ensure_ascii=False,
        )

    result: Dict[str, Any] = {
        "path": clean_path,
        "type": type,
    }

    # Standard listing
    listing = _list_dir(target, vault_relative=clean_path)
    result["folders"] = listing["folders"]
    result["files"] = listing["files"]

    # Smart views — add when relevant
    if type in ("all", "agents"):
        result["agents"] = _list_agents()

    if type in ("all", "projects"):
        result["projects"] = _list_projects()

    if type in ("all", "guides"):
        result["guides"] = _find_guides()

    if type in ("all", "tools"):
        result["tools"] = _list_tools()

    if type in ("all", "apis"):
        result["apis"] = _list_apis()

    return json.dumps(result, ensure_ascii=False, default=str)


# ── Schema ──────────────────────────────────────────────────────────────────

WORKSPACE_LIST_SCHEMA = {
    "name": "workspace_list",
    "description": (
        "List contents of the Agent Workspace vault (~/.hermes/agent-workspace/) "
        "with optional smart views. Smart views parse agent.md frontmatter, "
        "discover projects, find guides by tag, and list tools/API references.\n\n"
        "Types:\n"
        '- "all" — Standard listing plus all smart views\n'
        '- "agents" — Parse each agent\'s agent.md (status, model, role, last active)\n'
        '- "projects" — List all projects/ subfolders across agents\n'
        '- "guides" — Find notes tagged "guide" across the vault\n'
        '- "tools" — List shared/tools/ with frontmatter descriptions\n'
        '- "apis" — List shared/apis/ with base URLs'
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path to list. Empty string = vault root. "
                    'Examples: "", "shared/tools", "agents/hermes"'
                ),
            },
            "type": {
                "type": "string",
                "enum": ["all", "agents", "projects", "guides", "tools", "apis"],
                "description": (
                    "Smart view mode. 'all' returns everything. Specific modes "
                    "return only that category plus the path listing."
                ),
            },
        },
        "required": [],
    },
}


# ── Registry ────────────────────────────────────────────────────────────────

def _check_requirements() -> bool:
    """Check that the vault exists."""
    return VAULT_ROOT.is_dir()


try:
    from wstools.registry import registry  # type: ignore[import-untyped]

    registry.register(
        name="workspace_list",
        toolset="workspace",
        schema=WORKSPACE_LIST_SCHEMA,
        handler=lambda args, **kw: workspace_list(
            path=args.get("path", ""),
            type=args.get("type", "all"),
        ),
        check_fn=_check_requirements,
        description="List Agent Workspace vault contents with smart views (agents, projects, guides, tools, APIs).",
        emoji="📂",
    )
except ImportError:
    # Running standalone (tests, manual invocation) — registry not available
    pass
