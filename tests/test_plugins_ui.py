"""Declarative plugin UI (phase 4): the block schema, form values, action
results, and running a block's action through a loaded plugin.

    python -m pytest tests/test_plugins_ui.py
"""

from __future__ import annotations

import json

import pytest

from _plugins_helpers import installed
from plugins import loader, registry
from plugins import permissions as perms
from plugins import ui

UI_JSON = {
    "id": "demo", "name": "Demo", "version": "0.1.0", "api": 1, "entry": "main.py",
    "permissions": ["task.write"],
    "ui": [{
        "id": "main", "title": "Demo", "description": "A demo page",
        "blocks": [
            {"type": "text", "text": "<script>alert(1)</script>", "variant": "heading"},
            {"type": "text", "id": "status", "source": "status"},
            {"type": "form", "id": "add", "title": "Add",
             "fields": [{"name": "title", "label": "Title", "required": True, "max_length": 50},
                        {"name": "n", "type": "number", "min": 1, "max": 5, "default": 2},
                        {"name": "kind", "type": "select", "options": ["a", "b"]},
                        {"name": "urgent", "type": "checkbox"}],
             "submit": {"label": "Add", "action": "add"}},
            {"type": "table", "id": "rows", "columns": [{"key": "name", "label": "Name"}],
             "source": "rows", "row_action": {"label": "Done", "action": "done"}},
            {"type": "list", "id": "items", "items": ["one", {"text": "two", "secondary": "2"}]},
            {"type": "button", "id": "go", "label": "Go", "action": "go",
             "payload": {"x": 1}, "confirm": "Sure?"},
            {"type": "button", "id": "task", "label": "Make a task", "action": "task"},
            {"type": "button", "id": "boom", "label": "Boom", "action": "boom"},
            {"type": "button", "id": "bad", "label": "Bad", "action": "bad"},
            {"type": "button", "id": "ghost", "label": "Ghost", "action": "ghost"},
        ],
    }],
}

CODE = '''
CALLS = []

def register(ctx):
    for name, fn in {"status": status, "add": add, "rows": rows, "done": done,
                     "go": go, "task": task, "boom": boom, "bad": bad}.items():
        ctx.register("action", name, fn)

def status(ctx, payload):
    return "all good"

def add(ctx, payload):
    CALLS.append(("add", payload))
    return {"message": "added " + payload["values"]["title"], "refresh": True}

def rows(ctx, payload):
    return [{"name": "<img src=x onerror=alert(1)>"}, {"name": "b"}]

def done(ctx, payload):
    CALLS.append(("done", payload))
    return {"message": "done"}

def go(ctx, payload):
    CALLS.append(("go", payload, ctx.interactive))
    return None

def task(ctx, payload):
    ctx.tasks.add("from the ui")
    return "ok"

def boom(ctx, payload):
    raise ValueError("kaboom")

def bad(ctx, payload):
    return {"rows": [{"x": object()}]}
'''


@pytest.fixture(autouse=True)
def _home(brain_home):
    yield brain_home
    loader.unload_all()


@pytest.fixture
def inbox(monkeypatch):
    calls = []
    monkeypatch.setattr(perms, "INBOX", lambda *a: calls.append(a))
    return calls


@pytest.fixture
def demo(tmp_path):
    src = tmp_path / "src" / "demo"
    src.mkdir(parents=True)
    (src / "plugin.json").write_text(json.dumps(UI_JSON), encoding="utf-8")
    (src / "main.py").write_text(CODE, encoding="utf-8")
    from plugins import install
    assert install.install(src, yes=True)["ok"]
    registry.enable("demo")
    return "demo"


