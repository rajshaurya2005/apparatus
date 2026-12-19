"""Thin terminal CLI entrypoint for running agents, sessions, and plugins."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import re
import signal
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.loader import deep_merge, resolve_plugin
from harness.loop import Harness, _MemoryStore
from harness.workspace import (
    VALID_SLOTS,
    add_plugin,
    init_workspace,
    list_plugins,
    prune_plugins,
    remove_plugin,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from harness.protocols import Store

_SUBCOMMANDS = frozenset({"sessions", "init", "plugin"})
_LEADING_VALUE_OPTS = frozenset({"-c", "--config", "-w", "--workspace"})
_LEADING_PREFIXES = ("--config=", "--workspace=")
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _extract_subcommand(argv: Sequence[str]) -> tuple[str | None, list[str]]:
    leading: list[str] = []
    idx = 0
    while idx < len(argv):
        token = argv[idx]
        if token in _LEADING_VALUE_OPTS:
            leading.append(token)
            if idx + 1 < len(argv):
                leading.append(argv[idx + 1])
                idx += 2
                continue
            idx += 1
            continue
        if token.startswith(_LEADING_PREFIXES):
            leading.append(token)
            idx += 1
            continue
        if token.startswith("-"):
            return None, list(argv)
        if token in _SUBCOMMANDS:
            return token, leading + list(argv[idx + 1 :])
        return None, list(argv)
    return None, list(argv)


def _format_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines) + "\n"


def _expand_store_env(value: Any) -> Any:
    if isinstance(value, str):

        def _replace(match: re.Match[str]) -> str:
            name = match.group(1)
            val = os.environ.get(name)
            if val is None:
                raise ValueError(f"Environment variable not set: {name}")
            return val

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, dict):
        return {k: _expand_store_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_store_env(item) for item in value]
    return value


def _load_raw_toml_tree(path: Path, seen: frozenset[Path]) -> dict[str, Any]:
    resolved = path.resolve()
    if resolved in seen:
        raise ValueError(f"Config extends cycle detected: {resolved}")
    parsed = tomllib.loads(resolved.read_text(encoding="utf-8"))
    extends = parsed.pop("extends", None)
    if extends is None:
        return parsed
    if not isinstance(extends, str):
        raise ValueError(f"Config 'extends' must be a string path in {resolved}")
    parent = _load_raw_toml_tree(resolved.parent / extends, seen | {resolved})
    return deep_merge(parent, parsed)


def _find_plugins_dir(base_dir: Path, explicit: Any) -> Path | None:
    if isinstance(explicit, str) and explicit:
        return (base_dir / explicit).resolve()
    for directory in (base_dir, *base_dir.parents):
        candidate = directory / "plugins"
        if candidate.is_dir():
            return candidate
    return None


def _load_store(config_path: Path) -> Store:
    cfg = _load_raw_toml_tree(config_path, frozenset())
    store_spec = cfg.get("store")
    if store_spec is None:
        return _MemoryStore()
    base_dir = config_path.resolve().parent
    plugins_dir = _find_plugins_dir(base_dir, cfg.get("plugins_dir"))
    expanded = _expand_store_env(store_spec)
    return resolve_plugin(expanded, base_dir, plugins_dir)


def _resolve_workspace_and_config(
    config_arg: str | None,
    workspace_arg: str | None,
) -> tuple[Path, Path]:
    if workspace_arg is not None:
        workspace = Path(workspace_arg).resolve()
        config_path = (
            Path(config_arg).resolve()
            if config_arg is not None
            else workspace / "agent.toml"
        )
        return workspace, config_path
    if config_arg is not None:
        config_path = Path(config_arg).resolve()
        return config_path.parent, config_path
    workspace = Path.cwd().resolve()
    return workspace, workspace / "agent.toml"


@contextlib.contextmanager
def _signal_cancel_scope(cancel: asyncio.Event) -> Generator[None, None, None]:
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, cancel.set)
            installed.append(sig)
    try:
        yield
    finally:
        for sig in installed:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)


def _emit_chunk(text: str, state: dict[str, Any]) -> None:
    if not text:
        return
    sys.stdout.write(text)
    sys.stdout.flush()
    state["wrote"] = True
    state["last_char"] = text[-1]


def _raise_keyboard_interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


@contextlib.contextmanager
def _idle_interrupt_scope() -> Generator[None, None, None]:
    previous: list[tuple[signal.Signals, Any]] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(ValueError, OSError):
            prev = signal.signal(sig, _raise_keyboard_interrupt)
            previous.append((sig, prev))
    try:
        yield
    finally:
        for sig, prev in previous:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, prev)


def _read_idle_prompt() -> str | None:
    with _idle_interrupt_scope():
        try:
            sys.stdout.write("> ")
            sys.stdout.flush()
            line = sys.stdin.readline()
        except KeyboardInterrupt:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return None
    return line if line else None


def _handle_stream_event(event: Any, state: dict[str, Any]) -> None:
    if event.type == "run_start":
        state["session_id"] = str(event.data["session_id"])
    elif event.type == "before_model":
        state["turn_delta"] = False
    elif event.type == "text_delta":
        chunk = str(event.data.get("text", ""))
        if chunk:
            state["turn_delta"] = True
            _emit_chunk(chunk, state)
    elif event.type == "after_model" and not state["turn_delta"]:
        resp = event.data.get("response")
        _emit_chunk(resp.message.text if resp is not None else "", state)
    elif event.type == "error":
        sys.stderr.write(f"Error: {event.data.get('reason', '')}\n")
        sys.stderr.flush()


async def _stream_turn(
    harness: Harness,
    prompt: str,
    *,
    session_id: str | None,
    cancel: asyncio.Event,
    show_session: bool,
) -> str | None:
    state: dict[str, Any] = {
        "session_id": session_id,
        "wrote": False,
        "last_char": "",
        "turn_delta": False,
    }
    with _signal_cancel_scope(cancel):
        async for event in harness.stream(prompt, session_id=session_id, cancel=cancel):
            _handle_stream_event(event, state)

    if state["wrote"] and state["last_char"] != "\n":
        sys.stdout.write("\n")
    active_session: str | None = state["session_id"]
    if show_session and active_session:
        sys.stdout.write(f"[session: {active_session}]\n")
    sys.stdout.flush()
    return active_session


async def _resolve_session_and_prompt(
    harness: Harness,
    args: argparse.Namespace,
) -> tuple[str | None, str | None, bool]:
    if args.session is not None and args.resume is not None:
        raise ValueError("Cannot combine --session and --resume")
    if args.resume is None:
        return args.session, args.prompt, args.session is None

    if args.resume == "":
        sessions = await harness.store.list_sessions()
        if not sessions:
            raise ValueError("No stored sessions to resume")
        return sessions[0].session_id, args.prompt, False

    if args.prompt is not None or args.chat:
        return args.resume, args.prompt, False

    sessions = await harness.store.list_sessions()
    if any(info.session_id == args.resume for info in sessions):
        return args.resume, None, False
    if not sessions:
        raise ValueError("No stored sessions to resume")
    return sessions[0].session_id, args.resume, False


async def _run_chat(
    harness: Harness,
    *,
    initial_prompt: str | None,
    session_id: str | None,
    cancel: asyncio.Event,
) -> None:
    active_session = session_id
    if initial_prompt is not None:
        active_session = await _stream_turn(
            harness,
            initial_prompt,
            session_id=active_session,
            cancel=cancel,
            show_session=active_session is None,
        )
    while not cancel.is_set():
        line = _read_idle_prompt()
        if line is None:
            break
        prompt = line.strip()
        if not prompt:
            continue
        if prompt in ("/exit", "/quit"):
            break
        active_session = await _stream_turn(
            harness,
            prompt,
            session_id=active_session,
            cancel=cancel,
            show_session=active_session is None,
        )


async def _execute_run(harness: Harness, args: argparse.Namespace) -> None:
    session_id, prompt, show_session = await _resolve_session_and_prompt(harness, args)
    if not args.chat and prompt is None:
        raise ValueError("Prompt required (or pass --chat for interactive mode)")

    cancel = asyncio.Event()
    async with harness:
        if args.chat:
            await _run_chat(
                harness,
                initial_prompt=prompt,
                session_id=session_id,
                cancel=cancel,
            )
        elif prompt is not None:
            await _stream_turn(
                harness,
                prompt,
                session_id=session_id,
                cancel=cancel,
                show_session=show_session,
            )


def _build_run_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harness",
        description="Run an agent prompt, interactive chat, or workspace subcommand.",
        epilog="Subcommands: sessions | init | plugin {list,add,rm,prune}",
    )
    parser.add_argument("-c", "--config", default="agent.toml", help="TOML config path")
    parser.add_argument("-s", "--session", default=None, help="Explicit session ID")
    parser.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="ID",
        help="Resume latest stored session or explicit session ID",
    )
    parser.add_argument("--chat", action="store_true", help="Start interactive REPL")
    parser.add_argument("-w", "--workspace", default=None, help="Workspace override")
    parser.add_argument("prompt", nargs="?", default=None, help="Prompt text")
    return parser


def _cmd_run(argv: Sequence[str]) -> int:
    args = _build_run_parser().parse_args(argv)
    if args.session is not None and args.resume is not None:
        raise ValueError("Cannot combine --session and --resume")
    if not args.chat and args.resume is None and args.prompt is None:
        raise ValueError("Prompt required (or pass --chat for interactive mode)")
    workspace = Path(args.workspace).resolve() if args.workspace is not None else None
    harness = Harness.from_config(args.config, workspace=workspace)
    asyncio.run(_execute_run(harness, args))
    return 0


def _cmd_sessions(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="harness sessions")
    parser.add_argument("-c", "--config", default=None, help="TOML config path")
    parser.add_argument("-w", "--workspace", default=None, help="Workspace path")
    args = parser.parse_args(argv)
    _, config_path = _resolve_workspace_and_config(args.config, args.workspace)
    store = _load_store(config_path)
    sessions = asyncio.run(store.list_sessions())
    if not sessions:
        sys.stdout.write("No sessions found.\n")
        return 0

    headers = (
        "session_id",
        "updated_at",
        "model",
        "messages",
        "tokens",
        "stop_reason",
        "parent",
    )
    rows = [
        (
            info.session_id,
            info.updated_at,
            info.model or "-",
            str(info.message_count),
            str(info.usage.input_tokens + info.usage.output_tokens),
            info.stop_reason or "-",
            info.parent_session_id or "-",
        )
        for info in sessions
    ]
    sys.stdout.write(_format_table(headers, rows))
    return 0


def _cmd_init(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="harness init")
    parser.add_argument("-c", "--config", default=None, help=argparse.SUPPRESS)
    parser.add_argument("-w", "--workspace", default=None, help="Target directory")
    parser.add_argument("--force", action="store_true", help="Overwrite existing files")
    parser.add_argument("path", nargs="?", default=None, help="Target directory")
    args = parser.parse_args(argv)
    target_raw = args.path or args.workspace
    target = Path(target_raw) if target_raw is not None else None
    result = init_workspace(target, force=args.force)
    sys.stdout.write(
        f"Initialized workspace at {result.lock_path.parent} "
        f"({len(result.created)} created, {len(result.skipped)} skipped).\n"
    )
    return 0


def _add_common_plugin_opts(
    parser: argparse.ArgumentParser,
    *,
    suppress_defaults: bool = False,
) -> None:
    default = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument("-c", "--config", default=default, help="TOML config path")
    parser.add_argument("-w", "--workspace", default=default, help="Workspace path")


def _build_plugin_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harness plugin")
    _add_common_plugin_opts(parser)
    sub = parser.add_subparsers(dest="action", required=True)

    p_list = sub.add_parser("list", help="List installed workspace plugins")
    _add_common_plugin_opts(p_list, suppress_defaults=True)

    p_add = sub.add_parser("add", help="Install a starter, local, or git plugin")
    _add_common_plugin_opts(p_add, suppress_defaults=True)
    p_add.add_argument("src", help="Starter name, local path, or git URL")
    p_add.add_argument("--slot", choices=VALID_SLOTS, default=None, help="Plugin slot")
    p_add.add_argument("--force", action="store_true", help="Overwrite existing plugin")

    p_rm = sub.add_parser("rm", help="Remove a plugin from workspace and config")
    _add_common_plugin_opts(p_rm, suppress_defaults=True)
    p_rm.add_argument("target", help="Plugin ID (<slot>.<name>)")
    p_rm.add_argument("--force", action="store_true", help="Allow removing provider")

    p_prune = sub.add_parser("prune", help="Delete unused locked plugins")
    _add_common_plugin_opts(p_prune, suppress_defaults=True)
    return parser


def _cmd_plugin_list(workspace: Path, config_path: Path) -> int:
    records = list_plugins(workspace, config_path=config_path)
    if not records:
        sys.stdout.write("No plugins installed.\n")
        return 0
    headers = ("plugin", "shape", "origin", "active_in", "deps")
    rows = [
        (
            rec.id,
            rec.shape,
            rec.origin,
            ",".join(rec.active_in) or "-",
            ",".join(rec.deps) or "-",
        )
        for rec in records
    ]
    sys.stdout.write(_format_table(headers, rows))
    return 0


def _cmd_plugin(argv: Sequence[str]) -> int:
    args = _build_plugin_parser().parse_args(argv)
    workspace, config_path = _resolve_workspace_and_config(args.config, args.workspace)

    if args.action == "list":
        return _cmd_plugin_list(workspace, config_path)
    if args.action == "add":
        res = add_plugin(
            args.src,
            workspace,
            slot=args.slot,
            config_path=config_path,
            force=args.force,
        )
        sys.stdout.write(f"Added {res.plugin_id} -> {res.path}\n")
        if res.deps:
            sys.stdout.write(f"Declared dependencies: {', '.join(res.deps)}\n")
        return 0
    if args.action == "rm":
        res = remove_plugin(
            args.target,
            workspace,
            force=args.force,
            config_path=config_path,
        )
        sys.stdout.write(f"Removed {res.plugin_id}\n")
        if res.orphaned_deps:
            sys.stdout.write(f"Orphaned dependencies: {', '.join(res.orphaned_deps)}\n")
        return 0

    res = prune_plugins(workspace, config_path=config_path)
    if not res.removed:
        sys.stdout.write("Nothing to prune.\n")
        return 0
    sys.stdout.write(f"Pruned: {', '.join(res.removed)}\n")
    if res.orphaned_deps:
        sys.stdout.write(f"Orphaned dependencies: {', '.join(res.orphaned_deps)}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the harness CLI and return a process exit code."""
    raw = list(sys.argv[1:] if argv is None else argv)
    subcmd, sub_argv = _extract_subcommand(raw)
    try:
        if subcmd == "sessions":
            return _cmd_sessions(sub_argv)
        if subcmd == "init":
            return _cmd_init(sub_argv)
        if subcmd == "plugin":
            return _cmd_plugin(sub_argv)
        return _cmd_run(sub_argv)
    except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as e:
        sys.stderr.write(f"Error: {e}\n")
        return 1
