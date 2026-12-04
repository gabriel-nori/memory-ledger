"""Trigger types a plugin offers, run by the custom-trigger engine (phase 5).

A plugin declares its trigger types in the manifest and registers a poll
function for each one in `register(ctx)`:

    # plugin.yaml
    triggers:
      - name: new-items              # [a-z0-9-]
        description: New items in the feed
        interval: 15m                # default for a new trigger of this type
        do: "Summarize {event_title}."   # default instruction, owner can change it
        config: {feed: general}      # defaults the owner can override per trigger

    # main.py
    def register(ctx):
        ctx.register("trigger", "new-items", poll)

    def poll(ctx, run):
        # run: {trigger_id, type, config, checkpoint, now, max_events, dry_run}
        items = ctx.net.get(...).json()
        return {"events": [{"id": i["id"], "title": i["name"], "payload": i}],
                "checkpoint": "..."}  # or just a list of events

The owner then creates a trigger of that type (`plugin.py trigger create`):
an instance with its own interval, config and instruction, kept in
`<home>/plugins/_triggers.json`. **A trigger is always created switched off**;
switching it on is a separate step the owner takes.

Each run goes through the same engine as the custom triggers
(`custom_trigger.py`): the same scheduler pass (`custom_trigger.run_due`, so it
needs `enabled` and `custom.enabled` in trigger.json), the same per-trigger
lock, state and run tables, and every event becomes a request in the trigger
log, deduplicated by `(source, event_id)`, the checkpoint moving only after.
The source is `custom:<plugin>.<name>`; the dot keeps it apart from every
file-based custom trigger (whose ids cannot contain one).

The poll runs **headless**: its `ctx` is never interactive, so a permission
the owner has not decided is blocked this time and lands in the owner's inbox
as a task (`permissions.check`), and the run ends `blocked`.

Limits, each with an engine default the owner can change (for every trigger,
`set_default_limits`, or for one, `update(..., limits=)`) within hard bounds:

- `min_interval_s`   the shortest interval a trigger may run at;
- `timeout_s`        how long one poll may take (the thread cannot be killed:
                     a poll that overruns is left to finish, the run is an
                     error, and the trigger is `busy` until it ends);
- `max_events_per_run`  more than this in one run are dropped (and logged);
- `max_events_per_day`  new requests in the last 24 h; at the cap the trigger
                        is `throttled` and the poll is not called.

A plugin cannot raise its own limits. If the plugin's approved files change
(an update, a rollback), its enabled triggers are switched off on their next
pass and wait for the owner to switch them on again.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import PermissionBlocked, PluginError
from . import registry

KIND = "trigger"                      # ctx.register(KIND, name, fn)
NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?")
# name -> (lowest, highest, engine default)
LIMITS = {
    "min_interval_s": (30, 7 * 86400, 300),
    "timeout_s": (1, 600, 60),
    "max_events_per_run": (1, 500, 20),
    "max_events_per_day": (1, 10_000, 200),
}
DEFAULT_INTERVAL_S = 900
CONFIG_MAX = 64_000
TITLE_MAX = 500
PAYLOAD_MAX = 100_000
DESCRIPTION_MAX = 500

_running: dict[str, threading.Thread] = {}   # polls that outlived their timeout
_running_guard = threading.Lock()


# ------------------------------------------------------------------ store
def store_path():
    return registry.plugins_dir() / "_triggers.json"


def _store() -> dict:
    d = registry.read_json(store_path(), {})
    return d if isinstance(d, dict) else {}


def _instances() -> dict:
    t = _store().get("triggers")
    return t if isinstance(t, dict) else {}


def instance_id(plugin_id: str, name: str) -> str:
    return f"{plugin_id}.{name}"


def source_of(iid: str) -> str:
    import custom_trigger
    return custom_trigger.SOURCE_PREFIX + iid


def _now() -> str:
    return registry.now()


# ------------------------------------------------------------------ types
def declared_types(manifest: dict) -> tuple[dict, list]:
    """({name: spec}, errors) from the manifest's `triggers` list. An entry is
    a name, or a mapping with `name` (and optional description, interval, do,
    config)."""
    out, errors = {}, []
    for i, item in enumerate(manifest.get("triggers") or []):
        where = f"triggers[{i}]"
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            errors.append(f"{where}: a name or a mapping")
            continue
        name = item.get("name", item.get("type"))
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            errors.append(f"{where}: name is [a-z0-9-], up to 40 chars")
            continue
        if name in out:
            errors.append(f"{where}: {name} is declared twice")
            continue
        spec = {"name": name, "description": "", "interval": DEFAULT_INTERVAL_S, "do": "",
                "config": {}}
        desc = item.get("description", "")
        if not isinstance(desc, str) or len(desc) > DESCRIPTION_MAX:
            errors.append(f"{where}: description is text, up to {DESCRIPTION_MAX} chars")
        else:
            spec["description"] = desc
        if "interval" in item:
            secs = _interval(item["interval"])
            if secs is None:
                errors.append(f"{where}: interval must look like 30s, 5m, 1h or 1d")
            else:
                spec["interval"] = secs
        do = item.get("do", "")
        if not isinstance(do, str):
            errors.append(f"{where}: do is text")
        else:
            spec["do"] = do
        cfg = item.get("config", {})
        if cfg is None:
            cfg = {}
        if not isinstance(cfg, dict):
            errors.append(f"{where}: config is a mapping")
        else:
            spec["config"] = cfg
        out[name] = spec
    return out, errors


def _manifest(plugin_id: str) -> dict:
    if registry.state(plugin_id) is None:
        raise PluginError(f"no plugin {plugin_id}")
    return registry.manifest_of(plugin_id)


def type_spec(plugin_id: str, type_name: str, manifest: dict | None = None) -> dict:
    manifest = manifest if manifest is not None else _manifest(plugin_id)
    types, errors = declared_types(manifest)
    if type_name not in types:
        extra = f" ({'; '.join(errors)})" if errors else ""
        raise PluginError(f"plugin {plugin_id} declares no trigger type {type_name!r}{extra}")
    return types[type_name]


def list_types(plugin_id: str | None = None) -> list[dict]:
    """Every trigger type the installed plugins declare."""
    out = []
    for pid, st in sorted(registry.states().items()):
        if plugin_id and pid != plugin_id:
            continue
        try:
            types, errors = declared_types(registry.manifest_of(pid))
        except PluginError as e:
            out.append({"plugin": pid, "error": str(e)})
            continue
        status = st.get("status") if isinstance(st, dict) else None
        for spec in types.values():
            out.append({"plugin": pid, "plugin_status": status, **spec})
        for e in errors:
            out.append({"plugin": pid, "error": e})
    return out


# ------------------------------------------------------------------ limits
def _interval(v) -> int | None:
    import custom_trigger
    secs = custom_trigger.parse_interval(v)
    return secs if secs is not None and secs > 0 else None


def check_limits(values: Any) -> list[str]:
    if not isinstance(values, dict):
        return ["limits is a mapping"]
    errors = []
    for k, v in values.items():
        if k not in LIMITS:
            errors.append(f"limits.{k} is not a limit ({', '.join(LIMITS)})")
            continue
        lo, hi, _ = LIMITS[k]
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            errors.append(f"limits.{k} must be a whole number from {lo} to {hi}")
    return errors


def default_limits() -> dict:
    """The engine defaults, overlaid by the owner's."""
    out = {k: d for k, (_, _, d) in LIMITS.items()}
    own = _store().get("defaults")
    if isinstance(own, dict) and not check_limits(own):
        out.update(own)
    return out


