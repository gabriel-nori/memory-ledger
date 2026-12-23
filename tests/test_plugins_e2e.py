"""End to end: scaffold, install, enable, hear an event, run a UI action."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from plugins import hooks, install, loader, manifest, permissions, registry  # noqa: E402
from plugins import permissions as perms  # noqa: E402

EXAMPLE = ROOT / "docs" / "examples" / "plugin-hello"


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


def test_example_manifest_is_valid():
    m = manifest.load(EXAMPLE)
    assert m["id"] == "plugin-hello"
    assert "task.write" in m["permissions"]


def test_init_scaffold_installs(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "plugin.py"), "init", "my-plug",
                        "--dir", str(tmp_path)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["ok"]
    res = install.install(tmp_path / "my-plug", yes=True)
    assert res["ok"], res


def test_init_refuses_bad_id_and_nonempty(tmp_path):
    cmd = [sys.executable, str(ROOT / "scripts" / "plugin.py"), "init"]
    assert subprocess.run(cmd + ["Bad_ID", "--dir", str(tmp_path)],
                          capture_output=True, text=True, encoding="utf-8").returncode == 1
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "f").write_text("1", encoding="utf-8")
    assert subprocess.run(cmd + ["x", "--dir", str(tmp_path)],
                          capture_output=True, text=True, encoding="utf-8").returncode == 1


def test_example_turns_todo_message_into_task(tmp_path):
    res = install.install(EXAMPLE, yes=True)
    assert res["ok"], res
    registry.enable("plugin-hello")
    permissions.set_state("plugin-hello", "task.write", None, "allow_always")
    hooks.activate()
    hooks.after("message.receive", {"text": "todo: buy milk"})
    hooks.after("message.receive", {"text": "just chatting"})
    lp = loader.loaded()["plugin-hello"]
    titles = [t["title"] for t in lp.ctx.tasks.list(limit=20)]
    assert "buy milk" in titles
    assert "just chatting" not in titles


def test_undeclared_permission_blocks():
    install.install(EXAMPLE, yes=True)
    registry.enable("plugin-hello")
    assert permissions.check("plugin-hello", "net", "example.com", interactive=False) == "block"
