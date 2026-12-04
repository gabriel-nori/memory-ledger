"""Permission decisions, pending requests and the audit log.

State per (plugin, permission, scope): `undecided` | `allow_always` |
`block_always`, kept in `<home>/plugins/_permissions.json` as
`{plugin_id: {"net:api.slack.com": "allow_always", ...}}`. Undecided is the
absence of a key. "This time" answers are never saved.

`check(plugin_id, perm, scope, interactive=...)` is the gate every ctx call
goes through:

- not declared in the manifest -> block, no request;
- the most specific decision that covers the scope wins (an exact scope beats a
  path prefix, which beats an unscoped decision);
- undecided + interactive -> a request in `_pending.json`; the call waits for
  the owner's answer (`answer()`, `plugin.py permit/block --pending`), up to
  the timeout (120 s), then blocks this once;
- undecided + headless -> blocks this once and puts a task in the owner's
  inbox ("Plugin X pediu Y").

Every decision and every use is appended to `_audit.jsonl`.
"""

from __future__ import annotations

import time
import uuid
from typing import Callable

from . import PluginError
from . import registry
from .manifest import (format_perm, is_declared, normalize_scope, parse_perm,
                       scope_covers, specificity)

UNDECIDED, ALLOW_ALWAYS, BLOCK_ALWAYS = "undecided", "allow_always", "block_always"
STATES = (UNDECIDED, ALLOW_ALWAYS, BLOCK_ALWAYS)
ANSWERS = ("allow_once", "allow_always", "block_once", "block_always")
ALLOW, BLOCK = "allow", "block"
PENDING_TIMEOUT_S = 120.0
POLL_S = 0.2

# Who gets the headless request. Tests and phase 2 may replace it.
InboxFn = Callable[[str, str, "str | None", str], "dict | None"]


# ------------------------------------------------------------------ audit
def audit(plugin_id: str, perm: str, scope: str | None, decision: str, *,
          event: str = "check", reason: str = "", context: str = "") -> None:
    rec = {"ts": registry.now(), "plugin": plugin_id, "perm": perm, "scope": scope,
           "decision": decision, "event": event}
    if reason:
        rec["reason"] = reason
    if context:
        rec["context"] = context[:500]
    registry.append_jsonl(registry.audit_path(), rec)


def audit_log(plugin_id: str | None = None, limit: int = 100) -> list[dict]:
    import json
    try:
        lines = registry.audit_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if plugin_id and rec.get("plugin") != plugin_id:
            continue
        out.append(rec)
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ decisions
def _key(perm: str, scope: str | None) -> str:
    parse_perm(format_perm(perm, scope))   # validates name and scope
    return format_perm(perm, normalize_scope(perm, scope))


def decisions(plugin_id: str) -> dict:
    """{"perm[:scope]": "allow_always"|"block_always"} for one plugin."""
    data = registry.read_json(registry.permissions_path(), {})
    d = data.get(plugin_id) if isinstance(data, dict) else None
    return dict(d) if isinstance(d, dict) else {}


def get_state(plugin_id: str, perm: str, scope: str | None = None) -> str:
    """The saved state for exactly this (perm, scope); no inheritance."""
    return decisions(plugin_id).get(_key(perm, scope), UNDECIDED)


def effective(plugin_id: str, perm: str, scope: str | None = None) -> tuple[str, str | None]:
    """(state, key of the decision that applied) for a call with `scope`."""
    scope = normalize_scope(perm, scope)
    best, best_rank = None, -1
    for key, st in decisions(plugin_id).items():
        try:
            p, s = parse_perm(key)
        except PluginError:
            continue
        if p != perm or st not in (ALLOW_ALWAYS, BLOCK_ALWAYS) or not scope_covers(p, s, scope):
            continue
        rank = specificity(p, s)
        # at equal specificity, block wins
        if rank > best_rank or (rank == best_rank and st == BLOCK_ALWAYS):
            best, best_rank = (st, key), rank
    return best if best else (UNDECIDED, None)