def set_default_limits(values: dict) -> dict:
    """Change the defaults every plugin trigger uses (a value of None puts the
    engine default back)."""
    keep = {k: v for k, v in values.items() if v is not None}
    errors = check_limits(keep)
    if errors:
        raise PluginError("; ".join(errors))
    with registry.updating(store_path(), {}) as d:
        own = d.get("defaults") if isinstance(d.get("defaults"), dict) else {}
        for k, v in values.items():
            if v is None:
                own.pop(k, None)
            else:
                own[k] = v
        d["defaults"] = own
    return default_limits()


def limits_of(inst: dict) -> dict:
    out = default_limits()
    own = inst.get("limits")
    if isinstance(own, dict) and not check_limits(own):
        out.update(own)
    return out


# ------------------------------------------------------------------ validation
def validate(inst: dict, manifest: dict | None = None) -> dict:
    """{ok, errors, warnings} for one instance. Nothing runs."""
    import trigger
    errors, warnings = [], []
    pid, tname = inst.get("plugin"), inst.get("type")
    try:
        manifest = manifest if manifest is not None else _manifest(pid)
        type_spec(pid, tname, manifest)
    except PluginError as e:
        errors.append(str(e))
    errors += check_limits(inst.get("limits") or {})
    lim = limits_of(inst)
    secs = _interval(inst.get("interval"))
    if secs is None:
        errors.append("interval must look like 30s, 5m, 1h or 1d")
    elif secs < lim["min_interval_s"]:
        errors.append(f"interval must be at least {lim['min_interval_s']}s (limits.min_interval_s)")
    cfg = inst.get("config", {})
    if not isinstance(cfg, dict):
        errors.append("config is a mapping")
    else:
        try:
            if len(json.dumps(cfg)) > CONFIG_MAX:
                errors.append(f"config is at most {CONFIG_MAX} bytes of JSON")
        except (TypeError, ValueError):
            errors.append("config must be JSON")
    do = inst.get("do", "")
    if not isinstance(do, str) or len(do) > trigger.RUN_COMMAND_MAX:
        errors.append(f"do is text, up to {trigger.RUN_COMMAND_MAX} characters")
    elif trigger.unknown_variables(do):
        errors.append(trigger._unknown_msg("do", trigger.unknown_variables(do)))
    if "enabled" in inst and not isinstance(inst["enabled"], bool):
        errors.append("enabled is true or false")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


