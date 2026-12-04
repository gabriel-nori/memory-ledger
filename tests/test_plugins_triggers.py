"""Trigger types offered by plugins (phase 5): declaration, instances that are
always created switched off, adjustable limits, runs through the custom-trigger
engine, and the headless permission rule.

    python -m pytest tests/test_plugins_triggers.py
"""

from __future__ import annotations

import json
import threading

import pytest

from _plugins_helpers import installed
from plugins import PluginError, loader, permissions, registry
from plugins import triggers as pt

TRIGGERS_YAML = """triggers:
  - name: feed
    description: A feed
    interval: 5m
    do: "Handle {event_title}"
    config: {mode: events, n: 2}
  - other
"""

CODE = """
import threading

GATE = threading.Event()

def register(ctx):
    ctx.register("trigger", "feed", poll)

def poll(ctx, run):
    cfg = run["config"]
    mode = cfg.get("mode", "events")
    if mode == "net":
        ctx.net.get("https://api.x.com/items")
        return []
    if mode == "sleep":
        GATE.wait(10)
        return []
    if mode == "raise":
        raise RuntimeError("boom")
    if mode == "who":
        return [{"id": "who", "title": "interactive=" + str(ctx.interactive)}]
    if mode == "junk":
        return [{"title": "no id"}, "not a mapping", {"id": "ok", "payload": {"a": 1}}]
    start = int(run["checkpoint"] or 0)
    n = cfg.get("n", 2)
    return {"events": [{"id": "e%d" % i, "title": "item %d" % i, "payload": {"i": i}}
                       for i in range(start, start + n)],
            "checkpoint": str(start + n)}
"""


@pytest.fixture(autouse=True)
def _home(brain_home):
    yield brain_home
    loader.unload_all()


@pytest.fixture
def inbox(monkeypatch):
    calls = []
    monkeypatch.setattr(permissions, "INBOX", lambda *a: calls.append(a))
    return calls


@pytest.fixture
def plug(tmp_path):
    installed(tmp_path, "feedy", perms=["net:api.x.com"], code=CODE, extra_yaml=TRIGGERS_YAML)
    return "feedy"


@pytest.fixture
def con():
    import custom_trigger
    c = custom_trigger.db()
    yield c
    c.close()


def make(plug, **kw):
    return pt.create(plug, "feed", **kw)


# ------------------------------------------------------------------ declaration
def test_declared_types_from_the_manifest(plug):
    types, errors = pt.declared_types(registry.manifest_of(plug))
    assert errors == []
    assert types["feed"]["interval"] == 300
    assert types["feed"]["config"] == {"mode": "events", "n": 2}
    assert types["other"]["interval"] == pt.DEFAULT_INTERVAL_S
    listed = {t["name"] for t in pt.list_types(plug) if "name" in t}
    assert listed == {"feed", "other"}


def test_bad_declarations_are_reported():
    _, errors = pt.declared_types({"triggers": [{"name": "Bad Name"}, 3, "ok", "ok",
                                                {"name": "x", "interval": "soon"}]})
    assert len(errors) == 4


def test_undeclared_type_cannot_be_created(plug):
    with pytest.raises(PluginError, match="declares no trigger type"):
        pt.create(plug, "nope")


# ------------------------------------------------------------------ always off
def test_created_switched_off(plug):
    inst = make(plug)
    assert inst["id"] == "feedy.feed"
    assert inst["enabled"] is False
    assert pt.get("feedy.feed")["enabled"] is False
    assert inst["do"] == "Handle {event_title}"
    assert inst["config"] == {"mode": "events", "n": 2}
    with pytest.raises(PluginError, match="exists"):
        make(plug)


def test_create_has_no_way_to_switch_on(plug):
    import inspect
    assert "enabled" not in inspect.signature(pt.create).parameters
    import plugin
    a = plugin.build_parser().parse_args(["trigger", "create", plug, "feed", "--name", "x"])
    res = pt.cli(a)
    assert res["ok"] and res["trigger"]["enabled"] is False


def test_update_never_switches_on(plug):
    make(plug)
    assert pt.update("feedy.feed", interval="10m", config={"n": 3})["enabled"] is False
    assert pt.get("feedy.feed")["config"] == {"mode": "events", "n": 3}


def test_enable_needs_the_plugin_enabled(tmp_path):
    installed(tmp_path, "offp", code=CODE, extra_yaml=TRIGGERS_YAML, enable=False)
    pt.create("offp", "feed")
    with pytest.raises(PluginError, match="enable the plugin first"):
        pt.enable("offp.feed")
    registry.enable("offp")
    got = pt.enable("offp.feed")
    assert got["enabled"] is True
    assert got["enabled_sha256"] == registry.state("offp")["approved_sha256"]


