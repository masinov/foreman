# The ledger of moves: what a transition is, and who can make one

Since FOR-272 (ADR-0053 decision 2), every move of a task through its
workflow is one **transition**, a row of the table `transitions` (migration
68), kept for good. Before it, a move was spread over events (the route
taken, `workflow.transition`), the gate decisions and fields on the task;
events are deleted with old runs, so what moved a task, and on what facts,
was not kept.

A sprint's moves are transitions too (FOR-279, `owner_kind` `sprint`),
written by the same function, `move_task`: its start (`start`; an adopted
sprint says so in the reason), the end of its tasks (`done`), the decision to
finish (`approve`, by `step` naming the person, or by `policy` naming
`sprint_completion=auto`), a return to its tasks when they are no longer all
finished (`unfinished`), the close (`success`), and a person's `cancel` and
`reopen` (`override`). Its subject is the default branch's head. See
`docs/guide/a-sprints-life.md`.

## What a transition records

| Field | What it is |
|---|---|
| `instance_id` | The task's workflow instance (`workflow_instances`, ADR-0053 decision 1). Empty for a move made before the task's first step pinned one (a task closed or cancelled before it ran). |
| `from_step`, `to_step` | The step the task was at and the step it is at after. Empty means **no step**: before the first step, after the end, or blocked to start the workflow over. |
| `outcome` | What fired it: the step's outcome (`done`, `success`, `approve`, `deny`, `failure`, `ask`, `updated`, `blocked`, ...), `start` for the step a task begins at, or, for a person's move, the action (`block`, `unblock`, `complete`, `cancel`, `reopen`, `move` for `foreman task move`, `waive` for a merge waiver). |
| `made_by` | **Who made it**, one of a closed list the database holds: `step`, `policy`, `override` (below). |
| `actor` | The person, for a gate's answer and an override; the setting and its value for a policy (`merge_approval=auto`). Empty for a step's own outcome. |
| `reason` | For an override: the reason the person gave, or else the action's name. For a gate's answer, the person's note. |
| `subject` | The commit the move is about (below, "What a move is about"): for an agent's step, the head it ended on (the run's commit); for a gate, the commit decided on; for the test step, the commit tested; for the merge, the branch head it landed; for every other move, the engine's and a person's, the commit the task is at then. `no-commit` when the task has none; empty only on a move written before moves named a subject. |
| `run_id` | The run whose outcome it was. Kept when the run is pruned: there is no reference to `runs`. |
| `visit` | The number of the visit of the step left (`tasks.step_visit_numbers`, never given back nor set back; FOR-F120), not the cap's count. A move written before migration 70 holds the count. |
| `facts_json`, `default_step` | For a route a condition chose (ADR-0041 `when`): the trigger, the facts tried and which held, each fact's value as it was read (a count for `visits:`, else whether it held), what the change facts were read from (the branch head, its merge base, the path groups' patterns, the paths that matched), and the step the default route would have gone to. Empty when no condition chose. |
| `led_to_json` | For `foreman task move` and a merge waiver: where the task's last outcome had led (`step`, the outcome that led there, and the task's `status` when the person moved it), read from its latest `step` or `policy` move. Empty on every other move (migration 72). |
| `passed_over_json` | For `foreman task move` and a merge waiver: each check of the merge the person passed over, by its name, with the branch, its head (`commit`) and the default branch's head (`base`) it was passed over at; or `{"check": "merge", "step": ...}` for a move that ended the task past its workflow's merge. Empty on every other move (migration 72). |
| `rested_on_json` | The records of the ledger its outcome was read from, each `{"kind", "id"}` with kind `fact` or `move` (below, "What a move rested on"). An empty list on a move whose outcome was read from none; `NULL` on every move written before migration 86 (FOR-301), which is not filled in. |
| `at`, `seq` | When, and the order the ledger lists a task's moves in. |

## What a move is about