# ------------------------------------------------------------------ instances
def get(iid: str) -> dict | None:
    inst = _instances().get(iid)
    return dict(inst) if isinstance(inst, dict) else None


def _need(iid: str) -> dict:
    inst = get(iid)
    if inst is None:
        raise PluginError(f"no plugin trigger {iid}")
    return inst


def list_instances(plugin_id: str | None = None) -> list[dict]:
    return [{"id": k, **v} for k, v in sorted(_instances().items())
            if isinstance(v, dict) and (plugin_id is None or v.get("plugin") == plugin_id)]


def create(plugin_id: str, type_name: str, name: str | None = None, *,
           interval: Any = None, config: dict | None = None, do: str | None = None,
           limits: dict | None = None) -> dict:
    """A new trigger of a plugin's type. **Always created switched off**,
    whatever is asked; `enable()` is the owner's separate step."""
    manifest = _manifest(plugin_id)
    spec = type_spec(plugin_id, type_name, manifest)
    name = name or type_name
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise PluginError("name is [a-z0-9-], up to 40 chars")
    iid = instance_id(plugin_id, name)
    secs = _interval(interval) if interval is not None else spec["interval"]
    if secs is None:
        raise PluginError("interval must look like 30s, 5m, 1h or 1d")
    inst = {"plugin": plugin_id, "type": type_name, "name": name, "enabled": False,
            "interval": secs, "config": {**spec["config"], **(config or {})},
            "do": spec["do"] if do is None else do, "limits": dict(limits or {}),
            "created_at": _now()}
    v = validate(inst, manifest)
    if not v["ok"]:
        raise PluginError("; ".join(v["errors"]))
    with registry.updating(store_path(), {}) as d:
        trig = d.setdefault("triggers", {})
        if iid in trig:
            raise PluginError(f"plugin trigger {iid} exists; pick another name")
        trig[iid] = inst
    return {"id": iid, **inst}


