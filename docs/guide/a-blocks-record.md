# A block's record: what kind of block it is, and what Unblock does

Since FOR-267 (ADR-0053 decision 6, first step of its build order), every
block is written on the task when it is made, by whoever makes it: the
engine, a person, or a person's Block that waited for a step to end. Every
reader takes the block's kind from that record. Nothing reads the reason's
words or the task's events to learn what kind a block is: `blocked_reason`
is the sentence a person reads, and events are pruned with old runs.

## What the record holds

The record is `tasks.block_json` (migration 64), read as `Task.block`
(`foreman/domain/blocks.py`):

| Field | What it is |
|---|---|
| `kind` | One of a closed list (below). The database refuses any other. |
| `step` | The step the block concerns: where the task is parked, or the step that was running. |
| `resume_at` | The step Unblock carries on at, for a kind that resumes there; empty when Unblock starts the workflow over (and for a gate or a question, which Unblock does not lift). |
| `route` | For a route that could not be read: the trigger it is chosen again on (`completion:<outcome>`) and the text the finished step carried. |
| `write_scope` | A write outside the role's scope that the block found (its own, or the checks of a cut-off step): step, role, kind, from and to commit, paths and their count. Unblock accepts it and records it as `accepted_write_scope`. |
| `range_unchecked` | The checks of a cut-off step's range could not run: an Unblock that still cannot run them accepts the range unchecked (ADR-0041 section 5). |
| `scope` | What the block holds (FOR-268): `task`, the default (the task, the tasks that depend on it and those that conflict with it), or `project` (the project's queue: nothing new starts until it ends). A block recorded before FOR-268 reads as `task`. |
| `scope_set_by`, `scope_set_at` | Who set a scope and when: `agent:<role>` for a question that asked for the project's scope, `foreman` for the engine, a person's name (or the surface) for `foreman task scope` and `POST /api/tasks/{id}/block-scope`. Absent on a block of the default scope nobody set. |
| `classified_from` | Only on a block made before blocks were recorded: it was classified by the rules of that time (below). |

A Block a person asks for while a step runs waits on the task
(`block_requested`) with its own record (`tasks.block_requested_json`): a
person's block, with what the checks of the cut-off step found. It becomes
the block's record when the engine applies it, unless the step ended in a
block that stands for a check that failed (`Block.stands_for_a_failed_check`:
the kinds `write_scope`, `branch` and `step_start`, or any block with
`write_scope` or `range_unchecked`). That block then stays, and so does its
reason, with the person's added: whoever unblocks the task sees the check
they pass over.

## The kinds, and what Unblock does for each

| Kind | Made by | Shown as | Unblock |
|---|---|---|---|
| `gate` | a human gate step waiting for a decision; and any block other than a limit that leaves the task at a gate step (a merge whose branch moved, a gate's own cap, a route after a decision that could not be read, an engine error there) | `gate` | refused: Approve or Deny |
| `question` | an agent's question | `question` | refused: Answer |
| `step_cap` | a step's own `max_visits` | `engine` | resumes at the step, which runs once more (or goes past it when an acceptance stands for its decision); `--reset-visits` starts the counts over |
| `step_lost` | a step that ended for a reason that was not its work (a lost worker, tests that could not run, a merge its trees refused) | `engine` | resumes at the step |
| `step_timed_out` | the time limit stopped a step that changed nothing | `engine` | resumes at the step |
| `project_limit` | the step's visits, the task's or the sprint's cost, the task's time | `engine` | carries on at the step, with the text it carried; counts start over |
| `models_exhausted` | no model of the step's role left | `engine` | as for a limit |
| `write_scope` | a step wrote outside its role's scope | `engine` | accepts what it wrote and starts over |
| `route_unreadable` | git failed while the route after a finished step was chosen | `engine` | chooses the route again and resumes at the step it leads to |
| `step_start` | the checks of a cut-off step's range found something when a person marked the task done or reopened it | `engine` | starts over, accepting what was found |
| `person` | a person's Block | `engine` | starts over |
| `engine_error` | an error of the engine's while it worked on the task | `engine` | starts over |
| `branch` | the task's branch or worktree is wrong, or its commits reached the default branch before the merge | `engine` | starts over |
| `plan_refused` | the planner's plan was refused | `engine` | starts over |
| `asks_exceeded` | a step asked too many questions in a row | `engine` | starts over |
| `resource_refused` | a resource the step needs could not be given; the engine gives it the project's scope, since every task reaching the step would meet it | `engine` | starts over |
| `no_route` | a step ended with an outcome its workflow has no route for (a built-in step's refusal: the merge, the completion guard) | `engine` | starts over |
| `agent_blocker` | an agent's `blocker` signal | `engine` | starts over |
| `unrecorded` | a block made before blocks were recorded that the rules of that time did not tell apart from a plain block | `engine` | starts over |

A kind added to the list is also decided in `foreman/manager/alone.py`:
whether the manager, while a person has put it in charge, may lift it alone
(`RETRIED_KINDS`). Until then it waits for a person, and a test fails.

The three kinds a person is shown (`gate`, `question`, `engine`) and the
blocked counts (`blocked_gate`, `blocked_question`, `blocked_engine`) are a
mapping of the record, and their values are unchanged.

## A block's scope

A blocked task, of any kind but a gate, holds no place: it holds the tasks
that depend on it and those that conflict with it (ADR-0053 decision 6;
`docs/guide/several-tasks-at-once.md`). A gate keeps its place. A block of
the project's scope holds the project's queue instead. The scope is a field
of the record, so no migration was needed: an engine of the version before
ignores it (and holds the queue on a question, as it always did). The
engine sets the project's scope only where it can tell the cause is not the
task's own: `resource_refused`. Every other kind the engine makes is
task-scoped, as its cause may be the task's own (a limit, a model failing
on this task's prompt, a branch). A person's change is checked against the
block as it was read (its kind and scope) and recorded as a
`human.block_scope_changed` event, with who and how (`via`).

A person's change that leaves the task blocked (an Unblock where git still
fails or the checks of a cut-off step find something, or a close, move or
reopening those checks refuse) adds what it found to the block as it is stored
under the task's hold, never to the one it read before: a scope another person
set in between is kept, with who set it and when.

## Blocks made before the record

A task blocked before migration 64, or by an engine of the version before it
still running on the migrated database, has no record. Its first read (by
any reader: a page, `foreman task show`, Unblock, the engine) gives it one,
once, by the rules that every reader used until then: the reason's words
(the gate's and the question's sentences, the words of a range that could
not be checked), the task's step looked up in the project's workflow, and
the block's latest events. The record is written and read from then on, so a
later pruning of the events changes nothing. That one classification
(`foreman/history/legacy_blocks.py`) is the only code that still reads a
reason's words or events for a block's kind, and `tests/test_block_record.py`
guards it.

An engine of the version before keeps working on the migrated database: it
still reads the reason's words and its events, which are still written. A
trigger clears the record whenever a task stops being blocked (and a waiting
Block's record when the Block is applied or withdrawn), so a block it makes
later is never read with an older block's record.

## Where to see it

- `foreman task show <task>` prints a `Block:` line: the kind, the step,
  where Unblock carries on (or that it starts the workflow over), and its
  scope, with who set it and when.
- `foreman board` prints `scope=project` on a blocked task whose block holds
  the project.
- The task's API payload and `foreman history --json` carry `block`, the
  record, beside `blocked_kind` and `blocked_reason`.
