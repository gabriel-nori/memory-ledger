# Topic notes

One `NOTES.md` per topic of work, kept on this machine, plus a small `topic`
node that points at it. A session ends with `/memory-ledger:wrap`. A later
session names the topic and is asked whether to recover the notes or start
fresh, before any of the notes enter the context.

The aim is cheap, unbiased recovery: closing a session costs nothing, and
picking a topic up again costs one short file instead of the whole history.

## The split: file holds content, node holds the pointer

| | `NOTES.md` | `topic` node |
|---|---|---|
| Holds | goal, state, next step, waiting items, links | title, aliases, file path, repo and branch, last wrap time, earliest waiting date, file size |
| Read by | the model, only after the user says "recover" | hooks and queries, no model call |
| Written by | the `wrap` skill | `topic-save` |

Nothing is stored twice. The node body stays empty: no goal text, no state, no
copy of the file. `wrap` creates no `note` or `decision` nodes for what it
writes into the file. Recall on a topic returns the path, not the content.

## Local only

Notes live in `<ledger home>/topics/<slug>/NOTES.md` (the `topics_dir` setting
moves the folder). The engine never runs git on this folder, never uploads it,
and never mirrors its content: the node carries no content, so exports, bundles
and the neo4j mirror have nothing of the notes to carry. `wrap` does not commit.

## NOTES.md format

Fixed sections, in this order:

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

Rules the `wrap` skill follows and `topic-lint` checks where it can:

- Simple English, short bullets, 60 lines at most.
- Rewritten in place on every wrap. It is a snapshot, never a log.
- Goal is one line. Next step is one action.
- Link, do not copy: never restate what a ticket, PR, doc or thread already
  says. Write only what adds to the task: the decision, the gotcha, the state
  nobody else records.
- A dead end worth remembering is one bullet in State, not a story.

## The ask at the start of a session

On the first prompt of a session, the `UserPromptSubmit` hook looks for an open
topic that matches. No model call.

A topic matches when either holds:

- the prompt contains the topic title or one of its aliases as a whole phrase,
  case-insensitive;
- the session's working directory is in the topic's repo and on its branch, and
  that branch is not the default branch.

When one matches, the hook injects one line: the topic title, the last wrap
date, the file's estimated tokens, whether the earliest waiting date is due (the
node holds only that date, not a count), and the
instruction to ask the user "recover the notes or start fresh?" before doing
anything else and before reading the file. The line carries the path, never any
content of the file.

- Recover: the model reads the file, runs `topic-bind --choice recover`, and
  replies in a few lines: where the topic stands, the next step, what is due.
- Fresh: the model does not read the file and runs `topic-bind --choice fresh`.

The ask happens once per session. The check runs before the capture noise
filter, so a prompt that is only the topic name still triggers it. It is skipped
in respond sessions and Agent Quest quests. More than one match: the line names
up to three and the model asks which. The `topic_notes` setting (on by default)
or `MEMORY_LEDGER_NO_TOPIC_NOTES=1` turns the whole feature off.

## The engine around it

These parts make the notes hard to lose and cheap to keep right. All are SQL and
file checks, no model call.

| Part | What it does |
|---|---|
| Session binding | `topic-bind` links the session's conversation node to the topic. Everything captured in that session is then reachable from the topic. `wrap` binds too. |
| Catch-up wrap | `topic-delta` returns what was captured in the topic's bound sessions since the last wrap, inside a char budget. A session closed without `wrap` loses nothing: the next one can wrap from the delta. |
| Unwrapped flag | A topic whose bound sessions have captures newer than its last wrap is flagged in `topics` and gets one line in the SessionStart brief. |
| Due waiting items | A topic whose earliest waiting date is today or past gets one line in the SessionStart brief, so the ball coming back is not missed. |
| Re-anchor after compaction | On a SessionStart with source `compact`, a session bound to a topic gets one line naming the topic and the path, so the thread survives auto-compaction. |
| Lint | `topic-lint` checks the file: sections present and in order, one-line goal, line cap, waiting dates parse, no bare section left empty. `topic-save` runs it and returns the findings. |
| Open topics list | `topics` lists open topics: title, last wrap, next waiting date, due and unwrapped flags, path. It is a query, not a second file. |
| Close | `topic-close` marks the topic done and moves the file to `topics/_archive/`. Nothing is deleted. |

The brief lines above live inside the existing SessionStart cap of 1,500 chars:
at most two due topics, one unwrapped topic, one re-anchor.

## Commands

| Command | Purpose |
|---|---|
| `topic-save --title T [--aliases a,b] [--waiting-due YYYY-MM-DD] [--id ID] [--session S] [--cwd P]` | create or update the pointer after the file is written; records repo, branch, wrap time, size; lints; binds the session. `--waiting-due` defaults to the earliest date in the file's Waiting on section. Without a `--session` it binds nothing and the reply says `not_bound: "no session id"`; the ask line and the wrap skill always pass it. A new topic's file is missing on the first run: the error carries the `path` to write, then the save is run again |
| `topic-find "<text>"` | resolve a topic from text or from the working directory |
| `topic-bind --id ID --choice recover\|fresh` | record the answer to the ask and bind the session |
| `topic-delta --id ID [--budget N]` | captures since the last wrap |
| `topic-lint --id ID \| --path P` | check a notes file |
| `topics [--all]` | the open topics list |
| `topic-close --id ID` | mark done and archive the file |

