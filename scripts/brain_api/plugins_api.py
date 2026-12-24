"""Brain plugins over HTTP: the list, the permission popup, and managing one plugin.

The engine is `scripts/plugins/` (docs/plugins.md); every route here is a thin
call into it, so the CLI (`plugin.py`) and the page can never disagree.

Reads are open on a `--no-write` server; every POST goes through
`require_writable`. Two routes are shaped by the contract
(docs/contrato-plugins-2026-11.md) rather than by this API's flat style:
`GET /api/plugins/pending` and `POST /api/plugins/pending/{id}`. The rest follow
the house shape — `GET /api/plugin?id=`, `POST /api/plugin-<verb>` with the id in
the body — which also keeps a plugin whose id is `pending` or `events` from being
shadowed by a route.

The popup learns about requests from `GET /api/plugins/events` (Server-Sent
Events: one `pending` event whenever the waiting set changes, a comment every
15 s to keep proxies awake) or, where EventSource is not available, by polling
`GET /api/plugins/pending`. A request is answered with one of
`allow_once | allow_always | block_once | block_always`; the `*_always` answers
are saved as the decision, the `*_once` ones only release the waiting call.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field

from plugins import ManifestError, PluginError
from plugins import evaluate as plugin_eval
from plugins import intake as plugin_intake
from plugins import install as plugin_install
from plugins import loader as plugin_loader
from plugins import permissions as perms
from plugins import registry
from plugins.manifest import format_perm, id_ok, parse_perm

from .models import Body, T, Text
from .writes import ENVELOPE_RESPONSES, body, clip, reply, require_writable

TAG = "plugins"
AUDIT_LIMIT = 50
SSE_TICK_S = 0.5
SSE_PING_S = 15.0
# An open stream ends after this long; EventSource reconnects by itself, so a
# tab left open for a week never pins one generator for a week.
SSE_MAX_S = 600.0

read_router = APIRouter(prefix="/api", tags=[TAG])
write_router = APIRouter(prefix="/api", tags=[TAG], dependencies=[Depends(require_writable)],
                         responses=ENVELOPE_RESPONSES)


# ------------------------------------------------------------------ bodies
class PendingAnswer(Body):
    decision: Text = T("allow_once, allow_always, block_once or block_always.")


class PluginId(Body):
    id: Text = T("The plugin id.")


class PluginPermission(Body):
    id: Text = T("The plugin id.")
    permission: Text = T("`perm[:scope]`, e.g. `net:api.slack.com` or `task.write`.")
    state: Text = T("allow_always, block_always, or undecided (revoke).")


class PluginRevoke(Body):
    id: Text = T("The plugin id.")
    permission: Text = T("One `perm[:scope]` to revoke; empty revokes every decision.")


class PluginEnable(Body):
    id: Text = T("The plugin id.")
    enabled: bool = Field(False, description="True enables it (only if its files are "
                                             "still the approved ones), false disables it.")


class PluginSource(Body):
    source: Text = T("A git repository URL (https, `git+…`, `….git`) or a URL to a `.zip`. "
                     "A path on the server is refused.")
    ref: Text = T("Branch or tag, for a git source; empty is the default branch.")


class PluginPick(Body):
    id: Text = T("The plugin id, as listed by the evaluation.")
    sha256: Text = T("The `report.sha256` of the evaluation the owner reviewed.")


class PluginInstall(Body):
    session: Text = T("The `session` the evaluation returned.")
    plugins: list[PluginPick] = Field(default_factory=list,
                                      description="The plugins to install, picked from the "
                                                  "session's candidates.")


class PluginSession(Body):
    session: Text = T("The `session` the evaluation returned.")


# ------------------------------------------------------------------ helpers
def _refuse(error: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": error}, status_code=status)


def _known(pid: str) -> bool:
    return id_ok(pid) and (registry.state(pid) is not None or registry.plugin_dir(pid).exists())


def _manifest_or_none(pid: str) -> dict | None:
    try:
        return registry.manifest_of(pid)
    except (ManifestError, PluginError):
        return None


def _permission_rows(pid: str, manifest: dict | None) -> list[dict]:
    try:
        return perms.summary(pid, manifest if manifest is not None else {"permissions": []})
    except PluginError:
        return []


def _expires(item: dict) -> str | None:
    try:
        ts = datetime.fromisoformat(str(item.get("ts")))
    except ValueError:
        return None
    return (ts + timedelta(seconds=perms.PENDING_TIMEOUT_S)).isoformat(timespec="seconds")


def _pending_items(plugin_id: str | None = None) -> list[dict]:
    """Unanswered requests, each with what the popup shows: the plugin's name,
    the permission as one string, and when the waiting call gives up."""
    names: dict[str, str] = {}
    now = datetime.now().astimezone()
    out = []
    for item in perms.pending(plugin_id):
        pid = str(item.get("plugin") or "")
        if pid not in names:
            m = _manifest_or_none(pid) if id_ok(pid) else None
            names[pid] = (m or {}).get("name") or pid
        exp = _expires(item)
        expired = False
        if exp:
            try:
                expired = datetime.fromisoformat(exp) <= now
            except ValueError:
                pass
        out.append({**item, "name": names[pid],
                    "permission": format_perm(str(item.get("perm") or ""), item.get("scope")),
                    "expires_at": exp, "expired": expired})
    return out


def _pending_payload() -> dict:
    items = _pending_items()
    return {"ok": True, "pending": items, "count": sum(1 for i in items if not i["expired"])}


def _summary(item: dict, waiting: dict[str, int]) -> dict:
    pid = item["id"]
    manifest = _manifest_or_none(pid)
    out = {k: v for k, v in item.items() if k not in ("permissions", "config", "approved_sha256")}
    out["permissions"] = _permission_rows(pid, manifest)
    out["pending"] = waiting.get(pid, 0)
    if manifest:
        out.setdefault("version", manifest.get("version"))
        out["description"] = manifest.get("description", "")
    return out


def _detail(pid: str) -> dict:
    st = registry.state(pid) or {}
    manifest = _manifest_or_none(pid)
    plugin = {"id": pid, **{k: v for k, v in st.items() if k != "config"}}
    if manifest:
        plugin.update(name=manifest.get("name"), description=manifest.get("description", ""),
                      api=manifest.get("api"), entry=manifest.get("entry"),
                      manifest_version=manifest.get("version"))
    else:
        try:
            registry.manifest_of(pid)
        except (ManifestError, PluginError) as e:
            plugin["manifest_error"] = str(e)
    backups = [{"name": b["name"], "removed": b["removed"],
                "at": datetime.fromtimestamp(b["mtime"]).astimezone().isoformat(timespec="seconds")}
               for b in plugin_install.backups(pid)]
    return {"ok": True, "plugin": plugin, "config": registry.config_of(pid),
            "permissions": _permission_rows(pid, manifest),
            "report": plugin_eval.read_report(pid),
            "pending": _pending_items(pid),
            "audit": perms.audit_log(pid, AUDIT_LIMIT),
            "backups": backups, "plugins_off": plugin_loader.plugins_disabled()}


# ------------------------------------------------------------------ reads
@read_router.get("/plugins", summary="Every installed brain plugin",
                 description="Each plugin's state (`enabled`, `disabled`, `failed` with its "
                             "error), version, risk from the install evaluation, every "
                             "permission with its saved decision, and how many calls are "
                             "waiting for an answer. `plugins_off` is true when the server "
                             "runs with `--no-plugins` (nothing is loaded; the files can "
                             "still be managed).")
def plugins_list():
    waiting: dict[str, int] = {}
    pending = _pending_items()
    for i in pending:
        if not i["expired"]:
            waiting[i["plugin"]] = waiting.get(i["plugin"], 0) + 1
    items = [_summary(p, waiting) for p in registry.list_plugins()]
    return {"ok": True, "plugins": items, "pending": sum(waiting.values()),
            "plugins_off": plugin_loader.plugins_disabled()}


@read_router.get("/plugins/pending", summary="Permission requests waiting for the owner",
                 description="Calls a plugin made for a permission nobody decided yet. Each "
                             "waits up to 120 s (`expires_at`); one past it is `expired` and "
                             "no longer waited on. `count` counts the live ones.")
def plugins_pending():
    return _pending_payload()


@read_router.get("/plugins/events", summary="The pending requests as a Server-Sent Events stream",
                 description="`event: pending` with the same body as `/api/plugins/pending`, "
                             "sent at once and again whenever the set of waiting requests "
                             "changes; a comment line every 15 s otherwise. The stream ends "
                             "after 10 minutes and the browser reconnects. `once=true` sends "
                             "the first event and ends.",
                 response_class=StreamingResponse)
async def plugins_events(request: Request,
                         once: bool = Query(False, description="Send one event and close.")):
    async def stream():
        last, idle, started = None, 0.0, time.monotonic()
        yield "retry: 3000\n\n"
        while True:
            payload = await asyncio.to_thread(_pending_payload)
            sig = json.dumps([(i["id"], i.get("decision"), i["expired"])
                              for i in payload["pending"]])
            if sig != last:
                last, idle = sig, 0.0
                yield f"event: pending\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif idle >= SSE_PING_S:
                idle = 0.0
                yield ": ping\n\n"
            if once or time.monotonic() - started > SSE_MAX_S:
                return
            await asyncio.sleep(SSE_TICK_S)
            idle += SSE_TICK_S
            if await request.is_disconnected():
                return

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


@read_router.get("/plugin", summary="One plugin: state, permissions, evaluation, audit",
                 description="Its state and manifest summary, its config, every permission "
                             "with its decision, the evaluation report written when it was "
                             "installed, its waiting requests, the last 50 audit entries and "
                             "its backups.")
def plugin_detail(id: str = Query("", description="The plugin id.")):
    pid = clip(id, 64)
    if not pid:
        return _refuse("missing id")
    if not _known(pid):
        return _refuse(f"no plugin {pid}", 404)
    return _detail(pid)


# ------------------------------------------------------------------ writes
@write_router.post("/plugins/pending/{pending_id}", summary="Answer a permission request",
                   description="`allow_once` / `block_once` release the waiting call and save "
                               "nothing; `allow_always` / `block_always` also save the "
                               "decision for that plugin, permission and scope. 404 when the "
                               "request is gone (answered, or timed out).")
def plugins_answer(pending_id: str, data: PendingAnswer = body(PendingAnswer)):
    decision = clip(data.decision, 20)
    if decision not in perms.ANSWERS:
        return _refuse("decision must be one of " + ", ".join(perms.ANSWERS))
    try:
        item = perms.answer(clip(pending_id, 40), decision, by="web-ui")
    except PluginError as e:
        return _refuse(str(e), 404 if "no pending request" in str(e) else 409)
    return {"ok": True, "pending": item, "decision": decision}


@write_router.post("/plugin-permission", summary="Decide one permission ahead of time",
                   description="Saves `allow_always` or `block_always` for `perm[:scope]`; "
                               "`undecided` revokes it. A scope narrower than the declared "
                               "one is allowed (the most specific decision wins).")
def plugin_permission(data: PluginPermission = body(PluginPermission)):
    pid, key, state = clip(data.id, 64), clip(data.permission, 300), clip(data.state, 20)
    if not pid:
        return _refuse("missing id")
    if not _known(pid):
        return _refuse(f"no plugin {pid}", 404)
    if state not in perms.STATES:
        return _refuse("state must be one of " + ", ".join(perms.STATES))
    try:
        perm, scope = parse_perm(key)
        res = perms.set_state(pid, perm, scope, state, by="web-ui")
    except PluginError as e:
        return _refuse(str(e))
    return {"ok": True, **res, "permissions": _permission_rows(pid, _manifest_or_none(pid))}


@write_router.post("/plugin-revoke", summary="Revoke decisions (back to undecided)",
                   description="One permission, or every saved decision of the plugin when "
                               "`permission` is empty. The next call asks again.")
def plugin_revoke(data: PluginRevoke = body(PluginRevoke)):
    pid, key = clip(data.id, 64), clip(data.permission, 300)
    if not pid:
        return _refuse("missing id")
    if not _known(pid):
        return _refuse(f"no plugin {pid}", 404)
    try:
        revoked = perms.revoke(pid, *parse_perm(key)) if key else perms.revoke(pid)
    except PluginError as e:
        return _refuse(str(e))
    return {"ok": True, "id": pid, "revoked": revoked,
            "permissions": _permission_rows(pid, _manifest_or_none(pid))}


@write_router.post("/plugin-enable", summary="Enable or disable a plugin",
                   description="Enabling checks the files on disk still hash to what was "
                               "approved at install; a changed plugin is refused. The change "
                               "takes effect the next time plugins are loaded.")
def plugin_enable(data: PluginEnable = body(PluginEnable)):
    pid = clip(data.id, 64)
    if not pid:
        return _refuse("missing id")
    if not _known(pid):
        return _refuse(f"no plugin {pid}", 404)
    try:
        st = registry.enable(pid) if data.enabled else registry.disable(pid)
    except PluginError as e:
        return _refuse(str(e))
    return {"ok": True, "id": pid, "status": st.get("status"), "error": st.get("error", "")}


@write_router.post("/plugin-remove", summary="Remove a plugin (kept as a backup)",
                   description="Moves it to `<home>/plugins/_backup/<id>/<version>-removed-<ts>/` "
                               "and revokes its decisions. Nothing is deleted: its data, "
                               "store and log stay, and `plugin.py rollback` can bring it back.")
def plugin_remove(data: PluginId = body(PluginId)):
    pid = clip(data.id, 64)
    if not pid:
        return _refuse("missing id")
    if not _known(pid):
        return _refuse(f"no plugin {pid}", 404)
    try:
        return reply(plugin_install.uninstall(pid))
    except PluginError as e:
        return _refuse(str(e))


# ------------------------------------------------------------------ install intake
UPLOAD_MAX = plugin_install.MAX_BYTES


def _opened(res: dict):
    if not res.get("ok"):
        return _refuse(res.get("error", "could not open the source"))
    return res


@write_router.post("/plugin-evaluate", summary="Evaluate a plugin source before installing",
                   description="Stages a git repository or a `.zip` URL, finds every plugin in "
                               "it and checks each against the contract (docs/plugins.md, "
                               "\"Install contract\"). Installs nothing and runs nothing from "
                               "the source. Returns a `session` to install from; it expires "
                               "after 30 minutes.")
def plugin_evaluate(data: PluginSource = body(PluginSource)):
    source = clip(data.source, 2000).strip()
    if not source:
        return _refuse("missing source")
    try:
        return _opened(plugin_intake.open_session(source, ref=clip(data.ref, 200).strip() or None))
    except PluginError as e:
        return _refuse(str(e))


@write_router.post("/plugin-upload", summary="Evaluate an uploaded .zip before installing",
                   description="The request body is the raw `.zip` (`Content-Type: "
                               "application/zip`), at most 20 MB. Same result as "
                               "`/api/plugin-evaluate`.")
async def plugin_upload(request: Request):
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > UPLOAD_MAX:
            return _refuse(f"larger than {UPLOAD_MAX // (1024 * 1024)} MB", 413)
        chunks.append(chunk)
    if not total:
        return _refuse("empty upload")
    with tempfile.NamedTemporaryFile(prefix="upload-", suffix=".zip", delete=False,
                                     dir=_upload_dir()) as f:
        for c in chunks:
            f.write(c)
        path = f.name
    try:
        return _opened(await asyncio.to_thread(plugin_intake.open_session, path, kind="zip"))
    except PluginError as e:
        return _refuse(str(e))
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _upload_dir() -> str:
    d = registry.staging_dir()
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


@write_router.post("/plugin-install", summary="Install the plugins picked from an evaluation",
                   description="Each pick carries the sha256 of the evaluation that was "
                               "reviewed; a plugin whose files changed, or that does not meet "
                               "the contract, is refused. One failing never stops the others. "
                               "Installed plugins are disabled until enabled.")
def plugin_install_picks(data: PluginInstall = body(PluginInstall)):
    picks = [{"id": clip(p.id, 64), "sha256": clip(p.sha256, 100)} for p in data.plugins]
    try:
        out = plugin_intake.install_session(clip(data.session, 80), picks)
        # `ok` is "the request was handled": each result says whether that plugin went in.
        return {**out, "ok": True, "all_installed": out["ok"]}
    except PluginError as e:
        return _refuse(str(e))


@write_router.post("/plugin-install-cancel", summary="Discard an evaluation session",
                   description="Deletes what was staged for the session.")
def plugin_install_cancel(data: PluginSession = body(PluginSession)):
    try:
        return reply(plugin_intake.close_session(clip(data.session, 80)))
    except PluginError as e:
        return _refuse(str(e))
