"""workspace_daily_log — end-of-day aggregate log for an agent.

Writes ``log/agent-daily/<agent>/YYYY-MM-DD.md`` in the vault.  Scans today's
checkpoint logs (per-task ``workspace_log`` entries) in the agent's log folder
to populate the daily summary.

Phase 4 gap detection: queries Hermes ``state.db`` for session transcripts,
scans message tails for completion signals (kanban tool calls, text patterns),
and flags sessions where work was completed but ``workspace_log`` was never
called.  Falls back to the Phase 1 zero-checkpoint heuristic when the session
database is unavailable.

Triggered primarily by a daily cron job (e.g. ``0 23 * * *``) rather than by
the user's interactive agent — the cron guarantees execution even when the
agent forgets to call ``workspace_log``.  The tool also accepts manual calls
for on-demand daily summaries.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Vault resolution
# ---------------------------------------------------------------------------

def _vault_root() -> Path:
    """Return the vault root, respecting an optional env override."""
    env_root = os.getenv("HERMES_WORKSPACE_VAULT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path.home() / ".hermes" / "agent-workspace"


# ---------------------------------------------------------------------------
# Checkpoint scanning
# ---------------------------------------------------------------------------

_CHECKPOINT_FILENAME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})T\d{4}-.+\.md$"
)

_TODAY_STR = date.today().isoformat()  # cached at import time — fine for cron-ish use


def _scan_checkpoints(agent: str, target_date: str = _TODAY_STR) -> list[dict[str, Any]]:
    """Return frontmatter dicts for every checkpoint log that is dated *target_date*.

    Scans ``agents/<agent>/log/`` for files matching the naming convention
    ``YYYY-MM-DDTHHmm-slug.md``.  Returns list of ``{path, frontmatter}`` dicts.
    """
    agent_log_dir = _vault_root() / "agents" / agent / "log"
    if not agent_log_dir.is_dir():
        return []

    checkpoints: list[dict[str, Any]] = []
    for entry in sorted(agent_log_dir.iterdir()):
        if not entry.is_file() or entry.suffix != ".md":
            continue
        m = _CHECKPOINT_FILENAME_RE.match(entry.name)
        if not m or m.group(1) != target_date:
            continue
        fm = _parse_frontmatter(entry)
        fm["_path"] = str(entry.relative_to(_vault_root()))
        checkpoints.append(fm)
    return checkpoints


# ---------------------------------------------------------------------------
# Frontmatter helpers
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _parse_frontmatter(filepath: Path) -> dict[str, Any]:
    """Parse YAML frontmatter from a markdown file (no pyyaml dependency)."""
    try:
        text = filepath.read_text(encoding="utf-8")
    except OSError:
        return {}

    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}

    # Lightweight YAML subset — enough for our controlled frontmatter
    fm: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip()
            if val.startswith("[") and val.endswith("]"):
                # list: [foo, bar, baz]
                inner = val[1:-1]
                fm[key] = [v.strip().strip("'\"") for v in inner.split(",") if v.strip()]
            else:
                fm[key] = val.strip("'\"") if val else ""
    return fm


def _render_frontmatter(fm: dict[str, Any]) -> str:
    """Render a frontmatter dict as a YAML block."""
    lines = ["---"]
    for key, value in fm.items():
        if isinstance(value, list):
            items = ", ".join(value)
            lines.append(f"{key}: [{items}]")
        elif isinstance(value, (int, float)):
            lines.append(f"{key}: {value}")
        else:
            lines.append(f'{key}: "{value}"')
    lines.append("---")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# State DB access (Phase 4 — transcript tail analysis)
# ---------------------------------------------------------------------------

def _find_state_db() -> Path:
    """Locate the Hermes session state database.

    Defaults to ``~/.hermes/state.db``; override with ``HERMES_STATE_DB``.
    Returns the path whether or not the file exists — callers handle missing
    files gracefully.
    """
    env = os.getenv("HERMES_STATE_DB")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".hermes" / "state.db"


_TAIL_LENGTH = 30  # messages to fetch from the end of each session


def _query_session_tails(
    target_date: str,
) -> list[dict[str, Any]]:
    """Return session summaries + message tails for *target_date*.

    Each returned dict has keys:
      ``session_id``, ``cwd``, ``message_count``, ``tool_call_count``,
      ``messages`` (list of ``{role, tool_name, content_preview}`` dicts).

    Returns an empty list when ``state.db`` is missing, locked, or contains
    no sessions for the date.
    """
    db_path = _find_state_db()
    if not db_path.exists():
        return []

    try:
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return []

    try:
        sessions = conn.execute(
            """
            SELECT id, cwd, message_count, tool_call_count
            FROM sessions
            WHERE date(started_at, 'unixepoch') = ?
              AND message_count > 0
            ORDER BY started_at
            """,
            (target_date,),
        ).fetchall()

        results: list[dict[str, Any]] = []
        for sess in sessions:
            msgs = conn.execute(
                """
                SELECT role, tool_name,
                       substr(content, 1, 500) AS content_preview,
                       substr(tool_calls, 1, 2000) AS tool_calls_snippet
                FROM messages
                WHERE session_id = ? AND active = 1
                ORDER BY id DESC
                LIMIT ?
                """,
                (sess["id"], _TAIL_LENGTH),
            ).fetchall()

            # Reverse so tail is in chronological order
            tail = [
                {
                    "role": m["role"],
                    "tool_name": m["tool_name"],
                    "content_preview": m["content_preview"],
                    "tool_calls_snippet": m["tool_calls_snippet"],
                }
                for m in reversed(msgs)
            ]

            results.append(
                {
                    "session_id": sess["id"],
                    "cwd": sess["cwd"],
                    "message_count": sess["message_count"],
                    "tool_call_count": sess["tool_call_count"],
                    "messages": tail,
                }
            )
        return results
    finally:
        conn.close()


# Completion-signal keywords / patterns matched against message content
# and tool-call names.  These are heuristics — they catch the common cases
# but may miss non-standard phrasing.
_COMPLETION_TOOLS = frozenset(
    {"kanban_complete", "kanban_block", "kanban_comment"}
)

_COMPLETION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PR merged", re.compile(r"PR\s*#?\d+\s*(merged|approved)", re.IGNORECASE)),
    ("branch merged", re.compile(r"(merged|pushed)\s+(to\s+)?(main|master)", re.IGNORECASE)),
    ("task done", re.compile(r"(task|card)\s+\S+\s+(done|complete[d]?|finished)", re.IGNORECASE)),
    ("shipped", re.compile(r"\b(shipped|deployed|released)\b", re.IGNORECASE)),
]

_CHECKPOINT_TOOLS = frozenset({"workspace_log", "workspace_daily_log"})


def _scan_tail_for_completions(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Scan a session's message tail for evidence of completed work.

    Detects kanban tool calls (``kanban_complete``, ``kanban_block``,
    ``kanban_comment``) and text-pattern matches in assistant messages.

    Returns a list of ``{signal, evidence}`` dicts, empty if nothing found.
    """
    findings: list[dict[str, Any]] = []

    for msg in messages:
        # --- Tool-call based detection --------------------------------
        if msg.get("tool_name") and msg["tool_name"] in _COMPLETION_TOOLS:
            findings.append(
                {
                    "signal": f"tool:{msg['tool_name']}",
                    "evidence": (msg.get("content_preview") or "")[:200],
                }
            )

        # --- Assistant text-pattern detection -------------------------
        if msg.get("role") == "assistant" and msg.get("content_preview"):
            text = msg["content_preview"]
            for label, pat in _COMPLETION_PATTERNS:
                if pat.search(text):
                    findings.append(
                        {
                            "signal": f"text:{label}",
                            "evidence": text[:200],
                        }
                    )

        # --- Tool_calls JSON detection (assistant-side) --------------
        tc = msg.get("tool_calls_snippet")
        if tc:
            for tool_name in _COMPLETION_TOOLS:
                if f'"name": "{tool_name}"' in tc:
                    # Avoid duplicate: only add if not already found via tool_name
                    if not any(
                        f["signal"] == f"tool:{tool_name}" for f in findings
                    ):
                        findings.append(
                            {
                                "signal": f"tool_calls:{tool_name}",
                                "evidence": tc[:200],
                            }
                        )

    return findings


