"""Agent Workspace Plugin — shared library modules.

Core vault operations, frontmatter handling, wikilink resolution,
convention validation, and template rendering.
"""

# Re-export from submodules
from wslib.vault import (
    DEFAULT_VAULT_ROOT,
    PROTECTED_DIRS,
    get_vault_root,
    is_within_vault,
    _has_escape_attempt,
    is_protected_path,
    resolve_path,
    validate_path,
    read_vault_file,
    write_vault_file,
)

from wslib.frontmatter import (
    FRONTMATTER_RE,
    KNOWN_TAGS,
    has_frontmatter,
    parse_frontmatter,
    validate_frontmatter,
    render_frontmatter,
    extract_and_validate,
)

from wslib.conventions import (
    TAG_DIRECTORY_MAP,
    VALID_TAGS,
    check_directory_conventions,
    check_agent_field,
    suggest_directory,
    is_path_consistent,
)

from wslib.wikilinks import (
    resolve_wikilink,
    extract_wikilinks,
)

from wslib.templates import (
    render_template,
    render_agent,
    render_guide,
    render_fact,
    render_daily,
    render_log,
)

from wslib.agentsmd import (
    resolve as resolve_agentsmd,
    pre_resolve as pre_resolve_agentsmd,
    try_resolve as try_resolve_agentsmd,
    cache_agent_name,
    get_cached_agent_name,
    extract_agent_name_from_frontmatter,
    is_agent_md_path,
    has_unresolved_placeholders,
    match_profile_to_agent,
)

# ---------------------------------------------------------------------------
# Adapter shims — bridge lib/vault.py to the API expected by tools
# ---------------------------------------------------------------------------
from pathlib import Path

_vault_root_cache = None

def _resolve_vault_root():
    global _vault_root_cache
    if _vault_root_cache is None:
        _vault_root_cache = get_vault_root()
    return _vault_root_cache

class _VaultRootProxy:
    def __str__(self):
        return str(_resolve_vault_root())
    def __repr__(self):
        return repr(_resolve_vault_root())
    def __fspath__(self):
        return str(_resolve_vault_root())
    @property
    def resolve(self):
        return _resolve_vault_root().resolve
    @property
    def parent(self):
        return _resolve_vault_root().parent
    def is_dir(self):
        return _resolve_vault_root().is_dir()
    def __truediv__(self, other):
        return _resolve_vault_root() / other
    def __eq__(self, other):
        return _resolve_vault_root() == other

vault_root = _VaultRootProxy()

def resolve_vault_path(path_str: str) -> Path:
    clean = path_str.strip("/")
    if clean and "." not in clean.rsplit("/", 1)[-1]:
        clean += ".md"
    return resolve_path(_resolve_vault_root(), clean)

def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

def is_safe_path(vault_root_path: Path, rel_path: str) -> bool:
    try:
        resolve_path(vault_root_path, rel_path)
        return not is_protected_path(rel_path)
    except (ValueError, OSError):
        return False
