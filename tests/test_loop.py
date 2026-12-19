from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness import (
    Deny,
    Event,
    Harness,
    Media,
    Message,
    Response,
    RunContext,
    SessionInfo,
    Text,
    ToolCall,
    ToolResult,
    ToolSchema,
    Usage,
    build_tool_schema,
    tool,
)
from harness.loop import _MemoryStore

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


class _ScriptedProvider:
    def __init__(
        self,
        turns: list[list[Event | Response] | Callable[[list[Message]], Any]],
        *,
        model: str = "mock-1",
    ) -> None:
        self.model = model
        self._turns = list(turns)
        self.seen_messages: list[list[Message]] = []

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        self.seen_messages.append(list(messages))
        step = self._turns.pop(0)
        items = step(messages) if callable(step) else step
        for item in items:
            yield item


class _SpyStore(_MemoryStore):
    def __init__(self) -> None:
        super().__init__()
        self.save_counts: list[int] = []
        self.recorded_types: list[str] = []

    async def save(self, session_id: str, history: list[Message]) -> None:
        self.save_counts.append(len(history))
        await super().save(session_id, history)

    async def record(self, session_id: str, event: Event) -> None:
        self.recorded_types.append(event.type)
        await super().record(session_id, event)


class _RecordingExtension:
    def __init__(self, name: str, log: list[str]) -> None:
        self.name = name
        self.log = log

    async def setup(self, harness: Harness) -> None:
        self.log.append(f"setup:{self.name}")

    async def teardown(self) -> None:
        self.log.append(f"teardown:{self.name}")


class _DynamicExt:
    def __init__(self, log: list[str], *, fail_teardown: bool = False) -> None:
        self.log = log
        self.fail_teardown = fail_teardown

    async def setup(self, harness: Harness) -> None:
        @tool
        def dyn_tool() -> str:
            return "dyn"

        class _DynHook:
            async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
                return None

        self.log.append("setup:dyn")
        harness.add_tool(dyn_tool)
        harness.add_hook(_DynHook())

    async def teardown(self) -> None:
        self.log.append("teardown:dyn")
        if self.fail_teardown:
            raise RuntimeError("teardown failed")


class _FailingExt:
    async def setup(self, harness: Harness) -> None:
        raise RuntimeError("setup failed")

    async def teardown(self) -> None:
        return None


