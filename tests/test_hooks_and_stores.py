from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

from harness import (
    Event,
    Harness,
    Hook,
    Media,
    Message,
    Response,
    RunContext,
    Store,
    Text,
    Thinking,
    ToolCall,
    ToolResult,
    Usage,
    resolve_plugin,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from harness.protocols import ToolSchema

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGINS_DIR = _REPO_ROOT / "plugins"


class _StreamingProvider:
    def __init__(
        self,
        turns: list[list[Event | Response]],
        *,
        cancel_after_delta: asyncio.Event | None = None,
    ) -> None:
        self.model = "mock-jsonl-1"
        self._turns = list(turns)
        self._cancel_after_delta = cancel_after_delta

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        for item in self._turns.pop(0):
            yield item
            if self._cancel_after_delta is not None and isinstance(item, Event):
                self._cancel_after_delta.set()


class TestLoggerHook(unittest.IsolatedAsyncioTestCase):
    def test_resolves_and_rejects_invalid_level(self) -> None:
        hook = resolve_plugin(
            {"use": "hooks.logger", "level": "info"}, _REPO_ROOT, _PLUGINS_DIR
        )
        self.assertIsInstance(hook, Hook)
        with self.assertRaises(ValueError):
            resolve_plugin(
                {"use": "hooks.logger", "level": "invalid"}, _REPO_ROOT, _PLUGINS_DIR
            )

    async def test_info_logs_lifecycle_and_escalates_errors(self) -> None:
        hook = resolve_plugin(
            {"use": "hooks.logger", "level": "info"}, _REPO_ROOT, _PLUGINS_DIR
        )
        ctx = RunContext(session_id="log-1")

        with self.assertLogs("harness.hooks.logger", level="DEBUG") as cm:
            self.assertIsNone(
                await hook.on(Event("run_start", {"provider": "p", "model": "m"}), ctx)
            )
            self.assertIsNone(
                await hook.on(Event("error", {"turn": 1, "reason": "boom"}), ctx)
            )

        self.assertEqual(len(cm.output), 2)
        self.assertIn("INFO:", cm.output[0])
        self.assertIn("run_start", cm.output[0])
        self.assertIn("ERROR:", cm.output[1])
        self.assertIn("boom", cm.output[1])

    async def test_debug_level_logs_at_debug(self) -> None:
        hook = resolve_plugin(
            {"use": "hooks.logger", "level": "debug"}, _REPO_ROOT, _PLUGINS_DIR
        )
        ctx = RunContext(session_id="log-2")

        with self.assertLogs("harness.hooks.logger", level="DEBUG") as cm:
            self.assertIsNone(
                await hook.on(
                    Event("after_model", {"turn": 1, "duration_ms": 12.5}), ctx
                )
            )

        self.assertEqual(len(cm.output), 1)
        self.assertIn("DEBUG:", cm.output[0])
        self.assertIn("after_model", cm.output[0])


class TestJsonlStore(unittest.IsolatedAsyncioTestCase):
    def _make_store(self, path: Path) -> Store:
        store = resolve_plugin(
            {"use": "stores.jsonl", "path": str(path)}, _REPO_ROOT, _PLUGINS_DIR
        )
        self.assertIsInstance(store, Store)
        return store

    async def test_lossless_part_round_trip_and_incremental_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            store = self._make_store(store_dir)
            history = [
                Message(role="system", parts=[Text("sys")], meta={"ts": "t0"}),
                Message(
                    role="user",
                    parts=[
                        Text("look"),
                        Media(mime_type="image/png", data=b"\x89PNG\r\n"),
                        Media(mime_type="image/jpeg", data="https://example.com/a.jpg"),
                    ],
                ),
                Message(
                    role="assistant",
                    parts=[
                        Thinking(text="plan", signature="sig-123"),
                        Thinking(text="plain"),
                        ToolCall(id="tc-1", name="read", args={"path": "a.py"}),
                        Text("calling"),
                    ],
                    meta={"turn": 1, "usage": {"input_tokens": 10, "output_tokens": 5}},
                ),
                Message(
                    role="tool",
                    parts=[
                        ToolResult(
                            tool_call_id="tc-1",
                            content=[
                                Text("ok"),
                                Media(mime_type="audio/wav", data=b"RIFF"),
                            ],
                            is_error=True,
                        )
                    ],
                ),
            ]

            await store.save("s1", history)
            await store.save("s1", history)

            reloaded = self._make_store(store_dir)
            loaded = await reloaded.load("s1")
            self.assertEqual(loaded, history)

            loaded.append(Message.user("next"))
            await reloaded.save("s1", loaded)

            fresh = self._make_store(store_dir)
            loaded.append(Message.assistant("reply"))
            await fresh.save("s1", loaded)
            self.assertEqual(await fresh.load("s1"), loaded)

            lines = (store_dir / "s1.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 6)

    async def test_compaction_history_reset_and_delta_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            store = self._make_store(store_dir)

            await store.save(
                "compact-1",
                [Message.user("u1"), Message.assistant("a1"), Message.user("u2")],
            )
            await store.record("compact-1", Event("text_delta", {"text": "skip"}))
            await store.record("compact-1", Event("thinking_delta", {"text": "skip"}))
            await store.save("compact-1", [Message.user("summary")])

            loaded = await self._make_store(store_dir).load("compact-1")
            self.assertEqual(loaded, [Message.user("summary")])

            rows = [
                json.loads(line)
                for line in (store_dir / "compact-1.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            records = [row["record"] for row in rows]
            self.assertIn("history_reset", records)
            self.assertNotIn("event", records)

            sessions = await store.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0].message_count, 1)

    async def test_missing_session_and_missing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._make_store(Path(tmp) / "does_not_exist")
            self.assertEqual(await store.load("unknown"), [])
            self.assertEqual(await store.list_sessions(), [])

    async def test_harness_resume_usage_lineage_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            ws_dir = Path(tmp) / "ws"
            ws_dir.mkdir()
            store = self._make_store(store_dir)

            p1 = _StreamingProvider(
                [
                    [
                        Event("text_delta", {"text": "hi"}),
                        Response(Message.assistant("hi"), Usage(10, 4), "end_turn"),
                    ],
                    [
                        Response(Message.assistant("again"), Usage(15, 6), "end_turn"),
                    ],
                ]
            )
            h1 = Harness(
                p1,
                store=store,
                system_prompt="sys",
                workspace=ws_dir,
                config={"provider": {"use": "providers.mock", "model": "mock-jsonl-1"}},
            )
            r1 = await h1.run("first", session_id="parent-s")
            r2 = await h1.run("second", session_id="parent-s")
            self.assertEqual(r1.text, "hi")
            self.assertEqual(r2.text, "again")

            cancel = asyncio.Event()
            p_cancel = _StreamingProvider(
                [[Event("text_delta", {"text": "partial"})]],
                cancel_after_delta=cancel,
            )
            h_cancel = Harness(p_cancel, store=store, workspace=ws_dir)
            r_cancel = await h_cancel.run(
                "child task",
                session_id="parent-s__sub_abc123",
                parent_session_id="parent-s",
                cancel=cancel,
            )
            self.assertEqual(r_cancel.stop_reason, "cancelled")

            sessions = await self._make_store(store_dir).list_sessions()
            self.assertEqual(len(sessions), 2)
            self.assertEqual(sessions[0].session_id, "parent-s__sub_abc123")
            self.assertEqual(sessions[0].parent_session_id, "parent-s")
            self.assertEqual(sessions[0].stop_reason, "cancelled")

            parent_info = sessions[1]
            self.assertEqual(parent_info.session_id, "parent-s")
            self.assertEqual(parent_info.provider, "providers.mock")
            self.assertEqual(parent_info.model, "mock-jsonl-1")
            self.assertEqual(parent_info.workspace, str(ws_dir))
            self.assertEqual(parent_info.usage, Usage(25, 10))
            self.assertEqual(parent_info.message_count, 5)
            self.assertEqual(parent_info.stop_reason, "completed")

    async def test_record_compacts_model_and_tool_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            store = self._make_store(store_dir)
            big = Message.assistant("huge " * 200)
            usage = Usage(12, 8)
            await store.record(
                "s",
                Event(
                    "after_model",
                    {
                        "turn": 1,
                        "response": Response(big, usage, "tool_use"),
                        "duration_ms": 42.5,
                    },
                ),
            )
            await store.record(
                "s",
                Event(
                    "after_tool",
                    {
                        "turn": 1,
                        "call": ToolCall("c1", "read", {"path": "a"}),
                        "result": ToolResult("c1", [Text("big " * 200)], True),
                        "duration_ms": 3.2,
                    },
                ),
            )
            rows = [
                json.loads(ln)
                for ln in (store_dir / "s.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            by_type = {r["type"]: r["data"] for r in rows}
            self.assertEqual(
                by_type["after_model"],
                {
                    "turn": 1,
                    "usage": {"input_tokens": 12, "output_tokens": 8},
                    "stop_reason": "tool_use",
                    "duration_ms": 42.5,
                },
            )
            self.assertEqual(
                by_type["after_tool"],
                {
                    "turn": 1,
                    "call_id": "c1",
                    "tool": "read",
                    "is_error": True,
                    "duration_ms": 3.2,
                },
            )

    async def test_record_strips_history_from_run_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            store = self._make_store(store_dir)
            usage = Usage(12, 8)
            await store.record(
                "s",
                Event(
                    "run_end",
                    {
                        "session_id": "s",
                        "history": [Message.assistant("huge " * 200)],
                        "stop_reason": "completed",
                        "usage": usage,
                        "turns": 1,
                    },
                ),
            )
            row = json.loads(
                (store_dir / "s.jsonl").read_text(encoding="utf-8").strip()
            )
            self.assertEqual(
                row["data"],
                {
                    "session_id": "s",
                    "stop_reason": "completed",
                    "usage": {"input_tokens": 12, "output_tokens": 8},
                    "turns": 1,
                },
            )
            info = (await store.list_sessions())[0]
            self.assertEqual(info.stop_reason, "completed")

    async def test_truncated_jsonl_resilience_and_session_id_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "sessions"
            store = self._make_store(store_dir)
            await store.save("partial-1", [Message.user("good")])
            with (store_dir / "partial-1.jsonl").open("a", encoding="utf-8") as fh:
                fh.write('{"record": "message", "truncated\n')
                fh.write("[1, 2, 3]\n")

            loaded = await self._make_store(store_dir).load("partial-1")
            self.assertEqual(loaded, [Message.user("good")])
            sessions = await self._make_store(store_dir).list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0].message_count, 1)

            for bad_id in ("", "../escape", "a/b", "a\\b", "foo..bar"):
                with self.assertRaises(ValueError):
                    await store.load(bad_id)
                with self.assertRaises(ValueError):
                    await store.save(bad_id, [Message.user("x")])


if __name__ == "__main__":
    unittest.main()
