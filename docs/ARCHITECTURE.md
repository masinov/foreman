# Architecture

## Status

- Status: integrated pre-release baseline
- Primary source: `docs/specs/engine-design-v3.md`
- UI reference: `docs/design/dashboard-v7/` (ADR-0020)
- ADRs:
  - `docs/adr/ADR-0001-runner-session-backend-contract.md`
  - `docs/adr/ADR-0002-dashboard-data-access-boundary.md`
  - `docs/adr/ADR-0003-web-ui-api-boundary.md`
  - `docs/adr/ADR-0004-dashboard-backend-framework.md`

This document records the active architectural baseline for Foreman as it
exists after reconciling the completed feature branches. It documents the
constraints the code now depends on, the structural debt that is explicitly
being corrected, and the gaps the next sprint is expected to close.

## Product identity

Foreman is an autonomous development engine that:

- stores structured project state in Postgres,
- projects ephemeral runtime context into a gitignored repo path,
- drives delivery through declarative roles and workflows,
- records runs and events for later inspection,
- exposes state through both CLI and dashboard surfaces.

It is not just a wrapper around one coding agent. The wrappers in `scripts/`
remain bootstrap tooling, not the product architecture.

## Core layers

The spec defines four layers that should remain explicit:

1. Agent Runner
2. Role System
3. Workflow Engine
4. Orchestrator

### Package layers (ADR-0032)

The backend is a stack of layers. A module imports only from its own layer
and the layers below it. `.importlinter` states the stack, and CI runs
`lint-imports` to hold it. The contract is exhaustive: a module at the root
of `foreman/` belongs to no layer and fails the check.

| Layer | Package | Spec layer |
|---|---|---|
| entry | `__main__`, `cli/` | |
| HTTP | `api/`: `app`, `routers/` (one module per resource), `schemas`, `context`, `streaming`, `guard` (browser-origin defences), `assets` (the frontend bundle), `runtime` (bind, security posture, the server) | |
| services | `services/`: one service per area (`projects`, `engine`, `sprints`, `tasks`, `backlog`, `findings`, `notes`, `intake`, `proposals`, `decision_gates`, `worktrees`, `definitions`, `workspace`, `ci`) over `base`, put together by `Services`; the reads they use (`task_reads`, `workflow_reads`, `definition_forms`, `access`, `views`); `errors` | |
| manager | `manager/`: `agent` (a manager turn, its session and history), `proposals`, `alone` (what it decides while in charge), `planning`, `digest` | |
| engine | `engine/` | Orchestrator, Workflow Engine |
| changes | `mutations/`: a part per area (`projects`, `tasks`, `gates`, `backlog`, `sprints`, `decision_gates`, `holds`, `findings`, `notes`, `ci`) over `base`, composed into `Mutations`. The only writer of those rows: no surface saves or builds one (`tests/test_layers.py`) | |
| history | `history/`: `RunRecords`, the one writer of runs and events, and the JSON-lines process log | |
| parts | `definitions/`, `repo/`, `notifications/` (`policy`, `destinations`, `notice`, `transport`, `delivery`), `runner/`, `forge/` (`address`, `reading`, `github`: what CI said, read from the forge) | Role System; Agent Runner |
| store | `store/` | |
| domain | `domain/`, `data/` | |

Nothing but `__init__` and `__main__` is at the root of `foreman/`, and the
contract names no exception. Imports are at the top of their module. The
only ones inside a function load something heavy or platform-specific when
that path runs: `uvicorn` (starting the server) and `ctypes` (Linux process
control).

A person's gate decision and the engine's are written by the same two
functions in `mutations/gates.py`: `find_gate_stop` checks the task waits at
a human gate with a way out for the decision, and `record_gate_decision`
writes its run, events and row and moves the task on. The orchestrator calls
them and then runs the next step itself when it can; a person's decision
leaves the task at that step for the engine (ADR-0011).

`frontend/` is the dashboard's browser code (ADR-0020).

### Engine and store layout (sprint 57)

`ForemanOrchestrator` (`foreman/engine/orchestrator.py`) is the entry point: it runs
a project pass, runs one task under a lease, resumes a human gate, and walks a
task through its workflow one step at a time. A pass runs one task at a time:
a task of the active sprint stopped at a human gate holds the queue, and the
pass ends `waiting_for_decision` until it is decided (ADR-0039,
`ProjectPass._task_waiting_for_a_decision`). The step loop reads as its
phases: worktree check, limits, branch refresh, the step itself (human gate,
built-in, or agent), the record of what happened, and the transition.

`orchestrator`, `workflow_runner`, `builtins` and `resident` are packages,
each class put together from a part per concern (ADR-0032). It composes
these parts of `foreman/engine/`, each taking only what it uses:

| Module | What it owns |
|---|---|
| `errors`, `results` | what the engine raises and returns |
| `limits`, `model_selection` | validated settings, ceilings, which model a step runs on |
| `leasing` (`TaskLeases`) | lease tokens, fencing numbers and heartbeats for the tasks in hand; every task write carries the fencing number, and a write under a replaced lease is refused (ADR-0011 amendment) |
| `history.records` (`RunRecords`) | the writer of runs, events and attention turns (below the engine, so `mutations` writes gate decisions through it too) |
| `task_writes` (`TaskWrites`) | writing a task without overwriting an operator |
| `selection` (`TaskSelector`, `choose_tasks`) | directed and autonomous task selection; `choose_tasks` is the pure choice of the tasks that may start in the free places and, for each other, why not (`places_taken`, `depends_on`, `overlaps`, `alone`; ADR-0051, FOR-247), `select_next_task` uses it with one place, `select_for_places` with several (FOR-253) |
| `recovery` (`Recovery`) | orphaned tasks and stale runs after a crash |
| `task_worktrees` (`TaskWorktrees`) | a worktree per task, reclaimed under a cap |
| `branch_sync` | refreshing a task branch and turning conflicts into guidance |
| `prompts` (`PromptBuilder`) | what an agent is told |
| `workflow_runner` (`WorkflowRunner`) | the step loop: checks, the step, the record, the transition |
| `agent_step` (`AgentStepRunner`) | running a role and reading its event stream |
| `signals` (`SignalHandler`) | persisting agent events and applying signals |
| `output_contract` | completion markers, reviewer decisions and a step's record (`read_completion`) |
| `verdict` | whether a reviewer's `review_verdict` record agrees with its decision: only S1 and S2 send work back (ADR-0042) |
| `report_words` | a stored record as sections of a later step's prompt |
| `evidence` (`EvidenceBuilder`) | the facts recorded before a merge (ADR-0018) |
| `gates`, `sprints`, `retention` | gate policy, sprint flow, history pruning |

`ForemanStore` (`foreman/store/`) is one Postgres connection with a part per
aggregate (`projects`, `sprints`, `tasks`, `runs`, `events`, `gates`, `meta`,
`leases`, `commands`, `tokens`, `notifications`) over `base` (connection,
`_write`, migrations) and `rows` (row to model). Every write goes through
`_write` or `retried_on_lock`, so a held database lock is waited out.

The store runs on Postgres only (ADR-0047 §2, FOR-191,
`docs/guide/moving-the-store-to-postgres.md`): it opens a `postgresql://`
address (`--db`, `FOREMAN_DATABASE_URL`, or the one `foreman db setup` wrote to
`~/.config/foreman/database.toml`) through psycopg 3 and refuses anything else.
In `foreman/store/`, `base.py` holds the connection, the write helper, the
writers' lock and the migrations; `postgres.py` is `PostgresConnection` (pooled
psycopg 3 preparing no statement on the server, so a migration run while an
engine is up never leaves it a stale plan; the `NOTIFY` doorbell on commit, cleaning of text Postgres cannot
hold; its loaders return times as UTC ISO 8601 text and JSON as text, which is
how the models hold them); `fragments.py` holds the SQL fragments several
modules share, as plain functions; and `addresses.py` reads and redacts a
`postgresql://` address. SQL is written with `%s` placeholders.
`postgres_migrations.py` is the schema: a baseline at version 46, then numbered
migrations. Only `foreman/store/` imports `psycopg`, and everything else catches
`foreman.store.DATABASE_ERRORS` and reopens a database from `store.location`.
`move_to_postgres.py` (`foreman db migrate-to-postgres`, which moves an install
from before out of its SQLite `.foreman.db`) is the only module that imports
`sqlite3`.

