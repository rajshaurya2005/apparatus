from __future__ import annotations

import base64
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from harness import (
    Event,
    Media,
    Message,
    Provider,
    Response,
    Text,
    Thinking,
    ToolCall,
    ToolResult,
    ToolSchema,
    Usage,
    resolve_plugin,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGINS_DIR = REPO_ROOT / "plugins"
SAMPLE_TOOL = ToolSchema(
    name="get_weather",
    description="Look up weather.",
    parameters={
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
)


async def _collect(
    provider: Provider,
    messages: list[Message],
    tools: list[ToolSchema] | None = None,
) -> tuple[list[Event], Response]:
    items = [item async for item in provider.stream(messages, tools or [])]
    events = [item for item in items if isinstance(item, Event)]
    responses = [item for item in items if isinstance(item, Response)]
    assert len(responses) == 1
    return events, responses[0]


def _fake_module(name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}"


class _FakeHttpxResponse:
    def __init__(
        self,
        lines: list[str],
        error: Exception | None,
        captured: dict[str, Any],
    ) -> None:
        self._lines = lines
        self._error = error
        self._captured = captured
        self.is_error = error is not None

    async def aread(self) -> bytes:
        self._captured["aread_called"] = True
        return b"error-body"

    def raise_for_status(self) -> None:
        if self._error is not None:
            raise self._error

    async def aiter_lines(self) -> Any:
        for line in self._lines:
            yield line

    async def __aenter__(self) -> _FakeHttpxResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeHttpxClient:
    def __init__(
        self,
        lines: list[str],
        error: Exception | None,
        captured: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        self._lines = lines
        self._error = error
        self._captured = captured
        captured["client_kwargs"] = kwargs

    async def __aenter__(self) -> _FakeHttpxClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def stream(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, Any],
    ) -> _FakeHttpxResponse:
        self._captured["calls"] += 1
        self._captured["method"] = method
        self._captured["url"] = url
        self._captured["headers"] = headers
        self._captured["payload"] = json
        return _FakeHttpxResponse(self._lines, self._error, self._captured)


def _make_httpx_mock(
    lines: list[str],
    *,
    error: Exception | None = None,
) -> tuple[types.ModuleType, dict[str, Any]]:
    captured: dict[str, Any] = {"calls": 0}
    mod = _fake_module(
        "httpx",
        AsyncClient=lambda **kw: _FakeHttpxClient(lines, error, captured, **kw),
    )
    return mod, captured


class _FakeAnthropicStream:
    def __init__(
        self,
        raw_events: list[Any],
        final_message: Any,
        error: Exception | None,
    ) -> None:
        self._raw_events = raw_events
        self._final_message = final_message
        self._error = error

    def __aiter__(self) -> Any:
        return self._iterate()

    async def _iterate(self) -> Any:
        if self._error is not None:
            raise self._error
        for event in self._raw_events:
            yield event

    async def get_final_message(self) -> Any:
        return self._final_message

    async def __aenter__(self) -> _FakeAnthropicStream:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeAnthropicClient:
    def __init__(
        self,
        raw_events: list[Any],
        final_message: Any,
        error: Exception | None,
        captured: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        captured["client_kwargs"] = kwargs
        self.messages = SimpleNamespace(
            stream=lambda **params: self._open_stream(
                raw_events, final_message, error, captured, params
            )
        )

    def _open_stream(
        self,
        raw_events: list[Any],
        final_message: Any,
        error: Exception | None,
        captured: dict[str, Any],
        params: dict[str, Any],
    ) -> _FakeAnthropicStream:
        captured["calls"] += 1
        captured["params"] = params
        return _FakeAnthropicStream(raw_events, final_message, error)

    async def __aenter__(self) -> _FakeAnthropicClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


def _make_anthropic_mock(
    raw_events: list[Any],
    final_message: Any,
    *,
    error: Exception | None = None,
) -> tuple[types.ModuleType, dict[str, Any]]:
    captured: dict[str, Any] = {"calls": 0}
    mod = _fake_module(
        "anthropic",
        AsyncAnthropic=lambda **kw: _FakeAnthropicClient(
            raw_events, final_message, error, captured, **kw
        ),
    )
    return mod, captured


class _FakeGooglePart:
    def __init__(self, **kwargs: Any) -> None:
        self.thought_signature: Any = None
        for key, value in kwargs.items():
            setattr(self, key, value)

    @classmethod
    def from_text(cls, *, text: str) -> _FakeGooglePart:
        return cls(kind="text", text=text)

    @classmethod
    def from_bytes(cls, *, data: bytes, mime_type: str) -> _FakeGooglePart:
        return cls(kind="bytes", data=data, mime_type=mime_type)

    @classmethod
    def from_uri(cls, *, file_uri: str, mime_type: str) -> _FakeGooglePart:
        return cls(kind="uri", file_uri=file_uri, mime_type=mime_type)

    @classmethod
    def from_function_call(cls, *, name: str, args: dict[str, Any]) -> _FakeGooglePart:
        return cls(kind="function_call", name=name, args=args)

    @classmethod
    def from_function_response(
        cls,
        *,
        name: str,
        response: dict[str, Any],
    ) -> _FakeGooglePart:
        return cls(kind="function_response", name=name, response=response)


class _FakeGoogleModels:
    def __init__(
        self,
        chunks: list[Any],
        error: Exception | None,
        captured: dict[str, Any],
    ) -> None:
        self._chunks = chunks
        self._error = error
        self._captured = captured

    async def _iterate(self) -> Any:
        for chunk in self._chunks:
            yield chunk

    async def generate_content_stream(
        self,
        *,
        model: str,
        contents: list[Any],
        config: Any,
    ) -> Any:
        self._captured["calls"] += 1
        self._captured["model"] = model
        self._captured["contents"] = contents
        self._captured["config"] = config
        if self._error is not None:
            raise self._error
        return self._iterate()


class _FakeGoogleAio:
    def __init__(
        self,
        chunks: list[Any],
        error: Exception | None,
        captured: dict[str, Any],
    ) -> None:
        self.models = _FakeGoogleModels(chunks, error, captured)
        self._captured = captured

    async def aclose(self) -> None:
        self._captured["closed"] += 1


def _make_google_mock(
    chunks: list[Any],
    *,
    error: Exception | None = None,
) -> tuple[dict[str, types.ModuleType], dict[str, Any]]:
    captured: dict[str, Any] = {"calls": 0, "closed": 0}
    types_mod = _fake_module(
        "google.genai.types",
        Part=_FakeGooglePart,
        Content=lambda **kw: SimpleNamespace(**kw),
        FunctionDeclaration=lambda **kw: SimpleNamespace(**kw),
        Tool=lambda **kw: SimpleNamespace(**kw),
        GenerateContentConfig=lambda **kw: SimpleNamespace(**kw),
    )

    def _make_client(**kwargs: Any) -> Any:
        captured["client_kwargs"] = kwargs
        return SimpleNamespace(aio=_FakeGoogleAio(chunks, error, captured))

    genai_mod = _fake_module("google.genai", Client=_make_client, types=types_mod)
    google_pkg = _fake_module("google", genai=genai_mod)
    modules = {
        "google": google_pkg,
        "google.genai": genai_mod,
        "google.genai.types": types_mod,
    }
    return modules, captured


def _google_chunk(
    parts: list[Any],
    *,
    finish_reason: Any = None,
    usage: tuple[int, int] | None = None,
) -> Any:
    usage_meta = (
        SimpleNamespace(prompt_token_count=usage[0], candidates_token_count=usage[1])
        if usage is not None
        else None
    )
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=parts),
                finish_reason=finish_reason,
            )
        ],
        usage_metadata=usage_meta,
    )


