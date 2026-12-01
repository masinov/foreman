# Resolve engine run-task keys, clean up deleted task/sprint artifacts, and preserve merge waivers across main moves

- `foreman engine run-task <project> <key>` now resolves a task key to its internal task ID before queueing the engine command instead of failing with a foreign-key error (and `EngineService.start_agent` passes the resolved `task.id`).
- Deleting a task now removes `refs/foreman/frozen/<task>/` keep-refs alongside its worktree, and deleting a sprint cleans up every sprint task's worktree and frozen keep-refs; any cleanup failure is returned as a warning naming what was left behind without aborting deletion.
- Merge waivers now stay valid after `foreman task unblock` when the default branch moves and is merged into (or rebased under) the task branch as long as the branch's own diff against the default branch is unchanged, while any edit to the branch's own content still requires a new waiver (and updated `docs/MANUAL.md`).
