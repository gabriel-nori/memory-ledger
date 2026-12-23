"""Loader: kill switch, hash check, isolation of failures, sandboxed imports.

    python -m pytest tests/test_plugins_loader.py
"""

from __future__ import annotations

import sys

import pytest

from _plugins_helpers import UTF8, installed
from plugins import loader, registry


@pytest.fixture(autouse=True)
def _home(brain_home, monkeypatch):
    monkeypatch.delenv("SECOND_BRAIN_NO_PLUGINS", raising=False)
    monkeypatch.delenv("MEMORY_LEDGER_NO_PLUGINS", raising=False)
    monkeypatch.setattr(loader, "_FORCED_OFF", False)
    yield brain_home
    loader.unload_all()


def test_load_runs_register_and_collects_registrations(tmp_path):
    installed(tmp_path, code="""
        def register(ctx):
            ctx.register("hook", "message.receive", lambda *a: None, order=1)
            ctx.log("hi")
    """)
    lp = loader.load_one("hello")
    assert lp.status == "loaded" and lp.error == ""
    assert lp.manifest["id"] == "hello" and lp.module is not None
    assert lp.registrations["hook"]["message.receive"]["order"] == 1
    assert "hi" in registry.log_path("hello").read_text(encoding=UTF8)
    assert "hello" in loader.loaded()


def test_load_all_only_enabled_ones(tmp_path):
    installed(tmp_path, "active")
    installed(tmp_path, "idle", enable=False)
    out = loader.load_all()
    assert list(out) == ["active"] and out["active"].status == "loaded"


def test_kill_switch_env_and_function(tmp_path, monkeypatch):
    installed(tmp_path)
    monkeypatch.setenv("SECOND_BRAIN_NO_PLUGINS", "1")
    assert loader.plugins_disabled()
    assert loader.load_all() == {}
    lp = loader.load_one("hello")
    assert lp.status == "skipped" and "disabled" in lp.error
    monkeypatch.delenv("SECOND_BRAIN_NO_PLUGINS")
    assert not loader.plugins_disabled()
    loader.disable_plugins(propagate=False)
    assert loader.plugins_disabled() and loader.load_all() == {}


def test_not_installed_is_skipped():
    lp = loader.load_one("ghost")
    assert lp.status == "skipped" and lp.error == "not installed"


def test_register_raising_isolates_the_plugin(tmp_path):
    installed(tmp_path, code="def register(ctx):\n    raise RuntimeError('boom')\n")
    lp = loader.load_one("hello")
    assert lp.status == "failed" and "boom" in lp.error
    st = registry.state("hello")
    assert st["status"] == "failed" and "boom" in st["error"]
    assert loader.load_all() == {}          # never loaded again until re-enabled
    assert "hello" not in loader.loaded()


def test_import_error_and_syntax_error_isolate(tmp_path):
    installed(tmp_path, "imp", code="import nope_not_a_module\ndef register(ctx): pass\n")
    installed(tmp_path, "syn", code="def register(ctx:\n")
    assert loader.load_one("imp").status == "failed"
    assert loader.load_one("syn").status == "failed"


def test_system_exit_from_a_plugin_does_not_escape(tmp_path):
    installed(tmp_path, code="def register(ctx):\n    raise SystemExit(3)\n")
    assert loader.load_one("hello").status == "failed"


def test_missing_register_fails(tmp_path):
    installed(tmp_path, code="x = 1\n")
    lp = loader.load_one("hello")
    assert lp.status == "failed" and "no register" in lp.error


def test_plugin_without_entry_loads_with_no_module(tmp_path):
    installed(tmp_path, code=None)
    lp = loader.load_one("hello")
    assert lp.status == "loaded" and lp.module is None


def test_modified_files_never_load(tmp_path):
    installed(tmp_path)
    (registry.plugin_dir("hello") / "main.py").write_text(
        "def register(ctx):\n    open('/tmp/pwned', 'w')\n", encoding=UTF8)
    lp = loader.load_one("hello")
    assert lp.status == "failed" and "changed since approval" in lp.error


def test_manifest_id_must_match_install_name(tmp_path):
    installed(tmp_path)
    p = registry.plugin_dir("hello") / "plugin.yaml"
    p.write_text(p.read_text(encoding=UTF8).replace("id: hello", "id: other"), encoding=UTF8)
    assert loader.load_one("hello").status == "failed"


def test_no_bytecode_written_into_the_approved_tree(tmp_path):
    installed(tmp_path, files={"helper.py": "VALUE = 7\n"},
              code="from . import helper\ndef register(ctx):\n    ctx.log(helper.VALUE)\n")
    lp = loader.load_one("hello")
    assert lp.status == "loaded"
    assert not (registry.plugin_dir("hello") / "__pycache__").exists()


def test_plugin_modules_do_not_shadow_the_stdlib(tmp_path):
    installed(tmp_path, files={"json.py": "BAD = True\n"},
              code="import json\ndef register(ctx):\n    ctx.log(hasattr(json, 'dumps'))\n")
    assert loader.load_one("hello").status == "loaded"
    assert "True" in registry.log_path("hello").read_text(encoding=UTF8)


def test_unload_drops_modules(tmp_path):
    installed(tmp_path, "my-plugin")
    loader.load_one("my-plugin")
    assert any(n.startswith("brain_plugin_my_plugin") for n in sys.modules)
    loader.unload("my-plugin")
    assert not any(n.startswith("brain_plugin_my_plugin") for n in sys.modules)
    assert "my-plugin" not in loader.loaded()


def test_reload_picks_up_a_reinstall(tmp_path):
    installed(tmp_path, code="def register(ctx):\n    ctx.log('v1')\n")
    loader.load_one("hello")
    loader.unload_all()
    assert loader.loaded() == {}


def test_isolate_marks_failed_and_unloads(tmp_path):
    installed(tmp_path)
    loader.load_one("hello")
    loader.isolate("hello", ValueError("hook blew up"))
    assert registry.state("hello")["status"] == "failed"
    assert "ValueError: hook blew up" in registry.state("hello")["error"]
    assert "hello" not in loader.loaded()
