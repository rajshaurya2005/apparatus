# Contributing to apparatus

Keep PRs small, focused, and aligned with [`AGENTS.md`](AGENTS.md) and [`pyproject.toml`](pyproject.toml).

## Setup & Verification

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && pyright
python -m unittest discover -s tests -p "test_*.py"
diff -ru -x __pycache__ plugins harness/_templates/plugins
```

## Pull Request Policy

1. Open an issue first for architectural or protocol changes.
2. Mirror starter workspace/plugin edits byte-for-byte into `harness/_templates/` and update `plugins.lock.json` when starter plugins or deps change.
3. Add `unittest` coverage and keep docs accurate to code changes.