Every move names its **subject**, the commit it is about (ADR-0053 decision
3). Where a step's own record names one, that is it (the run's head, the
commit tested, decided on or merged). Every other move, the engine's (a
step's `start`, a block, a built-in step that names none) and every move a
person causes, takes it from one function, `move_subject`
(`foreman/history/subjects.py`, FOR-294), in this order:

1. the head of the task's branch, when the branch exists;
2. the task's latest recorded merge commit (`task_merges`, kept for good),
   when it has merged and its branch is gone;
3. the last commit a run of the task recorded, when its branch is named but
   can no longer be read;
4. else `no-commit` (`NO_COMMIT`, `foreman/domain/transitions.py`): the task
   has no branch and no merge.

So a person's move (`foreman task block`, a Block applied when the step
ends, `unblock`, `cancel`, `reopen`, `done`, an answer to a question,
`foreman task move`, a merge waiver, a gate's answer before a branch exists)
names the commit the task was at when the person decided: a reader of the
ledger sees which state of the work the decision was about. A close by hand
with `--merged` on a task with no branch names the commit it merged as. A
move about no commit is told from one written before FOR-294 (and FOR-289):
the first says `no-commit`, the second has no subject at all. Readers of
commits (a fact's subject, a visit's `subject` in the timeline,
`TransitionStore.latest_subject`) read `no-commit` as no commit
(`commit_of`).

Before FOR-294, an engine's move before the branch existed named the
default branch's head; it now names `no-commit`, as a person's does.

## What a move rested on

Since FOR-301 a move names, by id, the records its outcome was read from
(`foreman/domain/outcome_facts.py`), so that a reader of the ledger does not
guess them from the facts beside the move:

| Move out of | Names |
|---|---|
| An agent's step, `done` | The run's `report.claims`, when its role returns a report. Not its `step.changes`: the outcome is not read from them. |
| A review | The run's `review.verdict` and each `review.command`. |
| The test step, a command step, a sprint's check | The run's `tests.result` or `command.result`. |
| A gate a person decided (a task's, a sprint's) | The `gate.decision`, written with the move. |
| A gate a setting answered | Nothing: the move is by `policy` and names the setting. |
| The merge, landed | `merge.landed`; the approval of the commit it landed at the merge's gate (the `gate.decision`, or the setting's move); what met each requirement of the guard (the tests, the review), or the override that passed it over; and the `merge.guard`. |
| The merge or the end, refused by the guard | The `merge.guard`. |
| The merge, the branch having moved past its approval (`updated`) | That approval. |
| The end of a task | Its `merge.landed`, or the person's move that passed the merge over. |
| A sprint's creating step | `tasks.created`. |

Every other move names nothing: an outcome read from the run or from git (an
error, a conflict, a branch brought up to date), a wait, a start, a sprint's
close (its facts are written after its move), and a person's own move, which
rests on the person and the reason. A named record is written before the move
or with it, never after.

At the merge, the approval is named whether or not the workflow requires
`merge_approved`, by the rule that requirement is judged by
(`merge_requirements.approval_of`): the merge lands the commit its gate
approved. The review and the tests are named only where the guard read them,
so a documentation task's merge, to which no requirement applies, names no
review. A merge that was on record already (the engine stopped before the
move) names that merge, though another run wrote it; one another task's merge
carried names only that. Where no guard's evaluation of the landed commit is on
record (the guard is off, or the engine stopped before it was written) what it
would have named is left out.

## Who can make a move

- **`step`**: the step's own outcome. A declared route; the end of the
  workflow (to no step, the task done); a block for an end no route handles
  (to no step: Unblock starts over); a step run again with its next model;
  the retest of a branch that moved after its approval; the step a task
  starts at. A person's answer at a gate is the gate's outcome: `step`, with
  the person as `actor` (`foreman approve`, `foreman deny`, the dashboard's
  decision and its Send back at a gate). A person's answer to a question is
  the question's: `step`, outcome `answered`, from the step that asked to
  the same step, the person as `actor` (since FOR-294; before, an answer
  left no row).
- **`policy`**: a project setting answered in a person's place. Today that
  is a gate whose policy is `auto` (`merge_approval=auto`,
  `plan_approval=auto`): the move from the gate names the setting and its
  value.