def set_state(plugin_id: str, perm: str, scope: str | None, state: str, *,
              by: str = "owner") -> dict:
    """Save a decision. UNDECIDED removes it (revoke)."""
    if state not in STATES:
        raise PluginError(f"unknown permission state {state!r}")
    key = _key(perm, scope)
    with registry.updating(registry.permissions_path(), {}) as data:
        mine = data.setdefault(plugin_id, {})
        if state == UNDECIDED:
            mine.pop(key, None)
        else:
            mine[key] = state
        if not mine:
            data.pop(plugin_id, None)
    p, s = parse_perm(key)
    audit(plugin_id, p, s, state, event="set" if state != UNDECIDED else "revoke", reason=by)
    return {"plugin": plugin_id, "permission": key, "state": state}


def revoke(plugin_id: str, perm: str | None = None, scope: str | None = None) -> list[str]:
    """Back to undecided: one permission, or every decision of the plugin."""
    if perm is not None:
        set_state(plugin_id, perm, scope, UNDECIDED)
        return [_key(perm, scope)]
    keys = list(decisions(plugin_id))
    for key in keys:
        set_state(plugin_id, *parse_perm(key), UNDECIDED)
    return keys


def summary(plugin_id: str, manifest: dict | None = None) -> list[dict]:
    """Each declared permission with its saved state, then any saved decision
    for a scope the manifest does not name exactly (narrower ones)."""
    if manifest is None:
        manifest = registry.manifest_of(plugin_id)
    dec = decisions(plugin_id)
    out, seen = [], set()
    for key in manifest.get("permissions", []):
        out.append({"permission": key, "declared": True, "state": dec.get(key, UNDECIDED)})
        seen.add(key)
    for key, st in sorted(dec.items()):
        if key not in seen:
            p, s = parse_perm(key)
            out.append({"permission": key, "declared": is_declared(manifest, p, s), "state": st})
    return out


# ------------------------------------------------------------------ pending
def pending(plugin_id: str | None = None, *, include_answered: bool = False) -> list[dict]:
    items = registry.read_json(registry.pending_path(), [])
    if not isinstance(items, list):
        return []
    return [dict(i) for i in items if isinstance(i, dict)
            and (include_answered or not i.get("decision"))
            and (plugin_id is None or i.get("plugin") == plugin_id)]


def request(plugin_id: str, perm: str, scope: str | None, context: str = "") -> dict:
    """File a pending request; returns it ({id, plugin, perm, scope, ts, context})."""
    item = {"id": "p-" + uuid.uuid4().hex[:12], "plugin": plugin_id, "perm": perm,
            "scope": normalize_scope(perm, scope), "ts": registry.now(),
            "context": (context or "")[:500], "decision": None}
    with registry.updating(registry.pending_path(), []) as items:
        items.append(item)
    audit(plugin_id, perm, item["scope"], "pending", event="request", context=context)
    return dict(item)


def answer(pending_id: str, decision: str, *, by: str = "owner") -> dict:
    """The owner's answer to a pending request. `*_always` also saves the
    decision; `*_once` only releases the waiting call."""
    if decision not in ANSWERS:
        raise PluginError(f"answer must be one of {', '.join(ANSWERS)}")
    with registry.updating(registry.pending_path(), []) as items:
        item = next((i for i in items if isinstance(i, dict) and i.get("id") == pending_id), None)
        if item is None:
            raise PluginError(f"no pending request {pending_id} (answered or timed out)")
        if item.get("decision"):
            raise PluginError(f"request {pending_id} was already answered ({item['decision']})")
        item["decision"] = decision
        item["answered_ts"] = registry.now()
        out = dict(item)
    if decision in (ALLOW_ALWAYS, BLOCK_ALWAYS):
        set_state(out["plugin"], out["perm"], out["scope"], decision, by=by)
    audit(out["plugin"], out["perm"], out["scope"], decision, event="answer", reason=by)
    return out


def _take(pending_id: str) -> dict | None:
    """Remove a request; returns it (with its decision, if any)."""
    with registry.updating(registry.pending_path(), []) as items:
        for i, item in enumerate(items):
            if isinstance(item, dict) and item.get("id") == pending_id:
                return items.pop(i)
    return None


