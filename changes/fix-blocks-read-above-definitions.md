A block's record is read above the definitions, as the layers require

- `block_of`, `blocked_kind` and `blocked_kind_counts` move from `foreman/definitions/gate_steps.py` to `foreman/history/blocks.py`. Giving an old block its record reads the task's events, which is the history layer's; the definitions layer imported it from above, against ADR-0032's contract (`lint-imports` failed).
- Nothing changes in what a block is or how it is shown.
- An unused variable in `tests/test_finished_work_kept.py` is removed (`ruff` failed).
