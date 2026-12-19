"""Default in-memory store and async Harness orchestration loop."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.loader import load_config, resolve_plugin, resolve_store_spec
from harness.schema import FunctionTool, validate_args
from harness.types import (
    Deny,
    Event,
    Media,
    Message,
    Response,
    RunContext,
    RunResult,
    SessionInfo,
    StopReason,
    Text,
    ToolCall,
    ToolResult,
    Usage,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

    from harness.protocols import Extension, Hook, Provider, Store, Tool


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _new_session_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def _provider_metadata(
    provider: Provider,
    config: dict[str, Any],
) -> tuple[str, str]:
    provider_cfg = config.get("provider")
    cfg_provider = (
        provider_cfg.get("use", "")
        if isinstance(provider_cfg, dict)
        else (provider_cfg if isinstance(provider_cfg, str) else "")
    )
    cfg_model = provider_cfg.get("model", "") if isinstance(provider_cfg, dict) else ""
    provider_name = str(cfg_provider or type(provider).__qualname__)
    model_name = str(cfg_model or getattr(provider, "model", ""))
    return provider_name, model_name


def _drain_emitted(queue: list[Event]) -> list[Event]:
    if not queue:
        return []
    events = list(queue)
    queue.clear()
    return events


def _normalize_tool_output(raw: Any) -> list[Text | Media]:
    if isinstance(raw, str):
        return [Text(raw)]
    if (
        isinstance(raw, Sequence)
        and not isinstance(raw, (bytes, bytearray))
        and all(isinstance(item, (Text, Media)) for item in raw)
    ):
        return list(raw)
    raise TypeError(
        f"Tool must return str or Sequence[Text | Media], got {type(raw).__name__}"
    )


async def _aclose_if_supported(stream: Any) -> None:
    aclose = getattr(stream, "aclose", None)
    if not callable(aclose):
        return
    res = aclose()
    if inspect.isawaitable(res):
        await res


class _MemoryStore:
    """Ephemeral in-memory Store implementation with zero disk I/O."""

    def __init__(self) -> None:
        self._histories: dict[str, list[Message]] = {}
        self._events: dict[str, list[Event]] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    def _ensure_meta(self, session_id: str, now: str) -> dict[str, Any]:
        entry = self._meta.get(session_id)
        if entry is None:
            entry = {
                "created_at": now,
                "updated_at": now,
                "provider": "",
                "model": "",
                "workspace": "",
                "input_tokens": 0,
                "output_tokens": 0,
                "stop_reason": None,
                "parent_session_id": None,
            }
            self._meta[session_id] = entry
        return entry

    async def load(self, session_id: str) -> list[Message]:
        return list(self._histories.get(session_id, []))

    async def save(self, session_id: str, history: list[Message]) -> None:
        now = _utc_now()
        self._histories[session_id] = list(history)
        entry = self._ensure_meta(session_id, now)
        entry["updated_at"] = now

    async def record(self, session_id: str, event: Event) -> None:
        if event.type in ("text_delta", "thinking_delta"):
            return
        now = _utc_now()
        self._events.setdefault(session_id, []).append(event)
        entry = self._ensure_meta(session_id, now)
        entry["updated_at"] = now
        self._apply_event_meta(entry, event)

    def _apply_event_meta(self, entry: dict[str, Any], event: Event) -> None:
        data = event.data
        if event.type == "run_start":
            entry["provider"] = str(data.get("provider", entry["provider"]))
            entry["model"] = str(data.get("model", entry["model"]))
            entry["workspace"] = str(data.get("workspace", entry["workspace"]))
            if data.get("parent_session_id") is not None:
                entry["parent_session_id"] = data["parent_session_id"]
            return
        if event.type == "after_model":
            resp = data.get("response")
            usage = resp.usage if isinstance(resp, Response) else None
            if usage is not None:
                entry["input_tokens"] += usage.input_tokens
                entry["output_tokens"] += usage.output_tokens
            return
        if event.type == "run_end" and data.get("stop_reason") is not None:
            entry["stop_reason"] = data["stop_reason"]

    async def list_sessions(self) -> list[SessionInfo]:
        infos = [
            SessionInfo(
                session_id=sid,
                created_at=meta["created_at"],
                updated_at=meta["updated_at"],
                provider=meta["provider"],
                model=meta["model"],
                workspace=meta["workspace"],
                message_count=len(self._histories.get(sid, [])),
                usage=Usage(meta["input_tokens"], meta["output_tokens"]),
                stop_reason=meta["stop_reason"],
                parent_session_id=meta["parent_session_id"],
            )
            for sid, meta in self._meta.items()
        ]
        infos.sort(key=lambda info: info.updated_at, reverse=True)
        return infos


class Harness:
    """Async agent orchestration loop over Provider, Tool, Hook, Store, Extension."""

    def __init__(
        self,
        provider: Provider,
        *,
        tools: Sequence[Tool] | None = None,
        hooks: Sequence[Hook] | None = None,
        store: Store | None = None,
        extensions: Sequence[Extension] | None = None,
        system_prompt: str | None = None,
        max_turns: int = 25,
        workspace: Path | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.provider = provider
        self.store: Store = store if store is not None else _MemoryStore()
        self.workspace: Path = workspace if workspace is not None else Path.cwd()
        self.config: dict[str, Any] = dict(config) if config is not None else {}
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self._tools: dict[str, Tool] = {}
        for item in tools or []:
            self.add_tool(item)
        self._hooks: list[Hook] = list(hooks or [])
        self._extensions: list[Extension] = list(extensions or [])
        self._ext_tool_names: list[str] = []
        self._ext_hooks: list[Hook] = []
        self._started = False

    @classmethod
    def from_config(
        cls,
        source: str | Path | dict[str, Any],
        *,
        store: Store | None = None,
        workspace: Path | None = None,
    ) -> Harness:
        """Construct a Harness from a TOML path or loaded config dict."""
        cfg = load_config(source) if isinstance(source, (str, Path)) else dict(source)
        if "provider" not in cfg:
            raise ValueError("Config missing required [provider] section")

        base_dir = Path(cfg.get("_base_dir", Path.cwd()))
        plugins_raw = cfg.get("_plugins_dir")
        plugins_dir = Path(plugins_raw) if plugins_raw is not None else None

        provider = resolve_plugin(cfg["provider"], base_dir, plugins_dir)
        resolved_store = store
        if resolved_store is None and cfg.get("store") is not None:
            store_spec = resolve_store_spec(cfg["store"], base_dir)
            resolved_store = resolve_plugin(store_spec, base_dir, plugins_dir)

        resolved_workspace = workspace
        if resolved_workspace is None:
            ws_cfg = cfg.get("workspace")
            resolved_workspace = (
                (base_dir / ws_cfg).resolve() if ws_cfg is not None else Path.cwd()
            )

        tools: list[Tool] = []
        for entry in cfg.get("tools", []):
            loaded = resolve_plugin(entry, base_dir, plugins_dir)
            if isinstance(loaded, list):
                tools.extend(loaded)
            else:
                tools.append(loaded)

        hooks = [resolve_plugin(e, base_dir, plugins_dir) for e in cfg.get("hooks", [])]
        extensions = [
            resolve_plugin(e, base_dir, plugins_dir) for e in cfg.get("extensions", [])
        ]
        return cls(
            provider,
            tools=tools,
            hooks=hooks,
            store=resolved_store,
            extensions=extensions,
            system_prompt=cfg.get("system_prompt"),
            max_turns=int(cfg.get("max_turns", 25)),
            workspace=resolved_workspace,
            config=cfg,
        )

    def add_tool(self, tool: Tool) -> None:
        """Register a tool; raises ValueError on duplicate tool name."""
        name = tool.schema.name
        if name in self._tools:
            raise ValueError(f"Duplicate tool name: {name}")
        self._tools[name] = tool

    def add_hook(self, hook: Hook) -> None:
        """Append a hook to the lifecycle chain."""
        self._hooks.append(hook)

    def _restore_extensions(self) -> None:
        for name in self._ext_tool_names:
            self._tools.pop(name, None)
        ext_hook_ids = {id(hook) for hook in self._ext_hooks}
        if ext_hook_ids:
            self._hooks = [h for h in self._hooks if id(h) not in ext_hook_ids]
        self._ext_tool_names.clear()
        self._ext_hooks.clear()

    async def _teardown_extensions(self, extensions: Sequence[Extension]) -> None:
        first_err: BaseException | None = None
        for ext in reversed(extensions):
            try:
                await ext.teardown()
            except BaseException as exc:
                if first_err is None:
                    first_err = exc
        if first_err is not None:
            raise first_err

    async def start(self) -> None:
        """Start all extensions sequentially (idempotent)."""
        if self._started:
            return
        pre_tools = set(self._tools)
        pre_hook_count = len(self._hooks)
        started: list[Extension] = []
        try:
            for ext in self._extensions:
                await ext.setup(self)
                started.append(ext)
        except BaseException:
            self._ext_tool_names = [n for n in self._tools if n not in pre_tools]
            self._ext_hooks = self._hooks[pre_hook_count:]
            self._restore_extensions()
            await self._teardown_extensions(started)
            raise
        self._ext_tool_names = [n for n in self._tools if n not in pre_tools]
        self._ext_hooks = self._hooks[pre_hook_count:]
        self._started = True

    async def close(self) -> None:
        """Tear down all extensions in reverse registration order."""
        if not self._started:
            return
        self._started = False
        try:
            await self._teardown_extensions(self._extensions)
        finally:
            self._restore_extensions()

    async def __aenter__(self) -> Harness:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _dispatch_hooks(self, event: Event, ctx: RunContext) -> Event | Deny:
        current = event
        for hook in self._hooks:
            outcome = await hook.on(current, ctx)
            if isinstance(outcome, Deny):
                return outcome
            if isinstance(outcome, Event):
                current = outcome
        return current

    async def _dispatch_modify(self, event: Event, ctx: RunContext) -> Event:
        current = event
        for hook in self._hooks:
            outcome = await hook.on(current, ctx)
            if isinstance(outcome, Event):
                current = outcome
        return current

    async def _dispatch_observe(self, event: Event, ctx: RunContext) -> None:
        for hook in self._hooks:
            await hook.on(event, ctx)

    async def _exec_tool(self, call: ToolCall, ctx: RunContext) -> ToolResult:
        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult(
                call.id, [Text(f"Error: Unknown tool '{call.name}'")], is_error=True
            )
        try:
            if isinstance(tool, FunctionTool):
                validated = validate_args(tool._fn, call.args)
                if tool.accepts_ctx:
                    validated["ctx"] = ctx
                raw: Any = await tool.run(**validated)
            else:
                run_fn: Any = tool.run
                validated = validate_args(run_fn, call.args)
                if "ctx" in inspect.signature(run_fn).parameters:
                    validated["ctx"] = ctx
                raw = (
                    await run_fn(**validated)
                    if inspect.iscoroutinefunction(run_fn)
                    else await asyncio.to_thread(run_fn, **validated)
                )
            content = _normalize_tool_output(raw)
        except Exception as exc:
            return ToolResult(call.id, [Text(f"Error: {exc}")], is_error=True)

        return ToolResult(call.id, content, is_error=False)

    async def _run_single_tool(
        self,
        call: ToolCall,
        turn: int,
        ctx: RunContext,
    ) -> tuple[ToolResult, Event]:
        bt_outcome = await self._dispatch_hooks(
            Event("before_tool", {"call": call}), ctx
        )
        if isinstance(bt_outcome, Deny):
            denied_event = Event(
                "before_tool",
                {"call": call, "denied": True, "reason": bt_outcome.reason},
            )
            await self.store.record(ctx.session_id, denied_event)
            result = ToolResult(
                call.id, [Text(f"Denied: {bt_outcome.reason}")], is_error=True
            )
            return result, denied_event

        effective_call: ToolCall = bt_outcome.data["call"]
        started_at = time.monotonic()
        result = await self._exec_tool(effective_call, ctx)
        duration_ms = round((time.monotonic() - started_at) * 1000, 2)

        at_event = Event(
            "after_tool",
            {
                "turn": turn,
                "call": effective_call,
                "result": result,
                "duration_ms": duration_ms,
            },
        )
        final_event = await self._dispatch_modify(at_event, ctx)
        final_result: ToolResult = final_event.data["result"]
        return final_result, final_event

    async def _run_tools(
        self,
        calls: list[ToolCall],
        turn: int,
        ctx: RunContext,
    ) -> list[Event]:
        outcomes = await asyncio.gather(
            *(self._run_single_tool(call, turn, ctx) for call in calls)
        )
        results = [res for res, _ in outcomes]
        ctx.history.append(
            Message(
                role="tool",
                parts=list(results),
                meta={"ts": _utc_now(), "turn": turn},
            )
        )
        await self.store.save(ctx.session_id, ctx.history)

        events: list[Event] = []
        for _, ev in outcomes:
            if ev.type == "after_tool":
                await self.store.record(ctx.session_id, ev)
            events.append(ev)
        return events

    async def _emit_error(self, turn: int, reason: str, ctx: RunContext) -> Event:
        err_event = Event("error", {"turn": turn, "reason": reason})
        await self._dispatch_observe(err_event, ctx)
        await self.store.record(ctx.session_id, err_event)
        return err_event

    async def _iter_provider(
        self,
        messages: list[Message],
        ctx: RunContext,
        holder: list[Response],
    ) -> AsyncGenerator[Event, None]:
        schemas = [t.schema for t in self._tools.values()]
        stream = self.provider.stream(messages, schemas)
        try:
            async for item in stream:
                if isinstance(item, Response):
                    holder.append(item)
                    continue
                if ctx.cancel.is_set():
                    return
                yield item
        finally:
            await _aclose_if_supported(stream)

    async def _stream_model(
        self,
        messages: list[Message],
        turn: int,
        ctx: RunContext,
        holder: list[Response],
    ) -> AsyncIterator[Event]:
        try:
            async with contextlib.aclosing(
                self._iter_provider(messages, ctx, holder)
            ) as events:
                async for event in events:
                    yield event
        except Exception as exc:
            yield await self._emit_error(turn, str(exc), ctx)
            raise

    async def _record_assistant(
        self,
        response: Response,
        turn: int,
        duration_ms: float,
        ctx: RunContext,
        state: dict[str, Any],
    ) -> Event:
        msg = response.message
        msg.meta["ts"] = _utc_now()
        msg.meta["turn"] = turn
        if response.usage is not None:
            state["in_tokens"] += response.usage.input_tokens
            state["out_tokens"] += response.usage.output_tokens
            msg.meta["usage"] = {
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            }
        if response.stop_reason is not None:
            msg.meta["stop_reason"] = response.stop_reason

        ctx.history.append(msg)
        await self.store.save(ctx.session_id, ctx.history)
        am_event = Event(
            "after_model",
            {"turn": turn, "response": response, "duration_ms": duration_ms},
        )
        await self._dispatch_observe(am_event, ctx)
        await self.store.record(ctx.session_id, am_event)
        return am_event

    async def _run_turn(
        self,
        turn: int,
        ctx: RunContext,
        emitted: list[Event],
        state: dict[str, Any],
    ) -> AsyncIterator[Event]:
        bm_outcome = await self._dispatch_hooks(
            Event("before_model", {"turn": turn, "messages": list(ctx.history)}), ctx
        )
        for ev in _drain_emitted(emitted):
            yield ev
        if isinstance(bm_outcome, Deny):
            yield await self._emit_error(turn, bm_outcome.reason, ctx)
            state["stop_reason"] = "denied"
            state["done"] = True
            return

        yield bm_outcome
        holder: list[Response] = []
        started_at = time.monotonic()
        async for delta in self._stream_model(
            bm_outcome.data["messages"], turn, ctx, holder
        ):
            yield delta

        if not holder:
            if ctx.cancel.is_set():
                state["stop_reason"] = "cancelled"
                state["done"] = True
                return
            err = RuntimeError("Provider stream ended without yielding a Response")
            yield await self._emit_error(turn, str(err), ctx)
            raise err

        response = holder[-1]
        duration_ms = round((time.monotonic() - started_at) * 1000, 2)
        yield await self._record_assistant(response, turn, duration_ms, ctx, state)
        for ev in _drain_emitted(emitted):
            yield ev

        calls = [p for p in response.message.parts if isinstance(p, ToolCall)]
        if not calls or ctx.cancel.is_set():
            state["stop_reason"] = "cancelled" if ctx.cancel.is_set() else "completed"
            state["done"] = True
            return

        for ev in await self._run_tools(calls, turn, ctx):
            yield ev
        for ev in _drain_emitted(emitted):
            yield ev

    async def _init_run(
        self,
        prompt: str,
        *,
        session_id: str | None,
        depth: int,
        parent_session_id: str | None,
        cancel: asyncio.Event | None,
        emitted: list[Event],
    ) -> tuple[RunContext, Event]:
        sid = session_id if session_id is not None else _new_session_id()
        history = await self.store.load(sid)
        if not history and self.system_prompt:
            history.append(
                Message(
                    role="system",
                    parts=[Text(self.system_prompt)],
                    meta={"ts": _utc_now()},
                )
            )
        ctx = RunContext(
            session_id=sid,
            turn=0,
            depth=depth,
            workspace=self.workspace,
            config=self.config,
            history=history,
            cancel=cancel if cancel is not None else asyncio.Event(),
            parent_session_id=parent_session_id,
            _emit=emitted.append,
            _store=self.store,
        )
        history.append(
            Message(role="user", parts=[Text(prompt)], meta={"ts": _utc_now()})
        )
        await self.store.save(sid, history)
        provider_name, model_name = _provider_metadata(self.provider, self.config)
        start_event = Event(
            "run_start",
            {
                "session_id": sid,
                "parent_session_id": parent_session_id,
                "provider": provider_name,
                "model": model_name,
                "workspace": str(self.workspace),
            },
        )
        await self._dispatch_observe(start_event, ctx)
        await self.store.record(sid, start_event)
        return ctx, start_event

    async def _finalize_run(
        self,
        ctx: RunContext,
        state: dict[str, Any],
        *,
        auto_started: bool,
    ) -> Event:
        try:
            await self.store.save(ctx.session_id, ctx.history)
            end_event = Event(
                "run_end",
                {
                    "session_id": ctx.session_id,
                    "history": ctx.history,
                    "stop_reason": state["stop_reason"],
                    "usage": Usage(state["in_tokens"], state["out_tokens"]),
                    "turns": state["turns"],
                },
            )
            await self._dispatch_observe(end_event, ctx)
            await self.store.record(ctx.session_id, end_event)
            return end_event
        finally:
            if auto_started:
                await self.close()

    async def _run_turns(
        self,
        ctx: RunContext,
        emitted: list[Event],
        state: dict[str, Any],
    ) -> AsyncIterator[Event]:
        for turn in range(1, self.max_turns + 1):
            if ctx.cancel.is_set():
                state["stop_reason"] = "cancelled"
                return
            ctx.turn = turn
            state["turns"] = turn
            async for ev in self._run_turn(turn, ctx, emitted, state):
                yield ev
            if state["done"]:
                return

        state["stop_reason"] = "cancelled" if ctx.cancel.is_set() else "max_turns"

    async def stream(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        depth: int = 0,
        parent_session_id: str | None = None,
        cancel: asyncio.Event | None = None,
    ) -> AsyncIterator[Event]:
        """Stream lifecycle and model delta events for a single prompt run."""
        auto_started = not self._started
        if auto_started:
            await self.start()

        emitted: list[Event] = []
        state: dict[str, Any] = {
            "stop_reason": None,
            "in_tokens": 0,
            "out_tokens": 0,
            "turns": 0,
            "done": False,
        }
        ctx: RunContext | None = None
        end_event: Event | None = None
        finished_cleanly = False
        try:
            ctx, start_event = await self._init_run(
                prompt,
                session_id=session_id,
                depth=depth,
                parent_session_id=parent_session_id,
                cancel=cancel,
                emitted=emitted,
            )
            yield start_event
            for ev in _drain_emitted(emitted):
                yield ev
            async for ev in self._run_turns(ctx, emitted, state):
                yield ev
            finished_cleanly = True
        finally:
            if ctx is not None:
                end_event = await self._finalize_run(
                    ctx, state, auto_started=auto_started
                )
            elif auto_started:
                await self.close()

        if finished_cleanly and end_event is not None:
            for ev in _drain_emitted(emitted):
                yield ev
            yield end_event

    async def run(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        depth: int = 0,
        parent_session_id: str | None = None,
        cancel: asyncio.Event | None = None,
    ) -> RunResult:
        """Execute a prompt run to completion and return the assembled RunResult."""
        last_text = ""
        messages: list[Message] = []
        usage = Usage()
        stop_reason: StopReason = "completed"
        sid = session_id or ""

        async for event in self.stream(
            prompt,
            session_id=session_id,
            depth=depth,
            parent_session_id=parent_session_id,
            cancel=cancel,
        ):
            if event.type == "after_model":
                response: Response = event.data["response"]
                last_text = response.message.text
            elif event.type == "run_end":
                sid = event.data["session_id"]
                messages = event.data["history"]
                usage = event.data["usage"]
                stop_reason = event.data["stop_reason"]

        return RunResult(
            text=last_text,
            messages=messages,
            usage=usage,
            stop_reason=stop_reason,
            session_id=sid,
        )

    def run_sync(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        depth: int = 0,
        parent_session_id: str | None = None,
        cancel: asyncio.Event | None = None,
    ) -> RunResult:
        """Synchronously run a prompt via asyncio.run."""
        return asyncio.run(
            self.run(
                prompt,
                session_id=session_id,
                depth=depth,
                parent_session_id=parent_session_id,
                cancel=cancel,
            )
        )
