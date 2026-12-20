"""Tests for workspace initialization, plugin lifecycle, and CLI commands."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from harness.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent

_MOCK_PROVIDER_CODE = """\
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from harness.protocols import ToolSchema
from harness.types import Event, Message, Response, Usage


class Plugin:
    def __init__(self, model: str = "mock-model") -> None:
        self.model = model

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        users = [m.text for m in messages if m.role == "user"]
        reply = f"turns={len(users)} last={users[-1]}"
        yield Event("text_delta", {"text": reply})
        yield Response(
            message=Message.assistant(reply),
            usage=Usage(input_tokens=10, output_tokens=5),
            stop_reason="stop",
        )
"""

_SLOW_PROVIDER_CODE = """\
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from harness.protocols import ToolSchema
from harness.types import Event, Message, Response, Usage


class Plugin:
    def __init__(self, model: str = "slow-model") -> None:
        self.model = model

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        yield Event("text_delta", {"text": "READY\\n"})
        for _ in range(100):
            await asyncio.sleep(0.02)
            yield Event("text_delta", {"text": "."})
        yield Response(
            message=Message.assistant("DONE"),
            usage=Usage(input_tokens=1, output_tokens=1),
            stop_reason="stop",
        )
"""

_TRACKER_EXT_CODE = """\
from __future__ import annotations

from pathlib import Path
from typing import Any


class Plugin:
    def __init__(self, marker: str) -> None:
        self.marker = Path(marker)

    async def setup(self, harness: Any) -> None:
        with self.marker.open("a", encoding="utf-8") as fh:
            fh.write("setup\\n")

    async def teardown(self) -> None:
        with self.marker.open("a", encoding="utf-8") as fh:
            fh.write("teardown\\n")
