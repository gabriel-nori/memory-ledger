---
name: create-plugin
description: Build a brain plugin with the owner, from the idea to a folder that evaluates clean and installs from the Plugins page. Use for "create a plugin", "I want a plugin that...", "scaffold a plugin", "add a hook/page/trigger to a plugin", or fixing a plugin that fails the install contract. Scaffolds the manifest and entry, keeps permissions minimal, ships the `.brain/` folder, runs the evaluation and stops before installing.
---

# create-plugin

A conversation that ends in one folder: a plugin the owner understands, that
evaluates with no blocking check, declares the fewest permissions it can, and
ships its `.brain/` folder. The manifest, the `ctx` API and the install
contract are in [`docs/plugins.md`](../../docs/plugins.md); this skill is how the
owner gets a plugin without reading that first.

## When to use

The owner wants the brain to do something no built-in does, and it is code: react
to a message or a task, show a page with a button, offer a trigger type. Or they
have a plugin that the Install screen refuses and want it fixed.

Not for a polling watcher that only needs a schedule and a request
(`custom-trigger-builder`), and not for a rule or a skill that lives in the brain
only (`learn-skill`).

## Given

- **What the plugin does and when**, in the owner's words: which event starts it
  (a hook, a button, a trigger), and what it may touch.
- **The CLI**, `python3 "$CLAUDE_PLUGIN_ROOT/scripts/plugin.py"`: `init` scaffolds
  a folder, `evaluate` reports without installing, `install` is the owner's call.
- **The contract the Install screen enforces**, listed in `docs/plugins.md`
  under "Installing from the page": manifest, unique id, `register(ctx)` in the
  entry, Python that compiles, valid UI pages, known hook events. Warnings: a
  description, `.brain/manifest.json`, known keys only, declared permissions,
  risk not high.
- **Defaults**: the interface and the manifest text are in English; a
  translation is a separate feature. A plugin's `name` is shown as written.
- **Where it goes**: a new folder chosen with the owner, never inside `<home>/plugins/`,
  which only `install` writes to.
- **An existing plugin**, when this is a fix: its folder and the report from
  `plugin.py evaluate <folder>`.

## Rules honored

Ask the genome before scaffolding (§5.2):

```
python3 "$CLAUDE_PLUGIN_ROOT/scripts/graph.py" match-rules "create a new brain plugin that <what it does>"
```

Accountable for: `rule_s1_how-to-respond-the-focus-contract-non-ne`, and
whatever `match-rules` returns about shipping a `.brain/` manifest with a plugin.

Rule classes this skill touches, resolved from the owner's genome:

- **outward-text**: a plugin that sends a message or writes a PR body
  produces text under the owner's name; whatever the genome says about it holds
  for the plugin's defaults too.
- **personal-material**: nothing personal goes into the manifest, the `.brain/`
  folder or the plugin's code.
- **durable-storage**: where a rule shipped by the plugin is allowed to live.

## Depends on

See [`docs/skill-dependencies.md`](../../docs/skill-dependencies.md) (CONVENTIONS §5a).

- **Requires:** none.
- **Optional (enriching):** `recall`, for what the brain already knows about the
  service or the workflow the plugin automates.
- **Optional (ordered):** `learn-skill`, offered after the plugin exists, for a
  procedure worth keeping in the brain beyond the plugin.
- **Reads:** `scripts/plugin.py evaluate` output, `docs/plugins.md`, the plugin
  folder being edited.
- **Writes:** one plugin folder (`plugin.yaml`, the entry, `.brain/`) at a path
  the owner chose. No node, and nothing under `<home>/plugins/`.

## Deliverables

- **The owner agreed on the plugin before it was written**: what starts it,
  what it does, and what it may touch, in plain words, with the permission list
  derived from that and not the other way round.
- **The folder has a valid manifest and an entry** with a top-level
  `register(ctx)`, scaffolded by `plugin.py init` and edited from there.
- **Permissions are the fewest and the narrowest**: each one is scoped
  (`net:api.example.com`, not `net`), each one is used by the code, and the
  owner was told what each lets the plugin do.
- **Nothing reaches around `ctx`.** The evaluation shows no `high` finding that
  the plugin does not need, and any finding left was explained to the owner.
- **`.brain/` ships**: `.brain/manifest.json` lists every skill and rule the
  plugin offers (`{"plugin", "skills": [{"name", "file"}], "rules": [{"id",
  "title", "file", "scenario", "non_negotiable"}]}`), every listed file exists,
  and each rule file has THE RULE, WHY and HOW TO APPLY. A plugin with no skill
  or rule still ships the manifest, with empty lists.
- **`plugin.py evaluate <folder>` ran and its report was shown**: risk, findings,
  what the code uses against what the manifest declares.
- **The folder passes the Install contract**: no blocking check fails, and every
  warning was either fixed or told to the owner.
- **The install was left to the owner**: the folder path and the next step were
  given, from the Plugins page or the CLI.
- **The plugin is in English by default**: manifest text, page labels and
  messages, unless the owner said otherwise for this plugin.

## Judged against

- **`plugin.py evaluate <folder>` exits 0** and its manifest section has no error.
- **Every permission in the manifest appears in the code through `ctx`**, and
  every `ctx` call the code makes is declared.
- **`.brain/manifest.json` parses**, and each file it names exists.
- **No secret, token, personal name or private path** is in any file written.
- **The plugin is not installed or enabled** by this skill; `<home>/plugins/` is
  unchanged.
- **The owner could say back** what the plugin does and what it may touch.

## Guardrails — must not

- **Must not install, enable or permit anything for the owner.** Installing runs
  through the owner's approval of the evaluation, and a permission is theirs to
  grant; granting one for them hides the thing the gate exists to show.
- **Must not declare a permission the code does not use, or a broad one for
  convenience.** An unscoped `net` or `fs.write` is access to everything, and
  the owner reads the manifest to decide.
- **Must not use `socket`, `urllib`, `requests`, `subprocess`, `eval`, `exec`,
  `pickle` or `ctypes` to get around `ctx`.** The evaluation marks them `high`,
  and a plugin that needs one belongs in front of the owner with the reason.
- **Must not write into `<home>/plugins/`** or edit another plugin's files; that
  folder is the installer's, and a hand-edited plugin fails the hash it was
  approved with.
- **Must not put a secret's value in the manifest, the config defaults or the
  code.** Name the secret, and say where the owner supplies it.
- **Must not leave out `.brain/`.** Without it the brain cannot import the
  plugin's skills and rules under supervision.
- **Must not copy personal or company material into a manifest or a rule** that
  ships to others.

## Reply (focus contract)

The folder path, what the plugin does in one sentence, its permissions in plain
words, the evaluation's risk and any warning left, and the one next step: review
the report and install it from Plugins → Install plugin.

> Created `slack-digest` in `~/plugins/slack-digest`. A daily hook builds a
> digest task from your open items. It asks for `task.write` and nothing else.
> Evaluation: low risk, no blocking checks, one warning (no description yet,
> added). It ships `.brain/manifest.json` with no rules. Next: Plugins →
> Install plugin, pick the folder's zip or repo, read the report, approve.
