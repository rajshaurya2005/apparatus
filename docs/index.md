# apparatus — Architecture & Reference

Ultra-lightweight, general-purpose, provider-agnostic Python 3.11+ agent harness.

## Design Principles

- **Zero-dependency core:** `harness/` uses Python 3.11+ stdlib only (`dependencies = []`). Core packages zero runtime plugins.
- **Unified `plugins/` ownership:** Starter, custom, and remote plugins live as equal peers under workspace `plugins/{providers,tools,hooks,stores,extensions}/` (single `.py` file or `<name>/__init__.py` folder).
- **Single-config control:** One declarative `agent.toml` wires the entire agent. Explicit opt-in only — zero auto-discovery.
- **5 plugin interfaces only:** `Provider`, `Tool`, `Hook`, `Store`, and `Extension`. Only `Provider` is required to run.
- **CLI-first:** Minimal terminal CLI (`single-shot`, `--chat`, `--resume`, `sessions`, `init`, `plugin`, `--version`). GUIs, TUIs, and HTTP servers consume `harness.stream()` externally.
- **Flat, hackable modules:** Small stdlib modules with strict Ruff complexity/nesting caps and Pyright `standard` checks in `pyproject.toml`.

## System Architecture

```mermaid
flowchart LR
    CLI["CLI / Python Caller"] --> Core["harness/ (Zero-Dep Core)"]
    Config["agent.toml + agents/*.toml"] --> Loader["harness/loader.py"]
    Prompts["prompts/*.md"] --> Loader
    Loader --> Core

    Core --> Provider["Provider (stream)"]
    Core --> Tool["Tool (run)"]
    Core --> Hook["Hook (on)"]
    Core --> Store["Store (load / save / record / list_sessions)"]
    Core --> Ext["Extension (setup / teardown)"]

    subgraph UnifiedPlugins["Workspace plugins/"]
        Provider --- PFiles["providers/ (openai_compat, anthropic, google)"]
        Tool --- TFiles["tools/ (read, write, edit, shell, subagent)"]
        Hook --- HFiles["hooks/ (logger)"]
        Store --- SFiles["stores/ (jsonl -> sessions/*.jsonl)"]
        Ext --- EFiles["extensions/ (skills, mcp)"]
    end

    EFiles -. "registers dynamically" .-> Tool
    EFiles -. "registers dynamically" .-> Hook
```

## Repository & Workspace Layout

```text
apparatus/
├── pyproject.toml                  # Core packaging (`include = ["harness*"]`), optional extras
├── README.md                       # Overview & quickstarts
├── AGENTS.md                       # Repo navigation map for coding agents
├── agent.toml                      # Primary agent configuration (explicit opt-in)
├── plugins.lock.json               # Provenance for starter/remote plugins (absent = custom)
├── agents/researcher.toml          # Profile override (`extends = "../agent.toml"`)
├── prompts/default.md              # Baseline general-purpose system prompt
├── skills/example-skill/SKILL.md   # Progressive-disclosure skill example
├── docs/                           # Architecture & reference documentation
├── examples/                       # Small runnable recipes
├── harness/                        # Zero-dep core ONLY (no runtime plugins)
│   ├── __init__.py                 # Public exports & __version__
│   ├── __main__.py                 # `python -m harness` entrypoint
│   ├── types.py                    # Parts, Message, Usage, Response, Event, Deny, RunContext, SessionInfo, RunResult
│   ├── protocols.py                # ToolSchema, Provider, Tool, Hook, Store, Extension
│   ├── schema.py                   # @tool decorator, FunctionTool, JSON Schema builder, arg validation
│   ├── loader.py                   # TOML config, extends, @file, strict ${ENV}, isolated plugin loader
│   ├── loop.py                     # _MemoryStore, Harness orchestration & async agent loop
│   ├── workspace.py                # Workspace init & plugin lifecycle (add, rm, prune, lockfile, TOML edits)
│   ├── cli.py                      # Thin CLI entrypoint
│   └── _templates/                 # Static starter workspace files copied by `harness init`
├── plugins/                        # Unified workspace plugins (12 starters)
└── tests/                          # unittest suite
```

## Packaging Contract (`pyproject.toml`)

- `requires-python = ">=3.11"`, `dependencies = []`, `license = "MIT"`.
- Optional extras: `httpx`, `anthropic`, `google`, `mcp`, `dev`.
- Console script: `harness = "harness.cli:main"`.
- Wheel includes `harness*` and package data `harness/_templates/**/*`; excludes `harness._templates*` as an importable package and never ships top-level `plugins/`.

## Starter Plugin Inventory (12)

| Slot | Starter Plugins | Required |
| :--- | :--- | :---: |
| `providers/` | `providers.openai_compat`, `providers.anthropic`, `providers.google` | 1 (`[provider]`) |
| `tools/` | `tools.read`, `tools.write`, `tools.edit`, `tools.shell`, `tools.subagent` | Optional |
| `hooks/` | `hooks.logger` | Optional |
| `stores/` | `stores.jsonl` | Optional (defaults to `_MemoryStore`) |
| `extensions/` | `extensions.skills`, `extensions.mcp` | Optional |

## Reference Index

| Document | Scope |
| :--- | :--- |
| [core-types-and-loop.md](core-types-and-loop.md) | Core modules, data types, async loop sequence, lifecycle, CLI |
| [config-and-loader.md](config-and-loader.md) | TOML schema, `extends`, `@./file`, `${ENV}`, isolated plugin loader, lockfile |
| [providers.md](providers.md) | `Provider` protocol, streaming contract, `openai_compat` / `anthropic` / `google` |
| [tools.md](tools.md) | `Tool` protocol, `@tool` schema/validation, `ctx` injection, 5 starter tools |
| [hooks.md](hooks.md) | `Hook` interception model, lifecycle events, context shaping, `hooks.logger` |
| [stores.md](stores.md) | `Store` protocol, `_MemoryStore`, append-only `stores.jsonl`, lossless serialization |
| [extensions.md](extensions.md) | `Extension` lifecycle, `extensions.skills` (`SKILL.md`), `extensions.mcp` |
| [roadmap.md](roadmap.md) | Non-goals excluded from core and their plugin-layer mappings |
