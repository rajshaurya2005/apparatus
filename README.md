# apparatus

Ultra-lightweight, general-purpose, provider-agnostic Python 3.11+ agent harness.

## Design Principles

- **Zero-dependency core:** Python 3.11+ stdlib only (`dependencies = []`). Core packages zero runtime plugins.
- **Unified `plugins/` ownership:** Starter, custom, and downloaded plugins live as equal peers under `plugins/{providers,tools,hooks,stores,extensions}/`.
- **Single-config control:** One declarative `agent.toml` wires the entire agent with explicit opt-in only.
- **5 plugin interfaces:** `Provider`, `Tool`, `Hook`, `Store`, and `Extension`. Only `Provider` is required to run.
- **CLI-first:** Minimal terminal interface; GUIs, TUIs, and HTTP servers consume `harness.stream()` externally.
- **Human- and agent-modifiable:** Small, flat modules designed to be read, swapped, or removed cleanly.

## Install & CLI

```bash
pip install -e ".[httpx]"   # optional extras: httpx, anthropic, google, mcp, dev
harness init                # scaffold agent.toml, starter plugins/, and plugins.lock.json
harness "Summarize README.md"
harness --chat
harness sessions
harness plugin list
```

## Python Quickstart

```python
from harness import Harness, tool


@tool
def add(a: int, b: int) -> str:
    """Add two integers."""
    return str(a + b)


# Build from agent.toml or construct directly with any Provider
# result = Harness.from_config("agent.toml").run_sync("Summarize README.md")
```

## Development

Agent instructions: `AGENTS.md` and `.agents/skills/apparatus/SKILL.md`.

```bash
ruff check .
ruff format --check .
pyright
python -m unittest discover -s tests -p "test_*.py"
```
