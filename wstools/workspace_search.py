"""workspace_search — full-text, tag, and frontmatter search over the Agent Workspace vault.

Uses ripgrep for fast full-text search, then parses frontmatter from matching
files to apply tag and field filters.  Scores results by term frequency and
returns excerpts with context.

Implements the spec from the workspace-plugin build plan (section 3.3).
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from wstools.registry import registry, tool_error, tool_result

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Vault path resolution (imports lib.vault when available)
# ---------------------------------------------------------------------------

try:
    from wslib.vault import VAULT_ROOT, resolve_vault_path
except ImportError:
    VAULT_ROOT = Path.home() / ".hermes" / "agent-workspace"

    def resolve_vault_path(path_str: str) -> Path:
        """Resolve a vault-relative path (or absolute path) to a real Path."""
        p = Path(path_str)
        if p.is_absolute():
            return p.resolve()
        return (VAULT_ROOT / p).resolve()


# ---------------------------------------------------------------------------
# Frontmatter parsing (imports lib.frontmatter when available)
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)

try:
    from wslib.frontmatter import parse_frontmatter as _lib_parse_frontmatter

    def parse_frontmatter(filepath_or_text):
        """Parse frontmatter from a file path (Path) or text string.

        Bridges the gap between lib.frontmatter (text-based) and the
        original inline parser (Path-based).
        """
        if isinstance(filepath_or_text, Path):
            try:
                content = filepath_or_text.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return {}
            fm, body, errors = _lib_parse_frontmatter(content)
            if fm is None:
                return {}
            return fm
        # Assume it's text
        fm, body, errors = _lib_parse_frontmatter(filepath_or_text)
        if fm is None:
            return {}
        return fm
except ImportError:
    import yaml as _yaml

    def parse_frontmatter(filepath: Path) -> dict:
        """Extract YAML frontmatter from a markdown file.

        Returns an empty dict if no frontmatter is found or parsing fails.
        """
        try:
            content = filepath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return {}
        if not content.startswith("---"):
            return {}
        m = _FRONTMATTER_RE.match(content)
        if not m:
            return {}
        try:
            fm = _yaml.safe_load(m.group(1))
            return fm if isinstance(fm, dict) else {}
        except _yaml.YAMLError:
            return {}


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Directories / files excluded from search
_EXCLUDED_DIRS = {".obsidian", ".git", ".trash", "__pycache__", ".DS_Store", ".stfolder"}
_EXCLUDED_FILES = {".DS_Store", "Thumbs.db"}

# Max files to scan for frontmatter before applying text filters
_MAX_SCAN_FILES = 5000

# Ripgrep JSON type markers
_RG_MATCH = "match"
_RG_BEGIN = "begin"
_RG_END = "end"


# ---------------------------------------------------------------------------
# JSON-safe sanitization
# ---------------------------------------------------------------------------


def _make_json_safe(obj: Any) -> Any:
    """Recursively convert non-JSON-serializable objects (dates, Paths, etc.)
    to JSON-safe types so ``tool_result`` never breaks on YAML frontmatter.
    """
    if isinstance(obj, (_dt.date, _dt.datetime)):
        return obj.isoformat()
    if isinstance(obj, (Path,)):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _make_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_make_json_safe(v) for v in obj]
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return obj


# ---------------------------------------------------------------------------
# Core search logic
# ---------------------------------------------------------------------------


def _find_matching_files(
    query: str,
    search_dir: Path,
) -> List[Path]:
    """Run ripgrep to find files containing *query*. Returns relative vault paths.

    Skips excluded directories like .obsidian/.
    """
    if not search_dir.is_dir():
        return []

    args = [
        "rg",
        "--ignore-case",
        "--files-with-matches",
        "--no-ignore",  # Don't use .gitignore (vault is not a git repo)
        "--hidden",     # Include dotfiles so we can exclude selectively
    ]
    for d in _EXCLUDED_DIRS:
        args.extend(["--glob", f"!{d}/**"])
        args.extend(["--glob", f"!**/{d}/**"])
    for f in _EXCLUDED_FILES:
        args.extend(["--glob", f"!{f}"])

    args.extend(["--", query, str(search_dir)])

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []

    if result.returncode not in (0, 1):  # 1 = no matches (not an error)
        logger.warning("ripgrep error: %s", result.stderr.strip())
        return []

    paths = []
    for line in result.stdout.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        p = Path(line)
        if p.is_absolute():
            try:
                p = p.relative_to(VAULT_ROOT)
            except ValueError:
                p = Path(line)
        paths.append(p)

    return paths


def _file_matches_tag(filepath: Path, tag: str) -> bool:
    """Check if *filepath*'s frontmatter contains *tag*."""
    fm = parse_frontmatter(filepath)
    tags = fm.get("tags", [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    if not isinstance(tags, list):
        return False
    tag_lower = tag.lower().strip()
    return any(tag_lower == str(t).lower().strip() for t in tags)


def _file_matches_frontmatter_filter(filepath: Path, filters: dict) -> bool:
    """Check if *filepath*'s frontmatter matches all key-value pairs in *filters*."""
    fm = parse_frontmatter(filepath)
    for key, expected in filters.items():
        actual = fm.get(key)
        # Support both exact string match and list containment
        if isinstance(expected, list):
            if isinstance(actual, list):
                if not any(e in actual for e in expected):
                    return False
            elif actual not in expected:
                return False
        elif isinstance(expected, str):
            if isinstance(actual, list):
                if expected not in [str(a) for a in actual]:
                    return False
            elif str(actual) != expected:
                return False
        elif actual != expected:
            return False
    return True


def _get_excerpts(filepath: Path, query: str, context_lines: int = 2) -> List[dict]:
    """Get matching excerpts with surrounding context for a single file."""
    abs_path = VAULT_ROOT / filepath if not filepath.is_absolute() else filepath
    if not abs_path.is_file():
        return []

    args = [
        "rg",
        "--ignore-case",
        "--line-number",
        "--context", str(context_lines),
        "--no-heading",
        "--no-line-number",
        "--",
        query,
        str(abs_path),
    ]

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []

    if result.returncode not in (0, 1):
        return []

    excerpts = []
    for block in result.stdout.strip().split("\n--\n"):
        block = block.strip()
        if not block:
            continue
        excerpts.append({"snippet": block})

    return excerpts


def _score_file(filepath: Path, query: str) -> float:
    """Compute a relevance score for a file.

    Simple scoring: count matches normalized by file length, then
    boost files with query terms in the filename or frontmatter title.
    """
    abs_path = VAULT_ROOT / filepath if not filepath.is_absolute() else filepath
    if not abs_path.is_file():
        return 0.0

    args = [
        "rg",
        "--ignore-case",
        "--count-matches",
        "--",
        query,
        str(abs_path),
    ]

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return 0.0

    match_count = 0
    if result.returncode == 0 and result.stdout.strip():
        try:
            # ripgrep outputs "path:count" or just "count"
            out = result.stdout.strip()
            if ":" in out:
                match_count = int(out.rsplit(":", 1)[1])
            else:
                match_count = int(out)
        except (ValueError, IndexError):
            match_count = 0

    # Normalize by file size (avoid division by zero)
    try:
        file_size = abs_path.stat().st_size
    except OSError:
        file_size = 1
    normalized = match_count / max(file_size, 1)

    # Boost for filename or title match
    boost = 0.0
    query_lower = query.lower()
    stem = filepath.stem.lower()
    if query_lower in stem:
        boost += 0.2

    fm = parse_frontmatter(filepath)
    title = str(fm.get("title", "")).lower()
    if query_lower in title:
        boost += 0.15

    # Scale normalized score to a 0-1 range (~heuristic)
    base_score = min(normalized * 10000, 0.7)

    return min(base_score + boost, 1.0)


def _run_search(
    query: str,
    tag: Optional[str] = None,
    frontmatter_filter: Optional[dict] = None,
    folder: Optional[str] = None,
    limit: int = 10,
) -> dict:
    """Core search function. Returns result dict matching the tool schema."""
    vault_root = VAULT_ROOT

    # Resolve search directory
    if folder:
        search_dir = (vault_root / folder).resolve()
        # Safety: must be within vault root
        try:
            search_dir.relative_to(vault_root)
        except ValueError:
            return tool_error(
                f"folder '{folder}' escapes vault root",
                suggestion="Provide a vault-relative path",
            )
    else:
        search_dir = vault_root

    if not search_dir.is_dir():
        return tool_error(f"Search directory not found: {search_dir}")

    # Step 1: Full-text search via ripgrep
    matching_files = _find_matching_files(query, search_dir)

    if not matching_files:
        return {
            "results": [],
            "total": 0,
            "truncated": False,
            "query": query,
        }

    # Step 2: Build results list with frontmatter
    results: List[dict] = []
    for filepath in matching_files:
        abs_path = vault_root / filepath if not filepath.is_absolute() else filepath

        # Apply tag filter (post-filtering)
        if tag and not _file_matches_tag(abs_path, tag):
            continue

        # Apply frontmatter field filter
        if frontmatter_filter and not _file_matches_frontmatter_filter(
            abs_path, frontmatter_filter
        ):
            continue

        # Parse frontmatter for the result
        try:
            content = abs_path.read_text(encoding="utf-8")
            fm = parse_frontmatter(content)
            if isinstance(fm, tuple) and len(fm) == 3:
                fm, _, _ = fm
            if fm is None:
                fm = {}
        except Exception:
            fm = {}

        # Get excerpts
        excerpts = _get_excerpts(abs_path, query)

        # Compute score
        score = _score_file(abs_path, query)

        # Build relative path string
        try:
            rel_path = str(abs_path.relative_to(vault_root))
        except ValueError:
            rel_path = str(abs_path)

        results.append({
            "path": rel_path,
            "frontmatter": _make_json_safe(fm),
            "snippet": excerpts[0]["snippet"] if excerpts else "",
            "excerpts": _make_json_safe(excerpts),
            "score": round(score, 4),
        })

    # Sort by score descending
    results.sort(key=lambda r: r["score"], reverse=True)

    total = len(results)
    truncated = total > limit
    results = results[:limit]

    return {
        "results": results,
        "total": total,
        "truncated": truncated,
        "query": query,
        "folder": folder,
    }


# ---------------------------------------------------------------------------
# Tool handler
# ---------------------------------------------------------------------------


WORKSPACE_SEARCH_SCHEMA = {
    "name": "workspace_search",
    "description": (
        "Search the Agent Workspace vault by full-text, tag, or frontmatter fields. "
        "Uses ripgrep for fast text search, then parses YAML frontmatter to apply "
        "optional tag and field filters. Returns scored excerpts with file paths "
        "and frontmatter metadata."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Free-text search query. Supports ripgrep regex (e.g. "
                    "'deploy.*script', 'TODO|FIXME'). Required."
                ),
            },
            "tag": {
                "type": "string",
                "description": (
                    "Filter results to files whose frontmatter tags include this "
                    "value. Example: 'guide', 'fact', 'project'."
                ),
            },
            "frontmatter_filter": {
                "type": "object",
                "description": (
                    "Filter results to files matching these frontmatter key-value "
                    "pairs. Example: {\"status\": \"active\", \"agent\": \"hermes\"}. "
                    "Values can be strings or lists."
                ),
            },
            "folder": {
                "type": "string",
                "description": (
                    "Scope search to a vault-relative folder. "
                    "Example: 'shared/tools', 'agents/hermes/knowledge'."
                ),
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of results to return (default: 10, max: 50).",
                "default": 10,
            },
        },
        "required": ["query"],
    },
}


