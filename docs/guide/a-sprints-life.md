# A sprint's life: its workflow, its tasks, the decision to finish, the close

A sprint runs through a workflow, as a task does (ADR-0053 decision 1,
FOR-279). Before, a sprint's life was written in code (`SprintFlow`,
`foreman/engine/sprints.py`, removed): this topic says what it is now, for a
person running Foreman and for an agent changing it.

## The workflow

The project names the workflow its sprints run through (`sprint_workflow`,
default `sprint_default`); a sprint may name another (`foreman sprint add
--workflow`, or the API's `workflow` before the sprint is activated). It
must be a sprint's workflow: one with a tasks step (`_builtin:run_tasks`)
and a close (`_builtin:close_sprint`).

The shipped `sprint_default` (`foreman/data/workflows/sprint_default.toml`):

| Step | Role | What it does |
|---|---|---|
| `tasks` | `_builtin:run_tasks` | The engine runs the sprint's tasks, each through its own workflow, under `parallel_tasks`, their dependencies and their resources. Ends (`done`) when every task is done or cancelled. |
| `finish` | `_builtin:human_gate`, `policy = "sprint_completion"` | The decision to finish: the setting's under `sprint_completion=auto`, else a person's (`foreman sprint complete`). `deny` goes back to `tasks`. |
| `close` | `_builtin:close_sprint` | The sprint completed, its block lifted, its checkpoint: tag, note, changelog and copies (ADR-0036, ADR-0040). |

With it a sprint behaves as before in everything a person sees: the same
events (`engine.sprint_ready`, `engine.sprint_completed`,
`engine.sprint_started`, `engine.checkpoint`), the same attention turns, the
same commands, the same files written.

## When the workflow is pinned

When the sprint is activated: `foreman sprint activate` (or the dashboard's
Start), or the engine starting the next planned sprint after one the setting
finished. The sprint's workflow instance (`workflow_instances`, `owner_kind`
`sprint`) keeps the definition's text and digest; editing the workflow, or
the project's setting, afterwards does not reach a sprint already active. A
sprint that was active when this landed has no instance: the engine's next
pass gives it one at its first step, and moves it on to the step that
matches its state (the decision, when every task is finished). Its first
move says `adopted` in its reason.

`foreman sprint list` shows each sprint's workflow, how it was chosen and
its step (`step=none: pinned when it is activated` for a planned one); the
sprint's API has the same as `workflow`.

## What the engine does on a pass

1. The active sprint gets its instance if it has none. A sprint waiting at
   a gate whose tasks are no longer all finished (a task was added to it,
   or reopened) goes back to the tasks step it came from: the move is the
   engine's (`step`), outcome `unfinished`, with the unfinished tasks in its
   reason.
2. Tasks run only while the sprint is at a tasks step.
3. When nothing more can start, the sprint moves on where no person is
   needed: the tasks step ends once every task is done or cancelled; the
   decision is answered by the setting under `sprint_completion=auto` (the
   move says `policy`, actor `sprint_completion=auto`); the close runs.
   Otherwise the pass stops `sprint_resolved`, with `engine.sprint_ready`
   and one attention turn per set of finished tasks.

A blocked sprint, or workspace, holds all of this, as before (ADR-0043).

## A person's moves

- `foreman sprint complete` answers the decision: the move out of the gate
  is the gate's `approve`, made by `step` and naming the person, with a
  `gate.decision` fact (`person_said`); the close runs at once. Refused
  while a task is not done or cancelled. After a person's decision the
  next planned sprint waits for a person to start it (ADR-0025 amendment).
- Cancelling an active sprint moves its instance to no step (`override`,
  `cancel`); reopening a finished one moves it back to its first step
  (`override`, `reopen`), with the workflow it pinned.

## What the close records

The close's move (`close` → no step, `success`) is written with the sprint's
completed status. Its checkpoint's `engine.checkpoint` event is written with
its facts, `engine_ran` by `foreman` (`docs/guide/the-ledger-of-facts.md`):
`sprint.tag` (the tag and the commit it points at, and the remote it was
pushed to) and, when the note, the changelog or the copies were committed,
`sprint.commit` (the commit and the paths it wrote). A checkpoint that
fails is `engine.checkpoint_failed`, as before, and the sprint stays
completed.

## Sound for a sprint

A workflow with a tasks step or a close is a sprint's. It needs no merge
step; it must have a close, and every step must be reached and able to
reach it. Its gates take `sprint_completion` or no policy. An agent's step
is refused in it for now (ADR-0053: not built), as is a task's own step (a
merge, the tests, a command, a route, marking a task done). A task's
workflow may contain neither kind, and a task, a workflow rule or the
project's `workflow` cannot name a sprint's workflow; `sprint_workflow` and
a sprint cannot name a task's.

## Where it is

- `foreman/definitions/sprint_workflow.py`: choosing and pinning.
- `foreman/mutations/sprint_workflow.py` (`SprintSteps`): the steps and the
  moves, used by the engine's pass (`engine/orchestrator/passes.py`,
  `places.py`) and by `transition_sprint` (`mutations/sprints.py`).
- `foreman/store/workflow_instances.py`: the sprint's place
  (`sprint_place`, `write_sprint_place`).
- Migration 75: `sprints.named_workflow_id`, `workflow_instances.current_step`
  and `step_visit_numbers`, and the trigger that ends a sprint's instance
  when the sprint is completed or cancelled, whoever writes it (an engine of
  the version before included).
- Tests: `tests/test_sprint_workflow.py`, and the sprint's life as before in
  `tests/test_engine_sprints.py`, `tests/test_sprint_checkpoint.py`,
  `tests/test_changelog.py`, `tests/test_copies.py`.