class TestProviderResolution(unittest.TestCase):
    def test_all_providers_resolve_and_conform_to_protocol(self) -> None:
        for name in ("openai_compat", "anthropic", "google"):
            plugin = resolve_plugin(f"providers.{name}", REPO_ROOT, PLUGINS_DIR)
            self.assertIsInstance(plugin, Provider)


class TestOpenAICompatProvider(unittest.IsolatedAsyncioTestCase):
    async def test_sse_stream_text_and_thinking_deltas_and_usage(self) -> None:
        sse_lines = [
            ": keepalive",
            "",
            _sse({"choices": [{"delta": {"reasoning_content": "Step 1. "}}]}),
            _sse({"choices": [{"delta": {"reasoning": "Step 2."}}]}),
            _sse({"choices": [{"delta": {"content": "Hello "}}]}),
            _sse({"choices": [{"delta": {"content": "world"}}]}),
            _sse(
                {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}
            ),
            "data: [DONE]",
            _sse({"choices": [{"delta": {"content": "ignored"}}]}),
        ]
        httpx_mod, _ = _make_httpx_mock(sse_lines)
        provider = resolve_plugin("providers.openai_compat", REPO_ROOT, PLUGINS_DIR)

        with mock.patch.dict(sys.modules, {"httpx": httpx_mod}):
            events, response = await _collect(provider, [Message.user("hi")])

        self.assertEqual(
            [(e.type, e.data["text"]) for e in events],
            [
                ("thinking_delta", "Step 1. "),
                ("thinking_delta", "Step 2."),
                ("text_delta", "Hello "),
                ("text_delta", "world"),
            ],
        )
        self.assertEqual(response.usage, Usage(11, 7))
        self.assertEqual(
            response.message.parts,
            [Thinking("Step 1. Step 2."), Text("Hello world")],
        )

    async def test_sse_fragmented_and_parallel_none_index_tool_calls(self) -> None:
        sse_lines = [
            _sse(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": None,
                                        "id": "call_1",
                                        "function": {
                                            "name": "get_weather",
                                            "arguments": '{"city":',
                                        },
                                    },
                                    {
                                        "index": None,
                                        "id": "call_2",
                                        "function": {"name": "ping", "arguments": " "},
                                    },
                                    {
                                        "index": 2,
                                        "id": "call_3",
                                        "function": {
                                            "name": "noop",
                                            "arguments": "null",
                                        },
                                    },
                                ]
                            }
                        }
                    ]
                }
            ),
            _sse(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"index": 0, "function": {"arguments": '"NYC"}'}}
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                }
            ),
            "data: [DONE]",
        ]
        httpx_mod, _ = _make_httpx_mock(sse_lines)
        provider = resolve_plugin("providers.openai_compat", REPO_ROOT, PLUGINS_DIR)

        with mock.patch.dict(sys.modules, {"httpx": httpx_mod}):
            _, response = await _collect(provider, [Message.user("hi")])

        self.assertEqual(response.stop_reason, "tool_calls")
        self.assertEqual(
            response.message.parts,
            [
                ToolCall("call_1", "get_weather", {"city": "NYC"}),
                ToolCall("call_2", "ping", {}),
                ToolCall("call_3", "noop", {}),
            ],
        )

    async def test_outgoing_messages_media_and_tool_results(self) -> None:
        httpx_mod, captured = _make_httpx_mock(["data: [DONE]"])
        provider = resolve_plugin("providers.openai_compat", REPO_ROOT, PLUGINS_DIR)
        raw_b64 = base64.b64encode(b"raw").decode("ascii")
        data_uri = f"data:image/webp;base64,{raw_b64}"
        messages = [
            Message(role="system", parts=[Text("Be concise.")]),
            Message(
                role="user",
                parts=[
                    Text("Check"),
                    Media("image/png", b"png-bytes"),
                    Media("image/jpeg", "https://img.test/a.jpg"),
                    Media("image/webp", data_uri),
                    Media("image/gif", raw_b64),
                ],
            ),
            Message(
                role="assistant",
                parts=[ToolCall("call_0", "get_weather", {"city": "LA"})],
            ),
            Message(
                role="tool",
                parts=[
                    ToolResult("call_0", [Text("72F")]),
                    ToolResult("call_err", [Text("timeout")], is_error=True),
                    ToolResult(
                        "call_img",
                        [Text("shot"), Media("image/png", b"img")],
                        is_error=True,
                    ),
                ],
            ),
        ]

        with mock.patch.dict(sys.modules, {"httpx": httpx_mod}):
            await _collect(provider, messages, [SAMPLE_TOOL])

        wire = captured["payload"]["messages"]
        user_content = wire[1]["content"]
        expected_png = base64.b64encode(b"png-bytes").decode("ascii")
        self.assertEqual(
            user_content[1]["image_url"]["url"],
            f"data:image/png;base64,{expected_png}",
        )
        self.assertEqual(user_content[2]["image_url"]["url"], "https://img.test/a.jpg")
        self.assertEqual(user_content[3]["image_url"]["url"], data_uri)
        self.assertEqual(
            user_content[4]["image_url"]["url"],
            f"data:image/gif;base64,{raw_b64}",
        )
        self.assertEqual(
            wire[3], {"role": "tool", "tool_call_id": "call_0", "content": "72F"}
        )
        self.assertEqual(wire[4]["content"], "Error: timeout")
        self.assertEqual(wire[5]["content"][0], {"type": "text", "text": "Error:"})
        self.assertEqual(wire[5]["content"][2]["type"], "image_url")

    async def test_options_forwarding_stream_enforcement_and_empty_api_key(
        self,
    ) -> None:
        httpx_mod, captured = _make_httpx_mock(["data: [DONE]"])
        provider = resolve_plugin(
            {
                "use": "providers.openai_compat",
                "model": "gpt-test",
                "base_url": "https://example.test/v1/",
                "api_key": "",
                "temperature": 0.2,
                "timeout": 15.0,
                "extra_headers": {"X-Custom": "1"},
                "stream": False,
                "stream_options": False,
            },
            REPO_ROOT,
            PLUGINS_DIR,
        )

        with mock.patch.dict(sys.modules, {"httpx": httpx_mod}):
            await _collect(provider, [Message.user("hi")], [SAMPLE_TOOL])

        self.assertEqual(captured["url"], "https://example.test/v1/chat/completions")
        self.assertNotIn("Authorization", captured["headers"])
        self.assertEqual(captured["headers"]["X-Custom"], "1")
        self.assertEqual(captured["client_kwargs"], {"timeout": 15.0})
        payload = captured["payload"]
        self.assertTrue(payload["stream"])
        self.assertNotIn("stream_options", payload)
        self.assertEqual(payload["temperature"], 0.2)
        self.assertEqual(payload["tools"][0]["function"]["name"], "get_weather")

    async def test_non_object_tool_arguments_raise_value_error(self) -> None:
        for bad_args in ("[1, 2]", "42"):
            sse_lines = [
                _sse(
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_bad",
                                            "function": {
                                                "name": "get_weather",
                                                "arguments": bad_args,
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ),
                "data: [DONE]",
            ]
            httpx_mod, _ = _make_httpx_mock(sse_lines)
            provider = resolve_plugin("providers.openai_compat", REPO_ROOT, PLUGINS_DIR)
            with (
                mock.patch.dict(sys.modules, {"httpx": httpx_mod}),
                self.assertRaisesRegex(ValueError, "JSON object"),
            ):
                await _collect(provider, [Message.user("hi")])

    async def test_fail_fast_http_error_without_retries(self) -> None:
        httpx_mod, captured = _make_httpx_mock([], error=RuntimeError("401 auth"))
        provider = resolve_plugin("providers.openai_compat", REPO_ROOT, PLUGINS_DIR)

        with (
            mock.patch.dict(sys.modules, {"httpx": httpx_mod}),
            self.assertRaisesRegex(RuntimeError, "401 auth"),
        ):
            await _collect(provider, [Message.user("hi")])

        self.assertEqual(captured["calls"], 1)
        self.assertTrue(captured.get("aread_called"))


class TestAnthropicProvider(unittest.IsolatedAsyncioTestCase):
    async def test_streaming_deltas_and_final_response(self) -> None:
        raw_events = [
            SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(type="thinking_delta", thinking="Let me check."),
            ),
            SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(type="text_delta", text="Sunny."),
            ),
            SimpleNamespace(type="text", text="Sunny."),
        ]
        final_message = SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="thinking",
                    thinking="Let me check.",
                    signature="sig_anth_123",
                ),
                SimpleNamespace(type="text", text="Sunny."),
                SimpleNamespace(
                    type="tool_use",
                    id="toolu_1",
                    name="get_weather",
                    input={"city": "Paris"},
                ),
            ],
            usage=SimpleNamespace(input_tokens=20, output_tokens=9),
            stop_reason="tool_use",
        )
        anthropic_mod, _ = _make_anthropic_mock(raw_events, final_message)
        provider = resolve_plugin("providers.anthropic", REPO_ROOT, PLUGINS_DIR)

        with mock.patch.dict(sys.modules, {"anthropic": anthropic_mod}):
            events, response = await _collect(provider, [Message.user("hi")])

        self.assertEqual(
            [(e.type, e.data["text"]) for e in events],
            [("thinking_delta", "Let me check."), ("text_delta", "Sunny.")],
        )
        self.assertEqual(response.usage, Usage(20, 9))
        self.assertEqual(response.stop_reason, "tool_use")
        self.assertEqual(
            response.message.parts,
            [
                Thinking("Let me check.", signature="sig_anth_123"),
                Text("Sunny."),
                ToolCall("toolu_1", "get_weather", {"city": "Paris"}),
            ],
        )

    async def test_system_hoist_cache_control_and_unsigned_thinking_omission(
        self,
    ) -> None:
        final = SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
        anthropic_mod, captured = _make_anthropic_mock([], final)
        provider = resolve_plugin("providers.anthropic", REPO_ROOT, PLUGINS_DIR)
        messages = [
            Message(
                role="system",
                parts=[Text("System rules.")],
                meta={"cache_control": {"type": "ephemeral"}},
            ),
            Message(
                role="user",
                parts=[Text("Hello")],
                meta={"cache_control": {"type": "ephemeral"}},
            ),
            Message(
                role="assistant",
                parts=[
                    Thinking("Unsigned thought", signature=None),
                    Thinking("Signed thought", signature="sig_prev"),
                    ToolCall("toolu_0", "get_weather", {"city": "Rome"}),
                ],
            ),
            Message(role="assistant", parts=[Thinking("Only unsigned")]),
        ]

        with mock.patch.dict(sys.modules, {"anthropic": anthropic_mod}):
            await _collect(provider, messages, [SAMPLE_TOOL])

        params = captured["params"]
        self.assertEqual(
            params["system"],
            [
                {
                    "type": "text",
                    "text": "System rules.",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
        )
        self.assertEqual(params["tools"][0]["input_schema"], SAMPLE_TOOL.parameters)
        wire_msgs = params["messages"]
        self.assertEqual(len(wire_msgs), 2)
        self.assertEqual(
            wire_msgs[0]["content"][-1]["cache_control"],
            {"type": "ephemeral"},
        )
        self.assertEqual(
            wire_msgs[1]["content"][0],
            {
                "type": "thinking",
                "thinking": "Signed thought",
                "signature": "sig_prev",
            },
        )
        self.assertEqual(wire_msgs[1]["content"][1]["type"], "tool_use")

    async def test_media_variants_tool_results_and_base_url_forwarding(self) -> None:
        final = SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
        anthropic_mod, captured = _make_anthropic_mock([], final)
        provider = resolve_plugin(
            {
                "use": "providers.anthropic",
                "api_key": "ant-key",
                "base_url": "https://anthropic.proxy.test",
                "max_tokens": 4096,
                "temperature": 0.5,
            },
            REPO_ROOT,
            PLUGINS_DIR,
        )
        raw_b64 = base64.b64encode(b"doc").decode("ascii")
        messages = [
            Message(
                role="user",
                parts=[
                    Media("image/png", b"img"),
                    Media("application/pdf", f"data:application/pdf;base64,{raw_b64}"),
                    Media("image/jpeg", "https://img.test/cat.jpg"),
                ],
            ),
            Message(
                role="assistant",
                parts=[
                    ToolCall("toolu_0", "get_weather", {"city": "LA"}),
                    ToolCall("toolu_1", "get_weather", {"city": "NY"}),
                ],
            ),
            Message(
                role="tool",
                parts=[
                    ToolResult("toolu_0", [Text("boom")], is_error=True),
                    ToolResult("toolu_1", [Text("ok"), Media("image/png", b"px")]),
                ],
            ),
        ]

        with mock.patch.dict(sys.modules, {"anthropic": anthropic_mod}):
            await _collect(provider, messages)

        self.assertEqual(
            captured["client_kwargs"],
            {
                "api_key": "ant-key",
                "base_url": "https://anthropic.proxy.test",
                "max_retries": 0,
            },
        )
        self.assertEqual(captured["params"]["max_tokens"], 4096)
        self.assertEqual(captured["params"]["temperature"], 0.5)

        user_blocks = captured["params"]["messages"][0]["content"]
        self.assertEqual(user_blocks[0]["type"], "image")
        self.assertEqual(user_blocks[1]["type"], "document")
        self.assertEqual(user_blocks[1]["source"]["data"], raw_b64)
        self.assertEqual(
            user_blocks[2]["source"],
            {"type": "url", "url": "https://img.test/cat.jpg"},
        )

        tool_msg = captured["params"]["messages"][2]
        self.assertEqual(tool_msg["role"], "user")
        self.assertEqual(tool_msg["content"][0]["is_error"], True)
        self.assertEqual(tool_msg["content"][0]["content"], "boom")
        self.assertEqual(tool_msg["content"][1]["content"][1]["type"], "image")

    async def test_merges_consecutive_turns_skips_empty_text_and_foreign_sigs(
        self,
    ) -> None:
        final = SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
        anthropic_mod, captured = _make_anthropic_mock([], final)
        provider = resolve_plugin("providers.anthropic", REPO_ROOT, PLUGINS_DIR)
        messages = [
            Message(role="user", parts=[Text(""), Text("first")]),
            Message(role="user", parts=[Text("second")]),
            Message(
                role="assistant",
                parts=[
                    Thinking("from google bytes", signature="b64:AQID"),
                    Thinking("from google str", signature="google:g-sig"),
                    Text(""),
                    Text("reply"),
                ],
            ),
        ]
        with mock.patch.dict(sys.modules, {"anthropic": anthropic_mod}):
            await _collect(provider, messages)

        wire = captured["params"]["messages"]
        self.assertEqual(len(wire), 2)
        self.assertEqual(
            wire[0],
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "first"},
                    {"type": "text", "text": "second"},
                ],
            },
        )
        self.assertEqual(
            wire[1],
            {"role": "assistant", "content": [{"type": "text", "text": "reply"}]},
        )

    async def test_fail_fast_error_without_retries(self) -> None:
        anthropic_mod, captured = _make_anthropic_mock(
            [], None, error=RuntimeError("overloaded")
        )
        provider = resolve_plugin("providers.anthropic", REPO_ROOT, PLUGINS_DIR)

        with (
            mock.patch.dict(sys.modules, {"anthropic": anthropic_mod}),
            self.assertRaisesRegex(RuntimeError, "overloaded"),
        ):
            await _collect(provider, [Message.user("hi")])

        self.assertEqual(captured["calls"], 1)


