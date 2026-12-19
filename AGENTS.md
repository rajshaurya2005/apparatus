# AGENTS.md

## Repo Map
- `harness/`: zero-dependency Python 3.11+ core engine (stdlib only, no runtime plugins).
  - `types.py` — immutable `Part`/event records, mutable `Message` & `RunContext`.
  - `protocols.py` — `ToolSchema` and 5 `@runtime_checkable` protocols (`Provider`, `Tool`, `Hook`, `Store`, `Extension`).
  - `schema.py` — `@tool` decorator, `FunctionTool`, JSON Schema builder, arg validation.
  - `loader.py` — TOML config (`extends`, `@file`, strict `${ENV}`), `deep_merge`, isolated plugin loader.
  - `loop.py` — `_MemoryStore` and `Harness` async loop (`stream`, `run`, `run_sync`).
  - `workspace.py`, `cli.py`, `_templates/` — workspace init, plugin lifecycle, CLI, static templates.
- `plugins/{providers,tools,hooks,stores,extensions}/`: unified workspace plugin tree (single `.py` or `<name>/__init__.py`).
- `tests/`: `unittest` suite mirroring `harness/` and `plugins/`.

## Architectural Invariants
- Zero third-party dependencies in `harness/` (`dependencies = []`); never ship `plugins*` in wheels.
- Single unified `plugins/` tier (no `builtins/`); explicit opt-in via `agent.toml` only (zero auto-discovery).
- Keep exactly 5 protocols: `Provider`, `Tool`, `Hook`, `Store`, `Extension`.
- Keep core free of retries, sandboxing, approval gates, compaction, circuit breakers, or servers.

## Code Standard
- Strictly follow `misc/python-clean-code-standard.md`:
  - Flat control flow: guard clauses first, max 3 nested blocks (`PLR1702`), zero `else`/`elif` after exits (`RET505`–`RET508`).
  - Keep functions concise: `C901 <= 10`, `<= 40` statements, `<= 10` branches, `<= 6` returns.
  - Zero inline *what*/*how* comments, zero commented-out code (`ERA001`), concise PEP 257 docstrings.
  - Prefer `@tool`/module functions over single-method classes; use keyword-only `*` options; no `utils.py`/`helpers.py`.

## Verification
```bash
ruff check .
ruff format --check .
pyright
python -m unittest discover -s tests -p "test_*.py"
```
