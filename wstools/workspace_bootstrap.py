"""workspace_bootstrap tool — clone template into a new agent folder.

Copy agents/_template/ → agents/<name>/, render agent.md with provided values,
create _index.md stubs, and update the agent registry. Idempotent.
"""

import json
import os
import re
import shutil
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _resolve_vault_root() -> Path:
    """Resolve vault root path from env or default."""
    vault_root = os.getenv("AGENT_WORKSPACE_VAULT_ROOT",
                           os.path.expanduser("~/.hermes/agent-workspace"))
    return Path(vault_root).resolve()


def _render_agent_md(template: str, agent_name: str, role: str,
                     model: str, provider: str, tools: list[str],
                     capabilities: list[str]) -> str:
    """Render agent.md from template.

    The template uses two patterns:
    - Frontmatter: literal empty values (name: "", tools: []) that we replace
    - Body: {{name}}, {{role}}, {{model}}, {{provider}}, {{tools}} placeholders

    Returns the rendered markdown string.
    """
    # Split frontmatter from body
    parts = template.split("---", 2)
    if len(parts) < 3:
        # No frontmatter — do simple replacement
        result = template
    else:
        # Parse frontmatter block (simple line-by-line, not full YAML)
        fm_lines = parts[1].split("\n")
        new_fm_lines = []

        for line in fm_lines:
            # Replace name: "..." → name: "actual-name"
            if re.match(r'^name:\s*"', line):
                new_fm_lines.append(f'name: "{agent_name}"')
            elif re.match(r'^role:\s*"', line):
                new_fm_lines.append(f'role: "{role}"')
            elif re.match(r'^model:\s*"', line):
                new_fm_lines.append(f'model: "{model}"' if model else 'model: ""')
            elif re.match(r'^provider:\s*"', line):
                new_fm_lines.append(f'provider: "{provider}"' if provider else 'provider: ""')
            elif line.strip() == "tools: []":
                if tools:
                    tool_lines = ["tools:"]
                    for t in tools:
                        tool_lines.append(f"  - {t}")
                    new_fm_lines.extend(tool_lines)
                else:
                    new_fm_lines.append(line)
            elif re.match(r'^capabilities:', line) or re.match(r'^\s+-', line):
                # Skip — we handle capabilities after tools
                pass
            elif re.match(r'^memory:', line):
                # Insert capabilities before memory if present
                if capabilities:
                    cap_lines = ["capabilities:"]
                    for c in capabilities:
                        cap_lines.append(f"  - {c}")
                    new_fm_lines.extend(cap_lines)
                new_fm_lines.append(line)
            else:
                new_fm_lines.append(line)

        result = "---\n" + "\n".join(new_fm_lines) + "\n---" + parts[2]

    # Replace body {{placeholders}}
    replacements = {
        "{{name}}": agent_name,
        "{{role}}": role,
        "{{model}}": model,
        "{{provider}}": provider,
        "{{date}}": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "{{tools}}": ", ".join(tools) if tools else "none",
        "{{capabilities}}": ", ".join(capabilities) if capabilities else "none",
    }
    for placeholder, value in replacements.items():
        result = result.replace(placeholder, value)

    return result


def _create_index_stub(path: Path, folder_name: str) -> None:
    """Create a _index.md stub for an empty folder."""
    index_path = path / "_index.md"
    if index_path.exists():
        return
    stub = f"""---
tags: [{folder_name}]
---

# {folder_name.replace('-', ' ').title()}

Index of {folder_name.replace('-', ' ').title()}
"""
    index_path.write_text(stub.strip() + "\n")


def _update_agent_registry(vault_root: Path, agent_name: str) -> bool:
    """Append agent entry to agents/_index.md. Returns False if already exists."""
    registry_path = vault_root / "agents" / "_index.md"
    if not registry_path.exists():
        # Create the registry if it doesn't exist
        registry_path.parent.mkdir(parents=True, exist_ok=True)
        registry_path.write_text("""---
tags: [registry, agents]
---

# Agent Registry

```dataview
TABLE name, role, model, status, created
FROM "agents"
WHERE file.folder != "agents/_template"
FLATTEN file.folder as agent_folder
SORT created DESC
```

## Active Agents

""")

    content = registry_path.read_text()

    # Check if agent is already in the registry
    entry_marker = f"[[{agent_name}/agent|"
    if entry_marker in content or f"- [[{agent_name}/agent" in content:
        return False  # Already registered

    # Append new entry
    link = f"- [[{agent_name}/agent|{agent_name}]]"
    if "## Active Agents" in content:
        # Insert after the ## Active Agents heading, before any trailing blank lines
        if link not in content:
            content = content.rstrip() + f"\n{link}\n"
    else:
        content = content.rstrip() + f"\n\n{link}\n"

    registry_path.write_text(content)
    return True