def update(iid: str, *, interval: Any = None, config: dict | None = None,
           do: str | None = None, limits: dict | None = None,
           replace_config: bool = False) -> dict:
    """Change an instance. `config` merges unless `replace_config`; a limit
    set to None goes back to the default. `enabled` is not changed here."""
    with registry.updating(store_path(), {}) as d:
        trig = d.setdefault("triggers", {})
        if iid not in trig:
            raise PluginError(f"no plugin trigger {iid}")
        inst = dict(trig[iid])
        if interval is not None:
            secs = _interval(interval)
            if secs is None:
                raise PluginError("interval must look like 30s, 5m, 1h or 1d")
            inst["interval"] = secs
        if config is not None:
            if not isinstance(config, dict):
                raise PluginError("config is a mapping")
            inst["config"] = dict(config) if replace_config else {**inst.get("config", {}),
                                                                  **config}
        if do is not None:
            inst["do"] = do
        if limits is not None:
            lim = dict(inst.get("limits") or {})
            for k, v in limits.items():
                if v is None:
                    lim.pop(k, None)
                else:
                    lim[k] = v
            inst["limits"] = lim
        v = validate(inst)
        if not v["ok"]:
            raise PluginError("; ".join(v["errors"]))
        inst["updated_at"] = _now()
        trig[iid] = inst
    return {"id": iid, **inst}


def _set_enabled(iid: str, on: bool, **extra) -> dict:
    with registry.updating(store_path(), {}) as d:
        trig = d.setdefault("triggers", {})
        if iid not in trig:
            raise PluginError(f"no plugin trigger {iid}")
        trig[iid].update(enabled=on, updated_at=_now(), **extra)
        out = dict(trig[iid])
    return {"id": iid, **out}


def enable(iid: str) -> dict:
    """The owner switches a trigger on: its plugin must be enabled, the type
    declared, the instance valid. The plugin's approved hash is remembered; if
    the plugin's files change, the trigger goes off again."""
    inst = _need(iid)
    st = registry.state(inst["plugin"]) or {}
    if st.get("status") != "enabled":
        raise PluginError(f"plugin {inst['plugin']} is {st.get('status') or 'not installed'}; "
                          "enable the plugin first")
    v = validate(inst)
    if not v["ok"]:
        raise PluginError("fix it before enabling it: " + "; ".join(v["errors"]))
    return _set_enabled(iid, True, enabled_sha256=st.get("approved_sha256", ""),
                        off_reason="")


def disable(iid: str, reason: str = "") -> dict:
    _need(iid)
    return _set_enabled(iid, False, off_reason=reason)


def remove(iid: str) -> dict:
    """Take a trigger out of service. Nothing is deleted: the definition moves
    to `archived` in the same file, and its runs and requests stay."""
    with registry.updating(store_path(), {}) as d:
        trig = d.setdefault("triggers", {})
        if iid not in trig:
            raise PluginError(f"no plugin trigger {iid}")
        inst = trig.pop(iid)
        inst.update(enabled=False, removed_at=_now())
        d.setdefault("archived", []).append({"id": iid, **inst})
    return {"ok": True, "id": iid, "archived": True}


# ------------------------------------------------------------------ running
def _poll_fn(plugin_id: str, type_name: str, services=None) -> tuple:
    """(fn, LoadedPlugin, error). Uses the plugin as this process loaded it;
    loads it (headless) when it is not loaded yet."""
    from . import loader
    lp = loader.loaded().get(plugin_id)
    if lp is None:
        lp = loader.load_one(plugin_id, interactive=False, services=services)
    if lp.status != "loaded":
        return None, lp, f"plugin {plugin_id} did not load: {lp.error or lp.status}"
    reg = (lp.registrations.get(KIND) or {}).get(type_name)
    fn = reg.get("fn") if isinstance(reg, dict) else None
    if not callable(fn):
        return None, lp, f"plugin {plugin_id} registered no trigger {type_name!r} in register(ctx)"
    return fn, lp, ""


