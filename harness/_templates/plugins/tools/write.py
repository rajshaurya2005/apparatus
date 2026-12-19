"""Create parent directories and write or overwrite a UTF-8 file."""

from __future__ import annotations

from pathlib import Path

from harness.schema import tool
from harness.types import RunContext


@tool
def write(path: str, content: str, ctx: RunContext | None = None) -> str:
    """Create parent directories and write UTF-8 content to a file."""
    base = ctx.workspace if ctx is not None else Path.cwd()
    target = base / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} chars to {path}"
