---
name: apparatus
description: Develop, extend, test, or operate the apparatus agent harness repo (core engine, plugins, templates, config, CLI).
---

# Apparatus Repo Skill

See `AGENTS.md` for repo rules and `pyproject.toml` for Ruff/Pyright settings.

## Core Edits (`harness/`)
- Public exports live in `harness/__init__.py`.
- `harness/loader.py`: `extends` (`deep_merge`; lists replace), `@./` / `@../` / `@/` file reads (no `${ENV}` expansion inside loaded files), strict `${ENV}` expansion, isolated synthetic-namespace plugin imports.
- `harness/_templates/AGENTS.md` is workspace-facing and intentionally differs from root `AGENTS.md`.

## Plugins (Add / Modify)
- Place `<name>.py` or `<name>/__init__.py` under `plugins/{providers,tools,hooks,stores,extensions}/`.
- Loader export order (`harness/loader.py`): explicit `mod:symbol`, module `Tool` instances (when no kwargs), then `create` / `Plugin` / `plugin`.
- Declare third-party deps via PEP 723 `# /// script` header (single `.py`) or `plugin.toml` (`dependencies = [...]`, `slot = "<slot>"`) for folder plugins; mirror starter optional extras in `pyproject.toml`.
- Wire explicitly in `agent.toml` (`[provider]`, `[store]`, `tools`, `hooks`, `extensions` as `"slot.name"` or `{ use = "slot.name", ... }`).
- Template sync: mirror starter `plugins/**/*.py`, `agent.toml`, `agents/researcher.toml`, `prompts/default.md`, and `skills/example-skill/SKILL.md` byte-for-byte into `harness/_templates/` (no dotfiles or `__init__.py`), update `plugins.lock.json`, and update plugin count in `tests/test_cli.py` if adding/removing a starter plugin.

## Verification Gates
```bash
ruff check . && ruff format --check . && pyright
python -m unittest discover -s tests -p "test_*.py"
python -m unittest tests.test_cli.TestInitAndTemplates.test_templates_match_repo_plugins_with_no_drift
```
