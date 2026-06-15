#!/usr/bin/env python3
"""
workspace_write tool — Create or update a note in the Agent Workspace vault.

Validates frontmatter conventions on every write:
  - REJECT missing ``tags`` field in frontmatter
  - REJECT path escapes (outside vault root)
  - REJECT writes to ``.obsidian/``
  - WARN on tag→directory mismatch (e.g. ``tags: [fact]`` in ``projects/``)
  - WARN on missing ``created`` or ``date`` field
  - WARN on non-``.md`` file extension
  - WARN when frontmatter ``agent`` field doesn't match current agent

Auto-maintenance:
  - Creates parent directories automatically
  - Creates ``_index.md`` stub when writing into a previously empty folder
  - Validates YAML frontmatter syntax before touching the filesystem

Spec: §3.2 of the Agent Workspace Plugin build plan.
"""

import json
import os
import re
import yaml
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Imports from sibling lib/ modules — assembled by the Phase 1 test harness.
# Each module is written by a sibling kanban task.
# ---------------------------------------------------------------------------
from wslib.vault import (
    get_vault_root,
)
from wslib import (
    resolve_vault_path,
    ensure_dir,
    is_safe_path,
    vault_root,
)
from wslib.frontmatter import (
    parse_frontmatter,
    render_frontmatter,
    validate_frontmatter,
)
from wslib.conventions import (
    TAG_DIRECTORY_MAP,
    check_directory_conventions,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
VALID_PATH_RE = re.compile(r"^[a-zA-Z0-9_\-/. ()@]+$")
INVALID_CHARS_RE = re.compile(r"[^a-zA-Z0-9_\-/. ()@]")
OBSIDIAN_DIR = ".obsidian"
INDEX_FILENAME = "_index.md"

# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _validate_path(path_str: str) -> list[str]:
    """Return a list of error messages for an invalid path.  Empty list = ok."""
    errors = []

    # Resolve the path — catch ValueError from escape attempts (../)
    try:
        resolved = resolve_vault_path(path_str)
    except ValueError as e:
        errors.append(str(e))
        return errors

    vr = str(vault_root.resolve())

    # Resolve symlinks and normalize so ../ escapes are caught
    try:
        abs_path = resolved.resolve()
    except (OSError, RuntimeError):
        errors.append(f"Path '{path_str}' cannot be resolved")
        return errors

    if not str(abs_path).startswith(vr + os.sep) and str(abs_path) != vr:
        errors.append(
            f"Path '{path_str}' escapes vault root ({vr}). "
            f"Parent-directory escapes (../) are not allowed."
        )
        return errors  # bail early — no point checking chars if it escapes

    # Check for .obsidian/ protection
    rel = abs_path.relative_to(vr)
    parts = rel.parts
    if OBSIDIAN_DIR in parts:
        errors.append(
            f"Path '{path_str}' targets .obsidian/ directory. "
            f"Writes to .obsidian/ are never allowed."
        )

    if not VALID_PATH_RE.match(path_str):
        invalid = "".join(sorted(set(INVALID_CHARS_RE.findall(path_str))))
        errors.append(
            f"Path '{path_str}' contains invalid characters: {invalid}"
        )

    return errors


def _check_extension(path_str: str) -> list[str]:
    """Warn if the file does not have a .md extension."""
    if not path_str.endswith(".md"):
        return [f"Non-.md file '{path_str}' — intentional?"]
    return []


def _check_stale_date(frontmatter: dict) -> list[str]:
    """Warn if neither 'created' nor 'date' is present."""
    if "created" not in frontmatter and "date" not in frontmatter:
        return ["Consider adding a 'created' date field to the frontmatter."]
    return []


def _check_agent_field(frontmatter: dict) -> list[str]:
    """Warn if frontmatter agent field doesn't match the current agent."""
    agent_in_fm = frontmatter.get("agent")
    current_agent = os.environ.get("HERMES_KANBAN_TASK", os.environ.get("HERMES_PROFILE", ""))
    if agent_in_fm and current_agent and agent_in_fm != current_agent:
        return [f"This note claims agent '{agent_in_fm}' but current agent is '{current_agent}'."]
    return []


# ---------------------------------------------------------------------------
# _index.md stub generation
# ---------------------------------------------------------------------------

def _create_index_stub(dir_path: Path) -> bool:
    """Create a _index.md stub in *dir_path* if it's empty.  Returns True if created."""
    index_path = dir_path / INDEX_FILENAME
    if index_path.exists():
        return False

    # Only create stub if the directory has no .md files
    has_md_files = any(f.suffix == ".md" for f in dir_path.iterdir()) if dir_path.exists() else False
    if has_md_files and dir_path.exists():
        # Already has content files — no stub needed (and don't stomp an existing index)
        return False

    ensure_dir(dir_path)

    # Derive a friendly title from the folder name
    folder_name = dir_path.name
    title = folder_name.replace("-", " ").replace("_", " ").title()

    stub = (
        f"---\n"
        f"tags: [index]\n"
        f"created: {datetime.now(timezone.utc).strftime('%Y-%m-%d')}\n"
        f"---\n"
        f"\n"
        f"# {title}\n"
    )
    index_path.write_text(stub, encoding="utf-8")
    return True


def _ensure_parent_index_stubs(path_str: str):
    """Walk upward from *path_str*'s parent directories, creating _index.md
    stubs for any that are empty.  Skips the vault root itself."""
    vr = vault_root
    resolved = resolve_vault_path(path_str)
    parent = resolved.parent

    # Collect ancestors from deepest to shallow (exclusive of vault root)
    ancestors = []
    p = parent
    while p != vr and p != vr.parent:
        ancestors.append(p)
        p = p.parent
    # Process root→deep so parents exist before children
    ancestors.reverse()

    index_updates = []
    for d in ancestors:
        if not d.exists():
            ensure_dir(d)
        if _create_index_stub(d):
            try:
                rel = d.relative_to(vr)
                index_updates.append(str(rel))
            except ValueError:
                pass

    return index_updates


# ---------------------------------------------------------------------------
# shared/ write gating
# ---------------------------------------------------------------------------

def _is_shared_write(path_str: str) -> bool:
    """Return True if *path_str* targets the shared/ directory."""
    resolved = resolve_vault_path(path_str)
    try:
        rel = resolved.relative_to(vault_root)
    except ValueError:
        return False
    return rel.parts[0] == "shared" if rel.parts else False


# ---------------------------------------------------------------------------
# Main handler
# ---------------------------------------------------------------------------

def workspace_write_handler(args: dict, **kwargs) -> str:
    """Create or update a note with convention validation.

    Tool parameters (from schema):
        path (str):     Vault-relative path, e.g. "agents/hermes/knowledge/facts/api-quirk.md"
        content (str):  Full markdown content including YAML frontmatter
        mode (str):     "overwrite" (default) or "append"
        dry_run (bool): Validate without writing (default False)

    Returns JSON with keys:
        path, written, bytes, validation (errors, warnings),
        index_updates, dry_run
    """
    path_str = args.get("path", "")
    content = args.get("content", "")
    mode = args.get("mode", "overwrite")
    dry_run = args.get("dry_run", False)

    errors: list[str] = []
    warnings: list[str] = []
    index_updates: list[str] = []

    # --- 0. Sanity checks ---------------------------------------------------
    if not path_str:
        return json.dumps({"error": "Missing required parameter: path"})
    if not content:
        return json.dumps({"error": "Missing required parameter: content"})

    # --- 1. Path validation -------------------------------------------------
    path_errors = _validate_path(path_str)
    errors.extend(path_errors)
    if path_errors:
        # If the path escapes the vault, stop — don't parse content or touch disk
        return json.dumps({
            "path": path_str,
            "written": False,
            "validation": {"valid": False, "errors": errors, "warnings": warnings},
            "dry_run": dry_run,
            "index_updates": index_updates,
        })

    warnings.extend(_check_extension(path_str))

    # --- 2. Frontmatter parsing & validation --------------------------------
    try:
        fm_result = parse_frontmatter(content)
        if isinstance(fm_result, tuple) and len(fm_result) == 3:
            frontmatter, body, parse_errors = fm_result
            if parse_errors:
                errors.append(f"YAML frontmatter syntax error: {'; '.join(parse_errors)}")
                return json.dumps({
                    "path": path_str,
                    "written": False,
                    "validation": {"valid": False, "errors": errors, "warnings": warnings},
                    "dry_run": dry_run,
                    "index_updates": index_updates,
                })
        else:
            frontmatter, body = fm_result
    except yaml.YAMLError as e:
        errors.append(f"YAML frontmatter syntax error: {e}")
        return json.dumps({
            "path": path_str,
            "written": False,
            "validation": {"valid": False, "errors": errors, "warnings": warnings},
            "dry_run": dry_run,
            "index_updates": index_updates,
        })

    # --- 2a. Missing tags → ERROR -------------------------------------------
    if not frontmatter.get("tags"):
        errors.append("Frontmatter must include a 'tags' field.")

    # --- 2b. Validate frontmatter structure ---------------------------------
    fm_validation = validate_frontmatter(frontmatter)
    errors.extend(fm_validation.get("errors", []))
    warnings.extend(fm_validation.get("warnings", []))

    # --- 2c. Missing date → WARN --------------------------------------------
    warnings.extend(_check_stale_date(frontmatter))

    # --- 2d. Agent field mismatch → WARN ------------------------------------
    warnings.extend(_check_agent_field(frontmatter))

    # --- 2e. Tag→directory convention check → WARN --------------------------
    dir_warnings = check_directory_conventions(path_str, frontmatter)
    warnings.extend(dir_warnings)

    # --- 2f. Shared/ write gating (configurable) ----------------------------
    if _is_shared_write(path_str):
        allow_shared = os.environ.get(
            "HERMES_WORKSPACE_ALLOW_SHARED_WRITE", ""
        ).lower() in ("1", "true", "yes")
        if not allow_shared:
            errors.append(
                "Writing to shared/ requires allow_shared_write=True. "
                "Set HERMES_WORKSPACE_ALLOW_SHARED_WRITE=1 to enable."
            )

    # --- 3. Stop on errors (before touching disk) ---------------------------
    if errors:
        return json.dumps({
            "path": path_str,
            "written": False,
            "validation": {
                "valid": False,
                "errors": errors,
                "warnings": warnings,
            },
            "dry_run": dry_run,
            "index_updates": index_updates,
        })

    # --- 4. Dry run — return validation without writing  --------------------
    if dry_run:
        return json.dumps({
            "path": path_str,
            "written": False,
            "validation": {
                "valid": True,
                "errors": [],
                "warnings": warnings,
            },
            "dry_run": True,
            "index_updates": index_updates,
        })

    # --- 5. Prepare the output file -----------------------------------------
    resolved = resolve_vault_path(path_str)
    ensure_dir(resolved.parent)

    # --- 5a. Auto-create _index.md stubs in any empty ancestor dirs ---------
    index_updates = _ensure_parent_index_stubs(path_str)

    # --- 6. Write (overwrite or append) -------------------------------------
    if mode == "append":
        if resolved.exists():
            existing = resolved.read_text(encoding="utf-8")
            write_content = existing.rstrip("\n") + "\n\n" + content.lstrip("\n")
        else:
            write_content = content
    else:
        write_content = content

    try:
        resolved.write_text(write_content, encoding="utf-8")
    except OSError as e:
        return json.dumps({
            "path": path_str,
            "written": False,
            "error": f"Failed to write file: {e}",
            "validation": {"valid": True, "errors": [], "warnings": warnings},
        })

    file_bytes = len(write_content.encode("utf-8"))

    return json.dumps({
        "path": path_str,
        "written": True,
        "bytes": file_bytes,
        "validation": {
            "valid": True,
            "errors": [],
            "warnings": warnings,
        },
        "index_updated": bool(index_updates),
        "index_updates": index_updates,
        "mode": mode,
    })


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

WORKSPACE_WRITE_SCHEMA = {
    "name": "workspace_write",
    "description": (
        "Create or update a note in the Agent Workspace vault. "
        "Validates frontmatter conventions on every write: rejects missing "
        "'tags', rejects path escapes, warns on tag→directory mismatches. "
        "Auto-creates parent directories and _index.md stubs in empty folders. "
        "Use dry_run=True to validate without writing."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Vault-relative path, e.g. 'agents/hermes/knowledge/facts/api-quirk.md'. "
                    "Must be within the vault root. Supports .md extension."
                ),
            },
            "content": {
                "type": "string",
                "description": (
                    "Full markdown content including YAML frontmatter. "
                    "Frontmatter must have a 'tags' field at minimum."
                ),
            },
            "mode": {
                "type": "string",
                "enum": ["overwrite", "append"],
                "default": "overwrite",
                "description": "Write mode: 'overwrite' replaces the file, 'append' adds to the end.",
            },
            "dry_run": {
                "type": "boolean",
                "default": False,
                "description": "Validate without writing — returns validation results only.",
            },
        },
        "required": ["path", "content"],
    },
}


# ---------------------------------------------------------------------------
# Check function — tool is available when vault root exists
# ---------------------------------------------------------------------------

def check_workspace_write_requirements() -> bool:
    """Tool is available when the vault root directory exists."""
    try:
        return vault_root is not None and vault_root.is_dir()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Registry registration
# ---------------------------------------------------------------------------

# Import at module level so auto-discovery picks up the register() call.
from wstools.registry import registry  # noqa: E402

registry.register(
    name="workspace_write",
    toolset="workspace",
    schema=WORKSPACE_WRITE_SCHEMA,
    handler=lambda args, **kw: workspace_write_handler(args, **kw),
    check_fn=check_workspace_write_requirements,
    description="Create or update a note in the Agent Workspace vault with convention validation.",
    emoji="📝",
)
