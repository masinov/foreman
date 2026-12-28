# Running several tasks of a project at once

A project's engine runs one task at a time unless the project asks for more
(ADR-0051, built in FOR-253). This topic says how to turn it on, what runs
together and what does not, what the engine shares between the tasks it
runs, and what to watch.

## Turning it on

```
foreman config <project> --set parallel_tasks=2
```

- `parallel_tasks` (default 1) is how many of the project's tasks may be
  under way at once. With 1 the engine is the one ADR-0039 describes: one
  task, and a task at a gate holds the queue. A task that asked a question,
  or is blocked, does not: it gives the place back and holds only what
  conflicts with it (below, "A task waiting for a person").
- `max_parallel_tasks` (default 3) is the operator's ceiling on it: a
  project's `parallel_tasks` above it is cut to it. It is a host-level
  setting (ADR-0017): only `foreman config` at a terminal changes it, since
  it is the machine's capacity and the model subscription's, not a
  project's.
- With `parallel_tasks` above 1, a value at or above `max_live_worktrees`
  is refused when it is saved (and so is a `max_live_worktrees` lowered to
  it): every running task keeps its worktree, and the reclaim must have a
  tree that is no running task's to take. `max_live_worktrees = 0` (no cap)
  allows any number.

Either may be changed while the engine runs: it counts from the next time the
engine chooses a task. Raised from 1, that is when the running task stops;
lowered, the running tasks go on and no other starts beyond the new number.

`foreman board <project>` says how many places are in force and lists every
task with a step running:

```
Places: 2 at once (parallel_tasks=2; up to 3 on this server)
Running (2): FOR-65 develop, FOR-66 test
```

`foreman board --json` gives the same as `places` and `running`.

## Places

A task holds a place from its start until it is done, cancelled, blocked or
waiting for an answer to its agent's question.

- **A task at a gate keeps its place** (a merge approval, a plan approval):
  ADR-0039's rule 1 becomes "it holds its place, not the queue". What a
  person approves there is a commit, and work that lands ahead of it changes
  what would merge. The other places go on. Its branch ages while it waits;
  the next merges bring it up to date and send it round test and review
  again.
- **A task whose step waits for a resource** (`needs`, `docs/guide/resources.md`)
  or for a backend whose usage window is spent keeps its place, and starts
  again when it may.
- **A paused task gives its place back** (ADR-0043), and so do one blocked
  and one waiting for an answer (below).
- **"Run next" takes the next free place, and waits for one**: it never
  starts a task beyond `parallel_tasks` (ADR-0039 rule 5 amended).

## Which tasks run together

A task starts only when it conflicts with no task under way (ADR-0051
decision 3; `foreman/engine/selection.py`, `choose_tasks`):

- one depends on the other, directly or through a chain;
- their plans' expected files overlap (a shared path, or a directory and a
  path under it);
- either carries the project label `alone` (a migration, a dependency
  upgrade, a rename across the repository).

A task without a plan has no expected files: it runs beside others, and a
collision is found at merge.

A task can carry `alone` only when its project's `labels` setting names it
(ADR-0041). A new project, from `foreman init` or the dashboard, names it
(FOR-256); then `foreman task edit <task> --label alone` gives it to a task.
A project made before is not changed, nor by running `foreman init` again.
Its owner adds the label in the project's settings on the dashboard, or at a
terminal; there `--set labels=` replaces the whole setting, so first read the
labels it has and give them again beside `alone`:

```bash
foreman config <project-id>
foreman config <project-id> --set 'labels={"alone": "nothing else runs beside it: a schema migration, a dependency upgrade, a rename across the repository"}'
```

## A task waiting for a person

ADR-0053 decision 6 (FOR-268), amending ADR-0051 decisions 2 and 3: a task
that asked a question, or is blocked (by a failure, a limit, a person's
Block), **holds no place and still counts in what conflicts**. A task that
depends on it, directly or through a chain, or whose expected files overlap
its own does not start; every other task goes on. Before, a
question held a place as a gate does (so with one place it stopped the
project), and a task blocked by a failure counted in nothing, so a task
overlapping it could start.

- **What it waits for goes on** (FOR-292, finding FOR-F122). A task blocked
  before it ever ran (a person's Block on a queued task, a cancelled
  dependency) that depends on a To do task does not hold that task: it
  starts, as it did before FOR-268.
- **`alone` is about what moves.** A task labelled `alone` must see nothing
  else move while it runs, and a waiting task does not move, whether it
  never ran or stopped on a failure. So a waiting task does not hold a task
  labelled `alone`, and a waiting task labelled `alone` holds no other task.
  When it goes on it is a candidate again and waits, as `alone`, for every
  task under way; a task under way labelled `alone` still holds it.

- **When the person has answered or unblocked it**, it is part-way again and
  takes the next free place before any task that has not started.
- **A block's scope.** A block holds its task (`task`, the default) or the
  project's queue (`project`): then nothing new starts until it ends, and
  tasks part-way go on. A question may ask for the project's scope
  (`"scope": "project"` in its record) when its answer concerns every task;
  the engine gives it to a `resource_refused` block (a resource a workflow
  step needs that the project can no longer have, which every task reaching
  the step would meet); every other block the engine makes is the task's.
  A person changes it with `foreman task scope <task> task|project` or
  `POST /api/tasks/{id}/block-scope`; who set it and when is on the block's
  record (`docs/guide/a-blocks-record.md`). A paused task's block holds
  nothing.
