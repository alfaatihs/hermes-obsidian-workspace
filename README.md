# Hermes Obsidian Workspace Plugin

A Hermes Agent plugin that turns an Obsidian vault into a first-class toolset for AI agents. Read, write, search, bootstrap, and coordinate — all through a shared vault filesystem.

## Tools

| Tool | Description |
|---|---|
| `workspace_read` | Read any vault note with parsed frontmatter + body |
| `workspace_write` | Create/update notes with convention validation |
| `workspace_search` | Full-text + tag + frontmatter search across the vault |
| `workspace_list` | List vault contents with smart views (agents, projects, guides) |
| `workspace_bootstrap` | Create a new agent folder from template |
| `workspace_log` | Per-task checkpoint log with timestamped+slugged filenames |
| `workspace_daily_log` | End-of-day aggregate log with gap detection |

## Install

```bash
hermes plugins install hermes-obsidian-workspace
```

Or copy to `~/.hermes/plugins/hermes-agent-workspace/`.

## Configure

The plugin auto-discovers `~/.hermes/agent-workspace/` as the vault root. Override with:

```yaml
# config.yaml
agent_workspace:
  vault_root: /path/to/your/vault
```

## Companion Skill

A companion skill at `skills/agent-workspace/SKILL.md` provides deep workspace conventions. Load with:

```bash
hermes -s agent-workspace
```

## Vault Structure

```
~/.hermes/agent-workspace/
├── AGENTS.md           ← Auto-injected into system prompt
├── Home.md             ← Vault index
├── shared/             ← Tools, APIs, guides (all agents read)
├── agents/<name>/      ← Per-agent identity, knowledge, logs, projects
├── log/                ← Personal notes + agent daily logs
├── inbox/              ← Quick capture
└── archive/            ← Cold storage
```

## License

MIT
