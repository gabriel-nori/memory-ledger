"""The permission gate: decisions, specificity, pending requests, headless
inbox, revocation and the audit log.

    python -m pytest tests/test_plugins_permissions.py
"""

from __future__ import annotations

import threading
import time

import pytest

from plugins import PluginError
from plugins import permissions as perms
from plugins import registry

MAN = {"id": "p", "permissions": ["net:api.x.com", "net", "fs.read:/data", "task.write"]}


@pytest.fixture(autouse=True)
def _home(brain_home):
    return brain_home


@pytest.fixture
def inbox(monkeypatch):
    calls = []
    monkeypatch.setattr(perms, "INBOX", lambda *a: calls.append(a))
    return calls


def check(perm, scope=None, *, interactive=False, timeout=1.0, manifest=MAN):
    return perms.check("p", perm, scope, interactive=interactive, manifest=manifest,
                       timeout=timeout)


def test_undeclared_blocks_without_asking(inbox):
    assert check("subprocess", "git", interactive=True) == "block"
    assert check("node.write") == "block"
    assert perms.pending() == []
    assert inbox == []
    assert perms.audit_log("p")[0]["reason"] == "undeclared"


def test_allow_and_block_always(inbox):
    perms.set_state("p", "task.write", None, perms.ALLOW_ALWAYS)
    assert check("task.write") == "allow"
    perms.set_state("p", "task.write", None, perms.BLOCK_ALWAYS)
    assert check("task.write") == "block"
    assert inbox == []


def test_most_specific_decision_wins(inbox):
    perms.set_state("p", "net", None, perms.BLOCK_ALWAYS)
    perms.set_state("p", "net", "api.x.com", perms.ALLOW_ALWAYS)
    assert check("net", "api.x.com") == "allow"
    assert check("net", "other.com") == "block"
    perms.set_state("p", "fs.read", "/data", perms.ALLOW_ALWAYS)
    perms.set_state("p", "fs.read", "/data/secret", perms.BLOCK_ALWAYS)
    assert check("fs.read", "/data/notes.txt") == "allow"
    assert check("fs.read", "/data/secret/key") == "block"


def test_unscoped_decision_only_covers_everything_when_given_unscoped(inbox):
    perms.set_state("p", "net", "api.x.com", perms.ALLOW_ALWAYS)
    # a decision for one host says nothing about another: undecided, headless -> block
    assert check("net", "other.com") == "block"
    assert len(inbox) == 1


def test_headless_undecided_blocks_and_files_an_inbox_item(inbox):
    assert check("task.write", interactive=False) == "block"
    assert inbox == [("p", "task.write", None, "")]
    assert perms.pending() == []


def test_interactive_allow_once_is_not_saved():
    got = {}

    def answer_it():
        for _ in range(200):
            items = perms.pending()
            if items:
                got["item"] = items[0]
                perms.answer(items[0]["id"], "allow_once")
                return
            time.sleep(0.02)

    t = threading.Thread(target=answer_it)
    t.start()
    assert check("task.write", interactive=True, timeout=5) == "allow"
    t.join()
    item = got["item"]
    assert {"id", "plugin", "perm", "scope", "ts", "context"} <= set(item)
    assert item["plugin"] == "p" and item["perm"] == "task.write"
    assert perms.get_state("p", "task.write") == perms.UNDECIDED
    assert perms.pending(include_answered=True) == []      # the waiter cleaned up


def test_interactive_block_always_is_saved():
    def answer_it():
        for _ in range(200):
            items = perms.pending()
            if items:
                perms.answer(items[0]["id"], "block_always")
                return
            time.sleep(0.02)

    t = threading.Thread(target=answer_it)
    t.start()
    assert check("net", "api.x.com", interactive=True, timeout=5) == "block"
    t.join()
    assert perms.get_state("p", "net", "api.x.com") == perms.BLOCK_ALWAYS
    assert check("net", "api.x.com", interactive=True) == "block"   # no new request


def test_interactive_timeout_blocks_this_once():
    t0 = time.monotonic()
    assert check("task.write", interactive=True, timeout=0.3) == "block"
    assert time.monotonic() - t0 < 3
    assert perms.pending(include_answered=True) == []
    assert perms.get_state("p", "task.write") == perms.UNDECIDED
    assert perms.audit_log("p")[0]["reason"] == "undecided, timed out"


def test_answer_rejects_unknown_and_double_answers():
    with pytest.raises(PluginError):
        perms.answer("p-nope", "allow_once")
    item = perms.request("p", "task.write", None, "ctx")
    with pytest.raises(PluginError):
        perms.answer(item["id"], "maybe")
    perms.answer(item["id"], "allow_once")
    with pytest.raises(PluginError):
        perms.answer(item["id"], "block_once")


def test_revoke_returns_to_undecided():
    perms.set_state("p", "task.write", None, perms.ALLOW_ALWAYS)
    perms.set_state("p", "net", "api.x.com", perms.ALLOW_ALWAYS)
    assert perms.revoke("p", "task.write") == ["task.write"]
    assert perms.get_state("p", "task.write") == perms.UNDECIDED
    assert perms.revoke("p") == ["net:api.x.com"]
    assert perms.decisions("p") == {}


def test_every_decision_and_use_is_audited(inbox):
    perms.set_state("p", "task.write", None, perms.ALLOW_ALWAYS)
    check("task.write")
    log = perms.audit_log("p")
    assert [r["event"] for r in log[:2]] == ["check", "set"]
    assert log[0]["decision"] == "allow"
    assert all({"ts", "plugin", "perm", "scope", "decision"} <= set(r) for r in log)
    assert registry.audit_path().is_file()


def test_summary_lists_declared_and_extra_decisions():
    perms.set_state("p", "fs.read", "/data/x", perms.ALLOW_ALWAYS)
    rows = {r["permission"]: r for r in perms.summary("p", MAN)}
    assert rows["task.write"]["state"] == perms.UNDECIDED
    assert rows["fs.read:/data/x"]["declared"] is True
    assert rows["fs.read:/data/x"]["state"] == perms.ALLOW_ALWAYS


def test_no_manifest_blocks():
    assert perms.check("ghost", "task.write", interactive=False) == "block"


def test_the_real_inbox_files_one_open_task_per_permission(brain_home):
    import graph
    assert check("task.write") == "block"
    assert check("task.write") == "block"
    con = graph.connect()
    rows = con.execute("SELECT id, title, status, props FROM nodes WHERE type='task'").fetchall()
    con.close()
    assert len(rows) == 1
    assert rows[0]["title"] == "Plugin p pediu task.write"
    assert rows[0]["status"] == "open"
    assert "plugin.py permit p task.write" in graph.connect().execute(
        "SELECT body FROM nodes WHERE id=?", (rows[0]["id"],)).fetchone()[0]
