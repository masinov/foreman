# ADR-0051: Several Tasks At Once In One Project

- Status: Accepted (owner, 2026-12-07: "Go with your recommendations", on the
  list of decisions recorded in `docs/directions/several-tasks-at-once.md`).
  Open questions 1 to 4, 6, 8 and 9 are answered as proposed; 5 (the board's
  wording) is settled in the design reference, and 7 (a worker with several
  slots) is not asked for yet
- Date: 2026-12-07
- Amends: ADR-0039 (rules 1 and 5), ADR-0047 §9 ("several
  tasks at once")
- Amended: 2026-12-22, decision 4 (a branch is also brought up to date before
  its test step, as ADR-0026's amendment of that date says)
- Builds on: ADR-0040 §3 (parallel work without collisions), ADR-0026 (a
  branch is current before it is merged), ADR-0041 (labels, path groups, a
  plan's expected files), ADR-0043 (holds), ADR-0017 (host-level settings)
- Evidence and reasoning: `docs/proposals/2026-12-07-several-tasks-at-once.md`,
  which holds the code survey, the alternatives not proposed, the open
  questions and the build order
- Direction: `docs/directions/several-tasks-at-once.md`

## Context

A project's engine runs one task at a time (ADR-0039;
`foreman/engine/orchestrator/passes.py`, `ProjectPass.run_project`, and
`foreman/engine/selection.py`, `TaskSelector.select_next_task`). On
2026-12-07 a small task took about 20 minutes and 2 dollars, and the next
started only after it merged. The machine and the model subscription could
run more. The owner's direction is "either sequential or parallel": not
tasks under way at once with one worked on, which ADR-0039 removed, but
real parallelism.

ADR-0040 removed what made tasks collide (the shared logs) and set three
rules for when several run: overlapping expected files do not run
together, merges are ordered, a resolved conflict goes back through test
and review. What it left open is how many, who sets it, which tasks may
overlap when their files are not known, how a usage limit applies, what the
engine must change to be safe, and what the board shows.

What the code has already: one engine per project (`foreman/engine/lock.py`),
task leases with fencing numbers that the merge checks
(`foreman/engine/leasing.py`, `foreman/engine/builtins/merge.py`), a
worktree per task under a cap (`foreman/repo/worktrees.py`,
`max_live_worktrees`), a branch behind main brought up to date and tested
again before it merges (`_update_behind_branch`), and workers that run one
step each, a task staying on its worker (`foreman/runner/worker_steps.py`).

What is unsafe with two tasks running: a user's Stop and a steer end every
agent process the engine started (`foreman/runner/process.py`,
`terminate_all`, called from `passes.py` and
`foreman/engine/resident/commands.py`); the worktree reclaim may remove a
clean tree whose task is running (`enforce_worktree_limit`); nothing stops
two merges from using the one integration worktree at once; and a spent
usage window stops every backend's steps
(`foreman/engine/resident/base.py`, `_models_back_at`).

## Decision

1. **How many.** A project setting, `parallel_tasks`, default 1: how many
   of its tasks may be under way at once. A host-level ceiling,
   `max_parallel_tasks`, default 3, set by the operator (ADR-0017); a
   project's value above it is cut to it. With 1 the engine behaves as
   ADR-0039 says. A value at or above `max_live_worktrees` is refused.
2. **Places.** A task holds a place from its start until it is done,
   cancelled or blocked by a failure. A task stopped at a gate for a
   decision holds its place (ADR-0039 rule 1 becomes: it holds its place,
   not the queue). A paused task gives its place back (ADR-0043). "Run
   next" takes the next free place and waits for one (ADR-0039 rule 5
   amended).
3. **Who may run together.** A task starts only when it conflicts with no
   task under way. Two tasks conflict when one depends on the other,
   directly or through a chain; when the expected files of their plans
   overlap (a shared path, or a directory and a path under it); or when
   either carries the project label `alone`. A task without a plan has no
   expected files and conflicts only by the other two rules; a collision is
   then found at merge. Sprint order is the order tasks start in, not a
   dependency. The selector skips a task that conflicts and records why.
4. **Merges.** One merge at a time per project, under a project lease
   (`resource_type = "merge"`) held from the merge's preflight to its
   landed commit. Merges land in the order tasks reached the merge step. A
   branch behind the default branch is brought up to date and goes back
   through test, review and the gate (ADR-0026, unchanged). A conflict goes
   back to develop (ADR-0040 §3.6, unchanged).
   *Amended 2026-12-22:* the merge is not the only place a branch is brought
   up to date. Since FOR-315 it is also updated before its test step, without
   the merge lease, since only the task's own worktree changes; a conflict
   there goes back to develop before any test runs. The update at the merge
   stays, for what lands after that (ADR-0026, amendment of 2026-12-22).
5. **The engine.** The project's one engine keeps its lock, its startup
   maintenance and its resident loop. Its pass fills free places, each a
   thread running one task with its own database connection and task
   lease. A Stop or a steer ends only its own task's processes; a shutdown
   or a lost lock ends all. The worktree reclaim never removes a tree whose
   task holds a lease or has a running run.
6. **Usage limits.** A spent usage window holds only its backend's steps;
   the error that reports it names the backend. A host-level
   `max_parallel_steps` per backend, default unlimited, caps how many of
   that backend's steps run at once; a task over it waits in its place.
   The cost limits stay checked when a step starts; steps already running
   can together pass the sprint's limit, and the settings say so.
7. **Workers.** A worker runs one step at a time (ADR-0047 §9, unchanged);
   several tasks on workers means several workers. A task stays on its
   worker; waiting for it keeps the task's place.
8. **The board** names each running task on the Work line, and a waiting
   task's hover gives the reason it waits (places taken, a dependency, an
   overlap with a named task, `alone`, a backend's cap, a merge ahead of
   it). The wording goes into `docs/design/dashboard-v7/README.md` first
   (ADR-0020).

