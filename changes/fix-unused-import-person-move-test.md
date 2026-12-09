# An unused import is removed from the test of a person's move

- `tests/test_person_move_subject.py` imported `subprocess` and did not use it, which fails `ruff check`. The engine's test step did not catch it: the engine was still running the test command it had read before `ruff` was added to it.
