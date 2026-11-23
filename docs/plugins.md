# Brain plugins

A brain plugin extends the brain with code the owner installs: a directory
under `<home>/plugins/<id>/` with a manifest and, optionally, a Python module
whose `register(ctx)` receives a permission-gated API. Not to be confused with
the Claude Code plugin that installs the brain (`skills/`, `hooks/`).

The contract the phases are built against is
[contrato-plugins-2026-11.md](contrato-plugins-2026-11.md).

## Núcleo

The core (phase 1) lives in `scripts/plugins/` (stdlib only) and is driven by
`scripts/plugin.py`.

### Manifest

`plugin.yaml` (or `plugin.yml` / `plugin.json`) at the plugin's root:

```yaml
id: slack-digest            # [a-z0-9-], unique, at most 64 chars
name: Slack digest
version: 0.1.0              # semver, as a string
api: 1                      # the ctx contract version this engine speaks
entry: main.py              # module with register(ctx); optional
description: Daily digest   # optional
permissions:                # everything the plugin may ever ask for
  - net:api.slack.com
  - task.write
config:                     # optional defaults; the owner can override them
  channel: general
hooks: []                   # phase 3
ui: []                      # phase 4
triggers: []                # phase 5
```

The YAML is a small subset parsed with the standard library, the same on every
machine: block mappings and lists (including lists of mappings), flow `[]`,
`{}`, `[a, b]`, quoted and plain scalars, `#` comments. Anchors, tags and
multi-line scalars are refused; write `plugin.json` for anything richer. An
invalid manifest refuses the installation, with every problem listed.

### Permissions

Names: `net[:host]`, `fs.read[:path]`, `fs.write[:path]`,
`subprocess[:cmd]`, `token.read[:name]`, `message.send[:channel]`,
`node.write`, `task.write`. A plugin may only ever get what its manifest
declares; a call for anything else is blocked without asking.

Each (plugin, permission, scope) is `undecided`, `allow_always` or
`block_always` (`<home>/plugins/_permissions.json`). The most specific
decision covering a call wins: an exact scope beats a path prefix
(`fs.read:/a` covers `/a/b`), which beats an unscoped decision; at the same
specificity, block wins. Hosts match exactly.

An undecided permission:

- **interactive** (someone at a screen): the call files a request in
  `<home>/plugins/_pending.json` and waits up to 120 s for the owner's answer
  — `allow_once`, `allow_always`, `block_once` or `block_always`. No answer
  blocks this once. "Once" is never saved. Until the popup (phase 2), answer
  from the CLI: `plugin.py pending`, then
  `plugin.py permit --pending <id> [--once]` or `plugin.py block --pending <id> [--once]`;
- **headless** (a trigger, an agent with no screen): blocked this once, and a
  task "Plugin X pediu Y" lands in the owner's inbox (one open task per
  plugin and permission), naming the commands that decide it.

`plugin.py permit <id> <perm>` / `block <id> <perm>` decide ahead of time;
`revoke <id> [perm]` returns to undecided. Every decision and every use is
appended to `<home>/plugins/_audit.jsonl` (`plugin.py audit`).

### The `ctx` API (api: 1)

`register(ctx)` receives:

