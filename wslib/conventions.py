"""Convention validation for the Agent Workspace vault.

Maps Obsidian tags to their expected vault directories and provides
validation functions that check whether a note's tags are consistent
with its file path.  All checks are advisory (warnings, not errors) —
there are legitimate edge cases where tags and paths intentionally
diverge (cross-referenced notes, meta-notes, temporary drafts in
``inbox/``).
"""

from typing import Dict, List, Optional, Set

# ---------------------------------------------------------------------------
# Core mapping: tag → expected directory prefix (trailing slash intentional
# — prevents substring false positives like "log" matching "blog-post").
# ---------------------------------------------------------------------------

TAG_DIRECTORY_MAP: Dict[str, str] = {
    "fact":    "knowledge/facts/",
    "guide":   "knowledge/guides/",
    "tool":    "shared/tools/",
    "api":     "shared/apis/",
    "project": "projects/",
    "log":     "log/",
    "agent":   "agents/",
    "handoff": "projects/",
}

# ---------------------------------------------------------------------------
# Derived constants
# ---------------------------------------------------------------------------

VALID_TAGS: Set[str] = set(TAG_DIRECTORY_MAP.keys())
"""All recognised tags that carry a directory convention."""


# ---------------------------------------------------------------------------
# Validation functions
# ---------------------------------------------------------------------------

def check_directory_conventions(
    path: str,
    frontmatter: dict,
) -> List[str]:
    """Return advisory warnings when a note's tags suggest a different directory.

    Compares each tag in *frontmatter* against ``TAG_DIRECTORY_MAP``.
    If a tag maps to an expected directory prefix that does **not**
    appear anywhere in *path*, a warning is generated.

    The trailing-slash convention on expected directories ensures that
    ``log/`` matches both ``log/2026-06-15.md`` and
    ``agents/hermes/log/2026-06-15.md`` but does **not** match
    ``projects/blog-post.md`` (because ``log/`` ≠ ``log``).

    Args:
        path: Vault-relative file path, e.g. ``"projects/my-note.md"``.
        frontmatter: Parsed YAML frontmatter dict with a ``"tags"`` key.

    Returns:
        Human-readable warning strings, one per mismatch.  Empty list
        means no convention issues were found.
    """
    warnings: List[str] = []

    if not path:
        return warnings

    tags = frontmatter.get("tags", [])
    if not tags:
        return warnings

    for tag in tags:
        expected = TAG_DIRECTORY_MAP.get(tag)
        if expected is None:
            continue  # unknown tag — not a violation
        if expected not in path:
            warnings.append(
                f"Tag '{tag}' suggests {expected}, but path is {path}"
            )

    return warnings


def check_agent_field(
    frontmatter: dict,
    current_agent: str,
) -> Optional[str]:
    """Return a warning if *frontmatter* claims a different agent.

    When a note written by agent "A" declares ``agent: B`` in its
    frontmatter, that is usually a copy-paste mistake or stale
    metadata.

    Args:
        frontmatter: Parsed YAML frontmatter dict.
        current_agent: The name of the agent performing the write
            (e.g. ``"hermes"``).

    Returns:
        A warning string if the ``agent`` field is present and
        mismatched; ``None`` otherwise (including when the field is
        absent — that is a separate ``tags``-missing validation).
    """
    claimed_agent = frontmatter.get("agent")
    if claimed_agent is not None and claimed_agent != current_agent:
        return (
            f"This note claims agent '{claimed_agent}' "
            f"but you are agent '{current_agent}'"
        )
    return None


def suggest_directory(
    tags: List[str],
    agent_name: Optional[str] = None,
) -> Optional[str]:
    """Suggest the best vault directory for a set of tags.

    Returns the expected directory for the **first** recognised tag.
    When *agent_name* is provided and the expected directory is
    agent-scoped (``knowledge/*``), the result is prefixed with
    ``agents/<agent_name>/``.

    Args:
        tags: Frontmatter tags, e.g. ``["fact", "python"]``.
        agent_name: Optional agent name for scoping.

    Returns:
        A directory path such as ``"knowledge/facts/"`` or
        ``"agents/hermes/knowledge/facts/"``, or ``None`` if no tag
        maps to a known directory.
    """
    for tag in tags:
        expected = TAG_DIRECTORY_MAP.get(tag)
        if expected is None:
            continue
        if expected.startswith("knowledge/") and agent_name:
            return f"agents/{agent_name}/{expected}"
        return expected
    return None


def is_path_consistent(path: str, frontmatter: dict) -> bool:
    """Return ``True`` when all tags agree with *path* (zero warnings)."""
    return len(check_directory_conventions(path, frontmatter)) == 0
