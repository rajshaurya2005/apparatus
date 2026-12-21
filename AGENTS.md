# AGENTS.md

Workflows: `.agents/skills/apparatus/SKILL.md`.

## Structure
- `harness/`: stdlib-only Python 3.11+ core engine and `_templates/` starter assets.
- `plugins/{providers,tools,hooks,stores,extensions}/`: unified workspace plugins.
- `tests/`: `unittest` suite mirroring `harness/` and `plugins/`.
- `docs/`, `examples/`: architecture reference and runnable recipes.

## Rules
- Zero third-party deps in `harness/`; exclude top-level `plugins*` from wheels.
- Single `plugins/` tier; explicit opt-in via `agent.toml` only (no auto-discovery).
- Exactly 5 protocols: `Provider`, `Tool`, `Hook`, `Store`, `Extension`.
- Keep core free of retries, sandboxing, approval gates, compaction, circuit breakers, or servers.
- Mirror starter workspace/plugins byte-for-byte into `harness/_templates/` (no dotfiles or `__init__.py`).

## Standard & Verification
Flat, concise functions with PEP 257 docstrings; pass Ruff and Pyright (`standard`) per `pyproject.toml`.
```bash
ruff check . && ruff format --check . && pyright && python -m unittest discover -s tests -p "test_*.py"
```
