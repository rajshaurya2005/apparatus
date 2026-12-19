from __future__ import annotations

import hashlib
import os
import tempfile
import typing
import unittest
from pathlib import Path
from unittest import mock

from harness import Tool, deep_merge, load_config, resolve_plugin


class TestLoader(unittest.TestCase):
    def test_deep_merge_dicts_and_list_replacement(self) -> None:
        base = {"a": {"x": 1, "y": 2}, "tools": ["tools.read", "tools.write"]}
        override = {"a": {"y": 20, "z": 30}, "tools": ["tools.read"]}
        merged = deep_merge(base, override)
        self.assertEqual(merged["a"], {"x": 1, "y": 20, "z": 30})
        self.assertEqual(merged["tools"], ["tools.read"])
        self.assertEqual(base["a"]["y"], 2)

    def test_load_config_extends_at_files_env_and_plugins_walkup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugins").mkdir()
            (root / "prompts").mkdir()
            (root / "agents").mkdir()
            (root / "prompts" / "base.md").write_text(
                "Literal ${DO_NOT_EXPAND} prompt", encoding="utf-8"
            )
            (root / "agent.toml").write_text(
                'system_prompt = "@./prompts/base.md"\n'
                'tools = ["tools.read", "tools.write"]\n'
                "[provider]\n"
                'use = "providers.mock"\n'
                'api_key = "${PARENT_ONLY_UNSET}"\n',
                encoding="utf-8",
            )
            (root / "agents" / "child.toml").write_text(
                'extends = "../agent.toml"\n'
                'tools = ["tools.read"]\n'
                "[provider]\n"
                'api_key = "${CHILD_KEY}"\n',
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"CHILD_KEY": "secret-123"}, clear=False):
                os.environ.pop("PARENT_ONLY_UNSET", None)
                cfg = load_config(root / "agents" / "child.toml")

            self.assertEqual(cfg["system_prompt"], "Literal ${DO_NOT_EXPAND} prompt")
            self.assertEqual(cfg["tools"], ["tools.read"])
            self.assertEqual(cfg["provider"]["use"], "providers.mock")
            self.assertEqual(cfg["provider"]["api_key"], "secret-123")
            self.assertEqual(cfg["_base_dir"], (root / "agents").resolve())
            self.assertEqual(cfg["_plugins_dir"], (root / "plugins").resolve())

    def test_load_config_fails_fast_on_missing_env_and_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_env = root / "env.toml"
            missing_env.write_text(
                'key = "${DEFINITELY_UNSET_VAR}"\n', encoding="utf-8"
            )
            with (
                mock.patch.dict(os.environ, {}, clear=False),
                self.assertRaises(ValueError),
            ):
                os.environ.pop("DEFINITELY_UNSET_VAR", None)
                load_config(missing_env)

            a_toml = root / "a.toml"
            b_toml = root / "b.toml"
            a_toml.write_text('extends = "./b.toml"\n', encoding="utf-8")
            b_toml.write_text('extends = "./a.toml"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(a_toml)

    def test_resolve_plugin_single_file_and_folder_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugins_dir = root / "plugins"
            (plugins_dir / "tools" / "bundle").mkdir(parents=True)

            (plugins_dir / "tools" / "single.py").write_text(
                "from harness import tool\n"
                "@tool\n"
                "def ping(msg: str) -> str:\n"
                '    """Ping tool."""\n'
                "    return msg\n",
                encoding="utf-8",
            )
            (plugins_dir / "tools" / "bundle" / "helper.py").write_text(
                "VALUE = 42\n",
                encoding="utf-8",
            )
            (plugins_dir / "tools" / "bundle" / "__init__.py").write_text(
                "from __future__ import annotations\n"
                "from .helper import VALUE\n"
                "from harness import tool\n"
                "@tool\n"
                "def first(x: int) -> str:\n"
                "    return str(x + VALUE)\n"
                "@tool\n"
                "def second(y: str) -> str:\n"
                "    return y\n",
                encoding="utf-8",
            )

            single = resolve_plugin("tools.single", root, plugins_dir)
            self.assertIsInstance(single, Tool)
            self.assertEqual(single.schema.name, "ping")

            bundle = resolve_plugin("tools.bundle", root, plugins_dir)
            self.assertIsInstance(bundle, list)
            self.assertEqual({t.schema.name for t in bundle}, {"first", "second"})

            expected_prefix = (
                "_mh_"
                + hashlib.sha256(str(plugins_dir.resolve()).encode()).hexdigest()[:8]
            )
            first_tool = next(t for t in bundle if t.schema.name == "first")
            self.assertEqual(
                first_tool._fn.__module__, f"{expected_prefix}.tools.bundle"
            )
            hints = typing.get_type_hints(first_tool._fn)
            self.assertIs(hints["x"], int)

    def test_resolve_plugin_export_precedence_and_local_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_file = root / "custom.py"
            mod_file.write_text(
                "from harness import tool\n"
                "@tool\n"
                "def auto_tool(v: str) -> str:\n"
                "    return v\n"
                "class Plugin:\n"
                "    def __init__(self, factor: int = 1) -> None:\n"
                "        self.factor = factor\n"
                "def make_custom(label: str = 'ok') -> str:\n"
                "    return label\n",
                encoding="utf-8",
            )

            auto = resolve_plugin("./custom.py", root, None)
            self.assertIsInstance(auto, Tool)
            self.assertEqual(auto.schema.name, "auto_tool")

            with_kwargs = resolve_plugin(
                {"use": "./custom.py", "factor": 5}, root, None
            )
            self.assertEqual(with_kwargs.factor, 5)

            explicit_sym = resolve_plugin(
                {"use": "./custom.py:make_custom", "label": "hi"}, root, None
            )
            self.assertEqual(explicit_sym, "hi")

            explicit_tool = resolve_plugin("./custom.py:auto_tool", root, None)
            self.assertIs(explicit_tool, auto)

            stdlib_mod = resolve_plugin("pathlib:Path", root, None)
            self.assertIsInstance(stdlib_mod, Path)

    def test_load_config_parent_abs_at_files_and_explicit_plugins_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            abs_file = root / "abs.txt"
            abs_file.write_text("abs-body", encoding="utf-8")
            (root / "parent.txt").write_text("parent-body", encoding="utf-8")
            custom_plugins = root / "custom_plugins"
            custom_plugins.mkdir()
            sub = root / "sub"
            sub.mkdir()
            cfg_path = sub / "agent.toml"
            cfg_path.write_text(
                f'plugins_dir = "../custom_plugins"\n'
                f'p1 = "@../parent.txt"\n'
                f'p2 = "@{abs_file.resolve()}"\n',
                encoding="utf-8",
            )

            cfg = load_config(cfg_path)
            self.assertEqual(cfg["p1"], "parent-body")
            self.assertEqual(cfg["p2"], "abs-body")
            self.assertEqual(cfg["_plugins_dir"], custom_plugins.resolve())

    def test_resolve_plugin_create_plugin_local_pkg_and_noncallable_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_pkg = root / "local_pkg"
            local_pkg.mkdir()
            (local_pkg / "dep.py").write_text("TAG = 'pkg-ok'\n", encoding="utf-8")
            (local_pkg / "__init__.py").write_text(
                "from .dep import TAG\n"
                "def create(suffix: str = '') -> str:\n"
                "    return f'{TAG}{suffix}'\n",
                encoding="utf-8",
            )

            (root / "inst_mod.py").write_text(
                "from harness import ToolSchema\n"
                "class FakeAttr:\n"
                "    schema = ToolSchema('fake', 'd', {'type': 'object'})\n"
                "    run = 'not-callable'\n"
                "decoy = FakeAttr()\n"
                "plugin = {'kind': 'singleton'}\n",
                encoding="utf-8",
            )

            self.assertEqual(
                resolve_plugin({"use": "./local_pkg", "suffix": "!"}, root, None),
                "pkg-ok!",
            )
            self.assertEqual(
                resolve_plugin("./inst_mod.py", root, None),
                {"kind": "singleton"},
            )

    def test_extends_resolves_parent_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom_plugins = root / "alt_plugins"
            custom_plugins.mkdir()
            (root / "agents").mkdir()
            (root / "agent.toml").write_text(
                'plugins_dir = "./alt_plugins"\n'
                'workspace = "."\n'
                "[store]\n"
                'use = "stores.jsonl"\n'
                'path = "./sessions"\n',
                encoding="utf-8",
            )
            child = root / "agents" / "child.toml"
            child.write_text('extends = "../agent.toml"\n', encoding="utf-8")

            cfg = load_config(child)
            self.assertEqual(cfg["_plugins_dir"], custom_plugins.resolve())
            self.assertEqual(Path(cfg["workspace"]), root.resolve())
            self.assertEqual(Path(cfg["store"]["path"]), (root / "sessions").resolve())


if __name__ == "__main__":
    unittest.main()
