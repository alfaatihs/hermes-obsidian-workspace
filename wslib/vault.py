"""lib/vault.py — Core vault operations

Path resolution, safety checks, read/write primitives for the Agent Workspace
vault. All paths are validated to be within the vault root; ``../`` escape
attempts are rejected; writes to ``.obsidian/`` and other protected
directories are blocked.

Design
------

Every function that touches the filesystem takes an explicit ``vault_root``
parameter (a resolved :class:`pathlib.Path`).  This keeps the module pure —
callers (tool handlers) are responsible for resolving the vault root once and
passing it in.  A helper :func:`get_vault_root` handles the resolution from
config, env, or default.

Functions return dicts with a consistent shape: ``path``, ``abs_path``,
``error`` (None on success), plus operation-specific fields.  No exceptions
are raised for normal error conditions (missing files, bad frontmatter) —
they're surfaced in the returned dict.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_VAULT_ROOT = Path.home() / ".hermes" / "agent-workspace"

PROTECTED_DIRS: tuple[str, ...] = (
    ".obsidian",
    ".git",
    ".stfolder",
    ".stversions",
    ".trash",
)

# ---------------------------------------------------------------------------
# Vault root resolution
# ---------------------------------------------------------------------------


def get_vault_root(config: Optional[Dict[str, Any]] = None) -> Path:
    """Resolve the vault root path.

    Resolution order:
      1. ``config["vault_root"]`` if provided
      2. ``HERMES_WORKSPACE_VAULT`` environment variable
      3. ``~/.hermes/agent-workspace`` (default)
    """
    if config and "vault_root" in config:
        return Path(config["vault_root"]).expanduser().resolve()
    env_root = os.environ.get("HERMES_WORKSPACE_VAULT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return DEFAULT_VAULT_ROOT.expanduser().resolve()


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------


def is_within_vault(vault_root: Path, path: Path) -> bool:
    """Return True if *path* is inside *vault_root*.

    Uses ``Path.relative_to()`` so symlink-chasing is handled by resolving
    both sides first.
    """
    try:
        path.resolve().relative_to(vault_root.resolve())
        return True
    except ValueError:
        return False


def _has_escape_attempt(rel_path: str) -> bool:
    """Return True if *rel_path* contains ``..`` components."""
    return ".." in Path(rel_path).parts


def is_protected_path(rel_path: str) -> bool:
    """Return True if *rel_path* targets a protected directory.

    Protected directories include ``.obsidian``, ``.git``, ``.stfolder``,
    ``.trash``, etc.  Writes to these are rejected unconditionally.
    """
    parts = Path(rel_path.strip("/")).parts
    if not parts:
        return False
    return parts[0] in PROTECTED_DIRS


# ---------------------------------------------------------------------------
# Path resolution + combined validation
# ---------------------------------------------------------------------------


def resolve_path(vault_root: Path, rel_path: str) -> Path:
    """Resolve a vault-relative path to an absolute path.

    Validates that the resolved path stays inside *vault_root*.  Rejects
    explicit ``../`` before touching the filesystem.

    Args:
        vault_root: Absolute path to the vault root.
        rel_path: Vault-relative path (e.g. ``agents/hermes/agent.md``).

    Returns:
        Resolved absolute path.

    Raises:
        ValueError: If the path escapes the vault root.
    """
    rel_path = rel_path.strip("/")

    if _has_escape_attempt(rel_path):
        raise ValueError(f"Path contains '..' escape attempt: {rel_path!r}")

    if rel_path == "":
        raise ValueError("Path is empty")

    vault_root = vault_root.resolve()
    abs_path = (vault_root / rel_path).resolve()

    if not is_within_vault(vault_root, abs_path):
        raise ValueError(
            f"Path escapes vault root: {rel_path!r} resolves to "
            f"{abs_path}, which is outside {vault_root}"
        )

    return abs_path


def validate_path(
    vault_root: Path,
    rel_path: str,
    *,
    allow_protected: bool = False,
) -> Tuple[Path, list[str]]:
    """Full validation: resolve, check containment, check protected dirs.

    Args:
        vault_root: Absolute vault root path.
        rel_path: Vault-relative path.
        allow_protected: If True, allow paths under ``.obsidian/`` etc.

    Returns:
        ``(resolved_abs_path, errors)``.  *errors* is a list of human-readable
        strings; when it's non-empty the returned path is a ``Path()`` stub.
    """
    errors: list[str] = []

    if not rel_path or not rel_path.strip("/"):
        errors.append("Path is empty")
        return Path(), errors

    if not allow_protected and is_protected_path(rel_path):
        errors.append(
            f"Path targets a protected directory: {rel_path!r}. "
            f"Protected: {list(PROTECTED_DIRS)}"
        )

    # Basic sanity: reject null bytes (they break everything)
    if "\0" in rel_path:
        errors.append("Path contains null bytes")
        return Path(), errors

    # If we already have errors that would block the operation, stop here
    if errors:
        return Path(), errors

    try:
        abs_path = resolve_path(vault_root, rel_path)
    except ValueError as exc:
        errors.append(str(exc))
        return Path(), errors

    return abs_path, errors


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def read_vault_file(
    vault_root: Path,
    rel_path: str,
    *,
    parse_frontmatter: bool = True,
    max_chars: Optional[int] = 8000,
) -> Dict[str, Any]:
    """Read a file from the vault.

    Args:
        vault_root: Absolute vault root path.
        rel_path: Vault-relative path.
        parse_frontmatter: If True, extract YAML frontmatter.
        max_chars: Max characters returned in ``body`` (None = unlimited).

    Returns:
        Dict with keys ``path``, ``abs_path``, ``frontmatter``, ``body``,
        ``total_chars``, ``total_lines``, ``truncated``, ``exists``, ``error``.
    """
    result: Dict[str, Any] = {
        "path": rel_path.strip("/"),
        "abs_path": "",
        "frontmatter": {},
        "body": "",
        "total_chars": 0,
        "total_lines": 0,
        "truncated": False,
        "exists": False,
        "error": None,
    }

    abs_path, errors = validate_path(vault_root, rel_path, allow_protected=True)
    if errors:
        result["error"] = "; ".join(errors)
        return result

    result["abs_path"] = str(abs_path)

    if not abs_path.is_file():
        result["error"] = f"File not found: {rel_path}"
        return result

    try:
        raw = abs_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        result["error"] = "File is not valid UTF-8 text"
        return result
    except OSError as exc:
        result["error"] = f"Could not read file: {exc}"
        return result

    result["exists"] = True

    if parse_frontmatter:
        frontmatter, body = _parse_frontmatter(raw)
        result["frontmatter"] = frontmatter
    else:
        body = raw

    result["total_chars"] = len(body)
    result["total_lines"] = body.count("\n") + (1 if body and not body.endswith("\n") else 0)

    if max_chars is not None and len(body) > max_chars:
        result["body"] = body[:max_chars]
        result["truncated"] = True
    else:
        result["body"] = body

    return result


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def write_vault_file(
    vault_root: Path,
    rel_path: str,
    content: str,
    *,
    mode: str = "overwrite",
    dry_run: bool = False,
    allow_shared_write: bool = False,
) -> Dict[str, Any]:
    """Write a file to the vault.

    Validates the path, checks ``shared/`` gate, and validates frontmatter
    before touching the file.  Creates parent directories automatically.

    Args:
        vault_root: Absolute vault root path.
        rel_path: Vault-relative path.
        content: Full markdown content (including YAML frontmatter).
        mode: ``"overwrite"`` (default) or ``"append"``.
        dry_run: If True, validate but don't write.
        allow_shared_write: If True, allow writes to ``shared/``.

    Returns:
        Dict with keys ``path``, ``abs_path``, ``written``, ``bytes``,
        ``dry_run``, ``mode``, ``validation`` (``{valid, errors, warnings}``).
    """
    result: Dict[str, Any] = {
        "path": rel_path.strip("/"),
        "abs_path": "",
        "written": False,
        "bytes": 0,
        "dry_run": dry_run,
        "mode": mode,
        "validation": {
            "valid": False,
            "errors": [],
            "warnings": [],
        },
    }

    # --- path validation ----------------------------------------------------
    abs_path, path_errors = validate_path(vault_root, rel_path, allow_protected=False)
    result["validation"]["errors"].extend(path_errors)
    if path_errors:
        return result

    result["abs_path"] = str(abs_path)

    # --- shared/ write gate -------------------------------------------------
    if not allow_shared_write:
        parts = Path(rel_path.strip("/")).parts
        if parts and parts[0] == "shared":
            result["validation"]["errors"].append(
                "Writing to shared/ requires allow_shared_write=True"
            )
            return result

    # --- frontmatter validation ---------------------------------------------
    fm_warnings = _validate_frontmatter(content)
    result["validation"]["warnings"].extend(fm_warnings)

    result["validation"]["valid"] = len(result["validation"]["errors"]) == 0

    if dry_run or not result["validation"]["valid"]:
        return result

    # --- actual write -------------------------------------------------------
    try:
        abs_path.parent.mkdir(parents=True, exist_ok=True)

        if mode == "append" and abs_path.exists():
            existing = abs_path.read_text(encoding="utf-8")
            combined = existing.rstrip("\n") + "\n\n" + content.lstrip("\n")
            abs_path.write_text(combined, encoding="utf-8")
        else:
            abs_path.write_text(content, encoding="utf-8")

        result["written"] = True
        result["bytes"] = abs_path.stat().st_size
    except OSError as exc:
        result["validation"]["errors"].append(f"Write failed: {exc}")
        result["validation"]["valid"] = False

    return result


# ---------------------------------------------------------------------------
# Frontmatter helpers (private — lib/frontmatter.py will expand these)
# ---------------------------------------------------------------------------


def _parse_frontmatter(raw: str) -> Tuple[dict, str]:
    """Parse YAML frontmatter from markdown content.

    Expects ``---`` delimiters at the very start of the file.

    Returns:
        ``(frontmatter_dict, body_without_frontmatter)``
    """
    if not raw.startswith("---"):
        return {}, raw

    end_idx = raw.find("---", 3)
    if end_idx == -1:
        return {}, raw

    fm_text = raw[3:end_idx].strip()
    body = raw[end_idx + 3 :].lstrip("\n")

    if not fm_text:
        return {}, body

    try:
        frontmatter = yaml.safe_load(fm_text)
        if not isinstance(frontmatter, dict):
            return {}, body
        return frontmatter, body
    except yaml.YAMLError:
        return {}, body


def _validate_frontmatter(content: str) -> list[str]:
    """Return a list of human-readable warnings about frontmatter quality."""
    warnings: list[str] = []

    if not content.startswith("---"):
        warnings.append("Content does not start with YAML frontmatter (---)")
        return warnings

    end_idx = content.find("---", 3)
    if end_idx == -1:
        warnings.append("Frontmatter opening --- has no closing ---")
        return warnings

    fm_text = content[3:end_idx].strip()

    if not fm_text:
        warnings.append("Frontmatter is empty")
        return warnings

    try:
        fm = yaml.safe_load(fm_text)
        if not isinstance(fm, dict):
            warnings.append("Frontmatter is not a YAML mapping")
            return warnings
    except yaml.YAMLError as exc:
        warnings.append(f"Frontmatter YAML is invalid: {exc}")
        return warnings

    # Required: tags field
    if "tags" not in fm:
        warnings.append("Frontmatter must include a 'tags' field")
    elif not isinstance(fm["tags"], list):
        warnings.append("Frontmatter 'tags' must be a list")

    # Recommended: date or created
    if not any(k in fm for k in ("date", "created")):
        warnings.append("Consider adding a 'date' or 'created' field")

    return warnings
