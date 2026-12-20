## Summary

- What changed and why (1–3 bullets).

## Checklist

- [ ] `uvx ruff check . && uvx ruff format --check .` passes
- [ ] `uvx pyright` passes
- [ ] `python3 -m unittest discover -s tests -p "test_*.py"` passes
- [ ] Starter `plugins/` / workspace template edits mirrored to `harness/_templates/` (`diff -ru -x __pycache__ plugins harness/_templates/plugins`)
- [ ] Zero third-party dependencies added to `harness/`
