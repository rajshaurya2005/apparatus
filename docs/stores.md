# Stores

Lives in `plugins/stores/`. Async session persistence implementing `Store` (`load`, `save`, `record`, `list_sessions` in `harness/protocols.py`).

## Semantics & Default

- Core calls `save()` after user, assistant, and tool steps and inside `finally` (crash & `SIGINT` safe).
- Omitting `[store]` defaults to in-memory `_MemoryStore` (zero disk I/O).
- `stores.jsonl` (`plugins/stores/jsonl.py`, option `path = "./sessions"`) writes one append-only `<session_id>.jsonl` ledger per session (child subagents write `<parent>__sub_<hex>.jsonl`). `list_sessions()` returns newest-first `list[SessionInfo]`.

## `stores.jsonl` Record Format

Each line is a JSON object with a `record` discriminator and UTC ISO-8601 `ts`:

| `record` | Written When | Key Fields |
| :--- | :--- | :--- |
| `session_meta` | `run_start` | `ts`, `session_id`, `provider`, `model`, `workspace`, `parent_session_id` |
| `message` | Incremental append on `save()` (`history[persisted:]`) | `ts`, `index`, `role`, `parts` (tagged), `meta` |
| `event` | `record()` for non-delta events | `ts`, `type`, `data` (compacted for `after_model`, `after_tool`, `run_end`) |
| `history_reset` | `len(history) < persisted` (e.g. compaction) | `ts`, `reason`, followed by full replacement `message` rows |

High-frequency `text_delta` / `thinking_delta` events are ignored by `record()` because assembled `Text` / `Thinking` parts live on the assistant `message` record.

### Lossless `Part` Serialization

| `Part` | JSON Representation |
| :--- | :--- |
| `Text` | `{"type": "text", "text": "..."}` |
| `Thinking` | `{"type": "thinking", "text": "...", "signature": "..." \| null}` |
| `ToolCall` | `{"type": "tool_call", "id": "...", "name": "...", "args": {...}}` |
| `Media` (`bytes`) | `{"type": "media", "mime_type": "...", "encoding": "base64", "data": "..."}` |
| `Media` (`str`) | `{"type": "media", "mime_type": "...", "encoding": "str", "data": "..."}` |
| `ToolResult` | `{"type": "tool_result", "tool_call_id": "...", "content": [...], "is_error": bool}` |
