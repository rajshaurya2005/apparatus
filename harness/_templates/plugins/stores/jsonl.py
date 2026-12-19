"""Append-only JSONL session ledger store."""

from __future__ import annotations

import base64
import json
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.types import (
    Event,
    Media,
    Message,
    Part,
    Response,
    SessionInfo,
    Text,
    Thinking,
    ToolCall,
    ToolResult,
    Usage,
)

_DELTA_EVENTS = frozenset({"text_delta", "thinking_delta"})


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _serialize_part(part: Part) -> dict[str, Any]:
    if isinstance(part, Text):
        return {"type": "text", "text": part.text}
    if isinstance(part, Thinking):
        return {"type": "thinking", "text": part.text, "signature": part.signature}
    if isinstance(part, ToolCall):
        return {
            "type": "tool_call",
            "id": part.id,
            "name": part.name,
            "args": part.args,
        }
    if isinstance(part, Media):
        if isinstance(part.data, bytes):
            encoded = base64.b64encode(part.data).decode("ascii")
            return {
                "type": "media",
                "mime_type": part.mime_type,
                "encoding": "base64",
                "data": encoded,
            }
        return {
            "type": "media",
            "mime_type": part.mime_type,
            "encoding": "str",
            "data": part.data,
        }
    if isinstance(part, ToolResult):
        return {
            "type": "tool_result",
            "tool_call_id": part.tool_call_id,
            "content": [_serialize_part(item) for item in part.content],
            "is_error": part.is_error,
        }
    raise TypeError(f"Unsupported Part type: {type(part).__name__}")


def _deserialize_content_part(raw: dict[str, Any]) -> Text | Media:
    kind = raw.get("type")
    if kind == "text":
        return Text(text=raw["text"])
    if kind == "media":
        data: bytes | str = (
            base64.b64decode(raw["data"])
            if raw.get("encoding") == "base64"
            else raw["data"]
        )
        return Media(mime_type=raw["mime_type"], data=data)
    raise ValueError(f"Unsupported ToolResult content part: {kind!r}")


def _deserialize_part(raw: dict[str, Any]) -> Part:
    kind = raw.get("type")
    if kind in ("text", "media"):
        return _deserialize_content_part(raw)
    if kind == "thinking":
        return Thinking(text=raw["text"], signature=raw.get("signature"))
    if kind == "tool_call":
        return ToolCall(
            id=raw["id"],
            name=raw["name"],
            args=dict(raw.get("args", {})),
        )
    if kind == "tool_result":
        items = raw.get("content", [])
        return ToolResult(
            tool_call_id=raw["tool_call_id"],
            content=[_deserialize_content_part(item) for item in items],
            is_error=bool(raw.get("is_error")),
        )
    raise ValueError(f"Unknown Part type tag: {kind!r}")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (Text, Thinking, ToolCall, Media, ToolResult)):
        return _serialize_part(obj)
    if isinstance(obj, Message):
        return {
            "role": obj.role,
            "parts": [_serialize_part(part) for part in obj.parts],
            "meta": obj.meta,
        }
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, bytes):
        return base64.b64encode(obj).decode("ascii")
    if is_dataclass(obj) and not isinstance(obj, type):
        return {field.name: getattr(obj, field.name) for field in fields(obj)}
    return str(obj)


def _iter_rows(file_path: Path) -> list[dict[str, Any]]:
    if not file_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with file_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                rows.append(parsed)
    return rows


def _count_persisted(file_path: Path) -> int:
    count = 0
    for row in _iter_rows(file_path):
        record = row.get("record")
        if record == "history_reset":
            count = 0
        elif record == "message":
            count += 1
    return count


def _extract_usage(data: dict[str, Any]) -> tuple[int, int]:
    resp = data.get("response")
    usage = resp.get("usage") if isinstance(resp, dict) else data.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    return int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))


def _apply_summary_event(state: dict[str, Any], row: dict[str, Any]) -> None:
    data = row.get("data")
    if not isinstance(data, dict):
        return
    ev_type = row.get("type")
    if ev_type == "after_model":
        in_tok, out_tok = _extract_usage(data)
        state["input_tokens"] += in_tok
        state["output_tokens"] += out_tok
        return
    if ev_type == "run_end" and data.get("stop_reason") is not None:
        state["stop_reason"] = data["stop_reason"]


def _apply_summary_row(state: dict[str, Any], row: dict[str, Any]) -> None:
    ts = row.get("ts")
    if isinstance(ts, str) and ts:
        if not state["created_at"]:
            state["created_at"] = ts
        state["updated_at"] = ts

    record = row.get("record")
    if record == "session_meta":
        state["provider"] = str(row.get("provider") or state["provider"])
        state["model"] = str(row.get("model") or state["model"])
        state["workspace"] = str(row.get("workspace") or state["workspace"])
        if row.get("parent_session_id") is not None:
            state["parent_session_id"] = row["parent_session_id"]
        return
    if record == "history_reset":
        state["message_count"] = 0
        return
    if record == "message":
        state["message_count"] += 1
        return
    if record == "event":
        _apply_summary_event(state, row)


def _summarize_session(file_path: Path) -> SessionInfo | None:
    rows = _iter_rows(file_path)
    if not rows:
        return None
    state: dict[str, Any] = {
        "created_at": "",
        "updated_at": "",
        "provider": "",
        "model": "",
        "workspace": "",
        "message_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "stop_reason": None,
        "parent_session_id": None,
    }
    for row in rows:
        _apply_summary_row(state, row)

    return SessionInfo(
        session_id=file_path.stem,
        created_at=state["created_at"],
        updated_at=state["updated_at"],
        provider=state["provider"],
        model=state["model"],
        workspace=state["workspace"],
        message_count=state["message_count"],
        usage=Usage(state["input_tokens"], state["output_tokens"]),
        stop_reason=state["stop_reason"],
        parent_session_id=state["parent_session_id"],
    )


