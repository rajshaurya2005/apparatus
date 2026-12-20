# Configuration & Plugin Loader

Lives in `harness/loader.py` and `harness/workspace.py`. One declarative TOML file wires the entire agent with explicit opt-in only.

## Config Loading (`load_config`)

- **TOML only** (`tomllib`, Python 3.11+ stdlib).
- **Inheritance (`extends`):** Recursively loads parent relative to the child config's directory (detects cycles) and deep-merges dicts via `deep_merge()` (lists replace parent lists completely).
- **Per-file path resolution:** Relative `plugins_dir`, `workspace`, and `store.path` values resolve against the directory of the TOML file that declared them.
- **File reads (`@./`, `@../`, `@/`):** String values starting with `@./`, `@../`, or `@/` read UTF-8 file contents relative to the declaring config file. Loaded file text is **not** subject to `${ENV}` substitution.
- **Strict env expansion:** `${VAR_NAME}` (`[A-Za-z_][A-Za-z0-9_]*`) expands in all config string values; missing variables raise `ValueError` immediately.
- **Internal metadata:** Injects `_base_dir` (config parent dir) and `_plugins_dir` (explicit `plugins_dir` if set, otherwise walks upward from `_base_dir` to the nearest `plugins/` directory).

## Resolution Flow

```mermaid
flowchart TD
    Cfg["load_config(path)"] --> Parse["tomllib.loads"]
    Parse --> Ext{"Has extends?"}
    Ext -- "Yes" --> Merge["Recursive load + deep_merge (lists replace)"]
    Ext -- "No" --> Expand
    Merge --> Expand["Expand @file + strict ${ENV}"]
    Expand --> PDir["Resolve _plugins_dir (explicit or walk-up)"]

    Spec["resolve_plugin(spec, base_dir, plugins_dir)"] --> ParseSpec["Parse mod_ref + optional :Symbol + kwargs"]
    ParseSpec --> IsLocal{"Starts with . or / ?"}
    IsLocal -- "Yes" --> LoadLocal["Load .py or dir/__init__.py as _mh_local_<hash>"]
    IsLocal -- "No" --> CheckWS{"Exists in plugins_dir?"}
    CheckWS -- "plugins/<path>.py" --> LoadWS["Load as _mh_<root_hash>.<slot>.<name>"]
    CheckWS -- "plugins/<path>/__init__.py" --> LoadWSPkg["Load package with submodule_search_locations"]
    CheckWS -- "No" --> LoadPkg["importlib.import_module(mod_ref)"]

    LoadLocal --> Extract
    LoadWS --> Extract
    LoadWSPkg --> Extract
    LoadPkg --> Extract

    Extract{"Export Extraction"} --> HasSym{"Has :Symbol?"}
    HasSym -- "Yes" --> RetSym["getattr(mod, Symbol) — call if callable or kwargs"]
    HasSym -- "No" --> HasTools{"No kwargs & Tool instances?"}
    HasTools -- "Yes" --> RetTools["Return Tool or list[Tool]"]
    HasTools -- "No" --> RetFactory["Instantiate create / Plugin / plugin (**kwargs)"]
```

## Unified Copy-In Plugin Ownership

All plugins — starter, custom, and remote — live in workspace `plugins/{providers,tools,hooks,stores,extensions}/`:

- `harness/` packages zero runtime plugins; `harness/_templates/` holds static non-imported templates copied once by `harness init`.
- **Dual shape per slot:**
  - Single file: `plugins/tools/read.py` (optional PEP 723 `# /// script` `dependencies = [...]` header).
  - Folder package: `plugins/tools/my_tool/__init__.py` (+ optional `plugin.toml` with `slot`, `name`, `dependencies`).
- No `__init__.py` is needed inside `plugins/` or `plugins/<slot>/`.
- **Isolated synthetic namespaces:** Workspace modules load under `_mh_<sha256(plugins_dir)[:8]>.<slot>.<name>`, preventing collisions with `site-packages` while preserving relative imports and `get_type_hints()`.

## Entry Syntax & Slots

- **Single-instance slots:** `[provider]` (required), `[store]` (optional; defaults to `_MemoryStore`).
- **Multi-instance slots:** `tools = [...]`, `hooks = [...]`, `extensions = [...]`.
- Entries accept either string shorthand (`"tools.read"`) or table form (`{ use = "tools.shell", timeout = 30 }`, forwarding extra keys as `**kwargs`).

## Lockfile & CLI Plugin Lifecycle

`plugins.lock.json` tracks provenance (`origin`: `"starter"` or `"git@<url>"`), `path`, and declared `deps`. Hand-written plugins need no lockfile entry (shown as `custom`).

| Command | Behavior |
| :--- | :--- |
| `harness init [path] [--force]` | Copies starter plugins, configs, prompt, skill, and workspace `AGENTS.md`; writes `plugins.lock.json` |
| `harness plugin list` | Lists plugins with `shape` (`file`/`dir`), `origin`, `active_in` config refs, and declared `deps` |
| `harness plugin add <src> [--slot S] [--force]` | Copies starter, local path, or git URL into `plugins/` (strips `.git/`), updates `plugins.lock.json` and `agent.toml`, and prints declared deps (does not invoke `pip`/`uv`) |
| `harness plugin rm <slot.name> [--force]` | Deletes plugin from `plugins/`, removes lockfile entry, surgically edits `agent.toml` (re-parsed with `tomllib`), reports orphaned deps (`--force` required for active `[provider]`) |
| `harness plugin prune` | Deletes locked plugins not referenced in `agent.toml` or `agents/*.toml` (preserves untracked custom plugins) |

## Config Examples

```toml
# agent.toml
system_prompt = "@./prompts/default.md"
max_turns = 25

tools = [
  "tools.read",
  "tools.write",
  "tools.edit",
  { use = "tools.shell", timeout = 30 },
  { use = "tools.subagent", max_depth = 2, profiles = { researcher = "./agents/researcher.toml", quick = { tools = ["tools.read"], max_turns = 5 } } }
]

hooks = [{ use = "hooks.logger", level = "info" }]
extensions = [{ use = "extensions.skills", dir = "./skills" }]

[provider]
use = "providers.openai_compat"
model = "gpt-5"
base_url = "https://api.openai.com/v1"
api_key = "${OPENAI_API_KEY}"

[store]
use = "stores.jsonl"
path = "./sessions"
```

```toml
# agents/researcher.toml
extends = "../agent.toml"
system_prompt = "You are a thorough researcher. Inspect files and report concise findings."
max_turns = 10

tools = ["tools.read"]
```
