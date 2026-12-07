# Several tasks at once in one project: a proposal

- Date: 2026-12-07. Claude's proposal (FOR-231), for the owner to correct.
- The owner's direction: `docs/directions/several-tasks-at-once.md`
  ("Either sequential or parallel").
- The draft decision: `docs/adr/ADR-0051-several-tasks-at-once.md` (Status:
  Proposed). It changes nothing until the owner accepts it.
- It rests on ADR-0039 (one task at a time), ADR-0040 §3 (parallel work
  without collisions), ADR-0026 (a branch is current before it is merged),
  ADR-0041 (write scope, path groups, the plan's expected files) and ADR-0047
  (the server and its workers).

## Why

A project's engine runs one task at a time (ADR-0039). On 2026-12-07 a small
task took about 20 minutes and 2 dollars, one after another. Most of those
20 minutes are one agent session; the machine and the model subscription
could run two or three more. A sprint of ten small tasks takes over three
hours where it could take about one.

ADR-0039 refused "faux parallelism": tasks under way at once with only one
worked on. This proposal is the other half of the owner's "either
sequential or parallel": real parallelism, several tasks each worked on in
its own working copy at the same moment, with ADR-0040's rules against
collisions.

## What the code does today

| What | Where | What it does |
|---|---|---|
| One engine per project | `foreman/engine/lock.py` (`EngineLock`) | an `engine` lease on the project; a second engine is refused |
| The pass | `foreman/engine/orchestrator/passes.py` (`ProjectPass.run_project`) | a loop: stop if a task waits for a decision (`_task_waiting_for_a_decision`), else take one task (`select_next_task`) and run it to its end or its stop (`_run_task_isolated`), then again |
| The choice | `foreman/engine/selection.py` (`TaskSelector.select_next_task`) | a task part-way first; nothing new while a task is `in_progress` with no step; then the first `todo` of the sprint whose dependencies are `done`; then, in autonomous mode, the backlog (`pull_from_backlog`) |
| Task leases | `foreman/engine/leasing.py` (`TaskLeases`) | a lease per task with a fencing number; the merge checks it twice (`store.assert_task_fence` in `foreman/engine/builtins/merge.py`) |
| Worktrees | `foreman/repo/worktrees.py` (`WorktreeManager.ensure`, `DEFAULT_MAX_LIVE_WORKTREES = 4`, `enforce_worktree_limit`); `foreman/engine/task_worktrees.py` (`reclaim_for`) | one tree per task, made from the default branch; at most `max_live_worktrees` (`foreman/domain/settings.py`, default 4); clean idle trees are reclaimed, oldest first, before a task's tree is made |
| The merge | `foreman/engine/builtins/merge.py` (`_merge`, `_update_behind_branch`); `WorktreeManager.ensure_integration` | merges land in one shared integration worktree; a branch behind the default branch is brought up to date in its own tree and goes back to `test` (outcome `updated`), and from there through review and the gate again (`foreman/data/workflows/development.toml`; ADR-0026); a conflict goes back to `develop` |
| A branch that waited | `foreman/engine/branch_sync.py` (`prepare_task_branch_for_step`) | before a develop pass the branch is refreshed from the default branch; a conflict becomes the developer's instructions |
| A spent usage window | `foreman/engine/resident/base.py` (the `_models_back_at` attribute, the time the one wait ends), `foreman/engine/errors.py` (`QuotaPauseError`) | one wait for the whole engine; while it lasts, only steps that need no model run (FOR-219). The error does not say which backend was spent |
| A user's Stop, a steer, a shutdown | `foreman/engine/orchestrator/passes.py` (`_poll_commands`), `foreman/engine/resident/commands.py`, `foreman/runner/process.py` (`terminate_all`) | ends **every** agent process group the engine started, which is right only while one task runs |
| The sprint's cost limit | `foreman/engine/workflow_runner/checks.py` | checked when a step starts, against the runs recorded so far |
| Workers | `foreman/worker/program.py`, `foreman/runner/worker_steps.py` (`WorkerStepRunner`), `foreman/engine/agent_step.py` (`goes_to_a_worker`) | the engine queues an agent step and waits for it; a worker runs one step at a time; a task's later steps go to the worker of its first (`pinned_worker_id`) |
| The board | `foreman/services/work_status.py` (`_state`), `frontend/src/pages/sprint/taskStage.js` | the Work line names the one running task ("Working · FOR-65 Develop"); a task waiting its turn reads "Waiting · Develop", "Foreman runs it after FOR-53" on hover |
| What a task will touch | `foreman/engine/plan.py` (`expected_files`), `foreman/domain/labels.py` (`path_groups`) | a plan step lists the expected files (at most 60); a project names path groups. Only tasks that went through a plan step have expected files |

## The proposal in one paragraph

A project sets how many of its tasks may be under way at once,
`parallel_tasks`, from 1 (today, exactly) up to a ceiling the operator sets
for the machine. The one engine of the project keeps its lock and runs each
task in a place of its own (a thread with its own database connection), as
it runs the one task today. Two tasks never run together when one depends on
the other, when their plans' expected files overlap, or when either is
labelled to run alone; otherwise they may. Merges are taken one at a time,
in the order tasks reach them. A branch that falls behind while it waits is
brought up to date and tested again, as ADR-0026 already says. A backend's
spent usage window holds only that backend's steps, and the operator can cap
how many steps of each backend run at once. The board shows every running
task. The build order is eight small tasks, each safe to merge on its own:
with `parallel_tasks = 1`, nothing a user sees changes until the last ones.

## 1. How many at once, and who sets it

- **`parallel_tasks`, a project setting**, default **1**. A task counts
  from when it is started until it is done, cancelled or blocked by a
  failure. With 1, the engine behaves exactly as ADR-0039 says, and every
  test of today must pass unchanged.
- **A ceiling the operator sets**, `max_parallel_tasks`, host-level
  (ADR-0017: it is the machine's capacity and the subscription's, not a
  project's), default **3**. A project's value above it is cut to it, and
  the settings page says so.
- **A task stopped at a gate keeps its place.** ADR-0039 rule 1 becomes: a
  task waiting for a decision holds *its* place, not the whole queue. With
  `parallel_tasks = 1` that is the same rule. With more, the others go on.
  Its branch keeps ageing while it waits; that is what the cap bounds.
- **A task blocked by a failure gives its place back** (ADR-0039 rule 4, as
  today). A paused task gives its place back too (ADR-0043).
- **"Run next" takes the next free place**, and the task reads "Runs next"
  until one is free. It does not take a place beyond `parallel_tasks`
  (today it passes a gate hold, ADR-0039 rule 5; with places there is no
  reason to exceed the number a user set). This is open question 3.
- **The worktree cap follows.** `max_live_worktrees` (default 4) counts
  trees, not running tasks. A project whose `parallel_tasks` is at or above
  it is refused when it is saved, so that a running task's tree is never the
  one reclaimed.

## 2. Which tasks may run together

A task the selector would start is started only when it **conflicts with
no task under way**. Two tasks conflict when:

1. **one depends on the other**, directly or through a chain
   (`depends_on_task_ids`). Already true today: a task whose dependency is
   not `done` does not start (`TaskSelector.dependencies_satisfied`).
2. **their expected files overlap** (ADR-0040 §3.6, first rule). Both
   tasks went through a plan step and the two lists share a path. A path in
   one that is a directory prefix of a path in the other counts.
3. **either is labelled `alone`**: a task that must see nothing else move,
   such as a schema migration (the Postgres migrations are one list in
   `foreman/store/postgres_migrations.py`, so two tasks that each add one
   collide by construction), a dependency upgrade, or a repository-wide
   rename. The label is a project label (ADR-0041); `foreman init` would add it.

What does **not** make a conflict:
- **The shared logs.** ADR-0040 removed them: change files are per task,
  ADR files are `new-<slug>.md` and numbered at merge, and the copies
  (`docs/STATUS.md`, `docs/sprints/*.md`, `CHANGELOG.md`) are written when
  a sprint finishes, not by tasks.
- **Unknown footprints.** Most tasks have no plan step, so no expected
  files. Proposed: they may run together, and a collision is paid for at
  merge (section 3). The other choice, running only planned tasks in
  parallel, would leave most tasks sequential. This is open question 1.
- **Sprint order.** The order of a sprint's tasks is a preference, the
  order they are started in; only a dependency is a "must". With one task
  at a time, a task written as if the one before it had landed worked by
  luck. In parallel it may not. Open question 2.

The selector picks in today's order (part-way tasks first, then the
sprint's `todo` in its order, then the backlog in autonomous mode) and
**skips** a task that conflicts, going on to the next. A skipped task reads
why on the board (section 7).

## 3. Merges: in what order, and a branch when main moves under it

- **One merge at a time per project.** Merges land in the one integration
  worktree (`WorktreeManager.ensure_integration`) and the operator's
  checkout follows each (ADR-0031). Two at once would corrupt both. A merge
  takes a project lease (`resource_type = "merge"`, the leases table the
  engine lock already uses) for the length of `_merge`, so the rule holds
  even if two engines ever run one project.
- **First come, first merged.** The order is the order tasks reach the
  `merge` step, which with `merge_approval = auto` is when review approved,
  and with `human` when the user approved. Dependencies already put a
  task's prerequisites first. A task's position is not reshuffled by
  priority: the queue is short and reordering it makes the board harder to
  read.
- **A branch behind main is brought up to date and goes round again**
  (ADR-0026, unchanged): merged with the default branch in its own tree,
  then test, review and the merge gate at the new head. In parallel this is
  the normal path for every task but the first to merge in a round, so it
  costs one test run, one review and, with `human` merge approval, one more
  decision per merge that lands before it. With three tasks at once that is
  up to two extra rounds a task. Two ways
  to make it cheaper, both reversing part of ADR-0026, are open question 4:
  - a route on a fact, "updated cleanly": the update merged without a
    conflict and the branch's own diff against the merge base is the same
    as the one reviewed. Such a task goes test, then merge, skipping review
    and the gate;
  - re-review only when the files the update brought in overlap the files
    the task changed.
- **A conflict goes back to develop** (unchanged; ADR-0040 §3.6, third
  rule): the developer resolves it, and the resolution goes through test
  and review like any change.
- **A branch is also refreshed before a develop pass** (unchanged,
  `prepare_task_branch_for_step`), so a task sent back to develop starts
  from the latest default branch.
- **Not proposed: a merge queue that tests the trial merge** (main plus the
  branch, as GitHub's merge queue or bors do) and lands it without touching
  the branch. ADR-0026 rejected it; it saves the update commit but not the
  test run, and it needs a second test environment per queued merge.

## 4. Usage limits per backend, and cost

- **A spent window holds only its backend.** `QuotaPauseError` carries the
  backend whose window is spent; the resident engine keeps one wait per
  backend instead of the single time in its `_models_back_at` attribute; a task whose next step's role uses
  that backend is passed over, and other tasks go on. Today a spent Codex
  window would stop Claude Code steps too. This is worth doing even at
  `parallel_tasks = 1`.
- **How many steps of one backend at once**, `max_parallel_steps` per
  backend, host-level, default unlimited. A subscription's usage window is
  spent faster by three sessions than by one; the operator who pays for it
  says how many. A task whose next step would exceed it waits, keeping its
  place, and reads "Waiting · Develop" with "Claude Code runs 2 steps at
  once here" on hover.
- **The cost limits** are checked when a step starts
  (`foreman/engine/workflow_runner/checks.py`), against what is recorded.
  Steps running at once can together pass the sprint's limit before any of
  them ends. Proposed: accept it, and say it in the settings' help ("can be
  passed by the steps already running"). A reservation scheme would need an
  estimate of a step's cost before it runs, which Foreman does not have.

## 5. Inside the engine

**Proposed: places in the one engine.** The project's engine keeps its lock
(`EngineLock`), its startup maintenance and its resident loop. The pass
becomes a scheduler: it fills free places with tasks the selector allows,
each place a thread that runs `run_task` for one task to its end or its
stop, with its own database connection (as the lock's heartbeat thread
already has) and its own task lease (`TaskLeases` already holds several).
The pass ends when no place is running and nothing more can start. Why
this shape:
- `run_task` is already per task and blocking; a worker step already
  waits on the database (`WorkerStepRunner._follow`). Threads add no new
  kind of execution.
- Recovery and retention stay where they are, run once at startup under
  the lock, when nothing runs.
- With one place it is today's loop.

What has to change for it to be safe:
- **A Stop ends only its task's processes.** `terminate_all` is called on
  a user's Stop (`passes.py`, `_poll_commands`) and on a steer
  (`resident/commands.py`); with two tasks running it would kill both.
  The process registry (`foreman/runner/process.py`) keys each group by
  the task it is for, and these two calls end only that task's. A shutdown
  still ends all.
- **A merge takes the project's merge lease** (section 3).
- **The worktree reclaim never removes a tree whose task holds a lease**
  or has a running run, even when the tree is clean.
  `enforce_worktree_limit` now spares only the task about to run.
- **The run's result** (`ProjectRunResult`) lists what each place did; the
  resident engine's wake-up and wait logic is unchanged.
- **Shared setup.** `worktree_setup_command` runs once per new tree and may
  now run in two trees at once; a project whose setup cannot (a shared
  cache that locks) sets `parallel_tasks = 1`. Tests that bind fixed ports
  or share one database collide the same way; `agent_test_postgres`
  already gives each step its own login.

**Not proposed:**
- *Several engine processes per project*, each holding a place lease
  instead of the engine lock. Recovery at startup assumes no other engine
  runs the project, and a Stop or a command would have to find the right
  process. It buys nothing threads do not, on one machine.
- *The engine as an event-driven scheduler over worker steps* (no thread
  waits; a step's end advances its task). This is where ADR-0047 leads
  once every step goes to a worker, and it would scale to many projects
  and places. It is a rewrite of the workflow runner; the places above can
  move onto it later without changing a rule in this proposal.

## 6. Workers

- **One step per worker stays** (ADR-0047 §9). Several tasks at once on
  workers means several workers; each task stays on its worker
  (`pinned_worker_id`), as today. With `steps_run_on = engine` (the
  default) the engine's machine runs the steps itself and
  `max_parallel_tasks` is its bound.
- **A worker with several slots** (`foreman worker --slots N`, each slot its
  own checkout) is cheaper than several workers on one machine, but is not
  needed to start. Filed last.
- **Waiting for a worker keeps the place.** A task whose pinned worker is
  away waits, as today, and holds its place; the others go on.

## 7. What the board shows

The design (`docs/design/dashboard-v7/README.md`, "A task's Status" and
"Work") assumes one running task. Proposed wording, for the owner to
correct (open question 5); it goes into the design before it is built
(ADR-0020):
- **The Work line** names each running task while there are two or three:
  "Working · FOR-65 Develop, FOR-66 Test"; above three, "Working · 4 tasks",
  the names on hover. `sprint_work_status` returns the list
  (`foreman/services/work_status.py`).
- **A task waiting its turn** keeps "Waiting · Develop" with the reason on
  hover: "All 3 places are taken" (where today it says "Foreman runs it
  after FOR-53"), "Waits for FOR-53: both change docs/guide/" (an overlap),
  "Runs alone; waits for FOR-53 and FOR-54" (the `alone` label), "Claude
  Code runs 2 steps at once here" (a backend cap).
- **A task waiting to merge** reads "Waiting · Merge", "FOR-60 merges
  first" on hover.
- **The project's settings** show `parallel_tasks` beside the ceiling
  ("1 to 3 on this server").
- **A task's Activity** already records each step; an update that sent a
  task round again is already an event (`engine.branch_sync`,
  `engine.merge_retest`), shown as "Brought up to date with main; tested
  again".

## 8. Risks

- **Collisions cost more than they save** on a project whose tasks all
  touch the same few files. The measure: merge conflicts and updates per
  task, already events. Setting `parallel_tasks` back to 1 is the remedy,
  and the proposal keeps 1 the default.
- **Retest and re-review costs** (section 3) grow with the number of
  places. With three places, a small task may be reviewed up to three
  times. Open question 4 is how much of that to keep.
- **A task at a gate ages** while the others merge. With `human` merge
  approval, a slow approval means more updates for that task.
- **Threads in the engine** bring the usual hazards: a shared object
  without a lock. The parts shared today (the store, the process registry,
  the runners' state) are listed in build task 6 and each gets a test.
- **Machine load.** Three agent sessions, three test runs and three
  worktree builds at once. The operator's ceiling bounds it.

## 9. Resources that tasks share (added 2026-12-07, after the owner's direction)

The owner: "many tasks can be developed in parallel but may depend on a
single resource for testing", and: "do not hyperfocus on our use case. May
be training AI models using a Ray cluster or distributed independent workers
or many other things." Sections 1 to 8 bound parallel work by places and by
file overlap, and name three limits one at a time (one merge, a backend's
steps, one step per worker). They say nothing of what a project has a fixed
amount of. This section is the general rule; those three become cases of it.

**What a resource is.** Anything outside the task's working copy that a step
uses and that is not unlimited: a device or a screen an application is
driven through, a licence, a test environment, a database, a fixed port, a
GPU, a cluster's queue, an API with a rate limit, a model subscription's
usage window, a deployment target. The roadmap's stage 4 already has
"resources" as things recorded (where it lives, who made it, how to remove
it, a reference to its secret). It is the same record: one registry, and each
resource says **who decides its use**:

| Who decides | Meaning | Examples |
|---|---|---|
| nobody | recorded only; any number of steps use it | a bucket, a service account |
| Foreman | a number of holders at once (1 is exclusive); Foreman queues the steps that ask | a screen, a licence seat, a staging environment, the merge of a project, a backend's steps, a worker's one step |
| a manager outside | Foreman does not count; it submits a request and follows it (`shared-compute-through-a-cluster-manager.md`) | a Ray, Slurm or Kubernetes cluster the company's people also use |

**Where it lives** (the owner: "both"). A resource belongs to the server, to
a project, or to a worker's machine. A worker's are declared when it is
enrolled or changed (`foreman worker ... --resource name=1`), a project's and
the server's in settings (the server's are host-level, ADR-0017). A
project names the resources it may use; one that several projects name is
shared between them, which holds today with one task at a time: two projects'
engines on one server can already want the same machine or environment.

**How a step asks.** Three ways, from coarse to fine:
1. *Declared on the step.* A workflow step (or its role) lists what it needs,
   and a task's label can add to it. The engine takes all of a step's
   resources together, in one fixed order, before the step starts, and gives
   them back when it ends, however it ends. Where a resource is a worker's,
   taking it also picks the worker.
2. *Held by the agent for one command.* `foreman resource hold <name> --
   <command>`, with a time limit: for a step that needs the resource in
   short bursts, so that it is free in between. First come, first served.
3. *Submitted as a job* to a manager outside, with a request for what it
   needs. Foreman records the job on the task (waiting, where, how long, log,
   result) and enforces the task's limits on it. The step, or the task, waits
   without holding a place when the wait is long (open question 9).

**Rules that keep it sound.**
- A hold is a lease in the table the engine lock and the task leases use: it
  has a holder (task, run), a time limit and a heartbeat, and it is given
  back when the holder's run ends or is lost. Nothing is held by a dead step.
- A step takes all it declared or none, in a fixed order; a command's hold
  inside a step may not ask for a resource the step would have to wait for
  while holding another (refused, with the reason), so two tasks cannot wait
  for each other.
- A waiting task keeps its place, and reads why on the board and in `foreman
  board`: "Waiting · Test", "the staging environment is in use by FOR-40".
- The task choice prefers a task whose next step needs nothing that is taken.
- Foreman records how long each step waited for each resource, so a person
  sees which one bounds a project, and whether a second one would pay.
- Where a thing can be made per task instead (a database per test run, a
  port from the task's own range, a container), that comes first; a counted
  resource is for what cannot be copied.

**What becomes a case of it:** the merge lease of section 3 (a project's
resource, one holder), `max_parallel_steps` of section 4 (a server's
resource per backend), one step per worker of section 6 (a worker's resource;
"slots" is its number), and a deployment target's approval (stage 4 and 8).
The spent usage window stays its own thing: it is a time to wait for, not a
number of holders.

## Open questions for the owner

1. **Tasks with no plan**, and so no expected files: may they run together
   (proposed; collisions are paid at merge), or does a task run in
   parallel only once a plan step has listed its files?
2. **Sprint order:** is it only the order tasks start in (proposed), or
   does a task wait for the ones above it in the sprint unless a person
   says otherwise?
3. **"Run next"** when every place is taken: does it wait for a free place
   (proposed), or take one place more than `parallel_tasks`?
4. **After an update with no conflict**, does a task go through review and
   the merge gate again (ADR-0026, proposed to keep at first), skip them
   when its own diff is unchanged, or skip them when the update touched
   none of its files?
5. **The wording on the board** (section 7), and whether the Work line
   names each running task or counts them.
6. **The defaults:** `parallel_tasks = 1` per project and
   `max_parallel_tasks = 3` per server (proposed), or another default for
   Foreman's own project once the work is built?
7. **A worker with several slots:** wanted soon, or only several workers?
8. **Resources (section 9):** one registry for what stage 4 records and what
   steps wait for (proposed), or two separate things?
9. **A step that waits long for a job outside** (a training run of hours):
   does its task keep its place (simple; proposed at first) or give it back
   and take one again when the job ends?

## The build order

Each item is one task, safe to merge on its own. Items 1 to 5 change
nothing a user sees at `parallel_tasks = 1`; item 6 turns parallelism on.
These are the tasks to file, as they stand.

1. **A Stop or a steer ends only the processes of its own task** (refactor).
   The process registry in `foreman/runner/process.py` keys each process
   group by the task it was started for, and `terminate_task(task_id)` ends
   one task's. A user's Stop (`foreman/engine/orchestrator/passes.py`,
   `_poll_commands`) and a steer (`foreman/engine/resident/commands.py`) use
   it; a shutdown and a lost lock still end all.
   *Criteria:* a test registers two groups for two tasks and Stops one: the
   other is alive. The suite passes unchanged.
2. **A backend's spent usage window holds only that backend's steps**
   (feature). `QuotaPauseError` (`foreman/engine/errors.py`) carries the
   backend; the resident engine (`foreman/engine/resident/base.py`) keeps a
   wait per backend; the selector's `needs_model` becomes "needs a backend
   whose window is spent", read from the next step's role.
   *Criteria:* a test spends the Codex window and a task whose next step is
   Claude Code's runs; one whose next step is Codex's waits, and runs when
   its reset time comes. The engine log names the backend.
3. **The worktree reclaim spares every tree whose task holds a lease or has
   a running run** (fix). `enforce_worktree_limit`
   (`foreman/repo/worktrees.py`) is given the tasks in use and never
   removes their trees, clean or not.
   *Criteria:* a test with a cap of 2, two leased tasks with clean trees and
   a third task starting: neither leased tree is removed, and
   `engine.worktree_limit_exceeded` is recorded.
4. **Merges of one project are taken one at a time** (feature). `_merge`
   (`foreman/engine/builtins/merge.py`) holds a project lease
   (`resource_type = "merge"`) from the preflight to the landed commit, and
   a merge that cannot take it waits, in the order tasks reached the merge
   step.
   *Criteria:* a test with the merges of two branches started together
   from two threads: they land one after the other, the second after being brought
   up to date and tested again, and the integration worktree is clean
   after.
5. **The task choice returns every task that may start, and why the others
   may not** (refactor). `TaskSelector` (`foreman/engine/selection.py`)
   gains a pure function from the sprint's tasks, the tasks under way and
   the number of free places to the tasks to start and, for each skipped
   one, its reason (`places_taken`, `depends_on`, `overlaps`, `alone`). It
   implements section 2's rules on expected files (`foreman/engine/plan.py`)
   and the `alone` label. `select_next_task` uses it with one place.
   *Criteria:* unit tests for each rule, including a directory prefix
   overlap and a dependency chain; the suite passes unchanged.
6. **The engine runs up to `parallel_tasks` tasks at once** (feature;
   needs 1, 3, 4 and 5, and the owner's answers to questions 1 to 3). The
   project setting `parallel_tasks` (default 1) and the host-level
   `max_parallel_tasks` (default 3) in `foreman/domain/settings.py`; the
   pass (`foreman/engine/orchestrator/passes.py`) fills free places, each a
   thread with its own store connection and task lease; a task at a gate
   holds its place (ADR-0039 rule 1 amended); "Run next" takes the next free
   place; a `parallel_tasks` at or above `max_live_worktrees` is refused on
   save. The ADR is marked accepted, and `docs/guide/` gets a topic on
   running several tasks at once.
   *Criteria:* an integration test with a fake runner and
   `parallel_tasks = 2`: two tasks' steps overlap in time, a third waits;
   a task stopped at the merge gate keeps a place and the other runs; a
   user's Stop on one leaves the other's step running; with
   `parallel_tasks = 1` the existing engine tests pass unchanged.
7. **The board shows several running tasks and why a task waits** (feature;
   needs 5, 6 and the owner's answer to question 5). The design's README is
   updated first with the wording settled; then `sprint_work_status`
   (`foreman/services/work_status.py`) returns every running task, the task
   payload carries the selector's reason, and the Work line and the task's
   Status (`frontend/src/pages/sprint/taskStage.js`,
   `frontend/src/pages/shared/workWords.js`) show them; the project's
   settings show `parallel_tasks` and its ceiling.
   *Criteria:* frontend tests for each wording; screenshots at 1440 and 390
   of a sprint with two tasks running and one waiting for a place.
8. **A cap on one backend's steps at once** (feature; needs 2 and 6).
   Host-level `max_parallel_steps`, per backend, default unlimited; a task
   whose next step would pass it waits, keeping its place, with the reason
   shown as in item 7.
   *Criteria:* a test with a cap of 1 for Claude Code and two places: the
   second Claude Code step starts only when the first ends, while a built-in
   step of the other task runs.

The resources of section 9, each safe on its own; R1 to R3 are useful with
one task at a time, because projects on one server already share machines:

- **R1. A registry of resources** (feature): a table and store, at the
  server, a project or a worker; `foreman resource add|list|show|remove`,
  `foreman worker ... --resource`; who decides its use, and its number.
  *Criteria:* resources of the three places listed with their holders; a
  worker's resource goes when the worker is removed.
- **R2. A step declares what it needs and the engine holds it** (feature;
  needs R1): the workflow step's `needs`, taken together before the step and
  given back at its end, a crash included; a step that cannot take them
  waits, and `foreman board` says for what and who holds it.
  *Criteria:* two projects' engines and one resource of one holder: their
  steps take turns; a killed holder's lease lapses and the other goes on.
- **R3. An agent holds a resource for one command** (feature; needs R1):
  `foreman resource hold`, with a time limit, queued first come first
  served, refused when it could make two tasks wait for each other.
- **R4. The merge, a backend's steps and a worker's step are resources**
  (refactor; needs R2 and items 4 and 8, or replaces their mechanism).
- **R5. Waits are recorded and shown** (feature; needs R2; the wording goes
  into the design first): time waited per resource, on the task's Activity
  and in a project's resources view.
- **R6. A job submitted to a manager outside** (feature; its own ADR; the
  roadmap's shared compute): later.

Later, filed when wanted (open questions 4 and 7):
- **A route for an update with no conflict** that skips review and the gate
  when the branch's own diff is unchanged, if the owner chooses it.
- **A worker with several slots,** each its own checkout.
