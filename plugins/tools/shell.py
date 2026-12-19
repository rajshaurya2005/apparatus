"""Async shell command execution tool."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from harness.schema import build_tool_schema
from harness.types import RunContext


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


class Plugin:
    """Execute shell commands asynchronously in the active workspace."""

    def __init__(self, timeout: float = 30) -> None:
        self.timeout = timeout
        self.schema = build_tool_schema(self.run, name="shell")

    async def run(self, command: str, ctx: RunContext | None = None) -> str:
        """Run a shell command in the workspace and return combined output."""
        cwd = ctx.workspace if ctx is not None else Path.cwd()
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError:
            await _terminate(proc)
            raise TimeoutError(f"Command timed out after {self.timeout}s") from None
        except BaseException:
            await _terminate(proc)
            raise

        return (stdout or b"").decode("utf-8", errors="replace")