def _tail_has_checkpoint_call(messages: list[dict[str, Any]]) -> bool:
    """Return True if the message tail contains a ``workspace_log`` or
    ``workspace_daily_log`` tool call."""
    for msg in messages:
        if msg.get("tool_name") in _CHECKPOINT_TOOLS:
            return True
        tc = msg.get("tool_calls_snippet")
        if tc:
            for name in _CHECKPOINT_TOOLS:
                if f'"name": "{name}"' in tc:
                    return True
    return False


# ---------------------------------------------------------------------------
# Daily log builder
# ---------------------------------------------------------------------------

def _build_daily_markdown(
    agent: str,
    target_date: str,
    summary: str,
    active_projects: list[dict[str, str]],
    decisions: list[str],
    facts_learned: list[str],
    carry_over: list[str],
    stats: dict[str, Any],
    checkpoint_count: int,
) -> str:
    """Render the daily log note body from the handler parameters."""
    parts: list[str] = []

    parts.append(f"# {target_date} — Daily Log ({agent.title()})\n")

    # Summary
    if summary:
        parts.append("## Summary")
        parts.append(summary.strip() + "\n")

    # Active Projects table
    if active_projects:
        parts.append("## Active Projects")
        parts.append("| Project | Status | Last Action | Blockers |")
        parts.append("|---|---|---|---|")
        for proj in active_projects:
            name = proj.get("name", "?")
            status = proj.get("status", "—")
            last_action = proj.get("last_action", "—")
            blockers = proj.get("blockers", "—")
            parts.append(f"| {name} | {status} | {last_action} | {blockers} |")
        parts.append("")

    # Decisions
    if decisions:
        parts.append("## Decisions")
        for d in decisions:
            parts.append(f"- {d}")
        parts.append("")

    # Facts Learned
    if facts_learned:
        parts.append("## Facts Learned")
        for f in facts_learned:
            parts.append(f"- {f}")
        parts.append("")

    # Incomplete / Carry-Over
    if carry_over:
        parts.append("## Incomplete / Carry-Over")
        for c in carry_over:
            parts.append(f"- {c}")
        parts.append("")

    # Tomorrow placeholder — left for the agent/cron to fill
    parts.append("## Tomorrow")
    parts.append("- _(fill from checkpoint logs or manual input)_\n")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Gap detection (Phase 4 — transcript tail analysis)
