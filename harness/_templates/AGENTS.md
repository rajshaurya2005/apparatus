# AGENTS.md

## Workspace Map
- `agent.toml`: primary declarative agent config (explicit opt-in; supports `extends`, `@./file`, strict `${ENV}`).
- `plugins/`: unified workspace plugins (single `.py` file or `<name>/__init__.py` folder; zero auto-discovery).
  - `providers/` — model adapters (`openai_compat`, `anthropic`, `google`).
  - `tools/` — callable tools (`read`, `write`, `edit`, `shell`, `subagent`).
  - `hooks/` — lifecycle interceptors (`logger`).
  - `stores/` — session persistence (`jsonl`).
  - `extensions/` — dynamic tool/hook registrars (`skills`, `mcp`).
- `prompts/`: reusable system prompts (e.g. `prompts/default.md` loaded via `@./prompts/default.md`).
- `skills/`: progressive-disclosure playbooks (`skills/<name>/SKILL.md` loaded via `extensions.skills`).
- `agents/`: profile override configs (e.g. `agents/researcher.toml` extending `../agent.toml`).
- `plugins.lock.json`: provenance & declared deps for starter/remote plugins (absent = custom plugin).
- `sessions/`: append-only JSONL session ledgers written by `stores.jsonl`.

## CLI Commands
```bash
harness "prompt"                    # Single-shot run (prints [session: <id>])
harness --chat                      # Interactive multi-turn REPL (/exit, /quit, EOF)
harness --resume [ID] ["prompt"]    # Resume latest or specific session
harness -s <id> -c <cfg> -w <dir>   # Explicit session, config, or workspace override
harness sessions                    # List stored sessions with usage and lineage
harness init                        # Scaffold starter workspace files
harness plugin list                 # Inspect installed plugins, origins, refs, deps
harness plugin add <src> [--slot S] # Copy starter, local, or git plugin into plugins/
harness plugin rm <slot.name>       # Remove plugin & config entry (--force for provider)
harness plugin prune                # Delete unused locked plugins (preserves custom)
```