9. **Resources that tasks share** (added 2026-12-07 after the owner's
   direction; the proposal's section 9). A resource is recorded once, at
   the server, a project or a worker, with who decides its use: nobody (it
   is only recorded, the roadmap's stage 4), Foreman (a number of holders
   at once), or a manager outside Foreman (a cluster's; Foreman submits and
   follows a job). A workflow step declares what it needs, and the engine
   takes all of it together before the step and gives it back at its end;
   an agent can hold a resource for one command, with a time limit. A hold
   is a lease with a holder and a heartbeat. A waiting task keeps its place
   and shows what it waits for and who holds it; waits are recorded. The
   merge lease (4), a backend's cap (6) and a worker's one step (7) are
   resources of this kind. It applies with one task at a time too, between
   the projects of one server.

## Open questions (the owner's; answered 2026-12-07 as proposed, except 5 and 7)

1. Whether a task with no plan may run beside others (proposed: yes).
2. Whether sprint order is only a start order (proposed: yes).
3. Whether "Run next" waits for a place (proposed: yes) or exceeds
   `parallel_tasks`.
4. Whether an update with no conflict goes through review and the gate
   again (proposed: yes, as ADR-0026, at first).
5. The board's wording.
6. The defaults: 1 per project, 3 per server.
7. Whether a worker with several slots is wanted soon.
8. Whether what stage 4 records and what steps wait for is one registry
   (proposed: yes).
9. Whether a task that waits long for a job outside keeps its place
   (proposed: yes, at first).

## Consequences

- **Nothing changes at `parallel_tasks = 1`,** and that is the default.
  The first five build tasks are safe at 1 and make the engine correct for
  more; the sixth turns it on.
- **A sprint of small, independent tasks finishes in about a third of the
  time** at 3 places, less the rounds that updates cost.
- **Updates cost.** Every merge but the first in a round sends the
  waiting branches back through test and review. The events that measure
  it exist (`engine.branch_sync`, `engine.merge_retest`,
  `engine.merge_conflict`). Open question 4 decides whether to make it
  cheaper.
- **The engine holds threads.** What they share (the store, the process
  registry, the runners) is made safe and tested in the build tasks.
- **ADR-0039 is amended,** not withdrawn: with one place, its rules are
  exactly what holds.
- **Not adopted,** with reasons in the proposal: several engine processes
  per project; an event-driven scheduler over worker steps (later, behind
  the same rules); a merge queue that tests a trial merge (ADR-0026 rejected
  it); locks on shared files (ADR-0040 rejected them).

## Build order

The tasks, with criteria, are in the proposal's last section:
1. A Stop or a steer ends only its own task's processes.
2. A backend's spent usage window holds only that backend's steps.
3. The worktree reclaim spares the trees of tasks in use.
4. Merges of one project are taken one at a time.
5. The task choice returns every task that may start, and why the others
   may not.
6. The engine runs up to `parallel_tasks` tasks at once.
7. The board shows several running tasks and why a task waits.
8. A cap on one backend's steps at once.

The resources of decision 9 are tasks R1 to R6 of the same section.