def wait(pending_id: str, timeout: float = PENDING_TIMEOUT_S) -> str | None:
    """Block until the request is answered; returns the answer or None on timeout.
    Either way the request leaves `_pending.json`."""
    deadline = time.monotonic() + timeout
    while True:
        for item in pending(include_answered=True):
            if item.get("id") == pending_id and item.get("decision"):
                _take(pending_id)
                return item["decision"]
        if time.monotonic() >= deadline:
            item = _take(pending_id)
            # answered in the last instant: honour it
            return item.get("decision") if item else None
        time.sleep(POLL_S)


# ------------------------------------------------------------------ inbox
def _graph_inbox(plugin_id: str, perm: str, scope: str | None, context: str) -> dict | None:
    """One open task per (plugin, permission): `Plugin X pediu Y`."""
    import hashlib

    import graph
    key = format_perm(perm, scope)
    nid = "task_plugin-perm-" + hashlib.sha256(f"{plugin_id}\0{key}".encode("utf-8")).hexdigest()[:12]
    con = graph.connect()
    try:
        row = con.execute("SELECT status FROM nodes WHERE id=?", (nid,)).fetchone()
        if row is not None and row[0] != "done":
            return {"ok": True, "node": {"id": nid}, "existing": True}
        body = (f"O plugin {plugin_id} pediu a permissão {key} sem ninguém na tela para "
                f"responder, e a chamada foi bloqueada desta vez.\n\n"
                + (f"Contexto: {context}\n\n" if context else "")
                + f"Permitir sempre: python3 scripts/plugin.py permit {plugin_id} {key}\n"
                f"Bloquear sempre: python3 scripts/plugin.py block {plugin_id} {key}")
        props = {"plugin": plugin_id, "plugin_permission": key, "source": "plugins"}
        if row is not None:   # a done one: reopen rather than collide on the id
            return graph.api_update_node(con, nid, status="open", body=body, props_patch=props)
        return graph.api_create_node(con, "task", f"Plugin {plugin_id} pediu {key}", body,
                                     props, "open", node_id=nid)
    finally:
        con.close()


INBOX: InboxFn = _graph_inbox


# ------------------------------------------------------------------ the gate
def check(plugin_id: str, perm: str, scope: str | None = None, *, interactive: bool,
          context: str = "", manifest: dict | None = None,
          timeout: float = PENDING_TIMEOUT_S) -> str:
    """"allow" or "block" for one call. Never raises for a refusal."""
    scope = normalize_scope(perm, scope)
    try:
        parse_perm(format_perm(perm, scope))
    except PluginError as e:
        audit(plugin_id, perm, scope, BLOCK, reason=f"invalid: {e}", context=context)
        return BLOCK
    if manifest is None:
        try:
            manifest = registry.manifest_of(plugin_id)
        except PluginError as e:
            audit(plugin_id, perm, scope, BLOCK, reason=f"no manifest: {e}", context=context)
            return BLOCK
    if not is_declared(manifest, perm, scope):
        audit(plugin_id, perm, scope, BLOCK, reason="undeclared", context=context)
        return BLOCK
    state, key = effective(plugin_id, perm, scope)
    if state == ALLOW_ALWAYS:
        audit(plugin_id, perm, scope, ALLOW, reason=key or "", context=context)
        return ALLOW
    if state == BLOCK_ALWAYS:
        audit(plugin_id, perm, scope, BLOCK, reason=key or "", context=context)
        return BLOCK
    if not interactive:
        try:
            INBOX(plugin_id, perm, scope, context)
        except Exception as e:  # the inbox is best effort; the block is not
            audit(plugin_id, perm, scope, BLOCK, event="inbox", reason=f"inbox failed: {e}")
        audit(plugin_id, perm, scope, BLOCK, reason="undecided, headless", context=context)
        return BLOCK
    item = request(plugin_id, perm, scope, context)
    got = wait(item["id"], timeout)
    if got is None:
        audit(plugin_id, perm, scope, BLOCK, reason="undecided, timed out", context=context)
        return BLOCK
    decision = ALLOW if got.startswith("allow") else BLOCK
    audit(plugin_id, perm, scope, decision, reason=got, context=context)
    return decision
