"""
lib/frontmatter.py — YAML frontmatter parse, validate, render.

Part of the Agent Workspace plugin for Hermes Agent.
Handles markdown files with YAML frontmatter delimited by ``---``.

Primary entry points:
    parse_frontmatter()    — Extract and parse YAML frontmatter from markdown text.
    validate_frontmatter() — Check that required fields (tags) are present and valid.
    render_frontmatter()   — Produce valid markdown with YAML frontmatter block.
    extract_and_validate() — Combined parse + validate, the main API for tools.
    has_frontmatter()      — Quick check whether text starts with a frontmatter block.
"""

import io
import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Regex to extract YAML frontmatter block.
# Matches: ^---\n<content>\n---\n
# Uses re.DOTALL so . matches newlines inside the YAML block.
# Non-greedy .*? stops at the first closing ---.
FRONTMATTER_RE = re.compile(r"^---[ \t]*\n(.*?)(?:\n)?---[ \t]*\n", re.DOTALL)

# Known valid tags from the Agent Workspace convention (shared/guides/agent-workspace-guide.md).
# Used for advisory warnings on unrecognised tags. This is not exhaustive — new tags may be
# added over time, so unrecognised tags are only a WARNING, never an ERROR.
KNOWN_TAGS: set[str] = {
    "agent",
    "guide",
    "fact",
    "project",
    "log",
    "tool",
    "api",
    "reference",
    "template",
    "handoff",
    "checkpoint",
    "daily",
    "vault",
    "conventions",
    "onboarding",
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def has_frontmatter(text: str) -> bool:
    """Return True if *text* begins with a YAML frontmatter block (``---``)."""
    return bool(FRONTMATTER_RE.match(text))


def parse_frontmatter(
    text: str,
) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """Parse YAML frontmatter from markdown text.

    Args:
        text: Full markdown content, potentially starting with ``---\\n...\\n---``.

    Returns:
        A 3-tuple ``(frontmatter, body, errors)``:

        * *frontmatter* — parsed YAML as a dict, or ``None`` when no
          frontmatter block exists or the YAML is malformed.
        * *body* — the markdown text after the frontmatter block (the full
          *text* when there is no frontmatter).  Leading / trailing whitespace
          is stripped from the body.
        * *errors* — list of human-readable error strings (empty on success).
    """
    errors: List[str] = []

    # Normalise Windows / legacy Mac line-endings to Unix before parsing.
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    m = FRONTMATTER_RE.match(text)

    if not m:
        # No frontmatter block — return full text as body.
        return None, text.strip(), errors

    raw_yaml = m.group(1)
    body = text[m.end() :].strip()

    # Empty frontmatter block (``---\\n---``) is valid — return empty dict.
    if not raw_yaml.strip():
        return {}, body, errors

    try:
        fm = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        errors.append(f"YAML parse error: {_format_yaml_error(exc)}")
        return None, body, errors

    # yaml.safe_load may return None for an empty document or a scalar.
    if fm is None:
        return {}, body, errors
    if not isinstance(fm, dict):
        errors.append(
            f"Frontmatter must be a YAML mapping, got {type(fm).__name__}"
        )
        return None, body, errors

    return fm, body, errors


def validate_frontmatter(frontmatter: Dict[str, Any]) -> Dict[str, Any]:
    """Validate frontmatter against Agent Workspace conventions.

    **Required field:** ``tags`` — must be present and be a non-empty list of
    strings.

    Args:
        frontmatter: Parsed YAML frontmatter dict.

    Returns:
        ``{"valid": bool, "errors": [...], "warnings": [...]}``.
        *errors* are hard failures (the frontmatter should be rejected).
        *warnings* are advisory (note can still be written).
    """
    errors: List[str] = []
    warnings: List[str] = []

    # -- tags ---------------------------------------------------------------
    tags = frontmatter.get("tags")

    if tags is None:
        errors.append("Frontmatter must include a 'tags' field")
    elif not isinstance(tags, list):
        errors.append(
            f"'tags' must be a list, got {type(tags).__name__}"
        )
    elif len(tags) == 0:
        errors.append("'tags' list is empty — at least one tag is required")
    else:
        # Warn on non-string tag items.
        for i, tag in enumerate(tags):
            if not isinstance(tag, str):
                warnings.append(
                    f"tags[{i}] is {type(tag).__name__}, expected str"
                )

        # Warn on unrecognised tags (advisory only).
        for tag in tags:
            if isinstance(tag, str) and tag not in KNOWN_TAGS:
                warnings.append(
                    f"Unrecognised tag '{tag}' — consider adding to the "
                    f"known-tag registry if it is intentional"
                )

    valid = len(errors) == 0
    return {"valid": valid, "errors": errors, "warnings": warnings}


def render_frontmatter(
    frontmatter: Dict[str, Any],
    body: str = "",
) -> str:
    """Render a frontmatter dict and body into a valid markdown string.

    Uses ``yaml.safe_dump`` with ``sort_keys=False`` to preserve insertion
    order (Python 3.7+ dicts are ordered).

    Args:
        frontmatter: Dict of frontmatter key-value pairs.
        body: Markdown body content.  Empty by default.

    Returns:
        Full markdown string with ``---``-delimited YAML frontmatter.
    """
    buf = io.StringIO()
    buf.write("---\n")
    yaml.safe_dump(
        frontmatter,
        buf,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        explicit_end=False,
        width=4096,  # prevent line-wrapping of long values
    )
    buf.write("---\n")
    if body:
        buf.write(body)
        if not body.endswith("\n"):
            buf.write("\n")
    return buf.getvalue()


def extract_and_validate(text: str) -> Dict[str, Any]:
    """Combined parse + validate — the primary entry point for tool handlers.

    Args:
        text: Full markdown content.

    Returns:
        ``{
            "frontmatter": dict | None,
            "body": str,
            "valid": bool,
            "errors": [...],
            "warnings": [...],
            "has_frontmatter": bool,
        }``
    """
    fm, body, parse_errors = parse_frontmatter(text)

    result: Dict[str, Any] = {
        "frontmatter": fm,
        "body": body,
        "has_frontmatter": fm is not None or bool(parse_errors),
        "valid": len(parse_errors) == 0,
        "errors": list(parse_errors),
        "warnings": [],
    }

    # If we got a dict out, validate its fields.
    if fm is not None:
        v = validate_frontmatter(fm)
        result["valid"] = v["valid"] and len(parse_errors) == 0
        result["errors"].extend(v["errors"])
        result["warnings"].extend(v["warnings"])

    return result


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _format_yaml_error(exc: yaml.YAMLError) -> str:
    """Format a PyYAML exception into a compact one-line message."""
    # PyYAML errors often have multi-line ``problem`` / ``context`` attributes.
    if hasattr(exc, "problem") and exc.problem:
        msg = str(exc.problem).split("\n")[0].strip()
    else:
        msg = str(exc).split("\n")[0].strip()
    # Include line/column info when available.
    if hasattr(exc, "problem_mark") and exc.problem_mark:
        mark = exc.problem_mark
        msg = f"line {mark.line + 1}, col {mark.column + 1}: {msg}"
    return msg