- **`override`**: a person moved the task where no step's outcome led:
  `foreman task block` (and a Block that waited for the step, applied when it
  ends: it names who asked), `foreman task unblock` (starting the workflow
  over, or resuming at a step, or at the route chosen again), `foreman task
  done` (a close by hand), `foreman task cancel`, `foreman task reopen`, and
  the dashboard's Send back of a blocked task (the guidance is its reason).
  A person's move is recorded even when the step stays the same: an unblock
  that starts the workflow over goes from no step to no step, as its block
  left it. `foreman task move` and a merge waiver are overrides too (below).

## A person moves a task, and passes over a check

Since FOR-275 (ADR-0053 decision 2: "a waiver is an override"), a person
moves a task where its outcome did not lead, or past a check that refused,
with one command:

    foreman task move <task> --to <step> --reason TEXT [--pass-over CHECK ...]

and `POST /api/v1/tasks/<id>/move` (`{"to_step", "reason", "pass_over"}`).
It is `MoveMutations.move_task_to_step` (`foreman/mutations/moves.py`):

- **Who may**: the task's responsible person or an owner of the project
  (ADR-0050), signed in; another member and a script's token are refused.
- **What is refused**: a move without a reason; a task that is done,
  cancelled or still in the backlog; a task with a step running or held
  (`task_ids_in_use`: a live lease or a running run); a task waiting for an
  answer to its question (answer it); a step that is not in the task's own
  workflow (the one it started with).
- **Where "no step is running" is checked**: when the task is read, and
  again in the transaction that writes the move
  (`LeaseStore.hold_task_for_change`, `foreman/store/leases.py`). The move
  takes the task's lease there, with the statement an engine takes it with,
  checks that the task is as it read it and that no run of it is running,
  and gives the lease back, all uncommitted until the move's own write
  commits. "As it read it" is the task's status, its step, its stored step
  start and the id of its last transition (`TaskAsRead`): the tasks table
  keeps no version of its rows, and every move of a task writes a
  transition, so a task an engine moved on and let go in between, at the
  same status, is refused too. An engine that took the lease since the read
  refuses the move, and nothing is written; an engine that asks for it
  while the move is written waits for the commit. This is the engine's own
  fence (its writes check the task's lease in their transaction,
  `check_task_fence`), not a second kind of lock.
- **Nothing is written before the hold**: what the checks of a cut-off step
  find (a stored step start, left by a stop, a restart or a lost lease) is
  read before the hold, in memory (`_settle_step_start`), and written after
  it in the move's transaction (`_write_settlement`): its events, the start
  dropped, the frozen files, or the block the checks put the task in
  instead of the move. A change the hold refuses leaves
  the task's row as the other writer left it.
- **The same hold for a done, a cancel, a block and a reopen** (FOR-317):
  each is read, checked and written as a move is
  (`MutationBase._read_for_change` and `_hold_for_change`,
  `foreman/mutations/base.py`). The task the caller read is compared too: one
  whose status, step or step start is another by now is refused, and an edit
  made meanwhile (a title) is kept. So a cancel, a done or a reopen is refused
  while an engine holds the task, also between two of its steps; a block of a
  task under way waits for the step instead (`block_requested`), as before.
  A cancelled task's worktree is removed after the cancel is written, never
  when it is refused. For these, and for those of the next point, a run still
  marked running when no engine is on the project was left by one that died,
  and does not refuse.
- **And for the other changes a person makes of a task** (FOR-327): an
  unblock (also where it leaves the task blocked, with what the checks found
  or what git could not say added to its reason), a delete, accepting a change
  to frozen files, answering a question, accepting, declining and unplanning
  filed work, and each task of a sprint that is deleted. An accept, a decline,
  an unplan and a delete read no git to decide, so they are read, checked and
  written in one transaction. A delete removes the worktree and the keep-refs
  after that transaction. An unblock that only withdraws a Block still waiting
  for the task's step takes no hold: the engine has the task and keeps it.
