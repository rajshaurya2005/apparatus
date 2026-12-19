# /// script
# dependencies = ["httpx>=0.27"]
# ///
"""OpenAI-compatible Chat Completions SSE streaming provider."""

from __future__ import annotations

import base64
import importlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from harness.types import (
    Event,
    Media,
    Message,
    Part,
    Response,
    Text,
    Thinking,
    ToolCall,
    ToolResult,
    Usage,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from harness.protocols import ToolSchema

_DONE = object()


@dataclass(slots=True)
class _StreamState:
    text_chunks: list[str] = field(default_factory=list)
    thinking_chunks: list[str] = field(default_factory=list)
    tool_calls: dict[int, dict[str, str]] = field(default_factory=dict)
    usage: Usage | None = None
    stop_reason: str | None = None


def _media_to_url(media: Media) -> str:
    if isinstance(media.data, bytes):
        encoded = base64.b64encode(media.data).decode("ascii")
        return f"data:{media.mime_type};base64,{encoded}"
    if media.data.startswith(("http://", "https://", "data:")):
        return media.data
    return f"data:{media.mime_type};base64,{media.data}"


def _to_content_blocks(parts: list[Part] | list[Text | Media]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, Text):
            blocks.append({"type": "text", "text": part.text})
        elif isinstance(part, Media):
            blocks.append(
                {"type": "image_url", "image_url": {"url": _media_to_url(part)}}
            )
    return blocks


def _tool_result_content(result: ToolResult) -> str | list[dict[str, Any]]:
    has_media = any(isinstance(item, Media) for item in result.content)
    if has_media:
        blocks = _to_content_blocks(result.content)
        if result.is_error:
            return [{"type": "text", "text": "Error:"}, *blocks]
        return blocks

    text = "\n".join(item.text for item in result.content if isinstance(item, Text))
    if result.is_error and not text.startswith(("Error:", "Denied:")):
        return f"Error: {text}" if text else "Error"
    return text


def _convert_assistant(msg: Message) -> dict[str, Any]:
    tool_calls = [
        {
            "id": part.id,
            "type": "function",
            "function": {"name": part.name, "arguments": json.dumps(part.args)},
        }
        for part in msg.parts
        if isinstance(part, ToolCall)
    ]
    text = msg.text
    payload: dict[str, Any] = {
        "role": "assistant",
        "content": text if text or not tool_calls else None,
    }
    if tool_calls:
        payload["tool_calls"] = tool_calls
    return payload


def _to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "tool":
            wire.extend(
                {
                    "role": "tool",
                    "tool_call_id": part.tool_call_id,
                    "content": _tool_result_content(part),
                }
                for part in msg.parts
                if isinstance(part, ToolResult)
            )
            continue
        if msg.role == "assistant":
            wire.append(_convert_assistant(msg))
            continue
        has_media = any(isinstance(part, Media) for part in msg.parts)
        content: str | list[dict[str, Any]] = (
            _to_content_blocks(msg.parts) if has_media else msg.text
        )
        wire.append({"role": msg.role, "content": content})
    return wire


def _to_openai_tools(tools: list[ToolSchema]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


def _build_request(
    model: str,
    api_key: str,
    messages: list[Message],
    tools: list[ToolSchema],
    options: dict[str, Any],
) -> tuple[dict[str, str], dict[str, Any], dict[str, Any]]:
    opts = dict(options)
    timeout = opts.pop("timeout", None)
    extra_headers = opts.pop("extra_headers", None)

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if isinstance(extra_headers, dict):
        headers.update(extra_headers)

    client_kwargs: dict[str, Any] = {}
    if timeout is not None:
        client_kwargs["timeout"] = timeout

    payload: dict[str, Any] = {
        "model": model,
        "messages": _to_openai_messages(messages),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        payload["tools"] = _to_openai_tools(tools)
    payload.update(opts)
    payload["stream"] = True
    if payload.get("stream_options") in (None, False):
        payload.pop("stream_options", None)
    return headers, client_kwargs, payload


def _parse_sse_frame(line: str) -> Any:
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    data = stripped[5:].strip()
    if not data:
        return None
    if data == "[DONE]":
        return _DONE
    return json.loads(data)


def _resolve_tool_call_index(
    item: dict[str, Any],
    acc: dict[int, dict[str, str]],
) -> int:
    raw_idx = item.get("index")
    if raw_idx is not None:
        return int(raw_idx)
    item_id = item.get("id")
    if item_id:
        target_id = str(item_id)
        for existing_idx, slot in acc.items():
            if slot["id"] == target_id:
                return existing_idx
        if 0 in acc and acc[0]["id"] and target_id != acc[0]["id"]:
            return max(acc) + 1
    return 0


def _accumulate_tool_calls(
    deltas: list[dict[str, Any]],
    acc: dict[int, dict[str, str]],
) -> None:
    for item in deltas:
        idx = _resolve_tool_call_index(item, acc)
        slot = acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        if item.get("id"):
            slot["id"] = str(item["id"])
        fn = item.get("function") or {}
        if fn.get("name"):
            slot["name"] += str(fn["name"])
        if fn.get("arguments"):
            slot["arguments"] += str(fn["arguments"])


def _apply_chunk(frame: dict[str, Any], state: _StreamState) -> list[Event]:
    raw_usage = frame.get("usage")
    if isinstance(raw_usage, dict):
        state.usage = Usage(
            input_tokens=int(raw_usage.get("prompt_tokens", 0)),
            output_tokens=int(raw_usage.get("completion_tokens", 0)),
        )

    choices = frame.get("choices")
    if not choices:
        return []

    choice = choices[0]
    if choice.get("finish_reason"):
        state.stop_reason = str(choice["finish_reason"])

    delta = choice.get("delta") or {}
    events: list[Event] = []

    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        state.thinking_chunks.append(reasoning)
        events.append(Event("thinking_delta", {"text": reasoning}))

    content = delta.get("content")
    if isinstance(content, str) and content:
        state.text_chunks.append(content)
        events.append(Event("text_delta", {"text": content}))

    raw_calls = delta.get("tool_calls")
    if isinstance(raw_calls, list):
        _accumulate_tool_calls(raw_calls, state.tool_calls)

    return events


def _parse_tool_args(raw: str, tool_name: str) -> dict[str, Any]:
    stripped = raw.strip()
    if not stripped:
        return {}
    parsed = json.loads(stripped)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError(
            f"Tool {tool_name!r} arguments must be a JSON object, "
            f"got {type(parsed).__name__}"
        )
    return parsed


def _build_response(state: _StreamState) -> Response:
    parts: list[Part] = []
    if state.thinking_chunks:
        parts.append(Thinking("".join(state.thinking_chunks)))
    if state.text_chunks:
        parts.append(Text("".join(state.text_chunks)))
    for idx in sorted(state.tool_calls):
        entry = state.tool_calls[idx]
        args = _parse_tool_args(entry["arguments"], entry["name"])
        parts.append(ToolCall(id=entry["id"], name=entry["name"], args=args))
    return Response(
        message=Message(role="assistant", parts=parts),
        usage=state.usage,
        stop_reason=state.stop_reason,
    )


class Plugin:
    """OpenAI-compatible Chat Completions Provider plugin."""

    def __init__(
        self,
        model: str = "gpt-5",
        base_url: str = "https://api.openai.com/v1",
        api_key: str = "",
        **options: Any,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.options = options

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        """Stream deltas and final Response from /chat/completions."""
        httpx = importlib.import_module("httpx")
        headers, client_kwargs, payload = _build_request(
            self.model, self.api_key, messages, tools, self.options
        )
        url = f"{self.base_url}/chat/completions"
        state = _StreamState()

        async with (
            httpx.AsyncClient(**client_kwargs) as client,
            client.stream("POST", url, headers=headers, json=payload) as resp,
        ):
            if resp.is_error:
                await resp.aread()
                resp.raise_for_status()
            async for line in resp.aiter_lines():
                frame = _parse_sse_frame(line)
                if frame is _DONE:
                    break
                if frame is None:
                    continue
                for event in _apply_chunk(frame, state):
                    yield event

        yield _build_response(state)