class TestHarnessLoop(unittest.IsolatedAsyncioTestCase):
    async def test_single_turn_streaming_usage_and_checkpoints(self) -> None:
        provider = _ScriptedProvider(
            [
                [
                    Event("text_delta", {"text": "hel"}),
                    Event("thinking_delta", {"text": "hmm"}),
                    Event("text_delta", {"text": "lo"}),
                    Response(
                        message=Message.assistant("hello"),
                        usage=Usage(10, 5),
                        stop_reason="end_turn",
                    ),
                ]
            ]
        )
        store = _SpyStore()
        h = Harness(provider, store=store, system_prompt="sys")

        events = [ev async for ev in h.stream("hi")]
        types = [ev.type for ev in events]
        self.assertEqual(
            types,
            [
                "run_start",
                "before_model",
                "text_delta",
                "thinking_delta",
                "text_delta",
                "after_model",
                "run_end",
            ],
        )
        self.assertNotIn("text_delta", store.recorded_types)
        self.assertNotIn("thinking_delta", store.recorded_types)
        self.assertEqual(store.save_counts, [2, 3, 3])

        run_end = events[-1]
        self.assertEqual(run_end.data["stop_reason"], "completed")
        self.assertEqual(run_end.data["usage"], Usage(10, 5))
        assistant_msg = run_end.data["history"][-1]
        self.assertEqual(assistant_msg.meta["turn"], 1)
        self.assertEqual(assistant_msg.meta["stop_reason"], "end_turn")
        self.assertEqual(
            assistant_msg.meta["usage"], {"input_tokens": 10, "output_tokens": 5}
        )

    async def test_concurrent_tools_ctx_injection_and_self_healing(self) -> None:
        barrier = asyncio.Event()
        arrived = 0

        @tool
        async def wait_pair(label: str, ctx: RunContext) -> str:
            nonlocal arrived
            arrived += 1
            if arrived == 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), timeout=1.0)
            return f"{label}:{ctx.session_id}"

        class ClassTool:
            def __init__(self) -> None:
                self.schema = build_tool_schema(self.run, name="explode")

            async def run(self, value: int, ctx: RunContext) -> str:
                if value < 0:
                    raise RuntimeError("negative")
                return f"ok:{value}:{ctx.turn}"

        provider = _ScriptedProvider(
            [
                [
                    Response(
                        message=Message(
                            role="assistant",
                            parts=[
                                ToolCall("c1", "wait_pair", {"label": "a"}),
                                ToolCall("c2", "wait_pair", {"label": "b"}),
                                ToolCall("c3", "missing", {}),
                                ToolCall("c4", "explode", {"value": -1}),
                            ],
                        ),
                        usage=Usage(4, 2),
                    )
                ],
                [
                    Response(
                        message=Message.assistant("recovered"),
                        usage=Usage(6, 3),
                    )
                ],
            ]
        )
        store = _SpyStore()
        h = Harness(provider, tools=[wait_pair, ClassTool()], store=store)
        result = await h.run("go", session_id="s-conc")

        self.assertEqual(result.text, "recovered")
        self.assertEqual(result.usage, Usage(10, 5))
        self.assertEqual(store.save_counts, [1, 2, 3, 4, 4])

        tool_msg = result.messages[2]
        self.assertEqual(tool_msg.role, "tool")
        parts = [p for p in tool_msg.parts if isinstance(p, ToolResult)]
        self.assertEqual([p.is_error for p in parts], [False, False, True, True])
        self.assertEqual(parts[0].content[0], Text("a:s-conc"))
        self.assertEqual(parts[1].content[0], Text("b:s-conc"))
        self.assertIn("Unknown tool", str(parts[2].content[0]))
        self.assertIn("negative", str(parts[3].content[0]))

    async def test_duplicate_tool_and_extension_lifecycle(self) -> None:
        @tool
        def dup() -> str:
            return "1"

        log: list[str] = []
        ext1 = _RecordingExtension("e1", log)
        ext2 = _RecordingExtension("e2", log)
        provider = _ScriptedProvider(
            [
                [Response(Message.assistant("r1"))],
                [Response(Message.assistant("r2"))],
                [Response(Message.assistant("r3"))],
            ]
        )
        h = Harness(provider, tools=[dup], extensions=[ext1, ext2])
        with self.assertRaises(ValueError):
            h.add_tool(dup)

        await h.run("single")
        self.assertEqual(log, ["setup:e1", "setup:e2", "teardown:e2", "teardown:e1"])

        log.clear()
        async with h:
            await h.start()
            await h.run("m1")
            await h.run("m2")
            self.assertEqual(log, ["setup:e1", "setup:e2"])
        self.assertEqual(log, ["setup:e1", "setup:e2", "teardown:e2", "teardown:e1"])

    async def test_resume_avoids_duplicate_system_prompt_and_tracks_sessions(
        self,
    ) -> None:
        provider = _ScriptedProvider(
            [
                [Response(Message.assistant("first"), usage=Usage(3, 1))],
                [Response(Message.assistant("second"), usage=Usage(5, 2))],
            ]
        )
        h = Harness(provider, system_prompt="be brief")
        r1 = await h.run("hello")
        r2 = await h.run("follow up", session_id=r1.session_id)

        self.assertEqual(r2.text, "second")
        sys_msgs = [m for m in r2.messages if m.role == "system"]
        self.assertEqual(len(sys_msgs), 1)

        sessions = await h.store.list_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertIsInstance(sessions[0], SessionInfo)
        self.assertEqual(sessions[0].usage, Usage(8, 3))

    async def test_hooks_modify_deny_and_custom_emit(self) -> None:
        @tool
        def echo(text: str) -> str:
            return text

        class RewriteHook:
            async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
                if event.type == "before_model":
                    ctx.emit(Event("custom_ping", {"turn": event.data["turn"]}))
                    injected = [Message.user("ephemeral"), *event.data["messages"]]
                    return Event("before_model", {**event.data, "messages": injected})
                if event.type == "before_tool":
                    call: ToolCall = event.data["call"]
                    if call.args.get("text") == "block":
                        return Deny("forbidden")
                    rewritten = ToolCall(call.id, call.name, {"text": "rewritten"})
                    return Event("before_tool", {"call": rewritten})
                if event.type == "after_tool":
                    res: ToolResult = event.data["result"]
                    patched = ToolResult(
                        res.tool_call_id, [Text("patched")], is_error=res.is_error
                    )
                    return Event("after_tool", {**event.data, "result": patched})
                return None

        provider = _ScriptedProvider(
            [
                [
                    Response(
                        Message(
                            role="assistant",
                            parts=[
                                ToolCall("t1", "echo", {"text": "orig"}),
                                ToolCall("t2", "echo", {"text": "block"}),
                            ],
                        )
                    )
                ],
                [Response(Message.assistant("final"))],
            ]
        )
        store = _SpyStore()
        h = Harness(provider, tools=[echo], hooks=[RewriteHook()], store=store)
        events = [ev async for ev in h.stream("hi")]

        self.assertIn("custom_ping", [e.type for e in events])
        self.assertEqual(provider.seen_messages[0][0].text, "ephemeral")
        self.assertNotIn("ephemeral", [m.text for m in events[-1].data["history"]])
        self.assertIn("before_tool", store.recorded_types)

        tool_msg = events[-1].data["history"][2]
        tool_parts = [p for p in tool_msg.parts if isinstance(p, ToolResult)]
        self.assertEqual(tool_parts[0].content, [Text("patched")])
        self.assertEqual(tool_parts[1].content, [Text("Denied: forbidden")])
        self.assertTrue(tool_parts[1].is_error)

    async def test_before_model_deny_and_resumed_empty_text(self) -> None:
        class DenySecondRun:
            def __init__(self) -> None:
                self.block = False

            async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
                if event.type == "before_model" and self.block:
                    return Deny("stop now")
                return None

        hook = DenySecondRun()
        provider = _ScriptedProvider([[Response(Message.assistant("turn 1"))]])
        h = Harness(provider, hooks=[hook])
        first = await h.run("one")
        self.assertEqual(first.text, "turn 1")

        hook.block = True
        second = await h.run("two", session_id=first.session_id)
        self.assertEqual(second.stop_reason, "denied")
        self.assertEqual(second.text, "")

    async def test_max_turns_cancel_and_provider_error(self) -> None:
        @tool
        def noop() -> str:
            return "ok"

        loop_provider = _ScriptedProvider(
            [
                [Response(Message("assistant", [ToolCall("1", "noop", {})]))],
                [Response(Message("assistant", [ToolCall("2", "noop", {})]))],
            ]
        )
        res_max = await Harness(loop_provider, tools=[noop], max_turns=2).run("loop")
        self.assertEqual(res_max.stop_reason, "max_turns")

        cancel_ev = asyncio.Event()

        class MidStreamCancelProvider:
            async def stream(
                self,
                messages: list[Message],
                tools: list[ToolSchema],
            ) -> AsyncIterator[Event | Response]:
                yield Event("text_delta", {"text": "part"})
                cancel_ev.set()
                yield Event("text_delta", {"text": "ignored"})

        res_cancel = await Harness(MidStreamCancelProvider()).run(
            "stop", cancel=cancel_ev
        )
        self.assertEqual(res_cancel.stop_reason, "cancelled")

        class FailingProvider:
            async def stream(
                self,
                messages: list[Message],
                tools: list[ToolSchema],
            ) -> AsyncIterator[Event | Response]:
                if False:
                    yield Event("text_delta", {"text": ""})
                raise RuntimeError("boom")

        store = _SpyStore()
        ext_log: list[str] = []
        failing = Harness(
            FailingProvider(),
            store=store,
            extensions=[_RecordingExtension("f", ext_log)],
        )
        with self.assertRaisesRegex(RuntimeError, "boom"):
            await failing.run("fail", session_id="s-fail")
        self.assertIn("error", store.recorded_types)
        self.assertIn("run_end", store.recorded_types)
        self.assertEqual(ext_log, ["setup:f", "teardown:f"])
        sessions = await store.list_sessions()
        self.assertIsNone(sessions[0].stop_reason)

    async def test_media_tool_result_and_non_iterable_self_healing(self) -> None:
        @tool
        def media_tool() -> list[Text | Media]:
            return [Text("caption"), Media("image/png", b"png")]

        @tool
        def broken_return() -> Any:
            return None

        provider = _ScriptedProvider(
            [
                [
                    Response(
                        Message(
                            "assistant",
                            [
                                ToolCall("c1", "media_tool", {}),
                                ToolCall("c2", "broken_return", {}),
                            ],
                        )
                    )
                ],
                [Response(Message.assistant("done"))],
            ]
        )
        result = await Harness(provider, tools=[media_tool, broken_return]).run("go")
        self.assertEqual(result.text, "done")
        parts = [p for p in result.messages[2].parts if isinstance(p, ToolResult)]
        self.assertFalse(parts[0].is_error)
        self.assertEqual(
            parts[0].content, [Text("caption"), Media("image/png", b"png")]
        )
        self.assertTrue(parts[1].is_error)
        self.assertIn("Error:", str(parts[1].content[0]))

    async def test_extension_rerun_cleans_dynamic_tools_and_hooks(self) -> None:
        log: list[str] = []
        provider = _ScriptedProvider(
            [
                [Response(Message.assistant("r1"))],
                [Response(Message.assistant("r2"))],
            ]
        )
        h = Harness(provider, extensions=[_DynamicExt(log)])
        self.assertEqual((await h.run("first")).text, "r1")
        self.assertEqual((await h.run("second")).text, "r2")
        self.assertEqual(
            log, ["setup:dyn", "teardown:dyn", "setup:dyn", "teardown:dyn"]
        )

    async def test_extension_setup_failure_rolls_back(self) -> None:
        rollback_log: list[str] = []
        h_fail = Harness(
            _ScriptedProvider([]),
            extensions=[_DynamicExt(rollback_log), _FailingExt()],
        )
        with self.assertRaisesRegex(RuntimeError, "setup failed"):
            await h_fail.start()
        self.assertEqual(rollback_log, ["setup:dyn", "teardown:dyn"])
        self.assertEqual(h_fail._tools, {})
        self.assertEqual(h_fail._hooks, [])

    async def test_extension_close_tears_down_all_on_error(self) -> None:
        close_log: list[str] = []
        h_close = Harness(
            _ScriptedProvider([]),
            extensions=[
                _RecordingExtension("first", close_log),
                _DynamicExt(close_log, fail_teardown=True),
            ],
        )
        await h_close.start()
        with self.assertRaisesRegex(RuntimeError, "teardown failed"):
            await h_close.close()
        self.assertEqual(
            close_log,
            ["setup:first", "setup:dyn", "teardown:dyn", "teardown:first"],
        )
        self.assertEqual(h_close._tools, {})
        self.assertEqual(h_close._hooks, [])

    async def test_provider_stream_aclose_runs_on_mid_stream_cancel(self) -> None:
        cancel_ev = asyncio.Event()
        closed = False

        class _ClosingProvider:
            async def stream(
                self,
                messages: list[Message],
                tools: list[ToolSchema],
            ) -> AsyncIterator[Event | Response]:
                nonlocal closed
                try:
                    yield Event("text_delta", {"text": "part"})
                    cancel_ev.set()
                    yield Event("text_delta", {"text": "never"})
                finally:
                    closed = True

        res = await Harness(_ClosingProvider()).run("stop", cancel=cancel_ev)
        self.assertEqual(res.stop_reason, "cancelled")
        self.assertTrue(closed)

    async def test_plain_async_iterator_provider_without_aclose_succeeds(self) -> None:
        class _PlainIter:
            def __init__(self, items: list[Event | Response]) -> None:
                self._items = iter(items)

            def __aiter__(self) -> _PlainIter:
                return self

            async def __anext__(self) -> Event | Response:
                try:
                    return next(self._items)
                except StopIteration:
                    raise StopAsyncIteration from None

        class _PlainProvider:
            def stream(
                self,
                messages: list[Message],
                tools: list[ToolSchema],
            ) -> AsyncIterator[Event | Response]:
                return _PlainIter(
                    [
                        Event("text_delta", {"text": "ok"}),
                        Response(Message.assistant("ok")),
                    ]
                )

        res = await Harness(_PlainProvider()).run("hi")
        self.assertEqual(res.text, "ok")
        self.assertEqual(res.stop_reason, "completed")

    async def test_finalize_run_closes_extensions_when_store_save_fails(self) -> None:
        class _FailLastSaveStore(_MemoryStore):
            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            async def save(self, session_id: str, history: list[Message]) -> None:
                self.calls += 1
                if self.calls == 3:
                    raise RuntimeError("disk full")
                await super().save(session_id, history)

        log: list[str] = []
        h = Harness(
            _ScriptedProvider([[Response(Message.assistant("ok"))]]),
            store=_FailLastSaveStore(),
            extensions=[_RecordingExtension("ext", log)],
        )
        with self.assertRaisesRegex(RuntimeError, "disk full"):
            await h.run("hi")
        self.assertEqual(log, ["setup:ext", "teardown:ext"])

    async def test_invalid_tool_return_types_self_heal(self) -> None:
        @tool
        def bad_bytes() -> Any:
            return b"raw-bytes"

        @tool
        def bad_list() -> Any:
            return ["not-a-text-part"]

        provider = _ScriptedProvider(
            [
                [
                    Response(
                        Message(
                            "assistant",
                            [
                                ToolCall("c1", "bad_bytes", {}),
                                ToolCall("c2", "bad_list", {}),
                            ],
                        )
                    )
                ],
                [Response(Message.assistant("recovered"))],
            ]
        )
        result = await Harness(provider, tools=[bad_bytes, bad_list]).run("go")
        self.assertEqual(result.text, "recovered")
        parts = [p for p in result.messages[2].parts if isinstance(p, ToolResult)]
        self.assertEqual([p.is_error for p in parts], [True, True])
        self.assertIn("Sequence[Text | Media]", str(parts[0].content[0]))
        self.assertIn("Sequence[Text | Media]", str(parts[1].content[0]))

    async def test_from_config_resolves_relative_store_path_from_other_cwd(
        self,
    ) -> None:
        repo_plugins = Path(__file__).resolve().parent.parent / "plugins"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "project"
            other_dir = root / "other"
            cfg_dir.mkdir()
            other_dir.mkdir()
            cfg_file = cfg_dir / "agent.toml"
            cfg_file.write_text(
                f'plugins_dir = "{repo_plugins.as_posix()}"\n'
                "[provider]\n"
                f'use = "{__name__}:_ScriptedProvider"\n'
                "turns = []\n"
                "[store]\n"
                'use = "stores.jsonl"\n'
                'path = "./sessions"\n',
                encoding="utf-8",
            )
            prev_cwd = Path.cwd()
            try:
                os.chdir(other_dir)
                h = Harness.from_config(cfg_file)
                await h.store.save("rel-1", [Message.user("hi")])
            finally:
                os.chdir(prev_cwd)

            self.assertTrue((cfg_dir / "sessions" / "rel-1.jsonl").is_file())
            self.assertFalse((other_dir / "sessions").exists())

    async def test_early_stream_close_does_not_mark_max_turns(self) -> None:
        provider = _ScriptedProvider(
            [
                [
                    Event("text_delta", {"text": "a"}),
                    Response(Message.assistant("a")),
                ]
            ]
        )
        store = _SpyStore()
        h = Harness(provider, store=store)
        gen: Any = h.stream("hi", session_id="s-early")
        first = await anext(gen)
        self.assertEqual(first.type, "run_start")
        await gen.aclose()
        sessions = await store.list_sessions()
        self.assertIsNone(sessions[0].stop_reason)

    def test_from_config_and_run_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugins" / "providers").mkdir(parents=True)
            (root / "plugins" / "tools").mkdir(parents=True)
            (root / "plugins" / "providers" / "fake.py").write_text(
                "from harness import Message, Response\n"
                "class Plugin:\n"
                "    def __init__(self, model='fake') -> None:\n"
                "        self.model = model\n"
                "    async def stream(self, messages, tools):\n"
                "        names = ','.join(t.name for t in tools)\n"
                "        yield Response(Message.assistant(f'{self.model}:{names}'))\n",
                encoding="utf-8",
            )
            (root / "plugins" / "tools" / "pair.py").write_text(
                "from harness import tool\n"
                "@tool\n"
                "def t_one() -> str:\n"
                "    return '1'\n"
                "@tool\n"
                "def t_two() -> str:\n"
                "    return '2'\n",
                encoding="utf-8",
            )
            cfg_file = root / "agent.toml"
            cfg_file.write_text(
                'workspace = "."\n'
                'tools = ["tools.pair"]\n'
                "[provider]\n"
                'use = "providers.fake"\n'
                'model = "m-1"\n',
                encoding="utf-8",
            )

            custom_store = _SpyStore()
            h = Harness.from_config(cfg_file, store=custom_store)
            self.assertIs(h.store, custom_store)
            self.assertEqual(h.workspace, root.resolve())
            result = h.run_sync("hello")
            self.assertEqual(result.text, "m-1:t_one,t_two")


if __name__ == "__main__":
    unittest.main()