# ---------------------------------------------------------------------------

def _detect_gaps(
    agent: str,
    target_date: str,
    checkpoint_count: int,
) -> dict[str, Any]:
    """Phase 4 gap detection: cross-references session transcripts with
    checkpoint logs to detect unlogged task completions.

    1. Queries ``state.db`` for all sessions on *target_date*.
    2. Fetches the message tail (last ~30 messages) of each session.
    3. Scans tails for completion signals (kanban tool calls, text patterns).
    4. Checks whether each session called ``workspace_log``.
    5. Reports sessions where work was completed but never checkpointed.

    Falls back to the Phase 1 zero-checkpoint flag when ``state.db`` is
    unavailable or contains no matching sessions.

    Returns a dict::

        {
            "missing_checkpoints": bool,       # True when gaps are detected
            "diagnostic": str,                 # Human-readable summary
            "sessions_analyzed": int,          # Sessions examined
            "sessions_with_completions": int,  # Sessions where work was completed
            "sessions_without_checkpoint": int,# Completions without workspace_log
            "unlogged": [                      # Detailed gap list
                {
                    "session_id": str,
                    "completion_signals": [{"signal": str, "evidence": str}],
                }
            ],
        }
    """
    # ---- Phase 4: transcript tail analysis -------------------------------
    tails = _query_session_tails(target_date)

    if not tails:
        # Fallback to Phase 1 when state.db is unavailable / empty
        if checkpoint_count == 0:
            return {
                "missing_checkpoints": True,
                "diagnostic": (
                    f"No checkpoint logs found for agent '{agent}' on "
                    f"{target_date}, and state.db returned no sessions "
                    f"(db unavailable or no sessions today).  Gap detection "
                    f"stub: flagging as missing."
                ),
                "sessions_analyzed": 0,
                "sessions_with_completions": 0,
                "sessions_without_checkpoint": 0,
                "unlogged": [],
            }
        return {
            "missing_checkpoints": False,
            "diagnostic": (
                f"{checkpoint_count} checkpoint log(s) found for {target_date}. "
                f"state.db returned no sessions — gap detection limited to "
                f"checkpoint-count heuristic."
            ),
            "sessions_analyzed": 0,
            "sessions_with_completions": 0,
            "sessions_without_checkpoint": 0,
            "unlogged": [],
        }

    # Analyse every session tail
    sessions_analyzed = len(tails)
    sessions_with_completions = 0
    sessions_without_checkpoint = 0
    unlogged: list[dict[str, Any]] = []

    for sess in tails:
        completions = _scan_tail_for_completions(sess["messages"])
        has_checkpoint = _tail_has_checkpoint_call(sess["messages"])

        if completions:
            sessions_with_completions += 1
            if not has_checkpoint:
                sessions_without_checkpoint += 1
                unlogged.append(
                    {
                        "session_id": sess["session_id"],
                        "completion_signals": completions,
                    }
                )

    # Build diagnostic
    if sessions_without_checkpoint > 0:
        diagnostic = (
            f"Phase 4 transcript analysis: {sessions_analyzed} session(s) "
            f"analyzed, {sessions_with_completions} had completion signals, "
            f"{sessions_without_checkpoint} completed work WITHOUT calling "
            f"workspace_log.  {checkpoint_count} checkpoint log(s) on disk."
        )
        missing = True
    elif sessions_with_completions > 0:
        diagnostic = (
            f"Phase 4 transcript analysis: {sessions_analyzed} session(s) "
            f"analyzed, {sessions_with_completions} had completion signals — "
            f"all covered by workspace_log calls.  "
            f"{checkpoint_count} checkpoint log(s) on disk."
        )
        missing = False
    elif checkpoint_count == 0:
        diagnostic = (
            f"Phase 4 transcript analysis: {sessions_analyzed} session(s) "
            f"analyzed, no completion signals detected, and zero checkpoint "
            f"logs.  Possibly a quiet day or the agent didn't complete any "
            f"tracked tasks."
        )
        missing = True  # flag zero-checkpoint days even if no completions found
    else:
        diagnostic = (
            f"Phase 4 transcript analysis: {sessions_analyzed} session(s) "
            f"analyzed, no completion signals detected.  "
            f"{checkpoint_count} checkpoint log(s) on disk."
        )
        missing = False

    return {
        "missing_checkpoints": missing,
        "diagnostic": diagnostic,
        "sessions_analyzed": sessions_analyzed,
        "sessions_with_completions": sessions_with_completions,
        "sessions_without_checkpoint": sessions_without_checkpoint,
        "unlogged": unlogged,
    }


