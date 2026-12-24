"""The plugins HTTP API (phase 2): the list, the pending requests and their
answers, the SSE stream, and managing one plugin.

It talks to a real `scripts/serve.py` over a throwaway brain, like
tests/test_api.py, so it needs no FastAPI in the interpreter that runs pytest.
A waiting `permissions.check()` runs in THIS process against the same home,
which is the real shape: the plugin's process waits, the page answers.

    python -m pytest tests/test_plugins_api.py
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Iterator

import pytest

from _plugins_helpers import installed
from conftest import HOME_VAR, LOCALHOST, ServeProcess

UP_TIMEOUT_S = 240


class Api:
    def __init__(self, port: int) -> None:
        self.port = port

    def call(self, method: str, path: str, body=None, timeout: float = 60):
        c = http.client.HTTPConnection(LOCALHOST, self.port, timeout=timeout)
        try:
            data = json.dumps(body).encode("utf-8") if body is not None else None
            c.request(method, path, body=data,
                      headers={"Content-Type": "application/json"} if data else {})
            r = c.getresponse()
            raw = r.read()
            ctype = r.getheader("content-type", "")
            return r.status, (json.loads(raw) if ctype.startswith("application/json") else raw), ctype
        finally:
            c.close()

    def get(self, path: str, **q):
        return self.call("GET", path + ("?" + urllib.parse.urlencode(q) if q else ""))

    def post(self, path: str, body=None):
        return self.call("POST", path, {} if body is None else body)


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind((LOCALHOST, 0))
        return s.getsockname()[1]


def _start(home: Path, log: Path, *flags: str) -> Iterator[Api]:
    env = {**os.environ, HOME_VAR: str(home), "SECOND_BRAIN_NO_AUTOSYNC": "1"}
    proc = ServeProcess(home, _free_port(), ("--no-build", "--no-trigger", *flags), env, log)
    try:
        proc.wait_ready()
        api = Api(proc.port)
        deadline = time.time() + UP_TIMEOUT_S
        while time.time() < deadline:
            try:
                if api.get("/api/meta")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        yield api
    finally:
        proc.stop()


@pytest.fixture(scope="module")
def api(module_brain_home: Path, tmp_path_factory) -> Iterator[Api]:
    yield from _start(module_brain_home, tmp_path_factory.mktemp("log") / "server.log")


@pytest.fixture(scope="module")
def readonly(tmp_path_factory) -> Iterator[Api]:
    home = tmp_path_factory.mktemp("ro-brain")
    yield from _start(home, tmp_path_factory.mktemp("rolog") / "server.log", "--no-write")


@pytest.fixture(scope="module")
def plugin(module_brain_home: Path, tmp_path_factory) -> str:
    """One installed, enabled plugin with three declared permissions."""
    installed(tmp_path_factory.mktemp("src"), "demo",
              perms=["net:api.example.com", "task.write", "fs.read:/srv/data"])
    return "demo"


def _waiting_check(perm: str, scope: str | None, result: list) -> threading.Thread:
    from plugins import permissions as perms
    t = threading.Thread(target=lambda: result.append(
        perms.check("demo", perm, scope, interactive=True, context="test", timeout=30)))
    t.start()
    return t


def _pending_id(api: Api, perm: str, timeout: float = 10) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        items = [i for i in api.get("/api/plugins/pending")[1]["pending"] if i["perm"] == perm]
        if items:
            return items[0]
        time.sleep(0.1)
    raise AssertionError(f"no pending request for {perm}")


# ------------------------------------------------------------------ reads
def test_an_empty_brain_has_no_plugins(api: Api) -> None:
    status, body, _ = api.get("/api/plugins")
    assert status == 200 and body["ok"] is True
    assert body["plugins"] == [] and body["pending"] == 0
    assert body["plugins_off"] is False
    assert api.get("/api/plugins/pending")[1] == {"ok": True, "pending": [], "count": 0}


def test_the_list_carries_state_risk_and_permissions(api: Api, plugin: str) -> None:
    body = api.get("/api/plugins")[1]
    (item,) = body["plugins"]
    assert item["id"] == plugin and item["status"] == "enabled" and item["name"] == "Demo"
    assert item["risk"] in ("low", "medium", "high")
    assert "approved_sha256" not in item
    assert {p["permission"]: p["state"] for p in item["permissions"]} == {
        "net:api.example.com": "undecided", "task.write": "undecided",
        "fs.read:/srv/data": "undecided"}


def test_the_detail_has_report_audit_and_config(api: Api, plugin: str) -> None:
    status, body, _ = api.get("/api/plugin", id=plugin)
    assert status == 200 and body["ok"]
    assert body["plugin"]["id"] == plugin and body["plugin"]["api"] == 1
    assert body["report"]["id"] == plugin and "findings" in body["report"]
    assert isinstance(body["audit"], list) and isinstance(body["backups"], list)
    assert body["pending"] == [] and body["config"] == {}


def test_an_unknown_or_bad_id_is_refused(api: Api) -> None:
    assert api.get("/api/plugin", id="nope")[0] == 404
    assert api.get("/api/plugin")[0] == 400
    status, body, _ = api.get("/api/plugin", id="../etc")
    assert status == 404 and body["ok"] is False


# ------------------------------------------------------------------ the popup
@pytest.mark.parametrize("answer,expect,saved", [
    ("allow_once", "allow", "undecided"),
    ("block_once", "block", "undecided"),
])
def test_once_releases_the_call_and_saves_nothing(api: Api, plugin: str, answer, expect, saved):
    result: list = []
    t = _waiting_check("task.write", None, result)
    item = _pending_id(api, "task.write")
    assert item["name"] == "Demo" and item["permission"] == "task.write"
    assert item["expires_at"] and item["expired"] is False and item["context"] == "test"
    listed = next(p for p in api.get("/api/plugins")[1]["plugins"] if p["id"] == plugin)
    assert listed["pending"] == 1
    status, body, _ = api.post(f"/api/plugins/pending/{item['id']}", {"decision": answer})
    assert status == 200 and body["decision"] == answer
    t.join(10)
    assert result == [expect]
    perms = {p["permission"]: p["state"] for p in api.get("/api/plugin", id=plugin)[1]["permissions"]}
    assert perms["task.write"] == saved


def test_always_saves_the_decision_for_that_scope(api: Api, plugin: str) -> None:
    result: list = []
    t = _waiting_check("net", "api.example.com", result)
    item = _pending_id(api, "net")
    assert item["permission"] == "net:api.example.com"
    assert api.post(f"/api/plugins/pending/{item['id']}", {"decision": "allow_always"})[0] == 200
    t.join(10)
    assert result == ["allow"]
    detail = api.get("/api/plugin", id=plugin)[1]
    assert {p["permission"]: p["state"] for p in detail["permissions"]}["net:api.example.com"] \
        == "allow_always"
    assert any(a["event"] == "answer" and a.get("reason") == "web-ui" for a in detail["audit"])
    # decided: the next call does not ask
    from plugins import permissions as perms
    assert perms.check("demo", "net", "api.example.com", interactive=True, timeout=1) == "allow"


def test_block_always_and_answering_twice(api: Api, plugin: str) -> None:
    result: list = []
    t = _waiting_check("fs.read", "/srv/data/x", result)
    item = _pending_id(api, "fs.read")
    assert api.post(f"/api/plugins/pending/{item['id']}", {"decision": "block_always"})[0] == 200
    again = api.post(f"/api/plugins/pending/{item['id']}", {"decision": "allow_once"})
    t.join(10)
    assert result == ["block"]
    assert again[0] in (404, 409) and again[1]["ok"] is False
    states = {p["permission"]: p["state"] for p in api.get("/api/plugin", id=plugin)[1]["permissions"]}
    assert states["fs.read:/srv/data/x"] == "block_always"


def test_a_bad_answer_or_a_gone_request_is_refused(api: Api) -> None:
    status, body, _ = api.post("/api/plugins/pending/p-nothere", {"decision": "allow_once"})
    assert status == 404 and "no pending request" in body["error"]
    status, body, _ = api.post("/api/plugins/pending/p-nothere", {"decision": "maybe"})
    assert status == 400 and "allow_once" in body["error"]


def test_the_event_stream_sends_the_pending_set(api: Api, plugin: str) -> None:
    status, raw, ctype = api.get("/api/plugins/events", once="true")
    assert status == 200 and ctype.startswith("text/event-stream")
    text = raw.decode("utf-8")
    assert "event: pending" in text
    data = json.loads(text.split("data: ", 1)[1].split("\n", 1)[0])
    assert data["ok"] is True and "pending" in data


def test_the_event_stream_pushes_a_new_request(api: Api, plugin: str) -> None:
    c = http.client.HTTPConnection(LOCALHOST, api.port, timeout=20)
    c.request("GET", "/api/plugins/events")
    r = c.getresponse()
    try:
        def next_event() -> dict:
            while True:
                line = r.readline().decode("utf-8")
                assert line, "the stream ended"
                if line.startswith("data: "):
                    return json.loads(line[len("data: "):])

        assert next_event()["count"] == 0
        result: list = []
        t = _waiting_check("task.write", None, result)
        pushed = next_event()
        assert pushed["count"] == 1 and pushed["pending"][0]["perm"] == "task.write"
        api.post(f"/api/plugins/pending/{pushed['pending'][0]['id']}", {"decision": "block_once"})
        t.join(10)
        assert result == ["block"]
    finally:
        c.close()


# ------------------------------------------------------------------ managing
def test_decide_and_revoke_from_the_page(api: Api, plugin: str) -> None:
    status, body, _ = api.post("/api/plugin-permission",
                               {"id": plugin, "permission": "task.write", "state": "allow_always"})
    assert status == 200 and body["state"] == "allow_always"
    assert {p["permission"]: p["state"] for p in body["permissions"]}["task.write"] == "allow_always"
    status, body, _ = api.post("/api/plugin-revoke", {"id": plugin, "permission": "task.write"})
    assert status == 200 and body["revoked"] == ["task.write"]
    status, body, _ = api.post("/api/plugin-revoke", {"id": plugin})
    assert status == 200 and set(body["revoked"]) >= {"net:api.example.com"}
    assert all(p["state"] == "undecided" for p in body["permissions"])


def test_bad_permission_writes_are_refused(api: Api, plugin: str) -> None:
    assert api.post("/api/plugin-permission",
                    {"id": plugin, "permission": "task.write", "state": "maybe"})[0] == 400
    assert api.post("/api/plugin-permission",
                    {"id": plugin, "permission": "rm:-rf", "state": "allow_always"})[0] == 400
    assert api.post("/api/plugin-permission",
                    {"id": "ghost", "permission": "task.write", "state": "allow_always"})[0] == 404
    assert api.post("/api/plugin-revoke", {})[0] == 400


def test_disable_enable_and_a_tampered_plugin(api: Api, plugin: str, module_brain_home: Path):
    status, body, _ = api.post("/api/plugin-enable", {"id": plugin, "enabled": False})
    assert status == 200 and body["status"] == "disabled"
    status, body, _ = api.post("/api/plugin-enable", {"id": plugin, "enabled": True})
    assert status == 200 and body["status"] == "enabled"
    main = module_brain_home / "plugins" / plugin / "main.py"
    original = main.read_text(encoding="utf-8")
    main.write_text(original + "\n# changed\n", encoding="utf-8")
    try:
        status, body, _ = api.post("/api/plugin-enable", {"id": plugin, "enabled": True})
        assert status == 400 and "changed since approval" in body["error"]
    finally:
        main.write_text(original, encoding="utf-8")


def test_remove_keeps_a_backup(api: Api, plugin: str, module_brain_home: Path) -> None:
    status, body, _ = api.post("/api/plugin-remove", {"id": plugin})
    assert status == 200 and body["ok"] and body["backup"]
    assert Path(body["backup"]).is_dir()
    assert not (module_brain_home / "plugins" / plugin).exists()
    assert api.get("/api/plugins")[1]["plugins"] == []
    assert api.post("/api/plugin-remove", {"id": plugin})[0] == 404


# ------------------------------------------------------------------ --no-write
def test_read_only_reads_but_refuses_every_write(readonly: Api) -> None:
    assert readonly.get("/api/plugins")[0] == 200
    assert readonly.get("/api/plugins/pending")[0] == 200
    for path, body in [("/api/plugins/pending/p-x", {"decision": "allow_once"}),
                       ("/api/plugin-permission", {"id": "a"}), ("/api/plugin-revoke", {"id": "a"}),
                       ("/api/plugin-enable", {"id": "a"}), ("/api/plugin-remove", {"id": "a"})]:
        status, res, _ = readonly.post(path, body)
        assert status == 403 and "--no-write" in res["error"], path


# ------------------------------------------------------------------ install intake
def _upload(api: Api, data: bytes):
    c = http.client.HTTPConnection(LOCALHOST, api.port, timeout=60)
    try:
        c.request("POST", "/api/plugin-upload", body=data,
                  headers={"Content-Type": "application/zip"})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def test_upload_lists_several_plugins_and_installs_only_the_picked(api: Api, tmp_path):
    from _plugins_helpers import make_plugin, zip_dir
    root = tmp_path / "mono"
    make_plugin(root / "plugins", "intake-a")
    make_plugin(root / "plugins", "intake-b")
    z = zip_dir(root, tmp_path / "m.zip").read_bytes()
    status, res = _upload(api, z)
    assert status == 200 and res["ok"], res
    assert {c["id"] for c in res["candidates"]} == {"intake-a", "intake-b"}
    sha = next(c for c in res["candidates"] if c["id"] == "intake-b")["report"]["sha256"]
    st, out, _ = api.post("/api/plugin-install", {"session": res["session"],
                                                  "plugins": [{"id": "intake-b", "sha256": sha}]})
    assert st == 200 and out["ok"] and out["all_installed"], out
    assert out["results"][0]["status"] == "disabled"
    assert api.get("/api/plugin", id="intake-b")[0] == 200
    assert api.get("/api/plugin", id="intake-a")[0] == 404
    bad, out, _ = api.post("/api/plugin-install", {"session": res["session"],
                                                   "plugins": [{"id": "intake-a", "sha256": "0" * 64}]})
    assert bad == 200 and not out["all_installed"] and "reviewed" in out["results"][0]["error"]
    assert api.post("/api/plugin-install-cancel", {"session": res["session"]})[0] == 200
    assert api.post("/api/plugin-install-cancel", {"session": res["session"]})[0] == 400


def test_evaluate_refuses_a_server_path_and_a_bad_upload(api: Api, tmp_path):
    st, out, _ = api.post("/api/plugin-evaluate", {"source": str(tmp_path)})
    assert st == 400 and "paths on the server" in out["error"]
    assert _upload(api, b"not a zip")[0] == 400
    assert _upload(api, b"")[0] == 400


def test_install_routes_need_a_writable_server(readonly: Api):
    assert readonly.post("/api/plugin-evaluate", {"source": "https://x/y.git"})[0] == 403
    assert _upload(readonly, b"x")[0] == 403
