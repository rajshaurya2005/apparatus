# Providers

Lives in `plugins/providers/`. One file per **API wire protocol** (not per vendor).

## Protocol (`harness/protocols.py`)

```python
@runtime_checkable
class Provider(Protocol):
    def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]: ...
```

### Streaming & Error Contract

- Streaming adapters yield incremental `Event("text_delta", {"text": str})` and `Event("thinking_delta", {"text": str})` chunks, finishing with one assembled `Response(message=Message(role="assistant", parts=[...]), usage=..., stop_reason=...)`.
- Non-streaming or mock adapters may simply `yield Response(...)`.
- Provider SDKs (`httpx`, `anthropic`, `google-genai`) stay inside plugin files via optional extras and PEP 723 headers.
- All starter providers fail fast without hidden retries (`anthropic` sets `max_retries=0`; `google` defaults `retry_options.attempts=1`). Implement retries or fallback routing as wrapper `Provider` plugins.

## Starter Providers (`plugins/providers/`)

| Plugin | Wire Protocol / SDK | Extra | Init Signature |
| :--- | :--- | :--- | :--- |
| `providers.openai_compat` | OpenAI `/chat/completions` SSE via `httpx` | `httpx` | `Plugin(model="gpt-5", base_url="https://api.openai.com/v1", api_key="", **options)` |
| `providers.anthropic` | Anthropic Messages API via `anthropic` | `anthropic` | `Plugin(model="claude-sonnet-4-6", api_key="", max_tokens=8192, **options)` |
| `providers.google` | Google Gemini API via `google-genai` | `google` | `Plugin(model="gemini-2.5-pro", api_key="", **options)` |

### Wire Mapping to Core `Part` Types

| Core `Part` | `providers.openai_compat` | `providers.anthropic` | `providers.google` |
| :--- | :--- | :--- | :--- |
| `Text` | `content` / `delta.content` | `{"type": "text", "text": ...}` | `Part.from_text(...)` |
| `Thinking` | `delta.reasoning_content` / `delta.reasoning` (inbound) | `{"type": "thinking", "thinking": ..., "signature": ...}` | `thought=True` + `thought_signature` |
| `ToolCall` | `tool_calls[].function` (`id`, `name`, JSON `arguments`) | `{"type": "tool_use", "id": ..., "name": ..., "input": ...}` | `function_call` (`id`, `name`, `args`) |
| `ToolResult` | `role="tool"` message per `tool_call_id` | `user` message with `tool_result` block | `function_response` part (+ trailing media parts) |
| `Media` | `image_url` data URI / URL content block | `image` / `document` base64 or URL block | `Part.from_bytes` / `Part.from_uri` |

### Adapter Details

1. **`providers.openai_compat`** (`plugins/providers/openai_compat.py`):
   - Works with OpenAI, OpenRouter, DeepSeek, Groq, Together, Ollama, vLLM, LM Studio, and LiteLLM by setting `base_url` and `api_key`.
   - Sends `stream=True` and `stream_options={"include_usage": True}` (disable via `stream_options = false` if a backend rejects it); supports `timeout` and `extra_headers`.
   - Assembles streamed partial `tool_calls` deltas by index and captures `reasoning_content` / `reasoning` deltas into `Thinking`.
2. **`providers.anthropic`** (`plugins/providers/anthropic.py`):
   - Extracts leading `system` messages into top-level `system` blocks and honors `Message.meta["cache_control"]`.
   - Round-trips Anthropic `Thinking.signature` while skipping foreign signatures (`b64:`, `google:`).
   - Supports optional `base_url` override via `**options`.
3. **`providers.google`** (`plugins/providers/google.py`):
   - Extracts leading `system` messages into `system_instruction` and maps `ToolSchema` to `FunctionDeclaration`.
   - Encodes/decodes Gemini `thought_signature` (`b64:` / `google:` prefixes) across multi-turn tool calls.
   - Routes `vertexai`, `project`, `location`, and `http_options` to `genai.Client(...)`; forwards remaining kwargs to `GenerateContentConfig`.

### Switching Providers (`agent.toml`)

```toml
# OpenAI-compatible
[provider]
use = "providers.openai_compat"
model = "gpt-5"
base_url = "https://api.openai.com/v1"
api_key = "${OPENAI_API_KEY}"

# Anthropic
# [provider]
# use = "providers.anthropic"
# model = "claude-sonnet-4-6"
# api_key = "${ANTHROPIC_API_KEY}"
# max_tokens = 8192

# Google Gemini
# [provider]
# use = "providers.google"
# model = "gemini-2.5-pro"
# api_key = "${GEMINI_API_KEY}"
```