# ------------------------------------------------------------------ schema
def test_valid_schema_normalizes():
    pages, errors = ui.validate(UI_JSON["ui"])
    assert errors == []
    blocks = pages[0]["blocks"]
    assert [b["type"] for b in blocks][:5] == ["text", "text", "form", "table", "list"]
    # text is kept as text: escaping is the renderer's job, and it never renders markup
    assert blocks[0]["text"] == "<script>alert(1)</script>"
    form = blocks[2]
    assert form["fields"][1]["default"] == 2
    assert form["fields"][2]["options"] == [{"value": "a", "label": "a"}, {"value": "b", "label": "b"}]
    assert form["fields"][3]["default"] is False
    assert blocks[4]["items"] == [{"text": "one", "secondary": ""}, {"text": "two", "secondary": "2"}]
    assert ui.block_actions(blocks[3]) == {"source": "rows", "row": "done"}


@pytest.mark.parametrize("block, needle", [
    ({"type": "html", "html": "<b>x</b>"}, ".type: one of"),
    ({"type": "text", "text": "x", "html": "<b>"}, "unknown key(s) html"),
    ({"type": "text", "text": "x", "onclick": "alert(1)"}, "unknown key(s) onclick"),
    ({"type": "text", "text": {"__html": "<b>"}}, ".text: a text"),
    ({"type": "button", "id": "b", "label": "x", "action": "javascript:alert(1)"}, ".action:"),
    ({"type": "button", "label": "x", "action": "go"}, ".id: required"),
    ({"type": "button", "id": "b", "action": "go"}, ".label: required"),
    ({"type": "form", "id": "f", "fields": [], "submit": "s"}, "at least one field"),
    ({"type": "form", "id": "f", "fields": [{"name": "a"}]}, ".submit: required"),
    ({"type": "form", "id": "f", "fields": [{"name": "a", "type": "file"}], "submit": "s"}, ".type: one of"),
    ({"type": "form", "id": "f", "fields": [{"name": "a", "type": "select"}], "submit": "s"}, "needs options"),
    ({"type": "form", "id": "f", "fields": [{"name": "a"}, {"name": "a"}], "submit": "s"}, "duplicate"),
    ({"type": "form", "id": "f", "fields": [{"name": "1a"}], "submit": "s"}, ".name:"),
    ({"type": "table", "columns": []}, "at least one column"),
    ({"type": "table", "columns": ["a"], "rows": [{"a": {"nested": 1}}]}, "is not a text"),
    ({"type": "table", "columns": ["a"], "rows": [{"a": float("nan")}]}, "finite"),
    ({"type": "list", "items": [["nested"]]}, "is not a text"),
    ({"type": "text", "text": "x", "tone": "pink"}, ".tone: one of"),
])
def test_invalid_blocks_are_refused(block, needle):
    pages, errors = ui.validate([{"id": "p", "blocks": [block]}])
    assert pages == []
    assert len(errors) == 1 and needle in errors[0], errors


def test_bad_page_is_left_out_whole_and_others_render():
    pages, errors = ui.validate([
        {"id": "good", "blocks": [{"type": "text", "text": "ok"}]},
        {"id": "bad", "blocks": [{"type": "text", "text": "ok"}, {"type": "nope"}]},
        {"id": "good", "blocks": []},
    ])
    assert [p["id"] for p in pages] == ["good"]
    assert len(errors) == 2 and "duplicate page id" in errors[1]


def test_limits_and_shape():
    assert ui.validate("nope")[1] == ["ui: a list of pages"]
    assert "at most" in ui.validate([{"id": f"p{i}"} for i in range(ui.MAX_PAGES + 1)])[1][0]
    pages, _ = ui.validate([{"id": "p", "blocks": [{"type": "text", "text": "a\x00b\x1bc" + "x" * 9000}]}])
    assert pages[0]["blocks"][0]["text"].startswith("abc") and len(pages[0]["blocks"][0]["text"]) == ui.MAX_TEXT
    assert ui.validate([{"id": "p", "blocks": [{"type": "text", "id": "a"}, {"type": "text", "id": "a"}]}])[0] == []


