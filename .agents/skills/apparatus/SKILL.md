---
name: apparatus
description: Develop, extend, test, or operate the apparatus agent harness repo (core engine, plugins, templates, config, CLI).
---

# Apparatus Repo Skill

## Layout
- `harness/`: stdlib-only core (`types.py`, `protocols.py`, `schema.py`, `loader.py`, `loop.py`, `workspace.py`, `cli.py`, `__main__.py`).
- `harness/_templates/`: static starter workspace files shipped as package data (never imported; zero dotfiles or `__init__.py`).
- `plugins/{providers,tools,hooks,stores,extensions}/`: unified starter/custom/remote plugins (`<name>.py` or `<name>/__init__.py`).
- `agent.toml`, `agents/researcher.toml`, `prompts/default.md`, `skills/example-skill/SKILL.md`, `plugins.lock.json`: workspace config, starter assets, lockfile.
- `docs/`, `examples/`: architecture reference (`docs/index.md`) and small runnable recipes (`approval_hook.py`, `stream_server.py`, `custom_tool.py`).
- `tests/`: `unittest` suite (`test_types_protocols`, `test_schema`, `test_loader`, `test_loop`, `test_providers`, `test_tools`, `test_hooks_and_stores`, `test_extensions`, `test_cli`, `test_e2e`).

## Invariants
- `harness/` has zero third-party deps (`dependencies = []` in `pyproject.toml`); wheels include `harness/_templates/**/*` and exclude top-level `plugins*`.
- Exactly 5 `@runtime_checkable` protocols in `harness/protocols.py`: `Provider`, `Tool`, `Hook`, `Store`, `Extension`.
- Explicit opt-in only via `agent.toml` (no plugin auto-discovery).
- Starter parity: `plugins/**/*.py`, `agent.toml`, `agents/researcher.toml`, `prompts/default.md`, and `skills/example-skill/SKILL.md` must match `harness/_templates/` byte-for-byte. `harness/_templates/AGENTS.md` is workspace-facing and intentionally differs from root `AGENTS.md`.

## Core Edits (`harness/`)
- Public exports live in `harness/__init__.py`.
- Config resolution (`harness/loader.py`): `extends` inheritance (`deep_merge`; lists replace), `@./` / `@../` / `@/` file reads, strict `${ENV}` expansion, isolated synthetic-namespace plugin imports.
- Lint/type rules live in `pyproject.toml`: Ruff (`C901 <= 10`, `max-statements = 40`, `max-branches = 10`, `max-returns = 6`, `max-nested-blocks = 3`, `RET`, `ERA`, `TC`) and Pyright (`standard` over `harness`, `plugins`, `tests`; excludes `harness/_templates`).

## Plugins (Add / Modify)
- Place single-file `<name>.py` or folder `<name>/__init__.py` under `plugins/<slot>/`.
- Loader export order (`harness/loader.py`): explicit `mod:symbol`, module `@tool` instances (when no kwargs), then `create` / `Plugin` / `plugin`.
- Declare third-party deps via PEP 723 `# /// script` header (single `.py`) or `plugin.toml` (`dependencies = [...]`, `slot = "<slot>"`) for folder plugins; mirror optional extras in `pyproject.toml` if starter.
- Wire in `agent.toml` (`[provider]`, `[store]`, `tools`, `hooks`, `extensions` as `"slot.name"` or `{ use = "slot.name", ... }`).
- After editing starter plugins or starter workspace files, mirror changes into `harness/_templates/` and update `plugins.lock.json` (plus `tests/test_cli.py` plugin count if adding/removing a starter plugin).

## Rebuild / CLI Usage
```bash
pip install -e ".[dev]"                        # editable install (+ extras: httpx, anthropic, google, mcp)
harness init [path] [--force]                  # scaffold or rebuild starter workspace + plugins.lock.json
harness "prompt"                               # single-shot run (or: python -m harness "prompt")
harness --chat                                 # interactive REPL (/exit, /quit, EOF)
harness --resume [ID] ["prompt"]               # resume latest or specific session
harness -c <cfg> -s <id> -w <dir>              # override config, session, workspace
harness sessions                               # list stored sessions
harness plugin list                            # inspect installed plugins, origins, config refs, deps
harness plugin add <src> [--slot S] [--force]  # install starter, local path, or git URL
harness plugin rm <slot.name> [--force]        # remove plugin & config entry (--force for active provider)
harness plugin prune                           # delete unused locked plugins (keeps custom)
```

## Verification Gates
```bash
ruff check .
ruff format --check .
pyright
python -m unittest discover -s tests -p "test_*.py"
python -m unittest tests.test_cli.TestInitAndTemplates.test_templates_match_repo_plugins_with_no_drift
```
