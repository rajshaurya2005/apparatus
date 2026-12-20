# Contributing to apparatus

Keep PRs small, focused, and aligned with the core invariants in [`AGENTS.md`](AGENTS.md).

## Core Invariants

- **Zero core dependencies:** `harness/` uses Python 3.11+ stdlib only (`dependencies = []` in `pyproject.toml`). Never ship top-level `plugins/` in wheels.
- **Five protocols only:** `Provider`, `Tool`, `Hook`, `Store`, `Extension`. New capabilities belong in `plugins/`, not core.
- **Explicit opt-in:** Wire plugins in `agent.toml` only — no auto-discovery or implicit loading.
- **Template parity:** Any edit to starter `plugins/`, `agent.toml`, `agents/researcher.toml`, `prompts/default.md`, or `skills/example-skill/SKILL.md` **must** be mirrored byte-for-byte into `harness/_templates/` (zero dotfiles or `__init__.py` under `_templates/`), with `plugins.lock.json` updated when starter plugins or their PEP 723 deps change.

## Code Constraints (`pyproject.toml`)

- Flat control flow: guard clauses first, max 3 nested blocks, no `else`/`elif` after exits (`RET`).
- Small functions: `C901 <= 10`, `<= 40` statements, `<= 10` branches, `<= 6` returns.
- Zero commented-out code (`ERA`), concise PEP 257 docstrings on public APIs, Pyright `standard` clean.

## Local Setup & Verification

```bash
pip install -e ".[dev]"
uvx ruff check .
uvx ruff format --check .
uvx pyright
python3 -m unittest discover -s tests -p "test_*.py"
diff -ru -x __pycache__ plugins harness/_templates/plugins
```

## Pull Request Policy

1. Open an issue first for architectural or protocol changes.
2. Include unit tests (`unittest`) covering new behavior and edge cases.
3. Ensure all verification gates above pass before requesting review.
4. Keep docs (`README.md`, `docs/`, `AGENTS.md`) accurate to code changes.
