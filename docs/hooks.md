# Hooks

Lives in `plugins/hooks/`. In-process middleware implementing `Hook.on(event, ctx) -> Event | Deny | None` (`harness/protocols.py`).

## Interception Model

Hooks run sequentially in registration order and return:

1. **`None`** — pass through unchanged.
2. **`Event`** — replace the event payload for downstream hooks and core execution (rewrite args, redact output, compact `messages`, inject context).
3. **`Deny(reason)`** — short-circuit:
   - `before_tool`: skips execution, records denied `before_tool` in `Store`, returns `ToolResult(call.id, [Text(f"Denied: {reason}")], is_error=True)`.
   - `before_model`: emits and records `Event("error", {"turn": turn, "reason": reason})` and stops with `stop_reason = "denied"`.

## Lifecycle Events

| Event | Payload (`event.data`) | Hook Mode | Recorded in `Store` |
| :--- | :--- | :--- | :---: |
| `run_start` | `session_id`, `parent_session_id`, `provider`, `model`, `workspace` | Observe | Yes (+ `session_meta`) |
| `before_model` | `turn`, `messages` | Modify `messages` or `Deny` | On `Deny` (`error`) |
| `text_delta` / `thinking_delta` | `text` | Streamed only (bypasses hooks) | No (assembled on `Message`) |
| `after_model` | `turn`, `response`, `duration_ms` | Observe | Yes (usage, latency, stop_reason) |
| `before_tool` | `call` | Modify `call` or `Deny` | On `Deny` |
| `after_tool` | `turn`, `call`, `result`, `duration_ms` | Modify `result` | Yes (call_id, tool, is_error, duration_ms) |
| `error` | `turn`, `reason` | Observe | Yes |
| `run_end` | `session_id`, `history`, `stop_reason`, `usage`, `turns` | Observe | Yes |

## Context Shaping & Starter Hook

- There is no separate `Context` protocol — windowing, compaction, and skill catalog injection (`extensions.skills`) are `before_model` hooks rewriting `event.data["messages"]`.
- **`hooks.logger`** (`plugins/hooks/logger.py`): `Plugin(level: str = "info")` logs lifecycle events to `harness.hooks.logger` (escalating `error` to at least `ERROR`) and returns `None`.
