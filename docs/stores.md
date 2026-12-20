# Stores

Lives in `plugins/stores/`. Persists resumable conversation histories and execution event traces per `session_id`.

## Protocol (`harness/protocols.py` & `harness/types.py`)

```python
@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_id: str
    created_at: str
    updated_at: str
    provider: str = ""
    model: str = ""
    workspace: str = ""
    message_count: int = 0
    usage: Usage = field(default_factory=Usage)
    stop_reason: str | None = None
    parent_session_id: str | None = None


@runtime_checkable
class Store(Protocol):
    async def load(self, session_id: str) -> list[Message]: ...
    async def save(self, session_id: str, history: list[Message]) -> None: ...
    async def record(self, session_id: str, event: Event) -> None: ...
    async def list_sessions(self) -> list[SessionInfo]: ...
```

All methods are async so SQLite, Postgres, or remote stores drop in without changing the protocol. Core calls `save()` after user, assistant, and tool steps and inside `finally` (crash & `SIGINT` safe).

## Default & Starter Store

- **Default (omitted `[store]`):** Core `_MemoryStore` — in-memory implementation of all 4 `Store` methods with zero disk I/O.
- **`stores.jsonl` (`plugins/stores/jsonl.py`):** Append-only ledger storing one `<session_id>.jsonl` file per session in `path` (default `./sessions`).

```toml
[store]
use = "stores.jsonl"
path = "./sessions"
```

## Append-Only Ledger (`stores.jsonl`)

```mermaid
flowchart LR
    Loop["Harness Loop"] -->|"save / record"| Ledger["sessions/<session_id>.jsonl"]
    Sub["Child Subagent (parent=S)"] -->|"save / record"| ChildLedger["sessions/<S>__sub_<hex>.jsonl"]
    Ledger -->|"load(session_id)"| Resume["Resumed Harness Session"]
    Ledger -->|"list_sessions()"| Inspect["CLI: harness sessions / --resume"]
    ChildLedger -->|"list_sessions()"| Inspect
```

### JSONL Record Types

Each line is a JSON object with a `record` discriminator and UTC ISO-8601 `ts`:

| `record` | Written When | Key Fields |
| :--- | :--- | :--- |
| `session_meta` | On `run_start` | `ts`, `session_id`, `provider`, `model`, `workspace`, `parent_session_id` |
| `message` | Incremental append on `save()` (`history[persisted:]`) | `ts`, `index`, `role`, `parts` (tagged), `meta` |
| `event` | On `record()` for non-delta lifecycle events | `ts`, `type`, `data` (compacted for `after_model`, `after_tool`, `run_end`) |
| `history_reset` | When `len(history) < persisted` (e.g. compaction) | `ts`, `reason`, followed by full replacement `message` rows |

### Lossless `Part` Serialization

| `Part` | JSON Representation |
| :--- | :--- |
| `Text` | `{"type": "text", "text": "..."}` |
| `Thinking` | `{"type": "thinking", "text": "...", "signature": "..." \| null}` |
| `ToolCall` | `{"type": "tool_call", "id": "...", "name": "...", "args": {...}}` |
| `Media` (`bytes`) | `{"type": "media", "mime_type": "...", "encoding": "base64", "data": "..."}` |
| `Media` (`str`) | `{"type": "media", "mime_type": "...", "encoding": "str", "data": "..."}` |
| `ToolResult` | `{"type": "tool_result", "tool_call_id": "...", "content": [...], "is_error": bool}` |

High-frequency `text_delta` / `thinking_delta` events are ignored by `record()` because complete assembled `Text` / `Thinking` parts are persisted on the assistant `message` record.

### Resuming & Inspecting

- **Python:** `res = await harness.run(prompt)` -> `await harness.run(follow_up, session_id=res.session_id)`; `await harness.store.list_sessions()` returns newest-first `list[SessionInfo]`.
- **CLI:** `harness --resume ["prompt"]`, `harness --resume <id> --chat`, `harness -s <id> "prompt"`, `harness sessions` (prints `session_id`, `updated_at`, `model`, `messages`, `tokens`, `stop_reason`, `parent`).
