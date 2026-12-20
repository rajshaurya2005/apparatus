"""Async shell command execution tool."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from pathlib import Path
from typing import Any

from harness.schema import build_tool_schema
from harness.types import RunContext


def _kill_process(proc: asyncio.subprocess.Process) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        _kill_process(proc)
    await proc.wait()


async def _await_no_cancel(
    proc: asyncio.subprocess.Process,
    timeout: float,
) -> bytes:
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        await _terminate(proc)
        raise TimeoutError(f"Command timed out after {timeout}s") from None
    except BaseException:
        await _terminate(proc)
        raise
    return stdout or b""


async def _wait_output(
    proc: asyncio.subprocess.Process,
    timeout: float,
    cancel: asyncio.Event | None,
) -> bytes:
    if cancel is None:
        return await _await_no_cancel(proc, timeout)

    comm_task = asyncio.create_task(proc.communicate())
    cancel_task = asyncio.create_task(cancel.wait())
    try:
        done, _ = await asyncio.wait(
            (comm_task, cancel_task),
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            raise TimeoutError(f"Command timed out after {timeout}s")
        if cancel_task in done and comm_task not in done:
            raise RuntimeError("Command cancelled")
        stdout, _ = comm_task.result()
        return stdout or b""
    except BaseException:
        await _terminate(proc)
        raise
    finally:
        for task in (cancel_task, comm_task):
            if not task.done():
                task.cancel()
            with contextlib.suppress(BaseException):
                await task


class Plugin:
    """Execute shell commands asynchronously in the active workspace."""

    def __init__(self, timeout: float = 30) -> None:
        self.timeout = timeout
        self.schema = build_tool_schema(self.run, name="shell")

    async def run(self, command: str, ctx: RunContext | None = None) -> str:
        """Run a shell command in the workspace and return combined output."""
        if ctx is not None and ctx.cancel.is_set():
            raise RuntimeError("Command cancelled")
        cwd = ctx.workspace if ctx is not None else Path.cwd()
        spawn_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
        }
        if os.name == "posix":
            spawn_kwargs["start_new_session"] = True
        proc = await asyncio.create_subprocess_shell(command, **spawn_kwargs)
        cancel = ctx.cancel if ctx is not None else None
        stdout = await _wait_output(proc, self.timeout, cancel)
        output = stdout.decode("utf-8", errors="replace")
        if proc.returncode:
            prefix = f"{output.rstrip()}\n" if output.strip() else ""
            return f"{prefix}[exit code: {proc.returncode}]"
        return output
