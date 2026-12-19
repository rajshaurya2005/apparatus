"""Tool decorator, JSON Schema generation, and argument validation."""

from __future__ import annotations

import asyncio
import inspect
import types
from typing import (
    TYPE_CHECKING,
    Any,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)

from harness.protocols import ToolSchema
from harness.types import RunContext

if TYPE_CHECKING:
    from collections.abc import Callable

    from harness.types import Media, Text

_JSON_TYPE_MAP: dict[type[Any], str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}
_EXCLUDED_PARAMS = frozenset({"self", "cls", "ctx"})
_SKIPPED_KINDS = frozenset(
    {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
)


def _unwrap_optional(annotation: Any) -> Any:
    origin = get_origin(annotation)
    if origin not in (Union, types.UnionType):
        return annotation
    non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
    return non_none[0] if len(non_none) == 1 else annotation


def _param_schema(annotation: Any) -> dict[str, Any]:
    unwrapped = _unwrap_optional(annotation)
    base = get_origin(unwrapped) or unwrapped
    json_type = _JSON_TYPE_MAP.get(base, "string")
    return {"type": json_type}


def _eval_annotation(ann: Any, namespace: dict[str, Any]) -> Any:
    if not isinstance(ann, str):
        return ann
    try:
        return eval(ann, namespace)
    except Exception:
        return inspect.Parameter.empty


def _resolve_hints(fn: Callable[..., Any]) -> dict[str, Any]:
    try:
        return get_type_hints(fn)
    except (NameError, TypeError):
        pass

    extra_ns: dict[str, Any] = {"RunContext": RunContext}
    try:
        return get_type_hints(fn, localns=extra_ns)
    except (NameError, TypeError):
        pass

    target = getattr(fn, "__func__", fn)
    raw = getattr(target, "__annotations__", {})
    merged_ns = {**getattr(target, "__globals__", {}), **extra_ns}
    return {
        name: _eval_annotation(ann, merged_ns)
        for name, ann in raw.items()
        if name not in _EXCLUDED_PARAMS and name != "return"
    }


def build_tool_schema(
    fn: Callable[..., Any],
    name: str | None = None,
    description: str | None = None,
) -> ToolSchema:
    """Build a JSON Schema ToolSchema from a callable's signature and annotations."""
    sig = inspect.signature(fn)
    hints = _resolve_hints(fn)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        if param_name in _EXCLUDED_PARAMS or param.kind in _SKIPPED_KINDS:
            continue
        annotation = hints.get(param_name, param.annotation)
        properties[param_name] = _param_schema(annotation)
        if param.default is inspect.Parameter.empty:
            required.append(param_name)

    tool_name = name or getattr(fn, "__name__", "tool")
    tool_desc = (
        description
        if description is not None
        else inspect.cleandoc(getattr(fn, "__doc__", None) or "")
    )
    return ToolSchema(
        name=tool_name,
        description=tool_desc,
        parameters={
            "type": "object",
            "properties": properties,
            "required": required,
        },
    )


def validate_args(fn: Callable[..., Any], args: dict[str, Any]) -> dict[str, Any]:
    """Bind LLM-provided args to fn with ctx hidden and defaults applied."""
    sig = inspect.signature(fn)
    if "ctx" in args and "ctx" in sig.parameters:
        raise TypeError("got an unexpected keyword argument 'ctx'")

    public_params = [p for name, p in sig.parameters.items() if name != "ctx"]
    public_sig = sig.replace(parameters=public_params)
    bound = public_sig.bind(**args)
    bound.apply_defaults()

    validated: dict[str, Any] = {}
    for param_name, value in bound.arguments.items():
        param = public_sig.parameters[param_name]
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            validated.update(value)
        else:
            validated[param_name] = value
    return validated


class FunctionTool:
    """Tool wrapper around a sync or async callable."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> None:
        self._fn = fn
        self._is_async = inspect.iscoroutinefunction(fn)
        self.accepts_ctx = "ctx" in inspect.signature(fn).parameters
        self.schema = build_tool_schema(fn, name=name, description=description)

    async def run(self, **args: Any) -> str | list[Text | Media]:
        if self._is_async:
            return await self._fn(**args)
        return await asyncio.to_thread(self._fn, **args)


@overload
def tool(fn: Callable[..., Any]) -> FunctionTool: ...


@overload
def tool(
    fn: None = None,
    *,
    name: str | None = None,
    description: str | None = None,
) -> Callable[[Callable[..., Any]], FunctionTool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
) -> FunctionTool | Callable[[Callable[..., Any]], FunctionTool]:
    """Decorate a sync or async function as a Tool."""
    if fn is not None:
        return FunctionTool(fn, name=name, description=description)

    def decorator(target: Callable[..., Any]) -> FunctionTool:
        return FunctionTool(target, name=name, description=description)

    return decorator
