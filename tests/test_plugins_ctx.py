"""ctx: every gated call goes through the permission check; services are replaceable.

    python -m pytest tests/test_plugins_ctx.py
"""

from __future__ import annotations

import sys

import pytest

from _plugins_helpers import UTF8, installed
from plugins import PermissionBlocked, PluginError
from plugins import ctx as C
from plugins import permissions, registry

ALL = ["net", "fs.read", "fs.write", "subprocess", "token.read", "message.send",
       "node.write", "task.write"]


@pytest.fixture(autouse=True)
def _home(brain_home, monkeypatch):
    monkeypatch.setattr(permissions, "INBOX", lambda *a: None)
    return brain_home


class FakeGraph:
    def __init__(self):
        self.created = []

    def connect(self):
        raise AssertionError("not used")


def make(tmp_path, perms=ALL, allow=True, **svc):
    installed(tmp_path, perms=perms, enable=False)
    if allow:
        for p in perms:
            permissions.set_state("hello", p, None, permissions.ALLOW_ALWAYS)
    services = C.Services(**svc)
    return C.make_ctx("hello", services=services, timeout=0.1)


def resp(url="http://x/", body=b"{}", status=200):
    return C.Response(status, {}, body, url)


def test_undeclared_or_undecided_permission_blocks(tmp_path):
    ctx = make(tmp_path, perms=["net"], allow=False,
               fetch=lambda *a, **k: resp())
    with pytest.raises(PermissionBlocked):
        ctx.net.get("http://x.com/")           # declared, never allowed: block (headless)
    with pytest.raises(PermissionBlocked):
        ctx.tasks.add("t")                     # not declared
    assert permissions.audit_log("hello")


def test_net_get_post_and_redirect_guard(tmp_path):
    calls = []

    def fetch(method, url, *, headers, body, timeout, guard):
        calls.append((method, url, headers, body))
        guard("http://other.com/next")
        return resp(url)

    ctx = make(tmp_path, perms=["net"], allow=False, fetch=fetch)
    permissions.set_state("hello", "net", "x.com", permissions.ALLOW_ALWAYS)
    with pytest.raises(PermissionBlocked):     # the redirect to another host asks again
        ctx.net.get("http://x.com/a", params={"q": "1 2"})
    assert calls[0][:2] == ("GET", "http://x.com/a?q=1+2")
    permissions.set_state("hello", "net", "other.com", permissions.ALLOW_ALWAYS)
    assert ctx.net.post("http://x.com/", json_body={"a": 1}).status == 200
    assert calls[1][2]["Content-Type"] == "application/json" and calls[1][3] == b'{"a": 1}'
    ctx.net.post("http://x.com/", data={"a": "b"})
    assert calls[2][3] == b"a=b"
    ctx.net.post("http://x.com/", data="raw")
    assert calls[3][3] == b"raw"


def test_net_refuses_non_http_urls(tmp_path):
    ctx = make(tmp_path)
    for url in ("file:///etc/passwd", "ftp://x/", "nonsense"):
        with pytest.raises(PluginError, match="not an http"):
            ctx.net.get(url)


def test_response_helpers():
    r = resp(body='{"a": "é"}'.encode())
    assert r.json() == {"a": "é"} and r.text == '{"a": "é"}'


def test_fs_relative_paths_land_in_the_data_dir(tmp_path):
    ctx = make(tmp_path)
    p = ctx.fs.write("notes/a.txt", "olá")
    assert p.startswith(str(registry.data_dir("hello").resolve()))
    assert ctx.fs.read("notes/a.txt") == "olá"
    assert ctx.fs.read("notes/a.txt", binary=True) == "olá".encode()


