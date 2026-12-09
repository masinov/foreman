# A step that is entered runs: the test step and a command step no longer end from an earlier pass

- The reading of a recorded pass, merged with the command step earlier the same day, is removed, with the step field `once_per_commit` and the fact field `reused_from`. The test step and a command step run their command every time a task enters them.
- Why: in five days of the record no test run followed a pass on the same commit (13 of 144 followed a failure, and most of those passed when run again), and which steps a task enters is for the workflow's routes to say, not for a switch on the step (ADR-0054 decision 5, rewritten).
- Kept: a result's fact says `uncommitted` when the tree it ran in had changes that were not committed, or the command changed files git tracks.
