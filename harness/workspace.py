"""Workspace scaffolding and copy-in plugin lifecycle management."""

from __future__ import annotations

import importlib.resources
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from importlib.resources.abc import Traversable

VALID_SLOTS = ("providers", "tools", "hooks", "stores", "extensions")
_SLOT_CONFIG_KEYS = {
    "providers": "provider",
    "tools": "tools",
    "hooks": "hooks",
    "stores": "store",
    "extensions": "extensions",
}
_SINGLE_SLOTS = frozenset({"providers", "stores"})
_LOCK_FILENAME = "plugins.lock.json"
_PEP723_RE = re.compile(r"(?m)^# /// script\s*$\n((?:^#(?: .*)?\n)*)^# ///\s*$")
_GIT_PREFIXES = ("http://", "https://", "git@", "ssh://", "git://", "file://")
_SKIP_NAMES = frozenset({"__pycache__", ".DS_Store", ".git"})


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """Metadata for a single installed workspace plugin."""

    id: str
    slot: str
    name: str
    shape: Literal["file", "dir"]
    origin: str
    path: str
    active_in: tuple[str, ...]
    deps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InitResult:
    """Outcome of scaffolding a starter workspace."""

    created: tuple[str, ...]
    skipped: tuple[str, ...]
    lock_path: Path


@dataclass(frozen=True, slots=True)
class AddResult:
    """Outcome of installing a plugin into a workspace."""

    plugin_id: str
    path: Path
    deps: tuple[str, ...]
    config_updated: bool


@dataclass(frozen=True, slots=True)
class RemoveResult:
    """Outcome of removing a plugin from a workspace."""

    plugin_id: str
    removed_path: Path
    orphaned_deps: tuple[str, ...]
    config_updated: bool


@dataclass(frozen=True, slots=True)
class PruneResult:
    """Outcome of pruning unused locked plugins."""

    removed: tuple[str, ...]
    orphaned_deps: tuple[str, ...]


def _templates_root() -> Traversable:
    return importlib.resources.files("harness").joinpath("_templates")


def _read_lock(workspace: Path) -> dict[str, dict[str, Any]]:
    lock_path = workspace / _LOCK_FILENAME
    if not lock_path.is_file():
        return {}
    raw = json.loads(lock_path.read_text(encoding="utf-8"))
    plugins = raw.get("plugins") if isinstance(raw, dict) else None
    if not isinstance(plugins, dict):
        raise ValueError(f"Invalid lockfile structure in {lock_path}")
    return {str(k): dict(v) for k, v in plugins.items() if isinstance(v, dict)}


def _write_lock(workspace: Path, plugins: dict[str, dict[str, Any]]) -> Path:
    lock_path = workspace / _LOCK_FILENAME
    payload = {"version": 1, "plugins": dict(sorted(plugins.items()))}
    lock_path.write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return lock_path


def _read_deps_from_text(text: str) -> tuple[str, ...]:
    match = _PEP723_RE.search(text)
    if match is None:
        return ()
    lines = [
        line[2:] if line.startswith("# ") else line[1:]
        for line in match.group(1).splitlines()
    ]
    meta = tomllib.loads("\n".join(lines))
    deps = meta.get("dependencies", [])
    return tuple(d for d in deps if isinstance(d, str))


def _read_plugin_toml(directory: Path) -> dict[str, Any]:
    meta_file = directory / "plugin.toml"
    if not meta_file.is_file():
        return {}
    return tomllib.loads(meta_file.read_text(encoding="utf-8"))


def _read_deps(path: Path) -> tuple[str, ...]:
    if path.is_dir():
        deps = _read_plugin_toml(path).get("dependencies", [])
        return tuple(d for d in deps if isinstance(d, str))
    if path.is_file() and path.suffix == ".py":
        return _read_deps_from_text(path.read_text(encoding="utf-8"))
    return ()


def _normalize_ref(raw: Any) -> str | None:
    if isinstance(raw, str) and raw:
        return raw.partition(":")[0]
    if isinstance(raw, dict):
        use = raw.get("use")
        if isinstance(use, str) and use:
            return use.partition(":")[0]
    return None


