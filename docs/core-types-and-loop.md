# Core Data Types, Agent Loop & CLI

Lives in `harness/` with zero external dependencies and zero runtime plugins.

## Core Modules (`harness/`)

| Module | Responsibility |
| :--- | :--- |
| `types.py` | Immutable `@dataclass(frozen=True, slots=True)` value records (`Part`s, `Usage`, `Response`, `Event`, `Deny`, `SessionInfo`, `RunResult`) and mutable `@dataclass(slots=True)` state (`Message`, `RunContext`) |
| `protocols.py` | `ToolSchema` and 5 `@runtime_checkable` protocols: `Provider`, `Tool`, `Hook`, `Store`, `Extension` |
| `schema.py` | `@tool` decorator, `FunctionTool`, `build_tool_schema()`, `validate_args()` |
| `loader.py` | `deep_merge()`, `load_config()`, `resolve_plugin()` (TOML, `extends`, `@file`, `${ENV}`, synthetic namespaces) |
| `loop.py` | `_MemoryStore` default and `Harness` lifecycle + async loop (`stream`, `run`, `run_sync`) |
| `workspace.py` | Workspace `init` scaffolding and copy-in plugin lifecycle (`list`, `add`, `rm`, `prune`) |
| `cli.py` | Thin CLI entrypoint (`argparse`, signals, single-shot/`--chat`/`--resume`, `sessions`, `init`, `plugin`, `--version`) |
| `__init__.py` | Re-exports public API and `__version__` |
| `__main__.py` | `raise SystemExit(main())` for `python -m harness` |

## Data Types (`harness/types.py`)

```python
Role = Literal["system", "user", "assistant", "tool"]
StopReason = Literal["completed", "max_turns", "cancelled", "denied"]
Part = Text | Thinking | ToolCall | ToolResult | Media
```

- **Content blocks (`@dataclass(frozen=True, slots=True)`):**
  - `Text(text: str)`
  - `Thinking(text: str, signature: str | None = None)` — preserves provider reasoning signatures across turns
  - `ToolCall(id: str, name: str, args: dict[str, Any])`
  - `Media(mime_type: str, data: bytes | str)` — raw bytes, base64/data URI, or URL
  - `ToolResult(tool_call_id: str, content: list[Text | Media], is_error: bool = False)`
- **Mutable runtime state (`@dataclass(slots=True)`):**
  - `Message(role: Role, parts: list[Part], meta: dict[str, Any] = ...)` with `Message.user(text)`, `Message.assistant(text)`, and `.text` property. `meta` carries `ts`, `turn`, `usage`, `stop_reason`, and provider hints (e.g. `cache_control`).
  - `RunContext(session_id, turn=0, depth=0, workspace=Path.cwd(), config={}, history=[], cancel=asyncio.Event(), parent_session_id=None)` with `ctx.emit(event)`.
- **Immutable value records (`@dataclass(frozen=True, slots=True)`):**
  - `Usage(input_tokens=0, output_tokens=0)`
  - `Response(message, usage=None, stop_reason=None)`
  - `Event(type: str, data: dict[str, Any] = ...)`
  - `Deny(reason: str)`
  - `SessionInfo(session_id, created_at, updated_at, provider="", model="", workspace="", message_count=0, usage=Usage(), stop_reason=None, parent_session_id=None)`
  - `RunResult(text, messages, usage=Usage(), stop_reason="completed", session_id="")`

## Agent Loop (`harness/loop.py`)

