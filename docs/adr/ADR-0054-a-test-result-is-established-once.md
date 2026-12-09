# ADR-0054: A test result is established once, by the engine, and the steps after it read it

- Status: accepted
- Date: 2026-12-09
- Decided with the owner: `docs/directions/tests-established-once-by-the-engine.md`
- Amends: ADR-0052 (decision 1: what the code reviewer runs)
- Builds on: ADR-0018 (evidence is facts), ADR-0035 (the test report),
  ADR-0041 (routes on changed paths), ADR-0053 (the ledger, the command step)

## Context

Three rules each asked for a run of a project's tests on a task, and none knew
of the others:

- the developer's prompt: "When the task is fully complete, run the test suite
  yourself to confirm all tests pass";
- the workflow's test step, run by the engine on the task's commit;
- the reviewer's prompt, with the rule that an approval lists a test run
  (ADR-0052): the tests that cover the change, or the project's whole test
  command when it cannot tell which, "whatever the completion evidence says".

In practice the whole command ran three times on one commit. On a project
whose tests drive a real application on a person's own computer, that was 45
minutes of that computer for one task.

Foreman's record for 4 to 9 December 2026 (172 tasks of two projects):

| | Reviews | Sent back | Test step runs | Failed after a hand-over |
|---|---|---|---|---|
| This project | 71 | 1 | 81 | 9 |
| The other project | 51 | 0 | 64 | 8 |

The one review that sent work back did so for a logic error found by reading.
The test step failed about one time in nine although developers ran the whole
suite first.

ADR-0052 exists because the arrangement before it failed the other way: told
not to run the suite again and to run only what it doubted, the reviewer took
7 to 27 seconds and built nothing. A rule that only removes the reviewer's run
restores that.

The ledger (ADR-0053) already says who established a fact: the test step's
result is `engine_ran`, a reviewer's list of tests is `agent_said`. The research
and the outside review kept in `docs/proposals/` (2026-12-09) reach the same
division: the harness's own run is the one with measured value, and what a
reviewer adds is a check nobody has run, not a second execution.

## Decision

1. **One rule.** The result of a project's test command on a commit is a fact
   the engine establishes once (`tests.result`, `engine_ran`, with the commit
   as its subject). A step that needs it reads it. No step is asked to produce
   it again.
2. **The developer runs what its change touches.** Its prompt asks for the
   test files it adds or changes and the tests of the modules it changes,
   while it works, and no longer for the whole command as proof. What a
   developer ran was never evidence (ADR-0018); now it is not asked to behave
   as if it were.
3. **The reviewer still runs something of its own, and not the whole command
   again.** ADR-0052's decisions 2 to 4 stand: an approval lists a test run
   that passed, checked against the commands the review ran and their exit
   status. Decision 1 of ADR-0052 changes:
   - when the completion evidence says the tests passed at the branch head,
     the reviewer does not run the project's whole test command. It runs what
     the engine has not: the test files the change adds or changes, the tests
     of a module it doubts, and a fix's new test against the code without the
     fix;
   - when the evidence shows no test run at the branch head, nothing is on
     record, and the reviewer runs the tests that cover the change, or the
     whole command when it cannot tell which, as before.

   The guard is not changed: a reviewer that runs the whole command anyway is
   not refused, since the run is already paid for. It is visible in the
   record (`review.command`, `engine_saw`), which is how the rule is measured.
4. **The record says which tests ran.** `tests.result` carries the counts
   when the test command writes its report (ADR-0035). This project's own
   test command now writes it.
5. **A check is not run twice on one commit.** The test step reads the
   engine's own pass of the same command, in the same place (the server, or
   a worker), on the same commit, and says in its fact that it did
   (`reused_from`, the run read). A command step (ADR-0053 decision 4) does
   the same when its workflow says its result depends only on the commit
   (`once_per_commit = true`); without that it always runs, because only
   the workflow knows whether a command shows something of the commit or
   does something, and a deploy that is skipped is worse than a lint that
   is repeated. The rule has four limits, each so that what is read is a
   fact about the commit:
   - the latest run decides: a failure is never read, and a failure after a
     pass retires the pass;
   - a record that was itself read is not read from, so what is named
     always ran;
   - a tree with changes that are not committed is not the commit: what
     runs there is marked and never read, and no record is read in its
     place; the same for a command that itself changed the files git
     tracks;
   - a person who moves the task to the step has it run: a move by hand
     asks for the step, not for its record.
6. **Where a slow suite runs is a workflow's choice, and nothing is added for
   it.** A project names its commands as steps of its workflows: the fast
   ones at the task, routed by changed paths where a group excuses one
   (ADR-0041), and the slow ones once on the integrated branch in a sprint's
   workflow (ADR-0053). There is no "check" or "suite" entity beside the
   command step, the path groups, a step's needs and the merge's requirements.
   Selection of single tests stays inside a project's own command.

## Not decided here

- Skipping the tests for a change to documents only: every path to a merge
  passes the test step today, and that rule moves with the merge's declared
  requirements (ADR-0053 decision 3).
- Whether a branch brought up to date with the default branch is reviewed
  again or only tested again.
- A test failure the change did not cause counts against the step it sends
  the work back to (ADR-0041).

## Consequences

- A task's whole test command runs once, in the test step. A review costs the
  tests of the change, not of the project.
- More failures may reach the test step, since the developer no longer runs
  everything first. The rate to watch is the test step's failures after a
  hand-over (17 of 145 before this); if it rises far, the developer's set is
  widened before the whole run is asked for again.
- A recorded pass is as good as the test is repeatable. A suite that depends
  on the machine it runs on gives a result about that machine too.
- The developer's prompt in the specification still says to run the suite;
  the conflict is recorded in `docs/guide/conflicts-spec-design-code.md`.
