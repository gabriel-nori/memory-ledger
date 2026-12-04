"""Where plugins live on disk, and the state file that says what each one is.

    <home>/plugins/<id>/              an installed plugin (manifest + code)
    <home>/plugins/_state.json        {id: {status, version, source, ...}}
    <home>/plugins/_permissions.json  decisions (permissions.py)
    <home>/plugins/_pending.json      permission requests awaiting the owner
    <home>/plugins/_audit.jsonl       every decision and every use
    <home>/plugins/_eval/<id>.json    the evaluation report of the installed copy
    <home>/plugins/_backup/<id>/<v>/  previous versions (rollback)
    <home>/plugins/_data/<id>/        relative paths for ctx.fs
    <home>/plugins/_store/<id>.json   ctx.store
    <home>/plugins/_logs/<id>.log     ctx.log
    <home>/plugins/_staging/          installs in progress (same filesystem)

Every name that starts with `_` is the engine's; a plugin id never does
(manifest.ID_RE), so the two cannot collide.

JSON files are written atomically (temp file + os.replace) under a lock file,
so the CLI answering a pending request and a waiting `check()` never tear
each other's writes.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from _switch import home_dir

from . import ManifestError, PluginError

STATUSES = ("disabled", "enabled", "failed")
LOCK_STALE_S = 30.0
LOCK_WAIT_S = 10.0


# ------------------------------------------------------------------ paths
def plugins_dir() -> Path:
    return home_dir() / "plugins"


def state_path() -> Path:
    return plugins_dir() / "_state.json"


def permissions_path() -> Path:
    return plugins_dir() / "_permissions.json"


def pending_path() -> Path:
    return plugins_dir() / "_pending.json"


def audit_path() -> Path:
    return plugins_dir() / "_audit.jsonl"


def eval_path(plugin_id: str) -> Path:
    return plugins_dir() / "_eval" / f"{plugin_id}.json"


def backup_root(plugin_id: str) -> Path:
    return plugins_dir() / "_backup" / plugin_id


def staging_dir() -> Path:
    return plugins_dir() / "_staging"


def data_dir(plugin_id: str) -> Path:
    return plugins_dir() / "_data" / plugin_id


def store_path(plugin_id: str) -> Path:
    return plugins_dir() / "_store" / f"{plugin_id}.json"


def log_path(plugin_id: str) -> Path:
    return plugins_dir() / "_logs" / f"{plugin_id}.log"


def plugin_dir(plugin_id: str) -> Path:
    from .manifest import id_ok
    if not id_ok(plugin_id):
        raise PluginError(f"{plugin_id!r} is not a plugin id")
    return plugins_dir() / plugin_id


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ JSON I/O
@contextlib.contextmanager
def locked(path: Path, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """An exclusive lock beside `path` (`<path>.lock`), portable: O_EXCL create.
    A lock older than LOCK_STALE_S is a crashed writer's and is taken over."""
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    lock.unlink()
                    continue
            except OSError:
                continue
            if time.monotonic() > deadline:
                raise PluginError(f"{path.name} is locked ({lock})")
            time.sleep(0.02)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def updating(path: Path, default: Any) -> Iterator[Any]:
    """Read-modify-write under the lock: `with updating(p, {}) as d: d[k] = v`."""
    with locked(path):
        data = read_json(path, default)
        yield data
        write_json(path, data)


def append_jsonl(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")


# ------------------------------------------------------------------ state
def states() -> dict:
    data = read_json(state_path(), {})
    return data if isinstance(data, dict) else {}


def state(plugin_id: str) -> dict | None:
    s = states().get(plugin_id)
    return dict(s) if isinstance(s, dict) else None


def update_state(plugin_id: str, **fields: Any) -> dict:
    """Merge `fields` into the plugin's entry (creating it); returns the entry."""
    if "status" in fields and fields["status"] not in STATUSES:
        raise PluginError(f"unknown status {fields['status']!r}")
    with updating(state_path(), {}) as data:
        entry = data.setdefault(plugin_id, {})
        entry.update(fields)
        entry["updated_at"] = now()
        out = dict(entry)
    return out


def drop_state(plugin_id: str) -> dict | None:
    with updating(state_path(), {}) as data:
        return data.pop(plugin_id, None)


def set_status(plugin_id: str, status: str, error: str = "") -> dict:
    if state(plugin_id) is None:
        raise PluginError(f"no plugin {plugin_id}")
    return update_state(plugin_id, status=status, error=error)


def mark_failed(plugin_id: str, error: str) -> dict | None:
    """Isolate a plugin: `failed`, which the loader never loads. Never raises
    for an unknown id (the caller is already handling a failure)."""
    if state(plugin_id) is None:
        return None
    return update_state(plugin_id, status="failed", error=str(error)[:2000],
                        failed_at=now())


def manifest_of(plugin_id: str) -> dict:
    from .manifest import load
    return load(plugin_dir(plugin_id))


def enable(plugin_id: str) -> dict:
    """Enabling needs the installed files to be the ones the owner approved."""
    from .evaluate import tree_sha256
    st = state(plugin_id)
    if st is None:
        raise PluginError(f"no plugin {plugin_id}")
    d = plugin_dir(plugin_id)
    manifest_of(plugin_id)  # still valid?
    sha = tree_sha256(d)
    if not st.get("approved_sha256") or sha != st["approved_sha256"]:
        raise PluginError(f"plugin {plugin_id}: files changed since approval; reinstall it")
    return update_state(plugin_id, status="enabled", error="")


def disable(plugin_id: str) -> dict:
    return set_status(plugin_id, "disabled")


def list_plugins() -> list[dict]:
    """Every installed plugin: its state merged with a manifest summary."""
    out = []
    for pid, st in sorted(states().items()):
        item = {"id": pid, **(st if isinstance(st, dict) else {})}
        try:
            m = manifest_of(pid)
            item.update(name=m["name"], permissions=m["permissions"], api=m["api"])
        except (ManifestError, PluginError) as e:
            item["manifest_error"] = str(e)
        out.append(item)
    return out


def config_of(plugin_id: str) -> dict:
    """The plugin's config: manifest defaults overlaid by the owner's values."""
    try:
        base = dict(manifest_of(plugin_id).get("config") or {})
    except PluginError:
        base = {}
    st = state(plugin_id) or {}
    base.update(st.get("config") or {})
    return base


def set_config(plugin_id: str, values: dict) -> dict:
    if state(plugin_id) is None:
        raise PluginError(f"no plugin {plugin_id}")
    st = state(plugin_id) or {}
    cfg = dict(st.get("config") or {})
    cfg.update(values)
    update_state(plugin_id, config=cfg)
    return config_of(plugin_id)
