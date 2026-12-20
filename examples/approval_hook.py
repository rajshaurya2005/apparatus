"""before_tool approval hook gating destructive tools."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from harness import Deny, Event, Harness, Message, Response, ToolCall, tool

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from harness import RunContext, ToolSchema


class Plugin:
    """Require confirmation before running gated tools."""

    def __init__(
        self,
        tools: tuple[str, ...] = ("shell", "write", "edit"),
        confirm: Callable[[str], bool] | None = None,
    ) -> None:
        self._gated = frozenset(tools)
        self._confirm = confirm or (lambda q: input(q).strip().lower() == "y")

    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
        """Deny gated tool calls unless approved."""
        if event.type != "before_tool" or event.data["call"].name not in self._gated:
            return None
        call: ToolCall = event.data["call"]
        q = f"Approve {call.name}({call.args})? [y/N]: "
        ok = await asyncio.to_thread(self._confirm, q)
        return None if ok else Deny(f"User declined {call.name}")


if __name__ == "__main__":
    sh = tool(name="shell")(lambda command: f"ran: {command}")

    class _Demo:
        async def stream(
            self, messages: list[Message], tools: list[ToolSchema]
        ) -> AsyncIterator[Event | Response]:
            c = ToolCall("1", "shell", {"command": "rm -rf /"})
            r = str(messages[-1].parts[0]) if messages[-1].role == "tool" else ""
            yield Response(Message.assistant(r) if r else Message("assistant", [c]))

    h = Harness(_Demo(), tools=[sh], hooks=[Plugin(confirm=lambda _: False)])
    print(h.run_sync("go").text)
