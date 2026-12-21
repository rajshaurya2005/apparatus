# Tools

Lives in `plugins/tools/`. Core ships zero hardcoded tools; implements `Tool` (`schema: ToolSchema`, `run(...) -> Awaitable[str | list[Text | Media]]`) in `harness/protocols.py`.

## Authoring Tools (`harness/schema.py`)

- **`@tool` / `@tool(name=..., description=...)`:** Wraps any sync or async function into `FunctionTool`.
  - Type mapping: `str -> "string"`, `int -> "integer"`, `float -> "number"`, `bool -> "boolean"`, `list -> "array"`, `dict -> "object"`, `T | None` unwraps `T` (fallback `"string"`).
  - Parameters without defaults enter `required`; `self`, `cls`, and `ctx` are excluded from the LLM schema; docstring becomes `description`.
- **Class-based tools:** Implement `Plugin` with `self.schema = build_tool_schema(self.run, name=...)` and `async def run(...)` for config kwargs.
- **Context injection:** Declaring `ctx: RunContext` (or `ctx: RunContext | None = None`) injects the active `RunContext` and rejects model-supplied `ctx`.
- **Execution & errors:** `validate_args(fn, args)` binds arguments and defaults. Sync tools run via `asyncio.to_thread`; multi-tool turns run concurrently via `asyncio.gather`. Unknown tools, validation errors, and raised exceptions return `ToolResult(call.id, [Text("Error: ...")], is_error=True)`.

## Starter Tools (`plugins/tools/`)

| Plugin | Signature | Behavior | Config Options |
| :--- | :--- | :--- | :--- |
| `tools.read` | `read(path, start_line=1, end_line=None, ctx?) -> str` | Read UTF-8 file, optional 1-based inclusive line slice | None |
| `tools.write` | `write(path, content, ctx?) -> str` | Create parent dirs and write/overwrite UTF-8 file | None |
| `tools.edit` | `edit(path, old, new, ctx?) -> str` | Replace first exact `old` with `new` (`ValueError` if missing/empty) | None |
| `tools.shell` | `shell(command, ctx?) -> str` | Run via `create_subprocess_shell` in `ctx.workspace`; merges stderr, appends `[exit code: N]` on non-zero exit, kills POSIX process group on timeout/cancel | `timeout` (`30`) |
| `tools.subagent` | `subagent(task, profile=None, ctx?) -> str` | Blocking delegation to child `Harness` with depth guard and session linkage | `max_depth` (`2`), `profiles` (`{}`), `ephemeral` (`False`) |

Relative paths and shell `cwd` resolve against `ctx.workspace`, with no path jail or sandboxing — see [`../SECURITY.md`](../SECURITY.md).

## Subagent Delegation (`tools.subagent`)

- Guards `ctx.depth < max_depth` (returns error string at limit) and spawns child session `<parent_session>__sub_<hex>` at `depth + 1` with `parent_session_id = ctx.session_id`.
- `profile=None` inherits `ctx.config`; string profile loads a TOML file relative to `_base_dir` (supports `extends`); dict profile deep-merges onto `ctx.config`; unknown profile raises `ValueError`.
- Propagates `ctx.cancel` and shares the parent `Store` unless `ephemeral = true`.
