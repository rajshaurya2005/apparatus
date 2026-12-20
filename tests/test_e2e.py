"""End-to-end integration and wheel packaging invariant tests."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from harness import Harness
from harness.workspace import init_workspace

REPO_ROOT = Path(__file__).resolve().parent.parent

_E2E_PROVIDER_CODE = """\
from __future__ import annotations

from collections.abc import AsyncIterator

from harness.protocols import ToolSchema
from harness.types import Event, Message, Response, Text, ToolCall, ToolResult, Usage


class Plugin:
    def __init__(self, model: str = "e2e-model") -> None:
        self.model = model

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        tool_names = {t.name for t in tools}
        sys_texts = [m.text for m in messages if m.role == "system"]
        user_texts = [m.text for m in messages if m.role == "user"]
        tool_results = [
            p
            for m in messages
            if m.role == "tool"
            for p in m.parts
            if isinstance(p, ToolResult)
        ]

        if "researcher" in " ".join(sys_texts).lower():
            if not tool_results:
                call = ToolCall(id="sub-1", name="read", args={"path": "notes.txt"})
                yield Response(
                    message=Message(role="assistant", parts=[call]),
                    usage=Usage(input_tokens=5, output_tokens=3),
                    stop_reason="tool_use",
                )
                return
            content = "".join(
                p.text for p in tool_results[-1].content if isinstance(p, Text)
            )
            reply = f"researcher_found:{content.strip()}"
            yield Event("text_delta", {"text": reply})
            yield Response(
                message=Message.assistant(reply),
                usage=Usage(input_tokens=6, output_tokens=4),
                stop_reason="stop",
            )
            return

        if len(user_texts) >= 2:
            reply = f"resumed_ok:{user_texts[-1]}"
            yield Event("text_delta", {"text": reply})
            yield Response(
                message=Message.assistant(reply),
                usage=Usage(input_tokens=4, output_tokens=2),
                stop_reason="stop",
            )
            return

        step = len(tool_results)
        if step == 0:
            assert "example-skill" in " ".join(sys_texts)
            assert "load_skill" in tool_names
            calls = [
                ToolCall(id="c1", name="load_skill", args={"name": "example-skill"}),
                ToolCall(
                    id="c2",
                    name="write",
                    args={"path": "notes.txt", "content": "alpha\\nbeta\\n"},
                ),
            ]
            yield Response(
                message=Message(role="assistant", parts=calls),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="tool_use",
            )
            return

        if step == 2:
            calls = [
                ToolCall(
                    id="c3",
                    name="edit",
                    args={"path": "notes.txt", "old": "beta", "new": "gamma"},
                ),
                ToolCall(
                    id="c4",
                    name="shell",
                    args={"command": "printf shell-ok"},
                ),
            ]
            yield Response(
                message=Message(role="assistant", parts=calls),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="tool_use",
            )
            return

        if step == 4:
            calls = [
                ToolCall(
                    id="c5",
                    name="read",
                    args={"path": "notes.txt", "start_line": 2, "end_line": 2},
                ),
                ToolCall(
                    id="c6",
                    name="subagent",
                    args={"task": "Read notes.txt", "profile": "researcher"},
                ),
            ]
            yield Response(
                message=Message(role="assistant", parts=calls),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="tool_use",
            )
            return

        summary = "|".join(
            "".join(p.text for p in res.content if isinstance(p, Text)).strip()
            for res in tool_results[-2:]
        )
        yield Event("text_delta", {"text": summary})
        yield Response(
            message=Message.assistant(summary),
            usage=Usage(input_tokens=8, output_tokens=4),
            stop_reason="stop",
        )
