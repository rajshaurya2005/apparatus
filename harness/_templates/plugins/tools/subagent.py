"""Child Harness delegation tool with depth guard, profiles, and store linkage."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

from harness.loader import deep_merge, load_config
from harness.loop import Harness, _MemoryStore
from harness.protocols import Store
from harness.schema import build_tool_schema
from harness.types import RunContext


def _resolve_child_config(
    parent_config: dict[str, Any],
    profile: str | None,
    profiles: dict[str, str | dict[str, Any]],
    workspace: Path,
) -> dict[str, Any]:
    if profile is None:
        return dict(parent_config)
    if profile not in profiles:
        raise ValueError(f"Unknown subagent profile: {profile}")

    spec = profiles[profile]
    if isinstance(spec, str):
        base_dir = Path(parent_config.get("_base_dir") or workspace)
        child_cfg = load_config(base_dir / spec)
        if child_cfg.get("_plugins_dir") is None:
            child_cfg["_plugins_dir"] = parent_config.get("_plugins_dir")
        return child_cfg
    if isinstance(spec, dict):
        return deep_merge(parent_config, spec)
    raise TypeError(f"Invalid subagent profile config for {profile!r}")


def _select_store(ctx: RunContext, *, ephemeral: bool) -> Store | None:
    if ephemeral:
        return _MemoryStore()
    if ctx._store is not None:
        return ctx._store
    return None


class Plugin:
    """Delegate a task to a child Harness instance."""

    def __init__(
        self,
        max_depth: int = 2,
        profiles: dict[str, str | dict[str, Any]] | None = None,
        ephemeral: bool = False,
    ) -> None:
        self.max_depth = max_depth
        self.profiles: dict[str, str | dict[str, Any]] = dict(profiles or {})
        self.ephemeral = ephemeral
        self.schema = build_tool_schema(self.run, name="subagent")

    async def run(
        self,
        task: str,
        profile: str | None = None,
        ctx: RunContext | None = None,
    ) -> str:
        """Delegate a task to a child agent, optionally using a named profile."""
        if ctx is None:
            raise ValueError("subagent tool requires an active RunContext")
        if ctx.depth >= self.max_depth:
            return f"Error: Maximum subagent depth ({self.max_depth}) reached."

        child_cfg = _resolve_child_config(
            ctx.config, profile, self.profiles, ctx.workspace
        )
        child_store = _select_store(ctx, ephemeral=self.ephemeral)
        child_sid = f"{ctx.session_id}__sub_{secrets.token_hex(3)}"

        async with Harness.from_config(
            child_cfg,
            store=child_store,
            workspace=ctx.workspace,
        ) as child:
            result = await child.run(
                task,
                session_id=child_sid,
                depth=ctx.depth + 1,
                parent_session_id=ctx.session_id,
                cancel=ctx.cancel,
            )
        return result.text
