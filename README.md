<p align="center">
  <img src="assets/logo.png" alt="apparatus logo" width="160" />
</p>

# apparatus

**Ultra-lightweight, zero-dependency, provider-agnostic Python 3.11+ agent harness.**

[![CI](https://github.com/rajshaurya2005/apparatus/actions/workflows/ci.yml/badge.svg)](https://github.com/rajshaurya2005/apparatus/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Core Deps: 0](https://img.shields.io/badge/core%20deps-0-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

Five `@runtime_checkable` protocols. One declarative `agent.toml`. Copy-in `plugins/` ownership (starter, custom, and remote plugins live as equal peers you own and edit). Core ships zero third-party dependencies and zero runtime plugins.

```mermaid
flowchart LR
    Caller["CLI / Python Caller"] --> Core["harness/ (Zero-Dep Core)"]
    Config["agent.toml + @./prompts"] --> Loader["harness/loader.py"]
    Loader --> Core
    Core --> P["Provider"]
    Core --> T["Tool"]
    Core --> H["Hook"]
    Core --> S["Store"]
    Core --> E["Extension"]
    E -. "registers" .-> T
    E -. "registers" .-> H
```

## 15-Second CLI Quickstart

```bash
pip install "apparatus[httpx] @ git+https://github.com/rajshaurya2005/apparatus.git"
export OPENAI_API_KEY="sk-..."
harness init
harness "Summarize README.md"
```

Installing `apparatus` provides the `harness` CLI and `harness` Python module. Optional extras: `httpx` (OpenAI-compatible), `anthropic`, `google`, `mcp`, `dev`.

## Python Quickstart

```python
from harness import Harness, tool


@tool
def add(a: int, b: int) -> str:
    """Add two integers."""
    return str(a + b)


h = Harness.from_config("agent.toml")
h.add_tool(add)
print(h.run_sync("What is 19 + 23?").text)
```

## Declarative Config (`agent.toml`)

Explicit opt-in only (zero auto-discovery). Supports `@./file` prompt reads, strict `${ENV}` expansion, and `extends` profile inheritance:

```toml
# agent.toml
system_prompt = "@./prompts/default.md"
max_turns = 25
tools = ["tools.read", "tools.edit", { use = "tools.shell", timeout = 30 }]
hooks = [{ use = "hooks.logger", level = "info" }]
extensions = [{ use = "extensions.skills", dir = "./skills" }]

[provider]
use = "providers.openai_compat"   # or providers.anthropic / providers.google
model = "gpt-5"
base_url = "https://api.openai.com/v1"
api_key = "${OPENAI_API_KEY}"

[store]
use = "stores.jsonl"
path = "./sessions"
```

Child profiles override via `extends = "../agent.toml"` (dicts deep-merge, lists replace — see [`agents/researcher.toml`](agents/researcher.toml)).

## Five Protocols

| Protocol | Interface | Role | Required |
| :--- | :--- | :--- | :---: |
| `Provider` | `stream(messages, tools) -> AsyncIterator[Event \| Response]` | Wire-protocol model adapter | Yes |
| `Tool` | `schema: ToolSchema`, `run(...) -> str \| list[Text \| Media]` | Model-callable capability (`@tool` or class) | No |
| `Hook` | `on(event, ctx) -> Event \| Deny \| None` | Observe, rewrite, or block lifecycle events | No |
| `Store` | `load`, `save`, `record`, `list_sessions` | Async session history & trace persistence | No |
| `Extension` | `setup(harness)`, `teardown()` | Stateful bundle registering tools/hooks | No |

## Starter Plugins (12)

Copied into your workspace `plugins/` by `harness init` — edit, fork, or delete freely:

| Slot | Plugins | Optional Extra |
| :--- | :--- | :--- |
| `providers/` | `providers.openai_compat`, `providers.anthropic`, `providers.google` | `httpx`, `anthropic`, `google` |
| `tools/` | `tools.read`, `tools.write`, `tools.edit`, `tools.shell`, `tools.subagent` | — (stdlib) |
| `hooks/` | `hooks.logger` | — (stdlib) |
| `stores/` | `stores.jsonl` (omitting `[store]` uses in-memory `_MemoryStore`) | — (stdlib) |
| `extensions/` | `extensions.skills` (`SKILL.md`), `extensions.mcp` (stdio & HTTP/SSE) | `mcp` (for `mcp`) |

## CLI Reference

| Command | Action |
| :--- | :--- |
| `harness "prompt"` | Single-shot run (prints `[session: <id>]` for new sessions) |
| `harness --chat` | Interactive multi-turn REPL (`/exit`, `/quit`, EOF) |
| `harness --resume [ID] ["prompt"]` | Resume latest or explicit session |
| `harness -c CFG -s ID -w DIR` | Override config path, session ID, or workspace directory |
| `harness -V` / `--version` | Print installed `apparatus` version |
| `harness sessions` | List stored sessions (`model`, `messages`, `tokens`, `stop_reason`, `parent`) |
| `harness init [path] [--force]` | Scaffold starter `plugins/`, `agent.toml`, `prompts/`, `skills/`, `plugins.lock.json` |
| `harness plugin list` | Show installed plugins, origins (`starter`/`git@...`/`custom`), active refs, deps |
| `harness plugin add <src> [--slot S] [--force]` | Install starter, local path, or git plugin into `plugins/` & `agent.toml` |
| `harness plugin rm <slot.name> [--force]` | Remove plugin from `plugins/`, lockfile, and `agent.toml` (`--force` for provider) |
| `harness plugin prune` | Delete unused locked plugins (never touches custom plugins) |

## What Core Leaves Out

Core stays small, readable, and general-purpose by pushing policy to plugins or external consumers:

- **No retries, fallback routing, compaction, circuit breakers, or servers in core** — implement as `Provider`/`Hook` plugins or consume `harness.stream()` externally (see [`docs/index.md`](docs/index.md#what-core-leaves-out)).
- **No sandboxing or approval gates built in:**

> [!WARNING]
> `tools.shell` executes commands via `asyncio.create_subprocess_shell` with your full OS privileges, and file tools do not enforce a path jail. For untrusted workloads, run inside a container/VM/sandbox and attach a `before_tool` approval or guard hook (see [`SECURITY.md`](SECURITY.md) and [`examples/approval_hook.py`](examples/approval_hook.py)).

## How It Compares

| Project | Stack | Core Footprint | Extensibility Model | Primary Surface | Best Fit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **apparatus** | Python 3.11+ | 0 core deps (stdlib) | 5 protocols + copy-in `plugins/` + `agent.toml` | CLI + `stream()` API | Minimal, hackable, provider-agnostic harness you own |
| **Pi** | TypeScript | Node runtime + deps | Coding-agent extensions & skills | Interactive TUI / CLI | Terminal coding workflows with rich built-in TUI |
| **smolagents** | Python | HF ecosystem deps | Code-first & tool-calling agents + sandboxes | Python library / CLI | Sandboxed Python code-execution agents |
| **Pydantic AI** | Python | Pydantic + model SDKs | Typed DI, structured outputs, graphs, evals | Python library | Production typed AI applications |
| **Cline** | TypeScript | VS Code extension | IDE tools, MCP, built-in approval UI | VS Code GUI | Human-in-the-loop coding inside an IDE |

## Docs & Resources

- Architecture & reference: [`docs/index.md`](docs/index.md)
- Runnable recipes: [`examples/`](examples/) (`approval_hook.py`, `stream_server.py`, `custom_tool.py`)
- Coding-agent guides: [`AGENTS.md`](AGENTS.md) · [`.agents/skills/apparatus/SKILL.md`](.agents/skills/apparatus/SKILL.md)
- Community & security: [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`CHANGELOG.md`](CHANGELOG.md)
