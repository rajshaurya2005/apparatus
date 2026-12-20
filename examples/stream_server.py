"""Minimal stdlib asyncio SSE server consuming Harness.stream()."""

from __future__ import annotations

import asyncio
import json
import sys
from functools import partial
from urllib.parse import parse_qs, urlsplit

from harness import Harness

_HDR = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
    b"Cache-Control: no-cache\r\nConnection: close\r\n\r\n"
)


async def _handle(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, h: Harness
) -> None:
    try:
        parts = (await reader.readline()).decode("utf-8", errors="replace").split(" ")
        qs = urlsplit(parts[1] if len(parts) >= 2 else "").query
        prompt = parse_qs(qs).get("prompt", [""])[0]
        if not prompt:
            writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\nMissing ?prompt=\n")
            await writer.drain()
            return
        writer.write(_HDR)
        async for ev in h.stream(prompt):
            body = json.dumps({"type": ev.type, "data": ev.data}, default=str)
            writer.write(f"data: {body}\n\n".encode())
            await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def serve(config: str = "agent.toml", port: int = 8080) -> None:
    """Serve GET /stream?prompt=... as Server-Sent Events."""
    async with Harness.from_config(config) as h:
        srv = await asyncio.start_server(partial(_handle, h=h), "127.0.0.1", port)
        print(f"SSE: http://127.0.0.1:{port}/stream?prompt=Hello")
        async with srv:
            await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1] if len(sys.argv) > 1 else "agent.toml"))