def workspace_bootstrap_handler(args: dict, **kwargs) -> str:
    """Handle workspace_bootstrap tool calls.

    Creates a new agent folder from _template/.
    """
    agent_name = args.get("name", "").strip().lower().replace(" ", "-")
    role = args.get("role", "").strip()
    model = args.get("model", "").strip()
    provider = args.get("provider", "").strip()
    tools = args.get("tools", [])
    capabilities = args.get("capabilities", [])

    # Validate
    if not agent_name:
        return json.dumps({
            "error": "Agent name is required",
            "hint": "Provide a name like 'code-reviewer' or 'data-scientist'"
        })

    if not role:
        return json.dumps({
            "error": "Role is required",
            "hint": "Describe what the agent does, e.g. 'Reviews PRs for security and style'"
        })

    vault_root = _resolve_vault_root()

    if not vault_root.is_dir():
        return json.dumps({
            "error": f"Vault root not found: {vault_root}",
            "hint": "Ensure the Agent Workspace vault exists at ~/.hermes/agent-workspace/"
        })

    template_dir = vault_root / "agents" / "_template"
    if not template_dir.is_dir():
        return json.dumps({
            "error": f"Template directory not found: {template_dir}",
            "hint": "Ensure agents/_template/ exists in the vault"
        })

    target_dir = vault_root / "agents" / agent_name

    # Idempotency check — refuse to overwrite existing agent
    if target_dir.exists():
        return json.dumps({
            "error": f"Agent folder already exists: agents/{agent_name}/",
            "exists": True,
            "hint": "Use a different name or remove the existing folder first"
        })

    # Folders to create
    subfolders = [
        "knowledge/facts",
        "knowledge/guides",
        "log",
        "projects",
    ]

    try:
        # Copy template (only the agent.md file)
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(template_dir / "agent.md", target_dir / "agent.md")

        # Create subfolder structure
        folders_created = []
        for sub in subfolders:
            sub_path = target_dir / sub
            sub_path.mkdir(parents=True, exist_ok=True)
            folders_created.append(f"agents/{agent_name}/{sub}/")
            # Create _index.md stub
            folder_basename = Path(sub).name
            _create_index_stub(sub_path, folder_basename)

        # Render agent.md with provided values
        agent_file = target_dir / "agent.md"
        template_content = agent_file.read_text()

        rendered = _render_agent_md(
            template_content,
            agent_name=agent_name,
            role=role,
            model=model,
            provider=provider,
            tools=tools,
            capabilities=capabilities,
        )

        agent_file.write_text(rendered)

        # Update agent registry
        registry_updated = _update_agent_registry(vault_root, agent_name)

        return json.dumps({
            "agent_path": f"agents/{agent_name}/",
            "agent_file": f"agents/{agent_name}/agent.md",
            "folders_created": folders_created,
            "registry_updated": registry_updated,
            "template": "agents/_template/agent.md",
        })

    except OSError as e:
        # Clean up on failure
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        return json.dumps({
            "error": f"Failed to bootstrap agent: {e}",
            "detail": str(e)
        })


# Tool schema for LLM consumption
WORKSPACE_BOOTSTRAP_SCHEMA = {
    "name": "workspace_bootstrap",
    "description": (
        "Create a new agent folder in the Agent Workspace vault by cloning "
        "the _template. Copies agents/_template/ → agents/<name>/, renders "
        "agent.md with provided values, creates _index.md stubs in subfolders, "
        "and updates the agent registry. Idempotent — refuses to overwrite "
        "an existing agent."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Agent folder name, e.g. 'code-reviewer' or 'data-scientist'. Lowercase, hyphens for spaces."
            },
            "role": {
                "type": "string",
                "description": "One-line role description, e.g. 'Reviews PRs for security, style, and correctness'"
            },
            "model": {
                "type": "string",
                "description": "Default model name, e.g. 'pro', 'claude-sonnet-4', 'gpt-4o'"
            },
            "provider": {
                "type": "string",
                "description": "Provider name, e.g. 'custom', 'anthropic', 'openrouter'"
            },
            "tools": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tool names available to this agent, e.g. ['terminal', 'web_search', 'memory']"
            },
            "capabilities": {
                "type": "array",
                "items": {"type": "string"},
                "description": "High-level capabilities, e.g. ['git-workflow', 'code-review', 'security-audit']"
            },
        },
        "required": ["name", "role"],
    },
}

# Register with plugin's tool registry
from wstools.registry import registry
registry.register(
    name="workspace_bootstrap",
    toolset="workspace",
    schema=WORKSPACE_BOOTSTRAP_SCHEMA,
    handler=workspace_bootstrap_handler,
    description="Create a new agent in the workspace vault",
    emoji="🏗️",
)
