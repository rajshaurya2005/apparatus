"""Zero-dependency agent harness core."""

from harness.loader import deep_merge, load_config, resolve_plugin
from harness.loop import Harness
from harness.protocols import (
    Extension,
    Hook,
    Provider,
    Store,
    Tool,
    ToolSchema,
)
from harness.schema import FunctionTool, build_tool_schema, tool, validate_args
from harness.types import (
    Deny,
    Event,
    Media,
    Message,
    Part,
    Response,
    Role,
    RunContext,
    RunResult,
    SessionInfo,
    StopReason,
    Text,
    Thinking,
    ToolCall,
    ToolResult,
    Usage,
)

__version__ = "0.1.0"

__all__ = [
    "Deny",
    "Event",
    "Extension",
    "FunctionTool",
    "Harness",
    "Hook",
    "Media",
    "Message",
    "Part",
    "Provider",
    "Response",
    "Role",
    "RunContext",
    "RunResult",
    "SessionInfo",
    "StopReason",
    "Store",
    "Text",
    "Thinking",
    "Tool",
    "ToolCall",
    "ToolResult",
    "ToolSchema",
    "Usage",
    "__version__",
    "build_tool_schema",
    "deep_merge",
    "load_config",
    "resolve_plugin",
    "tool",
    "validate_args",
]
