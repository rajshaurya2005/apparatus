# /// script
# dependencies = ["google-genai>=1.0"]
# ///
"""Google Gemini API streaming provider via google-genai."""

from __future__ import annotations

import base64
import importlib
import inspect
import secrets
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

_CLIENT_OPTION_KEYS = frozenset({"vertexai", "project", "location", "http_options"})
_B64_SIG_PREFIX = "b64:"
_STR_SIG_PREFIX = "google:"
_DEFAULT_HTTP_OPTIONS: dict[str, Any] = {"retry_options": {"attempts": 1}}


@dataclass(slots=True)
class _StreamState:
    text_chunks: list[str] = field(default_factory=list)
    thinking_chunks: list[str] = field(default_factory=list)
    thought_signature: str | None = None
    tool_calls: list[tuple[ToolCall, str | None]] = field(default_factory=list)
    usage: Usage | None = None
    stop_reason: str | None = None


def _encode_signature(sig: bytes | str | None) -> str | None:
    if sig is None:
        return None
    if isinstance(sig, bytes):
        encoded = base64.b64encode(sig).decode("ascii")
        return f"{_B64_SIG_PREFIX}{encoded}"
    text = str(sig)
    if text.startswith((_B64_SIG_PREFIX, _STR_SIG_PREFIX)):
        return text
    return f"{_STR_SIG_PREFIX}{text}"


def _decode_signature(sig: str | None) -> bytes | str | None:
    if sig is None:
        return None
    if sig.startswith(_B64_SIG_PREFIX):
        return base64.b64decode(sig[len(_B64_SIG_PREFIX) :])
    if sig.startswith(_STR_SIG_PREFIX):
        return sig[len(_STR_SIG_PREFIX) :]
    return None


def _media_to_google_part(media: Media, types: Any) -> Any:
    if isinstance(media.data, bytes):
        return types.Part.from_bytes(data=media.data, mime_type=media.mime_type)
    if media.data.startswith("data:") and "," in media.data:
        raw = base64.b64decode(media.data.split(",", 1)[1])
        return types.Part.from_bytes(data=raw, mime_type=media.mime_type)
    if "://" in media.data:
        return types.Part.from_uri(file_uri=media.data, mime_type=media.mime_type)
    return types.Part.from_bytes(
        data=base64.b64decode(media.data),
        mime_type=media.mime_type,
    )


def _tool_result_to_google_parts(
    part: ToolResult,
    call_names: dict[str, str],
    types: Any,
) -> list[Any]:
    fn_name = call_names.get(part.tool_call_id, part.tool_call_id)
    text = "\n".join(item.text for item in part.content if isinstance(item, Text))
    response = {"error": text} if part.is_error else {"result": text}
    result_parts = [types.Part.from_function_response(name=fn_name, response=response)]
    result_parts.extend(
        _media_to_google_part(item, types)
        for item in part.content
        if isinstance(item, Media)
    )
    return result_parts


def _thinking_to_google_part(part: Thinking, types: Any) -> Any | None:
    decoded = _decode_signature(part.signature)
    if not part.text and decoded is None:
        return None
    kwargs: dict[str, Any] = {"text": part.text, "thought": True}
    if decoded is not None:
        kwargs["thought_signature"] = decoded
    return types.Part(**kwargs)


def _tool_call_to_google_part(
    part: ToolCall,
    call_names: dict[str, str],
    pending_fc_sig: bytes | str | None,
    types: Any,
) -> Any:
    call_names[part.id] = part.name
    fc_part = types.Part.from_function_call(name=part.name, args=part.args)
    if pending_fc_sig is not None:
        fc_part.thought_signature = pending_fc_sig
    return fc_part


def _convert_message_parts(
    msg: Message,
    call_names: dict[str, str],
    types: Any,
) -> list[Any]:
    has_tool_call = any(isinstance(part, ToolCall) for part in msg.parts)
    pending_fc_sig: bytes | str | None = None
    wire_parts: list[Any] = []

    for part in msg.parts:
        if isinstance(part, Text):
            if part.text:
                wire_parts.append(types.Part.from_text(text=part.text))
            continue
        if isinstance(part, Thinking) and has_tool_call and not part.text:
            decoded = _decode_signature(part.signature)
            pending_fc_sig = decoded if decoded is not None else pending_fc_sig
            continue
        if isinstance(part, Thinking):
            thought_part = _thinking_to_google_part(part, types)
            if thought_part is not None:
                wire_parts.append(thought_part)
            continue
        if isinstance(part, ToolCall):
            wire_parts.append(
                _tool_call_to_google_part(part, call_names, pending_fc_sig, types)
            )
            pending_fc_sig = None
            continue
        if isinstance(part, ToolResult):
            wire_parts.extend(_tool_result_to_google_parts(part, call_names, types))
            continue
        wire_parts.append(_media_to_google_part(part, types))

    return wire_parts


def _split_system_messages(messages: list[Message]) -> tuple[str | None, list[Message]]:
    system_texts: list[str] = []
    idx = 0
    while idx < len(messages) and messages[idx].role == "system":
        system_texts.append(messages[idx].text)
        idx += 1
    instruction = "\n\n".join(system_texts) if system_texts else None
    return instruction, messages[idx:]


