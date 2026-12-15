# ADR-XXXX: How a step with no task is queued, leased and held for a worker

- Status: accepted
- Date: 2026-12-15
- Builds on: ADR-0047 (central server and workers), ADR-0051 (several tasks at once, shared resources), ADR-0053 (workflows on record, sprint workflows)

## Context

A sprint runs through a workflow (ADR-0053 decision 1) and can run a command
step (`_builtin:command`) or a test step (`_builtin:run_tests`) on the default
branch's head (`sprint_checked`, FOR-280). FOR-278 allowed `runs`, `events`,
`worker_steps` and `gateway_usage` to carry a sprint's workflow instance
(`instance_id`) with no task (`task_id` null), while leaving sprint checks
running on the server and refusing resource holds from taskless steps ("holds
are a task's for now").

Projects whose tests can only run on a worker — for example a desktop
application that needs its own machine, screen and licence — need the sprint's
check to run on a worker just as a task's test or command step does, carrying
the project's `worker_labels` and holding any declared shared resources. That
raises four design questions that constrain later sprint-level steps (including
future sprint-level agent steps):

1. How a step with no task is queued and pinned to a worker.
2. How resources are held, renewed, waited on and given back when there is no
   task.
3. How a missing or lost worker behaves for a sprint step.
4. How a worker from before this change behaves when offered such a step.

## Decision

1. **Queuing and pinning (`worker_steps`).**
   A sprint's command or test step uses the same `worker_steps` table and
   `WorkerStepRunner` / `WorkerCommands` path as a task's, with
   `task_id = NULL`, `instance_id = <sprint's workflow instance id>`,
   `backend = "command"`, and `labels = settings.worker_labels`.
   - Unlike a task, a sprint step has no task session or branch worktree, so it
     does not pin to a previous worker (`last_worker_of_task`).
   - When the step holds a worker's resource, `pinned_worker_id` is set to that
     resource's worker (`worker_held_by_instance`); otherwise `pinned_worker_id`
     is `NULL` and any matching worker may take it.
   - The server opens a detached check tree at the default branch's head
     (`WorktreeManager.check_tree`) and serves it with `accepts_commits = False`
     (`mode = "copy"`). On the worker it runs in a throwaway copy under the
     instance id and is removed when the step ends; nothing is committed back.
   - A sprint step receives no `FOREMAN_TASK_BASE` (it checks the default branch
     itself).
   - Before starting a new check run, the engine settles any stale running runs
     and cancels any stale queued/running `worker_steps` for that sprint
     instance so an engine crash leaves no orphaned step leased.

2. **Resource holds and waits belong to a task or a sprint's workflow instance (migration 77).**
   Rather than keeping resource holds task-only — which would break mutual
   exclusion between a sprint check and other projects' tasks sharing a device,
   screen or staging environment, and would prevent pinning a sprint check to
   the worker that owns a worker resource — `leases` and `resource_waits`
   follow the same ownership rule migration 74 established for `runs`, `events`
   and `worker_steps`:
   - `leases` gains `instance_id REFERENCES workflow_instances(id)` (with an
     active-resource index and the existing `rows_belong_to_their_instance`
     trigger).
   - `resource_waits` gains `instance_id REFERENCES workflow_instances(id)`,
     allows `task_id` to be `NULL` under
     `CHECK (task_id IS NOT NULL OR instance_id IS NOT NULL)`, enforces one
     open wait per `(task_id, kind)` for tasks and one per `(instance_id, kind)`
     for sprint instances, and shares the same `rows_belong_to_their_instance`
     trigger.
   - FIFO wait ordering (`_waits_ahead`) counts every open wait of any other
     task or sprint instance ahead of the caller, so tasks and sprints share
     resources fairly across projects.
   - A sprint check step (`_builtin:run_tests`, `_builtin:command`) may declare
     `needs` in its workflow; non-check sprint steps still take no `needs`.
   - While a sprint check holds resources, a dedicated background heartbeat
     (`ResourceLeaseHeartbeat`) renews them on a timer (`TASK_LEASE_HEARTBEAT_SECONDS`)
     so long checks do not lose their holds, and a `finally` block stops the
     heartbeat and releases both step holds and any leftover command holds.
   - When a required resource is held by another task or sprint, the sprint
     does not fail or block: it records an open wait and an
     `engine.resource_wait` sprint event, keeps its step, and ends the pass
     with `stop_reason = "waiting"`. Once the resource is free, the next pass
     takes it, records `engine.resource_waited`, and runs the check.
   - Command-level holds (`foreman resource hold`, `/worker/steps/{id}/holds/{action}`)
     now work for sprint steps as well as task steps, attaching their leases,
     waits and events to the sprint's workflow instance and running run.

3. **Missing or lost workers.**
   - With no worker matching the step's labels (or pinned worker), the step
     stays `queued` and waits as a task step does, emitting a waiting line
     naming the labels (and pinned worker, if any) on the sprint's run after
     `SAY_WAITING_AFTER_SECONDS`. When a matching worker arrives, the check
     runs. A shutdown signal, engine shutdown command, or sprint block cuts the
     wait, cancels the worker step, settles the run as `killed`, and releases
     all resource holds.
   - A worker whose step lease expires mid-check is declared `lost` and retried
     up to `max_infra_retries` times while the sprint stays at its step (never
     recorded as a check failure and never filing a fix task). When retries are
     exhausted or a worker is revoked/stopped mid-check, the sprint stays at
     its step and is blocked with the reason; unblocking runs the check again.

4. **Compatibility with workers of the version before.**
   - No breaking change is made to the worker HTTP protocol.
   - A worker from immediately before this change (post-FOR-278) already uses
     `task_id or instance_id` as its checkout key and runs `command` steps in a
     throwaway copy, finishing cleanly.
   - A worker from before FOR-278 ignores `instance_id` and opens the copy
     checkout with `task_id = ""` (slugged to `x` under `copies/<project>/x`),
     runs the command, removes the copy and finishes cleanly.
   - An older worker lacking the `command` backend returns a `PreflightError`
     naming the missing backend, closes its checkout and finishes the step so
     nothing is left running or leased, and the sprint blocks at its step with
     that message.

## Consequences

- Projects whose tests only run on a worker can use `sprint_checked` (or a
  custom sprint workflow with `_builtin:command` and its own full-suite
  command) with `tests_run_on = "worker"` or `steps_run_on = "worker"`.
- Future sprint-level agent steps inherit the exact same queuing, worker
  pinning, resource leasing/waiting, and command-hold machinery without another
  schema change.
- Engines of the version before continue writing `task_id` with
  `instance_id = NULL` to `leases` and `resource_waits`, which remains valid
  after migration 77.
