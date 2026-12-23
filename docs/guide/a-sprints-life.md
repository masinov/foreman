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

## A sprint that checks its branch: `sprint_checked`

A second shipped workflow (`foreman/data/workflows/sprint_checked.toml`,
ADR-0053 decisions 1 and 5, FOR-280) checks what the tasks merged, and files
the fix. It is not the default: a project chooses it with
`sprint_workflow = "sprint_checked"`, a sprint with `--workflow`.

| Step | Role | What it does |
|---|---|---|
| `tasks` | `_builtin:run_tasks` | As above: runs only what is not finished. |
| `check` | `_builtin:run_tests`, `max_visits = 3` | The project's `test_command` on the default branch's head, in a tree of its own. `success` → `finish`; `failure` → `fix`; past its cap, `capped` → `stuck`. |
| `fix` | `_builtin:create_tasks`, `from_failure = "check"`, `max_tasks = 2` | One fix task from the check's failure; `created` → `tasks`; at its cap it creates nothing, `capped` → `stuck`. |
| `finish` | `_builtin:human_gate`, `policy = "sprint_completion"` | As above. |
| `stuck` | `_builtin:human_gate` | A person: `foreman sprint send-back` (`deny` → `tasks`) or `foreman sprint complete --pass-over check` (`approve` → `close`). |
| `close` | `_builtin:close_sprint` | As above. |

**The check's tree and where it runs.** A command or test step of a sprint's
workflow runs on the default branch's head wherever the project says its tests
(`tests_run_on`, for `_builtin:run_tests`) or steps (`steps_run_on`, for
`_builtin:command`) run (FOR-309, `docs/adr/ADR-0057-sprint-step-on-a-worker.md`).
On the server it runs in a clone of the repository at the default branch's head
(`WorktreeManager.check_tree`, `_sandbox-sprint-<sprint>` under the worktree
root), linked and set up as a review's sandbox is, removed when it ends; never
the integration tree the engine merges in. On a worker the server serves that
commit as a bundle and the worker runs it in a throwaway copy under the
project's `worker_labels` (with no `FOREMAN_TASK_BASE`). Its run has no task
and belongs to the sprint's instance; its `engine.test_run` (or
`engine.command_run`) event is written with its `tests.result` (or
`command.result`) fact, a fact of the sprint. A check step may declare `needs`
resources, holding and renewing them under the sprint's instance (and waiting
in turn when another task or sprint holds them). With no matching worker, the
sprint waits and says what it waits for; a worker lost mid-check retries while
leaving the sprint at its step. A check that cannot run blocks the sprint (a
sprint block, set by `foreman`, with the reason); unblocking it runs the check
again.

**The fix task.** Made from the check's last result: the command, its exit
code, the end of its output, the commit; and the merges onto the default
branch since the check last passed in the sprint (since the sprint started
if it has not), from `task_merges` and git: each merge's task key and
commit. The engine does not say which merge let the defect in
(`introduced_by` is set on a finding by whoever diagnoses it). The task is
`todo` (accepted by the step), `created_by` `foreman`, and its origin
(`task_origins`: the instance, the sprint, the step, its visit, made from
`template` or `failure`, the failed step) is written with it, the
`tasks.created` fact and the move, in one transaction.

**The caps.** A creating step's `max_tasks` (required) counts what it
created in the sprint's instance; a step's `max_visits` counts its entries
since a person last decided (a gate answered by a person, or a person's
override). At either, the step ends `capped` without doing its work, and the
workflow routes that (the loader refuses a creating step that does not route
`capped` and `created`, and a sprint's step with `max_visits` that does not
route `capped`).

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
   needed: the tasks step ends once every task is done or cancelled; a
   check runs; a creating step creates; the decision is answered by the
   setting under `sprint_completion=auto` (the move says `policy`, actor
   `sprint_completion=auto`); the close runs. A step that created tasks
   and brought the sprint back to its tasks lets the pass go on and run
   them. Otherwise the pass stops `sprint_resolved`, with
   `engine.sprint_ready` (naming the gate and its visit) and one attention
   turn per set of finished tasks and per visit of a gate.

A blocked sprint, or workspace, holds all of this, as before (ADR-0043).

## A person's moves

- `foreman sprint complete` answers the decision: the move out of the gate
  is the gate's `approve`, made by `step` and naming the person, with a
  `gate.decision` fact (`person_said`); the close runs at once. Refused
  while a task is not done or cancelled. After a person's decision the
  next planned sprint waits for a person to start it (ADR-0025 amendment).
- When a check of the sprint last failed, `foreman sprint complete` is
  refused unless `--pass-over <step>` names it; then the move out of the
  gate is an `override` naming the person, the note (`--note`) and, in
  `passed_over`, each check with its last result's fact, command, exit code
  and commit.
- `foreman sprint send-back` answers a gate `deny` (to the tasks in the
  shipped workflows), with a `gate.decision` fact; the caps on visits count
  again from it.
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
completed. A checkpoint that commits files waits for a merge that is being
made, and holds the project's merge meanwhile (`docs/guide/resources.md`,
"A project's merge").

## Sound for a sprint

A workflow with a tasks step or a close is a sprint's. It needs no merge
step; it must have a close, and every step must be reached and able to
reach it. Its gates take `sprint_completion` or no policy. It may run a
check (`_builtin:command`, `_builtin:run_tests`) and create tasks
(`_builtin:create_tasks`); only its check steps may declare `needs` resources. An agent's step
is refused in it for now (ADR-0053: not built), as is a task's own step (a
merge, a route, marking a task done). A task's workflow may contain none of
a tasks step, a close or a creating step, and a task, a workflow rule or the
project's `workflow` cannot name a sprint's workflow; `sprint_workflow` and
a sprint cannot name a task's.

## On the dashboard

The sprint's tab Checks and releases (`frontend/src/pages/sprint/SprintWorkflow.jsx`)
draws the pinned workflow with the way the sprint has gone, then its visits and
what a failed check created. It reads `GET /api/v1/sprints/<id>/workflow`. A
planned sprint shows the workflow it would start with. Which merge let a failure
in is not said there: whoever diagnoses it says it on a finding.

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
- `foreman/mutations/sprint_tasks.py`: the creating step, the fix from a
  failure, and which checks are failing (FOR-280).
- `foreman/engine/sprint_checks.py` (`SprintCheckRunner`): a sprint's check,
  handed to `SprintSteps` as `checks` by the engine.
- Migration 76: `task_origins`.
- Migration 77: `leases.instance_id` and `resource_waits.instance_id` (with `resource_waits.task_id` nullable), letting sprint check steps hold and wait for resources (`docs/adr/ADR-0057-sprint-step-on-a-worker.md`).
- Tests: `tests/test_sprint_workflow.py`, `tests/test_sprint_checked.py`, `tests/test_sprint_checks_on_worker.py`, and the sprint's life as before in
  `tests/test_engine_sprints.py`, `tests/test_sprint_checkpoint.py`,
  `tests/test_changelog.py`, `tests/test_copies.py`.