```mermaid
sequenceDiagram
    participant Caller as Caller / CLI
    participant H as Harness
    participant S as Store
    participant Hk as Hooks
    participant P as Provider
    participant T as Tools

    Caller->>H: stream(prompt, session_id?, parent_session_id?, cancel?)
    H->>S: load(session_id) + save(user msg) + record(run_start)
    H-->>Caller: Event("run_start")

    loop turn = 1 .. max_turns (while not cancelled)
        H->>Hk: before_model(turn, messages)
        alt Hook returns Deny
            H->>S: record(error)
            H-->>Caller: Event("error") [stop_reason="denied"]
        else Allowed / Modified
            H-->>Caller: Event("before_model")
            H->>P: stream(messages, tool_schemas)
            P-->>H: Event("text_delta" | "thinking_delta") -> forward
            P-->>H: final Response(message, usage, stop_reason)
            H->>S: save(assistant msg) + record(after_model)
            H->>Hk: after_model(turn, response, duration_ms)
            H-->>Caller: Event("after_model")

            alt No ToolCall parts
                Note over H: stop_reason = "completed", exit loop
            else Has ToolCall parts
                par asyncio.gather per ToolCall
                    H->>Hk: before_tool(call)
                    H->>T: run(**args, ctx?)
                    H->>Hk: after_tool(turn, call, result, duration_ms)
                end
                H->>S: save(tool msg) + record(after_tool per call)
                H-->>Caller: Event("after_tool" | denied "before_tool")
            end
        end
    end

    Note over H,S: finally block (crash & Ctrl+C safe)
    H->>S: save(history) + record(run_end)
    H-->>Caller: Event("run_end")
```

### Lifecycle & Registration

- `Harness.from_config(source, *, store=None, workspace=None)` resolves `[provider]`, optional `[store]`, `tools`, `hooks`, and `extensions` from a TOML path or config dict.
- `await harness.start()` runs `ext.setup(harness)` sequentially (idempotent; rolls back already-started extensions on failure).
- `await harness.close()` runs `ext.teardown()` in reverse order and removes extension-registered tools/hooks.
- `async with Harness.from_config(...) as h:` keeps extensions alive across turns; single-shot `stream()` / `run()` / `run_sync()` auto-start and auto-close when not started.
- `harness.add_tool(tool)` registers a `Tool` (raises `ValueError` on duplicate `schema.name`); `harness.add_hook(hook)` appends a `Hook`.
- `ctx.workspace` defaults to `Path.cwd()`, overridable via `workspace` in `agent.toml` or CLI `-w`.

### Execution Methods

- `harness.stream(prompt, *, session_id=None, depth=0, parent_session_id=None, cancel=None) -> AsyncIterator[Event]`: single source of truth; generates `YYYYMMDD-HHMMSS-<6hex>` session IDs when omitted, prepends `system_prompt` only on empty sessions, saves after user/assistant/tool steps and in `finally`.
- `harness.run(...) -> RunResult`: drains `stream()`, returning final assistant text, history, cumulative `Usage`, `stop_reason`, and `session_id`.
- `harness.run_sync(...) -> RunResult`: `asyncio.run(self.run(...))`.

## Minimal CLI (`harness/cli.py`)

| Command / Flag | Behavior |
| :--- | :--- |
| `harness "prompt"` | Single-shot run; prints `[session: <id>]` when `-s` and `--resume` are omitted |
| `harness --chat` | Multi-turn REPL (`/exit`, `/quit`, EOF) keeping the active `session_id` |
| `-c`, `--config PATH` | TOML config path (default `agent.toml`) |
| `-s`, `--session ID` | Explicit session ID (cannot be combined with `--resume`) |
| `--resume [ID]` | Resume latest stored session or explicit `ID` |
| `-w`, `--workspace PATH` | Override workspace directory |
| `-V`, `--version` | Print `apparatus <version>` and exit |
| `harness sessions` | List stored sessions (`session_id`, `updated_at`, `model`, `messages`, `tokens`, `stop_reason`, `parent`) |
| `harness init [path] [--force]` | Copy starter workspace templates and write `plugins.lock.json` |
| `harness plugin {list,add,rm,prune}` | Inspect, install, remove, or prune workspace plugins |

**Signals:** During runs, `SIGINT` and `SIGTERM` call `cancel.set()` on the active `asyncio.Event` so in-flight turns exit cleanly, persist `run_end(stop_reason="cancelled")`, and tear down extensions. During idle `--chat` prompts, both signals exit cleanly with code `0`.
