# Tools

Lives in `plugins/tools/`. Core ships zero hardcoded tools; all tools are opt-in plugins.

## Protocol (`harness/protocols.py`)

```python
@dataclass(frozen=True, slots=True)
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema object


@runtime_checkable
class Tool(Protocol):
    schema: ToolSchema

    @property
    def run(self) -> Callable[..., Awaitable[str | list[Text | Media]]]: ...
```

## Authoring Tools (`harness/schema.py`)

- **`@tool` / `@tool(name=..., description=...)`:** Wraps any sync `def` or async `async def` callable into a `FunctionTool`.
  - Derives JSON Schema from `inspect.signature()` + type hints: `str -> "string"`, `int -> "integer"`, `float -> "number"`, `bool -> "boolean"`, `list -> "array"`, `dict -> "object"`, `T | None` unwraps `T` (fallback `"string"`).
  - Parameters without defaults enter `required`; `self`, `cls`, and `ctx` are excluded from the LLM schema.
  - Docstring becomes `ToolSchema.description`.
- **Class-based tools:** Implement `Plugin` with `self.schema = build_tool_schema(self.run, name=...)` and `async def run(...)` when accepting config kwargs.
- **Context injection:** Declaring `ctx: RunContext` (or `ctx: RunContext | None = None`) injects the active `RunContext` automatically while rejecting model-supplied `ctx`.
- **Execution & error handling:**
  - `validate_args(fn, args)` binds arguments and applies defaults.
  - Sync callables run in `asyncio.to_thread`; multiple tool calls in a turn execute concurrently via `asyncio.gather`.
  - Unknown tools, argument errors, and raised exceptions are caught and returned as `ToolResult(call.id, [Text("Error: ...")], is_error=True)` so the model can self-correct.

## Starter Tools (`plugins/tools/`)

| Plugin | Signature | Behavior | Config Options |
| :--- | :--- | :--- | :--- |
| `tools.read` | `read(path, start_line=1, end_line=None, ctx?) -> str` | Read UTF-8 file, optionally sliced by 1-based inclusive line bounds | None |
| `tools.write` | `write(path, content, ctx?) -> str` | Create parent dirs and write/overwrite UTF-8 file | None |
| `tools.edit` | `edit(path, old, new, ctx?) -> str` | Replace first exact occurrence of `old` with `new` (`ValueError` if missing or empty) | None |
| `tools.shell` | `shell(command, ctx?) -> str` | Run shell command in `ctx.workspace` via `create_subprocess_shell`; merges stderr into stdout, appends `[exit code: N]` on non-zero exit, terminates process group on POSIX timeout/cancel | `timeout` (default `30`) |
| `tools.subagent` | `subagent(task, profile=None, ctx?) -> str` | Blocking delegation to a child `Harness` with depth guard and session linkage | `max_depth` (`2`), `profiles` (`{}`), `ephemeral` (`False`) |

### Security & Workspace Boundaries

`read`, `write`, `edit`, and `shell` resolve relative paths / `cwd` against `ctx.workspace`, but **enforce no sandbox, path-escape jail, or output truncation**. Add OS/container isolation and `before_tool` / `after_tool` hooks when running untrusted workloads (see [`../SECURITY.md`](../SECURITY.md) and [`../examples/approval_hook.py`](../examples/approval_hook.py)).

### Subagent Delegation (`tools.subagent`)

```mermaid
flowchart LR
    Parent["Parent Harness (session=S, depth=d)"] -->|"subagent(task, profile?)"| Guard{"d < max_depth?"}
    Guard -- "No" --> Err["Return depth-limit error string"]
    Guard -- "Yes" --> Merge["Resolve profile TOML or inline dict"]
    Merge --> Child["Child Harness (session=S__sub_<hex>, parent=S, depth=d+1)"]
    Child --> Store["Shared Store (or _MemoryStore if ephemeral=true)"]
    Child -->|"RunResult.text"| Parent
```

- `profile=None`: inherits parent `ctx.config`.
- `profiles[profile]` as `str`: loads TOML file via `load_config` (relative to parent `_base_dir`, supporting `extends`).
- `profiles[profile]` as `dict`: deep-merges overrides onto parent `ctx.config`.
- Unknown profile name raises `ValueError` (returned as error `ToolResult`).
- Propagates `ctx.cancel` to the child run; shares parent `Store` unless `ephemeral = true`.