def test_yaml_manifest_ui_parses(tmp_path):
    from plugins.manifest import load
    d = tmp_path / "y"
    d.mkdir()
    (d / "plugin.yaml").write_text(
        "id: y\nname: Y\nversion: 0.1.0\napi: 1\nui:\n"
        "  - id: main\n    title: Main\n    blocks:\n"
        "      - type: text\n        text: Hello\n"
        "      - type: button\n        id: run\n        label: Run\n        action: run_now\n"
        "      - type: form\n        id: f\n        fields:\n"
        "          - {name: channel, label: Channel, required: true}\n"
        "        submit: {label: Save, action: save}\n", encoding="utf-8")
    pages, errors = ui.validate(load(d)["ui"])
    assert errors == [] and [b["type"] for b in pages[0]["blocks"]] == ["text", "button", "form"]


# ------------------------------------------------------------------ form values
def test_form_values_typed_and_checked():
    form = ui.validate(UI_JSON["ui"])[0][0]["blocks"][2]
    got = ui.form_values(form, {"title": "hi\nthere", "n": "3", "kind": "b", "urgent": True,
                                "extra": "dropped"})
    assert got == {"title": "hi there", "n": 3, "kind": "b", "urgent": True}
    with pytest.raises(ui.UIError) as e:
        ui.form_values(form, {"title": "", "n": 9, "kind": "z", "urgent": "yes"})
    msg = str(e.value)
    for part in ("Title: required", "at most 5", "not one of the options", "true or false"):
        assert part in msg
    with pytest.raises(ui.UIError):
        ui.form_values(form, {"title": "x" * 51})


# ------------------------------------------------------------------ results
def test_normalize_result():
    assert ui.normalize_result(None) == {"ok": True}
    assert ui.normalize_result("hi") == {"ok": True, "message": "hi"}
    assert ui.normalize_result("hi", "text") == {"ok": True, "text": "hi"}
    assert ui.normalize_result([{"a": 1}], "table") == {"ok": True, "rows": [{"a": 1}]}
    assert ui.normalize_result(["a"], "list")["items"] == [{"text": "a", "secondary": ""}]
    assert ui.normalize_result({"error": "no"}) == {"ok": False, "error": "no"}
    with pytest.raises(ui.UIError):
        ui.normalize_result({"html": "<b>"})
    with pytest.raises(ui.UIError):
        ui.normalize_result(42)


# ------------------------------------------------------------------ running
def test_pages_mark_unregistered_actions(demo):
    res = ui.plugin_pages(demo)
    assert res["ok"] and res["plugin"]["loaded"] and res["errors"] == []
    by_id = {b["id"]: b for b in res["pages"][0]["blocks"] if b["id"]}
    assert by_id["go"]["available"] is True
    assert by_id["ghost"]["available"] is False and "ghost" in by_id["ghost"]["unavailable"]
    assert [p["id"] for p in ui.list_ui()[0]["pages"]] == ["main"]


def test_actions_run_through_the_block(demo):
    assert ui.run(demo, "main", "status", "source") == {"ok": True, "text": "all good"}
    mod = loader.loaded()[demo].module                       # loaded on first use
    rows = ui.run(demo, "main", "rows", "source")
    assert rows["rows"][0]["name"] == "<img src=x onerror=alert(1)>"
    out = ui.run(demo, "main", "add", "submit", values={"title": "t", "n": 1, "kind": "a"})
    assert out == {"ok": True, "message": "added t", "refresh": True}
    assert mod.CALLS[-1] == ("add", {"values": {"title": "t", "n": 1, "kind": "a", "urgent": False}})
    assert ui.run(demo, "main", "rows", "row", row={"name": "b"})["ok"]
    assert mod.CALLS[-1] == ("done", {"row": {"name": "b"}})
    assert ui.run(demo, "main", "go", "click") == {"ok": True}
    assert mod.CALLS[-1] == ("go", {"x": 1}, True)          # static payload, interactive ctx
    assert loader.loaded()[demo].ctx.interactive is False    # the shared ctx is untouched
    log = perms.audit_log(demo)
    assert log[0]["event"] == "ui.action" and log[0]["scope"] == "go"