# ---------------------------------------------------------------------------
# Tool handler
# ---------------------------------------------------------------------------

def handle_workspace_daily_log(args: dict[str, Any], **_kw: Any) -> str:
    """Write the end-of-day aggregate log for *agent*.

    Plugin-tool handler — receives ``args`` dict from the LLM tool-call
    payload.  Returns a JSON dict with ``daily_file`` (vault-relative path),
    ``created``, ``checkpoint_count``, and ``missing_checkpoints``.
    """
    agent = str(args.get("agent", ""))
    target_date = args.get("date") or _TODAY_STR
    summary = str(args.get("summary", ""))
    active_projects: list[dict[str, str]] = args.get("active_projects") or []
    decisions: list[str] = args.get("decisions") or []
    facts_learned: list[str] = args.get("facts_learned") or []
    carry_over: list[str] = args.get("carry_over") or []
    stats: dict[str, Any] = args.get("stats") or {}

    vault = _vault_root()

    # ----- Scan checkpoint logs -------------------------------------------
    checkpoints = _scan_checkpoints(agent, target_date)
    checkpoint_count = len(checkpoints)

    # ----- Gap detection --------------------------------------------------
    gap_result = _detect_gaps(agent, target_date, checkpoint_count)

    # ----- Build frontmatter ----------------------------------------------
    fm: dict[str, Any] = {
        "tags": ["log", "daily"],
        "date": target_date,
        "agent": agent,
        "checkpoint_tasks": checkpoint_count,
    }
    if stats:
        fm["sessions"] = stats.get("sessions", 0)
        fm["tools_called"] = stats.get("tools_called", 0)
        fm["files_touched"] = stats.get("files_touched", 0)

    # ----- Build body -----------------------------------------------------
    body = _build_daily_markdown(
        agent=agent,
        target_date=target_date,
        summary=summary,
        active_projects=active_projects or [],
        decisions=decisions or [],
        facts_learned=facts_learned or [],
        carry_over=carry_over or [],
        stats=stats or {},
        checkpoint_count=checkpoint_count,
    )

    # ----- Write file -----------------------------------------------------
    daily_dir = vault / "log" / "agent-daily" / agent
    daily_dir.mkdir(parents=True, exist_ok=True)
    daily_path = daily_dir / f"{target_date}.md"

    full_content = _render_frontmatter(fm) + "\n\n" + body
    daily_path.write_text(full_content, encoding="utf-8")

    return json.dumps(
        {
            "daily_file": str(daily_path.relative_to(vault)),
            "created": True,
            "checkpoint_count": checkpoint_count,
            "missing_checkpoints": gap_result["missing_checkpoints"],
            "gap_detection_note": gap_result["diagnostic"],
            "gap_details": {
                "sessions_analyzed": gap_result["sessions_analyzed"],
                "sessions_with_completions": gap_result["sessions_with_completions"],
                "sessions_without_checkpoint": gap_result["sessions_without_checkpoint"],
                "unlogged": gap_result["unlogged"],
            },
        }
    )