- **The hold sees a worker's step** (`worker_steps`): a step a worker is
  still running refuses the change, also when the engine that sent it is
  gone and the task's lease with it. A step still waiting for a worker, or
  whose worker's lease ran out, is nobody's once no engine has the task: it
  is cancelled in the change's transaction, so that no worker takes it later,
  a worker that comes back is told to stop, and what a dead engine left never
  keeps a person from the task.
- **What it writes**: the task at the step, queued (`todo`), its block
  cleared, its visit counts and models started over as an unblock starts
  them; and one `override` transition, outcome `move`, naming the person,
  the reason, where the last outcome had led (`led_to_json`) and each check
  passed over (`passed_over_json`); an event `human.task_moved`.
- **To the merge step**, the merge's checks are read as the merge step
  would read them now (`merge_refusals`, `foreman/engine/builtins/completion.py`).
  Each check that refuses must be named with `--pass-over`, or the move is
  refused with each check's name and reason; a name that is not a check,
  or a check that does not refuse, is refused too, and checks are passed
  over only on a move to the merge step. What is passed over is recorded
  with the branch's head, and the merge step reads it there.
- **Past the merge**: whether the move leaves out the merge is read from
  the workflow's graph (`WorkflowDefinition.merges_left_out`), never from a
  step's id: a merge step is left out when the target comes after it (its
  success leads there), the workflow's entry does not reach the target
  without it (a step a step after the merge sends a task back to is still
  before the merge: a move backwards leaves nothing out), and the task
  cannot reach the target from where it is without passing through it. For a task whose merge is not on record,
  each merge left out is recorded as `{"check": "merge", "step": <the merge
  step>}`: the merge was passed over. To the step that ends the workflow
  (`_builtin:mark_done`) the task is closed by hand, as `foreman task done`
  closes one (the same checks of a cut-off step, its `human.task_completed`,
  no merge). To a step after the merge the task runs on, and the mark-done
  step reads the pass-over (`merge_passed_over`,
  `foreman/domain/merge_checks.py`): it ends the task without a merge,
  writing `engine.task_ended_without_merge` with `merge_passed_over` (the
  move, its merge step, the person), and the task's finish is
  `merge_passed_over`. A later move into that merge step spends the
  pass-over.

### The merge's checks, by name

The names are the completion guard's checks (`foreman/domain/merge_checks.py`
`MERGE_CHECKS`, in the order the guard reads them; `foreman task move --help`
lists them):

