# CI is green again: tests read Postgres times on Python 3.10, and engine tests wait for the doorbell

- Two tests (`tests/test_store_engines.py`, `tests/test_findings.py`) read a time Postgres returned (`…Z`) with `datetime.fromisoformat`, which Python 3.10 cannot read. They now turn `Z` into `+00:00` first, as Foreman's own readers do. The `python (3.10, sqlite)` job, which also runs the Postgres cases, had failed on every run since FOR-170.
- Four engine tests in `tests/test_serve.py` failed now and then on Postgres. They write from another connection during a fake clock's tick, and on Postgres the engine hears of a write only when its `NOTIFY` arrives, a moment later. They now wait for the notice (`_heard`) before the engine's next check.
