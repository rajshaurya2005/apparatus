from __future__ import annotations

import dataclasses
import unittest
from typing import TYPE_CHECKING, Any

import harness
from harness import (
    Deny,
    Event,
    Extension,
    Hook,
    Media,
    Message,
    Provider,
    Response,
    RunContext,
    RunResult,
    SessionInfo,
    Store,
    Text,
    Thinking,
    Tool,
    ToolCall,
    ToolResult,
    ToolSchema,
    Usage,
)
from harness.loop import _MemoryStore
from harness.protocols import SessionInfo as ProtocolSessionInfo
from harness.types import SessionInfo as TypesSessionInfo

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class _DummyProvider:
    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        yield Response(message=Message.assistant("ok"))


class _DummyTool:
    schema = ToolSchema(name="dummy", description="d", parameters={"type": "object"})

    async def run(self, **args: Any) -> str:
        return "ok"


class _DummyHook:
    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
        return None


class _DummyExtension:
    async def setup(self, harness_obj: Any) -> None:
        return None

    async def teardown(self) -> None:
        return None


class TestTypesAndProtocols(unittest.TestCase):
    def test_parts_are_frozen_slotted_and_preserve_fields(self) -> None:
        text = Text("hello")
        thinking = Thinking("step 1", signature="sig-abc")
        call = ToolCall(id="c1", name="read", args={"path": "a.txt"})
        media_bytes = Media(mime_type="image/png", data=b"\x89PNG")
        media_url = Media(mime_type="image/jpeg", data="https://example.com/a.jpg")
        result = ToolResult(
            tool_call_id="c1",
            content=[text, media_bytes],
            is_error=True,
        )

        for part in (text, thinking, call, media_bytes, media_url, result):
            self.assertTrue(dataclasses.is_dataclass(part))
            self.assertTrue(hasattr(type(part), "__slots__"))

        with self.assertRaises(dataclasses.FrozenInstanceError):
            text.text = "mutated"  # type: ignore[misc]

        self.assertEqual(thinking.signature, "sig-abc")
        self.assertEqual(media_bytes.data, b"\x89PNG")
        self.assertEqual(media_url.data, "https://example.com/a.jpg")
        self.assertTrue(result.is_error)

    def test_message_helpers_and_text_concatenation(self) -> None:
        user_msg = Message.user("hi")
        self.assertEqual(user_msg.role, "user")
        self.assertEqual(user_msg.text, "hi")

        assistant_msg = Message.assistant("done")
        self.assertEqual(assistant_msg.role, "assistant")
        self.assertEqual(assistant_msg.text, "done")

        mixed = Message(
            role="assistant",
            parts=[
                Thinking("internal"),
                Text("hello "),
                ToolCall("1", "t", {}),
                Text("world"),
            ],
        )
        self.assertEqual(mixed.text, "hello world")
        mixed.meta["turn"] = 1
        self.assertEqual(mixed.meta["turn"], 1)

    def test_run_context_emit_and_records(self) -> None:
        noop_ctx = RunContext(session_id="s1")
        noop_ctx.emit(Event("custom", {"k": 1}))

        captured: list[Event] = []
        ctx = RunContext(session_id="s2", _emit=captured.append)
        ev = Event("custom", {"k": 2})
        ctx.emit(ev)
        self.assertEqual(captured, [ev])

        result = RunResult(text="ok", messages=[], usage=Usage(1, 2), session_id="s2")
        self.assertEqual(result.stop_reason, "completed")
        self.assertEqual(Deny("blocked").reason, "blocked")

    def test_session_info_reexported_consistently(self) -> None:
        self.assertIs(SessionInfo, TypesSessionInfo)
        self.assertIs(SessionInfo, ProtocolSessionInfo)
        self.assertIs(harness.SessionInfo, TypesSessionInfo)

    def test_runtime_checkable_protocols(self) -> None:
        self.assertIsInstance(_DummyProvider(), Provider)
        self.assertIsInstance(_DummyTool(), Tool)
        self.assertIsInstance(_DummyHook(), Hook)
        self.assertIsInstance(_MemoryStore(), Store)
        self.assertIsInstance(_DummyExtension(), Extension)


if __name__ == "__main__":
    unittest.main()
