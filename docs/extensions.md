# Extensions

Lives in `plugins/extensions/`. Stateful bundles requiring async startup/teardown or registering multiple `Tool`s and `Hook`s together.

## Protocol (`harness/protocols.py`)

```python
@runtime_checkable
class Extension(Protocol):
    async def setup(self, harness: Any) -> None: ...
    async def teardown(self) -> None: ...
```

- Use `async with Harness.from_config(...) as h:` to keep extensions alive across multiple runs; single-shot `stream()` / `run()` / `run_sync()` auto-start and auto-close when not started.
- Inside `setup(harness)`, call `harness.add_tool(tool)` (unique names enforced) and `harness.add_hook(hook)`.
- `teardown()` runs in reverse registration order and removes extension-added tools and hooks.

## Starter Extensions (`plugins/extensions/`)

### 1. `extensions.skills` (`plugins/extensions/skills.py`)

Progressive-disclosure `SKILL.md` playbooks — zero skill logic in core.

- **Init:** `Plugin(dir: str = "./skills")`
- **Discovery (`setup`):** Resolves `dir` relative to `harness.config["_base_dir"]` (falling back to `harness.workspace`), scans `<dir>/*/SKILL.md`, and parses `---` frontmatter (`name`, `description`; defaults `name` to directory name).
- **Index injection:** When skills are found, registers a `before_model` hook prepending a compact catalog as a `system` message.
- **On-demand loading:** Registers `load_skill(name: str) -> str` returning the full `SKILL.md` contents (or `"Unknown skill: <name>"`).
- **Teardown:** Clears the cached skill index.

```toml
extensions = [
  { use = "extensions.skills", dir = "./skills" }
]
```

### 2. `extensions.mcp` (`plugins/extensions/mcp.py`)

Connects external Model Context Protocol servers (optional extra: `mcp`).

- **Init:** `Plugin(command=None, url=None, prefix="", env=None, headers=None)` (requires exactly one of `command` or `url`).
- **Transports:**
  - `command`: local MCP `stdio` subprocess (`StdioServerParameters`).
  - `url`: uses SSE directly when the path ends with `/sse`; otherwise tries Streamable HTTP first and falls back to SSE.
- **`setup(harness)`:** Opens transport + `ClientSession`, calls `initialize()` and `list_tools()`, wraps each remote tool as `f"{prefix}{remote.name}"` converting text/image/audio/resource blocks into `str | list[Text | Media]`, and registers via `harness.add_tool(...)`.
- **`teardown()`:** Closes `AsyncExitStack` to cleanly terminate subprocesses or HTTP sessions.

```toml
extensions = [
  { use = "extensions.mcp", command = ["npx", "-y", "@modelcontextprotocol/server-filesystem", "."] },
  # { use = "extensions.mcp", url = "http://localhost:8080/mcp", prefix = "remote_" },
]
```
