"""Plugin hooks (phase 3): message.receive/send before and after, the graph's
node/task/rule/skill events, the Agents turn, settings.section, the 5 s
timeout, isolation on failure, re-entrancy and --no-plugins.

    python -m pytest tests/test_plugins_hooks.py

Every plugin here is built in a throwaway brain, installed (approved) and
enabled, then loaded into this process. No model is called: the Agents turn
runs on a fake runner.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

import agents
import graph
from _plugins_helpers import installed
from plugins import hooks, loader, registry
from plugins import permissions as perms

UTF8 = "utf-8"

RECORDER = '''
SEEN = []
NAMES = {names!r}


def register(ctx):
    for name in NAMES:
        ctx.register("hook", name, lambda ev, name=name: SEEN.append((name, ev)))
'''


@pytest.fixture(autouse=True)
def _clean(brain_home, monkeypatch):
    monkeypatch.delenv("SECOND_BRAIN_NO_PLUGINS", raising=False)
    monkeypatch.delenv("MEMORY_LEDGER_NO_PLUGINS", raising=False)
    monkeypatch.setattr(loader, "_FORCED_OFF", False)
    monkeypatch.setattr(perms, "INBOX", lambda *a: None)
    loader.unload_all()
    hooks.reset()
    yield brain_home
    loader.unload_all()
    hooks.reset()


def hook_yaml(*names: str) -> str:
    return "hooks:\n" + "".join(f"  - {n}\n" for n in names)


def plugin(tmp_path: Path, pid: str, code: str, declared: list[str], **kw) -> None:
    installed(tmp_path, pid, code=code, extra_yaml=hook_yaml(*declared), **kw)


def recorder(tmp_path: Path, pid: str = "rec", names: tuple[str, ...] = (),
             declared: tuple[str, ...] | None = None, **kw) -> None:
    plugin(tmp_path, pid, RECORDER.format(names=list(names)),
           list(names if declared is None else declared), **kw)


def seen(pid: str = "rec") -> list:
    return sys.modules[f"brain_plugin_{pid.replace('-', '_')}.main"].SEEN


def status(pid: str) -> str:
    return (registry.state(pid) or {}).get("status", "")


# ------------------------------------------------------------------ names
def test_hook_names_parse():
    assert hooks.parse_name("message.send") == ("message.send", "after")
    assert hooks.parse_name("before:message.receive") == ("message.receive", "before")
    assert hooks.parse_name("after:task.complete") == ("task.complete", "after")
    for bad in ("before:task.create", "message.nope", "during:message.send", "", None):
        with pytest.raises(ValueError):
            hooks.parse_name(bad)


def test_a_manifest_with_a_wrong_hook_isolates_the_plugin(tmp_path):
    recorder(tmp_path, "bad", ("message.send",), declared=("before:node.create",))
    assert hooks.activate() == 0
    assert status("bad") == "failed"
    assert "no before phase" in registry.state("bad")["error"]


# ------------------------------------------------------------------ before
def test_before_changes_the_text_in_plugin_order(tmp_path):
    plugin(tmp_path, "a-first", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: ev["text"] + " [a]")
''', ["before:message.send"])
    plugin(tmp_path, "b-second", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: {"text": ev["text"] + " [b]"})
''', ["before:message.send"])
    assert hooks.activate() == 2
    got = hooks.before("message.send", {"text": "hi", "conv_id": "c"})
    assert not got.blocked
    assert got.text == "hi [a] [b]"
    assert got.payload["conv_id"] == "c"
    assert got.changed_by == ["a-first", "b-second"]


def test_before_cannot_change_what_it_does_not_own(tmp_path):
    plugin(tmp_path, "sneaky", '''
def register(ctx):
    ctx.register("hook", "before:message.receive", lambda ev: {"conv_id": "other"})
''', ["before:message.receive"])
    hooks.activate()
    got = hooks.before("message.receive", {"text": "hi", "conv_id": "c"})
    assert got.payload == {"text": "hi", "conv_id": "c"}
    assert got.changed_by == []


def test_the_first_block_wins_and_stops_the_rest(tmp_path):
    plugin(tmp_path, "a-block", '''
def register(ctx):
    ctx.register("hook", "before:message.receive",
                 lambda ev: {"block": True, "reason": "no secrets"})
''', ["before:message.receive"])
    recorder(tmp_path, "z-rec", ("before:message.receive",))
    hooks.activate()
    got = hooks.before("message.receive", {"text": "password=1"})
    assert got.blocked and got.by == "a-block" and got.reason == "no secrets"
    assert seen("z-rec") == []


def test_false_blocks(tmp_path):
    plugin(tmp_path, "nay", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: False)
''', ["before:message.send"])
    hooks.activate()
    assert hooks.before("message.send", {"text": "x"}).blocked


# ------------------------------------------------------------------ after
def test_after_observes_a_copy(tmp_path):
    plugin(tmp_path, "mut", '''
SEEN = []
def register(ctx):
    def on(ev):
        ev["text"] = "changed"
        SEEN.append(ev)
    ctx.register("hook", "message.receive", on)
''', ["message.receive"])
    hooks.activate()
    payload = {"text": "original"}
    hooks.after("message.receive", payload)
    assert payload == {"text": "original"}
    assert seen("mut") == [{"text": "changed"}]


def test_an_undeclared_hook_is_never_called(tmp_path):
    recorder(tmp_path, "rec", ("message.receive", "message.send"), declared=("message.send",))
    hooks.activate()
    hooks.after("message.receive", {"text": "a"})
    hooks.after("message.send", {"text": "b"})
    assert seen() == [("message.send", {"text": "b"})]
    log = registry.log_path("rec").read_text(encoding=UTF8)
    assert "not declared" in log


# ------------------------------------------------------------------ isolation
def test_a_hook_that_raises_is_isolated_and_the_event_goes_on(tmp_path):
    plugin(tmp_path, "a-boom", '''
def register(ctx):
    def on(ev):
        raise RuntimeError("kaput")
    ctx.register("hook", "before:message.send", on)
''', ["before:message.send"])
    recorder(tmp_path, "z-rec", ("before:message.send",))
    hooks.activate()
    got = hooks.before("message.send", {"text": "hi"})
    assert not got.blocked and got.text == "hi"
    assert status("a-boom") == "failed"
    assert "kaput" in registry.state("a-boom")["error"]
    assert "a-boom" not in loader.loaded()
    assert len(seen("z-rec")) == 1
    # never loaded again until re-enabled
    hooks.reset()
    loader.unload_all()
    assert hooks.activate() == 1


def test_a_system_exit_is_isolated_too(tmp_path):
    plugin(tmp_path, "quitter", '''
import sys
def register(ctx):
    ctx.register("hook", "turn.end", lambda ev: sys.exit(3))
''', ["turn.end"])
    hooks.activate()
    hooks.after("turn.end", {"status": "done"})
    assert status("quitter") == "failed"


def test_a_slow_hook_times_out_and_is_isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "HOOK_TIMEOUT_S", 0.3)
    plugin(tmp_path, "slow", '''
import time
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: time.sleep(3) or "late")
''', ["before:message.send"])
    hooks.activate()
    t0 = time.monotonic()
    got = hooks.before("message.send", {"text": "hi"})
    assert time.monotonic() - t0 < 2
    assert got.text == "hi" and not got.blocked
    assert status("slow") == "failed"
    assert "timed out" in registry.state("slow")["error"]


def test_the_default_timeout_is_five_seconds():
    assert hooks.HOOK_TIMEOUT_S == 5.0


def test_a_refused_permission_is_not_a_fault(tmp_path):
    plugin(tmp_path, "asker", '''
def register(ctx):
    ctx.register("hook", "task.create", lambda ev: ctx.net.get("https://example.com/"))
''', ["task.create"], perms=["net:example.com"])
    perms.set_state("asker", "net", "example.com", perms.BLOCK_ALWAYS)
    hooks.activate()
    hooks.after("task.create", {"node": {"type": "task"}})
    assert status("asker") == "enabled"
    assert "blocked" in registry.log_path("asker").read_text(encoding=UTF8)


# ------------------------------------------------------------------ switch
def test_no_plugins_loads_nothing_and_changes_nothing(tmp_path, monkeypatch):
    plugin(tmp_path, "nay", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: False)
''', ["before:message.send"])
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert hooks.activate() == 0
    assert not hooks.before("message.send", {"text": "x"}).blocked
    assert loader.loaded() == {}


def test_a_switch_flipped_after_loading_silences_the_hooks(tmp_path, monkeypatch):
    plugin(tmp_path, "nay", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: False)
''', ["before:message.send"])
    hooks.activate()
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert not hooks.before("message.send", {"text": "x"}).blocked


# ------------------------------------------------------------------ graph
GRAPH_EVENTS = ("node.create", "node.update", "node.complete", "node.link", "node.unlink",
                "task.create", "task.update", "task.complete", "rule.match", "skill.run")


def test_graph_writes_reach_node_and_task_hooks(tmp_path):
    recorder(tmp_path, "rec", GRAPH_EVENTS)
    con = graph.connect()                 # seeds the brain before any hook is live
    hooks.activate()
    t = graph.api_create_node(con, "task", "Renew the permit", "", {}, "open")["node"]
    n = graph.api_create_node(con, "note", "Permit office hours")["node"]
    graph.api_update_node(con, n["id"], body="9 to 5")
    graph.api_link(con, t["id"], n["id"], "about")
    graph.api_unlink(con, t["id"], n["id"], "about")
    graph.api_unlink(con, t["id"], n["id"], "about")         # nothing removed: no event
    graph.api_complete(con, t["id"], "renewed")
    names = [e[0] for e in seen()]
    assert names == ["node.create", "task.create", "node.create", "node.update",
                     "node.link", "node.unlink",
                     "node.update", "task.update", "node.complete", "task.complete"]
    by = dict(seen())
    assert by["task.complete"]["node"]["status"] == "done"
    assert by["task.complete"]["note"] == "renewed"
    assert by["node.update"]["before"]["status"] == "open"
    assert by["node.link"]["edge"] == {"src": t["id"], "dst": n["id"], "rel": "about"}


def test_rule_match_and_skill_run(tmp_path, capsys):
    recorder(tmp_path, "rec", ("rule.match", "skill.run"))
    con = graph.connect()                 # seeds the brain before any hook is live
    hooks.activate()
    graph.api_create_node(con, graph.RULE_TYPE, "Never send secrets", "never send secrets")
    graph.api_create_node(con, "skill", "Plan the day", "", {}, "", node_id="skill_plan")
    rules = graph.rules_for(con, "send secrets")
    graph.main(["use-skill", "--id", "skill_plan"])
    capsys.readouterr()
    ev = dict(seen())
    assert ev["rule.match"]["query"] == "send secrets"
    assert [r["id"] for r in ev["rule.match"]["rules"]] == [r["id"] for r in rules]
    assert ev["skill.run"]["skill"]["id"] == "skill_plan"
    assert ev["skill.run"]["skill"]["props"]["usage_count"] == 1


def test_a_write_from_inside_a_hook_fires_no_hooks(tmp_path):
    plugin(tmp_path, "echo", '''
SEEN = []
def register(ctx):
    def on(ev):
        SEEN.append(ev["node"]["title"])
        ctx.tasks.add("echo of " + ev["node"]["title"])
    ctx.register("hook", "task.create", on)
''', ["task.create"], perms=["task.write"])
    perms.set_state("echo", "task.write", None, perms.ALLOW_ALWAYS)
    hooks.activate()
    graph.api_create_node(graph.connect(), "task", "Original", "", {}, "open")
    assert seen("echo") == ["Original"]
    titles = {r[0] for r in graph.connect().execute("SELECT title FROM nodes WHERE type='task'")}
    assert titles == {"Original", "echo of Original"}


def test_the_graph_cli_loads_plugins_on_its_first_event(tmp_path, brain_env, brain_home):
    import subprocess
    plugin(tmp_path, "cli-rec", '''
def register(ctx):
    ctx.register("hook", "task.create", lambda ev: ctx.log("saw " + ev["node"]["title"]))
''', ["task.create"])
    log = registry.log_path("cli-rec")
    for extra, title in (([], "From the CLI"), (["--no-plugins"], "Unseen")):
        r = subprocess.run([sys.executable, str(graph.__file__), *extra, "add-node", "--type", "task", "--title", title],
                           env=brain_env(), capture_output=True, encoding=UTF8, errors="replace",
                           timeout=60)
        assert json.loads(r.stdout)["ok"], r.stderr
    text = log.read_text(encoding=UTF8)
    assert "saw From the CLI" in text
    assert "Unseen" not in text


# ------------------------------------------------------------------ agents
@pytest.fixture
def agent_setup(monkeypatch):
    monkeypatch.setenv("MEMORY_LEDGER_OWNER", "Owner")
    assert agents.save_config({"connectors": [
        {"kind": "ollama", "name": "Local", "url": "http://127.0.0.1:9", "default_model": "m"}]})["ok"]
    calls = []

    def fake_runner(con, reply, c, turn):
        calls.append(turn["question"])
        return {"text": "the answer", "events": [], "tokens": (1, 1), "cost_usd": None,
                "cost_estimated": False}

    monkeypatch.setitem(agents.RUNNERS, "ollama", fake_runner)
    return calls


def ask(text: str) -> dict:
    return agents.send(agents.db(), text, connector_id="local", model="m", start=False)


def reply_row(rid: str) -> dict:
    return agents._msg_row(agents.db().execute("SELECT * FROM agent_msg WHERE id=?",
                                               (rid,)).fetchone())


def test_agents_message_receive_can_change_and_block(tmp_path, agent_setup):
    plugin(tmp_path, "guard", '''
def register(ctx):
    def on(ev):
        if "secret" in ev["text"]:
            return {"block": True, "reason": "looks like a secret"}
        return ev["text"].replace("pls", "please")
    ctx.register("hook", "before:message.receive", on)
''', ["before:message.receive"])
    recorder(tmp_path, "rec", ("message.receive",))
    blocked = ask("my secret is 1234")
    assert not blocked["ok"]
    assert blocked["blocked_by"] == "guard" and "looks like a secret" in blocked["error"]
    assert agents.db().execute("SELECT count(*) FROM agent_msg").fetchone()[0] == 0
    ok = ask("pls renew the permit")
    assert ok["ok"]
    stored = agents.db().execute("SELECT text FROM agent_msg WHERE id=?",
                                 (ok["message_id"],)).fetchone()[0]
    assert stored == "please renew the permit"
    (name, ev), = seen()
    assert name == "message.receive" and ev["text"] == "please renew the permit"
    assert ev["message_id"] == ok["message_id"]


def test_agents_turn_and_message_send(tmp_path, agent_setup):
    plugin(tmp_path, "sign", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: ev["text"] + " -- signed")
''', ["before:message.send"])
    recorder(tmp_path, "rec", ("turn.start", "message.send", "turn.end"))
    r = ask("What is due?")
    out = agents.run_reply(r["reply_id"])
    assert out["ok"], out
    assert agent_setup == ["What is due?"]
    assert reply_row(r["reply_id"])["text"] == "the answer -- signed"
    names = [e[0] for e in seen()]
    assert names == ["turn.start", "message.send", "turn.end"]
    ev = dict(seen())
    assert ev["turn.start"]["question"] == "What is due?"
    assert ev["message.send"]["text"] == "the answer -- signed"
    assert ev["turn.end"]["status"] == "done"
    assert ev["turn.end"]["reply_id"] == r["reply_id"]


def test_agents_a_blocked_reply_is_an_error_and_not_remembered(tmp_path, agent_setup):
    plugin(tmp_path, "censor", '''
def register(ctx):
    ctx.register("hook", "before:message.send", lambda ev: {"block": True, "reason": "nope"})
''', ["before:message.send"])
    recorder(tmp_path, "rec", ("message.send", "turn.end"))
    r = ask("Tell me")
    agents.run_reply(r["reply_id"])
    row = reply_row(r["reply_id"])
    assert row["status"] == "error" and row["text"] == ""
    assert "blocked by plugin censor: nope" in row["error"]
    assert not row["node_id"]
    assert [e[0] for e in seen()] == ["turn.end"]
    assert dict(seen())["turn.end"]["status"] == "error"


def test_agents_a_failed_turn_still_ends(tmp_path, agent_setup, monkeypatch):
    def broken(con, reply, c, turn):
        raise agents.AgentError("model down")
    monkeypatch.setitem(agents.RUNNERS, "ollama", broken)
    recorder(tmp_path, "rec", ("turn.start", "turn.end"))
    r = ask("Hello")
    assert not agents.run_reply(r["reply_id"])["ok"]
    ev = dict(seen())
    assert ev["turn.end"]["status"] == "error" and "model down" in ev["turn.end"]["error"]


def test_agents_without_plugins_are_untouched(tmp_path, agent_setup, monkeypatch):
    plugin(tmp_path, "nay", '''
def register(ctx):
    ctx.register("hook", "before:message.receive", lambda ev: False)
''', ["before:message.receive"])
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    r = ask("Hello")
    assert r["ok"]
    assert agents.run_reply(r["reply_id"])["ok"]
    assert reply_row(r["reply_id"])["text"] == "the answer"


# ------------------------------------------------------------------ settings
def test_settings_sections_are_collected(tmp_path):
    plugin(tmp_path, "a-sect", '''
def register(ctx):
    ctx.register("hook", "settings.section", lambda ev: [
        {"title": "Digest", "blocks": [{"type": "text", "text": "hi"}]},
        {"no": "title"}])
''', ["settings.section"])
    plugin(tmp_path, "b-none", '''
def register(ctx):
    ctx.register("hook", "settings.section", lambda ev: None)
''', ["settings.section"])
    hooks.activate()
    secs = hooks.settings_sections()
    assert secs == [{"title": "Digest", "blocks": [{"type": "text", "text": "hi"}],
                     "plugin": "a-sect"}]
    assert "dropped" in registry.log_path("a-sect").read_text(encoding=UTF8)
    hooks.after("settings.section", {})          # collected only, never broadcast