What passing each over lets through, and no more, is said once, in
`MERGE_CHECKS`; the manual's table (`docs/MANUAL.md`, "Moving a task") and
`foreman task move --help` say the same words, and
`tests/test_override_does_what_it_names.py` compares them. A check passed
over lets the merge past that check alone; every other check is still
read. The proof is three checks (`PROOF_CHECKS`), so that each part of it a
person passes over is named in the ledger: `missing_acceptance_criteria`
(no criteria), `tests_not_run` (the test step never ran) and `proof` (the
rest: tests that failed, or ran on an older commit or with uncommitted
changes, a review's approval of an older commit, criteria no approving review covers yet). Before FOR-300 a
pass-over of `missing_acceptance_criteria` also let through tests that never
ran (FOR-F167): when nothing but the criteria was a failure, the tests not
run were outstanding, and the guard named only the criteria.

A branch whose tests and review are only out of date refuses nothing: the
merge step sends it to be tested and reviewed again, as before. The merge
step does the same when the tests ran with uncommitted changes, but a move
to the merge is then refused by `proof`: a test command that always changes
tracked files is marked every time, and only a pass-over ends that. An
approval of other acceptance criteria than the task has now is the same: sent
back to review at the merge, refused by `criteria_changed` in a move there.
That pass-over also records the digest of the criteria it was given for
(`criteria`), and holds for those alone. With the
completion guard switched off, only `frozen_files_touched` is read.

### A merge waiver is such a move

`foreman waive-merge <task> --type CHECK --reason TEXT` passes over one of
four of the checks (`WAIVER_CHECKS`: `frozen_files_touched`,
`no_code_delta`, `docs_only_impl_task`, `missing_acceptance_criteria`) at
the branch's current commit, and leaves the task where it is: an `override`
transition from its step to the same step, outcome `waive`, with the same
fields as a move. It asks the same authority as a move. The guard reads
every override's pass-overs (`TransitionStore.pass_overs`) by the rule a
waiver had: one holds for the commit it was given at, and for a later one
whose own diff against the default branch is the same (the default branch
moved and was merged in or rebased under it), until it is revoked. A change
of the branch's own content needs a new one.

`foreman revoke-waiver <id>` (the move's id) withdraws what a waiver or a
move passed over: the move stays as it was, and a row of
`override_revocations` says it no longer holds.

The waivers given before FOR-275 were rows of `merge_waivers`. Migration 72
copies each into `transitions` under its own id (outcome `waive`, made by
`override`, the person who approved it as actor, no step: the step was not
recorded), with its end if it had one, and its revocation into
`override_revocations`; a waiver given before still holds. Nothing reads or
writes `merge_waivers` now; the table stays for a later migration to drop.
An engine of the version before still reads and writes it, and a waiver it
gives is not seen by the new code.

The engine putting a task back at the step it is already at (a wait for a
usage window, for resources, a question asked) is no move, and leaves no
row. The answer to the question is one (above).

## One writer

`move_task` (`foreman/domain/transitions.py`) is the one function that
changes the step a task is at. It sets the step on the task in memory and
queues the move on it; `update_task_engine_state`, `write_task_change` and `save_task`
(`foreman/store/tasks.py`) write the step **only** with the moves queued,
and the rows in the same transaction. A task read from the store that moved
nothing leaves the stored step as it is: an older copy of a task never puts
it back where it was. The one write of the step in SQL elsewhere, a
person's Block applied when the step ends (`apply_requested_block`), makes
its move in the same transaction. `tests/test_transitions.py` reads the
source for any other writer.

What a step sets on the task is written with its move, never before it. A
built-in step (the tests, the merge, `done`) sets the task done or blocked
in memory, and the runner writes it with the move out of the step (FOR-289):
an error between the step's result and its move leaves neither on record,
the task still at the step, and recovery runs the step again. Saved first,
it left a finished task with no closing move, which nothing wrote later.
`tests/test_moves_ledger_whole.py` fails a step between the two and checks.

## An interrupted built-in step is finished from its record

A built-in step may change something outside the database (the merge lands a
commit on the default branch; `done` removes the task's worktree), and that
change cannot be in the transaction of the task's closing write. An engine
that stops, a lease that lapses, an error or a cancel can come between the
two. Three rules hold for every built-in step (the first two since FOR-297,
the third since FOR-335):

1. **What a step has done is recognised, and not done again.** It is read
   from the step's record, or from git when the record was never written.
   For the merge step this is one function, `merge_already_landed`
   (`foreman/engine/builtins/merge.py`), asked first where the step decides
   its result, however the task came to be at the step again: the merge
   commit on the default branch's first-parent line whose second parent is
   the head the task branch is at now (`merge_of`, `foreman/repo/git.py`),
   either in the task's merges (its `engine.merge` was written) or, when it
   was not, the commit the merge step made for this task (its subject names
   the task's key). The step then takes its success route with that merge as
   its result: on record, nothing is written again; not on record, its
   `engine.merge` (with `recovered: true`) and its `merge.landed` are
   written now, the person's checkout is brought along and the push made as
   for a merge that just landed. One merge commit, one `engine.merge`, one
   `merge.landed`, one move out of `merge`, whose subject is the branch head
   the merge holds. The match is by the branch head, never by the task
   alone: a branch brought up to date or given commits since has another
   head and is merged, or tested again, as any branch is. Every
   `engine.merge` the step writes names that head (`branch_head`).
   Work another task's merge carried has no merge of its own head. There the
   record is the task's last `engine.merge` with `carried_by`, and
   `carried_merge_on_record` (the same file), asked next, takes it as the
   step's result while git still finds that merge carrying the same commit of
   work (`branch_head`). One recorded before the task was last reopened is of
   its earlier life and is not taken (FOR-F322).
2. **What a step announces or removes follows its closing write.** An
   announcement is written in the transaction of the task's status and move:
   a step's `closing_events` (the `done` step's `task.completed`) are queued
   on the task (`Task.pending_events`) and the store writes them with it, or
   drops them when the write is not made (the task was cancelled); they are
   logged and offered to the notifier only once committed. A gate's
   `workflow.paused` is written the same way, with the task's wait at the
   gate. A removal runs only after the closing write succeeded (the `done`
   step's `after_close`: the worktree and the frozen refs). A removal that
   then fails is recorded (`engine.worktree_remove_failed`), the path stays
   on the task, and the tree is reclaimed as any finished task's is: first
   when a new tree needs room under `max_live_worktrees`
   (`enforce_worktree_limit`), or by `foreman worktree prune`.
3. **What follows a merge is done from the record, each thing once.**
   - A merge's events (`engine.merge`, the checkout brought along, the push)
     are one transaction (`RunRecords.emit_events`): all on record or none.
   - The tasks resting on a document the merge changed are told from the
     stored `engine.merge`, whether this run of the step landed it or found
     it on record. One line per task, path and merge: a line and its event
     are one transaction, one already written is not repeated, and a document
     named or marked read since the merge is not told of it
     (`foreman/engine/document_changes.py`).
   - The notes tied to the findings the task fixed end in the transaction of
     its closing write (`TaskWrites.save(also=...)`). An error there undoes
     the write, and the step runs again.
   - The removal of the worktree cannot be in that transaction. Its event and
     the path the task forgets are one write (`record_worktree_removal`), and
     only while the task still names that path. An engine that stopped before
     the removal, during it or before that write finishes it at the start of
     its next pass with maintenance (`Recovery.finish_done_tasks`). It leaves
     the tree of a task a person closed and one whose removal failed and says so.
   - **A tree that holds work on no branch is kept** (FOR-368), by the `done`
     step, by that start of the engine, by the reclaim under
     `max_live_worktrees` and by `foreman worktree prune`; all remove through
     `WorktreeManager.remove_unless_held`. Such work is a commit the tree's HEAD
     holds that no local branch reaches (made with HEAD detached), or a file
     that is uncommitted and not ignored. A half-removed tree (its `.git` file,
     or the administration folder that file names, is gone) has no HEAD to read:
     its files are compared with the task's branch, and one that differs is such
     work. The task still names the tree, and `engine.worktree_kept` says where
     it is and what it holds, once for the same tree holding the same. Each
     later start and reclaim looks again: once the commits are on a branch and
     the files are gone or committed, the tree is removed.

So a task cancelled while its `done` step works is not announced as completed
and keeps its worktree, and a `done` step run again after an error announces
once. The other built-in steps change nothing outside the database that a
second run would repeat harmfully: the test step runs the tests again on the
same commit and records a second result (the latest is read); a gate answered
by its setting records a second approval of the same commit; a routing step
does nothing. `tests/test_interrupted_builtin_steps.py` and
`tests/test_what_follows_a_merge.py` stop the engine at these moments and
check.

## Kept for good

Nothing deletes a transition or changes one: the table refuses both
(trigger `transitions_kept`). Pruning old runs and events
(`foreman/store/runs.py`, `foreman/engine/retention.py`), deleting a sprint
or a task, leave the rows; a row keeps its run's id when the run is gone.
Events stay as they were: they are the detail, the ledger is what is kept.

A task under way when FOR-272 landed has transitions from then on; its
older moves are not rebuilt.

## Reading it

`foreman task timeline <task> [--json]` and `GET /api/v1/tasks/<id>/timeline`
show each move as the move out of the visit it left, with who made it, the
conditions that held and a step passed over: `docs/guide/a-tasks-timeline.md`.
`foreman task show` no longer lists them (FOR-276). The dashboard does not
show them yet: the views are drawn first (`docs/design/navigation-draft/`).
