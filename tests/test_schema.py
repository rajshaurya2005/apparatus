from __future__ import annotations

import asyncio
import threading
import unittest
from typing import Any

from harness import (
    FunctionTool,
    RunContext,
    Tool,
    build_tool_schema,
    tool,
    validate_args,
)


class TestSchemaAndTool(unittest.IsolatedAsyncioTestCase):
    def test_build_tool_schema_types_optionals_and_exclusions(self) -> None:
        def sample(
            text: str,
            count: int,
            ratio: float,
            flag: bool,
            items: list[str],
            mapping: dict[str, int],
            opt_union: int | None = None,
            untyped=None,
            ctx: RunContext | None = None,
        ) -> str:
            """Sample tool docstring."""
            return text

        schema = build_tool_schema(sample)
        self.assertEqual(schema.name, "sample")
        self.assertEqual(schema.description, "Sample tool docstring.")
        props = schema.parameters["properties"]
        self.assertEqual(props["text"], {"type": "string"})
        self.assertEqual(props["count"], {"type": "integer"})
        self.assertEqual(props["ratio"], {"type": "number"})
        self.assertEqual(props["flag"], {"type": "boolean"})
        self.assertEqual(props["items"], {"type": "array"})
        self.assertEqual(props["mapping"], {"type": "object"})
        self.assertEqual(props["opt_union"], {"type": "integer"})
        self.assertEqual(props["untyped"], {"type": "string"})
        self.assertNotIn("ctx", props)
        self.assertEqual(
            schema.parameters["required"],
            ["text", "count", "ratio", "flag", "items", "mapping"],
        )

    def test_build_tool_schema_excludes_self_and_handles_forward_ref(self) -> None:
        namespace: dict[str, Any] = {}
        code = (
            "from __future__ import annotations\n"
            "from typing import Optional\n"
            "def f(x: int, opt: Optional[bool] = None, ctx: NoCtx = None) -> str:\n"
            "    '''Forward ref doc.'''\n"
            "    return str(x)\n"
        )
        exec(code, namespace)
        schema = build_tool_schema(namespace["f"])
        self.assertEqual(
            schema.parameters["properties"],
            {"x": {"type": "integer"}, "opt": {"type": "boolean"}},
        )
        self.assertEqual(schema.parameters["required"], ["x"])

        class Box:
            async def run(self, value: str, ctx: RunContext | None = None) -> str:
                await asyncio.sleep(0)
                return value

            @classmethod
            def class_op(cls, count: int) -> str:
                return str(count)

        method_schema = build_tool_schema(Box().run, name="box", description="custom")
        self.assertEqual(method_schema.name, "box")
        self.assertEqual(method_schema.description, "custom")
        self.assertEqual(
            list(method_schema.parameters["properties"].keys()),
            ["value"],
        )

        cls_schema = build_tool_schema(Box.class_op)
        self.assertEqual(list(cls_schema.parameters["properties"].keys()), ["count"])

    def test_validate_args_strips_ctx_applies_defaults_and_unpacks_kwargs(self) -> None:
        def with_ctx(path: str, limit: int = 10, ctx: RunContext | None = None) -> str:
            return f"{path}:{limit}"

        self.assertEqual(
            validate_args(with_ctx, {"path": "a.txt"}),
            {"path": "a.txt", "limit": 10},
        )
        with self.assertRaises(TypeError):
            validate_args(with_ctx, {"path": "a.txt", "ctx": "spoofed"})

        def required_ctx(name: str, ctx: RunContext) -> str:
            return name

        self.assertEqual(validate_args(required_ctx, {"name": "ok"}), {"name": "ok"})

        def dynamic(**args: Any) -> str:
            return str(args)

        self.assertEqual(validate_args(dynamic, {"a": 1, "b": "x"}), {"a": 1, "b": "x"})

        def with_varargs(*args: str, label: str = "x") -> str:
            return label

        validated = validate_args(with_varargs, {"label": "ok"})
        self.assertEqual(validated, {"label": "ok"})
        self.assertEqual(with_varargs(**validated), "ok")

    async def test_tool_decorator_sync_runs_in_thread_and_async_awaits(self) -> None:
        main_tid = threading.get_ident()

        @tool
        def sync_fn(x: int) -> str:
            """Return thread id and x."""
            return f"{threading.get_ident() != main_tid}:{x}"

        @tool(name="custom_async", description="async desc")
        async def async_fn(msg: str, ctx: RunContext) -> str:
            await asyncio.sleep(0)
            return f"{ctx.session_id}:{msg}"

        self.assertIsInstance(sync_fn, FunctionTool)
        self.assertIsInstance(sync_fn, Tool)
        self.assertFalse(sync_fn.accepts_ctx)
        self.assertEqual(await sync_fn.run(x=7), "True:7")

        self.assertTrue(async_fn.accepts_ctx)
        self.assertEqual(async_fn.schema.name, "custom_async")
        self.assertEqual(async_fn.schema.description, "async desc")
        ctx = RunContext(session_id="sess-1")
        self.assertEqual(await async_fn.run(msg="hi", ctx=ctx), "sess-1:hi")


if __name__ == "__main__":
    unittest.main()
