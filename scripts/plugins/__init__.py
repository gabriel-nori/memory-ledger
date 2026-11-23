"""Brain plugins: the engine side (docs/plugins.md, docs/contrato-plugins-2026-11.md).

A brain plugin is a directory under `<home>/plugins/<id>/` with a manifest
(`plugin.yaml` or `plugin.json`) and, optionally, a Python entry module whose
`register(ctx)` receives the permission-gated `ctx` API.

Modules (stdlib only, like the rest of the engine):

- `manifest`    parse and validate the manifest; permission names
- `registry`    paths, `_state.json`, atomic JSON I/O with a file lock
- `permissions` decisions, pending requests, the audit log, `check()`
- `ctx`         the API handed to `register(ctx)`; every call goes through `check()`
- `evaluate`    static analysis of a plugin's files (AST, never imported)
- `install`     zip/dir/url install, approval, update backups, rollback, uninstall
- `loader`      load enabled plugins, isolate the ones that fail; `--no-plugins`

Not a sandbox: Python in the same process can bypass `ctx`. The evaluation
report says so and lists the bypasses it can see.
"""

from __future__ import annotations

API_VERSION = 1


class PluginError(Exception):
    """Anything a plugin, its manifest or its installation got wrong."""


class ManifestError(PluginError):
    """The manifest is missing or invalid; the plugin is refused."""


class PermissionBlocked(PluginError):
    """A ctx call was refused by the permission gate."""

    def __init__(self, plugin_id: str, perm: str, scope: str | None = None, reason: str = ""):
        self.plugin_id = plugin_id
        self.perm = perm
        self.scope = scope
        self.reason = reason
        what = perm + (f":{scope}" if scope else "")
        super().__init__(f"plugin {plugin_id}: {what} blocked" + (f" ({reason})" if reason else ""))
