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
python3 scripts/plugin.py init my-plugin --dir .      # scaffold a new plugin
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

## Writing a plugin

Start from the scaffold or the worked example. The `create-plugin` skill walks
through it with you: scaffold, minimal permissions, `.brain/` folder, evaluation,
and stops before installing.

```bash
python3 scripts/plugin.py init my-plugin --dir .     # manifest + main.py, no permissions
cp -r docs/examples/plugin-hello ./hello             # or start from the example
python3 scripts/plugin.py evaluate ./my-plugin       # read the report first
python3 scripts/plugin.py install ./my-plugin        # approve; it lands disabled
python3 scripts/plugin.py enable my-plugin
python3 scripts/plugin.py permit my-plugin task.write
```

[`docs/examples/plugin-hello/`](examples/plugin-hello) is the smallest useful
plugin: one `message.receive` hook that turns "todo: ..." into a task, one UI
button, one permission (`task.write`). It is covered end to end by
`tests/test_plugins_e2e.py`.

The pieces, each documented in the module that owns it:

- **Hooks** (phase 3, `scripts/plugins/hooks.py`): `message.receive|send`
  (before can change or stop), `node.*`, `task.*`, `rule.match`, `skill.run`,
  `turn.start|end`, `settings.section`. 5 s per hook; a hook that fails
  isolates its plugin. Declare them under `hooks:` and register with
  `ctx.register("hook", name, fn)`.
- **Declarative UI** (phase 4, `scripts/plugins/ui.py`): `ui:` pages made of
  `text`, `form`, `table`, `list`, `button` blocks. No HTML or JavaScript from
  the plugin; actions are Python registered with `ctx.register("action", ...)`.
- **Triggers** (phase 5, `scripts/plugins/triggers.py`): trigger types the owner
  instantiates with `plugin.py trigger create`; always created switched off.
- **Permission popup and management screen** (phase 2,
  `scripts/brain_api/plugins_api.py`, `frontend/src/features/plugins/`): the
  four answers (`allow_once`, `allow_always`, `block_once`, `block_always`),
  per-plugin permissions, enable/disable, remove, the evaluation report.
- **Repositories** (phase 6, below): install by URL, updates only with the
  owner's approval.

Rule of thumb: a plugin that needs nothing from the owner asks for nothing.
Declare the fewest permissions, scope them (`net:api.slack.com`, not `net`),
and never reach around `ctx` (the evaluation lists every bypass it sees).

## Installing from the page (the contract)

**Plugins → Install plugin** opens three steps: choose the source, read the
evaluation of every plugin in it and pick which to install, see the result. The
interface is in English; a plugin's `name` is shown exactly as its author wrote
it. Translating the interface is a separate feature.

**Sources**: a git repository (`https://…`, `git+https://…`, `….git`), a URL to
a `.zip`, or an uploaded `.zip` (raw body, at most 20 MB). A path on the server
is refused. A source may hold **several plugins** (a repository of plugins, or a
zip of them): every folder with a `plugin.yaml`/`plugin.json`, up to three
levels deep, is a candidate (a folder with a manifest is not searched further;
`node_modules`, `vendor`, `dist`, `build` and hidden folders are skipped; at
most 50). The owner picks which to install; one failing never stops the others.

**Evaluating** (`POST /api/plugin-evaluate`, `POST /api/plugin-upload`) stages
the source once under `_staging/sess-<token>/` (30 minutes), analyses every
candidate (AST only, nothing runs) and returns, per plugin, the manifest data,
the evaluation report, and the contract checks below. Nothing is installed.

**Contract.** A check at level `error` blocks the install (the plugin is listed
but cannot be picked); `warning` and `info` are shown.

| Check | Level | Holds when |
|---|---|---|
| `manifest` | error | parses and validates (id, name, semver `version`, `api` this engine speaks, `entry`, `permissions`, …) |
| `unique-id` | error | no other plugin in the same source has this id |
| `entry` | error | the declared entry parses and defines a top-level `register(ctx)` |
| `python` | error | every `.py` file in the plugin parses |
| `ui` | error | every declared UI page is valid |
| `hooks` | error | every declared hook names a known event |
| `description` | warning | a description is declared |
| `brain-manifest` | warning | `.brain/manifest.json` ships at the plugin root |
| `unknown-keys` | warning | no manifest keys outside the known set |
| `permissions` | warning | what the code uses through `ctx` is declared; no unscoped broad permission |
| `risk` | warning | the evaluation's risk is not high |
| `version` | warning | an installed plugin of this id is replaced by a newer version |
| `source` | warning | an installed plugin of this id came from the same source |

