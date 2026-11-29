The CLI smoke tests install only into the interpreter running them

- `tests/test_cli.py` installs Foreman (editable) only when the suite runs in the checkout's own `venv/`. Run under a second Python's virtualenv in a worktree whose `venv/` linked to the operator's, it repointed the operator's install at the worktree, and `foreman` stopped importing once the worktree was removed.
- A worktree with no virtualenv now runs `test_cli.py` instead of erroring.
