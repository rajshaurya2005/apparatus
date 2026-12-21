# Configuration & Plugin Loader

Lives in `harness/loader.py` and `harness/workspace.py`. Declarative TOML (`tomllib`) with explicit opt-in only.

## Config Resolution (`load_config`)

- **Inheritance (`extends`):** Recursively loads parent relative to the child config's directory (cycle-checked) and deep-merges dicts via `deep_merge()` (lists replace parent lists).
- **Per-file path resolution:** Relative `plugins_dir`, `workspace`, and `store.path` resolve against the declaring TOML file's directory.
- **File reads (`@./`, `@../`, `@/`):** Reads UTF-8 contents relative to the declaring config file. Loaded text is **not** subject to `${ENV}` expansion.
- **Strict env expansion:** `${VAR_NAME}` (`[A-Za-z_][A-Za-z0-9_]*`) expands across config strings; unset variables raise `ValueError`.
- **Injected metadata:** `_base_dir` (config parent dir) and `_plugins_dir` (explicit `plugins_dir` or nearest ancestor `plugins/` directory).

## Plugin Resolution Flow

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

## Plugin Packaging & Isolation

- **Slots:** Single-instance `[provider]` (required), `[store]` (optional); multi-instance `tools`, `hooks`, `extensions`. Entries accept `"slot.name"` or `{ use = "slot.name", ... }` (extra keys forwarded as `**kwargs`).
- **Dual shape per slot:** Single file `plugins/<slot>/<name>.py` (optional PEP 723 `# /// script` deps header) or folder `plugins/<slot>/<name>/__init__.py` (optional `plugin.toml` with `slot`, `name`, `dependencies`). No `__init__.py` needed in `plugins/` or `plugins/<slot>/`.
- **Synthetic namespaces:** Workspace modules load under `_mh_<sha256(plugins_dir)[:8]>.<slot>.<name>`, preventing `site-packages` collisions while preserving relative imports and `get_type_hints()`.

## Lockfile & Workspace Lifecycle (`harness/workspace.py`)

- `plugins.lock.json` records `origin` (`"starter"` or `"git@<url>"`), `path`, and declared `deps`. Untracked plugins are treated as `custom` and never touched by `harness plugin prune`.
- `harness plugin add` strips `.git/` and prints declared deps without invoking `pip`/`uv`.
- `harness plugin rm` surgically edits `agent.toml` (re-validated via `tomllib`), reports orphaned deps, and requires `--force` to remove an active `[provider]`.
- See [`../README.md`](../README.md#cli-reference) for CLI syntax and [`../agent.toml`](../agent.toml) / [`../agents/researcher.toml`](../agents/researcher.toml) for config examples.
