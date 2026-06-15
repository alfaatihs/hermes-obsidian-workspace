"""
lib/agentsmd.py — AGENTS.md placeholder resolution.

Resolves ``{agent_name}`` and other placeholders in AGENTS.md files.
Supports two resolution paths:

1. **Pre-resolve** — when the Hermes profile name matches an agent folder
   in the vault (e.g. profile "hermes" → ``agents/hermes/`` exists), the
   placeholder is resolved immediately before injection.

2. **Lazy resolve** — when the profile does NOT match, the agent name is
   resolved on the first ``workspace_read`` of its ``agent.md``. The
   extracted name is cached for subsequent use.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# All known placeholders in AGENTS.md templates
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")

# Supported placeholder keys
SUPPORTED_PLACEHOLDERS: set[str] = {
    "agent_name",
}

# Cached agent name (set by pre-resolve or lazy-resolve)
_resolved_agent_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Resolution logic
# ---------------------------------------------------------------------------

def resolve(content: str, agent_name: str) -> str:
    """Replace all supported placeholders in *content*.

    Args:
        content: The AGENTS.md (or other) content with ``{agent_name}`` etc.
        agent_name: The resolved agent name to substitute.

    Returns:
        Content with placeholders replaced.
    """
    replacements = {
        "agent_name": agent_name,
    }
    return PLACEHOLDER_RE.sub(
        lambda m: replacements.get(m.group(1), m.group(0)),
        content,
    )


def has_unresolved_placeholders(content: str) -> bool:
    """Return ``True`` if *content* contains any supported placeholders."""
    if not content:
        return False
    for key in SUPPORTED_PLACEHOLDERS:
        if f"{{{key}}}" in content:
            return True
    return False


# ---------------------------------------------------------------------------
# Profile → agent folder matching
# ---------------------------------------------------------------------------

def match_profile_to_agent(
    vault_root: Path,
    profile_name: str,
) -> Optional[str]:
    """Check whether *profile_name* matches an agent folder in the vault.

    Returns the matched agent name (which equals *profile_name* on success),
    or ``None`` if no folder exists.
    """
    if not profile_name:
        return None
    agent_dir = vault_root / "agents" / profile_name
    agent_file = agent_dir / "agent.md"
    if agent_file.is_file():
        return profile_name
    return None


def pre_resolve(
    content: str,
    vault_root: Path,
    profile_name: Optional[str] = None,
) -> str:
    """Attempt to pre-resolve ``{agent_name}`` from the profile.

    Args:
        content: AGENTS.md content possibly containing ``{agent_name}``.
        vault_root: Absolute path to the vault root.
        profile_name: Hermes profile name (defaults to ``HERMES_PROFILE`` env).

    Returns:
        Content with placeholders resolved if the profile matched,
        or the original content if no match was found.
    """
    global _resolved_agent_name

    if profile_name is None:
        profile_name = os.environ.get("HERMES_PROFILE", "default")

    agent_name = match_profile_to_agent(vault_root, profile_name)
    if agent_name is not None:
        _resolved_agent_name = agent_name
        return resolve(content, agent_name)
    return content


# ---------------------------------------------------------------------------
# Lazy resolution (triggered by workspace_read)
# ---------------------------------------------------------------------------

def get_cached_agent_name() -> Optional[str]:
    """Return the cached resolved agent name, or ``None``."""
    return _resolved_agent_name


def cache_agent_name(agent_name: str) -> None:
    """Cache the agent name for subsequent placeholder resolution.

    Called by ``workspace_read`` when it reads an ``agent.md`` and
    successfully extracts the ``name`` frontmatter field.
    """
    global _resolved_agent_name
    _resolved_agent_name = agent_name


def try_resolve(
    content: str,
    vault_root: Optional[Path] = None,
    profile_name: Optional[str] = None,
) -> str:
    """Best-effort resolution of all placeholders.

    Resolution order:
    1. Use cached agent name (from prior pre-resolve or lazy resolve).
    2. Try profile → agent folder match.
    3. Return content as-is if nothing matched.

    Args:
        content: Content with possible placeholders.
        vault_root: Vault root path (required for pre-resolve attempt).
        profile_name: Profile name for pre-resolve (defaults to env).

    Returns:
        Resolved content, or original if no resolution possible.
    """
    if not has_unresolved_placeholders(content):
        return content

    # Check cache first
    cached = get_cached_agent_name()
    if cached is not None:
        return resolve(content, cached)

    # Try profile match
    if vault_root is not None:
        if profile_name is None:
            profile_name = os.environ.get("HERMES_PROFILE", "default")
        agent_name = match_profile_to_agent(vault_root, profile_name)
        if agent_name is not None:
            cache_agent_name(agent_name)
            return resolve(content, agent_name)

    return content


# ---------------------------------------------------------------------------
# Agent name extraction from agent.md frontmatter
# ---------------------------------------------------------------------------

def extract_agent_name_from_frontmatter(frontmatter: Optional[dict]) -> Optional[str]:
    """Extract the agent name from an agent.md frontmatter dict.

    Looks for the ``name`` field in the frontmatter. Returns the
    string value, or ``None`` if the field is missing or empty,
    or if *frontmatter* itself is ``None``.
    """
    if frontmatter is None:
        return None
    name = frontmatter.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def is_agent_md_path(vault_rel_path: str) -> bool:
    """Return ``True`` if *vault_rel_path* looks like an agent.md file.

    Matches paths like ``agents/hermes/agent.md`` or
    ``agents/hermes/agent`` (without .md).
    """
    clean = vault_rel_path.strip("/").rstrip(".md")
    parts = clean.split("/")
    # Must be: agents/<name>/agent
    return (
        len(parts) >= 3
        and parts[0] == "agents"
        and parts[-1] == "agent"
        and parts[-2] not in ("_template", "_index")
    )
