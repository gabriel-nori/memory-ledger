#!/usr/bin/env python3
"""memory-ledger — open-loops SessionStart brief (+ daily consolidation).

At the start of a session (when the brain is enabled), surface the open loops
AND the thread that was in play, so the session opens knowing what's hanging and
where it left off. Emits {"hookSpecificOutput": {"hookEventName": "SessionStart",
"additionalContext": ...}} on stdout (exit 0), or nothing when the brain is
disabled. It also says, once per session, that capture is on: the per-prompt
hook stays silent, so this is the one place the model learns it.

This fires on `/clear` too, which is the point: clearing the context window is the
cheapest thing you can do to a long conversation, and it is only safe because this
hands the thread straight back. A few hundred chars here buys back the right to
drop tens of thousands.

It also triggers the **daily consolidation** — once per day, detached — rolling
closed days' `capture` nodes into digest notes. This lives here rather than in a
cloud routine for a hard reason: the brain is a LOCAL file (`~/.second_brain`),
which a cloud routine cannot reach. Session start is the one moment we are
guaranteed to be running on the machine that owns the graph.
"""
import os
import sys
import json
import subprocess
import datetime

root = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(root, "scripts"))
# _switch, not graph: this runs on every SessionStart and the very next line may
# decide to do nothing at all. The engine costs ~55 ms of transitive imports to
# reach the same answer, and charging that to the user who turned capture OFF is
# the wrong way round. Same predicate either way — graph re-exports these.
import _switch  # noqa: E402  (the shared enablement contract — CONVENTIONS §2d)

if _switch.disabled():
    sys.exit(0)  # brain explicitly off -> silent (bootstrap.py owns dir creation)

home = str(_switch.home_dir())

# Said once here, in the cached prefix, instead of on every prompt.
CAPTURE_ON = ("[memory-ledger] Capture is on: every turn is stored without a model "
              "call; don't spend tokens re-storing it. Recall is free via "
              "graph.py search / brain_query.py.")


# Ids of the stored nodes the brief names, so `recall-report` can say whether a
# session went on to use them. Filled as each block is built.
RECENT_IDS = []
FOCUS_IDS = []


def log_brief(ids, text):
    """Record which notes this brief injected, and its size, on the session's
    conversation node (`props.brief_injected`, `brief_chars`, `brief_tokens_est`).
    Best-effort: logging must never cost the brief."""
    sid = _stdin.get("session_id") or ""
    if not sid or not ids:
        return
    try:
        sys.path.insert(0, os.path.join(root, "hooks"))
        import _capture as C
        con = C.connect()
        conv = C.conversation_for(con, sid, _stdin.get("cwd") or "")
        if conv:
            C.graph.api_update_node(con, conv, props_patch={
                "brief_injected": list(dict.fromkeys(ids)), "brief_chars": len(text),
                "brief_tokens_est": C.est_tokens(text)})
    except Exception:
        pass


def emit(note, ids=()):
    text = CAPTURE_ON + "\n" + note
    print(_switch.hook_context("SessionStart", text))
    # The recent-sessions block is cut at RECENT_MAX_CHARS: log only ids still shown.
    log_brief([i for i in ids if i not in RECENT_IDS or f"[n:{i}]" in text], text)


try:
    _stdin = json.load(sys.stdin)
    if not isinstance(_stdin, dict):
        _stdin = {}
except Exception:
    _stdin = {}
graph = os.path.join(root, "scripts", "graph.py")


RECENT_MAX_CHARS = 700
# The whole additionalContext this hook emits. The loops list is what gives way
# first; the "In play" and "Recent sessions" blocks are never cut.
BRIEF_MAX_CHARS = 1500
STALE_SHOWN = 3     # when every loop is stale, the most recently updated few


