---
name: wrap
description: Wrap up a topic of work into one local NOTES.md so a later session can pick it up cheaply. Use for "wrap", "wrap this up", "save where we are on <topic>", "/memory-ledger:wrap [topic]", or at the end of a session about work that continues; "--done" closes and archives the topic. Also use to catch up a topic whose earlier session ended without a wrap.
---

# wrap

End a session on a topic without losing the thread. The notes live in one file on
this machine, `<ledger home>/topics/<slug>/NOTES.md`. The graph holds only a small
`topic` node that points at it. Design: [`docs/topic-notes.md`](../../docs/topic-notes.md).

## When to use

The person says "wrap", "wrap this up", "save where we are", or runs
`/memory-ledger:wrap [topic]` at the end of work that continues later. Also when
the SessionStart brief says a topic has unwrapped work. With `--done`, the topic is
finished and gets closed.

## Given

- **The topic.** In this order: the topic this session is bound to, the argument,
  `topic-find` on the working directory, else a title asked for in one short question.
- **The current `NOTES.md`**, if the topic has one (its path is on the node, from `topics`).
- **`topic-delta --id <id>`** when earlier sessions of the topic ended without a
  wrap: what was captured since the last wrap, inside a budget.
- **This conversation**, which is what changed since the notes were last written.

## Rules honored

Ask the genome for the rules that apply before writing (§5.2):

```
python3 "$CLAUDE_PLUGIN_ROOT/scripts/graph.py" match-rules "write a short local notes file and keep the graph a pointer"
```

Accountable for: `rule_s0_always-on-capture-the-offload-rule-non-n`,
`rule_s1_how-to-respond-the-focus-contract-non-ne`.

Rule classes this skill touches, resolved from the person's own genome:

- **durable-storage** (§5.2), via `match-rules "store a durable fact"`: the notes
  are local and the node is a pointer, so nothing about the topic is stored twice.

## Depends on

See [`docs/skill-dependencies.md`](../../docs/skill-dependencies.md) (CONVENTIONS §5a).

- **Requires:** none.
- **Optional (enriching):** `follow-up` for the waiting items that are due.
- **Reads:** `topic` and `conversation` nodes, through `topics`, `topic-find` and
  `topic-delta`; the current `NOTES.md`.
- **Writes:** `topic` (pointer and counters only) through `topic-save` and
  `topic-close`, the edge `about` from the conversation to the topic, and one
  file, `NOTES.md`. No `note` and no `decision` nodes.

## Deliverables

- **`NOTES.md` follows the fixed format**, sections in this order, rewritten in place
  as a snapshot and never as a log, 60 lines at most:

  ```markdown
  # <Topic title>

  ## Goal
  <one line, always current>

  ## State
  - <what is true now, not a history>

  ## Next step
  <one concrete action>

  ## Waiting on
  - <who or what> — <YYYY-MM-DD or "no date">

  ## Links
  - <label>: <url or path>
  ```

- **The writing rules were followed.**
  - Goal is one clear, current line. It says what done looks like, today.
  - Simple English, short bullets, no filler. Non-verbose and actionable: someone
    reading it cold knows the next move.
  - Next step is one action, not a list.
  - Every resource is a link in Links (ticket, PR, doc, thread, path).
  - Never restate what a linked resource already says. Write only what adds to the
    task: the decision, the gotcha, the state nobody else records.
  - A dead end worth remembering is one bullet in State, not a story.
  - Empty sections say `- none`. A waiting line without a date says `no date`.
- **The pointer is current.** `topic-save --title "<title>" [--aliases a,b] --session "${CLAUDE_SESSION_ID}"`
  ran after the file was written, with `--id <id>` added whenever the topic was resolved
  to an existing one (bound, argument or `topic-find`), so a reworded title updates that
  topic instead of creating a second one. With `--id` the folder and path stay the same;
  only the title changes. The save records repo, branch, wrap time, size and the
  earliest waiting date, lints the file, and binds this session to the topic. Every
  finding it reported was fixed and the save re-run. For a new topic, run the save
  first: with no file yet it replies with the `id` and the `path` to write (a long
  title may get a `-2` folder). Write `NOTES.md` at that path, then run the save again
  with `--id <that id>`. `--session` names this session exactly; without it nothing
  is bound. If the reply has `not_bound`, say so in one line: the notes are saved,
  the session is not linked.
- **A done topic is closed, not deleted.** With `--done`, `topic-close --id <id>`
  ran instead, which archives the folder to `topics/_archive/`.
- **Aliases are the words the person uses** for the topic, so the next session
  finds it by name.

## Judged against

- **`topic-lint` returns no findings** for the file.
- **`topics` lists the topic** with the right next waiting date.
- **The node body is empty** and nothing from the file was copied into any node.
- **A cold reader can act from the file alone** plus its links.

## Guardrails — must not

- **Must not copy notes into the graph.** No `note`, `decision` or other node for
  what went into the file, and no text in the topic node's body.
- **Must not run git on the notes folder, commit it, or upload it.** It is local only.
- **Must not restate a linked ticket, PR, doc or thread.** Link it.
- **Must not append a history.** Rewrite the snapshot in place.
- **Must not delete a topic's notes.** Closing archives them.
- **Must not ask more than one short question**, and only when no title can be found.

## Reply (focus contract)

Three short lines: the path, the next step, the next waiting date (or "nothing
waiting"). Never the file's content.

> Wrapped **Route planner**: `~/.memory-ledger/topics/route-planner/NOTES.md`.
> Next: open the PR. Waiting: Dana's review, due 2026-03-04.
