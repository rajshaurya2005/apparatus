# Hooks

Lives in `plugins/hooks/`. In-process middleware intercepting lifecycle events in registration order.

## Protocol (`harness/protocols.py`)

```python
@runtime_checkable
class Hook(Protocol):
    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None: ...
```

## Interception Model

```mermaid
flowchart LR
    Ev["Event"] --> H1["Hook 1"]
    H1 -- "None (pass)" --> H2["Hook 2"]
    H1 -- "Event (rewrite)" --> H2
    H1 -- "Deny(reason)" --> Block["Short-Circuit"]
    H2 -- "None / Event" --> Exec["Core Execution"]
    H2 -- "Deny(reason)" --> Block

    Block --> BT["before_tool -> ToolResult(is_error=True, 'Denied: ...')"]
    Block --> BM["before_model -> Event('error') + stop_reason='denied'"]
```

Hooks run sequentially in registration order and return one of 3 values:

1. **`None`** — pass through unchanged.
2. **`Event`** — replace the event payload for downstream hooks and core execution (e.g. rewrite tool args, redact output, trim/compact `messages`, inject context).
3. **`Deny(reason)`** — short-circuit execution:
   - `before_tool`: skips tool execution, records denied `before_tool` event in `Store`, returns `ToolResult(call.id, [Text(f"Denied: {reason}")], is_error=True)`.
   - `before_model`: emits and records `Event("error", {"turn": turn, "reason": reason})` and ends the run with `stop_reason = "denied"`.

## Lifecycle Events

| Event | Payload (`event.data`) | Hook Mode | Recorded in `Store` |
| :--- | :--- | :--- | :---: |
| `run_start` | `session_id`, `parent_session_id`, `provider`, `model`, `workspace` | Observe | Yes (+ `session_meta`) |
| `before_model` | `turn`, `messages` | Modify `messages` or `Deny` | On `Deny` (`error`) |
| `text_delta` / `thinking_delta` | `text` | Streamed only (not sent to hooks) | No (assembled on `Message`) |
| `after_model` | `turn`, `response`, `duration_ms` | Observe | Yes (usage, latency, stop_reason) |
| `before_tool` | `call` | Modify `call` or `Deny` | On `Deny` |
| `after_tool` | `turn`, `call`, `result`, `duration_ms` | Modify `result` | Yes (call_id, tool, is_error, duration_ms) |
| `error` | `turn`, `reason` | Observe | Yes |
| `run_end` | `session_id`, `history`, `stop_reason`, `usage`, `turns` | Observe | Yes |

## Context Shaping

There is no separate `Context` protocol. Windowing, compaction, skill catalog injection (`extensions.skills`), and dynamic prompt injection compose as `before_model` hooks rewriting `event.data["messages"]`.

## Starter Hook (`plugins/hooks/logger.py`)

- **Init:** `Plugin(level: str = "info")` (any stdlib `logging` level name).
- Logs every dispatched lifecycle event to logger `harness.hooks.logger` (escalating `error` events to at least `logging.ERROR`) and returns `None`.
