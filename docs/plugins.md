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