def _call(fn: Callable, ctx, run: dict, timeout: float, iid: str) -> tuple:
    """(result, exception, timed_out). The poll runs in a thread of its own so
    a slow one cannot hold the scheduler; one that overruns is left running
    and remembered, so the next pass sees the trigger busy."""
    box: dict = {}

    def target():
        try:
            box["res"] = fn(ctx, run)
        except BaseException as e:  # noqa: BLE001 — SystemExit from a plugin included
            box["exc"] = e

    t = threading.Thread(target=target, daemon=True, name=f"plugin-trigger-{iid}")
    t.start()
    t.join(timeout)
    if t.is_alive():
        with _running_guard:
            _running[iid] = t
        return None, None, True
    return box.get("res"), box.get("exc"), False


def _still_running(iid: str) -> bool:
    with _running_guard:
        t = _running.get(iid)
        if t is not None and not t.is_alive():
            _running.pop(iid, None)
            return False
        return t is not None


def _normalize(res: Any) -> tuple[list, Any, list]:
    """(events, checkpoint, problems) from what a poll returned."""
    problems = []
    if res is None:
        return [], None, problems
    if isinstance(res, list):
        events, checkpoint = res, None
    elif isinstance(res, dict):
        events, checkpoint = res.get("events") or [], res.get("checkpoint")
        if not isinstance(events, list):
            return [], None, ["events must be a list"]
    else:
        return [], None, [f"a poll returns a list of events or {{events, checkpoint}}, "
                          f"not {type(res).__name__}"]
    out = []
    for i, ev in enumerate(events):
        if not isinstance(ev, dict):
            problems.append(f"event #{i + 1} is not a mapping; dropped")
            continue
        eid = str(ev.get("id") or "").strip()
        if not eid:
            problems.append(f"event #{i + 1} has no id; dropped (an id is what dedupes it)")
            continue
        try:
            payload = json.loads(json.dumps(ev.get("payload"), default=str))
        except (TypeError, ValueError):
            payload = str(ev.get("payload"))
        if len(json.dumps(payload, ensure_ascii=False)) > PAYLOAD_MAX:
            problems.append(f"event {eid}: payload over {PAYLOAD_MAX} bytes; cut")
            payload = json.dumps(payload, ensure_ascii=False)[:PAYLOAD_MAX]
        out.append({"id": eid[:500], "title": str(ev.get("title") or "")[:TITLE_MAX],
                    "payload": payload, "permalink": str(ev.get("permalink") or "")[:2000]})
    if checkpoint is not None and not isinstance(checkpoint, (str, int, float)):
        problems.append("checkpoint must be text or a number; ignored")
        checkpoint = None
    return out, checkpoint, problems


def created_since(con, iid: str, since: datetime) -> int:
    """New requests this trigger made since `since` (from the run table)."""
    import trigger
    n = 0
    for r in con.execute("SELECT started_at, created FROM custom_trigger_run "
                         "WHERE trigger_id=? ORDER BY started_at DESC LIMIT 5000", (iid,)):
        at = trigger._parse_dt(r["started_at"])
        if at is not None and at >= since:
            n += int(r["created"] or 0)
    return n


def is_due(con, inst: dict, iid: str, now: datetime | None = None) -> bool:
    import custom_trigger
    import trigger
    last = trigger._parse_dt(custom_trigger.get_state(con, iid).get("last_run_at") or "")
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    every = max(int(inst.get("interval") or 0), limits_of(inst)["min_interval_s"])
    return (now - last).total_seconds() >= every


def request_event(iid: str, inst: dict, ev: dict, run_id: str) -> dict:
    """One event as a trigger request, built by the custom engine and marked
    as coming from the plugin."""
    import custom_trigger
    req = custom_trigger.event_of({"id": iid, "do": inst.get("do") or ""}, ev, run_id)
    req["requester_name"] = f"plugin trigger {iid}"
    req["meta"].update(plugin=inst["plugin"], trigger_type=inst["type"],
                       where=f"plugin trigger {iid} ({inst['plugin']}/{inst['type']})")
    return req


