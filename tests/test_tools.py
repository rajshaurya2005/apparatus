from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from harness import (
    Event,
    Harness,
    Message,
    Response,
    RunContext,
    Tool,
    ToolCall,
    ToolResult,
    Usage,
    load_config,
    resolve_plugin,
)
from harness.loop import _MemoryStore

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from harness.protocols import ToolSchema

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGINS_DIR = _REPO_ROOT / "plugins"


class _EchoProvider:
    def __init__(self, reply: str = "done", model: str = "echo-1") -> None:
        self.reply = reply
        self.model = model

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        yield Event("text_delta", {"text": self.reply})
        yield Response(
            message=Message.assistant(f"{self.reply}:{messages[-1].text}"),
            usage=Usage(4, 2),
            stop_reason="end_turn",
        )


class _ScriptedProvider:
    def __init__(self, turns: list[list[Event | Response]]) -> None:
        self.model = "scripted-1"
        self._turns = list(turns)

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        for item in self._turns.pop(0):
            yield item


class TestFileAndShellTools(unittest.IsolatedAsyncioTestCase):
    def test_all_five_tools_resolve_and_conform(self) -> None:
        names = (
            "tools.read",
            "tools.write",
            "tools.edit",
            "tools.shell",
            "tools.subagent",
        )
        for spec in names:
            plugin = resolve_plugin(spec, _REPO_ROOT, _PLUGINS_DIR)
            self.assertIsInstance(plugin, Tool)

    async def test_read_write_edit_in_workspace(self) -> None:
        read_tool = resolve_plugin("tools.read", _REPO_ROOT, _PLUGINS_DIR)
        write_tool = resolve_plugin("tools.write", _REPO_ROOT, _PLUGINS_DIR)
        edit_tool = resolve_plugin("tools.edit", _REPO_ROOT, _PLUGINS_DIR)

        with tempfile.TemporaryDirectory() as tmp:
            ctx = RunContext(session_id="s1", workspace=Path(tmp))
            msg = await write_tool.run(
                path="sub/file.txt",
                content="line1\nfoo\nfoo\nline4\n",
                ctx=ctx,
            )
            self.assertIn("sub/file.txt", msg)

            full = await read_tool.run(path="sub/file.txt", ctx=ctx)
            self.assertEqual(full, "line1\nfoo\nfoo\nline4\n")

            sliced = await read_tool.run(
                path="sub/file.txt", start_line=2, end_line=3, ctx=ctx
            )
            self.assertEqual(sliced, "foo\nfoo\n")

            await edit_tool.run(path="sub/file.txt", old="foo", new="bar", ctx=ctx)
            updated = await read_tool.run(path="sub/file.txt", ctx=ctx)
            self.assertEqual(updated, "line1\nbar\nfoo\nline4\n")

            with self.assertRaises(ValueError):
                await edit_tool.run(
                    path="sub/file.txt", old="missing", new="x", ctx=ctx
                )
            with self.assertRaises(ValueError):
                await edit_tool.run(path="sub/file.txt", old="", new="x", ctx=ctx)

    async def test_read_rejects_invalid_line_bounds(self) -> None:
        read_tool = resolve_plugin("tools.read", _REPO_ROOT, _PLUGINS_DIR)
        with tempfile.TemporaryDirectory() as tmp:
            ctx = RunContext(session_id="s1", workspace=Path(tmp))
            (Path(tmp) / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                await read_tool.run(path="a.txt", start_line=0, ctx=ctx)
            with self.assertRaises(ValueError):
                await read_tool.run(path="a.txt", start_line=3, end_line=2, ctx=ctx)

    async def test_shell_cwd_stderr_merge_and_timeout(self) -> None:
        shell_tool = resolve_plugin(
            {"use": "tools.shell", "timeout": 5}, _REPO_ROOT, _PLUGINS_DIR
        )
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            ctx = RunContext(session_id="s1", workspace=ws)

            pwd_out = await shell_tool.run(command="pwd", ctx=ctx)
            self.assertEqual(Path(pwd_out.strip()).resolve(), ws)

            merged = await shell_tool.run(
                command="printf 'out\\n'; printf 'err\\n' >&2", ctx=ctx
            )
            self.assertIn("out", merged)
            self.assertIn("err", merged)
            self.assertNotIn("exit code", merged)

            fail_with_out = await shell_tool.run(
                command="printf 'boom\\n' >&2; exit 7", ctx=ctx
            )
            self.assertEqual(fail_with_out, "boom\n[exit code: 7]")

            fail_silent = await shell_tool.run(command="exit 3", ctx=ctx)
            self.assertEqual(fail_silent, "[exit code: 3]")

        fast_timeout = resolve_plugin(
            {"use": "tools.shell", "timeout": 0.1}, _REPO_ROOT, _PLUGINS_DIR
        )
        with tempfile.TemporaryDirectory() as tmp:
            ctx = RunContext(session_id="s1", workspace=Path(tmp))
            with self.assertRaises(TimeoutError):
                await fast_timeout.run(
                    command=f"{sys.executable} -c 'import time; time.sleep(5)'",
                    ctx=ctx,
                )

    async def test_shell_cancellation_kills_and_reaps_subprocess(self) -> None:
        shell_tool = resolve_plugin(
            {"use": "tools.shell", "timeout": 30}, _REPO_ROOT, _PLUGINS_DIR
        )
        spawned: list[asyncio.subprocess.Process] = []
        real_create = asyncio.create_subprocess_shell

        async def _capture_proc(*args: Any, **kwargs: Any) -> Any:
            proc = await real_create(*args, **kwargs)
            spawned.append(proc)
            return proc

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("asyncio.create_subprocess_shell", side_effect=_capture_proc),
        ):
            ctx = RunContext(session_id="s-cancel", workspace=Path(tmp))
            task = asyncio.create_task(
                shell_tool.run(
                    command=f"{sys.executable} -c 'import time; time.sleep(30)'",
                    ctx=ctx,
                )
            )
            while not spawned:
                await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].returncode)

    async def _wait_pid_dead(self, pid: int) -> bool:
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            await asyncio.sleep(0.02)
        return False

    async def test_shell_ctx_cancel_terminates_process_group(self) -> None:
        shell_tool = resolve_plugin(
            {"use": "tools.shell", "timeout": 30}, _REPO_ROOT, _PLUGINS_DIR
        )
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            pid_file = ws / "grandchild.pid"
            script = ws / "spawn_child.py"
            script.write_text(
                "import pathlib, subprocess, sys, time\n"
                'p = subprocess.Popen([sys.executable, "-c", '
                '"import time; time.sleep(30)"])\n'
                f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            ctx = RunContext(session_id="s-ctx-cancel", workspace=ws)
            task = asyncio.create_task(
                shell_tool.run(command=f"{sys.executable} {script}", ctx=ctx)
            )
            for _ in range(200):
                if pid_file.is_file() and pid_file.read_text().strip():
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(pid_file.is_file())
            grandchild_pid = int(pid_file.read_text().strip())

            ctx.cancel.set()
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                await task

            if os.name == "posix":
                self.assertTrue(
                    await self._wait_pid_dead(grandchild_pid),
                    "Grandchild process was leaked",
                )


class TestSubagentTool(unittest.IsolatedAsyncioTestCase):
    def _base_config(self, base_dir: Path, store_path: Path) -> dict[str, Any]:
        return {
            "_base_dir": base_dir,
            "_plugins_dir": _PLUGINS_DIR,
            "provider": {
                "use": f"{__name__}:_EchoProvider",
                "reply": "child",
            },
            "store": {"use": "stores.jsonl", "path": str(store_path)},
            "max_turns": 5,
        }

    async def test_depth_guard_and_unknown_profile(self) -> None:
        sub = resolve_plugin(
            {"use": "tools.subagent", "max_depth": 1}, _REPO_ROOT, _PLUGINS_DIR
        )
        ctx = RunContext(session_id="p1", depth=1, config={})
        err = await sub.run(task="work", ctx=ctx)
        self.assertIn("depth", err.lower())

        ctx_ok = RunContext(session_id="p1", depth=0, config={})
        with self.assertRaises(ValueError):
            await sub.run(task="work", profile="nonexistent", ctx=ctx_ok)

    async def test_profiles_shared_store_and_silent_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent_toml = root / "base.toml"
            parent_toml.write_text(
                f'[provider]\nuse = "{__name__}:_EchoProvider"\nreply = "base"\n',
                encoding="utf-8",
            )
            profile_toml = root / "agents" / "child.toml"
            profile_toml.parent.mkdir()
            profile_toml.write_text(
                'extends = "../base.toml"\n'
                f'[provider]\nuse = "{__name__}:_EchoProvider"\nreply = "toml"\n',
                encoding="utf-8",
            )

            store = resolve_plugin(
                {"use": "stores.jsonl", "path": str(root / "sessions")},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            sub = resolve_plugin(
                {
                    "use": "tools.subagent",
                    "max_depth": 2,
                    "profiles": {
                        "researcher": "./agents/child.toml",
                        "inline": {
                            "provider": {
                                "use": f"{__name__}:_EchoProvider",
                                "reply": "dict",
                            }
                        },
                    },
                },
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            cfg = self._base_config(root, root / "sessions")
            ctx = RunContext(
                session_id="parent-1",
                depth=0,
                workspace=root,
                config=cfg,
                _store=store,
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                r_none = await sub.run(task="t0", ctx=ctx)
                r_path = await sub.run(task="t1", profile="researcher", ctx=ctx)
                r_dict = await sub.run(task="t2", profile="inline", ctx=ctx)

            self.assertEqual(buf.getvalue(), "")
            self.assertEqual(r_none, "child:t0")
            self.assertEqual(r_path, "toml:t1")
            self.assertEqual(r_dict, "dict:t2")

            sessions = await store.list_sessions()
            self.assertEqual(len(sessions), 3)
            for info in sessions:
                self.assertTrue(info.session_id.startswith("parent-1__sub_"))
                self.assertEqual(info.parent_session_id, "parent-1")

    async def test_ephemeral_mode_isolates_store_in_harness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent_store = _MemoryStore()
            sub = resolve_plugin(
                {"use": "tools.subagent", "ephemeral": True},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            provider = _ScriptedProvider(
                [
                    [
                        Response(
                            Message(
                                role="assistant",
                                parts=[ToolCall("c1", "subagent", {"task": "ping"})],
                            )
                        )
                    ],
                    [Response(Message.assistant("all done"))],
                ]
            )
            cfg = self._base_config(root, root / "unused_sessions")
            harness = Harness(
                provider,
                tools=[sub],
                store=parent_store,
                workspace=root,
                config=cfg,
            )
            result = await harness.run("start", session_id="main-1")
            self.assertEqual(result.text, "all done")

            tool_msgs = [m for m in result.messages if m.role == "tool"]
            self.assertEqual(len(tool_msgs), 1)
            part = tool_msgs[0].parts[0]
            self.assertIsInstance(part, ToolResult)
            assert isinstance(part, ToolResult)
            self.assertFalse(part.is_error)
            self.assertEqual(part.content[0].text, "child:ping")  # type: ignore[union-attr]

            sessions = await parent_store.list_sessions()
            self.assertEqual([s.session_id for s in sessions], ["main-1"])

    async def test_subagent_workspace_fallback_plugins_dir_and_child_store(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            child_store_dir = root / "child_sessions"
            profile_toml = root / "profile.toml"
            profile_toml.write_text(
                'tools = ["tools.read"]\n'
                f'[provider]\nuse = "{__name__}:_EchoProvider"\nreply = "prof"\n'
                f'[store]\nuse = "stores.jsonl"\npath = "{child_store_dir}"\n',
                encoding="utf-8",
            )
            sub = resolve_plugin(
                {"use": "tools.subagent", "profiles": {"p": "./profile.toml"}},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            ctx = RunContext(
                session_id="parent-fallback",
                workspace=root,
                config={"_base_dir": None, "_plugins_dir": _PLUGINS_DIR},
                _store=None,
            )

            reply = await sub.run(task="hello", profile="p", ctx=ctx)
            self.assertEqual(reply, "prof:hello")

            child_store = resolve_plugin(
                {"use": "stores.jsonl", "path": str(child_store_dir)},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            sessions = await child_store.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0].parent_session_id, "parent-fallback")


class TestWorkspaceSampleConfigs(unittest.TestCase):
    def test_sample_configs_load_cleanly(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            root_cfg = load_config(_REPO_ROOT / "agent.toml")
            researcher_cfg = load_config(_REPO_ROOT / "agents" / "researcher.toml")

        self.assertIn("concise, capable autonomous agent", root_cfg["system_prompt"])
        self.assertEqual(root_cfg["max_turns"], 25)
        self.assertEqual(root_cfg["_plugins_dir"], _PLUGINS_DIR)

        self.assertEqual(researcher_cfg["max_turns"], 10)
        self.assertEqual(researcher_cfg["tools"], ["tools.read"])
        self.assertEqual(researcher_cfg["_plugins_dir"], _PLUGINS_DIR)
        self.assertEqual(researcher_cfg["provider"]["api_key"], "sk-test")


if __name__ == "__main__":
    unittest.main()
