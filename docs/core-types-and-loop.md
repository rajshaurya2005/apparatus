# Core Data Types, Agent Loop & CLI

Lives in `harness/` with zero external dependencies and zero runtime plugins.

## Data Model (`harness/types.py`)

- **Roles & stops:** `Role = Literal["system", "user", "assistant", "tool"]`, `StopReason = Literal["completed", "max_turns", "cancelled", "denied"]`.
- **Immutable `Part` blocks (`frozen=True, slots=True`):** `Text`, `Thinking(text, signature=None)` (preserves provider reasoning signatures across turns), `ToolCall(id, name, args)`, `Media(mime_type, data)` (bytes, base64/data URI, or URL), `ToolResult(tool_call_id, content, is_error=False)`.
- **Mutable runtime state (`slots=True`):**
  - `Message(role, parts, meta={})` — `Message.user()`, `Message.assistant()`, `.text`; `meta` carries `ts`, `turn`, `usage`, `stop_reason`, and provider hints (e.g. `cache_control`).
  - `RunContext(session_id, turn, depth, workspace, config, history, cancel, parent_session_id)` — exposes `ctx.emit(event)`.
- **Value records (`frozen=True, slots=True`):** `Usage`, `Response`, `Event`, `Deny`, `SessionInfo`, `RunResult`.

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

## Lifecycle & Execution

- `Harness.from_config(source, *, store=None, workspace=None)` resolves `[provider]`, optional `[store]` (defaults to `_MemoryStore`), `tools`, `hooks`, and `extensions` from a TOML path or dict.
- `start()` runs `ext.setup(harness)` sequentially (idempotent; rolls back already-started extensions on error). `close()` runs `ext.teardown()` in reverse order and removes extension-registered tools/hooks.
- `async with Harness.from_config(...) as h:` keeps extensions alive across turns; single-shot calls auto-start and auto-close if not started.
- `add_tool(tool)` rejects duplicate `schema.name` (`ValueError`); `add_hook(hook)` appends in registration order.
- `stream(prompt, *, session_id=None, depth=0, parent_session_id=None, cancel=None)` is the single execution source of truth: generates `YYYYMMDD-HHMMSS-<6hex>` IDs when omitted, prepends `system_prompt` only on empty sessions, and persists after user/assistant/tool steps and in `finally`.
- `run(...) -> RunResult` drains `stream()`; `run_sync(...)` wraps `asyncio.run(self.run(...))`.

## Signals (`harness/cli.py`)

During runs, `SIGINT` and `SIGTERM` trigger `cancel.set()` on the active `asyncio.Event` so in-flight turns exit cleanly, record `run_end(stop_reason="cancelled")`, and tear down extensions. During idle `--chat` prompts, both signals exit with code `0`. See [`../README.md`](../README.md#cli-reference) for CLI flags.
