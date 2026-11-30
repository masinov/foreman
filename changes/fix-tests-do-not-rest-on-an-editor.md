# The test suite no longer depends on a git editor

- CI failed on `main` from cfae1c7 (FOR-135) to fe58b1d. One test ran `git rebase -i`, which needs an editor. Foreman's agents run with `GIT_EDITOR=true`, and the worker's test step had inherited it, so the test passed in both; GitHub's runner has no editor. The test now sets its own.
- `tests/conftest.py` gives every test a git editor that fails, whatever the suite was started with, so a test that relies on one fails everywhere and not only in CI.