class TestGoogleProvider(unittest.IsolatedAsyncioTestCase):
    async def test_streaming_deltas_and_response_assembly(self) -> None:
        raw_sig = b"\x01\x02\x03gemini-sig"
        chunks = [
            _google_chunk(
                [
                    SimpleNamespace(
                        thought=True,
                        text="Reasoning...",
                        thought_signature=raw_sig,
                    )
                ]
            ),
            _google_chunk(
                [
                    SimpleNamespace(thought=False, text="Answer."),
                    SimpleNamespace(
                        thought=False,
                        text=None,
                        function_call=SimpleNamespace(
                            id="fc_1", name="get_weather", args={"city": "Tokyo"}
                        ),
                    ),
                ],
                finish_reason=SimpleNamespace(value="STOP"),
                usage=(30, 12),
            ),
        ]
        modules, captured = _make_google_mock(chunks)
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)

        with mock.patch.dict(sys.modules, modules):
            events, response = await _collect(
                provider, [Message.user("Weather in Tokyo?")], [SAMPLE_TOOL]
            )

        self.assertEqual(captured["closed"], 1)
        self.assertEqual(
            [(e.type, e.data["text"]) for e in events],
            [("thinking_delta", "Reasoning..."), ("text_delta", "Answer.")],
        )
        self.assertEqual(response.usage, Usage(30, 12))
        self.assertEqual(response.stop_reason, "STOP")
        expected_sig = "b64:" + base64.b64encode(raw_sig).decode("ascii")
        self.assertEqual(
            response.message.parts,
            [
                Thinking("Reasoning...", signature=expected_sig),
                Text("Answer."),
                ToolCall("fc_1", "get_weather", {"city": "Tokyo"}),
            ],
        )

    async def test_system_tools_client_kwargs_and_default_no_retries(self) -> None:
        modules, captured = _make_google_mock([])
        provider = resolve_plugin(
            {
                "use": "providers.google",
                "model": "gemini-2.5-pro",
                "api_key": "gem-key",
                "temperature": 0.1,
                "project": "demo-proj",
            },
            REPO_ROOT,
            PLUGINS_DIR,
        )
        messages = [
            Message(role="system", parts=[Text("Sys A")]),
            Message(role="system", parts=[Text("Sys B")]),
            Message.user("hi"),
        ]
        with mock.patch.dict(sys.modules, modules):
            await _collect(provider, messages, [SAMPLE_TOOL])

        self.assertEqual(
            captured["client_kwargs"],
            {
                "api_key": "gem-key",
                "project": "demo-proj",
                "http_options": {"retry_options": {"attempts": 1}},
            },
        )
        config = captured["config"]
        self.assertEqual(config.system_instruction, "Sys A\n\nSys B")
        self.assertEqual(config.temperature, 0.1)
        decl = config.tools[0].function_declarations[0]
        self.assertEqual(decl.name, "get_weather")
        self.assertEqual(decl.parameters, SAMPLE_TOOL.parameters)

    async def test_custom_http_options_retry_override_preserved(self) -> None:
        modules, captured = _make_google_mock([])
        custom_opts = {"retry_options": {"attempts": 3}, "timeout": 10}
        provider = resolve_plugin(
            {"use": "providers.google", "http_options": custom_opts},
            REPO_ROOT,
            PLUGINS_DIR,
        )
        with mock.patch.dict(sys.modules, modules):
            await _collect(provider, [Message.user("hi")])
        self.assertEqual(captured["client_kwargs"]["http_options"], custom_opts)

    async def test_multi_turn_missing_function_call_id_and_incremental_names(
        self,
    ) -> None:
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)
        turn1_chunk = _google_chunk(
            [
                SimpleNamespace(
                    thought=False,
                    text=None,
                    function_call=SimpleNamespace(
                        id=None, name="tool_alpha", args={"x": 1}
                    ),
                )
            ]
        )
        turn2_chunk = _google_chunk(
            [
                SimpleNamespace(
                    thought=False,
                    text=None,
                    function_call=SimpleNamespace(
                        id=None, name="tool_beta", args={"y": 2}
                    ),
                )
            ]
        )

        mod1, _ = _make_google_mock([turn1_chunk])
        with mock.patch.dict(sys.modules, mod1):
            _, resp1 = await _collect(provider, [Message.user("go")])
        call1 = resp1.message.parts[0]
        assert isinstance(call1, ToolCall)

        mod2, _ = _make_google_mock([turn2_chunk])
        with mock.patch.dict(sys.modules, mod2):
            _, resp2 = await _collect(provider, [Message.user("go")])
        call2 = resp2.message.parts[0]
        assert isinstance(call2, ToolCall)
        self.assertNotEqual(call1.id, call2.id)

        mod3, captured = _make_google_mock([])
        history = [
            Message.user("run both"),
            Message(role="assistant", parts=[ToolCall("dup", "tool_alpha", {})]),
            Message(role="tool", parts=[ToolResult("dup", [Text("res1")])]),
            Message(role="assistant", parts=[ToolCall("dup", "tool_beta", {})]),
            Message(role="tool", parts=[ToolResult("dup", [Text("res2")])]),
        ]
        with mock.patch.dict(sys.modules, mod3):
            await _collect(provider, history)

        contents = captured["contents"]
        self.assertEqual(contents[2].parts[0].name, "tool_alpha")
        self.assertEqual(contents[4].parts[0].name, "tool_beta")

    async def test_function_call_only_thought_signature_roundtrip(self) -> None:
        fc_sig = b"\xaa\xbb\xccfc-sig"
        chunk = _google_chunk(
            [
                SimpleNamespace(
                    thought=False,
                    text=None,
                    thought_signature=fc_sig,
                    function_call=SimpleNamespace(
                        id="fc_sig_1", name="get_weather", args={"city": "NYC"}
                    ),
                )
            ]
        )
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)

        mod1, _ = _make_google_mock([chunk])
        with mock.patch.dict(sys.modules, mod1):
            events, resp = await _collect(provider, [Message.user("weather")])

        self.assertEqual(events, [])
        expected_sig = "b64:" + base64.b64encode(fc_sig).decode("ascii")
        self.assertEqual(
            resp.message.parts,
            [
                Thinking("", signature=expected_sig),
                ToolCall("fc_sig_1", "get_weather", {"city": "NYC"}),
            ],
        )

        mod2, captured = _make_google_mock([])
        history = [
            Message.user("weather"),
            resp.message,
            Message(role="tool", parts=[ToolResult("fc_sig_1", [Text("70F")])]),
        ]
        with mock.patch.dict(sys.modules, mod2):
            await _collect(provider, history)

        model_parts = captured["contents"][1].parts
        self.assertEqual(len(model_parts), 1)
        self.assertEqual(model_parts[0].kind, "function_call")
        self.assertEqual(model_parts[0].thought_signature, fc_sig)

    async def test_thought_text_and_function_call_preserve_distinct_signatures(
        self,
    ) -> None:
        thought_sig = b"\x01thought-sig"
        fc_sig = b"\x02fc-sig"
        chunks = [
            _google_chunk(
                [
                    SimpleNamespace(
                        thought=True,
                        text="Checking NYC weather.",
                        thought_signature=thought_sig,
                    ),
                    SimpleNamespace(
                        thought=False,
                        text=None,
                        thought_signature=fc_sig,
                        function_call=SimpleNamespace(
                            id="fc_both", name="get_weather", args={"city": "NYC"}
                        ),
                    ),
                ]
            )
        ]
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)
        mod1, _ = _make_google_mock(chunks)
        with mock.patch.dict(sys.modules, mod1):
            _, resp = await _collect(provider, [Message.user("weather")])

        mod2, captured = _make_google_mock([])
        history = [
            Message.user("weather"),
            resp.message,
            Message(role="tool", parts=[ToolResult("fc_both", [Text("72F")])]),
        ]
        with mock.patch.dict(sys.modules, mod2):
            await _collect(provider, history)

        model_parts = captured["contents"][1].parts
        self.assertEqual(len(model_parts), 2)
        self.assertTrue(model_parts[0].thought)
        self.assertEqual(model_parts[0].text, "Checking NYC weather.")
        self.assertEqual(model_parts[0].thought_signature, thought_sig)
        self.assertEqual(model_parts[1].kind, "function_call")
        self.assertEqual(model_parts[1].thought_signature, fc_sig)

    async def test_google_signatures_roundtrip_and_foreign_sigs_omitted(self) -> None:
        mod1, _ = _make_google_mock(
            [
                _google_chunk(
                    [
                        SimpleNamespace(
                            thought=True, text="Plain", thought_signature="sig1"
                        )
                    ]
                )
            ]
        )
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)
        with mock.patch.dict(sys.modules, mod1):
            _, resp = await _collect(provider, [Message.user("hi")])

        mod2, captured = _make_google_mock([])
        encoded_bytes = "b64:" + base64.b64encode(b"raw-sig").decode("ascii")
        messages = [
            Message(role="user", parts=[Text(""), Text("u1")]),
            Message(role="user", parts=[Text("u2")]),
            Message(
                role="assistant",
                parts=[
                    resp.message.parts[0],
                    Thinking("Bytes sig", signature=encoded_bytes),
                    Thinking("Anthropic sig", signature="sig_anth_foreign"),
                ],
            ),
        ]
        with mock.patch.dict(sys.modules, mod2):
            await _collect(provider, messages)

        contents = captured["contents"]
        self.assertEqual(len(contents), 2)
        self.assertEqual([p.text for p in contents[0].parts], ["u1", "u2"])
        parts = contents[1].parts
        self.assertEqual(parts[0].thought_signature, "sig1")
        self.assertEqual(parts[1].thought_signature, b"raw-sig")
        self.assertIsNone(parts[2].thought_signature)

    async def test_media_variants_and_tool_result_with_media(self) -> None:
        mod, captured = _make_google_mock([])
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)
        raw_b64 = base64.b64encode(b"b64-img").decode("ascii")
        messages = [
            Message(
                role="user",
                parts=[
                    Media("image/png", b"raw-img"),
                    Media("video/mp4", "gs://bucket/clip.mp4"),
                    Media("image/jpeg", f"data:image/jpeg;base64,{raw_b64}"),
                    Media("image/gif", raw_b64),
                ],
            ),
            Message(
                role="assistant",
                parts=[ToolCall("c1", "get_weather", {"city": "Seoul"})],
            ),
            Message(
                role="tool",
                parts=[
                    ToolResult("c1", [Text("chart"), Media("image/png", b"px")]),
                    ToolResult("c2", [Text("failed")], is_error=True),
                ],
            ),
        ]

        with mock.patch.dict(sys.modules, mod):
            await _collect(provider, messages)

        user_parts = captured["contents"][0].parts
        self.assertEqual(user_parts[0].kind, "bytes")
        self.assertEqual(user_parts[0].data, b"raw-img")
        self.assertEqual(user_parts[1].kind, "uri")
        self.assertEqual(user_parts[1].file_uri, "gs://bucket/clip.mp4")
        self.assertEqual(user_parts[2].data, b"b64-img")
        self.assertEqual(user_parts[3].data, b"b64-img")

        tool_parts = captured["contents"][2].parts
        self.assertEqual(tool_parts[0].kind, "function_response")
        self.assertEqual(tool_parts[0].name, "get_weather")
        self.assertEqual(tool_parts[0].response, {"result": "chart"})
        self.assertEqual(tool_parts[1].kind, "bytes")
        self.assertEqual(tool_parts[1].data, b"px")
        self.assertEqual(tool_parts[2].response, {"error": "failed"})

    async def test_fail_fast_error_closes_aio_without_retries(self) -> None:
        modules, captured = _make_google_mock([], error=RuntimeError("quota"))
        provider = resolve_plugin("providers.google", REPO_ROOT, PLUGINS_DIR)

        with (
            mock.patch.dict(sys.modules, modules),
            self.assertRaisesRegex(RuntimeError, "quota"),
        ):
            await _collect(provider, [Message.user("hi")])

        self.assertEqual(captured["calls"], 1)
        self.assertEqual(captured["closed"], 1)


if __name__ == "__main__":
    unittest.main()