# ------------------------------------------------------------------ limits
def test_interval_below_the_minimum_is_refused(plug):
    with pytest.raises(PluginError, match="at least 300s"):
        make(plug, interval="1m")
    pt.set_default_limits({"min_interval_s": 60})
    assert make(plug, interval="1m")["interval"] == 60


def test_limits_are_bounded(plug):
    with pytest.raises(PluginError, match="min_interval_s"):
        pt.set_default_limits({"min_interval_s": 5})
    with pytest.raises(PluginError, match="not a limit"):
        pt.set_default_limits({"cpu": 1})
    with pytest.raises(PluginError, match="timeout_s"):
        make(plug, limits={"timeout_s": 10_000})


def test_defaults_and_per_trigger_overrides(plug):
    assert pt.default_limits()["max_events_per_run"] == 20
    pt.set_default_limits({"max_events_per_run": 5})
    inst = make(plug, limits={"timeout_s": 2})
    lim = pt.limits_of(inst)
    assert lim["max_events_per_run"] == 5 and lim["timeout_s"] == 2
    pt.set_default_limits({"max_events_per_run": None})
    assert pt.default_limits()["max_events_per_run"] == 20
    pt.update(inst["id"], limits={"timeout_s": None})
    assert pt.limits_of(pt.get(inst["id"]))["timeout_s"] == 60


# ------------------------------------------------------------------ runs
def test_run_creates_requests_through_the_engine_and_dedupes(plug, con):
    import trigger
    make(plug)
    sent = []
    res = pt.execute("feedy.feed", cfg={}, con=con, dispatch=sent.append)
    assert res["status"] == "ok" and len(res["created"]) == 2
    assert sent == res["created"]
    req = trigger.get_request(con, res["created"][0])
    assert req["source"] == "custom:feedy.feed"
    assert req["meta"]["plugin"] == "feedy" and req["meta"]["trigger_type"] == "feed"
    assert req["meta"]["do"] == "Handle {event_title}"
    assert trigger.get_checkpoint(con, "custom:feedy.feed") == "2"
    # the same events again: the (source, event_id) dedupe makes them nothing
    trigger.set_checkpoint(con, "custom:feedy.feed", "0", only_forward=False)
    again = pt.execute("feedy.feed", cfg={}, con=con)
    assert again["created"] == [] and again["seen"] == 2
    import custom_trigger
    assert len(custom_trigger.runs(con, "feedy.feed")) == 2
    assert custom_trigger.get_state(con, "feedy.feed")["last_status"] == "ok"


def test_dry_run_writes_nothing(plug, con):
    import custom_trigger
    import trigger
    make(plug)
    res = pt.execute("feedy.feed", cfg={}, con=con, dry_run=True)
    assert res["dry_run"] and len(res["events"]) == 2
    assert res["checkpoint"] == {"now": "", "would_be": "2"}
    assert custom_trigger.runs(con, "feedy.feed") == []
    assert custom_trigger.get_state(con, "feedy.feed") == {}
    assert trigger.list_requests(con) == []


def test_never_runs_a_disabled_plugins_code(plug, con):
    make(plug)
    registry.disable(plug)
    res = pt.execute("feedy.feed", cfg={}, con=con, dry_run=True)
    assert res["status"] == "plugin_off" and not res["ok"]
    assert loader.loaded() == {}


def test_bad_events_are_dropped_and_logged(plug, con):
    make(plug, config={"mode": "junk"})
    res = pt.execute("feedy.feed", cfg={}, con=con)
    assert res["status"] == "ok" and len(res["created"]) == 1
    assert len(res["log"]) == 2


def test_a_poll_that_raises_is_an_error_not_an_isolation(plug, con):
    make(plug, config={"mode": "raise"})
    res = pt.execute("feedy.feed", cfg={}, con=con)
    assert res["status"] == "error" and "boom" in res["error"]
    assert registry.state(plug)["status"] == "enabled"


def test_missing_registration_is_an_error(tmp_path, con):
    installed(tmp_path, "noreg", extra_yaml=TRIGGERS_YAML)   # register() offers nothing
    pt.create("noreg", "feed")
    res = pt.execute("noreg.feed", cfg={}, con=con)
    assert res["status"] == "error" and "registered no trigger" in res["error"]


# ------------------------------------------------------------------ headless
def test_headless_undecided_permission_blocks_and_files_inbox(plug, con, inbox):
    make(plug, config={"mode": "net"})
    res = pt.execute("feedy.feed", cfg={}, con=con)
    assert res["status"] == "blocked" and not res["ok"]
    assert inbox == [("feedy", "net", "api.x.com", "GET https://api.x.com/items")]
    assert permissions.pending() == []           # never waits for a screen
    assert permissions.audit_log("feedy")[0]["reason"] == "undecided, headless"


