# Proposal: what a passing result is worth

- **Status:** the owner agreed with the three points on 2026-12-27; the way to build them below is for the owner to approve.
- **Date:** 2026-12-27
- **Written by:** Claude, after reading the code of Multica and of two products called Maestro.
- **Takes in:** [making sure the plan's checks ran](2026-11-30-making-sure-the-plans-checks-ran.md), open since 2026-11-30.

## The principle

Foreman records who established a result (ADR-0053). It does not record how much the result proves. A pass proves
something only if the check could have failed, if it really ran, if it passes every time, and if it is about what
was asked. Each part below closes one of those, with facts the engine establishes itself. There is no score.

## What the record shows (2026-12-27)

- Of 53 defects traced to what missed them, the tests missed 25, the acceptance criteria 15 and the review 12.
- 5 of 213 tested commits failed and then passed with no new commit. Some were timeouts or commands that did not run.
- Foreman's own 95 tasks with a recorded workflow all ran the plain one. None had a planner's checks. All 33 of
  another project's did, and its planner took a median of 7.7 minutes.

## 1. A plan's check failed before the work, and passed after it

The planner is told to write checks that "must fail now", and Foreman freezes them. Nothing runs them before the
developer starts, and nothing notices when one is skipped later.

- **Before:** after the plan step the engine runs the plan's `test` checks on the planner's commit. Each must be in
  the test report, and must fail. One that passes or did not run goes back to the planner, named.
  Built by FOR-399 (`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`): the setting is `chosen_tests_command`, and
  `{tests}` is the checks' files.
- **After:** at the test step each must be in the report as passed. Absent or skipped is a failure, named (option A of
  the earlier proposal).
  Built by FOR-398 (`docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`).
- Both are facts, `engine_ran`, about the commit.
- **Running only some tests** needs a project setting with the project's own way to do it, such as
  `pytest {tests}`. Without it the record says "not shown to fail first"; it never says it did.
- **Limit:** a check can fail for a wrong reason, such as a missing import. The failure's text goes to the reviewer.

**Which tasks get a planner.** Not all: it costs time and money. For Foreman itself, those that touch the merge, the
store and its migrations, the workflow engine or sign-in, chosen by a label or a workflow rule, not a risk score.

## 2. A pass after a failure with nothing changed is not a plain pass

When the test step passes on a commit where it failed before, the engine records it beside the result, with the names
of the tests that changed their answer.

- The task goes on: the pass is real. The review and the task's page say "passed on the second run".
- The tests named become one finding per test, not one per time, so a flaky test is fixed once.
- A timeout or a command that could not start is said as that, and is not called a flaky test.

## 3. An approval is of the commit and of the criteria

An approval goes stale when the branch moves (ADR-0018). It does not when somebody changes the acceptance criteria
after it: the merge check compares the commit alone (`foreman/domain/merge_requirements.py`).

- The verdict's fact also carries a digest of the criteria it judged, and the merge compares both.
- Changed criteria send the task back to review, not to development, with the change shown.
- 12 tasks were edited after they had started, so this is rare. It matters because nobody would notice it.

## Order

3 is the smallest and closes a hole. 2 needs only the ledger. 1 is the most useful and the largest. Three tasks, one
sprint, in the order 3, 2, 1.

## Left out on purpose

Grades of evidence, risk scores, a budget for changes to a contract. One of the products read had all three, and its
later version removed them.
