# Security Policy

## Threat Model & Unsandboxed Tools

`apparatus` is an intentionally minimal, zero-dependency core. **Core and starter plugins perform zero sandboxing, containerization, approval prompting, or path-escape jailing.**

- **`tools.shell`** executes arbitrary commands via `asyncio.create_subprocess_shell` with the full OS privileges and environment of the calling process.
- **`tools.read` / `tools.write` / `tools.edit`** resolve relative paths against `ctx.workspace`, but do not block absolute paths or `..` traversal.
- **`agent.toml` plugins & MCP servers** run local Python code or spawned commands with full process permissions.

For untrusted prompts, models, or repositories:
1. Run `harness` inside an isolated OS sandbox (Docker, VM, bubblewrap, or dedicated unprivileged user).
2. Add a `before_tool` [`Hook`](docs/hooks.md) returning `Deny(...)` to gate destructive tools or enforce workspace path confinement (see [`examples/approval_hook.py`](examples/approval_hook.py)).
3. Remove unused tools from `agent.toml` (`tools = [...]` is strictly opt-in).

## Supported Versions

| Version | Supported |
| :--- | :---: |
| `0.1.x` | Yes |

## Reporting a Vulnerability

Do **not** open a public GitHub issue for security vulnerabilities. Report privately via:
- **GitHub Security Advisories:** <https://github.com/rajshaurya2005/apparatus/security/advisories/new>
- **Email:** rajshaurya.online@gmail.com

Include reproduction steps, affected version, and impact. Expect an initial response within 72 hours.
