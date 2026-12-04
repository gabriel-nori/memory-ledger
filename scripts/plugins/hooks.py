"""Plugin hooks: the engine tells loaded plugins what happens, and lets them
change or stop a message on its way in or out (docs/plugins.md, "Hooks").

A plugin subscribes in two places, and both are needed:

- the manifest declares it, so the owner sees it at evaluation time:

      hooks:
        - before:message.send     # may change or stop the reply
        - message.receive         # bare name = after: observes only
        - task.complete
        - settings.section

- `register(ctx)` hands over the function:

      ctx.register("hook", "before:message.send", on_send)

A hook registered in code but not declared in the manifest is never called
(it is noted in the plugin's log). A manifest naming an unknown event, or
`before:` on an event that has no before phase, isolates the plugin.

Events (`EVENTS`): `message.receive` and `message.send` (before and after);
`node.create|update|complete|link|unlink`, and the same as `task.*` when the
node is a task or subtask (after); `rule.match`, `skill.run`,
`turn.start`, `turn.end` (after); `settings.section` (collected: each hook
returns the section it adds to Settings).

A hook receives one argument, a deep copy of the event's payload (a dict), so
it can never change what the engine or the next plugin sees except through
its return value. A `before` hook returns:

- `None` / `True`: let it through unchanged;
- `False`: stop it;
- a `str`: the new text;
- a `dict`: `{"text": ...}` to change it, `{"block": True, "reason": ...}`
  to stop it.

Before hooks run in plugin-id order, each seeing the previous one's text; the
first block wins and the rest are not asked.

Every hook call has `HOOK_TIMEOUT_S` (5 s). A hook that raises or runs out
of time is isolated: the plugin is marked `failed` in `_state.json` and
unloaded, and the event goes on as if it had not been there. A
`PermissionBlocked` inside a hook is a refusal, not a fault: it is logged
and the plugin stays. Nothing here ever raises into the engine.

A hook that writes to the graph (`ctx.tasks.add` in a `task.create` hook)
does not fire hooks again: events raised from inside a hook are dropped,
which is what keeps two plugins from feeding each other forever.

Which plugins hear an event: the ones loaded in this process. `activate()`
loads the enabled ones once (headless: an undecided permission is blocked
this once and lands in the owner's inbox, never a 120 s wait inside a 5 s
hook). The Agents engine activates at server start; `graph.py` activates on
its first event. With `--no-plugins` / `SECOND_BRAIN_NO_PLUGINS=1` nothing
loads and every call here is a no-op.
"""

from __future__ import annotations

import copy
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from . import PermissionBlocked
from . import loader

HOOK_TIMEOUT_S = 5.0
TEXT_MAX = 100_000
SECTION_MAX_BYTES = 64 * 1024

BEFORE = "before"
AFTER = "after"

#: events whose payload a before hook may change, and the keys it may change
BEFORE_EVENTS: dict[str, tuple[str, ...]] = {
    "message.receive": ("text",),
    "message.send": ("text",),
}
NODE_VERBS = ("create", "update", "complete", "link", "unlink")
TASK_VERBS = ("create", "update", "complete")
TASK_TYPES = ("task", "subtask")
COLLECT_EVENTS = ("settings.section",)
EVENTS: tuple[str, ...] = (
    *BEFORE_EVENTS,
    *(f"node.{v}" for v in NODE_VERBS),
    *(f"task.{v}" for v in TASK_VERBS),
    "rule.match", "skill.run", "turn.start", "turn.end",
    *COLLECT_EVENTS,
)

_tls = threading.local()
_activate_lock = threading.Lock()
_activated = False


class HookTimeout(Exception):
    pass


@dataclass
class Outcome:
    """What the before hooks made of an event."""
    payload: dict
    blocked: bool = False
    by: str = ""                  # the plugin that blocked it
    reason: str = ""
    changed_by: list = field(default_factory=list)

    @property
    def text(self) -> str:
        return str(self.payload.get("text", ""))


