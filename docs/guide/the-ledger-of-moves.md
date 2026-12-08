# The ledger of moves: what a transition is, and who can make one

Since FOR-272 (ADR-0053 decision 2), every move of a task through its
workflow is one **transition**, a row of the table `transitions` (migration
68), kept for good. Before it, a move was spread over events (the route
taken, `workflow.transition`), the gate decisions and fields on the task;
events are deleted with old runs, so what moved a task, and on what facts,
was not kept.

## What a transition records

| Field | What it is |
|---|---|
| `instance_id` | The task's workflow instance (`workflow_instances`, ADR-0053 decision 1). Empty for a move made before the task's first step pinned one (a task closed or cancelled before it ran). |
| `from_step`, `to_step` | The step the task was at and the step it is at after. Empty means **no step**: before the first step, after the end, or blocked to start the workflow over. |
| `outcome` | What fired it: the step's outcome (`done`, `success`, `approve`, `deny`, `failure`, `ask`, `updated`, `blocked`, ...), `start` for the step a task begins at, or, for a person's move, the action (`block`, `unblock`, `complete`, `cancel`, `reopen`). |
| `made_by` | **Who made it**, one of a closed list the database holds: `step`, `policy`, `override` (below). |
| `actor` | The person, for a gate's answer and an override; the setting and its value for a policy (`merge_approval=auto`). Empty for a step's own outcome. |
| `reason` | For an override: the reason the person gave, or else the action's name. For a gate's answer, the person's note. |
| `subject` | The commit the move is about, on the task branch: for an agent's step, the head it ended on (the run's commit); for a gate, the commit decided on; for the test step, the commit tested; for the merge, the branch head it landed; for the `done` step, and the engine's `start` and block moves, the branch head then (the default branch's head before the branch exists). A person's override names none. |
| `run_id` | The run whose outcome it was. Kept when the run is pruned: there is no reference to `runs`. |
| `visit` | The number of the visit of the step left (`tasks.step_visit_numbers`, never given back nor set back; FOR-F120), not the cap's count. A move written before migration 70 holds the count. |
| `facts_json`, `default_step` | For a route a condition chose (ADR-0041 `when`): the trigger, the facts tried and which held, each fact's value as it was read (a count for `visits:`, else whether it held), what the change facts were read from (the branch head, its merge base, the path groups' patterns, the paths that matched), and the step the default route would have gone to. Empty when no condition chose. |
| `at`, `seq` | When, and the order the ledger lists a task's moves in. |

## Who can make a move

- **`step`**: the step's own outcome. A declared route; the end of the
  workflow (to no step, the task done); a block for an end no route handles
  (to no step: Unblock starts over); a step run again with its next model;
  the retest of a branch that moved after its approval; the step a task
  starts at. A person's answer at a gate is the gate's outcome: `step`, with
  the person as `actor` (`foreman approve`, `foreman deny`, the dashboard's
  decision and its Send back at a gate).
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
  left it.

The engine putting a task back at the step it is already at (a wait for a
usage window, for resources, a question asked) is no move, and leaves no
row.

## One writer

`move_task` (`foreman/domain/transitions.py`) is the one function that
changes the step a task is at. It sets the step on the task in memory and
queues the move on it; `update_task_engine_state` and `save_task`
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

## Kept for good

Nothing deletes a transition or changes one: the table refuses both
(trigger `transitions_kept`). Pruning old runs and events
(`foreman/store/runs.py`, `foreman/engine/retention.py`), deleting a sprint
or a task, leave the rows; a row keeps its run's id when the run is gone.
Events stay as they were: they are the detail, the ledger is what is kept.

A task under way when FOR-272 landed has transitions from then on; its
older moves are not rebuilt.

## Reading it

`foreman task show` lists the moves under **Moves**; `foreman task show
--json` and `GET /api/v1/tasks/<id>` give them in order as `transitions`.
The dashboard does not show them yet: the views are drawn first
(`docs/design/navigation-draft/`).