def execute(iid: str, *, cfg: dict | None = None, dry_run: bool = False, dispatch=None,
            scheduled: bool = False, con=None, services=None,
            now: datetime | None = None) -> dict:
    """One run of one plugin trigger. `scheduled` skips one that is off or not
    due; by hand it always runs. `dry_run` calls the poll and writes nothing:
    no request, no checkpoint, no run row, no state."""
    import custom_trigger as ct
    import trigger
    cfg = cfg if cfg is not None else trigger.load_config()
    con = con if con is not None else ct.db()
    inst = get(iid)
    if inst is None:
        return {"ok": False, "id": iid, "status": "invalid", "error": f"no plugin trigger {iid}"}
    pid, tname = inst["plugin"], inst["type"]
    v = validate(inst)
    if not v["ok"]:
        if not dry_run:
            ct._set_state(con, iid, last_status="invalid", last_error="; ".join(v["errors"])[:500])
        return {"ok": False, "id": iid, "status": "invalid", **v}
    st = registry.state(pid) or {}
    if scheduled and inst.get("enabled") is not True:
        return {"ok": True, "id": iid, "status": "off"}
    if st.get("status") != "enabled":
        # never run the code of a plugin the owner has not switched on, by hand either
        return {"ok": scheduled, "id": iid, "status": "plugin_off",
                "error": f"plugin {pid} is {st.get('status') or 'not installed'}"}
    if scheduled:
        if inst.get("enabled_sha256") != st.get("approved_sha256"):
            disable(iid, "the plugin's files changed since this trigger was switched on")
            ct._set_state(con, iid, last_status="off",
                          last_error="the plugin changed; switch the trigger on again")
            return {"ok": True, "id": iid, "status": "switched_off",
                    "error": "the plugin changed since this trigger was switched on"}
        if not is_due(con, inst, iid, now):
            return {"ok": True, "id": iid, "status": "not_due"}
    from . import loader
    if loader.plugins_disabled():
        return {"ok": False, "id": iid, "status": "plugin_off",
                "error": "plugins are disabled (--no-plugins)"}
    if _still_running(iid):
        return {"ok": True, "id": iid, "status": "busy",
                "error": "the previous poll is still running"}
    lim = limits_of(inst)
    now = now or datetime.now(timezone.utc)
    room = lim["max_events_per_run"]
    if not dry_run:
        left = lim["max_events_per_day"] - created_since(con, iid, now - timedelta(days=1))
        if left <= 0:
            ct._set_state(con, iid, last_status="throttled",
                          last_error=f"max_events_per_day ({lim['max_events_per_day']}) reached")
            return {"ok": True, "id": iid, "status": "throttled",
                    "error": f"max_events_per_day ({lim['max_events_per_day']}) reached"}
        room = min(room, left)
    source = ct.SOURCE_PREFIX + iid
    checkpoint = trigger.get_checkpoint(con, source)
    run_id = str(uuid.uuid4())
    started = trigger.now_iso()
    if not dry_run:
        con.execute("INSERT INTO custom_trigger_run(run_id, trigger_id, started_at, status) "
                    "VALUES(?,?,?,'running')", (run_id, iid, started))
        ct._set_state(con, iid, last_run_at=started, last_status="running", last_error="",
                      last_run_id=run_id)
    log: list = []
    events: list = []
    new_checkpoint = None
    error = ""
    fn, lp, err = _poll_fn(pid, tname, services)
    if err:
        status, error = "error", err
    else:
        from .ctx import make_ctx
        # Always headless: an undecided permission blocks this once and goes to the inbox.
        ctx = make_ctx(pid, manifest=lp.manifest, plugin_dir=lp.dir, interactive=False,
                       services=services or (lp.ctx.services if lp.ctx else None))
        run = {"trigger_id": iid, "type": tname, "config": dict(inst.get("config") or {}),
               "checkpoint": checkpoint, "now": started, "max_events": room,
               "dry_run": dry_run}
        res, exc, timed_out = _call(fn, ctx, run, lim["timeout_s"], iid)
        if timed_out:
            status = "error"
            error = (f"the poll took more than {lim['timeout_s']}s (limits.timeout_s); it is "
                     "left to finish and the trigger stays busy until it does")
        elif isinstance(exc, PermissionBlocked):
            status, error = "blocked", str(exc)
        elif exc is not None:
            status, error = "error", f"{type(exc).__name__}: {exc}"[:2000]
        else:
            events, new_checkpoint, problems = _normalize(res)
            log += problems
            if len(events) > room:
                log.append(f"{len(events)} events; kept {room} (limits), dropped "
                           f"{len(events) - room}")
                events = events[:room]
            status = "ok" if events else "skipped"
    if dry_run:
        return {"ok": status not in ("error", "blocked"), "id": iid, "dry_run": True,
                "status": status, "events": [request_event(iid, inst, e, run_id) for e in events],
                "checkpoint": {"now": checkpoint, "would_be": new_checkpoint},
                "error": error, "log": log, "warnings": v["warnings"]}
    created, seen = [], 0
    if status == "ok" or status == "skipped":
        for e in events:
            req = trigger._new_request(con, request_event(iid, inst, e, run_id), "queued",
                                       "subscribed: custom")
            if req is None:
                seen += 1
            else:
                created.append(req["id"])
        if new_checkpoint is not None:
            trigger.set_checkpoint(con, source, str(new_checkpoint), only_forward=False)
    con.execute("UPDATE custom_trigger_run SET finished_at=?, status=?, attempts=1, events=?, "
                "created=?, log=?, error=? WHERE run_id=?",
                (trigger.now_iso(), status, len(events), len(created),
                 json.dumps(log, ensure_ascii=False)[:200_000], error[:2000], run_id))
    ct._set_state(con, iid, last_status=status, last_error=error[:500])
    con.commit()
    (trigger.log.warning if status in ("error", "blocked") else trigger.log.info)(
        "plugin trigger %s run %s %s: %d event(s), %d new%s", iid, run_id[:8], status,
        len(events), len(created), f" — {error}" if error else "")
    for rid in created:
        if dispatch:
            dispatch(rid)
    return {"ok": status not in ("error", "blocked"), "id": iid, "run_id": run_id,
            "status": status, "events": len(events), "created": created, "seen": seen,
            "error": error, "log": log}