def _extract_refs_from_table(data: dict[str, Any], refs: set[str]) -> None:
    for key in ("provider", "store"):
        ref = _normalize_ref(data.get(key))
        if ref is not None:
            refs.add(ref)
    for key in ("tools", "hooks", "extensions"):
        entries = data.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            ref = _normalize_ref(entry)
            if ref is not None:
                refs.add(ref)
            if isinstance(entry, dict) and isinstance(entry.get("profiles"), dict):
                _extract_profile_refs(entry["profiles"], refs)


def _extract_profile_refs(profiles: dict[str, Any], refs: set[str]) -> None:
    for profile in profiles.values():
        if isinstance(profile, dict):
            _extract_refs_from_table(profile, refs)


def _config_files(workspace: Path, config_path: Path | None) -> list[Path]:
    primary = config_path if config_path is not None else workspace / "agent.toml"
    files: list[Path] = []
    if primary.is_file():
        files.append(primary)
    agents_dir = workspace / "agents"
    if agents_dir.is_dir():
        for candidate in sorted(agents_dir.glob("*.toml")):
            if candidate.resolve() != primary.resolve():
                files.append(candidate)
    return files


def _collect_active_refs(
    workspace: Path,
    config_path: Path | None = None,
) -> dict[str, list[str]]:
    resolved_ws = workspace.resolve()
    active: dict[str, list[str]] = {}
    for cfg_file in _config_files(workspace, config_path):
        parsed = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
        refs: set[str] = set()
        _extract_refs_from_table(parsed, refs)
        try:
            label = cfg_file.resolve().relative_to(resolved_ws).as_posix()
        except ValueError:
            label = cfg_file.name
        for ref in sorted(refs):
            active.setdefault(ref, []).append(label)
    return active


def _skip_toml_string(text: str, pos: int) -> int:
    quote = text[pos]
    triple = quote * 3
    if text.startswith(triple, pos):
        end = text.find(triple, pos + 3)
        return end + 3 if end != -1 else len(text)
    idx = pos + 1
    while idx < len(text):
        char = text[idx]
        if quote == '"' and char == "\\":
            idx += 2
            continue
        if char == quote:
            return idx + 1
        idx += 1
    return len(text)


def _skip_toml_non_code(text: str, pos: int) -> int:
    char = text[pos]
    if char in ('"', "'"):
        return _skip_toml_string(text, pos)
    if char == "#":
        nl = text.find("\n", pos)
        return nl + 1 if nl != -1 else len(text)
    return pos + 1


def _find_root_end(text: str) -> int:
    idx = 0
    at_line_start = True
    while idx < len(text):
        char = text[idx]
        if at_line_start and char in (" ", "\t"):
            idx += 1
            continue
        if at_line_start and char == "[":
            return idx
        next_idx = _skip_toml_non_code(text, idx)
        at_line_start = "\n" in text[idx:next_idx]
        idx = next_idx
    return len(text)


