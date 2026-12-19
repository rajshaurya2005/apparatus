# /// script
# dependencies = ["anthropic>=0.40"]
# ///
"""Anthropic Messages API streaming provider."""

from __future__ import annotations

import base64
import importlib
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

_FOREIGN_SIG_PREFIXES = ("b64:", "google:")


def _media_to_block(media: Media) -> dict[str, Any]:
    block_type = "image" if media.mime_type.startswith("image/") else "document"
    if isinstance(media.data, bytes):
        source: dict[str, Any] = {
            "type": "base64",
            "media_type": media.mime_type,
            "data": base64.b64encode(media.data).decode("ascii"),
        }
        return {"type": block_type, "source": source}

    if media.data.startswith(("http://", "https://")):
        return {"type": block_type, "source": {"type": "url", "url": media.data}}

    raw = (
        media.data.split(",", 1)[1]
        if media.data.startswith("data:") and "," in media.data
        else media.data
    )
    return {
        "type": block_type,
        "source": {"type": "base64", "media_type": media.mime_type, "data": raw},
    }


def _tool_result_to_block(result: ToolResult) -> dict[str, Any]:
    if all(isinstance(item, Text) for item in result.content):
        content: str | list[dict[str, Any]] = "\n".join(
            item.text for item in result.content if isinstance(item, Text)
        )
    else:
        content = [
            {"type": "text", "text": item.text}
            if isinstance(item, Text)
            else _media_to_block(item)
            for item in result.content
        ]
    return {
        "type": "tool_result",
        "tool_use_id": result.tool_call_id,
        "content": content,
        "is_error": result.is_error,
    }


def _part_to_block(part: Part) -> dict[str, Any] | None:
    if isinstance(part, Text):
        return {"type": "text", "text": part.text} if part.text else None
    if isinstance(part, Thinking):
        if (
            not part.text
            or part.signature is None
            or part.signature.startswith(_FOREIGN_SIG_PREFIXES)
        ):
            return None
        return {
            "type": "thinking",
            "thinking": part.text,
            "signature": part.signature,
        }
    if isinstance(part, ToolCall):
        return {
            "type": "tool_use",
            "id": part.id,
            "name": part.name,
            "input": part.args,
        }
    if isinstance(part, ToolResult):
        return _tool_result_to_block(part)
    return _media_to_block(part)


def _split_system_messages(
    messages: list[Message],
) -> tuple[list[dict[str, Any]], list[Message]]:
    system_blocks: list[dict[str, Any]] = []
    idx = 0
    while idx < len(messages) and messages[idx].role == "system":
        msg = messages[idx]
        block: dict[str, Any] = {"type": "text", "text": msg.text}
        cache_control = msg.meta.get("cache_control")
        if cache_control is not None:
            block["cache_control"] = cache_control
        system_blocks.append(block)
        idx += 1
    return system_blocks, messages[idx:]


def _to_anthropic_messages(messages: list[Message]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            continue
        role = "user" if msg.role == "tool" else msg.role
        blocks = [
            block for part in msg.parts if (block := _part_to_block(part)) is not None
        ]
        if not blocks:
            continue
        cache_control = msg.meta.get("cache_control")
        if cache_control is not None:
            blocks[-1]["cache_control"] = cache_control
        if wire and wire[-1]["role"] == role:
            wire[-1]["content"].extend(blocks)
        else:
            wire.append({"role": role, "content": blocks})
    return wire


def _to_anthropic_tools(tools: list[ToolSchema]) -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.parameters,
        }
        for tool in tools
    ]


def _build_request(
    model: str,
    api_key: str,
    max_tokens: int,
    messages: list[Message],
    tools: list[ToolSchema],
    options: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    opts = dict(options)
    client_kwargs: dict[str, Any] = {"max_retries": 0}
    if api_key:
        client_kwargs["api_key"] = api_key
    if "base_url" in opts:
        client_kwargs["base_url"] = opts.pop("base_url")

    system_blocks, body_messages = _split_system_messages(messages)
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": _to_anthropic_messages(body_messages),
    }
    if system_blocks:
        params["system"] = system_blocks
    if tools:
        params["tools"] = _to_anthropic_tools(tools)
    params.update(opts)
    return client_kwargs, params


def _extract_delta(raw_event: Any) -> Event | None:
    if getattr(raw_event, "type", None) != "content_block_delta":
        return None
    delta = getattr(raw_event, "delta", None)
    delta_type = getattr(delta, "type", None)
    if delta_type == "text_delta":
        text = getattr(delta, "text", "")
        return Event("text_delta", {"text": text}) if text else None
    if delta_type == "thinking_delta":
        thinking = getattr(delta, "thinking", "")
        return Event("thinking_delta", {"text": thinking}) if thinking else None
    return None


def _extract_part(block: Any) -> Part | None:
    block_type = getattr(block, "type", None)
    if block_type == "text":
        return Text(str(getattr(block, "text", "")))
    if block_type == "thinking":
        return Thinking(
            text=str(getattr(block, "thinking", "")),
            signature=getattr(block, "signature", None),
        )
    if block_type == "tool_use":
        return ToolCall(
            id=str(getattr(block, "id", "")),
            name=str(getattr(block, "name", "")),
            args=dict(getattr(block, "input", None) or {}),
        )
    return None


def _build_response(final: Any) -> Response:
    parts = [
        part
        for block in getattr(final, "content", [])
        if (part := _extract_part(block)) is not None
    ]
    raw_usage = getattr(final, "usage", None)
    usage = (
        Usage(
            input_tokens=int(getattr(raw_usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(raw_usage, "output_tokens", 0) or 0),
        )
        if raw_usage is not None
        else None
    )
    return Response(
        message=Message(role="assistant", parts=parts),
        usage=usage,
        stop_reason=getattr(final, "stop_reason", None),
    )


class Plugin:
    """Anthropic Messages API Provider plugin."""

    def __init__(
        self,
        model: str = "claude-sonnet-4-6",
        api_key: str = "",
        max_tokens: int = 8192,
        **options: Any,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.options = options

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        """Stream deltas and final Response via the Anthropic Messages API."""
        anthropic = importlib.import_module("anthropic")
        client_kwargs, params = _build_request(
            self.model, self.api_key, self.max_tokens, messages, tools, self.options
        )

        async with (
            anthropic.AsyncAnthropic(**client_kwargs) as client,
            client.messages.stream(**params) as msg_stream,
        ):
            async for raw_event in msg_stream:
                delta_event = _extract_delta(raw_event)
                if delta_event is not None:
                    yield delta_event
            final = await msg_stream.get_final_message()

        yield _build_response(final)