def _handle_workspace_search(args: dict, **kw) -> str:
    """Tool handler for workspace_search."""
    query = str(args.get("query", "")).strip()
    if not query:
        return tool_error("query is required")

    tag = args.get("tag")
    if tag is not None:
        tag = str(tag).strip()
        if not tag:
            tag = None

    frontmatter_filter = args.get("frontmatter_filter")
    if frontmatter_filter is not None and not isinstance(frontmatter_filter, dict):
        return tool_error(
            "frontmatter_filter must be a dict, e.g. {\"status\": \"active\"}"
        )

    folder = args.get("folder")
    if folder is not None:
        folder = str(folder).strip()
        if not folder or folder == ".":
            folder = None

    try:
        limit = int(args.get("limit", 10))
    except (TypeError, ValueError):
        limit = 10
    limit = max(1, min(limit, 50))

    try:
        result = _run_search(
            query=query,
            tag=tag,
            frontmatter_filter=frontmatter_filter,
            folder=folder,
            limit=limit,
        )
        return tool_result(result)
    except Exception as exc:
        logger.exception("workspace_search failed")
        return tool_error(f"Search failed: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

# Register at module import time so the tool is discovered by the registry.
registry.register(
    name="workspace_search",
    toolset="workspace",
    schema=WORKSPACE_SEARCH_SCHEMA,
    handler=_handle_workspace_search,
    emoji="🔍",
)
