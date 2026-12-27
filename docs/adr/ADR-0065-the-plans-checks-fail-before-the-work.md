# ADR-0065: The Plan's Checks Fail Before The Work Starts

- Status: accepted (the owner agreed with the point on 2026-12-27; the details marked *developer* are FOR-399's, and the owner may change them)
- **Date:** 2026-12-27
- **Proposal:** the "before" half of section 1 of
  `docs/proposals/2026-12-27-what-a-passing-result-is-worth.md`
- **Builds on:** ADR-0064 (a plan's checks are looked up by name in the test
  reports), ADR-0053 (the ledger), ADR-0035 (the reports)
- **Amends:** ADR-0041 (after the planner's step the plan's checks are run, and
  a plan whose checks do not fail is not applied)

## Context

The planner is told to write checks that fail until the developer's change
makes them pass. Nothing ran them. A check that passed already proves nothing
when it passes at the end, and nobody knew.

Foreman runs one test command, the whole suite. Running only the plan's checks
needs the project's own way to run some tests. What to run comes from an
agent's record, and it goes into a shell command.

## Decision

1. **After the planner's step, and before its plan is applied, Foreman runs the
   plan's `test` checks on the planner's commit.** Each must be in the report
   and must fail. When one passed, was skipped or did not run, the plan is not
   applied and the planner's step runs again. The planner is given each such
   check, what happened to it, the end of the output and its own plan. It is a
   visit of the step like any other, shared with the rounds about frozen files
   (`max_visits = 3`); at the cap the task blocks, and the reason names the checks.
2. **`chosen_tests_command` is the project's own way to run some tests**, such
   as `./venv/bin/python -m pytest {tests}`. Empty, the default: nothing is run,
   and the record, the reviewer and the task's page say that the checks were not
   shown to fail first.
3. **`{tests}` is the files the checks are in, never a test's name**
   (*developer*). pytest, unittest and vitest all take files and take single
   tests in three different ways, and pytest runs nothing at all when one name is
   wrong. Each check is then looked up by its name in the reports, as the test
   step does.
4. **A name never becomes a command.** No test's name reaches the shell. A
   file's name does, behind two guards: it is refused unless every character is
   a letter, a digit or one of `. _ - / @ + = , : % [ ]`, it is a path inside
   the repository, and it does not start with `-`; and it is quoted. The setting
   is refused when `{tests}` stands inside quotes or backticks or is glued to
   another word, where quoting would not hold. A refused name is a check that
   did not run: the plan goes back, and the planner names the file otherwise.
5. **It follows the rules of the test step:** it runs where the project's tests
   run (`tests_run_on`), within `test_timeout_seconds`, holding the resources
   the workflow's test step needs, and with `FOREMAN_AGENT_STEP`, for it runs
   code an agent wrote.
6. **It is the fact `tests.plan_checks_before`**, about the planner's commit:
   `engine_ran` when the checks ran, `engine_saw` when they did not. Its outcome
   is `shown`, `sent_back` or `not_shown`. Only `shown`, each check seen to fail,
   is ever said as "shown to fail". A run beside uncommitted changes shows
   nothing of the commit.
7. **Why a check failed is not judged by code.** A missing import is a failure
   too: before the work it is often the right one. The failure's text (at most
   about 2,500 characters of each) is kept with the fact and given to the reviewer,
   who is asked to see that each failed for want of the change.
8. **The run applies only before the work.** That is while the branch holds
   nothing but planners' commits: no building step has run on the task, and
   nobody committed beside the planner. A plan made again later, because a
   frozen file changed, is applied without a run. A check that was shown to fail
   keeps that, with the commit, while its file is the same (`shown_at`); one
   whose file changed since was not shown, and is said so.
9. **What the planner cannot correct does not send the plan back**
   (*developer*): no report, a report Foreman cannot read or trace, a runner that
   stopped at another check's file, a worker or a resource that did not answer.
   The task goes on, `not_shown`, with the reason. A wrong name or class does go
   back, unlike at the test step (ADR-0064), for here the planner can write it
   right. So does a check that the time limit ended.

## Consequences

- With the setting, a planned task costs one more run of a few test files, and
  another planner's step when a check does not fail.
- A criterion the code already meets has no test that can fail. The planner is
  told to give it `command` or `judgement`; a person can also move the task on
  (`foreman task move`).
- One case of a parametrised check that fails is enough for the check.
- The run waits for the tests' resources where it is. Parking the task, as a
  step that has not started does, would run the planner again.
- Stopping Foreman or the task during the run ends it, and the planner's step
  runs again when the task goes on.
- What the checks' run leaves in the working copy stays there, as after a test
  step. A project that does not ignore such files has its next run marked
  `uncommitted`.
- **Not caught:** a check that fails for a reason of its own (a mistake in the
  check) is said to have failed. The reviewer has the text.
- **Rejected:** `{tests}` as single tests, which would need a form for each tool
  and would put a test's title, free text, in a shell; escaping any name
  instead of refusing strange ones, which one `eval` in a project's script undoes.
