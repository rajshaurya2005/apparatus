# apparatus — Architecture & Reference

Ultra-lightweight, general-purpose, provider-agnostic Python 3.11+ agent harness.

## Design Principles

- **Zero-dependency core:** `harness/` uses Python 3.11+ stdlib only (`dependencies = []`) and packages zero runtime plugins.
- **Unified `plugins/` ownership:** Starter, custom, and remote plugins live as equal peers under `plugins/{providers,tools,hooks,stores,extensions}/` (single `.py` or `<name>/__init__.py`).
- **Explicit opt-in:** One declarative `agent.toml` wires the agent — zero auto-discovery.
- **5 protocols only:** `Provider`, `Tool`, `Hook`, `Store`, `Extension` (only `Provider` is required).
- **CLI-first:** Minimal terminal CLI; GUIs, TUIs, and servers consume `harness.stream()` externally.

## Packaging Contract (`pyproject.toml`)

- `requires-python = ">=3.11"`, `dependencies = []`, `license = "MIT"`, script `harness = "harness.cli:main"`.
- Optional extras: `httpx`, `anthropic`, `google`, `mcp`, `dev`.
- Wheel includes `harness*` and package data `harness/_templates/**/*`; excludes `harness._templates*` as an importable package and never ships top-level `plugins/`.

## What Core Leaves Out

Capabilities intentionally excluded from `harness/` map onto plugins or external consumers without core changes:

| Capability | Target Layer | Mapping |
| :--- | :--- | :--- |
| **Provider Retries & Fallback Routing** | `plugins/providers/` | Wrapper `Provider` (`providers.retry` / `providers.router`) |
| **Workspace Path Jail & Sandboxing** | `plugins/hooks/` or `plugins/tools/` | `before_tool` returning `Deny`, or sandboxed shell tool |
| **Approval / Permission Gates** | `plugins/hooks/` | `before_tool` hook (see [`../examples/approval_hook.py`](../examples/approval_hook.py)) |
| **Context Compaction & Output Truncation** | `plugins/hooks/` | `before_model` summarizes turns; `after_tool` truncates output |
| **Doom-Loop & Token/Cost Circuit Breakers** | `plugins/hooks/` | Track calls or cumulative `Usage`, return `Deny` on threshold |
| **Prompt Caching Breakpoints** | `plugins/providers/` + `Message.meta` | Annotate messages via `Message.meta` (supported by `providers.anthropic`) |
| **Checkpointing & Git Worktrees** | `plugins/extensions/` or `plugins/hooks/` | Snapshot workspace per turn; isolate subagents via `RunContext.workspace` |
| **Plan Mode & Verification Loops** | `plugins/hooks/` | `before_tool` blocks writes; `after_tool` runs lint/tests |
| **Cross-Session Memory (Vector DB / Notes)** | `plugins/extensions/` | `before_model` injection hook + memory tools |
| **Background Daemons / Tasks** | `plugins/extensions/` | Async `spawn`/`status`/`kill` tools + cleanup in `teardown()` |
| **Shell-Script Hooks** | `plugins/hooks/` | Subprocess wrapper implementing `Hook.on()` |
| **GUI / TUI / HTTP / SSE Server** | External consumer | Consumes `harness.stream()` directly (see [`../examples/stream_server.py`](../examples/stream_server.py)) |

## Reference Index

| Document | Scope |
| :--- | :--- |
| [core-types-and-loop.md](core-types-and-loop.md) | Data types, async loop sequence, lifecycle, signals |
| [config-and-loader.md](config-and-loader.md) | TOML schema, `extends`, `@./file`, `${ENV}`, plugin loader, lockfile |
| [providers.md](providers.md) | Streaming contract, wire mappings, starter adapters |
| [tools.md](tools.md) | `@tool` schema/validation, `ctx` injection, starter tools, subagents |
| [hooks.md](hooks.md) | Interception model, lifecycle events, context shaping, `hooks.logger` |
| [stores.md](stores.md) | Async persistence, `_MemoryStore`, `stores.jsonl` format |
| [extensions.md](extensions.md) | `Extension` lifecycle, `extensions.skills`, `extensions.mcp` |