"""


def _build_wheel(out_dir: Path) -> Path:
    src_copy = out_dir / "src"
    src_copy.mkdir()
    shutil.copy2(REPO_ROOT / "pyproject.toml", src_copy / "pyproject.toml")
    shutil.copy2(REPO_ROOT / "README.md", src_copy / "README.md")
    shutil.copy2(REPO_ROOT / "LICENSE", src_copy / "LICENSE")
    shutil.copytree(
        REPO_ROOT / "harness",
        src_copy / "harness",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        REPO_ROOT / "plugins",
        src_copy / "plugins",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    wheel_dir = out_dir / "dist"
    wheel_dir.mkdir()

    uv_bin = shutil.which("uv")
    if uv_bin is not None:
        base_cmd = [uv_bin, "build", "--wheel", "--out-dir", str(wheel_dir)]
        proc = subprocess.run(
            [*base_cmd, "--offline", str(src_copy)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            proc = subprocess.run(
                [*base_cmd, str(src_copy)],
                capture_output=True,
                text=True,
                check=False,
            )
        if proc.returncode != 0:
            raise AssertionError(f"uv build failed: {proc.stderr}")
    else:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--wheel-dir",
                str(wheel_dir),
                str(src_copy),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    wheels = list(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise AssertionError(f"Expected 1 wheel, found {wheels}")
    return wheels[0]


class TestEndToEndAndPackaging(unittest.IsolatedAsyncioTestCase):
    async def test_full_e2e_workflow_with_all_starter_plugins_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            init_workspace(ws)
            (ws / "plugins" / "providers" / "e2e_prov.py").write_text(
                _E2E_PROVIDER_CODE, encoding="utf-8"
            )
            sessions_dir = (ws / "sessions").as_posix()
            cfg = ws / "agent.toml"
            cfg.write_text(
                'system_prompt = "@./prompts/default.md"\n'
                "max_turns = 10\n\n"
                "tools = [\n"
                '  "tools.read",\n'
                '  "tools.write",\n'
                '  "tools.edit",\n'
                '  { use = "tools.shell", timeout = 10 },\n'
                '  { use = "tools.subagent", max_depth = 2, '
                'profiles = { researcher = "./agents/researcher.toml" } },\n'
                "]\n\n"
                'hooks = [{ use = "hooks.logger", level = "info" }]\n'
                'extensions = [{ use = "extensions.skills", dir = "./skills" }]\n\n'
                "[provider]\n"
                'use = "providers.e2e_prov"\n'
                'model = "e2e-1"\n\n'
                "[store]\n"
                'use = "stores.jsonl"\n'
                f'path = "{sessions_dir}"\n',
                encoding="utf-8",
            )

            async with Harness.from_config(cfg, workspace=ws) as harness:
                res1 = await harness.run("Run full pipeline")
                self.assertEqual(res1.stop_reason, "completed")
                self.assertIn("gamma", res1.text)
                self.assertIn("researcher_found:alpha", res1.text)
                self.assertEqual(
                    (ws / "notes.txt").read_text(encoding="utf-8"),
                    "alpha\ngamma\n",
                )

                sessions = await harness.store.list_sessions()
                self.assertEqual(len(sessions), 2)
                by_id = {info.session_id: info for info in sessions}
                self.assertIn(res1.session_id, by_id)
                children = [
                    info
                    for info in sessions
                    if info.parent_session_id == res1.session_id
                ]
                self.assertEqual(len(children), 1)

                res2 = await harness.run("Continue", session_id=res1.session_id)
                self.assertEqual(res2.stop_reason, "completed")
                self.assertEqual(res2.text, "resumed_ok:Continue")
                self.assertEqual(res2.session_id, res1.session_id)

            self.assertNotIn("harness._templates", sys.modules)

    def test_packaging_invariants_and_wheel_contents(self) -> None:
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(pyproject["project"]["dependencies"], [])
        self.assertEqual(
            pyproject["project"]["scripts"]["harness"],
            "harness.cli:main",
        )
        find_cfg = pyproject["tool"]["setuptools"]["packages"]["find"]
        self.assertEqual(find_cfg["include"], ["harness*"])
        self.assertIn("harness._templates*", find_cfg["exclude"])
        self.assertIn(
            "_templates/**/*",
            pyproject["tool"]["setuptools"]["package-data"]["harness"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            wheel = _build_wheel(tmp_path)
            with zipfile.ZipFile(wheel) as zf:
                names = set(zf.namelist())

            self.assertFalse(
                any(name.startswith("plugins/") for name in names),
                "Wheel must never contain top-level plugins*",
            )
            self.assertIn("harness/__init__.py", names)
            self.assertIn("harness/cli.py", names)
            self.assertIn("harness/workspace.py", names)
            self.assertIn("harness/_templates/AGENTS.md", names)
            self.assertIn("harness/_templates/agent.toml", names)
            self.assertIn("harness/_templates/plugins/tools/read.py", names)
            self.assertIn("harness/_templates/plugins/stores/jsonl.py", names)

            site_dir = tmp_path / "site"
            with zipfile.ZipFile(wheel) as zf:
                zf.extractall(site_dir)

            ws_out = tmp_path / "from_wheel_ws"
            check_code = (
                f"import sys; sys.path.insert(0, {str(site_dir)!r}); "
                "from pathlib import Path; "
                "from harness.workspace import init_workspace; "
                f"init_workspace(Path({str(ws_out)!r})); "
                "assert 'harness._templates' not in sys.modules"
            )
            proc = subprocess.run(
                [sys.executable, "-S", "-c", check_code],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((ws_out / "plugins" / "tools" / "read.py").is_file())
            self.assertTrue((ws_out / "plugins.lock.json").is_file())
            self.assertTrue((ws_out / "AGENTS.md").is_file())


if __name__ == "__main__":
    unittest.main()