def run_now(iid: str, **kw) -> dict:
    """A run by hand, under the same lock the scheduler takes."""
    import custom_trigger as ct
    lock = ct._lock_for(iid)
    if not lock.acquire(blocking=False):
        return {"ok": False, "id": iid, "status": "busy", "error": f"{iid} is running already"}
    try:
        return execute(iid, **kw)
    finally:
        lock.release()


def run_due(cfg: dict, dispatch, con=None, *, services=None) -> list:
    """One scheduler pass over the plugin triggers that are on and due. Called
    from `custom_trigger.run_due`; one trigger's crash never stops the rest."""
    from . import loader
    if loader.plugins_disabled():
        return []
    import custom_trigger as ct
    con = con if con is not None else ct.db()
    done = []
    for iid, inst in sorted(_instances().items()):
        if not isinstance(inst, dict) or inst.get("enabled") is not True:
            continue
        lock = ct._lock_for(iid)
        if not lock.acquire(blocking=False):
            done.append({"ok": True, "id": iid, "status": "busy"})
            continue
        try:
            done.append(execute(iid, cfg=cfg, dispatch=dispatch, scheduled=True, con=con,
                                services=services))
        except Exception as e:  # noqa: BLE001
            ct._set_state(con, iid, last_status="error", last_error=f"crashed: {e}"[:500])
            done.append({"ok": False, "id": iid, "status": "error", "error": str(e)})
        finally:
            lock.release()
    return [r for r in done if r.get("status") not in ("not_due", "off", "plugin_off")]


def detail(iid: str, con=None, limit: int = 20) -> dict:
    import custom_trigger as ct
    import trigger
    inst = _need(iid)
    con = con if con is not None else ct.db()
    return {"ok": True, "id": iid, "trigger": inst, **validate(inst),
            "limits": limits_of(inst), "state": ct.get_state(con, iid),
            "checkpoint": trigger.get_checkpoint(con, ct.SOURCE_PREFIX + iid),
            "runs": ct.runs(con, iid, limit)}