def recent_sessions_block():
    """The last three session summaries for THIS repo: what was done, where it
    stopped. Plain SQL over notes the close hook wrote; empty when there is no
    repo, no summary, or anything goes wrong."""
    try:
        cwd = _stdin.get("cwd") or ""
        sid = _stdin.get("session_id") or ""
        if not cwd:
            return ""
        sys.path.insert(0, os.path.join(root, "hooks"))
        import _capture as C
        repo = C.repo_of(cwd)
        if not repo:
            return ""
        con = C.connect()
        out = []
        for r in con.execute(
                "SELECT id, title, body, props FROM nodes WHERE id LIKE 'note_session_%'"
                " AND json_extract(props,'$.kind')='session-summary' AND realm != 'personal'"
                " ORDER BY updated DESC LIMIT 50"):
            p = json.loads(r["props"] or "{}")
            if sid and p.get("session_id") == sid:
                continue
            here = (p.get("repo") == repo) if p.get("repo") else (
                bool(p.get("cwd")) and cwd.startswith(p["cwd"]))
            if not here:
                continue
            outcome = next((ln[len("Outcome:"):].strip() for ln in (r["body"] or "").splitlines()
                            if ln.startswith("Outcome:")), "")
            title = (r["title"] or "").split(": ", 1)[-1]
            out.append(f"- {title[:70]} \u2192 {outcome[:140]} [n:{r['id']}]")
            RECENT_IDS.append(r["id"])
            if len(out) >= 3:
                break
        if not out:
            return ""
        head = f"\nRecent sessions in {repo} (what was done, where it stopped):\n"
        return (head + "\n".join(out))[:RECENT_MAX_CHARS]
    except Exception:
        return ""


def topic_lines():
    """Topic notes (docs/topic-notes.md): up to two waiting items due, one unwrapped
    topic, and on `compact` one re-anchor for a session bound to a topic. Pointer
    lines only, never any file content. Empty when the feature is off or anything
    goes wrong: the brief must not depend on it."""
    try:
        sys.path.insert(0, os.path.join(root, "hooks"))
        import _capture as C
        return C.graph.topic_brief_lines(
            C.connect(), _stdin.get("session_id") or "", _stdin.get("cwd") or "",
            _stdin.get("source") or "")
    except Exception:
        return []