Events are numbered per project (`events.seq`, taken from `projects.event_seq`
under the project row's lock, in the writing transaction), so numbers commit in
order and a reader that goes on from the last number it saw (`list_events_after_number`,
the event cursors) skips none. A committed write rings a `NOTIFY`
doorbell (sent by the connection seam in `postgres.py`); `store.watch_changes()`
(`foreman/store/changes.py`) is what the dashboard's event stream waits on: one
direct listening connection with a slow poll (5 s) as the fallback.
Nothing async in `foreman/api` or `foreman/manager` touches the database itself: it
would run on the dashboard's event loop and hold up every other request. A route that
reads before it answers is a plain `def` (the server runs it on a worker thread) or uses
`run_in_threadpool`. What keeps a store for longer uses a `StoreThread`
(`foreman/store/thread.py`): one store, opened, used and closed on one thread of its
owner's own, so a slow read or a full pool holds up that owner and no other request.
Its owners are a live-update stream (`_StreamReader`, `foreman/api/streaming.py`) and
a turn of the manager chat (`process_message`, `foreman/manager/agent.py`, whose
reading and saving is `_TurnRecord`). One that ends, or is cancelled while a call runs,
or is garbage-collected, leaves the closing to that thread, which then ends; a
manager's turn has it save the reply as it stands first.
`tests/test_async_code_opens_no_store.py` reads the async functions and holds the rule.
A lease row takes its fencing number and its
expiry on the database's clock (`clock_timestamp()`) in one conditional
statement, and a write under a lease holds that lease's row until it commits.
`foreman/store/postgres_container.py` starts the Postgres container the agents'
steps test against (and a review's copy goes in), with Docker or Podman, reached
by a unix socket (the owner's decision of 2026-12-03; `docs/TESTING.md`).


## Source of truth

Foreman's runtime source of truth is Postgres.

A sprint's life is its workflow (ADR-0053 decision 1, FOR-279): the
definition its instance pinned when it was activated, the project's
`sprint_workflow` (shipped: `sprint_default`) or the one the sprint names
(`sprints.named_workflow_id`). `mutations/sprint_workflow.py` `SprintSteps`
runs its steps; `definitions/sprint_workflow.py` chooses and pins the
workflow. The engine's pass adopts an active sprint with no instance
(`SprintSteps.adopt`, at its tasks step), runs tasks only while the sprint
is at a `_builtin:run_tasks` step (`runs_tasks`, in the one-place loop and
in `PlacesPass`), and when nothing more can start moves the sprint on
(`advance`): its tasks step ends once every task is done or cancelled; the
decision to finish (a `_builtin:human_gate` under `sprint_completion`) is
answered by the setting (`policy`) under `auto`, else the pass stops
`sprint_resolved` with `engine.sprint_ready` and one attention turn per set
of finished tasks; the close (`_builtin:close_sprint`) completes the sprint,
lifts its block, makes its checkpoint (`mutations/checkpoint.py`, whose
`engine.checkpoint` event is written with the close's `sprint.tag` and
`sprint.commit` facts) and, where the setting decided, records
`engine.sprint_completed` and starts the next planned sprint (pinning its
workflow) or stops `idle` with a `sprint_resolved` turn. A person's
`transition_sprint(completed)` (`foreman sprint complete`) is the gate's
`approve` (`SprintSteps.answer`), and runs the same close; after a person's
decision the next sprint waits for a person to activate it (ADR-0025
amendment, 2026-11-21). A sprint at a gate whose tasks are no longer all
finished goes back to its tasks step (outcome `unfinished`). The sprint's
place (step and visit numbers) is on its instance
(`workflow_instances.current_step`, `step_visit_numbers`, migration 75),
moved only by `domain/transitions.py` `move_task` and written with its
moves and facts in one transaction, compared with the step it was read at
(`store.write_sprint_place`). A trigger ends a sprint's instance when the
sprint is completed or cancelled, whoever writes it. `SprintFlow` and
`engine/sprints.py` are gone: the close is the one code path that completes
a sprint (`tests/test_engine_sprints.py` guards it).

A sprint's workflow may check the default branch and create tasks (ADR-0053
decisions 1 and 5, FOR-280). A command or test step in it is run by
`engine/sprint_checks.py` `SprintCheckRunner`, handed to `SprintSteps` as
`checks` by the orchestrator (mutations sit below the engine): in a clone at
the default branch's head (`repo/worktrees.py` `WorktreeManager.check_tree`,
provisioned as a review's sandbox, never the integration tree), on the
server, with a run and events of the sprint's instance and its result a fact
of the sprint (`step_facts.facts_of_engine_event` takes a sprint's place). A
check that cannot run sets a sprint block. `_builtin:create_tasks`
(`mutations/sprint_tasks.py` `SprintTaskCreation`) files tasks into the
sprint through `BacklogMutations.file_task` (accepted), from the step's
`[[steps.tasks]]` or one fix from a check's last failing fact with the merges
since it last passed (`task_merges` filtered by git ancestry), and writes
each task's origin (`task_origins`, migration 76), the `tasks.created` fact
and the move in one transaction. Caps: `max_tasks` (required, counted from
`task_origins`) and `max_visits` (counted from the ledger of moves since a
person's decision) end a step `capped`, which the loader requires a route
for. Finishing a sprint whose check last failed is an `override` move with
`passed_over` (`SprintSteps.answer`, `--pass-over`); `SprintSteps.send_back`
is a gate's `deny`. The shipped `sprint_checked` puts these together;
`sprint_default` stays the default.

Primary persisted entities:

- projects
- sprints
- tasks
- runs
- events: each belongs to a run of a task, to a sprint (it started,
  finished, is ready to finish, was tagged) or to the project (a command
  that names no task, a pruning), never pinned to a task it is not about
  (ADR-0037). `RunRecords.emit_event`, `emit_sprint_event` and
  `emit_project_event` write them; a sprint's events are its tasks' and
  its own (`EventStore.list_sprint_events`). A page's read never loads
  a project's whole history: it asks the store for the events it needs
  (`event_task_ids`), which `tests/test_long_history_reads.py` checks by the
  rows read (FOR-356).
- a step's repository facts are recorded when it ends (ADR-0038): git is
  read in `repo/git.py`, shaped in `repo/facts.py`, stored as
  `engine.step_changes` and extra fields of `engine.merge`, read in
  `services/task_reads.py` and drawn by the Activity tab. No git call is
  made when a page is read.
- a merge a person made by hand is recorded as the task's merge
  (`docs/adr/ADR-0049-a-hand-merge-is-the-tasks-merge.md`): `mutations/merges.py`
  checks the commit (on the default branch, holding the branch's head) and
  writes, with the close, the person's gate approval, a merge-step run
  (backend `human`, record `hand_merge`) and its `engine.merge` event (`by`,
  `by_hand`), so the merge triggers and every reader of merges count it.
  `services/task_finish.py` says how a done task finished (`finished`) and who
  did a run a person did (`actor`). A wrong commit is corrected by
  `correct_merge` there (`docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md`):
  the same check, its own event (`human.merge_corrected`) and fact
  (`merge.corrected`), a new `task_merges` row, and the earlier row kept with
  `superseded_by` (migration 81). Whether a merge was recorded since the task
  was last reopened is read by `history/merges.py` from `task_merges.recorded_at`
  (migration 84) and the ledger of moves, never from events retention prunes.
- a task whose work another task's merge already carried (that task merged
  this task's branch into its own and was merged first) finishes at its merge
  step without merging (FOR-F2): `repo/git.py` `carried_by_merge` finds the
  merge on the default branch's first-parent line that brought the branch's
  last commit of its own in, when nothing of the branch is left to merge, and
  `engine/builtins/merge.py` records it as the task's `engine.merge` event
  (`sha` and `carried_by` that commit, `carried_by_subject` its subject). A
  branch with no work of its own, or one fast-forwarded onto the default
  branch, is not carried; the second is recorded by hand. Nor is a branch
  whose carrying merge was reverted since, or one whose only merge is the
  task's own earlier one (a task merged, then opened again): both go on to the
  guards. The event names the branch's own commits and files, not the carrying
  merge's, and the tasks resting on a changed document are not told twice. An
  engine that stops between that event and the step's move finishes the task on
  the recorded event when it runs the step again (`carried_merge_on_record`),
  unless the branch has new work or the task was reopened since.

`docs/STATUS.md`, `docs/sprints/current.md`, `docs/sprints/backlog.md` (the
filed and accepted work, by priority, with keys) and a finished sprint's
archive copy are projections: Foreman writes them from its database
(`foreman/mutations/copies.py`). STATUS and current are written when a sprint
starts, all of them when it finishes (in the checkpoint's commit,
`mutations/checkpoint.py`) and from `foreman copies`, where the project setting
`generate_copies` is on (ADR-0040). The owner's directions are not a
projection: they are files of their own in `docs/directions/`. A merge commit's
message carries the task's key, title and change file's text
(`engine/builtins/merge.py`); `docs/prs/` is retired. The rest of the
committed markdown is still bootstrap memory, which does not relax
implementation quality standards for product code.

## Runtime repo boundary

The runtime repo integration remains intentionally narrow:

- generated `AGENTS.md`
- `docs/adr/`
- gitignored `.foreman/`, which now also holds the per-task worktrees

The engine's write surface on the operator's checkout is deliberately
*ref-only*. It reads the checkout (refs, `AGENTS.md`, `git log`, `git diff`)
and writes the context projection under `context_dir`, but it never runs
`checkout`, `merge`, or `reset` there. Everything with a working tree happens
in a Foreman-owned worktree (ADR-0012).

Per the spec, convention docs such as branching and testing should eventually
be generated or projected rather than treated as the product database.

## Implemented seams

### Store and workflow state

The repository now ships:

- typed models and a currently bootstrap Postgres schema for projects, sprints,
  tasks,
  runs, and events,
- query helpers for project status, sprint board state, run totals, and recent
  event slices,
- store-backed pruning of old `events` rows by project and cutoff while
  preserving blocked and in-progress task history,
- persisted workflow step, carried-output, and human-gate resume state on
  tasks and runs.

### Roles, workflows, and orchestration

Foreman now has:

- shipped `foreman/data/roles/*.toml` and `foreman/data/workflows/*.toml` defaults,
  with a project's own roles and workflows over them: TOML text in the
  `definitions` table, read through `foreman/definitions/layers.py` (ADR-0024);
  `foreman/services/definition_forms.py` turns one into the editor's form fields
  and the fields back into text; an engine holds them in
  `foreman/definitions/current.py` (`EngineDefinitions`): its parts read
  views of them, and a project's are put in whole, with one assignment, never
  cleared and refilled, so a thread reading them during a reload sees the old
  or the new ones (FOR-F61),
- `foreman/runner/model_check.py`: asks the agent program whether it can run a
  model, before a role is saved with it,
- `foreman/manager/planning.py`: the two planning requests to the manager (plan a
  sprint, split a task) and who confirms their proposals (ADR-0022,
  amendment of 2026-11-16),
- prompt rendering with completion and signal conventions,
- a persisted orchestrator loop that can execute the shipped workflow graph,
- end-to-end runtime coverage for the opt-in `development_secure` variant
  through code review, security review, test, and merge,
- built-ins for tests, merge, mark-done, human-gate pause or resume, and
  runtime context projection.
- steps known by their roles and edges, never by their ids (FOR-262): the
  merge step is the one whose role is `_builtin:merge`
  (`WorkflowDefinition.steps_of_role`), the reviews a workflow asks for are
  what its deciding roles declare (`review_kinds` in
  `foreman/definitions/workflows.py`, handed by the runner to the merge guard
  as `review_kinds`), and a task branch is brought up to date before the steps
  a merge conflict goes back to (`WorkflowDefinition.merge_conflict_steps`).
- the ledger of moves (ADR-0053 decision 2, FOR-272): every change of the
  step a task is at is one transition (`domain/transitions.py`,
  `store/transitions.py`, table `transitions`, migration 68: the instance,
  the two steps, the outcome, who made it from the closed list `step`,
  `policy`, `override`, the actor, a reason, the subject commit, the run, the
  visit's number (`Task.step_visit_numbers`, one more each time the engine
  enters a step and never given back, apart from the cap's count
  `step_visit_counts`; migration 70, FOR-F120), the time, and for a route a condition chose the facts that held and
  the default route's step). `move_task` is the one function that changes
  `Task.workflow_current_step`: it queues the move on the task
  (`Task.pending_moves`), and `TaskStore.update_task_engine_state`,
  `write_task_change` and `save_task` write the step only with the queued moves, in the same
  transaction; a task read from the store that moved nothing leaves the
  stored step alone. `HoldStore.apply_requested_block` makes a person's
  Block's move in its own transaction (`tasks.block_requested_by` names
  them). The engine's moves are made where it follows a route
  (`workflow_runner/transitions.py` `_follow_transition`, with `policy` for a
  gate a setting answered), starts or parks a step and blocks
  (`workflow_runner/base.py`); built-in steps no longer clear the step
  themselves, the runner moves the task from them. A person's moves are made
  in `mutations/gates.py` (a gate's answer: `step` with the person),
  `mutations/tasks.py` (block, unblock, complete, cancel, reopen:
  `override`, `MutationBase._move_by_person`) and `mutations/moves.py`
  (FOR-275: `move_task_to_step`, `foreman task move` and
  `POST /api/v1/tasks/<id>/move`, a person's move to a step of the task's
  workflow; and `waive_merge`, a merge waiver, which is an override that
  leaves the task where it is; both by the task's responsible person or an
  owner). An override of these records where the task's last outcome had led
  (`led_to_json`) and each check of the merge passed over, by name, with the
  commit (`passed_over_json`, migration 72; the names are
  `domain/merge_checks.py` `MERGE_CHECKS`). The completion guard
  (`engine/builtins/completion.py` `refused_checks`) reads the checks by
  name and lets one pass that an unrevoked override passed over
  (`TransitionStore.pass_overs`, `override_revocations`); a move to the
  merge step reads them first through `merge_refusals`, handed in by the
  surface since `mutations` is below `engine`. `merge_waivers` is copied
  into the ledger by migration 72 and no longer read or written. `RouteChoice.record()` in
  `history/routes.py` gives a move its facts; `history/subjects.py`
  (`move_subject`, FOR-294) gives every move its subject, the engine's and
  a person's alike: the branch head, else the recorded merge, else
  `NO_COMMIT`. A move names the facts its outcome was read from by id
  (`rested_on`, `rested_on_json`, migration 86, FOR-301): `domain/outcome_facts.py`
  picks them, pure, from what `Transitions._rested_on`
  (`engine/workflow_runner/transitions.py`) and `mutations/sprint_workflow.py` read;
  a person's decision at a gate is named by `mutations/gates.py`, which writes both. The table has no reference to
  tasks, runs or instances and refuses delete and update (trigger
  `transitions_kept`): pruning and deletion leave it. A task's timeline
  reads it (below). `tests/test_transitions.py` guards the one writer by reading
  the source. Guide: `docs/guide/the-ledger-of-moves.md`.
- the ledger of facts (ADR-0053 decision 3, FOR-273): what a step
  established is a fact (`domain/facts.py`, `store/facts.py`, table `facts`,
  migration 69: the instance, the step, the visit, the run, a name from the
  closed registry `REGISTRY`, a value of the entry's shape, who established
  it from `engine_ran`, `engine_saw`, `agent_said`, `person_said`, the actor,
  the subject as `Subject` (a commit, an artefact's digest, a dataset's
  snapshot, a job, or several) and the time). An entry names the levels it
  allows; `make_fact` and `FactStore.write_facts` refuse any other.
  `record_fact` queues a fact on the task (`Task.pending_facts`), as a
  built-in step queues what announces its closing write (`task.completed`,
  a gate's `workflow.paused`) as `Task.pending_events` (FOR-297), and
  `TaskStore.update_task_engine_state`, `write_task_change` and `save_task` write the queued facts
  and events with the task and its moves, in one transaction. A step's facts are
  written with the record of what each records, as the step makes it
  (`engine/step_facts.py` builds them; `RunRecords.emit_event` and
  `complete_run` take them as `facts=` and the store writes them with the
  event or the run, `save_event_with_facts`, `save_run_with_facts`):
  `tests.result` with `engine.test_run` and `merge.landed` with
  `engine.merge` on a built-in step's own run (`is_engine_run`; never from an
  agent's run, and a worker's stream carries only `agent.*`, `signal.*`
  and `command.*` types, not the server's own: `domain/workers.py`
  `refused_worker_event`, FOR-298; a refused batch ends the step, `lost` with
  `EVENTS_REFUSED` in its result, and `runner/worker_steps.py` ends the run
  with the reason instead of sending it again, FOR-375),
  `step.changes` with `engine.step_changes`, the review's with
  `engine.review_recorded`, a developer's report with its run. Nothing waits
  in memory for the step's closing write (FOR-290). What follows a merge (the
  tasks told of a changed document, the notes that end, the worktree removed)
  is done from the record, once, whatever stops the engine (FOR-335; the third
  rule in `docs/guide/the-ledger-of-moves.md`). A
  person's gate decision is queued in `mutations/gates.py`; a hand merge's
  fact is written with its `engine.merge` event by `mutations/merges.py`. A block's start and end are
  derived by the store from the row before and after each task write
  (`block_facts`, under the row's lock), with who acted taken from the moves
  of the same write; `HoldStore.apply_requested_block`,
  `TaskStore.claim_answered_question` and `release_gate_wait` write theirs.
  The table has no reference to tasks, runs or instances and refuses delete
  and update (trigger `facts_kept`). Since FOR-284 (ADR-0053 decision 3),
  ledger-backed merge checks are named requirements in
  `domain/merge_requirements.py` (`REQUIREMENTS`: `tests_passed`,
  `code_review`, `security_review`, `merge_approved`), declared in `requires`
  on a workflow's `_builtin:merge` step (stored workflows without `requires`
  receive the old rules on load from the single function
  `definitions/workflows.py` `legacy_merge_requirements`, which refuses to
  answer without the workflow's roles, written out on save
  by `definitions/layers.py` `save_workflow`). `requires` always names
  `tests_passed`: refused on save and for a task that starts
  (`definitions/workflow_choice.py`), and at the merge of a task already pinned
  to a workflow without it (the guard's `tests_not_required`). A review's
  approval is of the commit and of the acceptance criteria its step was given
  (`domain/judged_criteria.py`; the check `criteria_changed`,
  [docs/adr/ADR-0063-approval-of-criteria.md](adr/ADR-0063-approval-of-criteria.md)). `CompletionGuard`
  (`engine/builtins/completion.py`, naming no workflow, step, or review kind)
  evaluates declared requirements against the ledger (falling back to
  `CompletionEvidence` only for pre-ledger tasks) alongside the four
  non-ledger repository/task checks (`frozen_files_touched`, `no_code_delta`,
  `docs_only_impl_task`, `missing_acceptance_criteria`), and records the result
  as a `merge.guard` fact (`engine/step_facts.py` `facts_of_guard`, written
  with the completed run). A task's timeline reads it (below). Guide:
  `docs/guide/the-ledger-of-facts.md`.
- a task's timeline (ADR-0053, FOR-276): the one reader of the ledger.
  `domain/timeline.py` `build_timeline` makes, from a task's moves, facts,
  revoked overrides and workflow instance, its entries in order of time:
  each visit of a step (keyed by the step and the visit's own number) with
  its run, times and commits, what it was given (`step.given`, its parts
  compared by name with the step's previous visit), the engine's facts
  beside what was said (a review's `review.tests` beside its
  `review.command`), the moves made at the step and the move out (who made
  it, the facts it names as what its outcome was read from, the conditions and
  the default step passed over, the checks passed over); the blocks between visits (`block.started` with its
  `block.ended`); and the moves and facts of no visit. It reads nothing
  pruning removes: `RunStore.runs_on_record` only says who ran each run still
  kept (its role, backend, model and cost) and which runs, prompts and events
  are still kept, to mark the detail that is gone. The steps the routes that
  did not hold lead to are read from the instance's pinned text
  (`definitions/workflows.py` `text_conditional_routes`). It adds
  nothing to the record (FOR-302): a visit is the records of one step and
  number (only rows written before migration 70 was applied, read from
  `schema_migrations`, may be two visits); every run on record is in one
  visit's runs or in `runs_apart` with what it is (the filing, a run
  before the ledger, a run of no visit).
  `ReportService.timeline` (`services/reports.py`) is read by
  `foreman task timeline [--json]` (`cli/tasks/timeline.py`) and
  `GET /api/v1/tasks/<id>/timeline`, through the same `show_actors`, so the
  two give one document; the dashboard's Timeline tab draws it. The history payload (`task show --json`) and
  `GET /api/v1/tasks/<id>` no longer carry `transitions` and `facts`.
  Guide: `docs/guide/a-tasks-timeline.md`.
- what a step was given (ADR-0053 decision 3, FOR-274, FOR-296): an agent
  step's prompt is assembled as named parts (`domain/given.py`
  `AssembledPrompt`, `PromptPart`, `Source`), and its text is made from
  them by one function, `compose`: each part has a place (`template`,
  `field`, `section`, `message`) and the separators are the function's, so
  the same words have the same digest wherever they are placed.
  `PromptBuilder.assemble` (`engine/prompts.py`; `build` is its text) takes
  the template's parts from `definitions/roles.py` `render_prompt_parts`
  and names the records a part came from; `workflow_runner/agent_steps.py`
  adds the sections and messages (notes, earlier answers, the answer, a
  retry's correction, from `domain/guidance.py` `guidance_section` and
  `engine/output_contract.py` `retry_correction`), and
  `write_runtime_context` returns the files it wrote with their digests. A
  `Handover` (`engine/step_given.py`) carries the parts to
  `AgentStepRunner` (`engine/agent_step.py`), which refuses a text the
  parts do not make (`UnaccountedText`: never handed over), adds the
  engine's notes (`postgres_note`, `database_note`) as parts of the prompt
  and of its fallback, and in `_execute_in` writes the run's `step.given`
  fact (`engine_ran`) with the run's kept texts (`runs.prompt_text`,
  `runs.fallback_text`) in one transaction, before the prompt goes to the
  backend or into a worker's queue. A role's template is checked where it
  enters, by the check `compose` makes (`domain/given.py` `placeholders`,
  from `definitions/roles.py` `parse_role`, FOR-298): one with a
  placeholder that cannot be filled is refused when the role is loaded or
  saved, and a step on one stored anyway opens its run and ends as an error
  (`Handover.refused`). What is sent after the hand-over is
  reported back in the run's stream: the server's retry loop's
  `agent.infra_error` says which text the next attempt is sent
  (`next_sends`: the prompt, the fallback, or the message to go on), a
  worker reports the note it adds (`agent.given_part`, `worker/checkouts.py`
  `Checkout.added`, accepted at the route only as a message after the text,
  `domain/given.py` `reported_part`); the server's `SentLog` reads them and,
  when the agent ends, writes `step.sent` (the engine's, an attempt each)
  and `step.added` (the worker's word: level `worker_said`, actor
  `worker:<name>`). Neither changes `runs.prompt_text`. The
  text handed over is unchanged: `tests/test_step_given.py` compares it
  with the text rendered before, for fixed inputs (`tests/prompt_scenarios.py`,
  `tests/data/prompts_before/`), and `tests/test_given_is_what_was_sent.py`
  rebuilds each text from its recorded parts. The history payload and
  `GET /api/v1/tasks/<id>` carry each run's as `given` and `sent`. Which
  text each digest is checked against: `docs/guide/the-ledger-of-facts.md`.
- a task's own workflow (ADR-0053 decision 1, FOR-269): a task's first step
  pins its workflow in a *workflow instance* (`domain/workflow_instances.py`,
  `store/workflow_instances.py`, table `workflow_instances`: owner kind and
  id, project, workflow id, the definition's text and digest, how it was
  chosen, started and ended; no reference to the task, so it outlives it,
  and no delete). `foreman/definitions/task_workflow.py` is the one seam:
  `pin_task_workflow` when a step starts (`Orchestrator._pin_task_workflow`,
  in `_run_leased_task` and a gate decision's resume), `task_workflow` for
  every other reader (the runner's blocks, the selector's backend and
  resource tests, `engine/control.py`, the merge guard's reviews, gate steps
  and caps in `definitions/gate_steps.py`, step-start checks, unblocking,
  gate decisions, the hand merge, the manager's gate card, the task and
  sprint payloads, `task override`). A pinned text is loaded with the
  project's roles of the moment (roles are not pinned) and cached by digest;
  while it is the project's current text the loaded definition is used as
  it is. `WorkflowDefinition`'s text is written from the definition
  (`workflow_text`, `workflow_digest`), so a definition built or changed in
  code has its own. The pass no longer hands the project's workflow to each
  task: `run_project` checks it, and each task resolves its own. A trigger
  on `tasks` (migration 66) ends a task's instance when it is done or
  cancelled, and opens it again when it is reopened, whichever engine wrote
  the status. `tests/test_task_workflow_reads.py` refuses a new read of a
  project's `workflow_id` outside the places that are about the project.
  A run records `role_digest`, the SHA-256 of its role's text
  (`definitions/roles.py` `role_digest`; `RoleDefinition.text`). The task's
  step and visit counts stay on the task for now ("one mechanism in the end").
- choosing a task's workflow (ADR-0053 decision 1, FOR-270): a task may name
  one (`tasks.named_workflow_id`, migration 67; written when the task is
  filed and changed only by `store.set_task_named_workflow`, which refuses
  once the task's instance exists, never by the task's general save), and a
  project's `workflow_rules` setting chooses by type and labels.
  `domain/workflow_rules.py` holds a rule's shape (parsed by
  `ProjectSettings`) and `choose_workflow` (the task's name, else the first
  matching rule, else the project's). `definitions/workflow_choice.py`
  checks a named workflow against the project's definitions and settings
  (`workflow_use_errors`: routes and needs), the rules (`rule_errors`), and
  lists the workflows a project's next tasks may run through
  (`workflows_in_use`: the project's, each rule's, each one a task that has
  not started names) for saving and removing definitions
  (`definitions/layers.py`), for a step `label_needs` names
  (`label_step_errors`, where the settings, the project's workflow or a
  definition is saved) and for removing a resource
  (`mutations/resources.py`), which also reads the pinned workflow of each
  unfinished task that has started, for the steps still ahead of it
  (`started_tasks` in `definitions/task_workflow.py`,
  `started_tasks_needing` in `definitions/needs.py`).
  `definitions/task_workflow.py` makes the
  choice when it creates the instance (`choose_task_workflow`), checks the
  chosen workflow can run, and records `chosen_by` with the rule's position
  and text (`workflow_instances.rule_position`, `rule_text`); the write
  refuses a choice made on a name a person changed meanwhile, and the
  choice is made again. A task with no instance is read through the same
  choice. `foreman task show` and the task's payload say what chose it.
- what a run belongs to (ADR-0053, FOR-278): a run, an event of a run, a
  worker's step and the gateway's count for a step each belong to **a task,
  or a workflow instance a sprint owns**, and to nothing else. Each carries
  `instance_id` (migration 74, a reference to `workflow_instances`): a
  task's row its task's instance, filled in by the store from the task when
  the row names none (`store/workflow_instances.py` `ROW_INSTANCE_SQL`;
  `save_run`, `save_event`, `queue_worker_step`; a gateway count takes its
  step's), none for a row written before the task's instance started or
  before migration 74; a sprint's row its sprint's instance and **no task**.
  `runs.task_id`, `worker_steps.task_id` and `gateway_usage.task_id` may be
  null, with a check that a row has a task or an instance; the events' rule
  is now "an event of a task is of a run, and an event of a run is of a task
  or an instance". A trigger (`rows_belong_to_their_instance`) allows
  exactly that: a row's instance is of its project, a sprint's instance's
  row has no task, a task's row names no other owner's instance. An engine
  of the version before writes rows with a task and no instance, which stay
  valid. The store creates a sprint's instance (`start_workflow_instance`
  with owner kind `sprint`, refused for the backlog or another project's
  sprint; `sprint_workflow_instance`, `get_workflow_instance`), reads runs
  and events by instance (`list_runs`, `list_events`, `list_recent_events`
  with `instance_id`), counts a sprint's own runs with its tasks' in its
  totals (`run_totals(sprint_id=)`, `spend_by_sprint`) and its own runs'
  events in its events (`list_sprint_events`). Retention keeps a sprint's
  runs and events while its instance has not ended, as it keeps a task's
  in progress. The worker protocol carries a step with no task: poll and
  acquire answer `task_id` null and its `instance_id`, its events and its
  end are taken as a task's, the worker keeps its checkout under the
  instance, the gateway counts it by its sprint (`foreman gateway usage`),
  and the gateway counts it by its sprint (`foreman gateway usage`). The
  transitions and facts ledgers already took `owner_kind` `sprint`. Readers
  of one task's runs (its timeline, history, sessions, outcome numbers, the
  sprint's activity list, the wait list) stay the tasks'. A sprint's
  workflow (FOR-279) writes its moves and facts; no step of it runs an
  agent yet. A sprint's check (FOR-280, FOR-309) runs on the server or on a
  worker according to `tests_run_on` (`_builtin:run_tests`) and `steps_run_on`
  (`_builtin:command`), under the project's `worker_labels`, with
  `task_id` null and `instance_id` set on its run, events, worker step, and
  resource holds/waits (migration 77 adds `instance_id` to `leases` and
  `resource_waits`, allowing `resource_waits.task_id` to be null and sharing
  `rows_belong_to_their_instance`; `docs/adr/ADR-0057-sprint-step-on-a-worker.md`).
  `SprintCheckRunner` holds declared `needs` resources via `StepResources.take_for_sprint`
  and `ResourceLeaseHeartbeat`, and `/worker/steps/{id}/holds/{action}` accepts
  command holds for sprint steps as well as tasks.
- a workflow without a merge step (ADR-0053 decision 4, FOR-271):
  `WorkflowDefinition.has_merge_step` (a `_builtin:merge` step, told by its
  role) decides whether `_soundness_errors` applies ADR-0027's rules 4 and 5;
  without one, a workflow is sound when its first three rules hold. The
  mark-done step (`engine/builtins/done.py`) is handed `merges` by the runner
  from the task's running workflow, or asks the task's own workflow through
  `task_workflow` (`CompletionGuard._workflow_has_merge_step`; the careful
  answer, yes, when it cannot be read). Without a merge step it skips the
  merge's guard, marks the task done, removes its worktree, keeps its branch
  and records `engine.task_ended_without_merge` (`domain/hand_merge.py`:
  branch, its commit, the default branch). `services/task_finish.py` reads
  it as `finished.how = "ended_without_merge"` for `foreman task show`
  (through `reports.history`), the task's API and the sprint's board; when
  the task's events were pruned, the pinned instance's text
  (`definitions/workflows.py` `text_has_merge_step`) still says it. The
  outcome numbers count it apart (`TaskCounts.ended_without_merge`), and a
  workflow's description says `merges`, with no merge requirements when it
  is false. No schema change.

### Native runner boundary

ADR-0001 is now the active contract for native backends.

The current runtime supports:

- Claude Code via `stream-json`,
- Codex via `codex app-server` JSON-RPC,
- agy (the Antigravity CLI) via print mode and `stream-json`, its permission
  rules set from the role for each run (`docs/adr/ADR-0055-agy-backend.md`),
- explicit non-retryable backend preflight before `agent.started`,
- normalized event capture into Foreman `events`,
- role-level approval policy and disallowed-tool handling,
- role-level `[agent.env]` injection for Anthropic-compatible endpoints such
  as MiniMax M3 through the existing Claude Code harness,
- persisted `session_id`, `token_count`, `cost_usd`, and `duration_ms`.

#### Agent processes never wait for input (ADR-0040)

- Every agent process, both backends, starts from `agent_environment`
  (`foreman/runner/env.py`), which sets `GIT_EDITOR`, `EDITOR` and `VISUAL` to
  `true`, `GIT_PAGER` and `PAGER` to `cat`, and `GIT_TERMINAL_PROMPT=0`
  (`NON_INTERACTIVE_ENV`). A role's `[agent.env]` wins.
- Every command a Claude Code step runs has `/dev/null` as standard input.
  Left to itself, Claude Code 2.1.331 and 2.1.332 give a plain command
  `/dev/null`, but a command that also holds a heredoc a socket, and a read
  in it waited until the Bash timeout (`BASH_DEFAULT_TIMEOUT_MS`,
  20 minutes). The runs behind the 18-minute stall (FOR-53) were of this
  shape. So the runner sets `CLAUDE_CODE_SHELL_PREFIX` to
  `foreman/data/shell/no-stdin.sh` (`HEADLESS_STEP_ENV`). Claude Code passes
  the prefix the whole command as one argument, and the script runs it with
  `bash -c` (or `zsh -c`, when that is the shell) and `< /dev/null`. A
  heredoc inside the command still feeds its program. Checked live on
  2026-11-25 with Claude Code 2.1.332: the heredoc command's read returned at
  once; quoting, a `cd` carried to the next command and the environment were
  unchanged. The prefix must be one executable path (`bash <script>` is
  refused), so the step stops in preflight when the file is missing or has
  lost its executable bit. A role that sets the variable to an empty string
  runs without it. Codex: not verified. The developer prompt says that
  nothing can be typed in, and that every input must be given explicitly.

#### An agent's `git stash` is refused in a task's tree (FOR-321)

- Git keeps one stash for a repository, not one for each worktree, so with
  several tasks at once one agent's `git stash pop` could take another task's
  uncommitted work (finding FOR-F65). No git setting turns the stash off.
- A runner passes its step's `working_dir` to `agent_environment`. When that
  repository has linked worktrees (`shared_repository`), `stash_guard` puts
  `foreman/data/agent-bin` first on the agent's `PATH` and names the
  repository in `FOREMAN_STASH_GUARD`. The directory holds one program, `git`,
  which refuses the stash commands that write in that repository, says what to
  do instead, and runs the real git for everything else. `git stash list`,
  `show` and `create` work, and so does the stash of any other repository (a
  project's tests make their own). A sandboxed step's clone has a stash of its
  own and is left as it is.
- A login shell may set `PATH` anew from the machine's profile, so `BASH_ENV`
  names `foreman/data/shell/agent-path.sh`, which puts the directory first
  again. A role that sets `BASH_ENV` keeps its own.
- The step stops in preflight when the program is missing or has lost its
  executable bit. The developer's and planner's prompts also say not to use
  the stash.
- It stops a mistake and is not a wall: a command that calls git by its full
  path, through a git alias for `stash`, or on Windows from outside Git Bash,
  reaches the real one. The operator's own shell is untouched, and so is
  Foreman's own use of the stash on a worker.

#### The command line knows it runs inside an agent's step (FOR-320)

- `agent_environment` sets `FOREMAN_AGENT_STEP` last, for every backend, on the
  server and on a worker; a role's `[agent.env]` cannot take it off. A manager
  session does not carry it: it has its own mark and list (ADR-0022).
- With it set, `foreman/cli/parser.py` asks `foreman/cli/agent_step.py` before
  a command runs, whatever the directory. Only `AGENT_STEP_COMMANDS`
  (`resource hold`, `roles`, `workflows`) run; a new command is refused until
  listed. Before, the refusal rested on the directory alone, and
  `cd /tmp && foreman task done ...` reached the live database (finding
  FOR-F155).
- The exception is a database on the step's own test server
  (`FOREMAN_TEST_POSTGRES_URL`), named with `--db` or by the environment, and
  never one on the server `foreman db setup` configured, whatever that variable
  says (`may_be_on_same_server` in `foreman/store/addresses.py`: doubt counts as
  the same server, and an address's `host` and `hostaddr` both count, for each of
  several hosts). A configuration that is there and cannot be read refuses
  every database; a review's sandbox hides the file whole, so there is none to
  read and its copy opens (FOR-F254). `scripts/review_screenshots.py`
  names the copy it serves that way. `service install` is refused with any
  database. The test suite takes the mark off (`tests/conftest.py`).
- The refusal under `.foreman/` stays, for a person's shell in a worktree. With
  an address named, a command there, or in a marked process, opens that database
  and acts as nobody signed in: `foreman/cli/acting.py` does not read the
  sign-in file (FOR-F243).
- The test step carries the mark too, a task's and a sprint's, on the server and
  on a worker: its command runs what an agent wrote
  (`CommandRequest.runs_agent_code`, `foreman/engine/commands.py`; FOR-F253). A
  workflow's command step does not: its command is the project's own and may run
  `foreman` on purpose (decided for the owner, 2026-12-23).
- So does the `worktree_setup_command`, which runs the branch's install scripts
  and build hooks: `WorktreeManager._run_setup_command`
  (`foreman/repo/worktrees.py`) is the only place that runs it, for a task's
  tree, a review's sandbox and a sprint's check tree (FOR-357). No worker runs it.
- So does every git command Foreman runs in a project's repository, on the server
  and on a worker, for the hooks it starts: with `core.hooksPath` naming a tracked
  folder they are the branch's (finding FOR-F348). `run_clean`
  (`foreman/domain/childenv.py`) is the one place that starts them; it also
  takes the database's variables out, a push's included. It marks every command,
  since even `git status` can start a hook, and git ignores the variable. Hooks
  are not turned off, for projects rely on them; the exception is older, a
  worker's commits taken into the task's tree (`foreman/repo/transport.py`). A
  worker's update of its own Foreman checkout (`foreman/worker/selfupdate.py`)
  is not a project's repository and is not marked.
- It stops a mistake and is not a wall: an agent has a shell as the engine's
  user, and can clear the variable.

#### A step's result is a record its role declares (ADR-0041 section 2, ADR-0042)

- A role's TOML may carry `[completion.record]` (a `kind` and `[[...fields]]`,
  each with `type` `text`, `bool`, `text_list` or `records`, and `required`).
  `foreman/definitions/records.py` loads and refuses a malformed declaration,
  writes the agent's instructions (`{record_format}` in the prompt) and checks
  a returned record. A role without it behaves as before; a decision role cannot
  declare one.
- The agent returns the record as a ```` ```foreman-record ```` JSON block in its
  final message. `read_completion` (`foreman/engine/output_contract.py`) reads
  it after the marker check; a missing or malformed record is outcome `error`
  with a detail starting "The step's record is not usable", gets the one
  corrective retry (`record_format`), told that detail word for word (also the
  `refusal` of `engine.output_contract_retry`), then routes as any error. A
  question (`question_format`) or a decision (`decision_format`) that cannot be
  read is told its problem the same way (`refusal_told`); a message with no
  decision line gets one sentence, never the message itself.
- A well-formed record rides on `AgentExecutionResult.record`, is stored in
  `runs.record_json` (migration 30, `Run.record` = `{"kind", "fields"}`) and is
  returned as `record` by `GET /tasks/{id}/runs`.
- The shipped developer declares `developer_report` (ADR-0040's six parts).
  `PromptBuilder.developer_report` gives the code, security, triage and frontier
  reviewers the newest report as sections (`report_words.py`); with no record it
  falls back to the developer's free text. The task page shows it in the
  develop step's details (`pages/task/DeveloperReport.jsx`).

#### A step moves up its role's models after failures of its own work (ADR-0041 amendment of 2026-11-26)

- `[agent] model_ladder` (cheapest first) and `escalate_after` (default 2, at
  least 1) are a role's. `foreman/engine/model_selection.py` picks the model: a
  step pinned in `executor_overrides.models` never moves up; otherwise it starts
  on `ladder_start` (a model name) and sits on each model until
  `Task.step_failures[step][model]` reaches `escalate_after`. `ModelSelection`
  carries `moves_up`, `failures` and `exhausted`.
- `foreman/engine/step_failures.py` says which failures count and words them.
  `Transitions._charge_failure` (`workflow_runner/transitions.py`) counts one
  after a step ends (run ended without a result, review deny or steer, tests
  failed), emits `workflow.step_failed`, and on a move up writes a system run
  "Develop moves up to X: reason" with a `workflow.step_moves_up` event.
  `StepChecks._models_exhausted` blocks the task before the step when its last
  model has failed `escalate_after` times (`workflow.models_exhausted`).
- `tasks.step_failures` (migration 32) holds the counts; an unblock or reopen
  clears them. The visit counts and loop limit stay, for roles with one model.
- Both runners resume a session with the new model (`--resume … --model`,
  `thread/resume` with `model`).

#### Run scope and the sandbox (ADR-0041 section 5, builds on ADR-0023)

- A role's `[agent] write_scope` (`none`, `all` or path patterns, parsed and
  validated by `_write_scope` in `foreman/definitions/roles.py` with
  `check_pattern`; `None` when undeclared) is checked by
  `foreman/history/write_scope.py` after every agent step that ran on the
  branch: `own_commit_changes` (`foreman/repo/git.py`) lists the files of the
  commits from the branch head the step started at (kept on the task as
  `step_start_head`, written right before the step runs and cleared with
  the resume point, with the loose files as `step_start_dirty`) to its head, without commits the
  default branch has and counting a merge commit's own changes only
  (`diff-tree --cc`, then `_without_clean_renames`: a path taken across a
  rename that is the clean three-way merge of its parents' files is dropped); a branch that lost that head, or out-of-scope
  `uncommitted_paths` in the worktree, block the task as well; and
  `paths_outside_scope` matches them with `matches_pattern`. A violation blocks
  the task (`engine.write_scope_violation`), as the branch-leak check does.
- A workflow step's `freeze = true` (`WorkflowStep.freeze`) is applied by
  `foreman/history/frozen.py` (`settle_frozen`) after the same check, from the
  same `own_commit_paths`: the files its commits changed are pinned
  (`foreman/domain/frozen.py`: `Frozen.pins`, each file's content as an object
  name kept by a `refs/foreman/frozen/<task>/<blob>` reference, and the merge
  base, and the git mode). Whether a file is touched is judged by content
  (`foreman/repo/frozen.py`, `judge_files` / `judge_touched`: equal to the pin
  when the default branch did not change the file as far as the branch took it,
  else equal to the clean three-way merge of the pin with that change, mode
  included; the head's content and the worktree's uncommitted content are each
  judged, and the merge judges the commit it lands), whenever asked: by
  `foreman/history/routes.py` for the `frozen_touched` fact, by
  `settle_frozen` after a step, and by the completion guard
  (`foreman/engine/builtins/completion.py`), which the merge step runs whatever
  `completion_guard_enabled` says (`MergeBuiltin._guard_frozen`). `Task.frozen`
  (files, commit, step, pins and the touched files as last read, for naming
  the step) is stored in `tasks.frozen_json` (migration 39) and written by the
  engine, and by `Mutations.accept_frozen` (`foreman task accept-frozen`, the
  API, the task page), which re-pins the touched files at the head the person
  named (`expected_head`), refuses an uncommitted-only touch, and writes the
  frozen record alone through a compare-and-set (`store.replace_frozen`); the
  engine adopts the stored record between steps (`TaskWrites.adopt_operator_changes`),
  and its own save never writes over a record changed since it read it:
  `update_task_engine_state` compares the stored record with `Task.frozen_read`
  in its transaction and writes `Frozen.merged` of the two (FOR-127).
  Reading writes no keep-ref, and `forget_frozen` deletes a task's refs when it
  is done or cancelled. The write-scope check exempts frozen files, committed or
  not. Only a step that sets `freeze` gets `{frozen_changes}`
  (`repo.frozen.frozen_changes_text`).
  `WorkflowDefinition._freeze_errors` and `_frozen_route_errors` refuse a
  freezing step whose later steps (steps before it count, as every unblock
  restarts the workflow) can cover its scope without a `frozen_touched` route,
  a `frozen_touched` route to the merge or past it (or one that reaches the
  merge through built-in steps alone), and one from a step no freezing step
  precedes.
- The checks of a step that was cut off run before its stored start is dropped
  (`foreman/history/step_start.py`, FOR-122); the write-scope and freeze
  modules live in `history` so `mutations` can run them too (ADR-0032).

- The planner (`foreman/data/roles/planner.toml`, workflow
  `development_planned.toml`) produces a record of kind `plan`. The engine
  checks its shape with the generic record reader plus `check_plan`
  (`foreman/engine/plan.py`, called from `output_contract.read_completion`);
  after a `done` planner step `WorkflowRunner` calls `apply_plan` (sets or adds
  to the task's acceptance criteria, an `engine.plan_recorded` event and an
  Activity line). The plan is read back from the run (`latest_plan`), not
  stored on the task: `PromptBuilder` renders it into the `{plan}` placeholder
  and `services/tasks.py` into the task payload's `plan`.
  A plan's length is refused only by `MAX_PLAN_CHARS`, on the whole plan: the
  corrective retry (`plan_too_long`) states both sizes, and a second plan over it
  blocks. `plan_text` shortens only the explanations (`why`) of a long plan.
  `plan_problems` judges the planner's files against what the branch took
  from the default branch: every merge base of the default branch with the
  head before the step and after it (`merge_bases`), never its current head;
  a frozen file the default branch added or changed since its pin's base may
  only be the clean merge (`default_changed_since_pin`, `judge_files` at the
  step's head), accepted, or asked about. It refuses a judging round that
  leaves a touched frozen file undecided (`undecided_touches`: neither
  restored, rewritten in its own commit, nor named in `accept`), and
  `frozen_changes_text` lists every touched path before the diffs, which
  share the room (`_bounded_diffs`). What Unblock does at a step's own cap is
  in `foreman/history/capped.py`, used by the engine (the cap's reason and
  the `touched` list of its `workflow.step_cap` event) and by
  `Mutations.unblock_task` (`past_cap`): it goes past a freezing step only on
  a person's acceptance, after the block, of every file touched at the cap,
  with nothing touched now and, for a planner, a plan applied. `PromptBuilder` tells only
  a role that builds (`builds_on_branch`: runs on the branch, may write, and
  returns no verdict) not to edit the frozen files.
- After a step, the route is chosen once, under the guard for a git error, and
  that choice is passed to `_charge_failure` and `_follow_transition`; it is
  never read a second time. A route a person's unblock chooses
  (`_resume_at_route`) is recorded with `record_route_taken` like the
  engine's. Workflow validation of a `visits:` fact past a step's cap counts
  the role's model ladder (`ladder_room_of`, the engine's `_ladder_visits`).
- The bound on questions in a row (`MAX_ASKS_IN_A_ROW`) restarts at a
  person's unblock; its block reason quotes the last question
  (`asks_exceeded_reason`). Earlier answers in a prompt are bounded
  as a section (`MAX_EARLIER_SECTION_CHARS`): an answer its step has not
  acted on (`pending`) and the latest are always whole, older questions are
  shortened first, then older answers, then the oldest left out, and a resumed session is given only
  carried text its asking prompt did not hold.

- A role's `[agent] run_scope` says where it may run commands: `none` (no
  command; the loader refuses `Bash` in its allowlist), `sandbox`, or `branch`.
  A role that does not set it is `branch`: it works in the task's own worktree,
  as every role did before. Any other value is refused when the role loads.
- A `sandbox` step runs in its own git worktree, made by
  `WorktreeManager.sandbox` (`foreman/repo/worktrees.py`) and used by
  `AgentStepRunner._execute_sandboxed` (`foreman/engine/agent_step.py`):
  - at `<worktree root>/_sandbox-<task key>`, checked out **detached** at the
    commit the task's branch points at when the step starts;
  - linked with `worktree_link_paths` and prepared with
    `worktree_setup_command`, run afresh because the tree is new (a setup
    failure fails the step with the reason before the agent starts);
  - removed when the step ends, whether it succeeded, failed or was killed
    (a `finally`, so a shutdown, an operator command and a lost lease clean up
    too). A tree an engine killed hard left behind is replaced on the next
    sandbox for that task, and `foreman worktree prune` removes it. Sandboxes
    do not count against `max_live_worktrees`.
- The agent's tools and short environment are ADR-0023's: the role's allowlist
  is the whole tool set, and the process gets the short environment plus what
  the project passes through. The shipped `code_reviewer` has `Read`, `Grep`,
  `Glob` and `Bash`, and no `Write`, `Edit` or `NotebookEdit`.
- The step has a shell and runs as the operator, so what it reaches is set by
  the backend's sandbox, not by Foreman's own guard (the environment push guard
  of FOR-75 is gone). `foreman/runner/sandbox.py` turns a `SandboxPolicy`
  (`runner/base.py`: hosts, closed directories, what stays readable inside
  them) into Claude Code's `--settings`: `failIfUnavailable`,
  `allowUnsandboxedCommands = false`, the network allowlist, `denyRead`/
  `allowRead`, `credentials` for the backend's keys, and Read permission rules
  for the Read, Grep and Glob tools. `WorktreeManager.sandbox` builds the
  policy from the project's `sandbox_*` settings.
- The sandbox is its own **clone** of the commit under review (`git clone
  --shared`, remote removed, a marker in its git directory), not a linked
  worktree, so a ref or config written in it cannot reach the repository.
  `Sandbox.check` still compares `refs/heads/<branch>` with the head it had
  when the sandbox opened and **puts it back** if it moved; the step fails
  (`failure_type` `sandbox`). It also runs when the step is killed.
  For a project with `sandbox_database_copy`, `AgentStepRunner._give_database_copy`
  puts a copy of the database in `.review/` (a database and role of its own in a container of Foreman's, reached by a unix socket, its address in `live.url`, dropped when the step ends; `foreman/store/review_copy.py`), with only that
  project's rows (and the server's resources it names) and without tokens,
  notification destinations, the manager's conversations, or workers and their
  resources. A new column that references a table the copy empties is listed in
  `COLUMNS_EMPTIED_IN_A_COPY` or `ROWS_LEFT_OUT_OF_A_COPY`; a test checks it.
  A copy keeps the real repository paths, so it holds a table `copy_mark`, which
  no migration makes and the live database therefore never has. Whatever starts an
  engine or a worker calls `StoreBase.refuse_on_a_copy` first (`DatabaseCopyError`,
  the API's 409 `database_copy`), and `acquire_lease` gives none on a copy.
  Everything else that would reach a real repository from a copy is refused where
  it is written (`domain/on_a_copy.py`,
  `docs/adr/ADR-0066-work-on-a-copy-stays-in-the-copy.md`): one request of the API, or
  one command, is a piece of work; code that writes a folder or starts a program
  calls `refuse_on_a_copy()` first, `run_clean` lets git only read, and the store
  keeps what the piece of work wrote in the copy when it closes, or none of it. The step runs with `--setting-sources
  user` and `disableAllHooks` (the branch's `.claude/settings.json` sets
  nothing), a short temporary directory of its own (`SandboxPolicy.temp_dir`),
  and without the variables of the Claude Code session the engine runs in
  (`runner/env.py`, `is_session_variable`).
- Codex: `runner/codex.py` starts a sandboxed step in `workspace-write` without
  network and approval `never`, a step with no command tool in `read-only` with
  approval `untrusted` and the shell tools off, declines every approval
  request, and checks what the app server says it applied. The role loader
  refuses `run_scope = "sandbox"` on Codex unless the role sets
  `accept_open_reads`.
- agy: `runner/agy.py` cannot keep a step to the sandbox (agy's web search and
  a working copy's hooks run regardless), so the role loader refuses
  `run_scope = "sandbox"`, no tools, and a role without `WebSearch` on agy
  (`docs/adr/ADR-0055-agy-backend.md`).
- Not covered: the developer step (unsandboxed, a separate task).
- **A command, run and recorded, through one seam** (ADR-0053 decision 4).
  `engine/builtins/command.py` (`CommandStep`) is the one implementation of
  `_builtin:command` (the command a step names) and `_builtin:run_tests`
  (the project's `test_command`, with the test report, ADR-0035): what
  differs is a table of names and words (`_Kind`). It enters the place the
  command runs through `engine/commands.py`, an interface of three calls
  (`CommandExecutor`): `start` begins the command or raises
  `CommandNotStarted`, `follow` yields its output, a tick while it is silent
  and one `CommandEnd`, and `cancel` ends it and what it started.
  `ServerCommands` (a process group of its own on the engine's machine) and
  `WorkerCommands` (a worker, in a copy of the commit) are behind it, and
  `run_to_end` is the only caller: it polls for a Stop on each tick and
  cancels when one comes. Before `_builtin:run_tests` runs for a task in a
  workflow that merges, it checks whether the task branch is behind the
  default branch: a clean merge updates the task's own worktree (recording
  `engine.branch_sync` with `step` and `mode: "test_update"`) so server and
  worker test steps alike test the merged commit; a conflict emits
  `engine.merge_conflict`, runs no test, and returns `conflict` to send the
  task back to develop with guidance (FOR-315). In a workflow with no
  `completion:conflict` transition out of that step (`routes_conflict` false),
  a conflict is recorded as `engine.branch_sync_conflict`, naming the missing
  transition, and the tests run on the branch as it is: the merge step meets
  the conflict (FOR-322). `_builtin:merge` keeps its
  own behind-branch check (ADR-0026) for when the default branch moves during
  test, review, or approval. For a task's step, the server computes the single
  merge base of the task's `HEAD` and the project's default branch
  (`task_base_of`), passes it in `FOREMAN_TASK_BASE` (via `AgentRunConfig.env`
  on a worker, needing no worker protocol change), and omits it when there is
  no single base or for a sprint workflow's step. A job on an outside manager
  (ADR-0051 decision 9) fits behind the same three calls; that is not built.
  The step's closing event (`engine.test_run`, `engine.command_run`) is the
  record its fact is written from (`engine/step_facts.py`, `tests.result` and
  `command.result`, carrying `task_base` when given). A step that is entered
  runs its command: no result is read from an earlier run in place of one
  (ADR-0054 decision 5).
- A test result is established once, by the test step (`tests.result`,
  `engine_ran`), and read by the steps after it: the developer is asked for
  the tests its change touches, and the reviewer does not run the whole test
  command again when the evidence says it passed at the branch head
  (`docs/adr/ADR-0054-a-test-result-is-established-once.md`). A pass on a commit
  where the same command had failed is marked beside it (`tests.passed_later`,
  `domain/passed_later.py`), and the tests that changed their answer are filed
  as findings by the engine (`engine/unstable_tests.py`,
  `docs/adr/ADR-0062-a-pass-after-a-failure-is-marked.md`). The `test` checks of
  the task's applied plan are looked up by name in the same reading of the
  reports (`engine/plan_checks.py`; the words are `domain/plan_checks.py`):
  `tests.plan_checks` says how each ended, and one that failed, was skipped or
  is absent fails the step and leaves the merge's `tests_passed` unmet
  (`docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`).
- Before a plan is applied, `engine/workflow_runner/plan_checks_before.py` runs
  its `test` checks on the planner's commit with the project's
  `chosen_tests_command` (`domain/chosen_tests.py` fills it in and refuses an
  unsafe name). `tests.plan_checks_before` says how each ended, and a plan with one
  that did not fail goes back to the planner
  (`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`; the words are
  `domain/plan_checks_before.py`).
- The `code_reviewer` runs on the project's default model and must run tests
  of its own (those the change adds or changes; the whole command only when
  no result is on record for the branch head) and list each under its
  verdict's `tests` with the result
  (`completion.output.approve_needs_tests`, checked in `engine/verdict.py`;
  what counts as a test run is `engine/testing_commands.py`, and an approval
  needs one that passed, or could not run with the reason;
  `docs/adr/ADR-0052-code-reviewer-runs-the-tests.md`). A verdict a guard refuses
  is retried once by `AgentSteps._corrective_retry` with the guard's reason in
  the prompt (`output_contract.with_retry_instruction`, `refusal`); a second
  refusal blocks. Its prompt also says, for changes under
  `frontend/` to build, serve and screenshot with Playwright at 1440 px and
  390 px and compare the screenshots with `docs/design/dashboard-v7/`; and to
  cite what it ran in its verdict.

#### Repository instructions arrive once

`foreman/engine/prompts.py` (`repo_instructions_for_prompt`) pastes `AGENTS.md`
into the prompt only when the backend would not load it. Checked by asking each
backend what its instructions contain, with its tools off, in scratch
repositories (Claude Code 2.1.331):

| repository has | Claude Code loads |
|---|---|
| `AGENTS.md` only | `AGENTS.md` |
| `CLAUDE.md` with `@AGENTS.md` | `AGENTS.md`, once |
| `CLAUDE.md` without the import, and `AGENTS.md` | `CLAUDE.md` only |

Codex reads `AGENTS.md` natively (its documented behaviour; not re-checked
here, see above). agy reads it too (checked live with agy 1.5.27 on
2026-12-15). When not pasted, the prompt says the agent program loads it.
`environment_rules` is still derived from the file's text.

### Several tasks at once: the places of a pass (ADR-0051, FOR-253)

A project whose `parallel_tasks` (cut to the host-level `max_parallel_tasks`)
is above 1 runs its pass in `foreman/engine/orchestrator/places.py`
(`PlacesPass`, a part of `ProjectPass`); with one place the pass is the loop
of `passes.py`, unchanged. The pass is a scheduler in the engine's main
thread: each round it settles the places that ended, reads the engine's
commands for the tasks running (`place_commands`, set by the resident
engine), and fills free places with what `TaskSelector.select_for_places`
returns, leased. A task at a gate, a task whose step waits for a resource or
a spent backend, and one marked under way with no step hold their place; a
paused task, a blocked one and one waiting for an answer do not, and the last
two still count in what conflicts (ADR-0053 decision 6, FOR-268: below). A place is a thread running
`run_task` for one task on an orchestrator of its own (`open_place`): its own
`ForemanStore`, `TaskLeases`, records and writers; the definitions (a
snapshot taken when the place opens, which a later reload does not reach), the
runners, the built-in executor and the holder id are the engine's. The
task's lease is handed to the place (`TaskLeases.hand_over`, with the store's
fence) and back when it ends, so the resident engine settles a Stop, a steer
or a failure (`settle_place_interrupt`, `isolate_place_failure`) under it.
A steer or a shutdown is posted in the place's mailbox, which its step's
command poll raises in the place's thread after ending that task's
processes. A shutdown signal or a lost lock is noted first
(`process.note_shutdown`), so a step whose process it ended raises
`EngineShutdown` instead of failing. Worktree registration and the reclaim
take the repository's lock (`repo/worktrees.py`, `repository_lock`). "Run
next" requests read during the pass (`take_run_request`) take the next free
place. `foreman board` lists every running task (`ReportService.board`,
`running`, `places`). The operator's guide is
`docs/guide/several-tasks-at-once.md`.

### The project is read again for each step (FOR-F174, FOR-331)

A pass fed with tasks does not end, so no part of it may keep the `Project` it
began with. `WorkflowRunner._run_steps` reads it from the store at the top of
each step, `SprintSteps.advance` for each step of a sprint, and the pass before
it chooses a task (`OrchestratorBase._project_now`, in both loops). One step
uses one reading, handed down to everything it calls. When the project changed,
`_project_now` also loads its definitions and checks its workflow again, as at
the start of a pass. A change the pass cannot run with ends it as it would
stop it from starting; with several places, once the running tasks have ended.
An edited role or workflow does not change the project's row, so the engine
compares the stored texts with those its definitions were loaded from
(`stored_texts`, `foreman/definitions/layers.py`; FOR-F263) and loads them
again when they differ: `_project_now` before a task is chosen, with the
workflow check, and `OrchestratorBase.refresh_definitions` before each step of a
task or a sprint. Never during a step: a place has definitions of its own and
reloads them between its task's steps. A task's workflow stays the one it
pinned, loaded with the roles of the moment. Stored definitions that do not load
leave a task under way on those in force, and the pass starts no other, nor
again one that gave its place back to wait for a resource.
Which definitions keep a project from running is one question,
`foreman/definitions/usable.py` (`project_unusable`), asked by the pass's check,
`foreman engine status`, `serve --check` and the dashboard's work status
(`docs/adr/ADR-0059-unusable-definitions-hold-the-project.md`). The pass raises
`DefinitionsUnusableError` inside and ends with the stop reason
`unusable_definitions`, a result and not an error, so the resident engine stays
up. `readable_definitions` (`definitions/layers.py`) reads a set that has broken
texts, for the surfaces that show and correct them; running work reads
`project_definitions`, which raises.
A pass with one place whose project now has more goes on in `_run_in_places`.

### Resident engine and the project engine lock

ADR-0011 is the active contract for engine residency and concurrency.

- `foreman/engine/lock.py` — `EngineLock`, a lease-backed context manager
  (`resource_type="engine"`, `resource_id=<project id>`) that enforces one
  engine per project. Both `foreman run` and `foreman serve` hold it for the
  duration of their work; a second engine is refused with the holder named.
  Renewal runs on a daemon timer thread with its **own** `ForemanStore`
  connection, deliberately independent of agent output.
- `foreman/engine/resident.py` — `ResidentEngine`, the loop: one `run_project` pass per
  iteration, an idle wait on `store.data_version()` or the poll interval,
  per-task failure isolation with a doubling backoff, and a clean SIGTERM stop.
  `serve_project()` composes the lock and the loop; the CLI handler stays thin
  (arguments, exit codes, messages) and the loop is unit-testable without a
  subprocess.
- `foreman/history/logs.py` — JSON-lines process logging on stderr. The resident engine
  has no terminal, so this is its operator surface; the orchestrator mirrors
  every persisted event to the same logger, at the level
  `event_log_level()` assigns its family (narrative at INFO, agent output
  firehose at DEBUG).
- Orchestrator support: `run_project(maintenance=...)` keeps retention pruning
  and crash recovery off idle wakes, `TaskExecutionError` tags a failure with
  its task id, and `block_task_for_error()` parks a task through the existing
  system-run and `engine.attention_needed` path.
- `foreman/domain/service_units.py` and `foreman/cli/service.py` — `foreman
  service install` (Linux only): the dashboard and one engine per project as
  systemd user units (`foreman-dashboard.service`, the template
  `foreman-engine@.service`). The unit text is generated in one place, the
  domain module (text and paths, no I/O); the command writes it and prints
  or runs the `systemctl --user` steps. `KillMode=mixed`: a stop signals
  `foreman serve` alone, which settles its step as `foreman engine shutdown`
  does. Guide: `docs/guide/running-the-server-as-services.md`.

### The engine command table

`engine_commands` (migration 15) is the **only** control channel to a resident
engine. Anything that wants to steer one — the CLI, the dashboard, the intake
API — inserts a row; the engine holding the project lock consumes it. The row
is also the audit trail: who asked, when, and what the engine did about it.

- `foreman/domain/models.py` — the `EngineCommand` dataclass, the command and status
  vocabularies, and `EngineLockView`, a token-free read of the engine lease.
  The view deliberately omits `lease_token`: operator surfaces need to know who
  holds a project, not the secret that would let them release it.
- A `retry` may name a backend (`engine_commands.backend`, migration 58):
  it lifts that backend's wait for its spent usage window, and without one
  every backend's. The resident engine keeps one wait per backend
  (`foreman/engine/resident/base.py`, ADR-0051), asked through the runner's
  `backend_available(backend)` before a step of that backend and through
  the selector's `waits_for_backend(task)`, which reads the backend from the
  role of the task's next step. It publishes its waits in `backend_waits`
  (`BackendWaitStore`, keyed by project and backend, stamped with its
  holder id) for `foreman engine status`; a starting engine clears them.
- `foreman/store/commands.py` and `foreman/store/leases.py` —
  `enqueue_engine_command`, `list_engine_commands`,
  `next_pending_engine_command`, `mark_engine_command`, and `get_engine_lock`.
  The insert's commit rings the `NOTIFY` doorbell, which is what makes an idle
  engine's `data_version()` wait notice a command without polling a table.
- `foreman/domain/errors.py` — `EngineCommandInterrupt`, a `BaseException` so the
  orchestrator's defensive `except Exception` fallbacks cannot turn a
  `shutdown`, a `steer_task` or a user's Stop (`TaskStoppedInterrupt`, its
  subclass) into a failed agent outcome. It lives in `errors.py`
  because the orchestrator must catch it and `foreman/engine/resident.py` imports the
  orchestrator.
- `foreman/engine/orchestrator.py` — the `command_poll` seam, called before every
  workflow step (immediately after the resume point is persisted, so an
  interrupt always leaves a correct resume point) and on every `agent.tick`
  while a runner streams. `_execute_agent_step_guarded` settles an interrupted
  run as `killed` with `gate_type="command"`, reusing the shutdown path.
  `forgive_step_visit()` and `release_task()` are the task-state seams an
  interrupt needs; `record_engine_event()` anchors `engine.command_applied` /
  `engine.command_rejected` (and `engine.task_stopped`) on a system run.
- `foreman/engine/resident.py` — the command state machine: startup rejection of
  commands addressed to an engine that is no longer resident, rejection of
  the retired `pause`, `resume` and `stop_task` (ADR-0043), a drain before
  every pass, and settlement of an interrupt once the stack has unwound. Policy lives here, next to the loop state it changes, rather
  than in the orchestrator.
- `foreman/cli/` — `foreman engine status|shutdown|run-task`, which read the
  lock view and enqueue commands; `foreman pause|resume|block|unblock`
  (`cli/holds.py`) for a user's holds.
- `foreman/engine/control.py` — the read-side derivations every surface needs
  over the lock view and the command log, plus the local `foreman serve`
  bootstrap. It exists so the CLI and the dashboard cannot answer "is an
  engine resident" or "why is this task blocked" differently from the same
  database:
  - `describe_engine()` assembles residency, heartbeat age, lease expiry, the
    task with a running run, and the recent command log (whether the work may
    go on is a user's holds, below, not the engine's state);
  - `blocked_kind()` (`history/blocks.py`) maps a blocked task's
    block record (`domain/blocks.py`, `tasks.block_json`, FOR-267) to the
    kind a person is shown: a `gate`, a `question`, or an `engine` dead
    letter; `resolve_gate_steps()` names the gate steps of a task's
    workflow (the one it started with) and their policies;
  - `spawn_serve()` starts a detached `foreman serve` writing to
    `.foreman/serve.log`, injected as `ServeSpawner` so callers can substitute
    it.

### The dashboard holds no process handles

The dashboard used to spawn `foreman run` and keep the handle in a
module-level dict, so Stop meant killing a process and blocking every
in-progress task — a dead letter the engine never declared. It now steers the
engine the same way every other surface does (ADR-0002 amendment):

- `GET /api/projects/{id}/agent/status` returns the engine view above,
- Run next enqueues `run_task` (refused for a held task), and Start worker
  spawns a worker where none holds the project; neither starts a sprint,
- `GET /api/projects/{id}/engine/commands` exposes the command log, and
  `POST` to it queues a `shutdown` for a resident engine. It refuses with a
  400 sentence when no engine is resident (a `shutdown` queued for nobody
  would be the first thing the next engine read, and it would exit at
  once), and refuses `pause` and `resume`, which are holds now,
- when no engine is resident, Start worker spawns a detached `foreman serve`
  through its injected spawner — the single-machine bootstrap, and the only
  place the dashboard starts an engine. On a copy of the database both
  are refused before anything is queued (FOR-411).

### Holds on the work (ADR-0043)

A user holds the work, not the engine. Pause is soft and belongs to tasks
(four columns of `tasks`: `paused_at`, `paused_by`, `pause_mode`
`finish_step`|`now`, and `block_requested`, which only the hold methods of
`store/holds.py` write); a sprint's or the workspace's Pause is a bulk
action over their unfinished tasks. Block is hard: a task's is its `blocked`
status, a sprint's or the workspace's a row of `holds`. A Stop is a pause
with mode `now`.

- `domain/holds.py` — `task_hold()`, the one answer to "what keeps this task
  from its next step", for the engine, the API and the pages.
- `mutations/holds.py` — Pause, Stop, Resume, Block and Unblock at the three
  levels, audited (task events, sprint events, one project event per project
  for the workspace); a task joining a sprint whose work is all paused joins
  paused; holds are cleared when a task moves, closes or reopens, and when a
  sprint finishes or is cancelled.
- `engine/holds.py` and the orchestrator — the selector skips held tasks (a
  held task does not hold the queue), the step loop parks a held task before
  its next step (built-ins included, so it never merges or becomes done) and
  applies a Block that waited for the step (with several places the scheduler
  applies one only to a task no place is running, FOR-318), the command poll cuts the step
  for a Stop (agent steps every few seconds, test runs every two; a merge is
  never cut), and a blocked sprint or workspace is neither finished nor
  followed by the next sprint.
- `services/holds.py`, `api/routers/holds.py` — the routes under
  `/tasks/{id}`, `/sprints/{id}` and `/workspace`: `pause` (`mode`), `stop`,
  `resume`, and for a sprint or the workspace `block` (`reason`) and
  `unblock`.
- `services/work_status.py` — a sprint's status line (`work`: blocked,
  stopping, pausing, stopped, paused, working, some paused, ready to finish,
  waiting, not started; plus `no_worker`), the same on every page.

### A person's edit of a task (FOR-F260)

An edit is allowed while a step of the task runs, so it does not take the
task's hold. `Mutations.edit_task` and `restamp_document`
(`foreman/mutations/tasks.py`) check the new values first, which may read
git, then read the row again in the transaction that writes, and write only
the columns whose value differs (`TaskStore.write_task_edit`). It is the
counterpart of `update_task_engine_state`, which leaves the columns a person
edits alone (but for the wording of a task an agent picked and named itself):
an edit never writes a column the engine owns. Whether the task has started,
and whether the edit is announced as `human.task_edited`, are judged on that
second read; the event is in the same transaction. Two edits of one field:
the later one stands, except that a list of documents made from one that
changed meanwhile is refused, since it would put old commits back.

### Who writes which columns of a task (FOR-F288)

`TaskStore.save_task` writes the whole row from the object it is given, so a
caller that read the task before its transaction undoes what the engine or a
person stored since. It is for a task being created, or one read again and
held inside the writing transaction (accepting and declining filed work).
`tests/test_no_whole_task_row_saved.py` names its callers and fails on a new
one. Every other writer has a method for its own columns:

- `update_task_engine_state`: the engine, the workflow's state.
- `write_task_change`: a person's block, unblock, cancel, close, reopen, move
  or answer, through `MutationBase._write_change`, after the task's hold in
  the same transaction. The hold compares the status, the step, the step's
  start and the last move, so an edit made since the task was read does not
  refuse the change, and is not undone by it.
- `write_task_edit`: a person's edit (above).
- `write_step_start`: the start of a cut-off step once its range is checked,
  and the frozen files that check changed.
- `clear_task_worktree`: a worktree removed (a cancel, the reclaim, the
  prune), only while the task still names that one.
- `move_tasks_to_sprint`: the sprint and the place in it; with `accept`,
  planning a request accepts it in the same write.

### One worktree per task

`foreman/repo/worktrees.py` is the only module that constructs a working-tree path.
`WorktreeManager` is bound to a project and owns the layout under
`worktree_root` (default `<repo>/.foreman/worktrees`):

- `ensure(task)` — the task's tree, on the task branch, created on the first
  develop visit and reused on every later visit,
- `ensure_integration()` — one shared tree pinned to the default branch, where
  `_builtin:merge` runs its `--no-ff` merge (only for a branch that contains
  the default branch's head; a branch behind it is updated in its own tree and
  sent back to `test` with the outcome `updated`, ADR-0026). When the merge
  brings a change to the project's `adr_dir` (`docs/adr`), it is made with
  `--no-commit` and `foreman/repo/adrs.py` settles the tree first: each
  `new-<slug>.md` gets the next free number, references in documents are
  rewritten, the index is regenerated, and two ADRs with one number refuse the merge
  (`engine.merge_blocked`, reason `duplicate_adr_numbers`); all of it lands in
  the merge commit (ADR-0040). That commit is not tested, so no other file is
  changed in it: code that names `new-<slug>.md` is a `failure`
  (`engine.adr_references`, `foreman/engine/builtins/adr_references.py`) at the
  test step, before the tests run, and again at the merge. Before each use the tree is brought to the
  default branch's head: a commit made to that branch from another checkout
  moves the ref but not the tree's files, and when the index is exactly an
  earlier commit of the branch, `follow_branch_in_checkout` moves the files on
  (ADR-0031) instead of every merge blocking as `dirty_worktree`; anything
  staged that was never committed is left for the preflight to report,
- `remove_unless_held(path, branch)` — what every removal the engine decides on
  goes through (the done step, its completion at the engine's next start, the
  reclaim, the prune): it removes the tree, or returns in words the work on no
  branch it holds (`work_held`), which `history/worktree_kept.py` records as
  `engine.worktree_kept`,
- `remove(task)` / `remove_path(path)` — deletion without that check, refusing
  anything outside the worktree root; a cancel and a delete ask
  `commits_held` first,
- `list()` and `prune_project_worktrees(store, project)` — the operator
  surfaces behind `foreman worktree list|prune` and the dashboard's prune
  control,
- `enforce_worktree_limit(store, project, keep_slug=...)` — the
  `max_live_worktrees` policy.

The split inside the module is deliberate: `WorktreeManager` is filesystem and
git only, while the policy that needs to know what a *task* is
(`prune_project_worktrees`, `enforce_worktree_limit`) lives in store-aware
module functions. Nothing in the manager imports the store.

Two settings shape what a tree contains and how many exist.
`worktree_setup_command` runs once inside each newly created tree to build its
own environment, tracked by a marker in the tree's git admin directory so it
never dirties the tree; without it a tree either borrows the operator's tooling
through `worktree_link_paths` or has none. `max_live_worktrees` caps the number
of task trees, enforced by the orchestrator immediately before it creates one —
clean idle trees are reclaimed oldest-first, and a tree holding uncommitted
work or a commit on no branch, or whose task holds a lease or has a running run
(`ForemanStore.task_ids_in_use`), is never taken, so the cap yields rather than
destroying unmerged state or a tree another task is working in. A tree that is
gone by the time the reclaim looks at it (another task removed its own tree
between the listing and the sort, the uncommitted-work check or the removal) is
skipped: never reclaimed, its task's path left as it is, and never an error;
`WorktreeManager.admin_dir` gives no admin directory for a tree that is not
there rather than running git inside it. A half-removed tree (the folder without
its `.git` file, or without the admin directory that file names) is compared with its task's branch (`work_not_in_ref`) and cleared
when it holds nothing else, by the reclaim or by its own task's `ensure`. A tree
that is there and whose check or removal fails is in `ReclaimOutcome.failed`,
recorded as `engine.worktree_reclaim_failed`, and the next one is tried.

The orchestrator holds one manager per project and resolves a working directory
once per step (`_task_working_dir`), which native runner steps, the built-in
executor, the branch invariants, the refresh-before-develop merge, and the
conflict-recovery merge all consume. `tasks.worktree_path` (migration 16)
persists the path so a restarted engine, the CLI, and the dashboard agree on
where a paused task's work lives.

Lifetime is tied to task state, not to a run: a worktree survives human gates,
quota pauses, review rounds, and engine restarts, and is removed by
`_builtin:mark_done` (once the task's done status and closing move are
written, never before: FOR-297), by cancel and delete, and by `foreman
worktree prune`.

The boundary is enforced at run start: `run_project` calls `preflight()` before
leasing any task, so a repository whose worktree root is not ignored, or whose
git predates `git worktree`, fails with one clear message instead of a
half-executed task. See ADR-0012.

### Intake: the third door into the engine

The CLI and the dashboard both assume a person and a sprint.
`POST /api/projects/{id}/intake` is the door for everything else — an incident
tracker, a chat bot, a CI job (ADR-0013).

- `foreman/domain/api_tokens.py` — the only module that mints or hashes a token
  secret, plus the scope vocabulary. Secrets are `fmn_` + 32 random bytes;
  only their SHA-256 is persisted, so the store, the CLI, and the HTTP layer
  share one definition of what a token is and none of them can leak one.
- `api_tokens` (migration 17) — named, per-project, revocable credentials with
  a scope list and a unique index on `token_hash`. `ForemanStore` gains
  `create_api_token` (the one place a secret is returned), `find_api_token`
  (hash lookup, bumps `last_used_at`, invisible to revoked rows),
  `list_api_tokens`, and `revoke_api_token`.
- `tasks.source_system` / `source_ref` / `source_url` / `reporter`
  (migration 17) — where machine-filed work came from, indexed on
  `(project_id, source_system, source_ref)`, which is the idempotency lookup.
- `IntakeService.authenticate_intake` and `intake_task`
  (`foreman/services/intake.py`): the service owns both the auth outcome and
  the filing. Auth raises `UnauthenticatedError` (401) or `ForbiddenError`
  (403) so the transport maps status codes instead of deciding them.
- `foreman/api/` — the route, and the middleware rule that
  keeps the two credentials apart: a person's session is not accepted on
  intake, and a project API token is refused on every other `/api` route.
- `foreman/cli/` — `foreman token create|list|revoke`.

Two shapes are worth preserving. **Intake is idempotent on the caller's own
key** `(project, source.system, source.external_ref)`, because the caller is
what retries; Foreman-generated keys would force callers to store Foreman
state. Work filed without a sprint goes to the project's **backlog**
(ADR-0021, which replaced the standing intake queue sprint of ADR-0013).

### People and sign-in (ADR-0050, ADR-0047 section 3)

A person signs in with a login and a password; every dashboard route needs
their session. `docs/guide/signing-in.md` is the operator's page.

- `foreman/domain/people.py`: `Person`, `Session`, `PasswordLink`, what a
  login and a password must be, the Argon2id hash (the only module that
  imports `argon2`), and the secrets of sessions and links, of which only a
  SHA-256 is kept.
- `foreman/store/people.py` (`PeopleStore`, schema version 49): the tables
  `people`, `sessions`, `password_links`. An agent session's database login
  cannot read them (`store/session_login.py`), and a review's copy leaves
  them empty (`store/review_copy.py`).
- `foreman/mutations/people.py`: the rules, shared by the CLI and the API. A
  login is unique; a password is set only through a one-time link; the server
  always has an administrator who can sign in; a disabled person's sessions
  end; sign-in refuses with one sentence and waits after ten wrong passwords.
- `foreman/services/people.py`: payloads (never a hash) and the services'
  errors. `require_administrator` guards the accounts.
- `foreman/api/sessions.py`: the cookie (`__Host-foreman-session`, `HttpOnly`,
  `Secure`; over plain http to a loopback host name, and only there,
  `foreman-session` without the prefix, which a browser refuses over http)
  and the CSRF header. `foreman/api/app.py`'s `require_session`
  decides which credential opens which route: a session everywhere, a project
  API token on intake only, nothing on signing in and the one-time link. It
  puts the person on `request.state.person`; a route reads it with
  `signed_in_person`.
- `foreman/api/routers/auth.py`: `/auth/sign-in`, `/auth/sign-out`,
  `/auth/password-links/{secret}`, `/session`, `/people...`.
- `foreman/cli/users.py`: `foreman user add|list|reset|disable|enable|administrator`,
  on the server's machine, with no sign-in.

### Who a record names (ADR-0050 section 4)

- `foreman/domain/actors.py`: the forms (`person:<id>`, `agent:<role>`,
  `engine`, `token:<id>`).
- **One source for the dashboard:** `Service._actor` (`services/base.py`) is
  the signed-in person, and only without one what the request says.
  `_mutations`, `_requester` and every service that names who acted use it,
  so `Mutations.actor` is the person for every audit event and every
  `created_by`, `decided_by`, `paused_by` a mutation writes. Intake writes
  `token:<id>`.
- **One place that shows names:** `services/actors.py`'s `show_actors`
  rewrites `person:<id>` to the login and `token:<id>` to `api:<name>` in a
  payload on its way out: `ApiContext.with_api` and `with_store`, the event
  streams, and the CLI's `read_or_print`. Nothing else resolves a name.
- `Mutations(on_behalf_of=...)` puts the person an agent or the manager acts
  for in an audit event's payload. The manager's proposals carry it in
  `proposals.on_behalf_of`, read from who wrote the turn they answer
  (`meta_turns.actor`, schema version 51). What an agent's step files or
  reports names its task's responsible person (schema version 53).

### The command line's sign-in and a person's tokens (ADR-0050 section 5, ADR-0047 section 3)

- `personal_tokens` and `device_codes` (schema version 52, `store/people.py`):
  a token is `fmp_...`, kept as a SHA-256, of kind `personal` (a script's,
  with an expiry) or `cli` (the command line's sign-in, lasting from its last
  use). Neither table is readable by an agent session's login or carried in
  a review's copy.
- `mutations/people.py`: `create_personal_token`, `revoke_personal_token`,
  `holder_of_token`; the device code of RFC 8628 as `start_device_sign_in`,
  `answer_device` (a signed-in person approves or refuses the short code) and
  `exchange_device_code` (the command line's poll: `DevicePending` until
  then, one token per code).
- `api/app.py`'s `require_session` takes `Authorization: Bearer fmp_...` in
  place of a session and asks it for no CSRF header. `ACTING_BY_SCRIPT` marks
  a `personal` token's request: `Services(by_script=True)` makes
  `Mutations(decides_gates=False)`, and `authorize_gate_decision`,
  `waive_merge`, `move_task_to_step` and `resolve_decision_gate` refuse. `person_in_a_browser`
  guards what a token never does (making a token, approving a device code).
- `cli/session.py`: `foreman login|logout|whoami` over HTTP;
  `domain/credentials.py` keeps the sign-in (`credentials.toml`, `0600`).
- `cli/remote.py` (FOR-198, ADR-0047 §2): `resolve_api_client(args)` selects
  `/api/v1` HTTP mode (`ApiClient` over `worker/http.py`'s `call_server`) when
  signed in (`credentials.toml` or `FOREMAN_TOKEN`) and no explicit database
  address (`--db`, `FOREMAN_DATABASE_URL`, `FOREMAN_DB`) is passed, never
  inside a turn of the manager's chat or a `.foreman/` worktree. A terminal
  marked as the manager's session sends the header that says so, and the
  server takes nothing from it but reading and proposing (`api/app.py`). `cli/common.py`'s
  `read_or_print(..., api_read=...)` and each CLI module route user-facing
  commands over HTTP with no database address; `api/routers/reports.py` serves
  `ReportService` reports (visibility-filtered in `ReportService.projects` and
  `ReportService.status`), and `services/visibility.py`'s `resolve_task_ref`
  lets API task routes resolve task keys (`FOR-56`) within the caller's visible
  projects.
- `cli/acting.py`: `acting_person(store)` is the person the sign-in file's
  token names, looked up on a connection of its own, and never inside a
  manager's session; `cli_mutations` passes them to `Mutations`, so the
  permission table holds at the terminal. `acting_name` is what CLI records
  name. With no sign-in both fall back to the server's own (no person, the
  operating system user).

### Owners and members (ADR-0050 section 2)

Who may see and change a project is decided in two places, and nowhere else:

- **`foreman/mutations/authority.py`: who may make a change.** `REQUIRED`
  names, for every operation of `Mutations`, what its person must be
  (`anyone`, `member`, `owner`, `administrator`). `guarded` wraps each
  operation with the check, reading the project from the operation's first
  argument (a project, or a task, sprint or finding of one). A test holds
  that no operation is missing from the table. `Mutations(person=...)` is the
  signed-in person; without one the change is the server's own (the engine, a
  policy, intake, a terminal with no sign-in) and nothing is checked.
  A refusal is `NotAllowed`, which is not a `MutationError`: it passes through
  the services unchanged and the API answers 403 `not_permitted`. What the
  table cannot say is checked inside the operation (`authorize_gate_decision`:
  approving a merge is its task's responsible person's or an owner's;
  `set_responsible`: naming a person is an owner's) or with `authority.require` (tokens and channels in
  `services/access.py`, roles and workflows in `services/definitions.py`).
- **`foreman/services/visibility.py`: who may see a project.** Every router
  is mounted with `ApiContext.require_visible`, which finds the project a
  path names (`SCOPES`: a project, task, sprint, run, proposal, gate, token
  or channel id) and answers "not found" when the reader is not one of its
  people. A test holds that every route's path is known there, or is listed
  as about no one project. Those list only the reader's projects
  (`services/base.py`'s `visible_projects`: the project list, the workspace,
  what waits for a person, the activity, the machines' steps, the spend, tokens,
  channels).

The rest: `project_members` (schema version 50, `store/people.py`);
`mutations/members.py` (adding, changing, removing; the last owner stays);
`services/members.py` and `/projects/{id}/members`; `foreman member`
(`cli/members.py`). The request's person reaches the services through
`api/context.py`'s `ACTING_PERSON`, set by `require_session`, so
`ctx.with_api` builds `Services(store, person=...)`. Project payloads carry
`your_role`.

### A task's responsible person (ADR-0050 section 3)

`tasks.responsible_id` is a person or nothing, and nothing is the project's
owners. It is written when the task's row is made and changed only by
`Mutations.set_responsible` (`ForemanStore.set_task_responsible`): `save_task`
leaves it alone on an update, as it leaves a pause, so a task the engine read
earlier cannot undo a change. `MutationBase._responsible_for_new` decides it
for a new task (`THE_FILER`, the default, is the signed-in person or the
person acted for; `None` is nobody; an id must be a person of the project),
and `_inherited_responsible` for work that comes from a task. The engine
builds an agent's `Mutations` with `on_behalf_of` set to it. A review's copy
of the database carries no people, so it leaves the column empty
(`COLUMNS_EMPTIED_IN_A_COPY`).

### Resources (ADR-0051 decision 9)

One registry of what tasks share (`docs/guide/resources.md`), at the server,
a project or a worker, with who decides its use (nobody, Foreman with a
number of holders, a manager outside).

- **`foreman/domain/resources.py`** names the places, who decides, the
  lease type of a hold (`resource`) and checks names, numbers and secret
  references (a scheme and a place, never a value).
- **`foreman/store/resources.py` (`ResourceStore`)** is the tables
  `resources` and `project_resources` (schema version 60), and reads the
  holders from `leases` (active and not expired). Revoking a worker deletes
  its resources in the same transaction.
- **`foreman/mutations/resources.py`** holds who may change what, as
  functions of the store like `mutations.workers`: the server's and a
  worker's are host-level (ADR-0017), a project's are its owners'; a project
  names the server's it uses and cannot remove one.
- **`foreman/services/resources.py`** is the one read: `foreman resource
  list|show` and `GET /resources`, `GET /projects/{id}/resources[/{name}]`
  (`foreman/api/routers/resources.py`, reads only). Read for one project, it
  names no other project, and adds the resources of the workers that may serve
  it (`definitions/needs.usable_resources`, what its steps may name) and the
  caps on a backend's steps. Each resource has who holds it and who waits, and
  for a project `waited_this_sprint`: the time and number of that project's own
  waits in the active sprint (`ResourceStore.resources_waited`, which reads
  `resource_waits` by when each wait was asked; FOR-353).
- **Who made it and how to remove it (FOR-366).** A resource keeps the task
  that made it (`MakingTask`: id, key and project, with no foreign key, so a
  deleted task leaves the record whole) or the actor (`made_by`), and
  `remove_how`, a text no code runs (migration 82, columns only).
  `mutations/resources.py` (`add_resource`, `change_resource`) writes them,
  with who changed the record last; `foreman/domain/written_secrets.py` holds
  the one rule for a secret's reference, which `--secret-ref` and the removal's
  text both follow. `resources_made_by_task` is a task's own list. A review's
  copy of the database does not carry another project's task named there
  (`store/review_copy.py`).
- **What an agent reports it made (FOR-367,
  `docs/adr/ADR-0061-agents-report-resources.md`).** `foreman/runner/signals.py`
  reads `signal.resource` for every backend and on a worker; `clean_report`
  (`domain/resources.py`) checks it there, and again in `engine/signals.py`
  before its event is kept, so a refused one leaves its reason and no value.
  `mutations/resources.py` (`report_resource`) records it at the project with
  `reported_by` set, under the task's fence, with its digest in
  `agent_resource_reports` (migration 83), which outlives the resource.
  `Resource.waits_confirmation` holds until `confirm_resource`, or a
  `change_resource`, by an owner; `usable_resources` leaves such a resource
  out, so no step's `needs` and no command's hold may name it.
- **A step's resources (FOR-249).** A workflow step's `needs` (and the
  project's `label_needs`) are read by `foreman/definitions/needs.py`: the
  names a project may use (its own, the server's it uses, its workers'),
  checked where a workflow is loaded for a project (the engine's
  `_load_workflow_for_project`, `save_workflow`, `change_project`, `foreman
  init`, and a resource's removal or `use --off`), and turned into the sets
  of resources that would do for a task's step (`plans_for_step`; one per
  worker where a worker's resource is named). `foreman/engine/step_resources.py`
  (`StepResources`) takes them before the step is counted
  (`ForemanStore.take_resources`: one transaction that locks the resources'
  rows in id order, counts the active leases and the waits asked before, and
  inserts one lease per resource or keeps the step's wait), and the workflow
  runner gives them back when the step ends and in a `finally` around the
  task's steps. The task's heartbeat renews them (`TaskLeases.hold_resources`).
  A step that cannot take them parks at its step; its open wait
  (`resource_waits`, schema version 61) keeps its place in the task choice
  (`waits_for_resources`), which asks again at every pass. A worker's step
  is pinned to the worker whose resource the task holds
  (`worker_held_by_task`). Leases of `resource_type = 'resource'` carry
  `task_id` and `run_id`, and are the one kind with more than one active
  lease a resource (the unique index excludes them).
- **A project's merge (FOR-251, ADR-0051 decision 4).** Every project has
  one resource of its own that nobody adds, `merge`, of one holder, with a
  fixed id (`merge_resource_id`): `save_project` makes it with the project
  and migration 62 gave one to every project before. `task_step_needs` adds
  it to the needs of a `_builtin:merge` step, so the step resources above
  hold it from the merge's preflight to its landed commit and a second merge
  waits at its step in the order it asked. `MergeStep._merge` checks, when
  it starts and just before git lands, that no other task holds it
  (`merge_held_by_another`); a hold that lapsed meanwhile is a lost lease.
  The other writer of the integration worktree, `mutations/checkpoint.py`
  (a sprint's note, changelog and copies), holds it for each commit through
  `merge_held` (`mutations/merge_hold.py`, FOR-258). Its owner is the
  writing, not a task: `sprint_writer_id` stands in the lease's and the
  wait's `task_id`, and `sprint_of_writer` gives the sprint, which the
  surfaces name. It is not the sprint's workflow instance, whose holds a
  second take would end.
  `foreman/mutations/resources.py` refuses a resource elsewhere named
  `merge`, and the project's removal.
- **A backend's steps at once (FOR-254, ADR-0051 decision 6).** The
  host-level `max_parallel_steps` of a backend is the server's resource
  `steps.<backend>` with a fixed id (`backend_steps_resource_id`), set by
  `set_max_parallel_steps` in `foreman/mutations/resources.py` (`foreman
  resource max-parallel-steps`); unlimited is no such resource. The
  workflow runner passes an agent step's backend (`step_backend`, its
  role's) to `StepResources.take`, and the pass to `still_waits`;
  `plans_for_step` adds the cap to every plan of such a step, so it is
  taken with the step's other resources and a step over it waits in its
  place. A command's hold does not count the cap as a resource its task
  holds (`refused_holding`): it is only taken at a step's start.
- **A command's hold (FOR-250, R3).** `foreman resource hold NAME --
  COMMAND` (`foreman/cli/resource_hold.py`) runs inside an agent's step and
  has no database (FOR-101): it asks a loopback broker
  (`foreman/runner/hold_broker.py`) that the process running the agent opens
  for the step's length and names in the agent's environment
  (`FOREMAN_HOLD_URL`, `FOREMAN_HOLD_TOKEN`, a secret of its own). In the
  engine (`AgentStepRunner.execute_native`) the broker answers from the
  database through `foreman/engine/command_holds.py` (`EngineHoldBackend`,
  a store of its own); on a worker (`Worker._run_harness`) it passes each
  call to the server's `POST /worker/steps/{id}/holds/{action}` with the
  step's credential, which answers through the same module. The agent never
  holds the step's credential. `CommandHolds` resolves the name as a step's
  needs are resolved (a worker's resource only on that worker), and takes it
  with `ForemanStore.take_resources(kind="command")`: the step's own holds
  stay, the wait is the task's command wait (`resource_waits.kind`), and a
  task that holds another resource and could not take this one is refused
  (`refused_holding`) rather than left to wait. The lease
  (`leases.hold_kind = 'command'`) has a `limit_at` its renewals never pass
  (`renew_command_hold`); the command ends its process group at the limit
  and gives the hold back. A step's end (`StepResources.give_back`) and the
  broker's close give back what a command left. Schema version 63.

### Workers (ADR-0047 section 4)

An agent's step can run on a worker: a program that connects out to the
server's API, takes the step and starts the harness on its own machine
(`docs/guide/workers.md`).

- **`foreman/runner/worker_steps.py` (`WorkerStepRunner`)** is the server's
  side, and an `AgentRunner` like `ClaudeCodeRunner`: `AgentStepRunner`
  uses it instead of the backend's own runner when the project's
  `steps_run_on` is `worker`. It queues a row of `worker_steps`, yields the
  rows of `worker_step_events` as they arrive, ticks while it waits, raises
  the failure the worker reported (`runner/wire.py`) so `run_with_retry`
  decides, declares a step lost when its lease lapses (raising
  `WorkerLostError`, an infrastructure failure, for the engine's agent steps,
  so the step is queued again; the lease's length is the project's
  `worker_step_lease_seconds`), and on any exit
  (`finally`) cancels a step still open and empties what it ran with.
- **`foreman/mutations/workers.py`** holds the protocol's rules as functions
  of the store: enrolling once, which step a worker is offered (labels,
  projects, the task's own worker), the lease and its fencing number,
  numbered events kept once, finishing. `foreman/store/workers.py` is the
  tables (schema version 54); each change of a step's state is one `UPDATE`
  that names the state and fencing number it expects.
- **`foreman/api/routers/workers.py`** is the protocol over HTTP. The
  middleware lets a worker's secrets (`fme_`, `fmw_`, `fms_`) reach
  `/worker/...` and nothing else, and no session reach those routes.
- **The model gateway (ADR-0047 section 7).** `foreman/domain/gateway.py`
  names the providers and the routes of each that are relayed, where the
  server's key is read from (`gateway.toml` or the environment, at each
  request), what a harness is started with to use the gateway, and
  `UsageMeter`, which reads an answer's tokens while it passes.
  `foreman/api/routers/gateway.py` is the relay: it takes the gateway
  credential (`fmg_`) of a running step, sends the request on with the
  server's key through one shared `httpx` client, streams the answer back
  unchanged and adds its tokens to `gateway_usage` (schema version 55). The
  middleware lets that credential reach `/gateway/<provider>/...` and nothing
  else. The worker (`Worker.through_gateway`) sets the harness's base URL and
  credential and names the host variables to withhold
  (`AgentRunConfig.withheld_host_env`); `WorkerStepRunner` takes model keys
  out of what it queues.
- **A command on a worker.** `foreman/runner/command.py` (`CommandRunner`) is
  the `command` backend: an `AgentRunner` whose "prompt" is a command line,
  so a command travels the worker protocol as a harness does.
  `engine/commands.py` (`WorkerCommands`) queues one with `WorkerStepRunner`,
  in copy mode, for the test step of a project whose `tests_run_on` is
  `worker` and for a command step of one whose `steps_run_on` is; the test
  step counts the JUnit reports the worker sends back.
- **A sandboxed step without its sandbox, by two permissions.** The engine
  marks the step's config `sandbox_optional` for a project whose
  `sandboxed_steps_run_on` is `worker_unsandboxed` (`engine/agent_step.py`);
  `Worker.without_sandbox` takes the sandbox off only when that is set, the
  worker's file says `allow_unsandboxed`, and `runner.sandbox.available()`
  is false, and adds an `agent.unsandboxed` event.
- **A stop at the worker's machine.** `foreman/worker/control.py` is a file
  beside the credential: `foreman worker stop` writes it, `resume` removes
  it. `Worker` (`worker/program.py`) is given `stopped`, looks every second
  from a thread of its own, ends the running step's processes and reports it
  cancelled with the reason, and leases nothing while the file is there.
  `foreman/worker/autostart.py` writes and removes the file that starts the
  worker at login, only for `foreman worker install`.
- **A worker that updates itself (`--self-update`, FOR-227).**
  `foreman/program_code.py` says which code a process runs: the package
  version and the commit of the git checkout it was loaded from, read once.
  The poll's answer carries the server's (`server_code`). With the flag,
  `Worker` hands it to `SelfUpdate` (`worker/selfupdate.py`) after a poll
  that offered no step and while no step runs; that refuses a checkout with
  tracked changes, runs `git pull --ff-only` (with no input and an
  environment in which git can ask nothing, through `run_bounded`, which
  ends the command's whole tree at its timeout and reads no pipe), checks
  that the server's commit is then in the checkout's history (else puts the
  checkout back), runs `pip install -e` only when
  `pyproject.toml` changed (and puts the checkout back when it fails,
  checking that it is back), starts again onto a checkout that was moved
  under it and holds the server's commit (FOR-237), and
  says what it did in the log and at `POST /worker/self-update`, which keeps
  the last report on the worker's row (`self_update_json`, schema version
  57). An update ends `Worker.run`; `foreman worker run` then starts the
  program again (`restart_program`: `exec` on POSIX, a waited-for child on
  Windows).
- **A worker on Windows (ADR-0047 section 5).** `foreman/runner/process.py`
  keeps one `ManagedProcess` for both systems. On Windows it puts the child
  in a job object (`foreman/runner/process_windows.py`, `ctypes` only): the
  child is created suspended, joined to the job and resumed, a stop is a
  Ctrl-Break and then the end of the job, and the job ends with the worker.
  `runner/env.py` passes the names a Windows program needs, and
  `claude_code.launchable` starts the harness by the file `which` finds.
  The server's own modules are not ported.
- **Repositories to a worker and back (ADR-0047 section 6).**
  `foreman/repo/transport.py` writes and reads git bundles and holds the
  server's rule for a worker's commits (`apply_commits`: the checkout is on
  the step's branch and the commits continue it; a fast-forward in the task's
  own checkout). The engine describes the step's commit in what it queues
  (`_repository_for_a_worker` in `engine/agent_step.py`: `branch` mode for a
  step in the task's checkout, `copy` otherwise, with the context files).
  `POST /worker/steps/{id}/repository` answers a bundle of what the worker
  lacks and `POST /worker/steps/{id}/commits` takes one, both under the step
  credential and its fencing number. `foreman/worker/checkouts.py` is the
  worker's side: a bare clone for each project, a worktree for each task, a
  throwaway clone for a copy, and the sandbox policy redrawn around the
  worker's paths.
- **`foreman/worker/`** is the program (`foreman worker run`): its own layer
  under `cli`, importing only `runner` and `domain`, so it needs no database.
  One step at a time; a second thread sends events and renews the lease.

### The backlog (ADR-0021)

Work flows one way: filed, accepted, planned into a sprint. The backlog is
a row in `sprints` with `kind = 'backlog'`, one per project (`<project>-backlog`,
created on first filing), so `tasks.sprint_id` stays `NOT NULL` and no reader
of tasks needs a path for orphans. Every sprint read in `SprintStore` and
`OverviewStore` filters `kind = 'sprint'`, so the backlog is never listed,
counted, activated or advanced into, and a trigger keeps it `planned`
whoever writes. A backlog task is `triage` (filed), `todo` (accepted) or
`declined`.

- `foreman/mutations/backlog.py`: `file_task` (triage policy decides filed or
  accepted, one attention turn when filed), `accept_task`, `decline_task`,
  `plan_tasks` (into a planned or active sprint, or a new planned sprint, all
  or none in one transaction), `unplan_task`. Each writes an audit event
  naming `via` and `by`. The CLI, the API, intake and agent `task_created`
  signals all file through `file_task`.
- `foreman/services/backlog.py`: the one backlog read, shared by
  `GET /projects/{id}/backlog` and `foreman backlog list --json`. Each task
  carries `carried_from` (`{id, title}` of the sprint it was moved back from,
  from the latest `human.task_unplanned` event, or null), read for the whole
  page in one statement by `OverviewStore.backlog_unplanned_origins`.
  A filed task carries `filed_from` (`{task_id, task_key, title}` of the task it was filed
  while working on, or null), read the same way by `OverviewStore.backlog_filed_from`.
- `foreman/api/routers/backlog.py`: `GET` and `POST
  /projects/{id}/backlog`, `POST /projects/{id}/backlog/plan`,
  `POST /tasks/{id}/decline`, `POST /tasks/{id}/unplan`.
- `foreman/cli/backlog.py`: `foreman backlog list|add|accept|decline|plan|unplan`.

### Findings (ADR-0045)

A finding is something believed to be wrong; a task is work somebody agreed
to do. Findings are a table of their own (migration 41), with a key per
project from `projects.finding_key_seq` (`FOR-F12`, never reused, never a
task key). Only the decision is stored; the state is worked out.

- `foreman/domain/findings.py` — the `Finding` record and `finding_state()`,
  the one pure function of section 3's table (open, being fixed, fixed,
  closed by hand, open again, declined; a duplicate has its original's
  state), from the decision and the linked task's status and merges: any
  merge later than the acceptance fixes it (parsed times, to the
  microsecond). The exact-repeat `match_key`: the path without a line number
  only where it cannot be part of the name (ADR-0045 rule 3), and the title
  with only case, spacing, quotation marks, backticks and sentence
  punctuation evened out, word by word (rules 2 and B). `one_line` makes a
  title one line and `has_visible` refuses one with nothing visible (rules 6
  and D); `key_number` orders findings by when they were made. No state column,
  and no copy of the rule in SQL or the frontend.
- `foreman/store/findings.py` — `FindingStore`: the rows, the key sequence,
  and `finding_states()`, which reads the facts for any number of findings in
  at most two queries. A finding links a task by `(project_id, task_key)`,
  never by id (an id is a slug, free again after a delete; a key is never
  reused); a run by id. None is a foreign key: `task delete`, `sprint delete`
  and retention leave the finding, and a fix task that is gone makes it open
  again. A finding's events carry `events.finding_id` and no run, task or
  sprint; retention keeps them. `task_merges` keeps every merge of a task
  for good (rule 5): one row per `engine.merge` event, written by triggers on
  `events` in the event's own transaction, with the project, the task's key,
  the commit's time, `recorded_at`, `sha` and `target_before`; no foreign key to the task, so
  retention (which prunes run by run and event by event, leaving part of a
  task that spans the cutoff) and deleting a task or a sprint leave it.
  `task_merges()` reads a task's rows that stand (not `superseded_by` a
  person's correction; `merge_records()` reads those too); FOR-131's escapes read them too. A
  task given its key after its merge (`_backfill_task_keys`, after the
  migrations) has its merges recorded then (rule E).
- `foreman/mutations/findings.py` — report (a one-line title; an exact
  repeat lands as rule 4 says: each match taken as its original, a sighting
  on the most recent one that is open, open again or being fixed, else the
  most recently reported decides, a sighting if declined and a new finding
  naming it if fixed or closed by hand; recency by key), and a person's
  decisions: correct the severity, accept (always into one new accepted
  `fix` task in the backlog, all or none; there is no way to name an
  existing task, rule 1), mark duplicate (the chain rule), decline with a
  reason, undo. Each is one transaction with a
  `finding.*` event naming `via` and `by`. Only a person decides: an agent,
  the engine (`via` `engine` or `policy`), a manager's session and another
  system are refused here. A manager's proposal may hold an accept or a
  decline, decided by the person who confirms it; no other decision.
- `foreman/services/findings.py` — the one read shared by `GET
  /projects/{id}/findings[/{finding}]` and `foreman finding list|show
  --json`, in a fixed number of queries per list; `findings_of_tasks()` names
  a task's findings in the backlog and task reads. With `?brief=true` the API's list
  leaves out each finding's `detail` and `evidence` (the page reads the opened one
  whole), and `to_decide` counts over every match what waits: `first` (S1 and S2,
  `URGENT_SEVERITIES`) and `later`.
- `foreman/api/routers/findings.py`, `foreman/cli/findings.py` — the routes
  and `foreman finding add|list|show|accept|decline|duplicate|severity|undo|collect`.
- Agents' and reviews' findings (ADR-0045 section 2): `runner/signals.py`
  parses `signal.finding` and checks its fields and `FIELD_LIMITS`;
  `engine/signals.py` (`SignalHandler._report_finding`) reports it with the
  task, run and branch head, and a digest of the signal so a resumed or
  retried step adds nothing; `report_finding` refuses a field past its limit
  and makes a path relative to the repository (`repo_relative_path`).
  `definitions/roles.py` renders `{signal_format}` from the role's allowed
  signals. At a merge, a trigger writes a waiting `review_collections` row
  (migration 42); `engine/review_findings.py` collects it right after the
  merge step and, after a restart, in the maintenance pass before retention
  (`collect_review_findings`, one transaction with marking it collected and
  its Activity line; `collectable_verdicts` takes each review step's last
  approval made after the last work on the branch). Everything in it is
  guarded, so it never fails the merge step or a start; a failure and its line
  are one write. A person retries one (`ReviewFindings.retry`, through
  `services/findings.retry_review_collection` for the CLI and the API).
  Retention (`store/runs.prune_old_runs`) keeps a task's runs until its row is
  collected. An event that must commit with the change it records is built
  with `RunRecords.run_event`, saved inside the change's transaction (the
  mutation's `activity` callback) and logged and notified after the commit
  with `RunRecords.announce`. `domain/text.py` replaces lone surrogates in a
  verdict's record and a signal as they are parsed.

### Notes for whoever works next (ADR-0053 decision 7)

A note is a short "when ..., do ..." text, a table of its own (migration
78: `notes`, `note_projects`, `projects.note_key_seq`; migration 79:
`notes.kept_for_all`, discard/end columns, and `note_decisions`; migration
80: partial index `idx_facts_step_given` for delivery counts), with a key
per project (`FOR-N3`).

- `foreman/domain/notes.py` — the `Note` and `NoteDecision` records, their
  closed lists (what a note is about, who wrote it, its states, its reasons,
  decision kinds), text/reason limits (`NOTE_TEXT_LIMIT`,
  `NOTE_WRONG_REASON_LIMIT`, `NOTE_DISCARD_REASON_LIMIT`), and
  `note_state()`, which works out that a note whose date passed or whose
  finding is closed has ended when it is read.
- `foreman/store/notes.py` — `NoteStore`: the rows, the key sequence, the
  projects a note is kept for (`note_projects` and `kept_for_all`), the
  decision history (`note_decisions`), notes tied to findings
  (`notes_for_findings`), the count of a task's agents' notes (added to
  `agent_filings_count`), `note_candidates()` (the query below), and
  `note_given_summary()` (reading the latest `step.given` fact per run from
  `facts` to count steps given each note and find the last step).
- `foreman/mutations/notes.py` — the only writer of `notes`, `note_projects`
  and `note_decisions` (`tests/test_notes.py` holds that nothing else writes
  them): `add_note` (a person; kept from the start, including from
  `QuestionMutations.answer_question`), `write_note_by_signal` (an agent's
  `note` signal, or a finding's note, under `max_filings_per_task`),
  `report_note_wrong` (hides a note), a person's decisions (`keep_note` with
  named projects or `kept_for_all`, `discard_note` with a reason, `fix_note`
  filing a finding and tying the note to it; authority matches finding
  decisions in `authority.py`, plus `MEMBER` per named project and
  `ADMINISTRATOR` for all), and `_end_notes_for_closed_findings` /
  `end_notes_for_closed_task` (called by `FindingMutations.decline_finding`,
  `FindingMutations.mark_duplicate`, `TaskMutations.complete_task` and
  `WorkflowRunner._follow_transition` when a task reaches `done`).
- `foreman/engine/step_notes.py` — `notes_for_step()`, the one function that
  answers which notes a step may be shown, and the one reader of notes for a
  step: within its project until a person keeps it for another or for all;
  only kept ones where `note_acceptance = "kept"`; never one discarded,
  reported wrong or ended; kept first then newest cut at `max_notes_per_step`
  (default 8); none where `notes` is off. `step_notes_part()` formats them as
  a named `SECTION` part (`notes` for a working role,
  `notes_told_to_the_working_role` for a deciding role, after ADR-0033)
  citing every note by id (`Source("note", note.id)`).
  `apply_notes_to_handover()` attaches them right before hand-over in
  `engine/agent_step.py` (with the step's held resources from
  `task_resource_holds`), and `apply_worker_claim_notes()` (called through
  `claimed_step_config()`, which never raises and records
  `engine.step_notes_failed`, by `api/routers/workers.py` at `POST /worker/steps/{step_id}/acquire` on the server) re-runs
  `notes_for_step()` with the claiming worker's id, strips server-only
  handover metadata, and delegates to `engine/step_given.py`
  `record_claimed_step_given()` to record the updated `step.given` fact and
  `runs.prompt_text` when machine notes change what was handed over
  (`history/records.py` `complete_run` preserves the stored prompt text).
  No gate, route or merge check reads notes.
- Signals: `runner/signals.py` parses `note`, `note_wrong` and a finding's
  `note` field; `engine/signals.py` refuses them as `signal.invalid` where
  `notes` is off (a finding carrying a note whole), resolves what an agent's
  note is about (the step's worker, its backend, a resource by name) and
  writes through the mutations. `definitions/roles.py`'s `signal_format_doc`
  names the note signals, and what a note is for (`NOTE_SIGNAL_NOTE`), only
  with `notes=True`, which `engine/prompts.py` passes where the project has
  notes on: off, the prompt is the text kept in `tests/data/prompts_before/`.
- `foreman/services/notes.py` — the read shared by `GET
  /projects/{id}/notes[/{note}]` (`?to_decide=true`, `given_to`, `history`;
  the API's list adds `can_decide`)
  and `foreman note list|show --json`, plus `add_note`, `keep_note`,
  `discard_note` and `fix_note`; `foreman/api/routers/notes.py`,
  `foreman/cli/notes.py`. `waiting_notes()` counts, in one read for every
  project, the notes that wait for a person (`services/workspace.py`: Needs you
  and the count of the tab Notes). In the frontend `pages/shared/NoteRow.jsx` and
  `useNoteDecisions.jsx` are one note and what a person does with it, for the
  tab of the project's Settings (`pages/settings/NotesTab.jsx`) and for a worker's or a
  resource's page (`pages/shared/Notes.jsx`). `QuestionMutations.answer_question`,
  `TaskService.answer_question`, `POST /tasks/{id}/answer` and
  `foreman task answer --keep-note` keep an answer as a note in one
  transaction.

### Labels and path groups (ADR-0041 section 1)

- `domain/labels.py` — the `labels` and `path_groups` project settings'
  validation (names, relative gitignore-style patterns), the pattern matcher,
  and `groups_of_paths` / `changed_in` / `changed_only_in`, which answer the
  facts `changed:<group>` and `changed_only:<group>` for the routes. A task's
  labels are `tasks.labels_json` (migration 37); `MutationBase._check_labels`
  refuses a new label the project does not name, and keeps one a task has.

### Routes on facts (ADR-0041 section 1)

- `history/plans.py` — whether a plan was applied to a task (`PLAN_EVENT`,
  `applied_plan_run_ids`): the fact `planned` reads it through
  `history/routes.py`, whose `resolve_route` takes the store, so the engine, a
  gate decision and a proposal's card give one answer.

- `definitions/routes.py` — the facts a transition's `when` may name: parsing
  (`parse_fact`), their words for the Activity, and the check of a workflow's
  routes against the labels and path groups a project names.
- `definitions/workflows.py` — `WorkflowTransition.when`, `routes_from`, and
  the validation of routes (a default, last; facts known; change facts only
  after a committing role, `branch_role_ids` in `definitions/roles.py`).
- `history/routes.py` — whether a fact holds on a task (`TaskFacts`; git is
  asked once, for `branch_changes` of the branch's head commit against the
  default branch) and `choose_route`. `workflow_runner/transitions.py` chooses
  a route when a step's routes carry facts, and records it
  (`record_route_taken`: `workflow.route_taken` on a system run). A route that
  asked what changed records what it read under `changes` (FOR-263): the head
  commit and merge base, the groups named with their patterns as evaluated,
  and the changed paths in those groups and elsewhere (at most 50 of each,
  with their counts), so a later edit of the project's path groups does not
  change what the task's Activity says.
- `_builtin:route` (`engine/builtins/base.py`) does nothing and ends `go`.

### A block's record (ADR-0053 decision 6, FOR-267)

- Whoever blocks a task writes the block on it: `Task.block`
  (`domain/blocks.py`), stored in `tasks.block_json` (migration 64). It holds
  the kind (a closed list, checked by the class and by the column's
  constraint), the step, and what carrying on needs: `resume_at`, `route`
  (trigger and carried text), `write_scope` (the write Unblock accepts) and
  `range_unchecked`. A Block waiting for a step's end carries its own
  (`tasks.block_requested_json`), applied with it.
- The writers: the engine's `_block_at_step` (by kind, or by the kind of the
  event it records; `engine_block` makes a block that leaves the task at a
  human gate the gate's, except a limit or no model), the question wait, the
  gate builtin, the transitions' no-route, timed-out and lost blocks, a
  built-in's refusal, the blocker signal, `block_task_for_error`, and a
  person's Block, requested Block and refused mark-done or reopen.
- The readers: `block_of()` and `blocked_kind()` (`history/blocks.py`),
  `unblock_task`, `pending_question` and `claim_answered_question`. A task
  without a record (blocked before migration 64, or by an engine of the
  version before) is classified once on its first read by the old rules
  (`history/legacy_blocks.py`, the one module that still reads a reason's
  words or events for it) and the record is written. A trigger clears both
  records when a task stops being blocked or its waiting Block goes, so an
  engine of the version before never leaves a stale one.

### A waiting task holds what conflicts with it; a block's scope (ADR-0053 decision 6, FOR-268)

- `engine/selection.py`: `waiting_tasks` are the sprint's blocked tasks that
  hold no place (all but a gate's); `choose_tasks(..., waiting=...)` checks a
  candidate against them as against a task under way (a dependency chain,
  overlapping expected files, `alone`) without counting them in the places.
  Both `select_next_task` (one place) and `select_for_places` pass them, with
  their plans' expected files. `queue_holders` are the blocked, unpaused
  tasks whose block has the project's scope: while one exists no new task
  starts (part-way ones go on) and no backlog task is pulled.
- With one place, `ProjectPass._task_at_a_gate` (a gate only, no longer a
  question) still holds the queue; an answered or unblocked task is part-way
  and is resumed before anything new, in both selectors.
- Why a task passed over waits is recorded by the selector in
  `task_start_waits` (migration 65; `domain/start_waits.py`,
  `store/start_waits.py`): reason, the tasks named, the paths, `since`. When
  nothing may start (every place taken, a gate holding the one place, a
  project-scoped block), `_explain_waits` still runs `choose_tasks` with no
  free place, so a dependency, `alone` or an overlap with a waiting task
  (only waiting tasks' plans are read there: it runs on every fill) is named
  before a full place. While newer code waits (`new_code_waits`), the pass with
  places calls `explain_new_code_wait`, which records `new_code` with the
  running tasks in the place of `places_taken` (migration 85); the resident
  engine removes that reason as it starts and stops. It is written only
  where it changed: a write rings every resident engine's doorbell.
  `foreman board`, `--json` and the task payload read it (`start_wait`).
- A block's scope is a field of its record (`Block.scope`, `scope_set_by`,
  `scope_set_at` in `tasks.block_json`): a question's record may ask for
  `project` (`definitions/question.py`, one sentence in the asking
  instructions); `_block_at_step` gives it to the kinds in
  `PROJECT_SCOPED_KINDS` (`resource_refused`); a person changes it with
  `Mutations.set_block_scope` (`foreman task scope`, `POST
  /api/tasks/{id}/block-scope`), checked against the block's kind and scope
  as read and recorded as `human.block_scope_changed`.

### A question to a person (ADR-0041 section 4)

- `definitions/question.py` — the question record (`outcome: "ask"`, question,
  options, recommendation): what an agent is told, checking what it returned,
  and the words an answer goes back in. `read_completion` reads it first for a
  role that declares `ask`; a malformed one is an error with a retry.
- The step's outcome `ask` is handled in the step loop, not routed:
  `WorkflowRunnerBase._wait_for_answer` blocks the task at the step with the
  reason `QUESTION_BLOCKED_REASON` and a block record of kind `question`, gives the
  visit back and releases the lease; it gives its place back and holds what
  conflicts with it, or, with `"scope": "project"` in its record, the
  project's queue (FOR-268).
- `mutations/questions.py` records the answer as a run (`_builtin:answer`,
  backend `human`) with who and when, and leaves the task at the step.
  `AgentSteps._prompt_with_answer` sends it as the next message of a resumed
  session, or as a section of the prompt when there is none.
  Surfaces: `POST /api/tasks/{id}/answer`, `foreman task answer`, the task page's
  `QuestionDecision`, Needs you's `answer_question`.

### Project settings and workflow reads (sprint 58)

The project settings page reads and writes through four routes.

- `GET /projects/{id}/settings` returns `settings` (as stored), `effective`
  (every setting with its default filled in, the values the engine reads) and
  `host_level_settings` (the keys the dashboard shows but cannot change,
  ADR-0017).
- `PATCH /projects/{id}/settings` takes `{"settings": {...changed keys}}` and
  `workflow_id`. A refusal about one setting is a 400 `invalid_request` whose
  envelope also carries `field`, the key it is about (an extra key, so a
  client that reads only `error` and `code` is unaffected). An unknown
  `workflow_id` is refused with `field: "workflow_id"`.
- `GET /projects/{id}/workflow` and `GET /workflows` return a workflow as
  `foreman/services/workflow_reads.py` describes it: `steps`, `transitions`
  (with `outcome` and `carry_output`), the `roles` its steps use (name,
  description, backend, model), `source_path` (the TOML file it was read from)
  and `requirements`, what finishing needs as facts and claims (ADR-0018),
  read from the steps: a test step is a fact, a deciding role is a claim.
  Each step also has its `command`, `timeout_seconds` and `needs`, and the
  workflow its `digest`, the version a task or a sprint pins.
  The project's read adds `requirements_enforced` (the completion guard) and
  `tasks_on_other_versions`, the open tasks that started with another version.
- `GET /tasks/{id}/workflow` is the workflow a task runs through, at the version
  it started with (`instance` is null before it starts).
  `GET /sprints/{id}/workflow` is a sprint's: `instance`, `step`, `visits` and
  `entries`, its visits, moves and facts in the shape of a task's timeline
  (`domain/timeline.py` `build_sprint_visits`: a sprint's visit starts at the
  move into its step, since its tasks step has no run) (FOR-343).

### Outcome numbers (sprint 61, ADR-0034)

`foreman outcomes` and `GET /api/v1/projects/{id}/outcomes` read the same
`OutcomeService.numbers` (`foreman/services/outcomes.py`). The store's
`OutcomeStore.outcome_records` (`foreman/store/outcomes.py`) loads a
project's or a sprint's tasks, their runs and only the events listed in
`OUTCOME_EVENT_TYPES`; the computation is the pure function
`outcome_numbers` in `foreman/domain/outcome_numbers.py`. Nothing new is
stored.

### Views across projects (sprint 58)

These reads serve the dashboard's Projects and a project's pages. All sit under `/api/v1` (and the
`/api` alias), live in `foreman/api/routers/projects.py` and
`sprints.py`, and are built by `foreman/services/workspace.py` from the
grouped reads in `foreman/store/overview.py`, unless another module is named. Query parameters are typed; a
bad one is a 400 `invalid_request` envelope (ADR-0019). Paged lists take
`limit` (1 to 200, default 50) and `offset` (0 or more) and answer with
`total`, `limit` and `offset`.

- `GET /workspace` returns `{"projects": [...]}`; each has `id`, `name`,
  `repo_path`, `default_branch`, `workflow_id`, `engine` (`state` is
  `running`, `paused` or `not_running`, plus `task_id`, `task_key`,
  `task_title`, `step` of the task in flight), `active_sprint` (`id`,
  `title`, `task_counts` by status, `needs_you`, `spend_usd`, or null),
  `needs_you`, `backlog` (filed and accepted tasks in the backlog),
  `backlog_needs_you` (what in it waits for a person, and of that `requests_to_answer` and
  `findings_to_decide`, the S1 and S2 ones, each on the tab it is about), `notes_to_decide` (agents' notes to decide, which are in the project's Settings),
  `latest_milestone` (or null) and `last_activity_at` (when a step last ended or a
  milestone happened). Its query count depends on the number of
  projects, never on sprints or tasks.
- `GET /needs-you` and `GET /projects/{id}/needs-you` return `items`, newest
  first: `kind` (`accept_filed_work`, `approve_plan`, `approve_merge`,
  `unblock`, and one line for a project each, with a `count`: `decide_findings`,
  `decide_notes`; the findings' line has `finding`, the one to decide first: the most
  severe, then the oldest), `project_id`, `project_name`, `sprint_id`, `sprint_title`,
  `task_id`, `task_key`, `task_title`, `since`, and for `approve_merge` an
  `evidence` object (`tests_status`: `passed`, `failed`, `not_run`, `stale` or
  `uncommitted`; `tested_sha`, `review_outcome`,
  `reviewed_sha`, `head_sha`, `proof_status`; ADR-0018) or null, and for
  `unblock` a `blocked` object (`reason`, `step`: why the task is blocked and
  the step it stopped at; ADR-0030). A gate whose
  policy is `plan_approval` is `approve_plan`; every other human gate is
  `approve_merge`. A pending decision gate (a proposed sprint order) is a
  fifth kind, `settle_order`: it has no task (`task_id`, `task_key` and
  `task_title` are null) and carries `gate` (`id`, `conflict_description`,
  `suggested_reason`, `suggested_order` as `{sprint_id, title}`); `since` is
  when it was raised and the page settles it with `PATCH /gates/{id}`
  (`accepted` or `rejected`). It counts in the workspace's `needs_you`.
  A sixth kind, `finish_sprint` (owner, 2026-11-24): an active sprint whose
  every task is done or cancelled, in a project where a user finishes
  sprints (`sprint_completion` is not `auto`). It has no task, carries
  `task_counts`, and its `since` is the sprint's last `engine.sprint_ready`
  record, else its start. The page finishes it with `PATCH /sprints/{id}`
  (`completed`), which tags it as the sprint page's Finish sprint does.
  `ci_failed` is one line for a project CI fails in on the default branch, while `read_ci` is on: it has no
  task of its own, `count` is how many failed commits wait, and `ci` is the last of them (`commit`, `branch`,
  `jobs` with `name` and `url`, `tasks` merged with it, and `red_since`, the commit CI has failed since). The page
  puts it aside with `POST /projects/{id}/ci/aside`, and its `since` is when the failure was read.
  For a task, `since` is the end of its last run (what parked it),
  or its creation for filed work never run. A constant number of queries
  whatever the number of projects or tasks.
- `GET /activity` and `GET /projects/{id}/activity` are what the dashboard's Projects
  and Activity show: the milestones below, the runs of steps, what a person did to a
  task, tasks filed, findings reported and decided, plans proposed, and what the manager in
  charge decided (one row for each operation, with `mandate_id`, `on_behalf_of` and why, in
  place of the records it left), newest first.
  One SQL union (`foreman/store/activity.py`) under one rule of what is listed and in
  which part (`foreman/domain/activity.py`, `FEED`); `services/activity.py` adds a merge's
  commit and a sprint's checkpoint. Every item has `actor`: a person's name, `manager`,
  `agent:<role>`, `foreman`, or `human` where no name was kept (who started a sprint is on its
  start move). A run that only holds the event of a change to a task that never ran is no
  row: the event is. Filters: `part` (`tasks`, `steps`, `findings`, `sprints`, `holds`, `worker`;
  repeatable), `by` (one of the names in `who`) and `q` (a part of a key or a title). The page and
  its `total` are read in one statement; `count=false` leaves the total out for a list that shows
  none. `GET /projects/{id}/activity/who` lists who acted, for the filter.
- `GET /machines` and `GET /projects/{id}/machines` (`services/machines.py`): this server
  and the enrolled workers that may serve the project, each with the steps it runs now; a
  step of a project the reader does not see is there without its name, on this server too.
- `GET /projects/{id}/default-branch` (`services/default_branch.py`): the branch and
  `tests`, the last commit of it that Foreman tested (a merge's or a sprint check's), with
  how many commits followed; null when there is none. `ci` is what CI says of the branch on the
  forge (`services/ci.py`), in a state and a sentence, or why it is not read.
- `GET /spend?since=<time>` (repeatable): what the steps that ended since each moment cost.
- `GET /milestones` and `GET /projects/{id}/milestones` return `milestones`
  filtered by `kind` (repeatable or comma-separated): what happened to a
  project's sprints and its engine, its own level of activity (owner,
  2026-11-21). What happened to a task is its sprint's activity.
  - `sprint_started`, `sprint_finished` (with `merged_count`, and
    `checkpoint`: that completion's `{tag, sha, problem}` from the sprint's
    own `engine.checkpoint` or `engine.checkpoint_failed`, or null),
    `plan_confirmed` (a manager proposal a person confirmed: `actor`, its
    reason in `detail`; its sprint is the one its first operation names, or
    `sprint_title` says the backlog or the new sprint it plans).
  - Every change of the engine's state, and nothing else (owner,
    2026-11-21): `engine_started` (a lease acquired; `actor` who started it,
    from the `resume` command Start sends, requested before the lease and
    completed after it, which is the start's and not a resume),
    `engine_paused`, `engine_resumed` (`actor` is the command's
    `requested_by`), `engine_stopped` (a lease released, at its release;
    `actor` who asked for the shutdown, when a command did), `engine_lost`
    (a lease that ran out with nobody releasing it, at its expiry: the
    engine died or was killed). An actor that is only a channel
    (`dashboard`, `cli`) is shown as "a user".

  Each has `kind`, `at`, project and sprint fields, `actor`, `merged_count`,
  `detail` and `checkpoint` (null where they do not apply). No table backs
  them: they are derived from sprint columns, a sprint's checkpoint record,
  proposals, completed `engine_commands` and the engine lock's lease
  history (`foreman/store/overview.py`). The backlog
  is not a sprint and has no milestones.
- `GET /projects/{id}/sprints` accepts `status` (`active`, `planned`,
  `completed`; repeatable or comma-separated), `q` (case-insensitive part of
  the title, which carries the sprint number, or of the id), `limit` and
  `offset`, and now also returns `total` and, for each sprint, `ready_to_finish`. `order` is `queue` (the default,
  the order sprints run in) or `recent` (latest finished first, then latest
  started; the project page's finished-sprints list). Without parameters it
  returns every sprint as before. The backlog is never among them.

A merged task's changes and size are those of the commit it landed as
(`git.landed_as`), not an empty comparison with a default branch that already
holds it. The task page reads (sprint 58) are built by `foreman/services/task_reads.py`
over `foreman/repo/git.py`, with typed response models in
`foreman/services/task_models.py`. All are GETs under `/api/v1`.

- `GET /tasks/{id}/changes` returns `files` (`path`, `status` of `added`,
  `modified`, `deleted` or `renamed`, `added`, `deleted`, `binary`, and
  `old_path` for a rename), `totals` (`files`, `added`, `deleted`), and the two
  commits compared: `base` (the commit the branch left the default branch at)
  and `head` (the branch tip). A task with no branch, or whose branch is gone,
  returns no files and `empty_reason`.
- `GET /tasks/{id}/changes/diff?path=...` returns the unified `diff` of one
  file, capped at `cap_chars` (200,000); a longer diff is cut and `truncated`
  is true, with `total_chars`. `path` must be exactly one of the changed
  files from the same comparison, else 400 `invalid_request`. Git runs with a
  fixed argument list, `--literal-pathspecs` and `--`; request input is never
  interpolated into a command.
- `GET /tasks/{id}/checks` returns `facts` (what the engine measured: `tests`
  with `status`, `exit_code`, `duration_seconds`, `command`, `result_line`,
  `commit`, `head_sha`; `branch` with `ahead`, `behind` and `state`; `size`),
  `claims` (what an agent reported: `reviews` with decision, model, duration,
  commit, summary; `criteria` with their `status`: `covered` by an approving
  review of the head, or `unverified`),
  `proof_status`, `outstanding`, and `evidence_files`, always empty until
  Phase 5 captures evidence files (item shape: `name`, `path`, `media_type`,
  `size_bytes`, `run_id`, `captured_at`). It reads recorded events, runs and
  completion evidence and runs nothing (ADR-0018).
- `GET /tasks/{id}/runs` pages a task's runs newest first (`limit`, `offset`,
  `total`): `step`, `role_id`, `model`, `outcome`, `outcome_detail` (why it
  ended so: a reviewer's reason, a failure's message), `started_at`,
  `finished_at`, `duration_ms`, `cost_usd`, `tokens`, `token_usage`.
- `GET /sprints/{id}/activity` pages what happened to a sprint's tasks,
  newest first (`items`, `total`, `limit`, `offset`): each run that did work
  (`source: run`, with the run's fields: `commit_sha` is the commit it ran on, and
  `merged_sha`, only on a merge step that succeeded, the commit it landed as) and what a person did to a task by
  hand (`source: event`, `outcome` `closed`, `cancelled`, `blocked`, `unblocked` or `reopened`,
  `actor`, the reason in `outcome_detail`), once, each with `task_id`, `task_key`
  and `task_title`. Left out: runs that only keep a record (filing, a
  cancel's run, marking done, the engine's own records) and gate runs no
  person decided. `only=problems` keeps send-backs, failures, merge
  conflicts, blocks and cancels (`foreman/domain/activity.py`). It is the
  sprint page's Activity.
- `GET /sprints/{id}/tasks` has for each task what it does and what it waits for:
  `running` (`started_at`, `worker`, `worker_seen_at`, `last`, and `queued` with `worker`
  and `since` while no worker has taken the step), `waits_for_resources` and
  `command_waits_for_resources` (each item with `test_run`, true when the holder runs its
  tests under it), `waits_for_backend` (`backend`, `until`: a spent usage window),
  `start_wait`; and for a done one `took_ms` and `lines` (`added`, `removed`).
- `GET /sprints/{id}/needs-you` is the project's list for one sprint, and
  `GET /sprints/{id}/findings` (`findings`) what the sprint's tasks reported beside their
  own work, the latest first, each with its `state` and `state_words`.
- `POST /tasks/{id}/order` (`direction`: `up` or `down`) moves a task that has not started
  one place among its sprint's To do tasks and answers the order (`todo_order`, ids). A
  task moved past one of another priority takes that priority, since a higher one always
  goes first. A member may do it.
- `GET /runs/{id}/output` returns the run's `prompt` and `transcript`:
  one entry per recorded event, oldest first, as `{at, kind, text, data}`.
  `data` is what the event recorded (long strings clipped), for the page to
  say in words (`frontend/src/pages/task/runWords.js`); `text` is set only
  for lines of test output. The agent's raw stream is left out and counted
  in `raw_entries`; `?raw=true` returns that stream instead. The prompt
  and the transcript are each capped at `cap_chars` (200,000 characters);
  `prompt_truncated` and `transcript_truncated` say when a cap applied.

Beside a task's title are the actions that are not its decision
(`pages/task/TaskActions.jsx`, ADR-0030): a button for what depends on its
state (Run next, Stop, Reopen), Close (`CloseTaskDialog.jsx`: cancel or mark
done), and a More menu for what is rare (Block, Split, Delete).
`actionsFor(task, engine)` is the one place that says which exist.

Finished work is not rewritten (ADR-0053 decision 5), and the mutation
(`foreman/mutations/tasks.py`) is where it is enforced, so the command line,
the API and these buttons get the same refusal: `reopen_task` refuses a task
with an `engine.merge` event, naming the two ways on (a new task that
`--depends-on` it, a finding against it), and `delete_task` refuses a task
with a `workflow.step_started` or `engine.merge` event, pointing to cancel.
The runs and events a person's filing, accepting or planning writes
(`MutationBase._audit`) are not a step. The page still offers Reopen and
Delete on such tasks; the refusal is its toast until the views are redrawn
(`docs/guide/conflicts-spec-design-code.md`).

Two writes serve the task page's More menu and decision, in
`foreman/api/routers/tasks.py` over the shared mutation service:
`POST /tasks/{id}/block` (`reason`, required) parks a task, and
`POST /tasks/{id}/unblock` (`note`, optional) returns a blocked task to the
queue and, when a note is given, records it as guidance for the developer's
next step (ADR-0033) after the unblock succeeded. A task at a workflow gate is refused
(approve or deny it instead). `GET /tasks/{id}` carries `created_at`.

### Inspection and dashboard surfaces

Foreman now exposes two first-class observation surfaces:

- CLI inspection commands: `board`, `history`, `cost`, and live `watch`
- services in `foreman/services/`, a FastAPI transport layer in
  `foreman/api/`, a React frontend workspace in `frontend/`, and a runtime
  entrypoint in `foreman/api/runtime.py`

Per ADR-0002, the dashboard currently reads directly from `ForemanStore`
read-model helpers rather than going through a separate query service or
projection database.

Per ADR-0003, the product direction is now:

- backend modules expose the dashboard through explicit JSON and streaming API
  boundaries,
- a dedicated React frontend owns web UI rendering and client state,
- embedding substantial product UI markup inside backend Python modules is
  treated as debt to remove, not as an acceptable steady-state design.

Per ADR-0004, the product backend transport for the dashboard is now:

- FastAPI for routing and HTTP behavior,
- uvicorn for the runtime server boundary,
- `foreman/services/` as the store-backed services under those routes
  (ADR-0032),
- `foreman/api/runtime.py` as the runtime entrypoint for `foreman dashboard`,
  and `foreman/api/assets.py` for the frontend bundle and the frontend-dev
  launcher.

The current dashboard baseline includes:

- backend responses for project, sprint, task, action, and streaming
  contracts in `foreman/services/`,
- FastAPI route delivery in `foreman/api/`,
- a dedicated React and Vite frontend source workspace in `frontend/`,
- built frontend assets in `foreman/dashboard_frontend_dist/` (not in git;
  built by `foreman dashboard`, CI and the test step),
- Vite dev-mode `/api` proxying plus a combined local dashboard dev launcher
  in `scripts/dashboard_dev.py`,
- a page for each project and multi-project switching,
- a queue-oriented project view with Active, Queue, and Archive sections,
- sprint board grouped by task status,
- task detail with run history, acceptance criteria, and step visit counts,
- activity feed filtering,
- decision-gate banners and resolution actions,
- human message submission stored as `human.message` events,
- a per-project meta-agent sidebar backed by a persistent Claude Code session,
- a dedicated sprint event stream for incremental persisted activity delivery,
- debounced board and selected-task refresh on incoming activity,
- approve or deny actions that call the orchestrator to resume workflow
  execution.

### Frontend layout (ADR-0020)

The frontend was rebuilt to `docs/design/dashboard-v7/` in sprint 58.
`frontend/src/` is laid out as:

| Path | Holds |
|---|---|
| `app/` | `main.jsx` (entry), `mountApp.jsx`, `router.jsx` (History API router and `Link`), `routes.js` (the route table), `paths.js` (every address), `pages.js` (the page of every route), and the frame: `Shell.jsx` (the left bar or the drawer, the top bar, the side bar), `Bar.jsx`, `ProjectSwitcher.jsx`, `Find.jsx` (the search), `Path.jsx`, `places.js` (the bar's entries and which one a route selects, as pure functions), `useNavigation.js` (what they are made from) |
| `api/` | `client.js` (the `/api/v1` client; errors are `ApiError` from the ADR-0019 envelope; `queryString`; `stream()` follows an SSE stream with the token in the query), one module per resource (`projects`, `sprints`, `tasks`, `workspace`, `needsYou`, `activity`, `machines`, `engine`, `backlog`), `useResource.js` (`{data, error, loading, reload}`, stale responses ignored), `usePagedList.js` (server paging: first page, `loadMore`, `reload`, stale pages ignored), `useEventStream.js` (one stream while a path is given) and `ApiProvider.jsx` |
| `ui/` | primitives, as drawn in `docs/design/look/09-components.html`: `Button`, `Field`, `Select`, `Checkbox` (and `Radio`), `Menu`, `Dialog`, `Toast`, `Tabs`, `Table`, `SectionHeading`, `FactRow`, `Disclosure`, `Status` (a word in its colour, never a dot), `Figures` (keys, times and amounts), `Spend`, `Mono` (commits, branches, paths and commands only), `Icon` (one set on a 16 px grid), `Caret`, `Waiting` (the white number of what waits for a person), and `format.js`; and what a page is laid out with: `Page`, `PageHead` (which gives the top bar its title, state and actions), `Tabs`, `Section` (a block, with its title on its band), `Group` and `Part` (a group of a list and a part of a block, in it), `ControlLine` (what a list is filtered by, its first row), `WithDetails` and `WithOpened` (`docs/guide/dashboard-page-layout.md`) |
| `fonts/` | the three faces as woff2, latin and latin-ext, with their licences. The build gives them to Foreman to serve; no page loads anything from another host |
| `patterns/` | the frame's arcs, three tiles as svg, the same as `docs/design/look/arcs-*.svg`. The build gives them to Foreman to serve as files of their own; `tokens.css` names them and `shell.css` lays them |
| `pages/` | `workspace/`, `project/` (Sprints, which is the project's page, Finished sprints inside it, Backlog and Activity, each a page of its own), `machines/` (Resources: the workers and the shared resources, an administrator's, or narrowed by `?project=` to what one project uses, for anyone in it), `sprint/` (list and board), `task/` (Overview, Changes, Checks and Activity over one shared head and decision, `TaskLayout`; wording in `taskWords.js`, the diff parser in `diff.js`), `settings/` (project settings: General with Working copies, Workflow, Notes), `workspaceSettings/` (the workspace's Settings, People, and Roles and workflows, each a page), `manager/`, `shared/` (Needs you, the block of work that goes on, the list of findings beside a task or a sprint, the table of resources, notes about a machine or a resource, the activity feed, the machines, the engine menu, task counts, the confirm dialog, shared wording), `status/` (nothing at this address, and what could not be shown) |
| `styles/` | `tokens.css` (the only place a colour, size, radius or line weight is written), `fonts.css` (which file holds which characters of which face), `base.css`, `shell.css`, `ui.css`, and one stylesheet per page area |
| `testing/` | the fake API used by tests |

`app/SignInGate.jsx` wraps the application: the API client announces any 401
(`client.onUnauthorized`), and the gate then shows Sign in in the
application's place, tries the token against `GET /session` and keeps it only
if accepted. `app/useLiveData.js` keeps pages current: inside a project it
follows `GET /projects/{id}/stream` and calls the application-wide
`refresh()` (every loaded resource loads again and keeps showing what it had
meanwhile), ignoring agent and test output and the replay a new listener is
sent, once per burst and at most every two seconds, and hands every event to
`app/projectEvents.js` for parts of a page that need the events themselves
(a running step's output, the task page's reload); the workspace and its Resources
read again every 20 seconds; any page reads again when its tab becomes visible. Forms
restart their draft only when the values read differ, so a reload never wipes
typing.

The entry (`app/main.jsx`) mounts the one application. Every route has a page
(`app/pages.js`; `App.test.jsx` fails on one without). The pre-v7 application was removed
on 2026-11-12; what it could do is recorded in
`docs/design/dashboard-v7/legacy-capabilities.md`.
`styles/rules.test.js` fails if a stylesheet other than `tokens.css` names a
colour, a size, a radius or a line weight, if a token is not read, if a
component uses an inline style, or if a page or primitive calls `fetch`.
`styles/contrast.test.js` computes the contrast of the text colours from
`tokens.css`, the frame's over the strongest line of its pattern, `TestTheLook` in
`tests/test_e2e.py` measures the look of every route in a browser and `TestOneThingOneBox` how each is divided into blocks, and `bundle.test.js` builds the bundle and fails if it names
another host. `GET /assets/…` tells the browser to keep a file whose name
carries its digest.

The workspace page reads `GET /workspace`, `GET /needs-you`, `GET /activity`,
`GET /machines` and `GET /spend`. In `GET /workspace` each project's `active_sprint` has
`running_tasks`: the tasks a step of which runs now, with where and since when, but without what
their agents said, so Projects asks for no sprint's tasks.

Each level has one page (`docs/directions/one-page-per-level-one-box-per-thing.md`; ADR-0020's amendment of
2026-12-29). A project's is its Sprints, `/dashboard/projects/{id}`: it reads `GET /workspace` for the
project and its work, its `needs-you`, its sprints (one unpaged read of the active and
planned ones, and the last five finished), the active sprint's tasks, its `machines` and its
`default-branch`. Of the tasks it shows those with a `running`. Finished sprints,
`.../finished-sprints`, is a page inside it, and `.../sprints`, where the list was, leads to it.
A task's `running.said` is the last message of the agent that runs its step, `{text, at}`
(`services/running.py`, with one read for all the tasks asked for); `pages/shared/useLastSaid.js` follows it on the
project's stream, so a new message (`agent.message`) replaces it without a read.
`pages/shared/useNeedsYou.js` holds what a person may do about each thing that waits, for the
one list of it (`NeedsYou.jsx`) on Projects, a project's page and a sprint's. Needs you, finished
sprints and Activity page on the server through `usePagedList`.

The frame is on every page. `app/useNavigation.js` is the only place that
loads for it: `GET /workspace` (the projects, what each does, what waits for the
person; `backlog_needs_you` is the part of that in the backlog) and the session, and
on a sprint or a task also that one, as the page does. Parts of a page that ask for
the same key in the same pass share one request (`useResource`), so the bar and the
page do not ask twice. The left bar shows one level at a time: the workspace's pages,
or "All projects", the switcher and one project's pages (`app/places.js`), and
`placeOf` says which entry a route selects; a test goes through the route table. A new
view adds its entry there, its address in `paths.js` and `routes.js`, and its page in
`pages.js`. The top bar holds what the page's `PageHead` gives it, through the slots
of `HeadSlots` (React portals), so that a page still owns its title, state and
actions; `Path.jsx` adds the path on a page inside another. A sprint keeps its title on
its page (`titleOnPage`), and the bar has the way back to Sprints in its place. Whether the bar is hidden
and which side bar is open are kept in `localStorage`. Up to 760px the bar is a
drawer (`app/frame.js`), and opening it closes the side bar's sheet and the
other way round.

The search in the top bar (`app/Find.jsx`, FOR-344) asks nothing until something is typed.
`api/find.js` looks up from the routes there are, so only what the person may
see is found: a task's key from `GET /tasks/{key}`, a finding's or a note's from
each of the person's projects, and words from each project's tasks, backlog and
notes, read once per search, and its findings (`q`). `app/useFound.js` puts the
current project first, drops an answer that something newer typed has
overtaken, and keeps the result that has the focus in the list when a later
answer (the backlog's, the slowest) puts closer ones before it; `app/findKeys.js` says which key presses open the field, never one
made in a field. `/dashboard/<key>` is the route `key` (`pages/find/KeyPage.jsx`):
it looks the key up the same way and puts the thing's own address in its place.
A finding is at `.../findings?finding=<key>`, a note at `.../settings/notes?note=<key>`, a backlog task opened beside the list at `.../backlog?task=<key>`.

The addresses of one thing's tabs (a task's five, a sprint's
list, board, activity and checks, the project settings' five) are one page: `app/pages.js` maps
them to one component and `pageKey` gives them one key, so the head of the
page stays mounted and is not read again when the tab changes.

The task page (`pages/task/`) reads `GET /tasks/{id}`, `/checks` and
`/changes` once for its head and decision, whichever tab is open. `GET /tasks/{id}` says
what the step does now (`running`) and what a waiting one waits for (`waits_for`,
`waits_for_backend`, `waits_for_resources`, `command_waits_for_resources`) in the same
words a sprint's row has: both are read by `services/running.py`. The row of the step that
runs says what it is doing (`running.said`, or what it waits for), and the task's facts where
and since when. Its Overview tab adds the project's workflow (steps and who decides); `stepRows` in `taskWords.js` makes a
row of each attempt of a step, and `Criteria.jsx` puts the latest review's word beside each
criterion it names. Timeline
`GET /tasks/{id}/timeline` (read only while its tab is open; `timelineWords.js`
turns its entries into rows and says what the record does not hold, and
`TimelineRow.jsx`, `TimelineFacts.jsx` and `TimelineGiven.jsx` draw them, a
visit's notes read when what it was given is opened), Changes one file's diff
at a time, Activity the paged runs and the selected run's output. While the
task is `in_progress` it listens, through `app/projectEvents.js`, to the
project's stream that `useLiveData` already holds open (the page opens no
stream of its own) and reads itself again 300 ms after the last event about
the task. The Overview tab also holds
"Overrides for this task": one `PATCH /tasks/{id}` with the whole
`executor_overrides` (who decides at the workflow's gates, a model per agent
step), keeping the keys the page does not edit.

A workflow is drawn by `pages/workflow/` (FOR-343), the same in the project's
Settings, on a sprint's tab Checks and releases and in Roles and workflows:
`layout.js` places steps and edges (pure, from any definition),
`drawingWords.js` says what each step and edge is and reads a path from a
timeline's rows (`pathOf`), `WorkflowDrawing.jsx` draws it as one labelled
picture in a frame that scrolls, and `WorkflowTables.jsx` says the same in a
table. `?task=<id>` on the Settings tab names the task whose path is laid over
it. The editor keeps its own upright graph (`settings/WorkflowGraph.jsx`),
whose steps are picked to be edited; the two share their words.

The side bar belongs to the shell, not to a page. On a project's pages and a
sprint it is the manager's (`pages/manager/`); on a task it is the task's
agents' (`pages/task/AgentPanel.jsx`, ADR-0029): the steps oldest first, each
opening onto what it said and did, a person's notes where they were said, and
`TellAgent` at the bottom, the only place to tell an agent something. A
running step is read again as it prints: `useLiveData` hands every event of
the project's stream to `app/projectEvents.js`, and `useTaskPulse` turns the
events about one task into a count that grows at most once a second.
`App` keeps the manager outside the keyed page, so an open conversation and a
reply being written survive moving between project and sprint. Open or closed
is kept in `localStorage` (`app/manager.js`), the manager's and the agent's
apart, each closed until the user opens it (ADR-0029 amendment). The project comes from the route
(`/projects/:id`) or from the sprint or task being shown. History is
`GET /projects/{id}/meta/history`; a message is `POST .../meta/message`, read
as newline-delimited JSON through `client.postLines`, with the page as
`context` (`page`, `sprint_id`). The server puts that into the
turn's prompt (`meta_agent.describe_page_context`) and does not store it. The
stream carries text, `tool_use`, `proposal`, `done` and `error`. A
`proposal` line (or a `proposal_id` stored in a turn's `tool_uses`) renders
`ProposalCard`: what will be created, changed and left
(`pages/manager/proposalWords.js`), with Not now and Confirm, which call
`POST /proposals/{id}/decline|confirm`, show the outcome on the card, and call
`refresh()` from `useDataRefresh` (`api/ApiProvider.jsx`) so every loaded
resource loads again. Beside the page the side bar takes the details column's
place: `Shell` marks `main` with `page--beside`, which puts `WithDetails`'
column under the main one and gives the page to what `WithOpened` has open. Up to 960px wide the side bar covers the page as a modal
region: it takes focus, `ui/focus.js` keeps Tab inside, Escape closes it. While
the bar on the left is shown it does so up to 1192px, the bar's own 232px more.
`Shell` decides it once (`useSideOver` in `app/frame.js`); the stylesheets read
its class (`manager-slot--over`) and the panels its context (`useOverlay`).

### Proposals (ADR-0022)

The manager proposes; a person confirms. A proposal (`proposals` table,
migration 22, `ProposalStore`) is an ordered list of operations from a fixed
vocabulary, each one operation of `Mutations`, with a reason, the tasks it
leaves, and the names of what it names as they were.

- `foreman/manager/proposals.py`: the vocabulary (`OPERATION_KINDS`),
  `normalize_operations` (shape), `apply_operation` (one operation through
  `Mutations`), and `Proposals.create|confirm|decline`. Creating applies the
  operations inside `store.atomic(commit=False)`, a dry run that sees its own
  writes and leaves nothing; confirming applies them inside `store.atomic()`
  with the confirming person as actor and `proposal_id` on every audit event,
  and marks the proposal `failed` (nothing applied) when one is refused.
  What was meant is kept on the operation when it is made (the version at a
  gate, the question an agent asked), and a finding decided after the proposal
  is refused. The check runs `Mutations(dry_run=True)`: it looks at a task's
  hold without taking it, since the manager's database login may not write
  leases.
  Worktree removal for a cancelled task is deferred until after the commit.
- `foreman/store/base.py`: `atomic()` holds one write
  transaction (the writers' lock held to its end); the store's `with self._connection:` blocks join it instead of
  committing (`_Connection`).
- `foreman/api/routers/proposals.py`: `GET /projects/{id}/proposals`,
  `GET /proposals/{id}`, `POST /proposals/{id}/confirm|decline`.
- `foreman/cli/proposals.py`: `foreman proposal create|list|show|confirm|decline`.
- `foreman/cli/parser.py`: inside a manager session
  (`FOREMAN_MANAGER_SESSION`, set by `meta_agent` for its Claude Code
  process) only `MANAGER_SESSION_COMMANDS` run; everything else is refused
  with a sentence saying to propose. `FOREMAN_DB` points the session's
  commands at the dashboard's database.

### The manager in charge (`docs/adr/ADR-0067-manager-in-charge.md`)

A person can put the manager in charge of a project. What it proposes is then
applied at once where they allowed it, under its own name.

- `foreman/domain/mandates.py`: the mandate, a decision under it, the day and
  its spending, and the mark (`decided_under`, `mandate_mark`) that
  `EventStore.save_event` adds to every event written while one is applied.
- `foreman/store/mandates.py` (`MandateStore`, migration 88): `mandates` (one
  running for a project, held by a unique index), `mandate_decisions` (one for
  each operation applied) and `manager_turn_costs`.
- `foreman/mutations/mandates.py`: giving, changing and ending one, and
  `end_if_over`, `end_what_is_over` and `end_mandates_without_right`, which end
  one that is past its time, whose work is finished, or whose giver lost the
  right. Removing a member, changing a role and disabling a person call the
  last in their own transaction.
- `foreman/manager/alone.py`: which kinds of operation it decides alone
  (`ALONE`, with a rule each) and which ask (`ASKS`).
- `Proposals.settle` (`foreman/manager/proposals.py`): one transaction that
  holds the mandate's row, judges each operation and applies it, or takes
  everything back and keeps what made the proposal wait. Called by
  `foreman proposal create` in a marked terminal, by `POST
  /projects/{id}/proposals` with the header `X-Foreman-Manager-Session`, and by
  the dashboard's server for a turn of its chat, whose database login may not
  apply anything (`manager/agent.py`).
- `foreman/engine/day_limit.py` and `foreman/history/day_spending.py`: the
  day's limit, read by the engine's pass before it starts a task or a sprint's
  check, and by the workflow runner before each step, where the task is parked.
- `foreman/services/mandates.py`, `api/routers/mandates.py`,
  `cli/manager.py`: the same four acts and the reading, for the dashboard and
  the command line.

### CI of the default branch (`docs/adr/ADR-0068-ci-on-the-default-branch.md`)

Foreman reads what CI said of the commits the remote's default branch had, and
tells a person when it failed. It is beside the engine and proves nothing for a
task.

- `foreman/forge/`: `read_address` (which repository a remote's address names, or
  why it cannot be read), `CiReader` (the two things a forge is asked, each one
  request) and `ForgeError`, and `GitHub`, the one reader there is. It knows nothing
  of projects or the database. The connection to a forge that the proposal for
  releases plans takes over here.
- `foreman/domain/ci.py`: the record, and the rules: what a commit's runs come to
  (`judge`: `passed`, `failed`, `none`, or more to wait for), how often to ask, and
  `outside_text`, which every name from a forge goes through.
- `foreman/engine/ci_source.py`: where a project's CI is read, or why not, from its
  settings and its repository alone. The watcher, the services and the command line
  say it from here.
- `foreman/engine/ci_watch.py` (`CiWatch`): a thread with a store of its own that
  a project's resident engine starts and ends. Every 15 seconds it looks at the
  remote-tracking ref, and asks the forge only while a commit has no final result.
  The engine waits for nothing in it. On a copy of the database it does nothing.
- `foreman/store/ci.py` (`CiStore`, migration 89): `ci_commits`, `ci_readings`, and
  the server's allowance of requests (`forge_allowances`, `forge_requests`), counted
  over every project and engine before a request is sent.
- `foreman/mutations/ci.py`, `services/ci.py`, `api/routers/ci.py`, `cli/ci.py`: a
  person puts a failure aside, and what CI says for the dashboard and the command
  line.
- The token is in the variable `ci_token_env` names. `settings_of` notes that name
  (`domain/childenv.keep_from_children`), and no process that runs an agent's code
  gets the variable.

The current implementation debt in this area is explicit:

- the committed built frontend assets must stay synchronized with the source
  app in `frontend/`,
- browser-driven dashboard E2E coverage now exists, but newer surfaces still
  need more coverage, especially the meta-agent panel and recent queue or
  editing flows,
- the SSE transport still reads the store directly inside the FastAPI stream
  loop.

The current CLI watch baseline now includes:

- project tails that resolve the active sprint at startup and fall back to
  project-wide activity when no sprint is active,
- explicit sprint tails for one sprint's persisted activity,
- explicit run tails for one run's persisted activity,
- incremental cursor-based delivery from the store rather than repeated
  snapshot rendering.

## Current runtime constraints worth preserving

- Every workflow step persists a `runs` row, including built-ins, so workflow
  and engine events always have a durable `run_id`.
- The orchestrator uses synthetic orchestrator runs for control-path events
  such as loop limits and crash recovery because the current schema requires
  `events.run_id` to be non-null.
- The shipped workflow TOML treats `_builtin:mark_done` as a terminal step with
  no outgoing edge, so the runtime treats `task.status == "done"` as
  successful workflow termination instead of a fallback block.
- `foreman init` never overwrites a repo's existing `AGENTS.md`; generated
  instructions remain a one-time scaffold that the user owns afterward.
- The CLI uses the database `foreman db setup` configured
  (`~/.config/foreman/database.toml`); with none set up, a command says to run
  `foreman db setup`.
- `foreman init` registers the project in the configured database and creates
  no database file.
- A new project names the label `alone` (`foreman/repo/scaffold.py`
  `NEW_PROJECT_LABELS`; the name is `foreman/domain/labels.py`
  `ALONE_LABEL`, which the task choice reads). `foreman init` run again
  changes no project's labels (FOR-256).
- A new project's test command, from `foreman init` or the dashboard, is
  taken from the stacks the repository shows (`foreman/repo/scaffold.py`
  `default_test_command`: several are run one after another), and only from
  a stack whose command is certain: a `package.json` with a real `test`
  script, a .NET solution or project file `dotnet test` can run on (FOR-236).
  A repository with none gets an empty `test_command`, and `run_tests` then
  blocks the task for a person (outcome `blocked`, resumed at the test step
  on Unblock) rather than failing it back to the developer. The generated `AGENTS.md` carries Python's virtualenv rules only
  for a Python repository, `./venv/bin/python` only where a `venv/` exists
  (FOR-F1).
- `--db` with a `postgresql://` address remains the explicit override for
  alternate stores.
- secure workflow selection is currently explicit at project init time via
  `workflow_id`, including `foreman init --workflow development_secure`.
- Deferred human-gate resume is represented by an `in_progress` task whose
  `workflow_current_step` points at the next step to execute.
- Immediate human-gate resume re-checks out the task branch before native
  execution, while still deferring safely when the next backend or repo
  runtime is unavailable.
- backend preflight failures now fail once before `agent.started`, while
  post-start transport and process failures remain retryable infrastructure
  errors.
- the dashboard is loopback-only by default; a network bind requires a shared
  token checked on every `/api` route, CORS is allowlist-only, the manager
  chat is disabled off-loopback unless explicitly allowed, and project paths
  must be existing git repositories (optionally under configured roots).
  Per-user identity replaces the shared token in Phase 1.
- every shipped workflow tests before it reviews and ends in a
  `merge_approval` human gate; an `auto` gate policy produces a run row, an
  event, and a `policy:<name>` decision record. The policy is read when the
  engine enters the gate, so a change of the project's settings
  (`ProjectMutations.change_project`, from `foreman config` or the dashboard)
  lets go each task already waiting at a gate the policy now decides: it goes
  back to the engine at the same gate step (its paused visit given back, a
  `human.gate_released` event), which decides it by policy as on a first
  entry. `gate_waits` (`foreman/mutations/gates.py`) lists the tasks waiting
  and how their policy resolves; `foreman config` prints the tasks let go and
  those that still wait, with the layer that keeps them (FOR-F6).
- where a person is required is one policy matrix (`foreman/domain/policy.py`,
  ADR-0014): `triage`, `plan_approval`, `merge_approval`, and `notification`,
  each resolved as task override, then a rule for the task's type
  (`policy_rules`), then the project default. Nothing else resolves a policy —
  the orchestrator's gate decision and intake's arriving status both delegate
  to it — and every task's first step records a `policy.resolved` event naming
  the layer that decided each answer. Settings are validated strictly on write
  and read leniently, so a malformed stored value falls back to a default
  rather than stopping a run.
- notification delivery is a durable outbox boundary
  (`foreman/notifications.py`, ADR-0015): the orchestrator maps
  policy-stamped events to one idempotent row per enabled destination, while a
  worker sends due rows outside task execution. Webhook secrets are
  environment references, a delivery is claimed before it is sent, so that two
  workers (the engine's, and the one of the thread that reads CI) send it once,
  retries are bounded and persisted, and an exhausted
  delivery emits `notification.failed` without changing the originating task
  outcome.
  What a notice says is `foreman/notifications/notice.py`: the task (or
  sprint) that waits, the reason and the command or dashboard page that
  answers it, as fields and as plain `text` (FOR-230). Every free text of a
  notice (the reason, a question, a title, the event's payload) goes through
  `notice.safe_text`: secrets hidden (the store's `redact_text`, then tokens)
  and a long text cut (FOR-235). A run raises at most
  one attention turn (`RunRecords.emit_attention_needed`), so a block seen by
  two paths is told once.
- the role contract (completion marker or verdict) is read from the agent's
  final message only; decision roles declare `outcomes`, `review_kind`, and
  allowed `signals` in TOML, and the orchestrator, workflow validator, and
  evidence builder read those declarations instead of role ids.
- every agent and test process runs through `foreman/runner/process.py`:
  pumped streams, wall-clock ticks while the child is silent, its own
  session, process-group termination, and a registry drained on SIGTERM,
  SIGINT, and exit; `EngineShutdown` and `LeaseLostError` settle the active
  run as `killed` and leave the task at its persisted resume point. The
  registry keys each process by the task it was started for
  (`process.task_scope`, set around `run_task`; a context variable, so a task
  on a thread of its own has its own): a user's Stop and a `steer_task` end
  only that task's groups (`terminate_task`), while a shutdown, a `shutdown`
  command and a lost lock end every group (`terminate_all`) (ADR-0051, item 1
  of `docs/proposals/2026-12-07-several-tasks-at-once.md`).
- a write waits up to 30 s for the writers' lock (`lock_timeout`) and hot
  writes are retried, so the engine, dashboard, and CLI can share one database;
  migrations apply atomically per version, one transaction each, under an
  advisory lock.
- a migration is a script (`foreman/store/postgres_migrations.py`): a baseline
  at version 46, then numbered migrations. `tasks` has no `complexity` (the
  task size label is gone).
  The intake API still accepts a `complexity` and ignores it.
- gate decisions and decision gates carry `ON DELETE` rules (migration 14),
  and store deletes are dependent-aware, so retention and deletion never
  violate a foreign key; a pruned run leaves its gate decision with a null
  run link.
- task keys come from a per-project sequence bumped inside the insert
  transaction and are unique per project by index.
- project settings are validated through `ProjectSettings` at the start of
  every run, at the dashboard settings endpoint, and at `foreman config
  --set`; event, run, and prompt retention are opt-in.
- `event_retention_days` prunes old project events on startup when set, but current
  schema constraints force `engine.event_pruned` to ride on a synthetic
  task-bound orchestrator run instead of a pure project-level event.
- product-facing CLI surfaces now ship as explicit commands rather than a
  generic stub handler.
- `task_selection_mode="autonomous"` lets Foreman start accepted backlog work
  on its own once nothing planned can run, up to `max_autonomous_tasks` per
  sprint (`foreman/engine/selection.py`, ADR-0028); `autonomy_level` separately
  governs who finishes a sprint. The earlier placeholder tasks are gone.
- priority sorts one way: a higher number goes first, in a sprint and in the
  backlog. Every task list the store returns orders by `priority DESC`, then
  queue order, and the engine's choice follows that order (FOR-252,
  migration 59, which negated the priority of the unfinished tasks of every
  sprint so none changed its order).
- `session_persistence` is a role-level policy with scope `task + role +
  backend`, and fresh orchestrator invocations now reload the last compatible
  persisted session from the store for persistent roles.
- Codex token usage is persisted accurately, but the current app-server
  contract does not expose USD pricing, so Codex `cost_usd` remains zero.
- Third-party Claude Code endpoints should use distinct `CLAUDE_CONFIG_DIR`
  values in `[agent.env]` so persisted session ids do not cross provider
  boundaries.
- the dashboard live transport currently uses server-sent events through the
  FastAPI backend, with store polling inside the stream loop and the
  extracted `foreman.services` layer acting as the service boundary
  under the shipped React frontend.
- `foreman watch` now shares the dashboard's persisted-event cursor boundary
  but stays on a direct store-read loop instead of going through the HTTP SSE
  transport.
- `.foreman/status.md` still emits an explicit open-decisions placeholder
  because the schema does not yet persist decision records.

## 2026 tightening items (Items 1–23)

The following items were implemented as hardening before the 1.0 release:

**Lease-based concurrency control (Items 1–3)**
- `leases` table with one active lease per `(project_id, resource_type, resource_id)`
  (a registry resource's, `resource_type = 'resource'`, may have as many as its
  holders since schema version 61)
- `holder_id` and `lease_token` provide ownership verification
- `fencing_token` increments on reacquisition after expiry
- Orchestrator acquires lease before executing a task and renews between steps
- Stale running run recovery is lease-aware (only expired/missing leases trigger recovery)
- A stale run of a task that has a step resumes that step in place (sprint 61):
  the task keeps its step, carried output and visit counts, and a role that
  keeps its session resumes the one the stale run recorded. A task with no
  step starts again from the entry step (spec 6.6)
- Active leases are projected into `.foreman/context.md` without the secret token

**Branch enforcement (Item 4)**
- `git.py` exposes `head_sha`, `branch_exists`, `worktree_branch`, `assert_not_on_default_branch`, `assert_default_branch_unchanged`
- Before every agent step: default branch HEAD is captured; task branch is checked out
- After every step but `_builtin:merge`: none of the task's own commits may be
  on the default branch (`task_commits_on_default_branch`). The default branch
  may move on its own (an operator commits, another task merges), and the agent
  may bring those commits into the task branch (merge, fast-forward, reset,
  rebase). A commit on both branches is the default branch's own only when
  there is evidence that the default branch had it first; without that
  evidence it is the task's (FOR-133, after FOR-118). The evidence is the
  branches' reflogs: a branch "had" a commit from the first entry whose tip
  contains it, so commits that arrive several at a time count too, and the
  earlier branch had it first. On a tie (reflog times are whole seconds) the
  commit is the task's when the task branch's reflog or its worktree's HEAD
  reflog records it as made there (HEAD's record of a commit the default
  branch's reflog shows committed there does not count), and the default
  branch's otherwise. Only the operation git writes before a reflog entry's
  message or branch name is compared, and one not known to adopt an existing
  commit counts as making one. A missing or cut-off reflog on either branch
  (the default branch's names none of the commits the engine saw), a task
  branch created already holding the commit, or a git error, is no evidence.
  Before the times are compared (FOR-135): when the task has a worktree of
  its own (a linked worktree, not the repository's main checkout, where an
  operator may commit too) with its own HEAD reflog, a commit that reflog
  records as made there is the task's, whichever branch had it first, so a
  commit made there detached or on another branch, put on the default branch
  and merged back is a leak. Only an operation known to make the commit it
  names counts (a commit, an amend, a cherry-pick, a revert, a merge or pull
  that git says made a merge commit); a `rebase` or `pull --rebase` entry
  does not, since git 2.25 writes a rebase's start, naming the commit it
  rebases onto, the same as its picks. In the main checkout, or without that
  HEAD reflog, the rule above holds as it is.
- `engine.branch_violation` is emitted, and the task blocked, when one is found

**Autonomous contract (Item 5)** (removed by ADR-0028)
- `signal.task_started` and the placeholder task it named are gone. An agent
  that finds work files it with `signal.task_created`; nothing an agent sends
  changes a task's title, type, branch or acceptance criteria.

**Signal validation (Items 6–7)**
- `foreman/runner/signals.py` now emits `signal.invalid` or `signal.unknown` instead of silently dropping bad signals
- `signal.task_created` assigns `order_index` from `store.next_task_order_index()` and emits `engine.task_created`

**Outcome normalization (Item 8)**
- `foreman/domain/outcomes.py` defines canonical constants: DONE, CANCELLED, BLOCKED, SUCCESS, FAILURE, ERROR, KILLED, PAUSED, APPROVE, DENY, STEER
- All orchestrator step results and reviewer decisions are normalized before transition lookup

**Completion evidence (Items 9–10, 18)**
- `CompletionEvidence` expanded with git SHAs, commit count, structured test record, proof_status, criteria_checklist, failure_reasons
- `_builtin:merge` calls `merge_preflight` and gates on `proof_status` before attempting merge
- the legacy `finalize_supervisor_merge` path was removed in sprint 53; the only completion path is `_builtin:mark_done` + `_builtin:merge`

**Event payloads**
- Events are emitted by name with a dict payload. A module of typed event
  constructors (`foreman/events.py`) existed and was never adopted by the
  engine; it was removed in sprint 56. A typed catalogue belongs with the
  mutation service planned for Phase 3.

**Cost and time gates (Item 13)**
- Task-level time gate enforced before each workflow step with `gate.time_exceeded` event
- Cost gate was already present

**Role policy audit (Item 15)**
- `engine.role_policy` emitted before every agent step: backend, permission_mode, disallowed_tools

**Human gate decisions (Item 16)**
- `human_gate_decisions` table (migration 7) persists every approve/deny/steer with task_id, workflow_step, decided_by, run_id

**Workflow validation (Item 17)**
- `WorkflowDefinition.validate()` checks duplicate transition triggers, non-terminal step coverage, builtin outcome validity
- Called at workflow load time

**Settings validation (Item 20)**
- `foreman/domain/settings.py` provides `ProjectSettings.from_raw()` with per-field validation
- Invalid project settings raise `SettingsError` at parse time

**Context projection (Item 21)**
- `.foreman/context.md` includes workflow step, active lease metadata (without token), and autonomous signal contract reminder

**Failure classification (Item 22)**
- `Run.failure_type` column (migration 8) classifies failures: preflight, infrastructure, policy, gate, workflow

**Merge preflight (Item 23)**
- `git.merge_preflight()` validates source exists, target exists, worktree clean, source != target, source has commits ahead
- `_builtin:merge` runs full preflight before attempting merge

**Bootstrap scripts (Item 19)**
- `scripts/reviewed_claude.py` and `scripts/reviewed_codex.py` were deprecated here and removed in sprint 53
- `foreman run` and `foreman serve` are the only autonomous entry points, and
  both hold the per-project engine lock (ADR-0011)

## Next architectural slice

The engine is resident, steerable through `engine_commands`, isolated from the
operator's checkout by a worktree per task, and every surface that controls it
goes through that table. What it still cannot do is accept work from anything
other than a person at a keyboard: task creation lives on
`DashboardService.create_task` (today `foreman/services/tasks.py`), needs a sprint, and has no authentication, no
idempotency, and no record of where the request came from.

Both of those doors are now open. `POST /api/projects/{id}/intake`
(ADR-0013) takes work from another system, authenticated with per-project API
tokens and idempotent on an external reference, into a continuous queue sprint.
The policy matrix (ADR-0014) decides what happens to it: `triage` chooses
whether filed work is runnable on arrival or waits in the `triage` status for a
person, while `plan_approval`, `merge_approval`, and `notification` cover the
rest of the "does a person do this?" surface under one precedence rule.

Webhook delivery now acts on that decision through the durable notification
outbox. Additional transports can implement the same boundary without changing
orchestration or policy resolution. The next planned architectural slice is
the per-task planner and its protected acceptance test.
