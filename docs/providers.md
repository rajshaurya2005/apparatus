# Providers

Lives in `plugins/providers/`. One file per **API wire protocol** (not per vendor); implements `Provider.stream(messages, tools) -> AsyncIterator[Event | Response]` (`harness/protocols.py`).

## Streaming & Error Contract

- Yield incremental `Event("text_delta", {"text": str})` / `Event("thinking_delta", {"text": str})` chunks and finish with one assembled `Response(message, usage, stop_reason)`.
- Non-streaming or mock providers may simply `yield Response(...)`.
- Provider SDKs (`httpx`, `anthropic`, `google-genai`) stay inside plugins via optional extras and PEP 723 headers.
- All starter providers fail fast without hidden retries (`anthropic`: `max_retries=0`; `google`: `retry_options.attempts=1`). Implement retries/routing as wrapper `Provider` plugins.

## Starter Providers (`plugins/providers/`)

| Plugin | Wire Protocol / SDK | Extra | Init Signature |
| :--- | :--- | :--- | :--- |
| `providers.openai_compat` | OpenAI `/chat/completions` SSE (`httpx`) | `httpx` | `Plugin(model="gpt-5", base_url="https://api.openai.com/v1", api_key="", **options)` |
| `providers.anthropic` | Anthropic Messages API (`anthropic`) | `anthropic` | `Plugin(model="claude-sonnet-4-6", api_key="", max_tokens=8192, **options)` |
| `providers.google` | Google Gemini API (`google-genai`) | `google` | `Plugin(model="gemini-2.5-pro", api_key="", **options)` |

### Wire Mapping to Core `Part` Types

| Core `Part` | `providers.openai_compat` | `providers.anthropic` | `providers.google` |
| :--- | :--- | :--- | :--- |
| `Text` | `content` / `delta.content` | `{"type": "text", "text": ...}` | `Part.from_text(...)` |
| `Thinking` | `delta.reasoning_content` / `delta.reasoning` (inbound) | `{"type": "thinking", "thinking": ..., "signature": ...}` | `thought=True` + `thought_signature` |
| `ToolCall` | `tool_calls[].function` (`id`, `name`, JSON `arguments`) | `{"type": "tool_use", "id": ..., "name": ..., "input": ...}` | `function_call` (`id`, `name`, `args`) |
| `ToolResult` | `role="tool"` message per `tool_call_id` | `user` message with `tool_result` block | `function_response` (+ trailing media) |
| `Media` | `image_url` data URI / URL block | `image` / `document` base64 or URL block | `Part.from_bytes` / `Part.from_uri` |

### Adapter Quirks

- **`providers.openai_compat`:** Works with OpenAI, OpenRouter, DeepSeek, Groq, Together, Ollama, vLLM, LM Studio, and LiteLLM via `base_url`/`api_key`. Sends `stream=True` and `stream_options={"include_usage": True}` (disable via `stream_options = false` if rejected); supports `timeout` and `extra_headers`; reassembles partial streamed `tool_calls` deltas by index.
- **`providers.anthropic`:** Hoists leading `system` messages into top-level `system` blocks, honors `Message.meta["cache_control"]`, round-trips Anthropic `Thinking.signature` while skipping foreign prefixes (`b64:`, `google:`), and accepts `base_url` via `**options`.
- **`providers.google`:** Hoists leading `system` messages into `system_instruction`, encodes/decodes `thought_signature` (`b64:` / `google:` prefixes), routes `vertexai`/`project`/`location`/`http_options` to `genai.Client(...)`, and forwards remaining kwargs to `GenerateContentConfig`.
