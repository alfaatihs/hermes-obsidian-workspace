"""
templates.py — Template rendering for agent.md, guides, facts, daily logs.

Produces valid markdown with correct YAML frontmatter from structured kwargs.
No external dependencies — uses only the stdlib.
"""

from datetime import datetime
from typing import Optional

# ---------------------------------------------------------------------------
# Minimal YAML frontmatter serializer
# ---------------------------------------------------------------------------

def _yaml_scalar(val: any) -> str:
    """Serialize a single YAML value."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    # string — quote if it contains special characters
    s = str(val)
    if any(ch in s for ch in ':#{}[]&*!|>\'"%@`,'):
        return yaml_quote(s)
    if s == "" or s.startswith(" ") or s.endswith(" "):
        return yaml_quote(s)
    return s


def yaml_quote(s: str) -> str:
    """Double-quote a string, escaping backslashes and double-quotes."""
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _render_frontmatter(fields: dict) -> str:
    """Render a dict as YAML frontmatter (--- delimited)."""
    lines = ["---"]
    for key, value in fields.items():
        if value is None:
            continue
        lines.append(_render_yaml_line(key, value, indent=0))
    lines.append("---")
    return "\n".join(lines) + "\n"


def _render_yaml_line(key: str, value: any, indent: int = 0) -> str:
    """Render a single key-value pair as YAML."""
    prefix = "  " * indent

    if value is None:
        return f"{prefix}{key}:"

    if isinstance(value, list):
        if not value:
            return f"{prefix}{key}: []"
        lines = [f"{prefix}{key}:"]
        for item in value:
            lines.append(f"{prefix}  - {_yaml_scalar(item)}")
        return "\n".join(lines)

    if isinstance(value, dict):
        if not value:
            return f"{prefix}{key}: {{}}"
        lines = [f"{prefix}{key}:"]
        for k, v in value.items():
            lines.append(_render_yaml_line(k, v, indent + 1))
        return "\n".join(lines)

    return f"{prefix}{key}: {_yaml_scalar(value)}"


# ---------------------------------------------------------------------------
# Template renderers
# ---------------------------------------------------------------------------

def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def render_agent(
    name: str,
    role: str,
    model: str = "",
    provider: str = "",
    status: str = "active",
    created: Optional[str] = None,
    tags: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    capabilities: Optional[list[str]] = None,
    watches: Optional[list[str]] = None,
    memory_facts: str = "",
    memory_guides: str = "",
) -> str:
    """Render an agent.md profile for a new agent.

    Args:
        name: Agent display name (e.g. "Code Reviewer")
        role: One-line role description
        model: Default model name
        provider: Provider name
        status: active | inactive | archived
        created: ISO date string (defaults to today)
        tags: Frontmatter tags (agent tag auto-prepended)
        tools: List of tool names
        capabilities: List of capability descriptions
        watches: Topics this agent watches for fact propagation
        memory_facts: Wikilink to facts index
        memory_guides: Wikilink to guides index
    """
    created = created or _today()
    all_tags = ["agent"]
    if tags:
        all_tags.extend(tags)

    # Build frontmatter
    fm: dict = {
        "name": name,
        "role": role,
        "model": model,
        "provider": provider,
        "status": status,
        "created": created,
        "tags": all_tags,
    }
    if tools:
        fm["tools"] = tools
    if capabilities:
        fm["capabilities"] = capabilities
    if watches:
        fm["watches"] = watches
    if memory_facts or memory_guides:
        fm["memory"] = {}
        if memory_facts:
            fm["memory"]["facts"] = memory_facts
        if memory_guides:
            fm["memory"]["guides"] = memory_guides

    # Build body
    body_lines = [f"# {name}", "", f"> {role}", ""]
    body_lines.append("## Identity")
    body_lines.append("")
    if model:
        body_lines.append(f"- **Model:** {model}")
    if provider:
        body_lines.append(f"- **Provider:** {provider}")
    if tools:
        tool_list = ", ".join(tools)
        body_lines.append(f"- **Tools:** {tool_list}")
    if capabilities:
        body_lines.append(f"- **Capabilities:** {', '.join(capabilities)}")
    body_lines.append("")
    body_lines.append("## Knowledge")
    body_lines.append("")
    body_lines.append(f"- [[knowledge/facts/_index|Facts]]{f' ({memory_facts})' if memory_facts else ''}")
    body_lines.append(f"- [[knowledge/guides/_index|Guides]]{f' ({memory_guides})' if memory_guides else ''}")
    body_lines.append("")
    body_lines.append("## Activity")
    body_lines.append("")
    body_lines.append("- [[log/_index|Session Logs]]")
    body_lines.append("- [[projects/_index|Projects]]")

    body = "\n".join(body_lines) + "\n"
    return _render_frontmatter(fm) + "\n" + body


def render_guide(
    title: str,
    description: str = "",
    tags: Optional[list[str]] = None,
    created: Optional[str] = None,
    updated: Optional[str] = None,
    source: str = "",
    status: str = "draft",
    body: str = "",
    related: Optional[list[str]] = None,
) -> str:
    """Render a guide / procedural knowledge note.

    Args:
        title: Note title (used as H1)
        description: One-line subtitle
        tags: Frontmatter tags (guide tag auto-prepended)
        created: ISO date string (defaults to today)
        updated: Last updated date
        source: Attribution (URL, person, session reference)
        status: draft | stable | deprecated
        body: Full markdown body content
        related: List of related wikilinks
    """
    created = created or _today()
    all_tags = ["guide"]
    if tags:
        all_tags.extend([t for t in tags if t != "guide"])

    fm: dict = {
        "tags": all_tags,
        "created": created,
        "status": status,
    }
    if updated:
        fm["updated"] = updated
    if source:
        fm["source"] = source

    body_out = f"# {title}\n"
    if description:
        body_out += f"\n> {description}\n"
    body_out += "\n"
    if body:
        body_out += body.rstrip() + "\n"
    if related:
        body_out += "\n## Related\n\n"
        for link in related:
            body_out += f"- {link}\n"

    return _render_frontmatter(fm) + "\n" + body_out


def render_fact(
    title: str,
    tags: Optional[list[str]] = None,
    created: Optional[str] = None,
    source: str = "",
    confidence: str = "medium",
    body: str = "",
) -> str:
    """Render a fact / durable knowledge note.

    Args:
        title: Fact title (used as H1)
        tags: Frontmatter tags (fact tag auto-prepended)
        created: ISO date string (defaults to today)
        source: Where the fact was learned
        confidence: high | medium | low
        body: Full markdown body content
    """
    created = created or _today()
    all_tags = ["fact"]
    if tags:
        all_tags.extend([t for t in tags if t != "fact"])

    fm: dict = {
        "tags": all_tags,
        "created": created,
        "confidence": confidence,
    }
    if source:
        fm["source"] = source

    body_out = f"# {title}\n"
    if source:
        body_out += f"\n> **Source:** {source}\n"
    body_out += "\n"
    if body:
        body_out += body.rstrip() + "\n"

    return _render_frontmatter(fm) + "\n" + body_out


def render_daily(
    agent: str,
    date: Optional[str] = None,
    summary: str = "",
    active_projects: Optional[list[dict]] = None,
    decisions: Optional[list[str]] = None,
    facts_learned: Optional[list[str]] = None,
    carry_over: Optional[list[str]] = None,
    tomorrow: Optional[list[str]] = None,
    sessions: int = 0,
    tools_called: int = 0,
    files_touched: int = 0,
    checkpoint_tasks: int = 0,
) -> str:
    """Render a daily log note.

    Args:
        agent: Agent name
        date: YYYY-MM-DD date string (defaults to today)
        summary: One-paragraph day summary
        active_projects: [{name, status, last_action, blockers}]
        decisions: List of decision strings
        facts_learned: List of fact strings
        carry_over: Incomplete tasks to carry to tomorrow
        tomorrow: Planned tasks for tomorrow
        sessions: Session count
        tools_called: Tool invocation count
        files_touched: File count
        checkpoint_tasks: Number of checkpoint logs for today
    """
    date = date or _today()

    fm: dict = {
        "tags": ["log", "daily"],
        "date": date,
        "agent": agent,
        "sessions": sessions,
        "tools_called": tools_called,
        "files_touched": files_touched,
        "checkpoint_tasks": checkpoint_tasks,
    }

    body_lines = [f"# {date} — Daily Log ({agent.title()})", ""]
    if summary:
        body_lines.append("## Summary")
        body_lines.append("")
        body_lines.append(summary.strip())
        body_lines.append("")

    if active_projects:
        body_lines.append("## Active Projects")
        body_lines.append("")
        body_lines.append("| Project | Status | Last Action | Blockers |")
        body_lines.append("|---|---|---|---|")
        for p in active_projects:
            name = p.get("name", "")
            status = p.get("status", "")
            last = p.get("last_action", "")
            blockers = p.get("blockers", "—")
            body_lines.append(f"| {name} | {status} | {last} | {blockers} |")
        body_lines.append("")

    if decisions:
        body_lines.append("## Decisions")
        body_lines.append("")
        for d in decisions:
            body_lines.append(f"- {d}")
        body_lines.append("")

    if facts_learned:
        body_lines.append("## Facts Learned")
        body_lines.append("")
        for f in facts_learned:
            body_lines.append(f"- {f}")
        body_lines.append("")

    if carry_over:
        body_lines.append("## Incomplete / Carry-Over")
        body_lines.append("")
        for c in carry_over:
            body_lines.append(f"- {c}")
        body_lines.append("")

    if tomorrow:
        body_lines.append("## Tomorrow")
        body_lines.append("")
        for t in tomorrow:
            body_lines.append(f"- {t}")
        body_lines.append("")

    body = "\n".join(body_lines) + "\n"
    return _render_frontmatter(fm) + "\n" + body


def render_log(
    agent: str,
    summary: str,
    date: Optional[str] = None,
    status: str = "done",
    decisions: Optional[list[str]] = None,
    facts_learned: Optional[list[str]] = None,
    projects_touched: Optional[list[str]] = None,
) -> str:
    """Render a checkpoint log note.

    Args:
        agent: Agent name
        summary: One-line summary (becomes H1)
        date: ISO datetime string YYYY-MM-DDTHH:MM:SS (defaults to now)
        status: done | blocked | carry-over
        decisions: Decision strings
        facts_learned: Fact strings
        projects_touched: Wikilinks to projects
    """
    from datetime import datetime as dt
    date = date or dt.now().strftime("%Y-%m-%dT%H:%M:%S")

    fm: dict = {
        "tags": ["log", "checkpoint"],
        "date": date,
        "agent": agent,
        "status": status,
    }

    body_lines = [f"# {summary}", ""]

    if decisions:
        body_lines.append("## Decisions")
        body_lines.append("")
        for d in decisions:
            body_lines.append(f"- {d}")
        body_lines.append("")

    if facts_learned:
        body_lines.append("## Facts Learned")
        body_lines.append("")
        for f in facts_learned:
            body_lines.append(f"- {f}")
        body_lines.append("")

    if projects_touched:
        body_lines.append("## Projects Touched")
        body_lines.append("")
        for p in projects_touched:
            body_lines.append(f"- {p}")
        body_lines.append("")

    body = "\n".join(body_lines) + "\n"
    return _render_frontmatter(fm) + "\n" + body


# ---------------------------------------------------------------------------
# Unified dispatcher
# ---------------------------------------------------------------------------

_TEMPLATE_MAP = {
    "agent": render_agent,
    "guide": render_guide,
    "fact": render_fact,
    "daily": render_daily,
    "log": render_log,
}


def render_template(template_name: str, **kwargs) -> str:
    """Render a named template with provided kwargs.

    Supported names:
        agent  — agent.md profile (calls render_agent)
        guide  — procedural guide note (calls render_guide)
        fact   — durable fact note (calls render_fact)
        daily  — daily aggregate log (calls render_daily)
        log    — checkpoint log note (calls render_log)

    Args:
        template_name: Template name (one of: agent, guide, fact, daily, log)
        **kwargs: Passed through to the specific render function.

    Returns:
        Valid markdown string with YAML frontmatter.

    Raises:
        ValueError: If template_name is not a recognized template.
    """
    if template_name not in _TEMPLATE_MAP:
        raise ValueError(
            f"Unknown template '{template_name}'. "
            f"Available: {', '.join(sorted(_TEMPLATE_MAP))}"
        )
    return _TEMPLATE_MAP[template_name](**kwargs)
