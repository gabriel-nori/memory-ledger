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
