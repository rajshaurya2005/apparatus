# AGENTS.md

Repo skill: `.agents/skills/apparatus/SKILL.md` (workflows for core, plugins, template sync, CLI).

## Repo Map
- `harness/`: zero-dependency Python 3.11+ core engine (stdlib only, no runtime plugins).
  - `types.py` — immutable `Part`/event records, mutable `Message` & `RunContext`.
  - `protocols.py` — `ToolSchema` and 5 `@runtime_checkable` protocols (`Provider`, `Tool`, `Hook`, `Store`, `Extension`).
  - `schema.py` — `@tool` decorator, `FunctionTool`, JSON Schema builder, arg validation.
  - `loader.py` — TOML config (`extends`, `@file`, strict `${ENV}`), `deep_merge`, isolated plugin loader.
  - `loop.py` — `_MemoryStore` and `Harness` async loop (`stream`, `run`, `run_sync`).
  - `workspace.py`, `cli.py`, `_templates/` — workspace init, plugin lifecycle, CLI, static templates.
- `plugins/{providers,tools,hooks,stores,extensions}/`: unified workspace plugin tree (single `.py` or `<name>/__init__.py`).
- `docs/`, `examples/`: architecture reference (`docs/index.md`) and runnable recipes.
- `tests/`: `unittest` suite mirroring `harness/` and `plugins/`.

## Architectural Invariants
- Zero third-party deps in `harness/` (`dependencies = []`); never ship top-level `plugins*` in wheels.
- Single unified `plugins/` tier (no `builtins/`); explicit opt-in via `agent.toml` only (zero auto-discovery).
- Keep exactly 5 protocols: `Provider`, `Tool`, `Hook`, `Store`, `Extension`.
- Keep core free of retries, sandboxing, approval gates, compaction, circuit breakers, or servers.
- Mirror starter `plugins/`, `agent.toml`, `agents/researcher.toml`, `prompts/default.md`, and `skills/example-skill/SKILL.md` byte-for-byte into `harness/_templates/` (no dotfiles or `__init__.py` in `_templates/`).

## Code Standard (`pyproject.toml`)
- Flat control flow: guard clauses first, max 3 nested blocks, no `else`/`elif` after exits (`RET`).
- Concise functions: `C901 <= 10`, `<= 40` statements, `<= 10` branches, `<= 6` returns.
- Zero commented-out code (`ERA`), concise PEP 257 docstrings, Pyright `standard` clean.

## Verification
```bash
ruff check .
ruff format --check .
pyright
python -m unittest discover -s tests -p "test_*.py"
```
