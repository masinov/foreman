# Judge the merged commit, guard frozen updates with BEGIN IMMEDIATE, and catch git 2.26+ rebase picks

- `_builtin:merge` preflight, change-file merge message, and ADR check now inspect the exact commit being merged instead of reading the live branch tip; commits made while merging or after gate approval record `engine.merge_retest` and route back to test cleanly instead of failing as a blocked merge or abandoning commits.
- `update_task_engine_state` now runs its read-merge-write inside a `BEGIN IMMEDIATE` SQLite transaction (`_write_immediate`), `_nested_state` bounds full content hashing on large untracked nested repositories, and `docs/MANUAL.md` / `ADR-0041` reflect these rules.
- The branch-leak check now treats git 2.26+ and `rebase -i` pick operations (`rebase (pick)`, `rebase (reword)`, `rebase (edit)`, `rebase (squash)`, `rebase (fixup)`, `rebase (continue)`) in the task worktree as commits made there while still keeping rebases onto a moved default branch clean.