def revived_lines():
    """What became possible again since we last looked.

    This is the payoff of the whole traceability side (CONVENTIONS §2k): a gauge
    moved, and the things that were only ever blocked on it fall out of an
    indexed query — nobody has to remember they were waiting. It NOTIFIES; the
    ideas are proposals to reconsider, never work to resume. `recheck` keeps its
    own quiet window, so this cannot become noise a person learns to skip.
    """
    try:
        # --apply WRITES (it revives what unblocked), and a writer pushes to the
        # neo4j master inline. Session start must not wait on the network, so the
        # push is suppressed here and drained by a detached flush below — the same
        # bargain the capture hooks make.
        env = {**os.environ, "SECOND_BRAIN_NO_AUTOSYNC": "1"}
        raw = subprocess.run([sys.executable, graph, "recheck", "--apply"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
                             env=env).stdout
        items = json.loads(raw).get("items") or []
    except Exception:
        return []
    if items:
        try:
            subprocess.Popen([sys.executable, graph, "flush"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        except Exception:
            pass
    return [f"- {i.get('title', '')[:70]} (was: {i.get('reason_discarded', '')[:50]})"
            for i in items[:3]]


def consolidate_daily():
    """Once a day, fold CLOSED days' captures into digests — 'sleep'.

    Only touches days already finished (`--older-than 1`), so today's raw
    captures stay intact while the day is still being lived. Detached and
    fire-and-forget: consolidation must never delay a session start, and it is
    non-destructive (originals are kept and linked), so a missed or interrupted
    run costs nothing — the next session picks it up. Opt out in the Settings
    page, or with $MEMORY_LEDGER_NO_CONSOLIDATE (legacy
    $SECOND_BRAIN_NO_CONSOLIDATE also works).
    """
    # Via _switch.flag() rather than os.environ, so this honours both env
    # prefixes AND the `consolidate` setting the web UI writes. Reading the
    # environment directly here is how an opt-out silently stops working for
    # anyone who set it somewhere other than their own shell.
    if not _switch.flag("consolidate"):
        return
    stamp = os.path.join(home, ".last_consolidate")
    today = datetime.date.today().isoformat()
    try:
        with open(stamp, encoding="utf-8") as f:
            if f.read().strip() == today:
                return                      # already done today
    except OSError:
        pass
    try:
        with open(stamp, "w", encoding="utf-8") as f:
            f.write(today)                  # write first: never loop on failure
        subprocess.Popen(
            # --no-backup: this fires unattended every morning, and a snapshot
            # per session start would fill the disk with copies of a run nobody
            # asked for. The snapshot is for the runs a person triggers.
            [sys.executable, graph, "consolidate", "--older-than", "1",
             "--no-backup"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass                                # a capture must never break a session


consolidate_daily()


def learned_rules_daily():
    """Once a day, while the person has opted in, look for corrections they keep
    repeating and PROPOSE rules from them.

    OFF by default: `_switch.flag("learned_rules")` is False until the setting is
    turned on, so for everyone who has not asked, this is one settings read and a
    return. On, it is the same shape as consolidate_daily — stamp first, detached,
    silent, no model — and it only ever writes `rule-proposal` nodes, never a
    rule; a person accepts those deliberately (`graph.py rule-proposals`)."""
    if not _switch.flag("learned_rules"):
        return
    stamp = os.path.join(home, ".last_learned_rules")
    today = datetime.date.today().isoformat()
    try:
        with open(stamp, encoding="utf-8") as f:
            if f.read().strip() == today:
                return
    except OSError:
        pass
    try:
        with open(stamp, "w", encoding="utf-8") as f:
            f.write(today)                  # write first: never loop on failure
        subprocess.Popen(
            [sys.executable, graph, "propose-rules"],
            env={**os.environ, "SECOND_BRAIN_NO_AUTOSYNC": "1"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


learned_rules_daily()


def _detached(*argv):
    subprocess.Popen([sys.executable, *argv], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                     start_new_session=True)


def mirror_sync():
    """Sync with the neo4j master, detached, when one is configured.

    Every session start: a two-way `--sync`, so this session opens on what the
    other machines wrote and they get what this one did. Once a day on top: a
    full reconcile, which re-sends anything a failed push left behind."""
    if not (os.path.exists(os.path.join(home, "neo4j.json"))
            or _switch._env("NEO4J_URL")):
        return
    script = os.path.join(root, "scripts", "brain_sync.py")
    try:
        stamp = os.path.join(home, ".last_mirror")
        today = datetime.date.today().isoformat()
        try:
            with open(stamp, encoding="utf-8") as f:
                full = f.read().strip() != today
        except OSError:
            full = True
        if full:
            with open(stamp, "w", encoding="utf-8") as f:
                f.write(today)
        # the full push after the pull, never beside it: one process, in order
        _detached("-c", "import subprocess,sys;"
                  f"subprocess.run([sys.executable,{script!r},'--sync','--quiet']);"
                  + (f"subprocess.run([sys.executable,{script!r},'--quiet'])" if full else ""))
    except Exception:
        pass                                # a session start must never break


mirror_sync()

try:
    raw = subprocess.run([sys.executable, graph, "open-loops", "--limit", "50"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8).stdout
    d = json.loads(raw)
except Exception:
    print(_switch.hook_context("SessionStart", CAPTURE_ON))
    sys.exit(0)

n = d.get("count", 0)
# Loops an external task board holds (CONVENTIONS §2c) are that board's to
# nag about. One line says they exist; the list below is only what is nobody
# else's.
tracked = d.get("tracked") or {}
tracked_line = ""
if tracked:
    parts = ", ".join(f"{v} in {k}" for k, v in sorted(tracked.items()))
    tracked_line = f"\nTracked elsewhere (not listed here): {parts}."
if not n:
    rev = revived_lines()
    note = "[memory-ledger] State: no open loops — all clear." + tracked_line
    note += recent_sessions_block()
    tl = topic_lines()
    rev_block = ("\nBecame possible again (the condition that blocked these no "
                 "longer holds — offer them, don't resume them):\n" + "\n".join(rev)) if rev else ""
    # Same cap as the loops path: the topic lines give way first.
    while tl and len(CAPTURE_ON) + 1 + len(note + "\n" + "\n".join(tl) + rev_block) > BRIEF_MAX_CHARS:
        tl.pop()
        if len(tl) == 1:      # a header with no line under it
            tl = []
    if tl:
        note += "\n" + "\n".join(tl)
    note += rev_block
    emit(note, RECENT_IDS)
    sys.exit(0)

def loop_line(r):
    p = r.get("props", {})
    flag = "OVERDUE" if r.get("overdue") else (
        f"{r.get('age_days', 0)}d" if r.get("stale") else "")
    tag = " ".join(t for t in [p.get("priority", ""), flag] if t)
    tag = f"[{tag}] " if tag else ""
    w = r.get("waiting_on") or ""
    w = f" (waiting on {w})" if w else ""
    return f"- {tag}{r.get('title', '')[:72]}{w}"


# Overdue or not stale; stale loops stay in `open-loops`, not in every session.
results = d.get("results", [])
shown = [r for r in results if r.get("overdue") or not r.get("stale")][:6]
all_stale = not shown
if all_stale:
    shown = sorted(results, key=lambda r: r.get("updated") or "", reverse=True)[:STALE_SHOWN]
lines = [loop_line(r) for r in shown]
loop_ids = [r.get("id") for r in shown]


def hidden_note():
    hidden = n - len(lines)
    if all_stale and hidden > 0:
        return [f"(+{hidden} stale loops hidden; open-loops lists them)"]
    return []

# The thread that was in play — what makes a /clear recoverable. Best-effort:
# a slow or failed call must never block the brief.
focus_lines = []
try:
    rr = subprocess.run([sys.executable, graph, "resume", "--budget", "1400",
                         "--limit", "3"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8).stdout
    for f in (json.loads(rr).get("focus") or [])[:3]:
        focus_lines.append(f"- {f.get('title', '')[:70]}")
        if f.get("id"):
            FOCUS_IDS.append(f["id"])
except Exception:
    pass

focus_block = ("\nIn play when you left off:\n" + "\n".join(focus_lines)
               if focus_lines else "")

revived = revived_lines()
revived_block = ("\nBecame possible again (a condition that blocked these no longer "
                 "holds — offer them, don't resume them):\n" + "\n".join(revived)
                 if revived else "")

recent_block = recent_sessions_block()
topic_block_lines = topic_lines()


def build_msg(loop_lines):
    return (
        f"[memory-ledger] STATE \u2014 {n} open loops "
        f"({d.get('overdue', 0)} overdue, {d.get('stale', 0)} stale). They stay open "
        f"until closed; surface these and nudge the user to close the top ones ASAP "
        f"(open tasks, PRs to move, emails/messages to answer):\n"
        + "\n".join(loop_lines)
        + tracked_line
        + focus_block
        + revived_block
        + recent_block
        + ("\n" + "\n".join(topic_block_lines) if topic_block_lines else "")
        + "\n(full list: open-loops \u00b7 thread + parked: resume \u00b7 park to offload context)"
    )


# The topic lines give way first (same as the no-loops path), so an overdue loop
# is never cut while a topic line stays.
while (len(CAPTURE_ON) + 1 + len(build_msg(lines + hidden_note())) > BRIEF_MAX_CHARS
       and topic_block_lines):
    topic_block_lines.pop()
    if len(topic_block_lines) == 1:      # a header with no line under it
        topic_block_lines.clear()
# Still over: cut the loops list (the note about hidden loops goes last of all;
# "In play" and "Recent sessions" are never cut).
while (len(CAPTURE_ON) + 1 + len(build_msg(lines + hidden_note())) > BRIEF_MAX_CHARS
       and lines):
    lines.pop()
emit(build_msg(lines + hidden_note()),
     [i for i in loop_ids[:len(lines)] if i] + FOCUS_IDS + RECENT_IDS)
