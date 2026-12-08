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
  task, and a task at a gate holds the queue.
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

`foreman board <project>` says how many places are in force and lists every
task with a step running:

```
Places: 2 at once (parallel_tasks=2; up to 3 on this server)
Running (2): FOR-65 develop, FOR-66 test
```

`foreman board --json` gives the same as `places` and `running`.

## Places

A task holds a place from its start until it is done, cancelled or blocked
by a failure.

- **A task at a gate keeps its place** (a merge approval, a plan approval,
  an agent's question): ADR-0039's rule 1 becomes "it holds its place, not
  the queue". The other places go on. Its branch ages while it waits; the
  next merges bring it up to date and send it round test and review again.
- **A task whose step waits for a resource** (`needs`, `docs/guide/resources.md`)
  or for a backend whose usage window is spent keeps its place, and starts
  again when it may.
- **A paused task gives its place back** (ADR-0043), and so does one blocked
  by a failure.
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
collision is found at merge. Sprint order is the order tasks start in, not
a dependency. Merges are taken one at a time, as the project's `merge`
resource (FOR-251), in the order tasks reach the merge step.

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
| A shutdown signal | Reaches the main thread only. It is noted first (`process.note_shutdown`, also on a lost lock), so a place whose agent or test run is ended by it raises `EngineShutdown` and its run is settled as stopped, not failed. |
| Worktrees | Adding a tree and reclaiming trees hold the repository's lock (`repository_lock`); a tree's `worktree_setup_command` runs outside it, and so may run in two trees at once. |

Each has a test in `tests/test_parallel_tasks.py`.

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
  above lists them all. Showing several, and why a task waits, is ADR-0051
  build item 7.