# ------------------------------------------------------------------ names
def parse_name(name: Any) -> tuple[str, str]:
    """"before:message.send" -> ("message.send", "before"); a bare event is
    "after". Raises ValueError for an unknown event or a phase it lacks."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{name!r} is not a hook name")
    raw = name.strip()
    phase = AFTER
    if ":" in raw:
        phase, _, raw = raw.partition(":")
        phase = phase.strip()
        raw = raw.strip()
        if phase not in (BEFORE, AFTER):
            raise ValueError(f"{name!r}: the phase is before: or after:")
    if raw not in EVENTS:
        raise ValueError(f"{name!r}: unknown event (known: {', '.join(EVENTS)})")
    if phase == BEFORE and raw not in BEFORE_EVENTS:
        raise ValueError(f"{name!r}: {raw} has no before phase")
    return raw, phase


def declared(manifest: dict) -> set[tuple[str, str]]:
    """The (event, phase) pairs the manifest declares; ValueError if any entry
    is wrong."""
    out: set[tuple[str, str]] = set()
    errors = []
    for entry in manifest.get("hooks") or []:
        try:
            out.add(parse_name(entry))
        except ValueError as e:
            errors.append(str(e))
    if errors:
        raise ValueError("hooks: " + "; ".join(errors))
    return out


# ------------------------------------------------------------------ activation
def enabled() -> bool:
    return not loader.plugins_disabled()


def activate(*, interactive: bool = False, services: Any = None) -> int:
    """Load the enabled plugins into this process, once. Returns how many are
    loaded. Safe to call from anywhere, any number of times."""
    global _activated
    if not enabled():
        return 0
    with _activate_lock:
        if not _activated:
            _activated = True
            try:
                loader.load_all(interactive=interactive, services=services)
            except Exception:  # noqa: BLE001 — loading never breaks the engine
                pass
            for lp in list(loader.loaded().values()):
                _check_manifest(lp)
    return len(loader.loaded())


def reset() -> None:
    """Forget the activation (tests, and a reload after enabling a plugin)."""
    global _activated
    with _activate_lock:
        _activated = False


def _check_manifest(lp: "loader.LoadedPlugin") -> bool:
    try:
        declared(lp.manifest)
        return True
    except ValueError as e:
        loader.isolate(lp.id, str(e))
        return False


def _in_hook() -> str:
    return getattr(_tls, "plugin", "") or ""


def _subscribers(event: str, phase: str) -> list[tuple["loader.LoadedPlugin", Callable]]:
    out = []
    for pid, lp in sorted(loader.loaded().items()):
        regs = lp.registrations.get("hook") or {}
        if not regs:
            continue
        try:
            decl = declared(lp.manifest)
        except ValueError as e:
            loader.isolate(pid, str(e))
            continue
        for name, reg in regs.items():
            try:
                ev, ph = parse_name(name)
            except ValueError:
                _log(lp, f"hook {name!r} ignored: unknown event")
                continue
            if (ev, ph) != (event, phase) or not callable(reg.get("fn")):
                continue
            if (ev, ph) not in decl:
                _log(lp, f"hook {name!r} ignored: not declared in the manifest's hooks")
                continue
            out.append((lp, reg["fn"]))
    return out


def _log(lp: "loader.LoadedPlugin", msg: str) -> None:
    try:
        if lp.ctx is not None:
            lp.ctx.log(msg)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ calling
def _call(lp: "loader.LoadedPlugin", fn: Callable, arg: Any, label: str) -> tuple[bool, Any]:
    """Run one hook with the timeout. (True, value) on success; (False, None)
    when it was refused a permission; isolates the plugin on any fault."""
    box: dict[str, Any] = {}

    def run() -> None:
        _tls.plugin = lp.id
        try:
            box["value"] = fn(arg)
        except BaseException as e:  # noqa: BLE001 — SystemExit from a plugin included
            box["error"] = e

    t = threading.Thread(target=run, daemon=True, name=f"plugin-hook-{lp.id}")
    t.start()
    t.join(HOOK_TIMEOUT_S)
    if t.is_alive():
        _fail(lp, f"hook {label} timed out after {HOOK_TIMEOUT_S:g}s")
        return False, None
    err = box.get("error")
    if err is None:
        return True, box.get("value")
    if isinstance(err, PermissionBlocked):
        _log(lp, f"hook {label}: {err}")
        return False, None
    tb = traceback.format_exception_only(type(err), err)[-1].strip()
    _fail(lp, f"hook {label} raised {tb}")
    return False, None


def _fail(lp: "loader.LoadedPlugin", msg: str) -> None:
    _log(lp, msg)
    try:
        loader.isolate(lp.id, msg)
    except Exception:  # noqa: BLE001 — isolation must not break the event either
        loader._LOADED.pop(lp.id, None)


def _copy(payload: dict) -> dict:
    try:
        return copy.deepcopy(payload)
    except Exception:  # noqa: BLE001
        return dict(payload)


# ------------------------------------------------------------------ dispatch
def before(event: str, payload: dict) -> Outcome:
    """Run the before hooks of `event`. The engine uses `outcome.payload`
    (changed or not) and stops when `outcome.blocked`."""
    out = Outcome(dict(payload))
    try:
        if event not in BEFORE_EVENTS or not enabled() or _in_hook():
            return out
        mutable = BEFORE_EVENTS[event]
        for lp, fn in _subscribers(event, BEFORE):
            ok, val = _call(lp, fn, _copy(out.payload), f"before:{event}")
            if not ok or val is None or val is True:
                continue
            if val is False:
                out.blocked, out.by = True, lp.id
                return out
            if isinstance(val, str):
                val = {"text": val}
            if not isinstance(val, dict):
                _log(lp, f"hook before:{event} returned {type(val).__name__}; ignored")
                continue
            if val.get("block"):
                out.blocked, out.by = True, lp.id
                out.reason = str(val.get("reason") or "")[:500]
                return out
            changed = False
            for k in mutable:
                if k in val and isinstance(val[k], str):
                    out.payload[k] = val[k][:TEXT_MAX]
                    changed = True
            if changed:
                out.changed_by.append(lp.id)
    except Exception:  # noqa: BLE001 — never into the engine
        pass
    return out


def after(event: str, payload: dict) -> None:
    """Tell the after hooks of `event` (and, for a task node, of `task.*`)."""
    try:
        if not enabled() or _in_hook() or not loader.loaded():
            return
        events = [event]
        verb = event.partition(".")[2]
        if event.startswith("node.") and verb in TASK_VERBS:
            node = payload.get("node") or {}
            if isinstance(node, dict) and node.get("type") in TASK_TYPES:
                events.append("task." + verb)
        for ev in events:
            if ev not in EVENTS or ev in COLLECT_EVENTS:
                continue
            for lp, fn in _subscribers(ev, AFTER):
                _call(lp, fn, _copy(payload), ev)
    except Exception:  # noqa: BLE001
        pass


def collect(event: str, payload: dict | None = None) -> list[tuple[str, Any]]:
    """Ask every subscriber of a collected event; [(plugin_id, value)]."""
    out: list[tuple[str, Any]] = []
    try:
        if event not in COLLECT_EVENTS or not enabled() or _in_hook():
            return out
        for lp, fn in _subscribers(event, AFTER):
            ok, val = _call(lp, fn, _copy(payload or {}), event)
            if ok and val is not None:
                out.append((lp.id, val))
    except Exception:  # noqa: BLE001
        pass
    return out


def settings_sections() -> list[dict]:
    """The sections plugins add to Settings: each hook returns a dict (or a
    list of them) with at least a `title`; the rest is the plugin's
    declarative content (phase 4 renders it). Each gets `plugin` = the id.
    A malformed or oversized section is dropped and noted in the plugin's log."""
    import json
    out = []
    for pid, val in collect("settings.section", {}):
        items = val if isinstance(val, list) else [val]
        lp = loader.loaded().get(pid)
        for item in items:
            why = ""
            if not isinstance(item, dict) or not isinstance(item.get("title"), str) \
                    or not item["title"].strip():
                why = "a section is a dict with a title"
            else:
                try:
                    size = len(json.dumps(item).encode("utf-8"))
                    if size > SECTION_MAX_BYTES:
                        why = f"section larger than {SECTION_MAX_BYTES} bytes"
                except (TypeError, ValueError):
                    why = "a section must be JSON"
            if why:
                if lp:
                    _log(lp, f"settings.section dropped: {why}")
                continue
            out.append({**item, "plugin": pid})
    return out