# ------------------------------------------------------------------ CLI
def _pairs(pairs: list | None) -> dict:
    out = {}
    for pair in pairs or []:
        k, sep, v = pair.partition("=")
        if not sep or not k.strip():
            raise PluginError(f"{pair!r} is not key=value")
        try:
            out[k.strip()] = json.loads(v) if v != "" else None
        except ValueError:
            out[k.strip()] = v
    return out


def cli(a) -> dict:
    """`plugin.py trigger <action> ...` (scripts/plugin.py wires the parser)."""
    act = a.action
    if act == "types":
        return {"ok": True, "types": list_types(a.plugin)}
    if act == "list":
        return {"ok": True, "defaults": default_limits(), "triggers": list_instances(a.plugin)}
    if act == "limits":
        vals = _pairs(a.pairs)
        return {"ok": True, "defaults": set_default_limits(vals) if vals else default_limits(),
                "bounds": {k: {"min": lo, "max": hi, "engine": d}
                           for k, (lo, hi, d) in LIMITS.items()}}
    if act == "create":
        inst = create(a.plugin_id, a.type, a.name, interval=a.interval,
                      config=_pairs(a.config), do=a.do, limits=_pairs(a.limit))
        return {"ok": True, "trigger": inst,
                "hint": f"created switched off; plugin.py trigger enable {inst['id']}"}
    iid = a.id
    if act == "show":
        return detail(iid)
    if act == "set":
        return {"ok": True, "trigger": update(iid, interval=a.interval,
                                              config=_pairs(a.config) if a.config else None,
                                              do=a.do, limits=_pairs(a.limit) if a.limit else None)}
    if act == "enable":
        return {"ok": True, "trigger": enable(iid)}
    if act == "disable":
        return {"ok": True, "trigger": disable(iid, "by the owner")}
    if act == "remove":
        return remove(iid)
    if act == "dry-run":
        return execute(iid, dry_run=True)
    if act == "runs":
        import custom_trigger as ct
        return {"ok": True, "id": iid, "runs": ct.runs(ct.db(), iid, a.limit_runs)}
    if act == "run":
        import trigger
        cfg = trigger.load_config()
        if not trigger.source_enabled(cfg, "custom"):
            return {"ok": False, "error": f"custom triggers are not enabled in "
                    f"{trigger.config_path()} (enabled and custom.enabled); dry-run works anyway"}
        ran: list = []
        res = run_now(iid, cfg=cfg, dispatch=lambda rid: ran.append(trigger.run_request(rid, cfg)))
        res["ran"] = ran
        return res
    raise PluginError(f"no trigger action {act}")


def add_cli(sub) -> None:
    """Add `trigger` to plugin.py's subcommands."""
    t = sub.add_parser("trigger", help="trigger types plugins offer, and their triggers")
    ts = t.add_subparsers(dest="action", required=True)
    for name in ("types", "list"):
        s = ts.add_parser(name)
        s.add_argument("--plugin")
    s = ts.add_parser("limits", help="the defaults every plugin trigger uses")
    s.add_argument("pairs", nargs="*", metavar="key=value")
    c = ts.add_parser("create", help="always created switched off")
    c.add_argument("plugin_id")
    c.add_argument("type")
    c.add_argument("--name")
    u = ts.add_parser("set")
    u.add_argument("id")
    for p in (c, u):
        p.add_argument("--interval")
        p.add_argument("--do")
        p.add_argument("--config", nargs="*", metavar="key=value")
        p.add_argument("--limit", nargs="*", metavar="key=value")
    for name in ("show", "enable", "disable", "remove", "dry-run", "run"):
        s = ts.add_parser(name)
        s.add_argument("id")
    s = ts.add_parser("runs")
    s.add_argument("id")
    s.add_argument("--limit", dest="limit_runs", type=int, default=20)
