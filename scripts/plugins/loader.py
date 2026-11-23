"""Load enabled plugins and isolate the ones that fail.

`load_all()` imports each `enabled` plugin's entry module and calls its
`register(ctx)`. Before any code runs, the installed files are hashed and
compared with the hash the owner approved; a mismatch never loads.

A plugin whose manifest, import or `register` fails is marked `failed` in
`_state.json` (with the error) and is never loaded again until the owner
re-enables it. Nothing a plugin raises reaches the caller.

The kill switch: `SECOND_BRAIN_NO_PLUGINS=1` (or `MEMORY_LEDGER_NO_PLUGINS`),
which `serve.py --no-plugins` and `graph.py --no-plugins` set for themselves
and their children, or `disable_plugins()` in process. With it nothing loads.

The entry module is imported as `brain_plugin_<id>.<module>` inside a
synthetic package whose path is the plugin's directory, so `from . import x`
works and the plugin's files never shadow a stdlib or engine module.
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import PluginError
from . import registry
from .ctx import Ctx, Services, make_ctx
from .evaluate import tree_sha256
from .manifest import load as load_manifest

ENV_NAME = "NO_PLUGINS"
_FORCED_OFF = False
_LOADED: dict[str, "LoadedPlugin"] = {}


@dataclass
class LoadedPlugin:
    id: str
    status: str                       # "loaded" | "failed" | "skipped"
    manifest: dict = field(default_factory=dict)
    dir: Path | None = None
    module: Any = None
    ctx: Ctx | None = None
    error: str = ""

    @property
    def registrations(self) -> dict:
        return self.ctx.registrations if self.ctx else {}


# ------------------------------------------------------------------ the switch
def plugins_disabled() -> bool:
    from _switch import _OFF_TRUTHY, _env
    return _FORCED_OFF or _env(ENV_NAME).strip().lower() in _OFF_TRUTHY


def disable_plugins(propagate: bool = True) -> None:
    """Turn plugins off for this process (and, with propagate, its children)."""
    global _FORCED_OFF
    _FORCED_OFF = True
    if propagate:
        import os
        os.environ["SECOND_BRAIN_NO_PLUGINS"] = "1"


# ------------------------------------------------------------------ isolation
def isolate(plugin_id: str, error: BaseException | str) -> None:
    """Mark a plugin failed and drop it from this process. For later phases:
    a hook that raises or times out calls this."""
    msg = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    registry.mark_failed(plugin_id, msg)
    unload(plugin_id)
    _LOADED[plugin_id] = LoadedPlugin(plugin_id, "failed", error=msg)


def unload(plugin_id: str) -> None:
    pkg = _package_name(plugin_id)
    for name in [n for n in sys.modules if n == pkg or n.startswith(pkg + ".")]:
        sys.modules.pop(name, None)
    _LOADED.pop(plugin_id, None)


def _package_name(plugin_id: str) -> str:
    return "brain_plugin_" + plugin_id.replace("-", "_")


def _import_entry(plugin_id: str, pdir: Path, entry: str) -> types.ModuleType:
    pkg_name = _package_name(plugin_id)
    unload(plugin_id)
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(pdir)]
    pkg.__package__ = pkg_name
    sys.modules[pkg_name] = pkg
    mod_name = pkg_name + "." + entry[:-3].replace("/", ".")
    spec = importlib.util.spec_from_file_location(mod_name, pdir / entry)
    if spec is None or spec.loader is None:
        raise PluginError(f"cannot import {entry}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ loading
def load_one(plugin_id: str, *, interactive: bool = False,
             services: Services | None = None) -> LoadedPlugin:
    """Load one installed plugin regardless of its status (callers check it).
    Never raises because of the plugin."""
    if plugins_disabled():
        return LoadedPlugin(plugin_id, "skipped", error="plugins are disabled (--no-plugins)")
    st = registry.state(plugin_id)
    if st is None:
        return LoadedPlugin(plugin_id, "skipped", error="not installed")
    try:
        pdir = registry.plugin_dir(plugin_id)
        manifest = load_manifest(pdir)
        if manifest["id"] != plugin_id:
            raise PluginError(f"the manifest says {manifest['id']}, installed as {plugin_id}")
        if tree_sha256(pdir) != st.get("approved_sha256"):
            raise PluginError("files changed since approval; reinstall to review them")
    except PluginError as e:
        isolate(plugin_id, str(e))
        return _LOADED[plugin_id]
    ctx = make_ctx(plugin_id, manifest=manifest, plugin_dir=pdir, interactive=interactive,
                   services=services)
    lp = LoadedPlugin(plugin_id, "loaded", manifest, pdir, None, ctx)
    if manifest.get("entry"):
        try:
            # never write bytecode into the approved tree (it would change its hash)
            prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
            try:
                lp.module = _import_entry(plugin_id, pdir, manifest["entry"])
            finally:
                sys.dont_write_bytecode = prev
            reg = getattr(lp.module, "register", None)
            if not callable(reg):
                raise PluginError(f"{manifest['entry']} has no register(ctx)")
            reg(ctx)
        except KeyboardInterrupt:
            raise
        except BaseException as e:  # noqa: BLE001 — SystemExit from a plugin included
            tb = traceback.format_exception_only(type(e), e)[-1].strip()
            isolate(plugin_id, tb)
            return _LOADED[plugin_id]
    _LOADED[plugin_id] = lp
    return lp


def load_all(*, interactive: bool = False, services: Services | None = None) -> dict[str, LoadedPlugin]:
    """Load every enabled plugin; returns {id: LoadedPlugin} (failed ones included)."""
    if plugins_disabled():
        return {}
    out = {}
    for pid, st in sorted(registry.states().items()):
        if isinstance(st, dict) and st.get("status") == "enabled":
            out[pid] = load_one(pid, interactive=interactive, services=services)
    return out


def loaded() -> dict[str, LoadedPlugin]:
    """What this process has loaded (status "loaded" only)."""
    return {k: v for k, v in _LOADED.items() if v.status == "loaded"}


def unload_all() -> None:
    for pid in list(_LOADED):
        unload(pid)