def _find_array_open(text: str, key: str) -> int | None:
    root_text = text[: _find_root_end(text)]
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=[ \t]*\[")
    match = pattern.search(root_text)
    return match.end() - 1 if match is not None else None


def _trim_toml_item(text: str, start: int, end: int) -> tuple[int, int] | None:
    idx = start
    while idx < end:
        char = text[idx]
        if char in (" ", "\t", "\r", "\n"):
            idx += 1
            continue
        if char == "#":
            nl = text.find("\n", idx, end)
            idx = nl + 1 if nl != -1 else end
            continue
        break
    if idx >= end:
        return None
    right = end
    while right > idx and text[right - 1] in (" ", "\t", "\r", "\n"):
        right -= 1
    return idx, right


def _append_trimmed_span(
    text: str,
    start: int,
    end: int,
    spans: list[tuple[int, int]],
) -> None:
    trimmed = _trim_toml_item(text, start, end)
    if trimmed is not None:
        spans.append(trimmed)


def _scan_array_spans(text: str, open_idx: int) -> tuple[int, list[tuple[int, int]]]:
    depth = 1
    idx = open_idx + 1
    item_start = idx
    spans: list[tuple[int, int]] = []
    while idx < len(text):
        char = text[idx]
        if char in ('"', "'", "#"):
            idx = _skip_toml_non_code(text, idx)
            continue
        if char in ("[", "{"):
            depth += 1
        elif char in ("]", "}"):
            depth -= 1
            if depth == 0:
                _append_trimmed_span(text, item_start, idx, spans)
                return idx, spans
        elif char == "," and depth == 1:
            _append_trimmed_span(text, item_start, idx, spans)
            item_start = idx + 1
        idx += 1
    raise ValueError("Unterminated TOML array")


def _array_item_target(item_text: str) -> str | None:
    parsed = tomllib.loads(f"x = [{item_text}]")
    items = parsed.get("x")
    if not items:
        return None
    return _normalize_ref(items[0])


def _append_array_entry(text: str, key: str, plugin_id: str) -> str:
    open_idx = _find_array_open(text, key)
    if open_idx is None:
        insert_at = _find_root_end(text)
        prefix = text[:insert_at]
        suffix = text[insert_at:]
        sep = "\n" if prefix and not prefix.endswith("\n") else ""
        tail = "\n" if suffix and not suffix.startswith("\n") else ""
        block = f'{sep}{key} = [\n  "{plugin_id}",\n]\n'
        return f"{prefix}{block}{tail}{suffix}"

    close_idx, spans = _scan_array_spans(text, open_idx)
    if any(_array_item_target(text[s:e]) == plugin_id for s, e in spans):
        return text

    if not spans:
        return f'{text[: open_idx + 1]}\n  "{plugin_id}",\n{text[close_idx:]}'

    last_end = spans[-1][1]
    between = text[last_end:close_idx]
    has_comma = "," in between.split("#", 1)[0]
    comma = "" if has_comma else ","
    before_close = text[:last_end] + comma + between
    if not before_close.endswith("\n"):
        before_close += "\n"
    return f'{before_close}  "{plugin_id}",\n{text[close_idx:]}'


def _erase_item_span(text: str, start: int, end: int, close_idx: int) -> str:
    after = end
    while after < close_idx and text[after] in (" ", "\t"):
        after += 1
    if after < close_idx and text[after] == ",":
        after += 1
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", after)
    if line_end == -1:
        line_end = len(text)
    before_on_line = text[line_start:start]
    after_on_line = text[after:line_end].lstrip()
    if not before_on_line.strip() and (
        not after_on_line or after_on_line.startswith("#")
    ):
        cut_end = line_end + 1 if line_end < len(text) else line_end
        return text[:line_start] + text[cut_end:]
    while after < close_idx and text[after] in (" ", "\t"):
        after += 1
    return text[:start] + text[after:]


def _remove_array_entry(text: str, key: str, plugin_id: str) -> str:
    open_idx = _find_array_open(text, key)
    if open_idx is None:
        return text
    close_idx, spans = _scan_array_spans(text, open_idx)
    matching = [(s, e) for s, e in spans if _array_item_target(text[s:e]) == plugin_id]
    if not matching:
        return text
    updated = text
    current_close = close_idx
    for start, end in reversed(matching):
        next_text = _erase_item_span(updated, start, end, current_close)
        current_close -= len(updated) - len(next_text)
        updated = next_text
    return updated


def _scan_table_headers(text: str) -> list[tuple[str, int]]:
    headers: list[tuple[str, int]] = []
    idx = 0
    at_line_start = True
    while idx < len(text):
        char = text[idx]
        if at_line_start and char in (" ", "\t"):
            idx += 1
            continue
        if at_line_start and char == "[":
            nl = text.find("\n", idx)
            line_end = nl if nl != -1 else len(text)
            headers.append((text[idx:line_end].strip(), idx))
            idx = line_end + 1 if nl != -1 else len(text)
            at_line_start = True
            continue
        next_idx = _skip_toml_non_code(text, idx)
        at_line_start = "\n" in text[idx:next_idx]
        idx = next_idx
    return headers


def _find_table_section(text: str, key: str) -> tuple[int, int] | None:
    target_re = re.compile(rf"^\[{re.escape(key)}\][ \t]*(?:#.*)?$")
    sub_re = re.compile(
        rf"^\[{{1,2}}[ \t]*{re.escape(key)}[ \t]*\.[^\]]+\]{{1,2}}[ \t]*(?:#.*)?$"
    )
    headers = _scan_table_headers(text)
    for idx, (header_line, offset) in enumerate(headers):
        if not target_re.match(header_line):
            continue
        end_idx = idx + 1
        while end_idx < len(headers) and sub_re.match(headers[end_idx][0]):
            end_idx += 1
        end = headers[end_idx][1] if end_idx < len(headers) else len(text)
        line_start = text.rfind("\n", 0, offset) + 1
        return line_start, end
    return None


def _remove_table_entry(text: str, key: str, plugin_id: str) -> str:
    section = _find_table_section(text, key)
    if section is not None:
        start, end = section
        parsed = tomllib.loads(text[start:end])
        if _normalize_ref(parsed.get(key)) == plugin_id:
            prefix = text[:start].rstrip("\n")
            suffix = text[end:].lstrip("\n")
            if prefix and suffix:
                return f"{prefix}\n\n{suffix}"
            return f"{prefix}\n" if prefix else suffix

    root_end = _find_root_end(text)
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=[^\n]*\n?")
    match = pattern.search(text[:root_end])
    if match is None:
        return text
    parsed = tomllib.loads(match.group(0))
    if _normalize_ref(parsed.get(key)) != plugin_id:
        return text
    return text[: match.start()] + text[match.end() :]


def _add_table_entry(text: str, key: str, plugin_id: str) -> str:
    parsed = tomllib.loads(text)
    if key in parsed:
        return text
    sep = ""
    if text and not text.endswith("\n"):
        sep = "\n\n"
    elif text.endswith("\n") and not text.endswith("\n\n"):
        sep = "\n"
    return f'{text}{sep}[{key}]\nuse = "{plugin_id}"\n'


def _mutate_agent_toml(
    config_path: Path,
    slot: str,
    plugin_id: str,
    *,
    action: Literal["add", "remove"],
) -> bool:
    if not config_path.is_file():
        return False
    original = config_path.read_text(encoding="utf-8")
    key = _SLOT_CONFIG_KEYS[slot]
    if action == "add":
        updated = (
            _add_table_entry(original, key, plugin_id)
            if slot in _SINGLE_SLOTS
            else _append_array_entry(original, key, plugin_id)
        )
    else:
        updated = (
            _remove_table_entry(original, key, plugin_id)
            if slot in _SINGLE_SLOTS
            else _remove_array_entry(original, key, plugin_id)
        )
    if updated == original:
        return False
    try:
        tomllib.loads(updated)
    except tomllib.TOMLDecodeError as err:
        raise ValueError(
            f"Refusing to write invalid TOML to {config_path}: {err}"
        ) from err
    config_path.write_text(updated, encoding="utf-8")
    return True


def _copy_traversable(
    src: Traversable,
    dest: Path,
    root: Path,
    *,
    force: bool,
    created: list[str],
    skipped: list[str],
) -> None:
    for child in sorted(src.iterdir(), key=lambda item: item.name):
        if child.name in _SKIP_NAMES:
            continue
        target = dest / child.name
        if child.is_dir():
            _copy_traversable(
                child, target, root, force=force, created=created, skipped=skipped
            )
            continue
        rel = target.relative_to(root).as_posix()
        if target.exists() and not force:
            skipped.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(child.read_bytes())
        created.append(rel)


def _starter_lock_entries(templates_root: Traversable) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    plugins_tpl = templates_root.joinpath("plugins")
    for slot in VALID_SLOTS:
        slot_dir = plugins_tpl.joinpath(slot)
        if not slot_dir.is_dir():
            continue
        for item in sorted(slot_dir.iterdir(), key=lambda child: child.name):
            if not item.is_file() or not item.name.endswith(".py"):
                continue
            name = item.name[:-3]
            plugin_id = f"{slot}.{name}"
            deps = list(_read_deps_from_text(item.read_text(encoding="utf-8")))
            entries[plugin_id] = {
                "origin": "starter",
                "path": f"plugins/{slot}/{item.name}",
                "deps": deps,
            }
    return entries


def init_workspace(
    target: Path | None = None,
    *,
    force: bool = False,
) -> InitResult:
    """Copy static starter templates and plugins.lock.json into target workspace."""
    root = (target if target is not None else Path.cwd()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    templates = _templates_root()
    created: list[str] = []
    skipped: list[str] = []
    _copy_traversable(
        templates, root, root, force=force, created=created, skipped=skipped
    )

    starter_entries = _starter_lock_entries(templates)
    lock = {} if force else _read_lock(root)
    for plugin_id, entry in starter_entries.items():
        if force or plugin_id not in lock:
            lock[plugin_id] = entry
    lock_path = _write_lock(root, lock)
    return InitResult(
        created=tuple(created),
        skipped=tuple(skipped),
        lock_path=lock_path,
    )


def _scan_slot_entries(
    slot_dir: Path,
) -> list[tuple[str, Literal["file", "dir"], Path]]:
    found: list[tuple[str, Literal["file", "dir"], Path]] = []
    for item in sorted(slot_dir.iterdir(), key=lambda child: child.name):
        if item.name in _SKIP_NAMES or item.name == "__init__.py":
            continue
        if item.is_file() and item.suffix == ".py":
            found.append((item.stem, "file", item))
        elif item.is_dir() and (item / "__init__.py").is_file():
            found.append((item.name, "dir", item))
    return found


def list_plugins(
    workspace: Path,
    *,
    config_path: Path | None = None,
) -> list[PluginRecord]:
    """List installed workspace plugins with shape, origin, config refs, and deps."""
    root = workspace.resolve()
    lock = _read_lock(root)
    active_refs = _collect_active_refs(root, config_path)
    plugins_dir = root / "plugins"
    records: list[PluginRecord] = []

    for slot in VALID_SLOTS:
        slot_dir = plugins_dir / slot
        if not slot_dir.is_dir():
            continue
        for name, shape, entry_path in _scan_slot_entries(slot_dir):
            plugin_id = f"{slot}.{name}"
            lock_entry = lock.get(plugin_id, {})
            origin = str(lock_entry.get("origin", "custom"))
            deps = _read_deps(entry_path)
            if not deps and isinstance(lock_entry.get("deps"), list):
                deps = tuple(d for d in lock_entry["deps"] if isinstance(d, str))
            records.append(
                PluginRecord(
                    id=plugin_id,
                    slot=slot,
                    name=name,
                    shape=shape,
                    origin=origin,
                    path=entry_path.relative_to(root).as_posix(),
                    active_in=tuple(active_refs.get(plugin_id, ())),
                    deps=deps,
                )
            )
    return records


def _validate_slot(slot: str) -> str:
    if slot not in VALID_SLOTS:
        allowed = ", ".join(VALID_SLOTS)
        raise ValueError(f"Invalid plugin slot {slot!r}; expected one of: {allowed}")
    return slot


def _infer_slot(
    *,
    explicit: str | None,
    meta: dict[str, Any],
    parent_name: str | None = None,
) -> str:
    if explicit is not None:
        return _validate_slot(explicit)
    meta_slot = meta.get("slot")
    if isinstance(meta_slot, str) and meta_slot:
        return _validate_slot(meta_slot)
    if parent_name in VALID_SLOTS:
        return parent_name
    allowed = ", ".join(VALID_SLOTS)
    raise ValueError(
        f"Cannot infer plugin slot; specify --slot ({allowed}) or add plugin.toml"
    )


def _find_starter_template(
    src: str,
    slot: str | None,
) -> tuple[str, str, Traversable] | None:
    plugins_tpl = _templates_root().joinpath("plugins")
    if "." in src:
        prefix, _, name = src.partition(".")
        if prefix in VALID_SLOTS and name.isidentifier():
            if slot is not None and _validate_slot(slot) != prefix:
                raise ValueError(f"Slot mismatch: {slot!r} vs starter {src!r}")
            candidate = plugins_tpl.joinpath(prefix).joinpath(f"{name}.py")
            if candidate.is_file():
                return prefix, name, candidate
    if slot is not None and src.isidentifier():
        valid_slot = _validate_slot(slot)
        candidate = plugins_tpl.joinpath(valid_slot).joinpath(f"{src}.py")
        if candidate.is_file():
            return valid_slot, src, candidate
    return None


def _is_git_source(src: str) -> bool:
    if src.startswith("-"):
        return False
    if src.startswith(_GIT_PREFIXES):
        return True
    return src.endswith(".git") and not Path(src).is_file()


def _copy_local_plugin(
    source: Path,
    workspace: Path,
    *,
    slot: str | None,
    origin: str,
    name_override: str | None = None,
    force: bool = False,
) -> tuple[str, str, Path, str]:
    if source.is_file():
        if source.suffix != ".py":
            raise ValueError(f"Single-file plugin must end with .py: {source}")
        resolved_slot = _infer_slot(
            explicit=slot, meta={}, parent_name=source.parent.name
        )
        name = name_override or source.stem
        if not name.isidentifier():
            raise ValueError(f"Invalid plugin name: {name!r}")
        dest = workspace / "plugins" / resolved_slot / f"{name}.py"
        if dest.exists() and not force:
            raise FileExistsError(f"Plugin already exists: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        return resolved_slot, name, dest, origin

    if not source.is_dir():
        raise FileNotFoundError(f"Plugin source not found: {source}")
    if not (source / "__init__.py").is_file():
        raise ValueError(f"Folder plugin missing __init__.py: {source}")
    meta = _read_plugin_toml(source)
    resolved_slot = _infer_slot(
        explicit=slot, meta=meta, parent_name=source.parent.name
    )
    raw_name = name_override or str(meta.get("name") or source.name).replace("-", "_")
    if not raw_name.isidentifier():
        raise ValueError(f"Invalid plugin name: {raw_name!r}")
    dest = workspace / "plugins" / resolved_slot / raw_name
    if dest.exists():
        if not force:
            raise FileExistsError(f"Plugin already exists: {dest}")
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    return resolved_slot, raw_name, dest, origin


def _install_git_plugin(
    src: str,
    workspace: Path,
    *,
    slot: str | None,
    force: bool,
) -> tuple[str, str, Path, str]:
    repo_stem = src.rstrip("/").rsplit("/", 1)[-1]
    if repo_stem.endswith(".git"):
        repo_stem = repo_stem[:-4]
    default_name = repo_stem.replace("-", "_")

    with tempfile.TemporaryDirectory() as tmp:
        clone_dir = Path(tmp) / "repo"
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--", src, str(clone_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            raise RuntimeError(f"git clone failed for {src}: {detail}")
        shutil.rmtree(clone_dir / ".git", ignore_errors=True)
        origin = f"git@{src}"
        if (clone_dir / "__init__.py").is_file():
            meta = _read_plugin_toml(clone_dir)
            name = str(meta.get("name") or default_name).replace("-", "_")
            return _copy_local_plugin(
                clone_dir,
                workspace,
                slot=slot,
                origin=origin,
                name_override=name,
                force=force,
            )
        py_files = [p for p in clone_dir.glob("*.py") if p.name != "__init__.py"]
        if len(py_files) == 1:
            return _copy_local_plugin(
                py_files[0], workspace, slot=slot, origin=origin, force=force
            )
        raise ValueError(
            f"Cloned repository {src} has no __init__.py or single .py plugin file"
        )


def _install_starter_plugin(
    resolved_slot: str,
    name: str,
    template: Traversable,
    workspace: Path,
    *,
    force: bool,
) -> tuple[str, str, Path, str]:
    dest = workspace / "plugins" / resolved_slot / f"{name}.py"
    if dest.exists() and not force:
        raise FileExistsError(f"Plugin already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(template.read_bytes())
    return resolved_slot, name, dest, "starter"


def add_plugin(
    src: str,
    workspace: Path,
    *,
    slot: str | None = None,
    config_path: Path | None = None,
    force: bool = False,
) -> AddResult:
    """Install a starter, local, or git plugin into plugins/, lockfile, and config."""
    root = workspace.resolve()
    local_candidate = Path(src).expanduser()
    starter = (
        None
        if local_candidate.exists() or _is_git_source(src)
        else _find_starter_template(src, slot)
    )
    if starter is not None:
        resolved_slot, name, dest, origin = _install_starter_plugin(
            *starter, root, force=force
        )
    elif _is_git_source(src):
        resolved_slot, name, dest, origin = _install_git_plugin(
            src, root, slot=slot, force=force
        )
    else:
        resolved = local_candidate.resolve()
        resolved_slot, name, dest, origin = _copy_local_plugin(
            resolved, root, slot=slot, origin=f"local:{resolved}", force=force
        )

    plugin_id = f"{resolved_slot}.{name}"
    deps = _read_deps(dest)
    cfg = config_path if config_path is not None else root / "agent.toml"
    updated = _mutate_agent_toml(cfg, resolved_slot, plugin_id, action="add")

    lock = _read_lock(root)
    lock[plugin_id] = {
        "origin": origin,
        "path": dest.relative_to(root).as_posix(),
        "deps": list(deps),
    }
    _write_lock(root, lock)

    return AddResult(
        plugin_id=plugin_id,
        path=dest,
        deps=deps,
        config_updated=updated,
    )


def _parse_plugin_id(target: str) -> tuple[str, str]:
    slot, sep, name = target.partition(".")
    if not sep or slot not in VALID_SLOTS or not name.isidentifier():
        raise ValueError(f"Invalid plugin id {target!r}; expected '<slot>.<name>'")
    return slot, name


def _active_provider_id(config_path: Path) -> str | None:
    if not config_path.is_file():
        return None
    parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
    return _normalize_ref(parsed.get("provider"))


def _remaining_deps(workspace: Path) -> set[str]:
    deps: set[str] = set()
    for record in list_plugins(workspace):
        deps.update(record.deps)
    return deps


def remove_plugin(
    target: str,
    workspace: Path,
    *,
    force: bool = False,
    config_path: Path | None = None,
) -> RemoveResult:
    """Remove a workspace plugin, update lockfile and config, and report orphan deps."""
    root = workspace.resolve()
    slot, name = _parse_plugin_id(target)
    cfg = config_path if config_path is not None else root / "agent.toml"
    if slot == "providers" and _active_provider_id(cfg) == target and not force:
        raise ValueError(
            f"Refusing to remove active [provider] '{target}'; pass --force to override"
        )

    file_path = root / "plugins" / slot / f"{name}.py"
    dir_path = root / "plugins" / slot / name
    if file_path.is_file():
        removed_path = file_path
    elif dir_path.is_dir():
        removed_path = dir_path
    else:
        raise FileNotFoundError(f"Plugin not found: {target}")

    lock = _read_lock(root)
    old_deps = set(_read_deps(removed_path))
    if not old_deps and isinstance(lock.get(target, {}).get("deps"), list):
        old_deps.update(d for d in lock[target]["deps"] if isinstance(d, str))

    config_updated = _mutate_agent_toml(cfg, slot, target, action="remove")
    if removed_path.is_dir():
        shutil.rmtree(removed_path)
    else:
        removed_path.unlink()

    if target in lock:
        del lock[target]
        _write_lock(root, lock)

    still_needed = _remaining_deps(root)
    orphaned = tuple(sorted(old_deps - still_needed))
    return RemoveResult(
        plugin_id=target,
        removed_path=removed_path,
        orphaned_deps=orphaned,
        config_updated=config_updated,
    )


def _delete_locked_path(
    root: Path,
    plugins_root: Path,
    rel: Any,
) -> tuple[str, ...]:
    if not isinstance(rel, str) or not rel:
        return ()
    target = (root / rel).resolve()
    if target == plugins_root or not target.is_relative_to(plugins_root):
        raise ValueError(f"Refusing to delete path outside plugins/: {rel}")
    if not target.exists():
        return ()
    deps = _read_deps(target)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return deps


def prune_plugins(
    workspace: Path,
    *,
    config_path: Path | None = None,
) -> PruneResult:
    """Delete locked plugins unreferenced by agent.toml or agents/*.toml."""
    root = workspace.resolve()
    plugins_root = (root / "plugins").resolve()
    lock = _read_lock(root)
    active_refs = _collect_active_refs(root, config_path)
    removed: list[str] = []
    removed_deps: set[str] = set()

    for plugin_id in sorted(lock):
        if plugin_id in active_refs:
            continue
        entry = lock[plugin_id]
        removed_deps.update(_delete_locked_path(root, plugins_root, entry.get("path")))
        lock.pop(plugin_id)
        if isinstance(entry.get("deps"), list):
            removed_deps.update(d for d in entry["deps"] if isinstance(d, str))
        removed.append(plugin_id)

    if removed:
        _write_lock(root, lock)
    still_needed = _remaining_deps(root)
    orphaned = tuple(sorted(removed_deps - still_needed))
    return PruneResult(removed=tuple(removed), orphaned_deps=orphaned)