## The wrap skill

`/memory-ledger:wrap [topic]`:

1. Resolve the topic: the session's bound topic, else the argument, else
   `topic-find` on the working directory, else ask for a title.
2. Read the current `NOTES.md` if there is one, and `topic-delta` when earlier
   sessions were left unwrapped.
3. Rewrite the file to the format above.
4. Run `topic-save`, fix anything the lint reports, and reply with the path, the
   next step and the next waiting date.

`wrap --done` ends with `topic-close` instead.

## Details fixed in the build

- The check is "first prompt of a session": a session whose first prompt names no
  topic is never asked later. A session that saves or binds a topic is marked as
  already asked, so a wrap never triggers the ask on the next prompt.
- Every prompt after the first costs one read-only lookup: a session already checked
  stops there, with no topic load, no write and no git call. Git calls (first prompt
  only) time out after 1 second each.
- A title or alias shorter than 3 characters never matches (it would hit ordinary words).
- `topic-lint` wants `- none` in an empty section and accepts `-`, the en dash or the em dash before the date.
  The earliest waiting date reads only that trailing date, so a date in the "who / what"
  part never counts.
- `topic-delta` keeps the newest captures when the budget runs out and drops the oldest.
  `--budget 0` means zero, not the default.
- The brief shows lines for waiting items due, unwrapped work and the re-anchor; they give way
  first when the 1,500 char cap is hit, before any open loop is cut. The same cap holds
  when there are no open loops.
- "After the last wrap" means newer than the wrap time, plus captures in the wrap's own
  second that were not there yet when it was saved (the wrap keeps their ids). So a
  capture in the same second as the wrap is never lost. Topics saved before this fall
  back to the wrap time.
- The wrap turn does not flag its own topic as unwrapped. The session that ran the wrap
  may add up to 3 captures after it (the wrap reply, a closing "thanks", its answer)
  before they count. Captures from any other bound session count from the first one.
- The session keeps how it got its topic (`topic_choice`: recover, fresh or wrap). The
  re-anchor after compaction words its line from it. A fresh session is told only that it
  is on the topic: no path, no "recovered", no invite to read the notes.
- Binding never guesses. The wrap skill passes `--session "${CLAUDE_SESSION_ID}"` (Claude
  Code fills it in). With no session id (missing, empty or not filled in), `topic-save` /
  `topic-bind` bind nothing and reply `not_bound: "no session id"`.
- Two titles can slugify to the same folder (slugs stop at 40 chars). A new title whose
  slug belongs to a topic with another title gets `-2`, `-3`, ... The same title always
  finds its own topic. `topic-save` with no notes file yet replies with the `id` and the
  `path` to write; the wrap skill writes there and runs the save again.
- A session is on one topic at a time: binding it to a topic drops its link to any
  other topic.
- `topic-save` refuses a title with no letters or digits (it would name no folder), and an
  `--id` that is not `topic_` plus a clean slug, so no id can reach outside `topics/`.
- With `--id`, `topic-save` keeps the topic's folder and path and only updates the title.
  The wrap skill passes `--id` whenever it resolved an existing topic.
- A first prompt that is a wrap or topic command (`/memory-ledger:wrap ...`, `/wrap`,
  `/memory-ledger:topic...`, "wrap up", "wrap this up", "wrap it up") gets no ask: the
  command runs as asked. "Wrap the X in a retry" is ordinary work and still gets the ask. The session is still marked checked.
- Re-saving a closed topic reopens it on the new file under `topics/<slug>/` and clears
  its close marks (done time, close note, archive time).
- `topic-close` on a topic that is already closed is a no-op: ok, with where it is archived.
- Done, cancelled and dropped topics all count as closed: they leave the open list.
- `topic-bind` refuses a closed topic. It counts the recover / fresh answer only when a
  session was really bound.
- The first prompt marks the session as checked even when no topic exists yet, so a topic
  saved later in the session never triggers the ask.
- `topics --budget 0` and `--limit 0` mean zero, not the default.
- `topic-close` moves only a folder that sits directly under the topics folder, never
  `_archive` itself. It records the new path first, then marks the topic done. Any
  failure is a JSON error and the topic stays open.
  If recording the new path fails after the move, the folder is moved back.
- `resume` leaves topic nodes out of its in-play list: the brief names them in its own lines.
- Setting `topic_notes` (default on); `MEMORY_LEDGER_NO_TOPIC_NOTES=1` forces it off.

## Measured, not guessed

The topic node counts asks, recover and fresh answers, and the last recover's
estimated tokens. `topics` shows them, so the question "does this save context?"
has a number.
