"""Stdlib logging hook for agent lifecycle events."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from harness.types import Deny, Event, RunContext

_LOG = logging.getLogger("harness.hooks.logger")
_DELTA_EVENTS = frozenset({"text_delta", "thinking_delta"})


def _resolve_level(level: str) -> int:
    value = getattr(logging, level.upper(), None)
    if not isinstance(value, int):
        raise ValueError(f"Unknown log level: {level!r}")
    return value


_EVENT_SUMMARIZERS: dict[str, Any] = {
    "run_start": lambda d: f"provider={d.get('provider')} model={d.get('model')}",
    "before_model": lambda d: (
        f"turn={d.get('turn')} messages={len(d.get('messages', []))}"
    ),
    "after_model": lambda d: f"turn={d.get('turn')} duration_ms={d.get('duration_ms')}",
    "before_tool": lambda d: f"tool={getattr(d.get('call'), 'name', '')}",
    "after_tool": lambda d: (
        f"tool={getattr(d.get('call'), 'name', '')} "
        f"duration_ms={d.get('duration_ms', '-')}"
    ),
    "error": lambda d: f"turn={d.get('turn')} reason={d.get('reason')}",
    "run_end": lambda d: f"stop_reason={d.get('stop_reason')} turns={d.get('turns')}",
}


def _summarize_event(event: Event) -> str:
    formatter = _EVENT_SUMMARIZERS.get(event.type)
    return formatter(event.data) if formatter is not None else str(event.data)


class Plugin:
    """Observe and log lifecycle events via stdlib logging."""

    def __init__(self, level: str = "info") -> None:
        self._level = _resolve_level(level)

    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
        """Log lifecycle events and always pass through unchanged."""
        if event.type in _DELTA_EVENTS:
            if self._level <= logging.DEBUG:
                _LOG.debug("[%s] %s %s", ctx.session_id, event.type, event.data)
            return None

        log_level = (
            max(self._level, logging.ERROR) if event.type == "error" else self._level
        )
        _LOG.log(
            log_level,
            "[%s] %s %s",
            ctx.session_id,
            event.type,
            _summarize_event(event),
        )
        return None
