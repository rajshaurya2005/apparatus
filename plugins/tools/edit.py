"""Replace the first exact occurrence of old text with new text in a file."""

from __future__ import annotations

from pathlib import Path

from harness.schema import tool
from harness.types import RunContext


@tool
def edit(path: str, old: str, new: str, ctx: RunContext | None = None) -> str:
    """Replace the first exact occurrence of old with new in a UTF-8 file."""
    if not old:
        raise ValueError("old text must be non-empty")

    base = ctx.workspace if ctx is not None else Path.cwd()
    target = base / path
    text = target.read_text(encoding="utf-8")
    if old not in text:
        raise ValueError(f"Text not found in {path}")

    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    return f"Edited {path}"
