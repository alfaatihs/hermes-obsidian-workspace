"""
wikilinks.py — resolve Obsidian-style [[wikilinks]] to vault file paths.

Part of the Agent Workspace Plugin (Phase 1 — Foundation).

Handles:
  - Simple:     [[page]]              → page.md
  - Path:       [[folder/page]]       → folder/page.md
  - Relative:   [[../sibling]]        → resolved relative to source
  - Alias:      [[target|Display]]    → display text extracted
  - Heading:    [[page#heading]]      → anchor extracted
  - Block:      [[page#^block-id]]    → anchor extracted
  - Embed:      ![[image.png]]        → resolved (preserves non-.md extensions)
  - Extensions: adds .md when missing; respects existing extensions (.png, .pdf, …)
  - Broken:     returns error dict, never raises
"""

import os
import re
import posixpath
from pathlib import Path
from typing import Optional


# ── Public API ──────────────────────────────────────────────────────────

def resolve_wikilink(
    raw_link: str,
    vault_root: Optional[str] = None,
    source_path: str = "",
) -> dict:
    """Resolve an Obsidian ``[[wikilink]]`` to a vault file path.

    Args:
        raw_link:    Full wikilink text, e.g. ``"[[hermes/agent]]"`` or
                     ``"[[hermes/agent|Hermes]]"``.
        vault_root:  Absolute path to the vault root directory.
                     Defaults to ``~/.hermes/agent-workspace``.
        source_path: Vault-relative path of the note *containing* the link.
                     Used to resolve relative links (``../``).  Optional.

    Returns a dict::

        {
            "target":        str,        # vault-relative path, e.g. "agents/hermes/agent.md"
            "display":       str | None, # alias / display text
            "anchor":        str | None, # heading or block anchor ("#intro" / "#^abc123")
            "exists":        bool,       # whether the file exists on disk
            "absolute_path": str,        # full filesystem path
            "broken":        bool,       # True when the link could not be resolved
            "error":         str | None, # human-readable reason when broken=True
        }
    """
    vault = Path(vault_root or _default_vault()).resolve()

    # 1. Parse [[…]] into components
    parsed = _parse(raw_link)
    if parsed is None:
        return _broken("Empty or malformed wikilink")

    target = parsed["target"]

    # 2. Resolve relative paths when source_path is provided
    if source_path and target.startswith("../"):
        source_dir = posixpath.dirname(source_path.rstrip("/"))
        combined = source_dir + "/" + target if source_dir else target
        target = _normalize(combined)
        if target is None:
            return _broken(f"Relative link escapes vault root: {raw_link}")

    # 3. Normalise the vault-relative path (collapse . and ..)
    normalized = _normalize(target)
    if normalized is None or _is_escape(normalized):
        return _broken(f"Link target escapes vault root: {target}")

    # 4. Add .md extension when missing *and* no other extension present
    if not _has_extension(normalized):
        normalized += ".md"

    # 5. Check existence on disk
    full = vault / normalized
    exists = full.is_file()

    return {
        "target": normalized,
        "display": parsed.get("display"),
        "anchor": parsed.get("anchor"),
        "exists": exists,
        "absolute_path": str(full),
        "broken": False,
        "error": None,
    }


def extract_wikilinks(text: str) -> list[str]:
    """Return every ``[[wikilink]]`` found in *text*.

    The returned strings include the surrounding brackets (and optional ``!``
    embed prefix) so they can be passed directly to :func:`resolve_wikilink`.
    """
    return re.findall(r"!?\[\[[^\]]+\]\]", text)


# ── Internal helpers ────────────────────────────────────────────────────

def _default_vault() -> str:
    return os.path.expanduser("~/.hermes/agent-workspace")


def _has_extension(path: str) -> bool:
    """True when *path*'s final component contains a dot (i.e. has an extension)."""
    return "." in posixpath.basename(path)


def _normalize(path: str) -> Optional[str]:
    """Collapse ``.`` and ``..`` in a vault-relative path.

    Returns ``None`` when ``..`` would escape the vault root.
    """
    path = path.strip("/")
    parts = path.split("/")
    out: list[str] = []
    for p in parts:
        if p in ("", "."):
            continue
        if p == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(p)
    return "/".join(out) if out else None


def _is_escape(path: str) -> bool:
    """True when the (already-normalised) path still contains ``..``."""
    return ".." in path.split("/")


# Regex: a '#' followed by non-whitespace, non-bracket chars at end of string
_ANCHOR_RE = re.compile(r"(#[^\s\[\]()]+)$")


def _parse(raw: str) -> Optional[dict]:
    """Parse a raw ``[[…]]`` string into ``{target, display, anchor, is_embed}``.

    Returns ``None`` when the link text is empty or unparseable.
    """
    if not isinstance(raw, str) or not raw:
        return None

    inner = raw.strip()
    if inner.startswith("[["):
        inner = inner[2:]
    if inner.endswith("]]"):
        inner = inner[:-2]
    if not inner:
        return None

    # Embed prefix (Obsidian `![[…]]`)
    is_embed = inner.startswith("!")
    if is_embed:
        inner = inner[1:]
    if not inner:
        return None

    display: Optional[str] = None
    anchor: Optional[str] = None

    if "|" in inner:
        # Split on the *first* pipe — that's the alias separator
        left, right = inner.split("|", 1)

        # Anchor can live on either side of the pipe
        m = _ANCHOR_RE.search(right)
        if m:
            anchor = m.group(1)
            right = right[: m.start()].rstrip()
        else:
            m = _ANCHOR_RE.search(left)
            if m:
                anchor = m.group(1)
                left = left[: m.start()].rstrip()

        target = left.strip()
        display = right.strip() if right.strip() else None
    else:
        m = _ANCHOR_RE.search(inner)
        if m:
            anchor = m.group(1)
            inner = inner[: m.start()].rstrip()
        target = inner.strip()

    if not target:
        return None

    return {
        "target": target,
        "display": display,
        "anchor": anchor,
        "is_embed": is_embed,
    }


def _broken(reason: str) -> dict:
    """Return a standardised broken-link result."""
    return {
        "target": "",
        "display": None,
        "anchor": None,
        "exists": False,
        "absolute_path": "",
        "broken": True,
        "error": reason,
    }
