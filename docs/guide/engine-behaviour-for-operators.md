# What an operator can count on from the engine

Behaviour that changed what a person running Foreman sees, from sprint 56 and
from the step facts of sprint 62 (ADR-0038). Moved from `docs/STATUS.md` on
2026-11-26.

## What sprint 56 changed

- A cancelled task is never written to or merged by the engine; a blocker
  signal stops the workflow; a crash between steps costs one step.
- Completion evidence states facts tied to the branch head (tests, review,
  and the criteria an approving review covers) and has no score (ADR-0018).
  The criteria judge was removed on 2026-11-19.
- Guidance written for a task reaches its next agent step and shows as
  waiting or read.
- Retries continue the interrupted session; a quota stop needs the CLI's
  own notice or wording; a pause survives an engine restart; `foreman run`
  answers engine commands; a crash of `foreman serve` exits non-zero.
- Autonomous mode works inside a per-task worktree and degrades, not
  blocks, when the agent does not name its task.
- The database refuses statuses and types outside the vocabulary.

## Step facts from the repository (2026-11-24)

- A step's panel says what it did to the repository (ADR-0038, sprint 62
  slice 4). Only steps run after this change have Changed, Main before and
  Brought in; Session works for every run. A path in Changed is text: the
  Changes tab cannot be opened at a file.

## A spent usage window holds only the agent steps (FOR-F4, 2026-12-07)

- When a backend's usage window runs out, the resident engine no longer waits
  for the reset for the whole project. It goes on with the steps that need no
  model (tests, merge, done), starts no task, and a task at an agent step
  waits there for the reset.
- `foreman engine retry <project>` lifts the wait once the account serves
  again (MANUAL §15, "Backend quota exhaustion").

## A review runs the change's tests, and a refused review is done again (FOR-221, 2026-12-07)

- The `code_reviewer` step now builds and runs what it reviews. In its
  sandbox it reads the change and runs the tests that cover it (or the
  project's `test_command` when it cannot tell which), and its verdict lists
  each test command it ran with the result, under `tests`. An approval that
  lists none, or lists one the review did not run, is refused.
- It runs on the project's `default_model` (no longer a fixed smaller
  model), with up to 30 minutes and 15 USD. Expect a review to take minutes
  and to cost about what a test run on that model costs. A project that wants
  a cheaper review names a model in its own copy of the role.
- When a review guard refuses a review (a command cited or listed that did
  not run, no tests listed, a criterion missing, an approval of a cut diff
  with no file opened), the review is done once more with the guard's reason
  in its prompt, and may run and read what it needs. The task page shows the
  reason under "Asked to review again". Only a second refusal blocks the task
  for a person.
- MANUAL §7, "What a code review does", and
  `docs/adr/ADR-0052-code-reviewer-runs-the-tests.md` have the details.