- **The old behaviour**, a question that stops the project, is a question
  of the project's scope: ask for it, or set it.

## Why a task waits

Each time the engine chooses what to start it records, for every To do task
it passed over, why, in `task_start_waits`: `places_taken` (every place is
taken, by the tasks named), `depends_on`, `overlaps` (with the paths),
`alone`, `queue_held` (a block of the project's scope, or, with one place,
a task at a gate, holds the queue), or `new_code` (the engine starts nothing
more until the tasks named end and it restarts onto newer code, ADR-0058,
whether a place is free or not). A dependency, the `alone` label, or an
overlap with a blocked or asking task is named before a full place and before
the restart, and so is a held queue. With one place the restart is not
recorded: the running task does take the only place, and the engine restarts
as soon as it ends. An engine that stops or starts removes `new_code`.
The record changes only when the reason does, so its `since` is when the task
began to wait for it, and an unchanged choice writes nothing (a write wakes
every resident engine). `foreman board` prints it:

```
- task-c | feature | Task c | waits=depends on FOR-1, not done, or is in a dependency chain with it (since ...)
- task-d | feature | Task d | waits=its expected files overlap those of FOR-1 (foreman/shared.py) (since ...)
```

and `foreman board --json` and the task's API payload carry it as
`start_wait`. The dashboard says every reason on the task's row in the sprint's
To do list and on its card ("After FOR-1, same files", "After FOR-1 and a
restart"), and `new_code` in a "Waits" row in the task's Details too. Sprint order is the order tasks start in, not
a dependency. Merges are taken one at a time, as the project's `merge`
resource (FOR-251), in the order tasks reach the merge step; a sprint's
checkpoint, changelog and copies are committed in the same turn (FOR-258).

## Inside the engine

The project's one engine keeps its lock, its startup maintenance and its
resident loop. With more than one place its pass is a scheduler in the
engine's main thread (`foreman/engine/orchestrator/places.py`): it fills
free places with the tasks the selector allows
(`TaskSelector.select_for_places`), each place a thread that runs one task
to its end or its stop, and ends when no place runs and nothing more can
start. A task whose step parks (a merge waiting its turn, a resource taken)
gives its thread up and is placed again when it may go on.

What the threads share, and how each is kept safe:

| Shared | How |
|---|---|
| The store | Not shared: each place has an orchestrator of its own (`open_place`) on a `ForemanStore` of its own, with its own connections, its own open transaction and its own fences. The engine's store is the main thread's only. |
| The task's lease | Taken by the main thread, handed to the place (`TaskLeases.hand_over`) with its fence, and handed back when the place ends, so a Stop, a steer or a failure is settled under the lease the task ran under. |
| The process registry | One list under a lock; each process is keyed by the task whose `task_scope` started it, a context variable and so per thread. A Stop or a steer ends its own task's processes; a shutdown ends all. |
| The runners and the built-in executor | Shared; they keep nothing of a run outside the generator a run returns. |
| The engine's commands | Read by the main thread only. A steer or a shutdown is posted in the place's mailbox; the place's step reads it at its next command poll, ends its own processes and stops, exactly as with one place. A user's Stop is read by the place itself, from its own store. |
| A person's Block | On a task whose step is running it waits on the task (`block_requested`), and the place that runs the task applies it before the next step. The main thread applies one only to a task no place is running (its step was cut), since a place's next save would undo it. |
| A shutdown signal | Reaches the main thread only. It is noted first (`process.note_shutdown`, also on a lost lock), so a place whose agent or test run is ended by it raises `EngineShutdown` and its run is settled as stopped, not failed. |
| Worktrees | Adding a tree and reclaiming trees hold the repository's lock (`repository_lock`); a tree's `worktree_setup_command` runs outside it, and so may run in two trees at once. |

Each has a test in `tests/test_parallel_tasks.py`.

The tasks' worktrees also share **git's stash**, which is one list for the
repository. An agent's `git stash` is refused in a task's tree (FOR-321), with
a message that says to use a temporary commit; `git stash list` and `show`
work. Your own `git stash` in your checkout works as always.
`tests/test_stash_guard.py` has the tests.

## What to watch

- **Shared setup and fixed ports.** `worktree_setup_command` may run in two
  trees at once, and two tasks' tests run at once. A setup that locks a
  shared cache, or tests that bind a fixed port or share one database,
  collide: give each task its own (a port from its range, a database per
  test; `agent_test_postgres` gives each step its own login), declare the
  single thing as a resource, or set `parallel_tasks = 1`.
- **Updates cost.** Every merge but the first in a round sends the other
  branches back through test and review (`engine.branch_sync`,
  `engine.merge_retest`). A project whose tasks all touch the same files
  gains little.
- **Cost limits** are checked when a step starts: steps already running can
  together pass the sprint's limit.
- **Machine load.** Several agent sessions, test runs and worktree builds at
  once; `max_parallel_tasks` bounds it, and `foreman resource
  max-parallel-steps <backend> <N>` caps how many of one backend's steps
  run at once on the server (a task over it waits in its place;
  `docs/guide/resources.md`).
- **The dashboard** still names one running task on its Work line; the board
  above lists them all, and why each To do task waits. Showing several, and
  why a task waits, on the dashboard is ADR-0051 build item 7 (the views are
  drawn first, `docs/design/navigation-draft/`).
