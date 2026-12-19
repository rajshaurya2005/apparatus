"""Read UTF-8 file contents with optional 1-based inclusive line bounds."""

from __future__ import annotations

from pathlib import Path

from harness.schema import tool
from harness.types import RunContext


@tool
def read(
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
    ctx: RunContext | None = None,
) -> str:
    """Read UTF-8 file contents, optionally sliced by 1-based inclusive line bounds."""
    if start_line < 1:
        raise ValueError("start_line must be >= 1")
    if end_line is not None and end_line < start_line:
        raise ValueError("end_line must be >= start_line")

    base = ctx.workspace if ctx is not None else Path.cwd()
    text = (base / path).read_text(encoding="utf-8")
    if start_line == 1 and end_line is None:
        return text

    lines = text.splitlines(keepends=True)
    return "".join(lines[start_line - 1 : end_line])