def _to_google_contents(messages: list[Message], types: Any) -> list[Any]:
    call_names: dict[str, str] = {}
    grouped: list[tuple[str, list[Any]]] = []
    for msg in messages:
        if msg.role == "system":
            continue
        role = "model" if msg.role == "assistant" else "user"
        parts = _convert_message_parts(msg, call_names, types)
        if not parts:
            continue
        if grouped and grouped[-1][0] == role:
            grouped[-1][1].extend(parts)
        else:
            grouped.append((role, parts))
    return [types.Content(role=role, parts=parts) for role, parts in grouped]


def _to_google_tools(tools: list[ToolSchema], types: Any) -> list[Any]:
    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description,
            parameters=tool.parameters,
        )
        for tool in tools
    ]
    return [types.Tool(function_declarations=declarations)]


def _build_request(
    api_key: str,
    messages: list[Message],
    tools: list[ToolSchema],
    options: dict[str, Any],
    types: Any,
) -> tuple[dict[str, Any], list[Any], Any]:
    opts = dict(options)
    client_kwargs: dict[str, Any] = {}
    if api_key:
        client_kwargs["api_key"] = api_key
    for key in _CLIENT_OPTION_KEYS:
        if key in opts:
            client_kwargs[key] = opts.pop(key)
    if "http_options" not in client_kwargs:
        client_kwargs["http_options"] = dict(_DEFAULT_HTTP_OPTIONS)
    elif (
        isinstance(client_kwargs["http_options"], dict)
        and "retry_options" not in client_kwargs["http_options"]
    ):
        client_kwargs["http_options"] = {
            **_DEFAULT_HTTP_OPTIONS,
            **client_kwargs["http_options"],
        }

    system_instruction, body_messages = _split_system_messages(messages)
    contents = _to_google_contents(body_messages, types)

    config_kwargs: dict[str, Any] = {}
    if system_instruction is not None:
        config_kwargs["system_instruction"] = system_instruction
    if tools:
        config_kwargs["tools"] = _to_google_tools(tools, types)
    config_kwargs.update(opts)
    config = types.GenerateContentConfig(**config_kwargs) if config_kwargs else None
    return client_kwargs, contents, config


def _apply_part(part: Any, state: _StreamState) -> Event | None:
    sig = _encode_signature(getattr(part, "thought_signature", None))

    if getattr(part, "thought", False):
        if sig is not None:
            state.thought_signature = sig
        text = getattr(part, "text", None) or ""
        if not text:
            return None
        state.thinking_chunks.append(text)
        return Event("thinking_delta", {"text": text})

    fc = getattr(part, "function_call", None)
    if fc is not None:
        fc_id = getattr(fc, "id", None) or f"call_{secrets.token_hex(4)}"
        args = dict(fc.args) if getattr(fc, "args", None) else {}
        call = ToolCall(id=str(fc_id), name=str(fc.name), args=args)
        state.tool_calls.append((call, sig))
        return None

    if sig is not None:
        state.thought_signature = sig

    text = getattr(part, "text", None)
    if text:
        state.text_chunks.append(text)
        return Event("text_delta", {"text": text})
    return None


def _apply_chunk(chunk: Any, state: _StreamState) -> list[Event]:
    raw_usage = getattr(chunk, "usage_metadata", None)
    if raw_usage is not None:
        state.usage = Usage(
            input_tokens=int(getattr(raw_usage, "prompt_token_count", 0) or 0),
            output_tokens=int(getattr(raw_usage, "candidates_token_count", 0) or 0),
        )

    candidates = getattr(chunk, "candidates", None)
    if not candidates:
        return []

    candidate = candidates[0]
    reason = getattr(candidate, "finish_reason", None)
    if reason:
        state.stop_reason = str(getattr(reason, "value", None) or reason)

    content = getattr(candidate, "content", None)
    raw_parts = getattr(content, "parts", None) or []
    return [
        event for part in raw_parts if (event := _apply_part(part, state)) is not None
    ]


def _build_response(state: _StreamState) -> Response:
    parts: list[Part] = []
    if state.thinking_chunks or state.thought_signature is not None:
        parts.append(
            Thinking(
                text="".join(state.thinking_chunks),
                signature=state.thought_signature,
            )
        )
    if state.text_chunks:
        parts.append(Text("".join(state.text_chunks)))
    for call, fc_sig in state.tool_calls:
        if fc_sig is not None:
            parts.append(Thinking(text="", signature=fc_sig))
        parts.append(call)
    return Response(
        message=Message(role="assistant", parts=parts),
        usage=state.usage,
        stop_reason=state.stop_reason,
    )


async def _close_aio(aio: Any) -> None:
    aclose = getattr(aio, "aclose", None)
    if not callable(aclose):
        return
    result = aclose()
    if inspect.isawaitable(result):
        await result


class Plugin:
    """Google Gemini API Provider plugin."""

    def __init__(
        self,
        model: str = "gemini-2.5-pro",
        api_key: str = "",
        **options: Any,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.options = options

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        """Stream deltas and final Response via the Google Gemini API."""
        genai = importlib.import_module("google.genai")
        types = getattr(genai, "types", None) or importlib.import_module(
            "google.genai.types"
        )
        client_kwargs, contents, config = _build_request(
            self.api_key, messages, tools, self.options, types
        )
        client = genai.Client(**client_kwargs)
        state = _StreamState()

        try:
            stream = await client.aio.models.generate_content_stream(
                model=self.model,
                contents=contents,
                config=config,
            )
            async for chunk in stream:
                for event in _apply_chunk(chunk, state):
                    yield event
        finally:
            await _close_aio(client.aio)

        yield _build_response(state)
