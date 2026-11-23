"""The API a plugin receives in `register(ctx)` (api: 1).

| call                                         | permission            |
|----------------------------------------------|-----------------------|
| ctx.net.get/post(url, ...)                   | net:<host>            |
| ctx.fs.read(path) / ctx.fs.write(path, data) | fs.read / fs.write    |
| ctx.run(cmd, args)                           | subprocess:<cmd>      |
| ctx.token(name)                              | token.read:<name>     |
| ctx.messages.send(channel, text)             | message.send:<canal>  |
| ctx.nodes.add (search/get need nothing)      | node.write            |
| ctx.tasks.add/list/complete                  | task.write            |
| ctx.log, ctx.config, ctx.store               | none                  |

Every gated call goes through `permissions.check`; a refusal raises
`PermissionBlocked`. The side effects (HTTP, Slack, tokens, the inbox) are
`Services` the caller can replace, which is how tests and later phases plug
in without monkeypatching.

`ctx.register(kind, name, fn)` records what the plugin offers (hooks, UI
actions, trigger types); the phases that consume them read
`ctx.registrations`.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import API_VERSION, PermissionBlocked, PluginError
from . import permissions, registry
from .manifest import normalize_path

NET_TIMEOUT_S = 30
NET_MAX_BYTES = 10_000_000
RUN_TIMEOUT_S = 60
RUN_OUTPUT_MAX = 1_000_000
FS_READ_MAX = 20_000_000
LOG_MAX_BYTES = 1_000_000
STORE_MAX_BYTES = 5_000_000
LIST_LIMIT = 200


# ------------------------------------------------------------------ services
@dataclass
class Response:
    status: int
    headers: dict
    body: bytes
    url: str

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


def _env_token(name: str) -> str | None:
    """MEMORY_LEDGER_PLUGIN_TOKEN_<NAME> (or the SECOND_BRAIN_ spelling)."""
    from _switch import _env
    var = "PLUGIN_TOKEN_" + "".join(c if c.isalnum() else "_" for c in name).upper()
    return _env(var) or None


def _slack_send(channel: str, text: str) -> dict:
    import trigger
    cfg = trigger.load_config()
    token = trigger.secret(cfg, "slack", "bot_token")
    res = trigger.slack_api("chat.postMessage", token, channel=channel, text=text)
    return {"ok": True, "channel": res.get("channel", channel), "ts": res.get("ts", "")}


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, guard: Callable[[str], None]):
        self.guard = guard

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.guard(newurl)            # a redirect to another host asks again
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urllib_fetch(method: str, url: str, *, headers: dict, body: bytes | None,
                  timeout: float, guard: Callable[[str], None]) -> Response:
    opener = urllib.request.build_opener(_GuardedRedirect(guard))
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        resp = e
    with resp:
        data = resp.read(NET_MAX_BYTES + 1)
        if len(data) > NET_MAX_BYTES:
            raise PluginError(f"{url}: response larger than {NET_MAX_BYTES} bytes")
        return Response(resp.status if hasattr(resp, "status") else resp.code,
                        dict(resp.headers.items()), data, resp.geturl())


@dataclass
class Services:
    """The outside world, replaceable. Defaults: urllib, env tokens, Slack via
    the trigger config, the graph for nodes and tasks."""
    fetch: Callable[..., Response] = _urllib_fetch
    token: Callable[[str], "str | None"] = _env_token
    send_message: Callable[[str, str], dict] = _slack_send
    graph: Any = None          # module with connect/api_create_node/...; lazy


# ------------------------------------------------------------------ helpers
class _Gate:
    def __init__(self, c: "Ctx"):
        self._c = c

    def _need(self, perm: str, scope: str | None, context: str) -> None:
        c = self._c
        got = permissions.check(c.id, perm, scope, interactive=c.interactive,
                                context=context, manifest=c.manifest, timeout=c.timeout)
        if got != permissions.ALLOW:
            raise PermissionBlocked(c.id, perm, scope)


class Net(_Gate):
    def _host(self, url: str) -> str:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise PluginError(f"ctx.net: {url!r} is not an http(s) URL")
        return u.hostname.lower()

    def _go(self, method: str, url: str, headers: dict | None, body: bytes | None,
            timeout: float) -> Response:
        self._need("net", self._host(url), f"{method} {url}")

        def guard(newurl: str) -> None:
            self._need("net", self._host(newurl), f"{method} {newurl} (redirect)")
        return self._c.services.fetch(method, url, headers=dict(headers or {}), body=body,
                                      timeout=timeout, guard=guard)

    def get(self, url: str, *, params: dict | None = None, headers: dict | None = None,
            timeout: float = NET_TIMEOUT_S) -> Response:
        if params:
            url += ("&" if urllib.parse.urlsplit(url).query else "?") + urllib.parse.urlencode(params)
        return self._go("GET", url, headers, None, timeout)

    def post(self, url: str, *, data: Any = None, json_body: Any = None,
             headers: dict | None = None, timeout: float = NET_TIMEOUT_S) -> Response:
        headers = dict(headers or {})
        body: bytes | None
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(data, dict):
            body = urllib.parse.urlencode(data).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif isinstance(data, str):
            body = data.encode("utf-8")
        else:
            body = data
        return self._go("POST", url, headers, body, timeout)


class Fs(_Gate):
    def resolve(self, path: str | os.PathLike) -> Path:
        """Relative paths land in the plugin's data dir; the result is real
        (symlinks resolved), so the permission is checked on where the bytes are."""
        p = Path(os.path.expanduser(str(path)))
        if not p.is_absolute():
            base = registry.data_dir(self._c.id)
            base.mkdir(parents=True, exist_ok=True)
            p = base / p
        return Path(os.path.realpath(p))

    def read(self, path: str | os.PathLike, *, binary: bool = False) -> str | bytes:
        p = self.resolve(path)
        self._need("fs.read", normalize_path(str(p)), f"read {p}")
        if p.stat().st_size > FS_READ_MAX:
            raise PluginError(f"ctx.fs.read: {p} is larger than {FS_READ_MAX} bytes")
        data = p.read_bytes()
        return data if binary else data.decode("utf-8", errors="replace")

    def write(self, path: str | os.PathLike, data: str | bytes) -> str:
        p = self.resolve(path)
        self._need("fs.write", normalize_path(str(p)), f"write {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_bytes(bytes(data))
        return str(p)


class Messages(_Gate):
    def send(self, channel: str, text: str) -> dict:
        channel = str(channel or "").strip()
        if not channel:
            raise PluginError("ctx.messages.send: no channel")
        self._need("message.send", channel, f"send to {channel}: {str(text)[:120]}")
        return self._c.services.send_message(channel, str(text))


class _GraphUser(_Gate):
    def _graph(self):
        g = self._c.services.graph
        if g is None:
            import graph as g
        return g


class Nodes(_GraphUser):
    def add(self, type: str, title: str, body: str = "", props: dict | None = None,
            status: str = "", due: str = "") -> dict:
        self._need("node.write", None, f"add {type}: {title[:120]}")
        g = self._graph()
        con = g.connect()
        try:
            res = g.api_create_node(con, type, title, body,
                                    {**(props or {}), "plugin": self._c.id}, status, due)
        finally:
            con.close()
        if not res.get("ok"):
            raise PluginError(f"ctx.nodes.add: {res.get('error')}")
        return res["node"]

    def get(self, node_id: str) -> dict | None:
        g = self._graph()
        con = g.connect()
        try:
            row = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            return g._node_dict(row) if row else None
        finally:
            con.close()

    def search(self, query: str, *, type: str | None = None, limit: int = 20) -> list[dict]:
        import re
        g = self._graph()
        limit = max(1, min(int(limit), LIST_LIMIT))
        terms = " ".join(f'"{t}"*' for t in re.findall(r"\w+", query or ""))
        con = g.connect()
        try:
            if terms:
                rows = con.execute(
                    "SELECT n.* FROM nodes_fts f JOIN nodes n ON n.rowid=f.rowid"
                    " WHERE nodes_fts MATCH ? ORDER BY rank LIMIT ?", (terms, limit * 4)).fetchall()
            else:
                rows = con.execute("SELECT * FROM nodes ORDER BY updated DESC LIMIT ?",
                                   (limit * 4,)).fetchall()
            out = [g._node_dict(r) for r in rows]
        finally:
            con.close()
        if type:
            out = [n for n in out if n["type"] == type]
        return out[:limit]


class Tasks(_GraphUser):
    def add(self, title: str, body: str = "", due: str = "", props: dict | None = None) -> dict:
        self._need("task.write", None, f"add task: {title[:120]}")
        g = self._graph()
        con = g.connect()
        try:
            res = g.api_create_node(con, "task", title, body,
                                    {**(props or {}), "plugin": self._c.id}, "open", due)
        finally:
            con.close()
        if not res.get("ok"):
            raise PluginError(f"ctx.tasks.add: {res.get('error')}")
        return res["node"]

    def list(self, status: str = "open", limit: int = 50) -> list[dict]:
        self._need("task.write", None, f"list tasks ({status})")
        g = self._graph()
        limit = max(1, min(int(limit), LIST_LIMIT))
        con = g.connect()
        try:
            if status:
                rows = con.execute("SELECT * FROM nodes WHERE type='task' AND status=?"
                                   " ORDER BY updated DESC LIMIT ?", (status, limit)).fetchall()
            else:
                rows = con.execute("SELECT * FROM nodes WHERE type='task'"
                                   " ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
            return [g._node_dict(r) for r in rows]
        finally:
            con.close()

    def complete(self, node_id: str, note: str = "") -> dict:
        self._need("task.write", None, f"complete {node_id}")
        g = self._graph()
        con = g.connect()
        try:
            row = con.execute("SELECT type FROM nodes WHERE id=?", (node_id,)).fetchone()
            if row is None or row[0] != "task":
                raise PluginError(f"ctx.tasks.complete: {node_id} is not a task")
            res = g.api_complete(con, node_id, note)
        finally:
            con.close()
        if not res.get("ok"):
            raise PluginError(f"ctx.tasks.complete: {res.get('error')}")
        return res["node"]


class Store:
    """A small JSON key-value store per plugin (`_store/<id>.json`)."""

    def __init__(self, plugin_id: str):
        self._path = registry.store_path(plugin_id)

    def _all(self) -> dict:
        d = registry.read_json(self._path, {})
        return d if isinstance(d, dict) else {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._all().get(str(key), default)

    def set(self, key: str, value: Any) -> None:
        json.dumps(value)  # must be JSON
        with registry.updating(self._path, {}) as d:
            d[str(key)] = value
            if len(json.dumps(d)) > STORE_MAX_BYTES:
                raise PluginError(f"ctx.store: larger than {STORE_MAX_BYTES} bytes")

    def delete(self, key: str) -> None:
        with registry.updating(self._path, {}) as d:
            d.pop(str(key), None)

    def keys(self) -> list[str]:
        return sorted(self._all())

    def all(self) -> dict:
        return self._all()


# ------------------------------------------------------------------ ctx
@dataclass
class Ctx:
    id: str
    manifest: dict
    dir: Path
    interactive: bool = False
    config: dict = field(default_factory=dict)
    services: Services = field(default_factory=Services)
    timeout: float = permissions.PENDING_TIMEOUT_S
    api: int = API_VERSION
    registrations: dict = field(default_factory=dict)

    def __post_init__(self):
        self.net = Net(self)
        self.fs = Fs(self)
        self.messages = Messages(self)
        self.nodes = Nodes(self)
        self.tasks = Tasks(self)
        self.store = Store(self.id)

    def run(self, cmd: str, args: list | tuple = (), *, timeout: float = RUN_TIMEOUT_S,
            input: str | None = None, cwd: str | None = None) -> dict:
        """Run a program (never a shell). Permission scope: `cmd` as given."""
        import subprocess

        import _platform
        import _textio
        cmd = str(cmd or "").strip()
        if not cmd:
            raise PluginError("ctx.run: no command")
        argv = [str(a) for a in (args or ())]
        _Gate(self)._need("subprocess", cmd, " ".join([cmd, *argv])[:300])
        if cwd is None and registry.data_dir(self.id).is_dir():
            cwd = str(registry.data_dir(self.id))
        try:
            r = _textio.run_text([_platform.resolve_bin(cmd), *argv], timeout=timeout,
                                 input=input, cwd=cwd)
        except FileNotFoundError:
            raise PluginError(f"ctx.run: {cmd} not found") from None
        except subprocess.TimeoutExpired:
            raise PluginError(f"ctx.run: {cmd} timed out after {timeout}s") from None
        return {"returncode": r.returncode, "stdout": (r.stdout or "")[:RUN_OUTPUT_MAX],
                "stderr": (r.stderr or "")[:RUN_OUTPUT_MAX]}

    def token(self, name: str) -> str:
        name = str(name or "").strip()
        if not name:
            raise PluginError("ctx.token: no name")
        _Gate(self)._need("token.read", name, f"token {name}")
        value = self.services.token(name)
        if not value:
            raise PluginError(f"ctx.token: no token {name!r} is configured")
        return value

    def log(self, msg: Any) -> None:
        p = registry.log_path(self.id)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            if p.stat().st_size > LOG_MAX_BYTES:
                os.replace(p, p.with_suffix(".log.1"))
        except OSError:
            pass
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{registry.now()} {str(msg)[:4000]}\n")

    def register(self, kind: str, name: str, fn: Callable | None = None, **meta: Any) -> None:
        """Offer something to the engine: kind is e.g. "hook", "action",
        "trigger". Later phases decide what each kind means."""
        if not isinstance(kind, str) or not kind or not isinstance(name, str) or not name:
            raise PluginError("ctx.register: kind and name are required")
        if fn is not None and not callable(fn):
            raise PluginError("ctx.register: fn must be callable")
        self.registrations.setdefault(kind, {})[name] = {"fn": fn, **meta}

    def registered(self, kind: str) -> dict:
        return dict(self.registrations.get(kind, {}))


def make_ctx(plugin_id: str, *, manifest: dict | None = None, plugin_dir: Path | None = None,
             interactive: bool = False, config: dict | None = None,
             services: Services | None = None,
             timeout: float = permissions.PENDING_TIMEOUT_S) -> Ctx:
    """The ctx for an installed plugin (manifest and config read from disk
    unless given)."""
    if manifest is None:
        manifest = registry.manifest_of(plugin_id)
    if config is None:
        config = registry.config_of(plugin_id)
    return Ctx(id=plugin_id, manifest=manifest,
               dir=Path(plugin_dir) if plugin_dir else registry.plugin_dir(plugin_id),
               interactive=interactive, config=dict(config),
               services=services or Services(), timeout=timeout)