def test_browser_cannot_pick_an_action(demo):
    assert "no submit action" in ui.run(demo, "main", "go", "submit")["error"]
    assert "no block" in ui.run(demo, "main", "nope", "click")["error"]
    assert "no page" in ui.run(demo, "other", "go", "click")["error"]
    assert "registers no action" in ui.run(demo, "main", "ghost", "click")["error"]
    bad = ui.run(demo, "main", "add", "submit", values={"title": ""})
    assert bad["ok"] is False and "required" in bad["error"]
    assert ui.run("../etc", "main", "go", "click")["error"].startswith("no plugin")


def test_failures_stay_in_the_result(demo):
    boom = ui.run(demo, "main", "boom", "click")
    assert boom == {"ok": False, "error": "ValueError: kaboom"}
    assert "outside the schema" in ui.run(demo, "main", "bad", "click")["error"]
    assert registry.state(demo)["status"] == "enabled"      # an action error does not isolate


def test_permission_gate_applies(demo, inbox):
    perms.set_state(demo, "task.write", None, perms.BLOCK_ALWAYS)
    res = ui.run(demo, "main", "task", "click")
    assert res["ok"] is False and res["blocked"] == {"perm": "task.write", "scope": None}
    # undecided + headless caller: blocked this once and the owner's inbox hears of it
    perms.revoke(demo)
    res = ui.run(demo, "main", "task", "click", interactive=False)
    assert res["blocked"]["perm"] == "task.write" and inbox


def test_disabled_or_off_plugins_do_not_run(demo, monkeypatch):
    registry.disable(demo)
    loader.unload_all()
    assert "not loaded" in ui.run(demo, "main", "go", "click")["error"]
    assert ui.plugin_pages(demo)["plugin"]["loaded"] is False
    registry.enable(demo)
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert "not loaded" in ui.run(demo, "main", "go", "click")["error"]


def test_declarative_only_plugin(tmp_path):
    installed(tmp_path, "static", code=None,
              extra_yaml="ui:\n  - id: main\n    blocks:\n      - type: text\n        text: hi\n")
    res = ui.plugin_pages("static")
    assert res["pages"][0]["blocks"][0] == {"type": "text", "id": None, "title": "", "text": "hi",
                                            "variant": "body", "tone": "default", "source": None,
                                            "available": True}


# ------------------------------------------------------------------ HTTP
@pytest.fixture
def client(demo, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from brain_api import errors, plugin_ui_api, state
    monkeypatch.setattr(state, "WRITABLE", True)
    app = FastAPI()
    errors.install(app)
    app.include_router(plugin_ui_api.router)
    return TestClient(app)


def test_http_pages_and_run(client):
    got = client.get("/api/plugin-ui").json()
    assert got["ok"] and got["plugins"][0]["id"] == "demo"
    pages = client.get("/api/plugin-ui/demo").json()
    assert pages["pages"][0]["id"] == "main"
    assert client.get("/api/plugin-ui/nope").status_code == 404
    r = client.post("/api/plugin-ui/demo/run",
                    json={"page": "main", "block": "add", "role": "submit", "values": {"title": "x"}})
    assert r.status_code == 200 and r.json()["message"] == "added x"
    r = client.post("/api/plugin-ui/demo/run", json={"page": "main", "block": "go", "role": "eval"})
    assert r.status_code == 400 and "role must be" in r.json()["error"]
    r = client.post("/api/plugin-ui/demo/run", json={"page": "main", "block": "boom", "role": "click"})
    assert r.status_code == 400 and r.json()["error"] == "ValueError: kaboom"


def test_http_run_refused_without_write(client, monkeypatch):
    from brain_api import state
    monkeypatch.setattr(state, "WRITABLE", False)
    r = client.post("/api/plugin-ui/demo/run", json={"page": "main", "block": "go", "role": "click"})
    assert r.status_code == 403
    assert client.get("/api/plugin-ui/demo").status_code == 200
