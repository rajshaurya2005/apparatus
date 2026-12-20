"""Core immutable value parts and mutable runtime records."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

Role = Literal["system", "user", "assistant", "tool"]
StopReason = Literal["completed", "max_turns", "cancelled", "denied"]


@dataclass(frozen=True, slots=True)
class Text:
    """Plain text content block."""

    text: str


@dataclass(frozen=True, slots=True)
class Thinking:
    """Model reasoning block with optional provider signature."""

    text: str
    signature: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Structured tool invocation requested by the model."""

    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Media:
    """Binary, base64, or URL media content block."""

    mime_type: str
    data: bytes | str


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Structured output returned from executing a tool call."""

    tool_call_id: str
    content: list[Text | Media]
    is_error: bool = False


Part = Text | Thinking | ToolCall | ToolResult | Media


@dataclass(slots=True)
class Message:
    """Conversation message containing typed parts and metadata."""

    role: Role
    parts: list[Part]
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def user(cls, text: str) -> Message:
        """Create a user message with a single Text part."""
        return cls(role="user", parts=[Text(text)])

    @classmethod
    def assistant(cls, text: str) -> Message:
        """Create an assistant message with a single Text part."""
        return cls(role="assistant", parts=[Text(text)])

    @property
    def text(self) -> str:
        """Concatenate all Text parts in this message."""
        return "".join(part.text for part in self.parts if isinstance(part, Text))


@dataclass(frozen=True, slots=True)
class Usage:
    """Token usage counts for a model turn or run."""

    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Response:
    """Final assembled model response yielded by a Provider."""

    message: Message
    usage: Usage | None = None
    stop_reason: str | None = None


@dataclass(frozen=True, slots=True)
class Event:
    """Lifecycle or streaming delta event emitted during a run."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Deny:
    """Hook return sentinel blocking a tool or model call."""

    reason: str


@dataclass(slots=True)
class RunContext:
    """Mutable runtime state passed to tools and hooks during a run."""

    session_id: str
    turn: int = 0
    depth: int = 0
    workspace: Path = field(default_factory=Path.cwd)
    config: dict[str, Any] = field(default_factory=dict)
    history: list[Message] = field(default_factory=list)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    parent_session_id: str | None = None
    _emit: Callable[[Event], None] | None = None
    _store: Any = None

    def emit(self, event: Event) -> None:
        """Queue a custom event to be surfaced by Harness.stream()."""
        if self._emit is not None:
            self._emit(event)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """Summary metadata for a stored agent session."""

    session_id: str
    created_at: str
    updated_at: str
    provider: str = ""
    model: str = ""
    workspace: str = ""
    message_count: int = 0
    usage: Usage = field(default_factory=Usage)
    stop_reason: str | None = None
    parent_session_id: str | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    """Final output, history, usage, and stop reason of a completed run."""

    text: str
    messages: list[Message]
    usage: Usage = field(default_factory=Usage)
    stop_reason: StopReason = "completed"
    session_id: str = ""
