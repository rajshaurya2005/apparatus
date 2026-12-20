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
    """JSON Schema metadata describing a callable tool."""

    name: str
    description: str
    parameters: dict[str, Any]


@runtime_checkable
class Provider(Protocol):
    """Wire-protocol adapter streaming model deltas and a final Response."""

    def stream(
        self,
        messages: list[Message],
        tools: list[ToolSchema],
    ) -> AsyncIterator[Event | Response]:
        """Stream delta events followed by a final Response."""
        ...


@runtime_checkable
class Tool(Protocol):
    """Callable capability exposed to the model with a JSON Schema."""

    schema: ToolSchema

    @property
    def run(self) -> Callable[..., Awaitable[str | list[Text | Media]]]:
        """Return the async callable executing this tool."""
        ...


@runtime_checkable
class Hook(Protocol):
    """Lifecycle interceptor that observes, rewrites, or denies events."""

    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
        """Handle a lifecycle event, returning an updated Event, Deny, or None."""
        ...


@runtime_checkable
class Store(Protocol):
    """Async persistence backend for session histories and event traces."""

    async def load(self, session_id: str) -> list[Message]:
        """Load message history for session_id."""
        ...

    async def save(self, session_id: str, history: list[Message]) -> None:
        """Persist message history for session_id."""
        ...

    async def record(self, session_id: str, event: Event) -> None:
        """Record a non-delta lifecycle event for session_id."""
        ...

    async def list_sessions(self) -> list[SessionInfo]:
        """List stored sessions ordered newest-first."""
        ...


@runtime_checkable
class Extension(Protocol):
    """Stateful plugin that registers tools or hooks with async setup/teardown."""

    async def setup(self, harness: Any) -> None:
        """Initialize resources and register tools or hooks on harness."""
        ...

    async def teardown(self) -> None:
        """Release resources acquired during setup."""
        ...
