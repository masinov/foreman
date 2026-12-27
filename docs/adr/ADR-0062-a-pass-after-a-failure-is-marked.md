# ADR-0062: A Pass After A Failure On The Same Commit Is Marked

- **Status:** accepted (the owner agreed with the point on 2026-12-27; the
  details marked *developer* are FOR-396's)
- **Date:** 2026-12-27
- **Proposal:** section 2 of
  `docs/proposals/2026-12-27-what-a-passing-result-is-worth.md`
- **Builds on:** ADR-0035 (the test report), ADR-0053 (the ledger), ADR-0054
  (a step that is entered runs)
- **Amends:** ADR-0045 section 2 (where findings come from)

## Context

On 5 of 213 tested commits in Foreman's record the test step failed and later
passed with no new commit. The second result was read as any other pass.
ADR-0054 decided that running again is right, and that a pass is as good as
the test is repeatable; nothing said when it was not. Some of the 5 were
timeouts or commands that did not run, which say nothing about a test.

## Decision

1. **The engine records it beside the result.** When the test step passes on a
   commit where the same command had failed for the same task (or the same
   sprint's check), the fact `tests.passed_later`, `engine_ran`, about the
   commit, is written in the transaction that writes the passing
   `tests.result`. It is read from the ledger, never from events, which are
   pruned.
2. **Each earlier run is one of four, and only the first is about a test:**
   `tests_failed` (its report named tests), `no_test_named`, `timed_out`,
   `not_run`. A run that timed out names no test, whatever part of a report it
   had written. A shell's exit 126 or 127 with no report is a command that
   could not start (*developer*).
3. **A test is unstable when it was named as failed and is shown to have
   passed since.** Reports name only failed tests (ADR-0035), so a test that is
   skipped or gone looks like one that passed. The counts are asked too: when
   the passing run skipped more tests, or passed no more than the failing one,
   or left no report, no test is called unstable and the record says the
   reports do not show it (*developer*).
4. **A run with uncommitted changes is compared with nothing,** on either
   side: it is not a run of the commit (FOR-334).
5. **The pass stands and the task goes on.** The route, the merge's
   requirements and `tests_status` do not change. The reviewer reads it in the
   completion evidence; the task's page says it on Checks, beside the merge's
   decision and in the Timeline.
6. **Each unstable test is one finding, which the engine reports.** A finding
   has a fourth source, `engine` (migration 87), S3. It goes through
   `report_finding`, so a later sighting, on any task, is added to the finding
   that is there, by the matching findings already have. The finding and each
   sighting say the task and the commit. The report carries a digest of the
   failed result and the test, so a third run that passes too, or a step run
   again after a restart, is not a second sighting (*developer*).
7. **Filing never touches the step.** An error is logged and the task goes on;
   the fact still names the tests.

## Consequences

- An outage that failed many tests at once and then went away names them all
  as unstable, up to the 50 a report names, a finding each. The findings page
  accepts or declines several; a declined one stays declined.
- A partly skipped run can hide a test that did change its answer. It is
  missed, not wrongly accused.
- A command step (`command.result`) is not marked: it has no test report.
- **Rejected:** running the tests again automatically, and a statistics page
  (out of scope); holding the task (the pass is real); naming every test of
  every run in the ledger, which this does not need.