| Call | Permission |
|---|---|
| `ctx.net.get(url, params=, headers=, timeout=)` / `ctx.net.post(url, data=, json_body=, headers=, timeout=)` → `Response(status, headers, body, url)` with `.text` and `.json()` | `net:<host>`, asked again for a redirect to another host |
| `ctx.fs.read(path, binary=False)` / `ctx.fs.write(path, data)` | `fs.read:<path>` / `fs.write:<path>` on the real path (symlinks resolved); a relative path lands in `<home>/plugins/_data/<id>/` |
| `ctx.run(cmd, args, timeout=, input=, cwd=)` → `{returncode, stdout, stderr}`, never a shell | `subprocess:<cmd>` |
| `ctx.token(name)` — from `MEMORY_LEDGER_PLUGIN_TOKEN_<NAME>` | `token.read:<name>` |
| `ctx.messages.send(channel, text)` — Slack, with the trigger config's bot token | `message.send:<channel>` |
| `ctx.nodes.add(type, title, body, props, status, due)`; `ctx.nodes.search(q, type=, limit=)`, `ctx.nodes.get(id)` | `node.write` (add only) |
| `ctx.tasks.add(title, body, due, props)`, `ctx.tasks.list(status, limit)`, `ctx.tasks.complete(id, note)` | `task.write` |
| `ctx.log(msg)` (`_logs/<id>.log`), `ctx.config` (manifest defaults + the owner's values), `ctx.store` (`get/set/delete/keys/all`, `_store/<id>.json`) | none |
| `ctx.register(kind, name, fn, **meta)` — offer a hook, action or trigger type to the phases that consume them | none |

Nodes and tasks a plugin creates carry `props.plugin = <id>`. A refused call
raises `PermissionBlocked` (a `PluginError`).

**Not a sandbox.** A plugin runs in the brain's Python process; one that
imports `socket` directly goes around `ctx`. Permissions govern only what goes
through `ctx`. The evaluation at install time lists every bypass it can see.

### Evaluation and installation

`plugin.py install <zip|dir|url>`:

1. unpacks or copies the source into a new, empty staging directory under
   `<home>/plugins/_staging/` — nothing from it is executed. A zip is refused
   on path traversal, absolute paths, symbolic links, more than 500 files or
   more than 20 MB (packed or unpacked, counted while reading rather than
   trusted from the headers); a directory on the same limits and on any link.
   A URL must be http(s) and point at a zip (git repositories are phase 6).
   A manifest inside a single top-level folder (GitHub's archive shape) is found;
2. validates the manifest;
3. evaluates the code without importing it (AST) and writes
   `<home>/plugins/_eval/<id>.json`:
   `{id, version, risk, findings[], declared, detected, files, sha256, ts}`.
   `high` findings are ways around `ctx` (`socket`, `urllib`, `http`,
   `requests`, `subprocess`, `os.system`/`exec*`/`spawn*`, `ctypes`,
   `eval`/`exec`/`compile`/`__import__`, `importlib`, `pickle`, native
   binaries, `.pyc`, unparseable files); `medium` ones are `open()` outside
   `ctx.fs`, a permission with no scope, or a `ctx` call the manifest does not
   declare (it would always be blocked). `detected` lists what the code uses,
   `via: ctx` or `via: direct`;
4. prints the report and **asks the owner to approve** (`--yes` exists for
   tests and scripts; a non-interactive run without it refuses);
5. moves an installed version to `<home>/plugins/_backup/<id>/<version>/` and
   the new one to `<home>/plugins/<id>/`, **disabled**.

`plugin.py evaluate <source>` prints the report without installing.
`plugin.py enable <id>` turns it on — only if the files on disk still hash to
what was approved. `plugin.py rollback <id> [--version V]` puts the newest (or
the named) backup back, backing up the current one first, and leaves it
disabled. `plugin.py remove <id>` moves the plugin to
`_backup/<id>/<version>-removed-<ts>/` and revokes its decisions; nothing is
deleted, and its `_data`, `_store` and `_logs` stay.

### Loading

`loader.load_all()` loads every `enabled` plugin: it re-hashes the files
against the approved hash, imports the entry as `brain_plugin_<id>.<module>`
in a package rooted at the plugin directory (relative imports work; nothing
from the plugin can shadow a stdlib or engine module; no bytecode is written
into it), and calls `register(ctx)`. A plugin whose manifest, hash, import or
`register` fails — `SystemExit` included — is marked `failed` with the error
in `_state.json` and never loaded again until re-enabled. The engine never
sees the exception. `plugin.py load` runs this once and reports.

`SECOND_BRAIN_NO_PLUGINS=1` (or `MEMORY_LEDGER_NO_PLUGINS=1`) turns plugins
off: nothing is loaded. `serve.py --no-plugins` and `graph.py --no-plugins`
set it for themselves and every child process; hooks read the variable.

### The CLI

`scripts/plugin.py` prints JSON on stdout; the report and the approval prompt
go to stderr.

```bash
python3 scripts/plugin.py evaluate ./my-plugin       # the report, installs nothing
python3 scripts/plugin.py install ./my-plugin.zip    # asks y/N in a terminal
python3 scripts/plugin.py enable my-plugin
python3 scripts/plugin.py list | show <id> | permissions <id>
python3 scripts/plugin.py permit <id> net:api.slack.com     # allow always
python3 scripts/plugin.py block <id> subprocess             # block always
python3 scripts/plugin.py revoke <id> [perm]                 # back to undecided
python3 scripts/plugin.py pending                            # waiting calls
python3 scripts/plugin.py permit --pending p-1a2b3c [--once]
python3 scripts/plugin.py block --pending p-1a2b3c [--once]
python3 scripts/plugin.py config <id> channel=general limit=10
python3 scripts/plugin.py audit --plugin <id> --limit 50
python3 scripts/plugin.py disable | rollback [--version V] | remove <id>
python3 scripts/plugin.py load                               # load once, report
```
