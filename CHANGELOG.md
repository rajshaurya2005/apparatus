# Changelog

All notable changes to `apparatus` are documented here. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-19

### Added
- Zero-dependency Python 3.11+ core (`harness/`): typed `Part`/`Message`/`RunContext`/`Event` primitives, 5 `@runtime_checkable` protocols (`Provider`, `Tool`, `Hook`, `Store`, `Extension`), `@tool` JSON Schema builder and validator, TOML config loader (`extends`, `@./file`, strict `${ENV}`, isolated synthetic-namespace plugin imports), and async `Harness` loop (`stream`, `run`, `run_sync`).
- 12 copy-in starter plugins (`plugins/` mirrored in `harness/_templates/`): `openai_compat`, `anthropic`, `google` providers; `read`, `write`, `edit`, `shell` (with non-zero exit code reporting and process-group cancellation), `subagent` tools; `logger` hook; append-only `jsonl` session store; `skills` (`SKILL.md`) and `mcp` (stdio & Streamable HTTP/SSE) extensions.
- Thin terminal CLI (`harness`): single-shot runs, `--chat` REPL, `--resume`, `sessions`, `init`, `plugin {list,add,rm,prune}`, and `--version`.
- Documentation (`docs/`), runnable recipes (`examples/`), CI matrix (Python 3.11–3.14), and full `unittest` suite.
