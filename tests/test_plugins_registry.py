"""Registry: paths, state, enable/disable, config and the JSON helpers.

    python -m pytest tests/test_plugins_registry.py
"""

from __future__ import annotations

import json
import threading

import pytest

from _plugins_helpers import UTF8, installed, make_plugin
from plugins import PluginError
from plugins import registry


@pytest.fixture(autouse=True)
def _home(brain_home):
    return brain_home


def test_paths_live_under_the_brain_home(brain_home):
    assert registry.plugins_dir() == brain_home / "plugins"
    assert registry.plugin_dir("hello") == brain_home / "plugins" / "hello"
    assert registry.state_path().name == "_state.json"
    assert registry.store_path("hello").parent.name == "_store"


@pytest.mark.parametrize("bad", ["_state", "Hello", "../x", "a/b", ""])
def test_plugin_dir_refuses_bad_ids(bad):
    with pytest.raises(PluginError):
        registry.plugin_dir(bad)


def test_json_roundtrip_and_defaults(tmp_path):
    p = tmp_path / "x" / "a.json"
    assert registry.read_json(p, {"d": 1}) == {"d": 1}
    registry.write_json(p, {"é": 1})
    assert registry.read_json(p, None) == {"é": 1}
    assert "é" in p.read_text(encoding=UTF8)
    p.write_text("{not json", encoding=UTF8)
    assert registry.read_json(p, []) == []
    assert not list(p.parent.glob(".*.tmp"))


def test_updating_is_atomic_across_threads(tmp_path):
    p = tmp_path / "n.json"

    def bump():
        for _ in range(20):
            with registry.updating(p, {"n": 0}) as d:
                d["n"] += 1

    ts = [threading.Thread(target=bump) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert json.loads(p.read_text(encoding=UTF8))["n"] == 80
    assert not p.with_name("n.json.lock").exists()


def test_stale_lock_is_taken_over(tmp_path, monkeypatch):
    p = tmp_path / "s.json"
    lock = p.with_name("s.json.lock")
    lock.write_text("", encoding=UTF8)
    import os
    old = lock.stat().st_mtime - registry.LOCK_STALE_S - 5
    os.utime(lock, (old, old))
    with registry.updating(p, {}) as d:
        d["ok"] = True
    assert registry.read_json(p, {}) == {"ok": True}


def test_live_lock_times_out(tmp_path):
    p = tmp_path / "l.json"
    p.with_name("l.json.lock").write_text("", encoding=UTF8)
    with pytest.raises(PluginError, match="locked"):
        with registry.locked(p, wait_s=0.1):
            pass


def test_state_update_merge_and_drop():
    assert registry.state("hello") is None
    registry.update_state("hello", status="disabled", version="1")
    registry.update_state("hello", version="2")
    st = registry.state("hello")
    assert st["status"] == "disabled" and st["version"] == "2" and st["updated_at"]
    with pytest.raises(PluginError, match="unknown status"):
        registry.update_state("hello", status="bogus")
    assert registry.drop_state("hello")["version"] == "2"
    assert registry.state("hello") is None


def test_state_returns_a_copy():
    registry.update_state("hello", status="disabled")
    registry.state("hello")["status"] = "enabled"
    assert registry.state("hello")["status"] == "disabled"


def test_set_status_and_mark_failed():
    with pytest.raises(PluginError, match="no plugin"):
        registry.set_status("ghost", "enabled")
    assert registry.mark_failed("ghost", "x") is None
    registry.update_state("hello", status="enabled")
    st = registry.mark_failed("hello", "e" * 5000)
    assert st["status"] == "failed" and len(st["error"]) == 2000 and st["failed_at"]


def test_enable_disable_and_tamper(tmp_path):
    installed(tmp_path, enable=False)
    assert registry.state("hello")["status"] == "disabled"
    assert registry.enable("hello")["status"] == "enabled"
    assert registry.disable("hello")["status"] == "disabled"
    (registry.plugin_dir("hello") / "main.py").write_text("x = 1\n", encoding=UTF8)
    with pytest.raises(PluginError, match="changed since approval"):
        registry.enable("hello")


def test_enable_unknown_plugin():
    with pytest.raises(PluginError, match="no plugin"):
        registry.enable("ghost")


def test_list_plugins_merges_manifest_and_flags_a_broken_one(tmp_path):
    installed(tmp_path, "good", perms=["task.write"])
    installed(tmp_path, "bad")
    (registry.plugin_dir("bad") / "plugin.yaml").write_text("nope: [", encoding=UTF8)
    by_id = {p["id"]: p for p in registry.list_plugins()}
    assert by_id["good"]["name"] == "Good" and by_id["good"]["permissions"] == ["task.write"]
    assert "manifest_error" in by_id["bad"]


def test_config_defaults_overlaid_by_owner_values(tmp_path):
    installed(tmp_path, enable=False, extra_yaml="config:\n  a: 1\n  b: 2\n")
    assert registry.config_of("hello") == {"a": 1, "b": 2}
    assert registry.set_config("hello", {"b": 9, "c": 3}) == {"a": 1, "b": 9, "c": 3}
    with pytest.raises(PluginError):
        registry.set_config("ghost", {})
    assert registry.config_of("ghost") == {}
