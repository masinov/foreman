# ADR-0035: Tests Are Counted From JUnit Reports

- **Status:** accepted
- **Date:** 2026-11-23
- **Sprint:** 62, slice 1

## Context

The test step runs the project's `test_command` and records its exit code,
duration, commit and output. It did not know how many tests ran. The pages
showed "Passed" alone, and the Checks tab showed the output's last line,
which for Python's unittest is a lone "OK" (owner, 2026-11-22).

Reading the count from the printed output would mean one parser for each
tool's wording, and it would be thrown away once Foreman reads each test's
result (`docs/directions/tests-designed-not-only-watched.md`).

Two more facts shaped the decision:

- The step's records were all saved when the tests ended, so the step
  could not say when they started. The records also could not be followed
  while the tests ran.
- The Python on the owner's machine has expat 2.2.9, older than the release
  that limits entity expansion.

## Decision

1. **Foreman names a fresh empty directory in `FOREMAN_TEST_REPORT_DIR`**
   for each test run. The directory is outside the working copy and is
   removed after the run. A test command that writes JUnit XML reports
   there tells Foreman how many tests ran.
   - JUnit XML is the format pytest, vitest, jest, Playwright and
     unittest-xml-reporting already write. No tool is special.
   - A command that writes no report runs as before; the count is then
     unknown, not zero.
2. **Every `.xml` file in the directory is read, and the `<testcase>`
   elements are counted.** A case with `<failure>` or `<error>` failed, one
   with `<skipped>` was skipped, the rest passed. The totals on
   `<testsuite>` are not used, because tools fill them in differently.
3. **A report is refused, not parsed, when it:**
   - declares a document type or an entity (a JUnit report has neither);
   - ~~is over 32 MB;~~
   - is a link.

   ~~At most 200 files are read.~~ Why a file was not read is recorded with
   the counts.

   **Amended 2026-11-24 (owner: "Shouldn't all content be read?"):** every
   report is read in full, with no limit on how many files or how large.
   - **Why the limits went.** They were there because each file was loaded
     whole into memory. On Foreman's own suite they cut the count: its
     Python tests write one file per test class, 272 files. Files are read
     in name order and the "TEST-" files sort first, so the frontend's
     report was never read.
   - **How each file is read now:** a piece at a time (expat, 64 KB), with
     only the running totals kept. A file's size costs the time the test
     command already spent writing it, not memory.
   - **The refusals that remain are about trickery, not size.** Reading
     stops where a document type declaration starts, before any entity is
     defined or used.
   - **A broken file:** one that breaks half-way adds nothing to the
     counts, and is named as not read.
   **Amended 2026-12-27 (FOR-398,
   `docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`):** when the task's applied
   plan has `test` checks, the same reading looks for those tests by name and
   keeps how each ended. The names are known before a report is opened, so
   memory stays bounded.
4. **`engine.test_run` carries `report`** (`tests`, `passed`, `failed`,
   `skipped`, `files`, or null) and **`report_problems`**. The checks
   (`facts.tests.counts`) and the task's runs (`runs[].tests`) serve the
   counts.
5. **A built-in step's records are saved as they happen,** as a human
   gate's already were. `engine.test_started` is saved when the tests
   start, and the output as it is printed.

## Consequences

- The pages say "Passed · 1,599 tests, 1 skipped" (a step's result, on
  Activity and Overview) and "1,599 tests passed (1 skipped)" (its log line
  and the Checks tab's detail).
  - The Checks tab names the failed tests, up to 50, and no longer shows the
    output's last line.
  - `report.failed_tests` holds each failed test's suite and name
    (amended 2026-11-23).
- A project's test command has to write the report to be counted. For
  pytest that is `--junitxml="$FOREMAN_TEST_REPORT_DIR/pytest.xml"`; for
  vitest it is `--reporter=default --reporter=junit
  --outputFile.junit="$FOREMAN_TEST_REPORT_DIR/vitest.xml"`. Python's
  unittest writes none, so a unittest project needs unittest-xml-reporting
  (`python -m xmlrunner discover -s tests -o "$FOREMAN_TEST_REPORT_DIR"`).
- The same reports are where `docs/directions/tests-designed-not-only-watched.md` starts: each test's name,
  result, time and failure message.
- A long test run writes one record per output line while it runs, instead
  of all of them at the end. The number of records does not change.
