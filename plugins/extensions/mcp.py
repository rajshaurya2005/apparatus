# /// script
# dependencies = ["mcp>=1.0"]
# ///
"""Model Context Protocol (MCP) client extension for stdio and HTTP/SSE servers."""

from __future__ import annotations

import base64
import importlib
import inspect
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from harness.protocols import ToolSchema
from harness.types import Media, Text

if TYPE_CHECKING:
    from collections.abc import Sequence


def _decode_media(data: bytes | str) -> bytes:
    if isinstance(data, bytes):
        return data
    return base64.b64decode(data)


def _convert_block(block: Any) -> Text | Media:
    kind = getattr(block, "type", None)
    if kind == "text":
        return Text(str(getattr(block, "text", "")))
    if kind in ("image", "audio"):
        mime = str(getattr(block, "mimeType", None) or "application/octet-stream")
        return Media(mime_type=mime, data=_decode_media(getattr(block, "data", b"")))
    if kind == "resource":
        res = getattr(block, "resource", None)
        res_text = getattr(res, "text", None)
        if res_text is not None:
            return Text(str(res_text))
        res_blob = getattr(res, "blob", None)
        if res_blob is not None:
            mime = str(getattr(res, "mimeType", None) or "application/octet-stream")
            return Media(mime_type=mime, data=_decode_media(res_blob))
    return Text(str(block))


def _convert_mcp_content(blocks: Sequence[Any]) -> str | list[Text | Media]:
    parts = [_convert_block(block) for block in blocks]
    if not parts:
        return ""
    if all(isinstance(part, Text) for part in parts):
        return "\n".join(part.text for part in parts if isinstance(part, Text))
    return parts


def _load_streamable_http_client() -> Any:
    try:
        http_mod = importlib.import_module("mcp.client.streamable_http")
    except ImportError:
        return None
    return getattr(http_mod, "streamablehttp_client", None) or getattr(
        http_mod, "streamable_http_client", None
    )


async def _build_streamable_cm(
    stack: AsyncExitStack,
    client_fn: Any,
    url: str,
    headers: dict[str, str] | None,
) -> Any:
    if headers is None:
        return client_fn(url)
    params = inspect.signature(client_fn).parameters
    accepts_kwargs = any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if "headers" in params or accepts_kwargs:
        return client_fn(url, headers=headers)
    if "http_client" in params:
        httpx = importlib.import_module("httpx")
        http_client = await stack.enter_async_context(
            httpx.AsyncClient(headers=headers)
        )
        return client_fn(url, http_client=http_client)
    return client_fn(url, headers=headers)


async def _open_streamable_http(
    stack: AsyncExitStack,
    client_fn: Any,
    url: str,
    headers: dict[str, str] | None,
) -> tuple[Any, Any]:
    async with AsyncExitStack() as probe:
        cm = await _build_streamable_cm(probe, client_fn, url, headers)
        streams = await probe.enter_async_context(cm)
        stack.push_async_exit(probe.pop_all())
        return streams[0], streams[1]


async def _open_sse_transport(
    stack: AsyncExitStack,
    url: str,
    headers: dict[str, str] | None,
) -> tuple[Any, Any]:
    sse_mod = importlib.import_module("mcp.client.sse")
    client_fn = sse_mod.sse_client
    cm = client_fn(url, headers=headers) if headers is not None else client_fn(url)
    streams = await stack.enter_async_context(cm)
    return streams[0], streams[1]


async def _open_http_transport(
    stack: AsyncExitStack,
    url: str,
    headers: dict[str, str] | None,
) -> tuple[Any, Any]:
    if urlparse(url).path.rstrip("/").endswith("/sse"):
        return await _open_sse_transport(stack, url, headers)
    client_fn = _load_streamable_http_client()
    if client_fn is None:
        return await _open_sse_transport(stack, url, headers)
    try:
        return await _open_streamable_http(stack, client_fn, url, headers)
    except Exception:
        return await _open_sse_transport(stack, url, headers)


async def _open_transport(
    stack: AsyncExitStack,
    *,
    command: list[str] | None,
    url: str | None,
    env: dict[str, str] | None,
    headers: dict[str, str] | None,
) -> tuple[Any, Any]:
    if command is not None:
        stdio_mod = importlib.import_module("mcp.client.stdio")
        params = stdio_mod.StdioServerParameters(
            command=command[0],
            args=command[1:],
            env=env,
        )
        streams = await stack.enter_async_context(stdio_mod.stdio_client(params))
        return streams[0], streams[1]

    if url is None:
        raise ValueError("MCP extension requires 'command' or 'url'")
    return await _open_http_transport(stack, url, headers)


class _McpTool:
    def __init__(self, session: Any, remote_name: str, schema: ToolSchema) -> None:
        self._session = session
        self._remote_name = remote_name
        self.schema = schema

    async def run(self, **args: Any) -> str | list[Text | Media]:
        result = await self._session.call_tool(self._remote_name, arguments=args)
        converted = _convert_mcp_content(getattr(result, "content", []))
        if getattr(result, "isError", False):
            message = (
                converted
                if isinstance(converted, str)
                else "\n".join(p.text for p in converted if isinstance(p, Text))
            )
            raise RuntimeError(message or f"MCP tool '{self._remote_name}' failed")
        return converted


def _wrap_remote_tool(session: Any, remote: Any, prefix: str) -> _McpTool:
    raw_schema = getattr(remote, "inputSchema", None)
    parameters = (
        dict(raw_schema)
        if isinstance(raw_schema, dict)
        else {"type": "object", "properties": {}, "required": []}
    )
    schema = ToolSchema(
        name=f"{prefix}{remote.name}",
        description=str(getattr(remote, "description", None) or ""),
        parameters=parameters,
    )
    return _McpTool(session, str(remote.name), schema)


class Plugin:
    """Connect an MCP server and register its remote tools on the Harness."""

    def __init__(
        self,
        command: list[str] | None = None,
        url: str | None = None,
        prefix: str = "",
        env: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        if (command is None) == (url is None):
            raise ValueError("MCP extension requires exactly one of 'command' or 'url'")
        if command is not None and not command:
            raise ValueError("MCP 'command' must be a non-empty list")

        self._command = list(command) if command is not None else None
        self._url = url
        self._prefix = prefix
        self._env = dict(env) if env is not None else None
        self._headers = dict(headers) if headers is not None else None
        self._stack: AsyncExitStack | None = None

    async def setup(self, harness: Any) -> None:
        """Open transport and MCP ClientSession, then register remote tools."""
        self._stack = AsyncExitStack()
        try:
            read_stream, write_stream = await _open_transport(
                self._stack,
                command=self._command,
                url=self._url,
                env=self._env,
                headers=self._headers,
            )
            mcp_mod = importlib.import_module("mcp")
            session = await self._stack.enter_async_context(
                mcp_mod.ClientSession(read_stream, write_stream)
            )
            await session.initialize()
            listed = await session.list_tools()
            remote_tools = getattr(listed, "tools", listed)
            for remote in remote_tools:
                harness.add_tool(_wrap_remote_tool(session, remote, self._prefix))
        except BaseException:
            await self.teardown()
            raise

    async def teardown(self) -> None:
        """Close the AsyncExitStack and release MCP transport handles."""
        if self._stack is None:
            return
        stack = self._stack
        self._stack = None
        await stack.aclose()
