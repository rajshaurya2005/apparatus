from __future__ import annotations

import base64
import sys
import tempfile
import types
import unittest
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from harness import (
    Event,
    Extension,
    Harness,
    Media,
    Message,
    Response,
    Text,
    ToolCall,
    ToolResult,
    resolve_plugin,
    tool,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from harness.protocols import ToolSchema

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGINS_DIR = _REPO_ROOT / "plugins"


class _CapturingProvider:
    def __init__(self, turns: list[list[Event | Response]]) -> None:
        self.model = "capture-1"
        self._turns = list(turns)
        self.seen_messages: list[list[Message]] = []
        self.seen_tools: list[list[ToolSchema]] = []

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        self.seen_messages.append(list(messages))
        self.seen_tools.append(list(tools))
        for item in self._turns.pop(0):
            yield item


@dataclass
class _FakeRemoteTool:
    name: str
    description: str
    inputSchema: dict[str, Any]


@dataclass
class _FakeBlock:
    type: str
    text: str | None = None
    data: str | None = None
    mimeType: str | None = None
    resource: Any = None


@dataclass
class _FakeCallResult:
    content: list[Any]
    isError: bool = False


class _FakeClientSession:
    def __init__(
        self,
        read_stream: Any,
        write_stream: Any,
        *,
        tools: list[_FakeRemoteTool],
        call_results: dict[str, _FakeCallResult],
        lifecycle: list[str],
    ) -> None:
        self._tools = tools
        self._call_results = call_results
        self._lifecycle = lifecycle
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> _FakeClientSession:
        self._lifecycle.append("session:enter")
        return self

    async def __aexit__(self, *_: object) -> None:
        self._lifecycle.append("session:exit")

    async def initialize(self) -> None:
        self._lifecycle.append("session:init")

    async def list_tools(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(tools=self._tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> _FakeCallResult:
        self.calls.append((name, arguments))
        return self._call_results[name]


def _make_stdio_module(lifecycle: list[str]) -> types.ModuleType:
    stdio_mod = types.ModuleType("mcp.client.stdio")

    @dataclass
    class _StdioParams:
        command: str
        args: list[str]
        env: dict[str, str] | None = None

    @asynccontextmanager
    async def _stdio_client(
        params: _StdioParams,
    ) -> AsyncGenerator[tuple[str, str], None]:
        lifecycle.append(f"stdio:enter:{params.command}:{params.env}")
        try:
            yield ("r_stdio", "w_stdio")
        finally:
            lifecycle.append("stdio:exit")

    stdio_mod.StdioServerParameters = _StdioParams  # type: ignore[attr-defined]
    stdio_mod.stdio_client = _stdio_client  # type: ignore[attr-defined]
    return stdio_mod


def _make_http_modules(
    lifecycle: list[str],
    *,
    use_sse_fallback: bool,
    http_fail: bool,
    http_client_param_only: bool,
) -> tuple[types.ModuleType, types.ModuleType, types.ModuleType]:
    http_mod = types.ModuleType("mcp.client.streamable_http")
    sse_mod = types.ModuleType("mcp.client.sse")
    httpx_mod = types.ModuleType("httpx")

    @asynccontextmanager
    async def _http_client(
        url: str, *, headers: dict[str, str] | None = None
    ) -> AsyncGenerator[tuple[str, str, Any], None]:
        if http_fail:
            lifecycle.append(f"http:fail:{url}")
            raise RuntimeError("streamable http unsupported")
        lifecycle.append(f"http:enter:{url}:{headers}")
        try:
            yield ("r_http", "w_http", lambda: "sid")
        finally:
            lifecycle.append("http:exit")

    @asynccontextmanager
    async def _http_client_new(
        url: str, *, http_client: Any = None
    ) -> AsyncGenerator[tuple[str, str, Any], None]:
        hdrs = getattr(http_client, "headers", None)
        lifecycle.append(f"http_new:enter:{url}:{hdrs}")
        try:
            yield ("r_http", "w_http", lambda: "sid")
        finally:
            lifecycle.append("http_new:exit")

    @asynccontextmanager
    async def _sse_client(
        url: str, *, headers: dict[str, str] | None = None
    ) -> AsyncGenerator[tuple[str, str], None]:
        lifecycle.append(f"sse:enter:{url}:{headers}")
        try:
            yield ("r_sse", "w_sse")
        finally:
            lifecycle.append("sse:exit")

    class _FakeAsyncClient:
        def __init__(self, *, headers: dict[str, str] | None = None) -> None:
            self.headers = headers

        async def __aenter__(self) -> _FakeAsyncClient:
            lifecycle.append(f"httpx:enter:{self.headers}")
            return self

        async def __aexit__(self, *_: object) -> None:
            lifecycle.append("httpx:exit")

    httpx_mod.AsyncClient = _FakeAsyncClient  # type: ignore[attr-defined]
    sse_mod.sse_client = _sse_client  # type: ignore[attr-defined]
    if not use_sse_fallback:
        attr = (
            "streamable_http_client"
            if http_client_param_only
            else "streamablehttp_client"
        )
        fn = _http_client_new if http_client_param_only else _http_client
        setattr(http_mod, attr, fn)
    return http_mod, sse_mod, httpx_mod


def _build_fake_mcp_modules(
    *,
    tools: list[_FakeRemoteTool],
    call_results: dict[str, _FakeCallResult],
    lifecycle: list[str],
    use_sse_fallback: bool = False,
    http_fail: bool = False,
    http_client_param_only: bool = False,
) -> dict[str, types.ModuleType]:
    mcp_mod = types.ModuleType("mcp")
    client_mod = types.ModuleType("mcp.client")

    def _session_factory(read_s: Any, write_s: Any) -> _FakeClientSession:
        return _FakeClientSession(
            read_s,
            write_s,
            tools=tools,
            call_results=call_results,
            lifecycle=lifecycle,
        )

    mcp_mod.ClientSession = _session_factory  # type: ignore[attr-defined]
    stdio_mod = _make_stdio_module(lifecycle)
    http_mod, sse_mod, httpx_mod = _make_http_modules(
        lifecycle,
        use_sse_fallback=use_sse_fallback,
        http_fail=http_fail,
        http_client_param_only=http_client_param_only,
    )
    return {
        "mcp": mcp_mod,
        "mcp.client": client_mod,
        "mcp.client.stdio": stdio_mod,
        "mcp.client.streamable_http": http_mod,
        "mcp.client.sse": sse_mod,
        "httpx": httpx_mod,
    }


class TestSkillsExtension(unittest.IsolatedAsyncioTestCase):
    def _write_sample_skills(self, root: Path) -> None:
        s1 = root / "skills" / "alpha" / "SKILL.md"
        s1.parent.mkdir(parents=True)
        s1.write_text(
            "---\nname: alpha-skill\ndescription: 'Alpha helper'\n---\n\n# Alpha\n",
            encoding="utf-8",
        )
        s2 = root / "skills" / "fallback-dir" / "SKILL.md"
        s2.parent.mkdir(parents=True)
        s2.write_text(
            "---\ndescription: Uses dir name\n---\n\nBody text.\n",
            encoding="utf-8",
        )

    async def test_frontmatter_index_injection_and_teardown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_sample_skills(root)
            ext = resolve_plugin(
                {"use": "extensions.skills", "dir": "./skills"},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            self.assertIsInstance(ext, Extension)
            provider = _CapturingProvider([[Response(Message.assistant("ok"))]])
            harness = Harness(
                provider,
                extensions=[ext],
                system_prompt="base prompt",
                config={"_base_dir": root},
            )
            async with harness:
                result = await harness.run("hi")

            first_turn = provider.seen_messages[0]
            self.assertEqual(first_turn[0].role, "system")
            self.assertIn("alpha-skill: Alpha helper", first_turn[0].text)
            self.assertIn("fallback-dir: Uses dir name", first_turn[0].text)
            persisted = await harness.store.load(result.session_id)
            self.assertEqual(
                [m.text for m in persisted if m.role == "system"], ["base prompt"]
            )
            self.assertEqual(ext._skills, {})

    async def test_load_skill_tool_returns_content_or_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_sample_skills(root)
            ext = resolve_plugin(
                {"use": "extensions.skills", "dir": "./skills"},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            provider = _CapturingProvider(
                [
                    [
                        Response(
                            Message(
                                role="assistant",
                                parts=[
                                    ToolCall(
                                        "c1", "load_skill", {"name": "alpha-skill"}
                                    ),
                                    ToolCall("c2", "load_skill", {"name": "missing"}),
                                ],
                            )
                        )
                    ],
                    [Response(Message.assistant("finished"))],
                ]
            )
            harness = Harness(provider, extensions=[ext], config={"_base_dir": root})
            async with harness:
                result = await harness.run("hi")

            tool_msg = next(m for m in result.messages if m.role == "tool")
            res_hit, res_miss = tool_msg.parts
            assert isinstance(res_hit, ToolResult) and isinstance(res_miss, ToolResult)
            self.assertIn("# Alpha", res_hit.content[0].text)  # type: ignore[union-attr]
            self.assertEqual(
                res_miss.content[0].text,  # type: ignore[union-attr]
                "Unknown skill: missing",
            )

    async def test_researcher_config_loads_workspace_skills_via_fallback(self) -> None:
        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"}):
            harness = Harness.from_config(
                _REPO_ROOT / "agents" / "researcher.toml",
                workspace=_REPO_ROOT,
            )
        async with harness:
            load_tool = harness._tools["load_skill"]
            body = await load_tool.run(name="example-skill")
            self.assertIn("example-skill", body)
            self.assertTrue(
                any(type(h).__name__ == "_SkillIndexHook" for h in harness._hooks)
            )

    async def test_zero_skills_omits_hook_but_registers_load_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = resolve_plugin(
                {"use": "extensions.skills", "dir": "./empty_skills"},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            provider = _CapturingProvider([[Response(Message.assistant("ok"))]])
            harness = Harness(
                provider,
                extensions=[ext],
                config={"_base_dir": Path(tmp)},
            )
            async with harness:
                self.assertIn("load_skill", harness._tools)
                self.assertEqual(harness._hooks, [])
                res = await harness.run("hi")
                self.assertEqual(res.text, "ok")

    async def test_explicit_none_base_dir_falls_back_to_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_md = root / "skills" / "demo" / "SKILL.md"
            skill_md.parent.mkdir(parents=True)
            skill_md.write_text("---\ndescription: Demo\n---\nBody\n", encoding="utf-8")

            ext = resolve_plugin(
                {"use": "extensions.skills", "dir": "./skills"},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
            harness = Harness(
                _CapturingProvider([]),
                extensions=[ext],
                workspace=root,
                config={"_base_dir": None},
            )
            async with harness:
                self.assertIn("demo", ext._skills)


class TestMcpExtension(unittest.IsolatedAsyncioTestCase):
    def test_validates_transport_args(self) -> None:
        with self.assertRaises(ValueError):
            resolve_plugin("extensions.mcp", _REPO_ROOT, _PLUGINS_DIR)
        with self.assertRaises(ValueError):
            resolve_plugin(
                {"use": "extensions.mcp", "command": ["x"], "url": "http://a"},
                _REPO_ROOT,
                _PLUGINS_DIR,
            )
        with self.assertRaises(ValueError):
            resolve_plugin(
                {"use": "extensions.mcp", "command": []}, _REPO_ROOT, _PLUGINS_DIR
            )

    async def test_stdio_prefix_and_teardown_lifecycle(self) -> None:
        lifecycle: list[str] = []
        raw_png = b"\x89PNG"
        img_block = _FakeBlock(
            "image",
            data=base64.b64encode(raw_png).decode("ascii"),
            mimeType="image/png",
        )
        fake_mods = _build_fake_mcp_modules(
            tools=[
                _FakeRemoteTool("echo", "Echo", {"type": "object"}),
                _FakeRemoteTool("snap", "Snap", {"type": "object"}),
            ],
            call_results={
                "echo": _FakeCallResult([_FakeBlock("text", "hello")]),
                "snap": _FakeCallResult([_FakeBlock("text", "caption"), img_block]),
            },
            lifecycle=lifecycle,
        )
        ext = resolve_plugin(
            {
                "use": "extensions.mcp",
                "command": ["mcp-srv", "--flag"],
                "prefix": "fs_",
                "env": {"MCP_TOKEN": "secret"},
            },
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        self.assertIsInstance(ext, Extension)
        provider = _CapturingProvider(
            [
                [
                    Response(
                        Message(
                            "assistant",
                            [
                                ToolCall("c1", "fs_echo", {"msg": "hi"}),
                                ToolCall("c2", "fs_snap", {}),
                            ],
                        )
                    )
                ],
                [Response(Message.assistant("done"))],
            ]
        )
        with patch.dict(sys.modules, fake_mods):
            async with Harness(provider, extensions=[ext]) as harness:
                res = await harness.run("go")

        self.assertEqual(
            [s.name for s in provider.seen_tools[0]], ["fs_echo", "fs_snap"]
        )
        r1, r2 = next(m for m in res.messages if m.role == "tool").parts
        assert isinstance(r1, ToolResult) and isinstance(r2, ToolResult)
        self.assertEqual(r1.content, [Text("hello")])
        self.assertEqual(r2.content, [Text("caption"), Media("image/png", raw_png)])
        self.assertEqual(
            lifecycle,
            [
                "stdio:enter:mcp-srv:{'MCP_TOKEN': 'secret'}",
                "session:enter",
                "session:init",
                "session:exit",
                "stdio:exit",
            ],
        )

    async def test_content_variants_and_default_mime(self) -> None:
        raw_audio, raw_blob = b"RIFF", b"\x01\x02"
        fake_mods = _build_fake_mcp_modules(
            tools=[_FakeRemoteTool("media", "Rich blocks", {"type": "object"})],
            call_results={
                "media": _FakeCallResult(
                    content=[
                        _FakeBlock(
                            "audio",
                            data=base64.b64encode(raw_audio).decode("ascii"),
                            mimeType=None,
                        ),
                        _FakeBlock(
                            "resource", resource=types.SimpleNamespace(text="inline")
                        ),
                        _FakeBlock(
                            "resource",
                            resource=types.SimpleNamespace(
                                blob=base64.b64encode(raw_blob).decode("ascii"),
                                mimeType=None,
                            ),
                        ),
                        _FakeBlock(
                            "resource",
                            resource=types.SimpleNamespace(
                                blob=base64.b64encode(raw_blob).decode("ascii"),
                                mimeType="application/pdf",
                            ),
                        ),
                    ]
                )
            },
            lifecycle=[],
        )
        ext = resolve_plugin(
            {"use": "extensions.mcp", "command": ["mcp-srv"]}, _REPO_ROOT, _PLUGINS_DIR
        )
        provider = _CapturingProvider(
            [
                [Response(Message("assistant", [ToolCall("c1", "media", {})]))],
                [Response(Message.assistant("ok"))],
            ]
        )
        with patch.dict(sys.modules, fake_mods):
            async with Harness(provider, extensions=[ext]) as harness:
                res = await harness.run("go")

        r_media = next(m for m in res.messages if m.role == "tool").parts[0]
        assert isinstance(r_media, ToolResult)
        self.assertEqual(
            r_media.content,
            [
                Media("application/octet-stream", raw_audio),
                Text("inline"),
                Media("application/octet-stream", raw_blob),
                Media("application/pdf", raw_blob),
            ],
        )

    async def test_remote_tool_is_error_propagates(self) -> None:
        fake_mods = _build_fake_mcp_modules(
            tools=[_FakeRemoteTool("fail", "Return error", {"type": "object"})],
            call_results={
                "fail": _FakeCallResult(
                    content=[_FakeBlock(type="text", text="bad request")],
                    isError=True,
                )
            },
            lifecycle=[],
        )
        ext = resolve_plugin(
            {"use": "extensions.mcp", "command": ["mcp-srv"]}, _REPO_ROOT, _PLUGINS_DIR
        )
        provider = _CapturingProvider(
            [
                [Response(Message("assistant", [ToolCall("c1", "fail", {})]))],
                [Response(Message.assistant("ok"))],
            ]
        )
        with patch.dict(sys.modules, fake_mods):
            async with Harness(provider, extensions=[ext]) as harness:
                res = await harness.run("go")

        r_err = next(m for m in res.messages if m.role == "tool").parts[0]
        assert isinstance(r_err, ToolResult)
        self.assertTrue(r_err.is_error)
        self.assertIn("bad request", r_err.content[0].text)  # type: ignore[union-attr]

    async def test_sse_routing_streamable_fallback_and_http_client_headers(
        self,
    ) -> None:
        tools = [_FakeRemoteTool("ping", "ping", {"type": "object"})]
        results = {"ping": _FakeCallResult([_FakeBlock("text", "pong")])}

        sse_url_life: list[str] = []
        mods_both = _build_fake_mcp_modules(
            tools=tools, call_results=results, lifecycle=sse_url_life
        )
        ext_sse_url = resolve_plugin(
            {"use": "extensions.mcp", "url": "http://localhost:8080/sse"},
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        with patch.dict(sys.modules, mods_both):
            async with Harness(_CapturingProvider([]), extensions=[ext_sse_url]):
                pass
        self.assertIn("sse:enter:http://localhost:8080/sse:None", sse_url_life)
        self.assertNotIn("http:enter:http://localhost:8080/sse:None", sse_url_life)

        fallback_life: list[str] = []
        mods_fail = _build_fake_mcp_modules(
            tools=tools,
            call_results=results,
            lifecycle=fallback_life,
            http_fail=True,
        )
        ext_fallback = resolve_plugin(
            {"use": "extensions.mcp", "url": "http://localhost:8080/rpc"},
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        with patch.dict(sys.modules, mods_fail):
            async with Harness(_CapturingProvider([]), extensions=[ext_fallback]):
                pass
        self.assertIn("http:fail:http://localhost:8080/rpc", fallback_life)
        self.assertIn("sse:enter:http://localhost:8080/rpc:None", fallback_life)

        new_api_life: list[str] = []
        mods_new = _build_fake_mcp_modules(
            tools=tools,
            call_results=results,
            lifecycle=new_api_life,
            http_client_param_only=True,
        )
        ext_new = resolve_plugin(
            {
                "use": "extensions.mcp",
                "url": "http://localhost:8080/mcp",
                "headers": {"X-Api-Key": "k1"},
            },
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        with patch.dict(sys.modules, mods_new):
            async with Harness(_CapturingProvider([]), extensions=[ext_new]):
                pass
        self.assertIn("httpx:enter:{'X-Api-Key': 'k1'}", new_api_life)
        self.assertIn(
            "http_new:enter:http://localhost:8080/mcp:{'X-Api-Key': 'k1'}",
            new_api_life,
        )
        self.assertIn("httpx:exit", new_api_life)

    async def test_duplicate_tool_rejected_and_http_sse_transports(self) -> None:
        lifecycle: list[str] = []
        remote_tools = [_FakeRemoteTool("dup", "dup", {"type": "object"})]
        fake_mods = _build_fake_mcp_modules(
            tools=remote_tools, call_results={}, lifecycle=lifecycle
        )

        @tool(name="dup")
        def existing_dup() -> str:
            return "local"

        ext = resolve_plugin(
            {
                "use": "extensions.mcp",
                "url": "http://localhost:8080/mcp",
                "headers": {"Authorization": "Bearer x"},
            },
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        provider = _CapturingProvider([])
        harness = Harness(provider, tools=[existing_dup], extensions=[ext])

        with patch.dict(sys.modules, fake_mods), self.assertRaises(ValueError):
            await harness.start()

        self.assertIn("session:exit", lifecycle)
        self.assertIn("http:exit", lifecycle)

        sse_lifecycle: list[str] = []
        sse_mods = _build_fake_mcp_modules(
            tools=[_FakeRemoteTool("ping", "ping", {"type": "object"})],
            call_results={"ping": _FakeCallResult([_FakeBlock("text", "pong")])},
            lifecycle=sse_lifecycle,
            use_sse_fallback=True,
        )
        ext_sse = resolve_plugin(
            {"use": "extensions.mcp", "url": "http://localhost:8080/sse"},
            _REPO_ROOT,
            _PLUGINS_DIR,
        )
        with patch.dict(sys.modules, sse_mods):
            async with Harness(_CapturingProvider([]), extensions=[ext_sse]) as h2:
                self.assertIn("ping", h2._tools)

        self.assertIn("sse:exit", sse_lifecycle)


if __name__ == "__main__":
    unittest.main()