def test_fs_scope_is_the_real_path(tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("s", encoding=UTF8)
    ctx = make(tmp_path, perms=["fs.read"], allow=False)
    permissions.set_state("hello", "fs.read", str(registry.data_dir("hello")), permissions.ALLOW_ALWAYS)
    registry.data_dir("hello").mkdir(parents=True, exist_ok=True)
    link = registry.data_dir("hello") / "link"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("no symlinks")
    with pytest.raises(PermissionBlocked):     # a link out of the allowed dir does not count
        ctx.fs.read("link")
    with pytest.raises(PermissionBlocked):
        ctx.fs.read(str(outside))


def test_fs_read_size_cap(tmp_path, monkeypatch):
    ctx = make(tmp_path)
    ctx.fs.write("big.txt", "x" * 20)
    monkeypatch.setattr(C, "FS_READ_MAX", 10)
    with pytest.raises(PluginError, match="larger than"):
        ctx.fs.read("big.txt")


def test_run_executes_a_program_without_a_shell(tmp_path):
    ctx = make(tmp_path)
    permissions.set_state("hello", "subprocess", sys.executable, permissions.ALLOW_ALWAYS)
    out = ctx.run(sys.executable, ["-c", "import sys; print('a;b'); sys.exit(3)"])
    assert out["returncode"] == 3 and out["stdout"].strip() == "a;b"


def test_run_blocked_missing_and_empty(tmp_path):
    ctx = make(tmp_path, perms=["subprocess:git"], allow=False)
    with pytest.raises(PermissionBlocked):
        ctx.run("git", ["--version"])
    with pytest.raises(PluginError, match="no command"):
        ctx.run("")
    ctx2 = make(tmp_path / "2", perms=["subprocess"])
    with pytest.raises(PluginError, match="not found"):
        ctx2.run("definitely-not-a-binary-xyz")


def test_token_from_service_and_missing(tmp_path):
    ctx = make(tmp_path, token=lambda n: {"gh": "s3cret"}.get(n))
    assert ctx.token("gh") == "s3cret"
    with pytest.raises(PluginError, match="no token"):
        ctx.token("other")
    with pytest.raises(PluginError, match="no name"):
        ctx.token(" ")


def test_token_env_name_mapping(monkeypatch):
    monkeypatch.setenv("MEMORY_LEDGER_PLUGIN_TOKEN_MY_KEY", "v")
    assert C._env_token("my-key") == "v"
    assert C._env_token("absent") is None


def test_messages_send_uses_the_service_and_the_channel_scope(tmp_path):
    sent = []
    ctx = make(tmp_path, perms=["message.send:#ops"], allow=False,
               send_message=lambda ch, t: sent.append((ch, t)) or {"ok": True})
    permissions.set_state("hello", "message.send", "#ops", permissions.ALLOW_ALWAYS)
    assert ctx.messages.send("#ops", "hi")["ok"] and sent == [("#ops", "hi")]
    with pytest.raises(PermissionBlocked):
        ctx.messages.send("#general", "hi")
    with pytest.raises(PluginError, match="no channel"):
        ctx.messages.send("", "x")


def test_tasks_and_nodes_against_the_real_graph(tmp_path):
    import graph
    ctx = make(tmp_path, graph=graph)
    t = ctx.tasks.add("pay rent", due="2027-01-05")
    assert t["type"] == "task" and t["props"]["plugin"] == "hello" or t["type"] == "task"
    assert any(x["id"] == t["id"] for x in ctx.tasks.list())
    assert ctx.nodes.get(t["id"])["title"] == "pay rent"
    assert ctx.nodes.get("nope") is None
    n = ctx.nodes.add("note", "idea", "body")
    assert [x["id"] for x in ctx.nodes.search("idea", type="note")] == [n["id"]]
    assert ctx.nodes.search("idea", type="task") == []
    done = ctx.tasks.complete(t["id"], "ok")
    assert done["status"] != "open"
    with pytest.raises(PluginError, match="not a task"):
        ctx.tasks.complete(n["id"])
    with pytest.raises(PluginError, match="not a task"):
        ctx.tasks.complete("ghost")


def test_task_write_is_gated(tmp_path):
    ctx = make(tmp_path, perms=["task.write"], allow=False)
    with pytest.raises(PermissionBlocked):
        ctx.tasks.add("x")
    with pytest.raises(PermissionBlocked):
        ctx.tasks.list()


def test_store_roundtrip_limit_and_json_only(tmp_path, monkeypatch):
    ctx = make(tmp_path, perms=[])
    s = ctx.store
    assert s.get("k", "d") == "d"
    s.set("k", {"a": [1, 2]})
    s.set("j", 1)
    assert s.get("k") == {"a": [1, 2]} and s.keys() == ["j", "k"] and s.all()["j"] == 1
    s.delete("j")
    assert s.keys() == ["k"]
    with pytest.raises(TypeError):
        s.set("bad", object())
    monkeypatch.setattr(C, "STORE_MAX_BYTES", 30)
    with pytest.raises(PluginError, match="larger than"):
        s.set("big", "x" * 100)


def test_log_rotates_and_truncates(tmp_path, monkeypatch):
    ctx = make(tmp_path, perms=[])
    ctx.log("a" * 5000)
    line = registry.log_path("hello").read_text(encoding=UTF8)
    assert len(line.split(" ", 1)[1].strip()) == 4000
    monkeypatch.setattr(C, "LOG_MAX_BYTES", 10)
    ctx.log("again")
    assert registry.log_path("hello").with_suffix(".log.1").exists()


def test_register_validation_and_lookup(tmp_path):
    ctx = make(tmp_path, perms=[])
    ctx.register("hook", "message.receive", print, order=2)
    ctx.register("action", "go")
    assert ctx.registered("hook")["message.receive"]["order"] == 2
    assert ctx.registered("none") == {}
    for args in (("", "x"), ("hook", ""), (1, "x")):
        with pytest.raises(PluginError):
            ctx.register(*args)
    with pytest.raises(PluginError, match="callable"):
        ctx.register("hook", "x", "not callable")


def test_make_ctx_reads_manifest_and_config(tmp_path):
    installed(tmp_path, extra_yaml="config:\n  a: 1\n", enable=False)
    registry.set_config("hello", {"a": 5})
    c = C.make_ctx("hello")
    assert c.manifest["id"] == "hello" and c.config == {"a": 5} and c.api == 1
    assert c.dir == registry.plugin_dir("hello")
