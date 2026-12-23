"""Topic notes, end to end through the CLI and the hook entry points.

    python -m pytest tests/test_topic_notes.py

Runs the real graph.py and hooks against a THROWAWAY brain. What it guards: a first
prompt that names a saved topic is asked "recover or fresh?" with the notes path and
none of the notes, once per session, even when the prompt alone would be dropped as
noise; the topic node is a pointer (no notes content); `topic-delta` returns what a
bound session captured after the last wrap; `topic-close` archives the file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GRAPH_PY = ROOT / "scripts" / "graph.py"
CAPTURE_HOOK = ROOT / "hooks" / "capture_prompt.py"
BRIEF_HOOK = ROOT / "hooks" / "open_loops_brief.py"
UTF8 = "utf-8"
SECRET = "SECRET-NOTES-CONTENT-7731"
NOTES = f"""# Route planner

## Goal
Ship the new route planner.

## State
- {SECRET} is the gotcha nobody else records

## Next step
Open the PR.

## Waiting on
- Dana review — 2026-03-04

## Links
- PR: https://example.com/pull/1
"""


class Brain:
    def __init__(self, home: Path) -> None:
        self.home = home
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("MEMORY_LEDGER_NO_") and k not in ("MEMORY_LEDGER_REQUEST_ID", "AQ_QUEST_ID")}
        env.update(SECOND_BRAIN_HOME=str(home), SECOND_BRAIN_NO_AUTOSYNC="1",
                   MEMORY_LEDGER_NO_CONSOLIDATE="1")
        self.env = env

    def g(self, *args: str) -> dict:
        p = subprocess.run([sys.executable, str(GRAPH_PY), *args], capture_output=True, text=True,
                           encoding=UTF8, errors="replace", env=self.env)
        try:
            return json.loads(p.stdout)
        except ValueError:
            return {"ok": False, "raw": p.stdout[:300], "stderr": p.stderr[:300]}

    def say(self, session: str, prompt: str) -> str:
        """A prompt through the real hook; returns the additionalContext, or ''."""
        p = subprocess.run([sys.executable, str(CAPTURE_HOOK)], capture_output=True, text=True,
                           encoding=UTF8, errors="replace", env=self.env, check=True,
                           input=json.dumps({"session_id": session, "cwd": "/tmp", "prompt": prompt}))
        if not p.stdout.strip():
            return ""
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]

    def save_topic(self, *extra: str) -> dict:
        notes = self.home / "topics" / "route-planner" / "NOTES.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text(NOTES, encoding=UTF8)
        return self.g("topic-save", "--title", "Route planner", "--aliases", "the planner",
                      "--cwd", "/tmp", *extra)


@pytest.fixture
def brain(tmp_path) -> Brain:
    return Brain(tmp_path)


def test_first_prompt_naming_a_topic_is_asked_once_with_the_path_and_none_of_the_notes(brain):
    saved = brain.save_topic()
    assert saved["ok"], saved
    first = brain.say("s-first", "Let's carry on with the route planner work from last week please")
    assert "recover the notes or start fresh?" in first
    assert saved["path"] in first
    assert SECRET not in first and "Ship the new route planner" not in first
    assert brain.say("s-first", "and now please also look at the failing build on this branch") == ""


def test_a_prompt_that_is_only_the_topic_name_still_gets_the_ask(brain):
    brain.save_topic()
    assert "recover the notes or start fresh?" in brain.say("s-name", "Route planner")


def test_the_node_is_a_pointer_and_topics_lists_it_with_its_waiting_date(brain):
    brain.save_topic()
    node = brain.g("get-node", "--id", "topic_route-planner")["node"]
    assert node["body"] == ""
    assert SECRET not in json.dumps(node)
    listed = brain.g("topics")["topics"]
    assert [(t["title"], t["waiting_due"]) for t in listed] == [("Route planner", "2026-03-04")]


def test_topic_delta_returns_turns_captured_in_a_bound_session_after_the_last_wrap(brain):
    brain.say("s-bound", "Before the wrap: please look into the flaky timetable export test")
    brain.save_topic("--session", "s-bound")
    time.sleep(1.2)  # timestamps have one-second resolution
    brain.say("s-bound", "After the wrap: please add a retry to the timetable export job")
    delta = brain.g("topic-delta", "--id", "topic_route-planner")
    texts = " ".join(i["text"] for i in delta["items"])
    assert "After the wrap" in texts and "Before the wrap" not in texts
    assert delta["truncated"] is False


def test_topic_close_archives_the_file_and_the_topic_leaves_the_open_list(brain):
    brain.save_topic()
    live = brain.home / "topics" / "route-planner" / "NOTES.md"
    closed = brain.g("topic-close", "--id", "topic_route-planner")
    assert closed["ok"]
    assert not live.exists()
    assert (brain.home / "topics" / "_archive" / "route-planner" / "NOTES.md").read_text(encoding=UTF8) == NOTES
    assert brain.g("topics")["topics"] == []


def test_a_just_wrapped_topic_is_not_flagged_unwrapped_by_the_wrap_turn_itself(brain):
    brain.say("s-wrap", "Let's wrap the route planner work for today please")
    brain.save_topic("--session", "s-wrap")
    brain.say("s-wrap", "Thanks, that is everything for the route planner today")
    assert brain.g("topics")["topics"][0]["unwrapped"] == 0
    for i in range(3):
        brain.say("s-wrap", f"Real work after the wrap, step {i}: change the timetable export retry")
    assert brain.g("topics")["topics"][0]["unwrapped"] > 0


def test_topic_close_on_a_folder_outside_the_topics_dir_is_a_json_error_and_moves_nothing(brain, tmp_path):
    brain.save_topic()
    live = brain.home / "topics" / "route-planner" / "NOTES.md"
    brain.env["MEMORY_LEDGER_TOPICS_DIR"] = str(tmp_path / "elsewhere")
    closed = brain.g("topic-close", "--id", "topic_route-planner")
    assert closed["ok"] is False and closed.get("error")
    assert live.read_text(encoding=UTF8) == NOTES
    assert [t["title"] for t in brain.g("topics")["topics"]] == ["Route planner"]


def _after_compaction(brain, session: str) -> str:
    p = subprocess.run([sys.executable, str(BRIEF_HOOK)], capture_output=True, text=True,
                       encoding=UTF8, errors="replace", env=brain.env,
                       input=json.dumps({"session_id": session, "cwd": "/tmp", "source": "compact"}))
    return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout.strip() else ""


def test_after_compaction_a_fresh_session_is_not_told_the_notes_were_recovered(brain):
    saved = brain.save_topic()
    brain.say("s-fresh", "Let's carry on with the route planner work from last week please")
    assert brain.g("topic-bind", "--id", "topic_route-planner", "--choice", "fresh",
                   "--session", "s-fresh")["bound_session"]
    fresh = _after_compaction(brain, "s-fresh")
    assert 'on topic "Route planner"' in fresh
    assert "recovered" not in fresh and saved["path"] not in fresh

    brain.say("s-rec", "Let's carry on with the route planner work from last week please")
    brain.g("topic-bind", "--id", "topic_route-planner", "--choice", "recover", "--session", "s-rec")
    assert saved["path"] in _after_compaction(brain, "s-rec")


def test_a_closed_topic_cannot_be_bound_and_a_re_save_reopens_it_on_the_live_file(brain):
    brain.save_topic()
    brain.g("topic-close", "--id", "topic_route-planner")
    brain.say("s-closed", "Let's carry on with the route planner work from last week please")
    refused = brain.g("topic-bind", "--id", "topic_route-planner", "--choice", "recover",
                      "--session", "s-closed")
    assert refused["ok"] is False
    reopened = brain.save_topic()
    assert reopened["path"] == str(brain.home / "topics" / "route-planner" / "NOTES.md")
    listed = brain.g("topics")["topics"]
    assert [(t["title"], t["path"]) for t in listed] == [("Route planner", reopened["path"])]


def test_a_first_prompt_that_is_a_wrap_command_gets_no_ask(brain):
    brain.save_topic()
    assert brain.say("s-wrapcmd", "/memory-ledger:wrap route planner") == ""
    assert brain.say("s-wrapcmd2", "wrap this up for the route planner please") == ""
    assert "recover the notes or start fresh?" in brain.say(
        "s-plain", "Wrap the route planner export in a retry please")


def test_topic_save_rejects_an_id_that_would_leave_the_topics_folder(brain):
    res = brain.g("topic-save", "--id", "topic_../../etc", "--title", "Escape", "--cwd", "/tmp")
    assert res["ok"] is False and res.get("error")


def test_two_titles_with_the_same_slug_get_two_topics_and_save_says_where_to_write(brain):
    long_a = "Route planner rewrite for the north depot timetables phase one"
    long_b = "Route planner rewrite for the north depot timetables phase two"
    first = brain.g("topic-save", "--title", long_a, "--cwd", "/tmp")
    Path(first["path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(first["path"]).write_text(NOTES, encoding=UTF8)
    assert brain.g("topic-save", "--title", long_a, "--cwd", "/tmp")["ok"]
    second = brain.g("topic-save", "--title", long_b, "--cwd", "/tmp")
    assert second["ok"] is False and second["path"] != first["path"]
    Path(second["path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(second["path"]).write_text(NOTES, encoding=UTF8)
    assert brain.g("topic-save", "--title", long_b, "--cwd", "/tmp")["ok"]
    assert sorted(t["title"] for t in brain.g("topics")["topics"]) == [long_a, long_b]


def test_save_without_a_session_id_binds_nothing_and_says_so(brain):
    brain.say("s-only", "Let's carry on with the route planner work from last week please")
    saved = brain.save_topic()
    assert saved["bound_session"] is None and saved["not_bound"] == "no session id"