Symbolic links, unsafe paths, more than 500 files or 20 MB are refused while
unpacking, before any check.

**Installing** (`POST /api/plugin-install`, `{session, plugins: [{id, sha256}]}`)
re-evaluates each pick and installs it only if the contract still holds and its
files hash to the `sha256` of the evaluation the owner saw; a mismatch is
refused ("the files are not the ones you reviewed"). Plugins land `disabled`.
A plugin installed from a git repository remembers its `subdir`, so updates
(next section) follow that folder. `POST /api/plugin-install-cancel` discards a
session; an expired one is purged by the next evaluation.

## Repositório (fase 6)

`scripts/plugins/repo.py` installs a plugin from a git repository and watches
it for updates. An update is **never** applied on its own: the owner approves
every one.

### Installing from a URL

```bash
python3 scripts/plugin.py install https://github.com/owner/plugin.git
python3 scripts/plugin.py install git+https://github.com/owner/plugin --ref v1
python3 scripts/plugin.py install ./some/repo.git        # local repository
python3 scripts/plugin.py install <url> --git            # any other https URL
```

A source is cloned when it ends in `.git`, starts with `git+` or `file://`, or
`--git`/`--ref` is given; anything else keeps the zip/dir/url install above.
Only https (http only to this machine), `file://` and local paths are
accepted: ssh, `git://`, `ext::` and a URL with credentials in it are refused.

1. the repository is cloned **bare** into a new, empty directory under
   `<home>/plugins/_staging/` (`--ref` picks a branch or tag; the default
   branch otherwise);
2. the commit is exported with `git archive` into another new, empty
   directory, refusing symbolic links, special files, unsafe paths and the
   same 500-file / 20 MB limits as a zip; a repository over 200 MB is refused;
3. from there it is the ordinary install: manifest, AST evaluation, the
   report, the owner's approval, `disabled`.

Nothing from the repository runs. git is started with the owner's global and
system git config ignored (no hooks, filters, credential helpers or URL
rewrites from there), `core.hooksPath` pointed at nothing, every protocol but
the URL's refused, objects checked on receipt, no submodules, no LFS, no
prompts. The bare clone stays in `<home>/plugins/_repos/<id>.git` for the
updates; `_state.json` gets `origin: git` and
`git: {url, ref, commit, checked_at, last_error, rejected}`.

### Private repositories

The token is the one already configured in the brain: the GitHub token of the
trigger settings (`MEMORY_LEDGER_GITHUB_TOKEN`, or `github.token` in
`<home>/trigger.json`), for the web host of `github.api_url` — github.com, or
a GitHub Enterprise host. It is handed to git only in the child process's
environment, as an `http.<origin>/.extraHeader` (so it goes to that origin
alone), never over plain http to another machine, and never in the URL, the
command line, the repository's config, `_state.json`, a log or an error
message (git's output is scrubbed of it).

Access denied — 401/403, git asking for a password, or GitHub's 404 for a
repository the token cannot see — is reported as `error_kind:
private_no_access`, "privado sem acesso", saying whether a token is
configured for that host.

### Updates: always the owner's decision

```bash
python3 scripts/plugin.py repo check [<id>]               # fetch now
python3 scripts/plugin.py repo check --due --every 21600  # the periodic job
python3 scripts/plugin.py repo updates                    # what is waiting
python3 scripts/plugin.py repo apply <id> [--yes]         # approve one
python3 scripts/plugin.py repo reject <id>                # turn it down
```

`repo check` runs `git fetch` for the tracked ref. When the commit moved, the
new tree is exported and evaluated with the same AST evaluation, compared with
the installed report — files added, changed and removed, findings that are
new, permissions added or removed, what the code is newly seen using, the
risk before and after — and with the commits in between (a force-push is
flagged `history_rewritten`). The result goes to `<home>/plugins/_updates.json`
and one task "Plugin X tem atualização" lands in the owner's inbox, with the
commands to approve or reject. The installed plugin is not touched.

`repo apply` exports the stored commit again, refuses it unless the files
hash to what was evaluated, shows the update and the report and asks; on yes
it is an ordinary update: the old version to `_backup/`, the new one
`disabled` (enable it again). `repo reject` remembers the commit so it is not
offered again; a newer one is. An update whose manifest changed the plugin's
id, or is invalid, is listed but cannot be applied.

The periodic job is `repo.run_due(every_s)` (default every 6 h, at most once
per interval, stamped in `<home>/plugins/_repo_check.json`; nothing while
plugins are turned off). Run it from cron/launchd with
`plugin.py repo check --due`, or in a server thread with
`repo.loop(stop_event)`.
