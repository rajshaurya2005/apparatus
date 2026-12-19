"""TOML config loader and isolated synthetic-namespace plugin resolver."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import re
import sys
import tomllib
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.protocols import Tool

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_AT_PREFIXES = ("@./", "@../", "@/")
_EXPORT_NAMES = ("create", "Plugin", "plugin")


@dataclass(frozen=True, slots=True)
class _AtFileText:
    text: str


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge dicts; non-dict values including lists replace completely."""
    merged = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


def _expand_at_files(value: Any, base_dir: Path) -> Any:
    if isinstance(value, str) and value.startswith(_AT_PREFIXES):
        target = (base_dir / value[1:]).resolve()
        return _AtFileText(target.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        return {k: _expand_at_files(v, base_dir) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_at_files(item, base_dir) for item in value]
    return value


def _lookup_env(match: re.Match[str]) -> str:
    name = match.group(1)
    value = os.environ.get(name)
    if value is None:
        raise ValueError(f"Environment variable not set: {name}")
    return value


def expand_env_vars(value: Any) -> Any:
    """Recursively expand strict ${ENV} placeholders while preserving @file text."""
    if isinstance(value, _AtFileText):
        return value.text
    if isinstance(value, str):
        return _ENV_PATTERN.sub(_lookup_env, value)
    if isinstance(value, dict):
        return {k: expand_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env_vars(item) for item in value]
    return value


def _resolve_relative_path(value: Any, base_dir: Path) -> Any:
    if isinstance(value, str) and value and "${" not in value:
        candidate = Path(value)
        if not candidate.is_absolute():
            return str((base_dir / candidate).resolve())
    return value


def resolve_store_spec(spec: Any, base_dir: Path) -> Any:
    """Resolve a relative [store] path against base_dir."""
    if not isinstance(spec, dict):
        return spec
    raw_path = spec.get("path")
    if isinstance(raw_path, str) and raw_path and not Path(raw_path).is_absolute():
        return {**spec, "path": str((base_dir / raw_path).resolve())}
    return spec


def _resolve_declared_paths(data: dict[str, Any], file_dir: Path) -> None:
    for key in ("plugins_dir", "workspace"):
        if key in data:
            data[key] = _resolve_relative_path(data[key], file_dir)
    store = data.get("store")
    if isinstance(store, dict) and "path" in store:
        resolved_path = _resolve_relative_path(store["path"], file_dir)
        if resolved_path != store["path"]:
            data["store"] = {**store, "path": resolved_path}


def _load_toml_tree(
    path: Path,
    seen: frozenset[Path],
    *,
    expand_at_files: bool,
) -> dict[str, Any]:
    resolved = path.resolve()
    if resolved in seen:
        raise ValueError(f"Config extends cycle detected: {resolved}")

    raw_text = resolved.read_text(encoding="utf-8")
    parsed = tomllib.loads(raw_text)
    extends = parsed.pop("extends", None)
    data = _expand_at_files(parsed, resolved.parent) if expand_at_files else parsed
    _resolve_declared_paths(data, resolved.parent)

    if extends is None:
        return data
    if not isinstance(extends, str):
        raise ValueError(f"Config 'extends' must be a string path in {resolved}")

    parent = _load_toml_tree(
        resolved.parent / extends,
        seen | {resolved},
        expand_at_files=expand_at_files,
    )
    return deep_merge(parent, data)


def load_toml_tree(path: Path, *, expand_at_files: bool = True) -> dict[str, Any]:
    """Load a TOML file and recursively merge any extends parents."""
    return _load_toml_tree(path, frozenset(), expand_at_files=expand_at_files)


def find_plugins_dir(base_dir: Path, explicit: Any = None) -> Path | None:
    """Resolve an explicit plugins_dir or walk upward from base_dir to find plugins/."""
    if isinstance(explicit, str) and explicit:
        return (base_dir / explicit).resolve()
    for directory in (base_dir, *base_dir.parents):
        candidate = directory / "plugins"
        if candidate.is_dir():
            return candidate
    return None


def load_config(path: str | Path) -> dict[str, Any]:
    """Load TOML config with extends inheritance, @file loading, and strict ${ENV}."""
    resolved = Path(path).resolve()
    merged = load_toml_tree(resolved, expand_at_files=True)
    config: dict[str, Any] = expand_env_vars(merged)

    base_dir = resolved.parent
    config["_base_dir"] = base_dir
    config["_plugins_dir"] = find_plugins_dir(base_dir, config.get("plugins_dir"))
    return config


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _parse_spec(
    spec: str | dict[str, Any],
) -> tuple[str, str | None, dict[str, Any]]:
    if isinstance(spec, str):
        target = spec
        kwargs: dict[str, Any] = {}
    elif isinstance(spec, dict):
        use = spec.get("use")
        if not isinstance(use, str) or not use:
            raise ValueError("Plugin dict spec requires a non-empty string 'use'")
        target = use
        kwargs = {k: v for k, v in spec.items() if k != "use"}
    else:
        raise TypeError(f"Plugin spec must be str or dict, got {type(spec).__name__}")

    if ":" not in target:
        return target, None, kwargs

    mod_ref, _, symbol = target.partition(":")
    if not mod_ref or not symbol:
        raise ValueError(f"Invalid plugin spec target: {target!r}")
    return mod_ref, symbol, kwargs


def _load_file_module(
    mod_name: str,
    file_path: Path,
    *,
    search_locations: list[str] | None = None,
) -> types.ModuleType:
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing

    spec = importlib.util.spec_from_file_location(
        mod_name,
        file_path,
        submodule_search_locations=search_locations,
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot build module spec for {file_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(mod_name, None)
        raise
    return module


def _ensure_namespace(
    root_ns: str,
    parent_parts: list[str],
    plugins_dir: Path,
) -> types.ModuleType:
    root_mod = sys.modules.get(root_ns)
    if root_mod is None:
        root_mod = types.ModuleType(root_ns)
        root_mod.__path__ = [str(plugins_dir)]
        root_mod.__package__ = root_ns
        sys.modules[root_ns] = root_mod

    current = root_mod
    for idx, part in enumerate(parent_parts, start=1):
        full_name = ".".join([root_ns, *parent_parts[:idx]])
        sub_mod = sys.modules.get(full_name)
        if sub_mod is None:
            sub_mod = types.ModuleType(full_name)
            sub_mod.__path__ = [str(plugins_dir.joinpath(*parent_parts[:idx]))]
            sub_mod.__package__ = full_name
            sys.modules[full_name] = sub_mod
            setattr(current, part, sub_mod)
        current = sub_mod
    return current


def _load_local_module(mod_ref: str, base_dir: Path) -> types.ModuleType:
    target = (base_dir / mod_ref).resolve()
    if target.is_dir():
        init_file = target / "__init__.py"
        if not init_file.is_file():
            raise FileNotFoundError(f"Plugin package missing __init__.py: {target}")
        mod_name = f"_mh_local_{_short_hash(str(target))}"
        return _load_file_module(mod_name, init_file, search_locations=[str(target)])

    if not target.is_file() and target.suffix != ".py":
        py_candidate = target.with_suffix(".py")
        if py_candidate.is_file():
            target = py_candidate
    if not target.is_file():
        raise FileNotFoundError(f"Plugin file not found: {target}")

    mod_name = f"_mh_local_{_short_hash(str(target))}"
    return _load_file_module(mod_name, target)


def _load_workspace_module(
    mod_ref: str,
    plugins_dir: Path,
) -> types.ModuleType | None:
    resolved_dir = plugins_dir.resolve()
    parts = mod_ref.split(".")
    file_candidate = resolved_dir.joinpath(*parts).with_suffix(".py")
    pkg_candidate = resolved_dir.joinpath(*parts, "__init__.py")

    if file_candidate.is_file():
        file_path = file_candidate
        search_locations: list[str] | None = None
    elif pkg_candidate.is_file():
        file_path = pkg_candidate
        search_locations = [str(pkg_candidate.parent)]
    else:
        return None

    root_ns = f"_mh_{_short_hash(str(resolved_dir))}"
    parent_mod = _ensure_namespace(root_ns, parts[:-1], resolved_dir)
    mod_name = f"{root_ns}.{mod_ref}"
    module = _load_file_module(mod_name, file_path, search_locations=search_locations)
    setattr(parent_mod, parts[-1], module)
    return module


def _extract_module_tools(mod: types.ModuleType) -> list[Tool]:
    seen_ids: set[int] = set()
    tools: list[Tool] = []
    for attr_name, obj in vars(mod).items():
        if attr_name.startswith("_") or isinstance(obj, type):
            continue
        if (
            isinstance(obj, Tool)
            and callable(getattr(obj, "run", None))
            and id(obj) not in seen_ids
        ):
            seen_ids.add(id(obj))
            tools.append(obj)
    return tools


def _extract_export(
    mod: types.ModuleType,
    symbol: str | None,
    kwargs: dict[str, Any],
) -> Any:
    if symbol is not None:
        obj = getattr(mod, symbol)
        if kwargs:
            return obj(**kwargs)
        return obj() if callable(obj) else obj

    if not kwargs:
        tools = _extract_module_tools(mod)
        if len(tools) == 1:
            return tools[0]
        if len(tools) > 1:
            return tools

    for attr_name in _EXPORT_NAMES:
        if not hasattr(mod, attr_name):
            continue
        target = getattr(mod, attr_name)
        if callable(target):
            return target(**kwargs)
        if kwargs:
            raise TypeError(f"{mod.__name__}.{attr_name} is not callable")
        return target

    raise ValueError(
        f"Plugin module {mod.__name__!r} exports no Tool, create, Plugin, or plugin"
    )


def resolve_plugin(
    spec: str | dict[str, Any],
    base_dir: Path,
    plugins_dir: Path | None,
) -> Any:
    """Resolve and instantiate a plugin from a local path, plugins dir, or package."""
    mod_ref, symbol, kwargs = _parse_spec(spec)
    if mod_ref.startswith((".", "/")):
        module = _load_local_module(mod_ref, base_dir)
    else:
        workspace_mod = (
            _load_workspace_module(mod_ref, plugins_dir)
            if plugins_dir is not None
            else None
        )
        module = (
            workspace_mod
            if workspace_mod is not None
            else importlib.import_module(mod_ref)
        )
    return _extract_export(module, symbol, kwargs)
