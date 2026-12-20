# Architectural Boundaries — What Core Leaves Out

Capabilities common in specialized agent frameworks that are **intentionally excluded from core** to keep `harness/` tiny, zero-dep, and general-purpose. Each maps cleanly onto the 5 plugin interfaces or an external consumer with zero core changes.

| Capability | Target Layer | Mapping |
| :--- | :--- | :--- |
| **Provider Retries & Fallback Routing** | `plugins/providers/` | Wrapper `Provider` (`providers.retry` / `providers.router`) delegating to inner providers |
| **Workspace Path Jail & Sandboxing** (`bubblewrap`, Docker) | `plugins/hooks/` or `plugins/tools/` | `before_tool` hook returning `Deny`, or sandboxed shell tool plugin |
| **Approval / Permission Gates** | `plugins/hooks/` | `before_tool` hook prompting or denying destructive calls (see [`../examples/approval_hook.py`](../examples/approval_hook.py)) |
| **Context Compaction & Output Truncation** | `plugins/hooks/` | `before_model` summarizes old turns; `after_tool` truncates/spills oversized output |
| **Doom-Loop & Token/Cost Circuit Breakers** | `plugins/hooks/` | Track repeated calls or cumulative `Usage`, returning `Deny` on threshold |
| **Prompt Caching Breakpoints** | `plugins/providers/` + `Message.meta` | Annotate messages via `Message.meta` (supported by `providers.anthropic`) |
| **Checkpointing & Git Worktrees** | `plugins/extensions/` or `plugins/hooks/` | Snapshot workspace per turn; isolate parallel subagents via `RunContext.workspace` |
| **Plan Mode & Verification Loops** | `plugins/hooks/` | `before_tool` blocks mutating tools; `after_tool` runs lint/tests after edits |
| **Cross-Session Memory (Vector DB / Notes)** | `plugins/extensions/` | `before_model` injection hook + memory read/write tools |
| **Background Daemons / Tasks** | `plugins/extensions/` | Async `spawn`/`status`/`kill` tools + subprocess cleanup in `teardown()` |
| **Shell-Script Hooks** | `plugins/hooks/` | Subprocess wrapper implementing `Hook.on()` |
| **GUI / TUI / HTTP / SSE Server** | External consumer | Consumes `harness.stream()` directly (see [`../examples/stream_server.py`](../examples/stream_server.py)) |