def _compact_after_model(data: dict[str, Any]) -> dict[str, Any]:
    resp = data.get("response")
    if isinstance(resp, Response):
        usage: Any = resp.usage
        stop_reason: Any = resp.stop_reason
    elif isinstance(resp, dict):
        usage = resp.get("usage")
        stop_reason = resp.get("stop_reason")
    else:
        usage = data.get("usage")
        stop_reason = data.get("stop_reason")
    return {
        "turn": data.get("turn"),
        "usage": usage,
        "stop_reason": stop_reason,
        "duration_ms": data.get("duration_ms"),
    }


def _compact_after_tool(data: dict[str, Any]) -> dict[str, Any]:
    call = data.get("call")
    result = data.get("result")
    call_id = (
        call.id
        if isinstance(call, ToolCall)
        else (call.get("id") if isinstance(call, dict) else data.get("call_id"))
    )
    tool_name = (
        call.name
        if isinstance(call, ToolCall)
        else (call.get("name") if isinstance(call, dict) else data.get("tool"))
    )
    is_error = (
        result.is_error
        if isinstance(result, ToolResult)
        else (
            result.get("is_error") if isinstance(result, dict) else data.get("is_error")
        )
    )
    return {
        "turn": data.get("turn"),
        "call_id": call_id,
        "tool": tool_name,
        "is_error": is_error,
        "duration_ms": data.get("duration_ms"),
    }


def _compact_event_data(event: Event) -> dict[str, Any]:
    data = event.data
    if event.type == "run_end":
        return {
            "session_id": data.get("session_id"),
            "stop_reason": data.get("stop_reason"),
            "usage": data.get("usage"),
            "turns": data.get("turns"),
        }
    if event.type == "after_model":
        return _compact_after_model(data)
    if event.type == "after_tool":
        return _compact_after_tool(data)
    return data


def _message_row(index: int, message: Message, ts: str) -> dict[str, Any]:
    return {
        "record": "message",
        "ts": ts,
        "index": index,
        "role": message.role,
        "parts": [_serialize_part(part) for part in message.parts],
        "meta": message.meta,
    }


class Plugin:
    """Persist resumable session histories and event traces as JSONL ledgers."""

    def __init__(self, path: str = "./sessions") -> None:
        self._dir = Path(path)
        self._persisted: dict[str, int] = {}

    def _session_path(self, session_id: str) -> Path:
        if (
            not session_id
            or "/" in session_id
            or "\\" in session_id
            or ".." in session_id
        ):
            raise ValueError(f"Invalid session_id: {session_id!r}")
        return self._dir / f"{session_id}.jsonl"

    def _append_rows(self, session_id: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        encoded = "".join(
            json.dumps(row, default=_json_default, ensure_ascii=False) + "\n"
            for row in rows
        )
        with self._session_path(session_id).open("a", encoding="utf-8") as fh:
            fh.write(encoded)

    async def load(self, session_id: str) -> list[Message]:
        """Replay a session ledger into its reconstructed Message history."""
        messages: list[Message] = []
        for row in _iter_rows(self._session_path(session_id)):
            record = row.get("record")
            if record == "history_reset":
                messages.clear()
                continue
            if record == "message":
                messages.append(
                    Message(
                        role=row["role"],
                        parts=[_deserialize_part(p) for p in row["parts"]],
                        meta=dict(row.get("meta", {})),
                    )
                )
        self._persisted[session_id] = len(messages)
        return messages

    async def save(self, session_id: str, history: list[Message]) -> None:
        """Incrementally append new messages or emit history_reset on shrinkage."""
        persisted = self._persisted.get(session_id)
        if persisted is None:
            persisted = _count_persisted(self._session_path(session_id))

        now = _utc_now()
        rows: list[dict[str, Any]] = []
        if len(history) < persisted:
            rows.append(
                {
                    "record": "history_reset",
                    "ts": now,
                    "reason": "history_compacted",
                }
            )
            rows.extend(_message_row(idx, msg, now) for idx, msg in enumerate(history))
        elif len(history) > persisted:
            rows.extend(
                _message_row(idx, msg, now)
                for idx, msg in enumerate(history[persisted:], start=persisted)
            )

        self._append_rows(session_id, rows)
        self._persisted[session_id] = len(history)

    async def record(self, session_id: str, event: Event) -> None:
        """Record non-delta lifecycle events and session metadata."""
        if event.type in _DELTA_EVENTS:
            return
        now = _utc_now()
        rows: list[dict[str, Any]] = []
        if event.type == "run_start":
            rows.append(
                {
                    "record": "session_meta",
                    "ts": now,
                    "session_id": event.data.get("session_id", session_id),
                    "provider": event.data.get("provider", ""),
                    "model": event.data.get("model", ""),
                    "workspace": event.data.get("workspace", ""),
                    "parent_session_id": event.data.get("parent_session_id"),
                }
            )
        rows.append(
            {
                "record": "event",
                "ts": now,
                "type": event.type,
                "data": _compact_event_data(event),
            }
        )
        self._append_rows(session_id, rows)

    async def list_sessions(self) -> list[SessionInfo]:
        """List all JSONL sessions sorted newest-first by updated_at."""
        if not self._dir.is_dir():
            return []
        sessions: list[SessionInfo] = []
        for file_path in self._dir.glob("*.jsonl"):
            info = _summarize_session(file_path)
            if info is not None:
                sessions.append(info)
        sessions.sort(key=lambda info: info.updated_at, reverse=True)
        return sessions