"""


def _run_cli(
    argv: list[str],
    *,
    stdin_text: str = "",
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with (
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
        mock.patch.object(sys, "stdin", io.StringIO(stdin_text)),
    ):
        rc = main(argv)
    return rc, stdout.getvalue(), stderr.getvalue()


def _write_cli_workspace(root: Path, *, ext_marker: Path | None = None) -> Path:
    rc, _, err = _run_cli(["init", str(root)])
    if rc != 0:
        raise AssertionError(f"harness init failed: {err}")

    (root / "plugins" / "providers" / "mock_prov.py").write_text(
        _MOCK_PROVIDER_CODE, encoding="utf-8"
    )
    sessions_dir = (root / "sessions").as_posix()
    ext_line = ""
    if ext_marker is not None:
        (root / "plugins" / "extensions" / "tracker.py").write_text(
            _TRACKER_EXT_CODE, encoding="utf-8"
        )
        ext_line = (
            f'extensions = [{{ use = "extensions.tracker", '
            f'marker = "{ext_marker.as_posix()}" }}]\n'
        )
    cfg = root / "agent.toml"
    cfg.write_text(
        f'system_prompt = "@./prompts/default.md"\n'
        f"max_turns = 5\n"
        f"{ext_line}\n"
        f"[provider]\n"
        f'use = "providers.mock_prov"\n'
        f'model = "mock-1"\n\n'
        f"[store]\n"
        f'use = "stores.jsonl"\n'
        f'path = "{sessions_dir}"\n',
        encoding="utf-8",
    )
    return cfg


class TestInitAndTemplates(unittest.TestCase):
    def test_init_scaffolds_workspace_and_respects_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            rc, out, err = _run_cli(["init", str(ws)])
            self.assertEqual(rc, 0, err)
            self.assertIn("Initialized workspace", out)

            expected = [
                "agent.toml",
                "AGENTS.md",
                "prompts/default.md",
                "agents/researcher.toml",
                "skills/example-skill/SKILL.md",
                "plugins.lock.json",
                "plugins/providers/openai_compat.py",
                "plugins/providers/anthropic.py",
                "plugins/providers/google.py",
                "plugins/tools/read.py",
                "plugins/tools/write.py",
                "plugins/tools/edit.py",
                "plugins/tools/shell.py",
                "plugins/tools/subagent.py",
                "plugins/hooks/logger.py",
                "plugins/stores/jsonl.py",
                "plugins/extensions/skills.py",
                "plugins/extensions/mcp.py",
            ]
            for rel in expected:
                self.assertTrue((ws / rel).is_file(), f"Missing {rel}")

            ws_agents = (ws / "AGENTS.md").read_text(encoding="utf-8")
            repo_agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
            self.assertLess(len(ws_agents.splitlines()), 50)
            self.assertNotEqual(ws_agents, repo_agents)
            self.assertIn("agent.toml", ws_agents)

            lock = json.loads((ws / "plugins.lock.json").read_text(encoding="utf-8"))
            self.assertEqual(lock["version"], 1)
            self.assertEqual(len(lock["plugins"]), 12)
            self.assertEqual(lock["plugins"]["tools.read"]["origin"], "starter")

            custom_prompt = "Custom prompt\n"
            (ws / "prompts" / "default.md").write_text(custom_prompt, encoding="utf-8")
            rc2, _, _ = _run_cli(["init", str(ws)])
            self.assertEqual(rc2, 0)
            self.assertEqual(
                (ws / "prompts" / "default.md").read_text(encoding="utf-8"),
                custom_prompt,
            )

            rc3, _, _ = _run_cli(["init", "--force", str(ws)])
            self.assertEqual(rc3, 0)
            self.assertNotEqual(
                (ws / "prompts" / "default.md").read_text(encoding="utf-8"),
                custom_prompt,
            )

    def test_templates_match_repo_plugins_with_no_drift(self) -> None:
        tpl_root = REPO_ROOT / "harness" / "_templates"
        for item in tpl_root.rglob("*"):
            self.assertFalse(item.name.startswith("."), f"Dotfile in templates: {item}")
            self.assertNotEqual(item.name, "__init__.py")

        repo_plugins = sorted(
            p.relative_to(REPO_ROOT / "plugins").as_posix()
            for p in (REPO_ROOT / "plugins").rglob("*.py")
        )
        tpl_plugins = sorted(
            p.relative_to(tpl_root / "plugins").as_posix()
            for p in (tpl_root / "plugins").rglob("*.py")
        )
        self.assertEqual(repo_plugins, tpl_plugins)
        for rel in repo_plugins:
            self.assertEqual(
                (REPO_ROOT / "plugins" / rel).read_bytes(),
                (tpl_root / "plugins" / rel).read_bytes(),
                f"Template drift in plugins/{rel}",
            )

        for rel in (
            "agent.toml",
            "prompts/default.md",
            "agents/researcher.toml",
            "skills/example-skill/SKILL.md",
        ):
            self.assertEqual(
                (REPO_ROOT / rel).read_bytes(),
                (tpl_root / rel).read_bytes(),
                f"Template drift in {rel}",
            )

        repo_lock = json.loads(
            (REPO_ROOT / "plugins.lock.json").read_text(encoding="utf-8")
        )
        self.assertEqual(repo_lock["version"], 1)
        self.assertEqual(len(repo_lock["plugins"]), 12)


class TestRunChatSessionsAndSignals(unittest.TestCase):
    def test_single_shot_resume_session_and_sessions_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = _write_cli_workspace(ws)

            rc, out, err = _run_cli(["-c", str(cfg), "hello"])
            self.assertEqual(rc, 0, err)
            self.assertIn("turns=1 last=hello", out)
            self.assertIn("[session: ", out)
            sid = out.split("[session: ", 1)[1].split("]", 1)[0]
            self.assertTrue((ws / "sessions" / f"{sid}.jsonl").is_file())

            rc2, out2, err2 = _run_cli(["-c", str(cfg), "--resume", "follow up"])
            self.assertEqual(rc2, 0, err2)
            self.assertIn("turns=2 last=follow up", out2)
            self.assertNotIn("[session:", out2)

            rc3, out3, err3 = _run_cli(["-c", str(cfg), "-s", sid, "third"])
            self.assertEqual(rc3, 0, err3)
            self.assertIn("turns=3 last=third", out3)
            self.assertNotIn("[session:", out3)

            rc4, out4, err4 = _run_cli(["-c", str(cfg), "--resume", sid, "fourth"])
            self.assertEqual(rc4, 0, err4)
            self.assertIn("turns=4 last=fourth", out4)

            child_jsonl = ws / "sessions" / f"{sid}__sub_abc123.jsonl"
            child_jsonl.write_text(
                json.dumps(
                    {
                        "record": "session_meta",
                        "ts": "2026-12-19T10:00:00+00:00",
                        "session_id": f"{sid}__sub_abc123",
                        "provider": "providers.mock_prov",
                        "model": "mock-1",
                        "workspace": str(ws),
                        "parent_session_id": sid,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            for argv in (["-c", str(cfg), "sessions"], ["sessions", "-c", str(cfg)]):
                rc_s, out_s, err_s = _run_cli(argv)
                self.assertEqual(rc_s, 0, err_s)
                for col in (
                    "session_id",
                    "updated_at",
                    "model",
                    "messages",
                    "tokens",
                    "stop_reason",
                    "parent",
                ):
                    self.assertIn(col, out_s)
                self.assertIn(sid, out_s)
                self.assertIn(f"{sid}__sub_abc123", out_s)

    def test_chat_preserves_session_and_extension_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            marker = ws / "lifecycle.txt"
            cfg = _write_cli_workspace(ws, ext_marker=marker)

            rc, out, err = _run_cli(
                ["-c", str(cfg), "--chat"],
                stdin_text="first\nsecond\n/exit\n",
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("turns=1 last=first", out)
            self.assertIn("turns=2 last=second", out)
            self.assertEqual(
                marker.read_text(encoding="utf-8").splitlines(),
                ["setup", "teardown"],
            )

            sid = out.split("[session: ", 1)[1].split("]", 1)[0]
            rc2, out2, err2 = _run_cli(
                ["-c", str(cfg), "--resume", sid, "--chat"],
                stdin_text="third\n",
            )
            self.assertEqual(rc2, 0, err2)
            self.assertIn("turns=3 last=third", out2)

            rc3, out3, err3 = _run_cli(
                ["-c", str(cfg), "--resume", "--chat"],
                stdin_text="fourth\n/quit\n",
            )
            self.assertEqual(rc3, 0, err3)
            self.assertIn("turns=4 last=fourth", out3)

    def test_sigint_cancels_cleanly_persists_jsonl_and_tears_down_extensions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            rc_init, _, _ = _run_cli(["init", str(ws)])
            self.assertEqual(rc_init, 0)
            marker = ws / "ext_lifecycle.txt"
            (ws / "plugins" / "providers" / "slow_prov.py").write_text(
                _SLOW_PROVIDER_CODE, encoding="utf-8"
            )
            (ws / "plugins" / "extensions" / "tracker.py").write_text(
                _TRACKER_EXT_CODE, encoding="utf-8"
            )
            sessions_dir = (ws / "sessions").as_posix()
            cfg = ws / "agent.toml"
            cfg.write_text(
                f'extensions = [{{ use = "extensions.tracker", '
                f'marker = "{marker.as_posix()}" }}]\n\n'
                f"[provider]\n"
                f'use = "providers.slow_prov"\n'
                f'model = "slow-1"\n\n'
                f"[store]\n"
                f'use = "stores.jsonl"\n'
                f'path = "{sessions_dir}"\n',
                encoding="utf-8",
            )

            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT)
            proc = subprocess.Popen(
                [sys.executable, "-m", "harness", "-c", str(cfg), "-s", "sig-1", "go"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            assert proc.stdout is not None
            first_line = proc.stdout.readline()
            self.assertEqual(first_line.strip(), "READY")
            proc.send_signal(signal.SIGINT)
            _, stderr_out = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 0, stderr_out)

            ledger = ws / "sessions" / "sig-1.jsonl"
            self.assertTrue(ledger.is_file())
            rows = [
                json.loads(line)
                for line in ledger.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            run_ends = [
                r
                for r in rows
                if r.get("record") == "event" and r.get("type") == "run_end"
            ]
            self.assertEqual(len(run_ends), 1)
            self.assertEqual(run_ends[0]["data"]["stop_reason"], "cancelled")
            self.assertEqual(
                marker.read_text(encoding="utf-8").splitlines(),
                ["setup", "teardown"],
            )

    def test_chat_idle_prompt_exits_cleanly_on_sigint_and_sigterm(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name), tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp)
                marker = ws / "idle_lifecycle.txt"
                cfg = _write_cli_workspace(ws, ext_marker=marker)
                env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
                proc = subprocess.Popen(
                    [sys.executable, "-m", "harness", "-c", str(cfg), "--chat"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
                assert proc.stdout is not None
                prompt_text = proc.stdout.read(2)
                self.assertEqual(prompt_text, "> ")
                proc.send_signal(sig)
                _, stderr_out = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, stderr_out)
                self.assertEqual(
                    marker.read_text(encoding="utf-8").splitlines(),
                    ["setup", "teardown"],
                )

    def test_workspace_override_flag_passes_workspace_to_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "cfg_ws"
            alt_ws = Path(tmp) / "alt_ws"
            alt_ws.mkdir()
            (alt_ws / "hello.txt").write_text("from-alt", encoding="utf-8")
            _run_cli(["init", str(ws)])
            (ws / "plugins" / "providers" / "ws_prov.py").write_text(
                "from __future__ import annotations\n"
                "from collections.abc import AsyncIterator\n"
                "from harness.protocols import ToolSchema\n"
                "from harness.types import Event, Message, Response, Text, "
                "ToolCall, ToolResult, Usage\n"
                "class Plugin:\n"
                "    async def stream(\n"
                "        self, messages: list[Message], tools: list[ToolSchema]\n"
                "    ) -> AsyncIterator[Event | Response]:\n"
                "        res = [p for m in messages if m.role == 'tool' "
                "for p in m.parts if isinstance(p, ToolResult)]\n"
                "        if not res:\n"
                "            yield Response(Message('assistant', "
                "[ToolCall('1', 'read', {'path': 'hello.txt'})]), Usage(1, 1))\n"
                "            return\n"
                "        txt = ''.join(p.text for p in res[-1].content "
                "if isinstance(p, Text))\n"
                "        yield Event('text_delta', {'text': txt})\n"
                "        yield Response(Message.assistant(txt), Usage(1, 1))\n",
                encoding="utf-8",
            )
            cfg = ws / "agent.toml"
            cfg.write_text(
                'tools = ["tools.read"]\n[provider]\nuse = "providers.ws_prov"\n',
                encoding="utf-8",
            )
            rc, out, err = _run_cli(["-c", str(cfg), "-w", str(alt_ws), "read it"])
            self.assertEqual(rc, 0, err)
            self.assertIn("from-alt", out)


class TestPluginLifecycleCLI(unittest.TestCase):
    def test_plugin_list_and_add_local_file_and_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ext_src = Path(tmp) / "external"
            ext_src.mkdir(parents=True)
            _run_cli(["init", str(ws)])

            (ws / "plugins" / "tools" / "handwritten.py").write_text(
                "from harness.schema import tool\n\n"
                "@tool\ndef handwritten(x: str) -> str:\n    return x\n",
                encoding="utf-8",
            )
            rc, out, err = _run_cli(["-c", str(ws / "agent.toml"), "plugin", "list"])
            self.assertEqual(rc, 0, err)
            self.assertIn("tools.read", out)
            self.assertIn("starter", out)
            self.assertIn("tools.handwritten", out)
            self.assertIn("custom", out)

            local_file = ext_src / "echo_tool.py"
            local_file.write_text(
                "# /// script\n"
                '# dependencies = ["fake-echo>=1.0"]\n'
                "# ///\n"
                "from harness.schema import tool\n\n"
                "@tool\ndef echo_tool(msg: str) -> str:\n    return msg\n",
                encoding="utf-8",
            )
            rc1, out1, err1 = _run_cli(
                ["plugin", "add", str(local_file), "--slot", "tools", "-w", str(ws)]
            )
            self.assertEqual(rc1, 0, err1)
            self.assertIn("tools.echo_tool", out1)
            self.assertIn("fake-echo>=1.0", out1)
            parsed = tomllib.loads((ws / "agent.toml").read_text(encoding="utf-8"))
            self.assertIn("tools.echo_tool", parsed["tools"])

            folder_src = ext_src / "my_pkg_tool"
            folder_src.mkdir()
            (folder_src / "plugin.toml").write_text(
                'slot = "tools"\ndependencies = ["pkg-dep>=2.0"]\n',
                encoding="utf-8",
            )
            (folder_src / "__init__.py").write_text(
                "from harness.schema import tool\n\n"
                "@tool\ndef pkg_ping() -> str:\n    return 'pong'\n",
                encoding="utf-8",
            )
            rc2, out2, err2 = _run_cli(
                ["plugin", "add", str(folder_src), "-w", str(ws)]
            )
            self.assertEqual(rc2, 0, err2)
            self.assertIn("tools.my_pkg_tool", out2)
            self.assertIn("pkg-dep>=2.0", out2)
            self.assertTrue(
                (ws / "plugins" / "tools" / "my_pkg_tool" / "__init__.py").is_file()
            )

    def test_plugin_rm_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            _run_cli(["init", str(ws)])
            custom_tool = ws / "plugins" / "tools" / "handwritten.py"
            custom_tool.write_text(
                "from harness.schema import tool\n\n"
                "@tool\ndef handwritten(x: str) -> str:\n    return x\n",
                encoding="utf-8",
            )

            rc_block, _, err_block = _run_cli(
                ["plugin", "rm", "providers.openai_compat", "-w", str(ws)]
            )
            self.assertEqual(rc_block, 1)
            self.assertIn("--force", err_block)
            self.assertTrue(
                (ws / "plugins" / "providers" / "openai_compat.py").is_file()
            )

            rc_force, out_force, err_force = _run_cli(
                ["plugin", "rm", "providers.openai_compat", "--force", "-w", str(ws)]
            )
            self.assertEqual(rc_force, 0, err_force)
            self.assertIn("httpx>=0.27", out_force)
            self.assertFalse(
                (ws / "plugins" / "providers" / "openai_compat.py").exists()
            )
            cfg_no_prov = tomllib.loads((ws / "agent.toml").read_text(encoding="utf-8"))
            self.assertNotIn("provider", cfg_no_prov)

            for target in ("tools.shell", "tools.edit", "stores.jsonl"):
                rc_r, _, err_r = _run_cli(["plugin", "rm", target, "-w", str(ws)])
                self.assertEqual(rc_r, 0, err_r)
            cfg_after = tomllib.loads((ws / "agent.toml").read_text(encoding="utf-8"))
            self.assertNotIn("store", cfg_after)
            self.assertNotIn("tools.edit", cfg_after["tools"])
            self.assertIn("tools.write", cfg_after["tools"])

            rc_readd, _, err_readd = _run_cli(
                ["plugin", "add", "tools.shell", "-w", str(ws)]
            )
            self.assertEqual(rc_readd, 0, err_readd)
            self.assertTrue((ws / "plugins" / "tools" / "shell.py").is_file())

            agent_text = (ws / "agent.toml").read_text(encoding="utf-8")
            (ws / "agent.toml").write_text(
                agent_text.replace('  "tools.read",\n', ""),
                encoding="utf-8",
            )
            rc_prune, out_prune, err_prune = _run_cli(
                ["plugin", "prune", "-w", str(ws)]
            )
            self.assertEqual(rc_prune, 0, err_prune)
            self.assertIn("providers.anthropic", out_prune)
            self.assertIn("providers.google", out_prune)
            self.assertIn("extensions.mcp", out_prune)
            self.assertNotIn("tools.read", out_prune)
            self.assertTrue((ws / "plugins" / "tools" / "read.py").is_file())
            self.assertFalse((ws / "plugins" / "providers" / "anthropic.py").exists())
            self.assertTrue(custom_tool.is_file())

    def test_plugin_add_from_git_repo_strips_dot_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            repo = Path(tmp) / "remote_tool.git"
            _run_cli(["init", str(ws)])
            repo.mkdir()
            (repo / "plugin.toml").write_text(
                'slot = "tools"\nname = "git_tool"\ndependencies = ["gitdep>=0.1"]\n',
                encoding="utf-8",
            )
            (repo / "__init__.py").write_text(
                "from harness.schema import tool\n\n"
                "@tool\ndef git_tool() -> str:\n    return 'ok'\n",
                encoding="utf-8",
            )
            git_env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
            }
            for cmd in (
                ["git", "init", "-q"],
                ["git", "add", "."],
                ["git", "commit", "-q", "-m", "init"],
            ):
                subprocess.run(cmd, cwd=repo, check=True, env=git_env)

            rc, out, err = _run_cli(["plugin", "add", f"file://{repo}", "-w", str(ws)])
            self.assertEqual(rc, 0, err)
            self.assertIn("tools.git_tool", out)
            self.assertIn("gitdep>=0.1", out)
            installed = ws / "plugins" / "tools" / "git_tool"
            self.assertTrue((installed / "__init__.py").is_file())
            self.assertFalse((installed / ".git").exists())
            lock = json.loads((ws / "plugins.lock.json").read_text(encoding="utf-8"))
            self.assertTrue(
                lock["plugins"]["tools.git_tool"]["origin"].startswith("git@")
            )

    def test_plugin_rm_consumes_provider_subtables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            _run_cli(["init", str(ws)])
            cfg = ws / "agent.toml"
            cfg.write_text(
                "max_turns = 5\n\n"
                "[provider]\n"
                'use = "providers.openai_compat"\n'
                'model = "gpt-5"\n\n'
                "[provider.extra_headers]\n"
                'X-Test = "1"\n\n'
                "[store]\n"
                'use = "stores.jsonl"\n',
                encoding="utf-8",
            )
            rc, _, err = _run_cli(
                ["plugin", "rm", "providers.openai_compat", "--force", "-w", str(ws)]
            )
            self.assertEqual(rc, 0, err)
            parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
            self.assertNotIn("provider", parsed)
            self.assertEqual(parsed["store"]["use"], "stores.jsonl")

    def test_prune_rejects_escape_path_and_git_rejects_leading_dash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            _run_cli(["init", str(ws)])
            outside = Path(tmp) / "outside.txt"
            outside.write_text("keep", encoding="utf-8")

            lock_path = ws / "plugins.lock.json"
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            lock["plugins"]["tools.evil"] = {
                "origin": "custom",
                "path": "../outside.txt",
                "deps": [],
            }
            lock_path.write_text(json.dumps(lock), encoding="utf-8")

            rc_prune, _, err_prune = _run_cli(["plugin", "prune", "-w", str(ws)])
            self.assertEqual(rc_prune, 1)
            self.assertIn("outside plugins/", err_prune)
            self.assertTrue(outside.is_file())

            rc_dash, _, err_dash = _run_cli(
                ["plugin", "add", "-w", str(ws), "--", "--upload-pack=evil.git"]
            )
            self.assertEqual(rc_dash, 1)
            self.assertIn("Error:", err_dash)

    def test_sessions_resolves_relative_store_path_from_other_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            other = Path(tmp) / "other"
            other.mkdir()
            cfg = _write_cli_workspace(ws)
            cfg.write_text(
                cfg.read_text(encoding="utf-8").replace(
                    f'path = "{(ws / "sessions").as_posix()}"',
                    'path = "./sessions"',
                ),
                encoding="utf-8",
            )
            prev_cwd = Path.cwd()
            try:
                os.chdir(other)
                rc1, out1, err1 = _run_cli(["-c", str(cfg), "hello"])
                self.assertEqual(rc1, 0, err1)
                sid = out1.split("[session: ", 1)[1].split("]", 1)[0]
                rc2, out2, err2 = _run_cli(["sessions", "-c", str(cfg)])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc2, 0, err2)
            self.assertIn(sid, out2)
            self.assertTrue((ws / "sessions" / f"{sid}.jsonl").is_file())
            self.assertFalse((other / "sessions").exists())

    def test_cli_error_exits_including_import_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            cfg = _write_cli_workspace(ws)
            rc1, _, err1 = _run_cli(["-c", str(cfg)])
            self.assertEqual(rc1, 1)
            self.assertIn("Prompt required", err1)

            rc2, _, err2 = _run_cli(["-c", str(cfg), "-s", "a", "--resume", "b", "hi"])
            self.assertEqual(rc2, 1)
            self.assertIn("Cannot combine", err2)

            with mock.patch(
                "harness.cli._cmd_run", side_effect=ImportError("No module named httpx")
            ):
                rc3, _, err3 = _run_cli(["-c", str(cfg), "hi"])
            self.assertEqual(rc3, 1)
            self.assertIn("Error: No module named httpx", err3)

    def test_version_flag_outputs_package_version(self) -> None:
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        expected = f"apparatus {pyproject['project']['version']}\n"
        for flag in ("--version", "-V"):
            rc, out, err = _run_cli([flag])
            self.assertEqual(rc, 0, err)
            self.assertEqual(out, expected)


if __name__ == "__main__":
    unittest.main()