# ---------------------------------------------------------------------------
# Tool schema  (for plugin __init__.py or direct registry use)
# ---------------------------------------------------------------------------

WORKSPACE_DAILY_LOG_SCHEMA = {
    "name": "workspace_daily_log",
    "description": (
        "Write an end-of-day aggregate log for an agent into the Agent Workspace vault. "
        "Scans today's checkpoint logs (from workspace_log calls), builds a daily summary "
        "with active projects, decisions, facts, and carry-over items, and writes "
        "``log/agent-daily/<agent>/YYYY-MM-DD.md`` with ``tags: [log, daily]`` frontmatter. "
        "Phase 4 gap detection: cross-references Hermes session transcripts (state.db) "
        "with checkpoint logs to detect unlogged task completions (kanban_complete calls, "
        "PR merges, shipped features without corresponding workspace_log entries). "
        "Primarily triggered by a daily cron job; also callable on-demand."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "agent": {
                "type": "string",
                "description": "Agent name (e.g. 'hermes'). Determines where checkpoint logs are scanned and where the daily file is written.",
            },
            "date": {
                "type": "string",
                "description": "Date in YYYY-MM-DD format. Defaults to today.",
            },
            "summary": {
                "type": "string",
                "description": "One-paragraph narrative summary of the day's work.",
            },
            "active_projects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "status": {"type": "string"},
                        "last_action": {"type": "string"},
                        "blockers": {"type": "string"},
                    },
                },
                "description": "Active projects with status, last action, and blockers.",
            },
            "decisions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Design choices, configuration changes, or conventions established today.",
            },
            "facts_learned": {
                "type": "array",
                "items": {"type": "string"},
                "description": "New durable facts discovered today.",
            },
            "carry_over": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Incomplete tasks to carry over to tomorrow.",
            },
            "stats": {
                "type": "object",
                "properties": {
                    "sessions": {"type": "integer"},
                    "tools_called": {"type": "integer"},
                    "files_touched": {"type": "integer"},
                },
                "description": "Optional usage stats for the day.",
            },
        },
        "required": ["agent"],
    },
}


# ---------------------------------------------------------------------------
# Direct-execution entry point (for standalone testing)
# ---------------------------------------------------------------------------

from wstools.registry import registry
registry.register(
    name="workspace_daily_log",
    toolset="workspace",
    schema=WORKSPACE_DAILY_LOG_SCHEMA,
    handler=handle_workspace_daily_log,
    description="Write end-of-day aggregate log with gap detection",
    emoji="📊",
)

if __name__ == "__main__":
    import sys

    # Simple smoke-test: write a daily log for "hermes" with today's date
    result = handle_workspace_daily_log({
        "agent": sys.argv[1] if len(sys.argv) > 1 else "hermes",
        "summary": "Smoke test of workspace_daily_log tool.",
        "decisions": ["Created workspace_daily_log.py tool."],
        "stats": {"sessions": 1, "tools_called": 3, "files_touched": 1},
    })
    print(result)
