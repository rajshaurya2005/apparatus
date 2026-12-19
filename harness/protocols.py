"""Runtime-checkable protocols for the five plugin interfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from harness.types import SessionInfo

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from harness.types import Deny, Event, Media, Message, Response, RunContext, Text

__all__ = [
    "Extension",
    "Hook",
    "Provider",
    "SessionInfo",
    "Store",
    "Tool",
    "ToolSchema",
]


@dataclass(frozen=True, slots=True)
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]


@runtime_checkable
class Provider(Protocol):
    def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]: ...


@runtime_checkable
class Tool(Protocol):
    schema: ToolSchema

    @property
    def run(self) -> Callable[..., Awaitable[str | list[Text | Media]]]: ...


@runtime_checkable
class Hook(Protocol):
    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None: ...


@runtime_checkable
class Store(Protocol):
    async def load(self, session_id: str) -> list[Message]: ...

    async def save(self, session_id: str, history: list[Message]) -> None: ...

    async def record(self, session_id: str, event: Event) -> None: ...

    async def list_sessions(self) -> list[SessionInfo]: ...


@runtime_checkable
class Extension(Protocol):
    async def setup(self, harness: Any) -> None: ...

    async def teardown(self) -> None: ...