def test_the_poll_ctx_is_headless_even_if_loaded_interactive(plug, con):
    loader.load_one(plug, interactive=True)
    make(plug, config={"mode": "who"})
    res = pt.execute("feedy.feed", cfg={}, con=con, dry_run=True)
    assert res["events"][0]["text"] == "interactive=False"


def test_decided_permission_lets_the_poll_through(plug, con, inbox):
    permissions.set_state(plug, "net", "api.x.com", permissions.ALLOW_ALWAYS)
    seen = []

    class S:
        def fetch(self, method, url, **kw):
            from plugins.ctx import Response
            seen.append(url)
            return Response(200, {}, b"[]", url)
    from plugins.ctx import Services
    make(plug, config={"mode": "net"})
    res = pt.execute("feedy.feed", cfg={}, con=con, services=Services(fetch=S().fetch))
    assert res["status"] == "skipped" and seen == ["https://api.x.com/items"]
    assert inbox == []


# ------------------------------------------------------------------ volume / time
def test_per_run_and_per_day_volume(plug, con):
    make(plug, limits={"max_events_per_day": 3})
    r1 = pt.execute("feedy.feed", cfg={}, con=con)
    assert len(r1["created"]) == 2
    r2 = pt.execute("feedy.feed", cfg={}, con=con)       # 1 left today: e2 kept, e3 dropped
    assert len(r2["created"]) == 1 and any("dropped 1" in x for x in r2["log"])
    r3 = pt.execute("feedy.feed", cfg={}, con=con)
    assert r3["status"] == "throttled"


def test_per_run_cap(plug, con):
    make(plug, config={"n": 5}, limits={"max_events_per_run": 3})
    res = pt.execute("feedy.feed", cfg={}, con=con)
    assert len(res["created"]) == 3


def test_timeout_leaves_the_trigger_busy(plug, con):
    make(plug, config={"mode": "sleep"}, limits={"timeout_s": 1})
    res = pt.execute("feedy.feed", cfg={}, con=con)
    assert res["status"] == "error" and "timeout_s" in res["error"]
    assert pt.execute("feedy.feed", cfg={}, con=con)["status"] == "busy"
    lp = loader.loaded()[plug]
    lp.module.GATE.set()
    pt._running["feedy.feed"].join(5)
    assert pt.execute("feedy.feed", cfg={}, con=con)["status"] == "skipped"


# ------------------------------------------------------------------ the scheduler
def test_scheduler_runs_only_enabled_and_due(plug, con):
    import custom_trigger
    make(plug)
    sent = []
    assert custom_trigger.run_due({}, sent.append, con=con) == []      # off
    pt.enable("feedy.feed")
    ran = custom_trigger.run_due({}, sent.append, con=con)
    assert [r["id"] for r in ran] == ["feedy.feed"] and len(sent) == 2
    assert custom_trigger.run_due({}, sent.append, con=con) == []      # not due


def test_scheduler_respects_no_plugins(plug, con, monkeypatch):
    import custom_trigger
    make(plug)
    pt.enable("feedy.feed")
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert custom_trigger.run_due({}, lambda r: None, con=con) == []


def test_plugin_change_switches_triggers_off(plug, con):
    import custom_trigger
    make(plug)
    pt.enable("feedy.feed")
    registry.update_state(plug, approved_sha256="something-else")
    ran = custom_trigger.run_due({}, lambda r: None, con=con)
    assert ran[0]["status"] == "switched_off"
    inst = pt.get("feedy.feed")
    assert inst["enabled"] is False and "changed" in inst["off_reason"]


def test_remove_archives_never_deletes(plug, con):
    make(plug)
    pt.execute("feedy.feed", cfg={}, con=con)
    assert pt.remove("feedy.feed")["archived"]
    assert pt.get("feedy.feed") is None
    data = json.loads(pt.store_path().read_text(encoding="utf-8"))
    assert data["archived"][0]["id"] == "feedy.feed"
    import custom_trigger
    assert len(custom_trigger.runs(con, "feedy.feed")) == 1


def test_cli_show_and_limits(plug, capsys):
    import plugin
    make(plug)
    plugin.main(["trigger", "limits", "timeout_s=30"])
    out = json.loads(capsys.readouterr().out)
    assert out["defaults"]["timeout_s"] == 30
    plugin.main(["trigger", "show", "feedy.feed"])
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["limits"]["timeout_s"] == 30 and out["trigger"]["enabled"] is False


def test_parallel_creates_do_not_lose_each_other(plug):
    errs = []

    def go(i):
        try:
            make(plug, name=f"t{i}")
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errs == [] and len(pt.list_instances(plug)) == 5
