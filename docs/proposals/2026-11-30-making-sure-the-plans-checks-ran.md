# Proposal: making sure the plan's checks ran and passed, not skipped

- **Status:** option A is built (FOR-398, 2026-12-27;
  `docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`), as section 1 of
  [what a passing result is worth](2026-12-27-what-a-passing-result-is-worth.md)
  took it in: at the test step a check of the plan that failed, was skipped or
  is absent from the report sends the task back to Develop, named. pytest,
  unittest-xml-reporting and vitest are matched. On question 1, a check Foreman
  cannot match with the report is a note to the reviewer and on the task's
  pages, not a failure; the ADR says why. Of option C, the reviewer is given
  what A found; a citation of each check's run is not required. Options B and
  D, and the setting for how a project's names map, are not built.
- **Date:** 2026-11-30
- **Task:** FOR-125 (spike). Found by the independent review of FOR-121.
- **Written by:** Claude.

## The gap

A planner commits check files and Foreman freezes their content (ADR-0041
section 3, judged by content since FOR-120). Freezing protects the *file*. It
does not make the check *run*. A developer can leave the file untouched and
still make the check harmless:

- a `conftest.py` (or a pytest plugin) that marks tests skipped, or deselects
  them in `pytest_collection_modifyitems`;
- `addopts = "--deselect ..."`, `-k`, `--ignore`, `-p no:...` in `pytest.ini`,
  `pyproject.toml`, `setup.cfg` or `tox.ini`;
- a vitest/jest/playwright config whose `exclude`, `testIgnore` or `only`
  drops the file;
- a test command edited so the file is not on its path.

Nothing frozen is touched, so `frozen_touched` is false. `_builtin:run_tests`
exits 0, so the task reaches review. The review sees "tests passed". The
reproduction is `test_a_frozen_check_cannot_be_neutralised_without_touching_its_file`.

This is not malice only. A developer that cannot make a check pass honestly,
and is told it must, will find the cheapest path that turns the run green.

## What Foreman already has

- The planner's record lists each criterion with `check` = `test` and `how` =
  `path::test_name`. The applied plan is kept on the task
  (`engine.plan_recorded`, `latest_plan`).
- The test step names a fresh directory in `FOREMAN_TEST_REPORT_DIR` and reads
  every JUnit XML the command writes there (ADR-0035). It already
  distinguishes passed, failed and skipped *per testcase*, with `classname`
  and `name`, but today it keeps only totals and the names of failed cases.
- pytest, vitest, jest, Playwright and unittest-xml-reporting write that format.
- A step's repository facts and routes (`frozen_touched`, ADR-0041) can send a
  task back or to a person.

## What others do

(Searched 2026-11-30; where a point is from memory it says so.)

- **SWE-bench-style benchmarks** grade with a *fixed* set of tests that must
  go from fail to pass (`FAIL_TO_PASS`) and others that must stay passing
  (`PASS_TO_PASS`). The grader names tests by id and requires each to be
  reported as passed; a test that is absent or skipped is not a pass. OpenAI's
  annotation of SWE-bench Verified flagged tests that were easy to game, which
  is the same weakness as here. (Sources: the SWE-bench Verified write-up at
  openai.com/index/introducing-swe-bench-verified and arXiv 2503.15223.)
  Whether the harness also restores the test files and configuration before
  grading I could not confirm from the search; treat as unknown.
- **CI practice, Python:** the `pytest-error-for-skips` plugin turns every
  skip into a failure; Pants' own `conftest.py` has a `--noskip` option for the
  same. `xfail_strict = true` makes an unexpected pass a failure. From memory
  (not confirmed by the search): pytest exits with code 5 when nothing was
  collected, so a fully deselected run is not green on its own, but a run that
  collects *other* tests is.
- **CI practice, general:** mature CI treats the *configuration* as part of the
  code under review (CODEOWNERS on `pytest.ini`, `.github/workflows`, test
  configs); the check is "who may change what", not "did it run". Required
  status checks, as GitHub offers them, name a check and need it to report
  success; a check that never reports blocks the merge. That is the
  fail-closed idea: absent is not passed.
- **Mutation and coverage gates** (coverage thresholds, mutation testing)
  detect tests that exercise nothing; they are for test quality, are slow, and
  would not name "this one check was skipped".
- **Agent harnesses** (Claude Code, Codex, SWE-agent and similar): I found no
  harness that defends against this beyond keeping tests hidden from the agent
  or restoring them before grading. Foreman's freeze is already stronger than
  most. I did not survey vendor docs beyond the search above, so treat this as
  "not found", not "none exist".

## Options

### A. The plan's checks must appear in the test report as passed (recommended)

After each test step, for every `test` check of the applied plan, Foreman
looks for its testcase in the JUnit reports it already reads. Each check must
be present and passed. Absent, skipped, xfail or failed is a failure, reported
by name: "Plan check `tests/test_x.py::test_y` was skipped".

- The check's `how` (`path::name`) is matched to a testcase by the report's
  `classname` and `name`. For pytest the classname is the dotted module path,
  so the match is a per-runner mapping (pytest, vitest/jest: file in
  `classname`/`file`, test title in `name`). Start with pytest and the frontend
  runner this repo uses; a project whose runner Foreman cannot map is told so,
  not passed.
- Fail-closed: if the command writes no report, or a check cannot be found,
  that is a failure when the plan has `test` checks. (A task with no plan, or
  with only `command` and `judgement` checks, is unchanged.)
- Defeats: skip in conftest, deselect through addopts, an exclude in a vitest
  config, `-p no:junitxml` (no report), a test command edited to drop the file.
- Language-neutral because JUnit XML is the common format and is already read.

Costs:
- The reader keeps names and outcomes of the cases that match the plan's checks
  (the set is known before reading, so memory stays bounded; ADR-0035's
  streaming read is kept).
- A matcher per runner; a wrong mapping fails a good check, so each runner
  needs tests, and a project may need to say how its ids map (a setting with
  a sensible default).
- Residual: a developer could write a *forged* report into
  `FOREMAN_TEST_REPORT_DIR` from a conftest. That is deliberate forgery, not
  neutralising by omission. It can be narrowed (Option D) and the reviewer
  sees the diff. The same holds for any option that trusts the tests' own
  process.
- A step in the workflow, or a fact (`plan_checks_ran`) so it can route: a
  failure goes back to Develop with the named checks in its feedback.
- Small: one module beside `test_report.py`, one fact, ADR amendment, tests.

### B. Test configuration is judged like a frozen file

Once a plan is applied, a project setting (default list: `conftest.py` at any
depth, `pytest.ini`, `tox.ini`, `setup.cfg`, `pyproject.toml`'s pytest
tables, `vitest.config.*`, `jest.config.*`, `playwright.config.*`, test
scripts in `package.json`) is judged by content, as frozen files are, and a
change makes `frozen_touched` true.

- Defeats the listed tricks *by who may change what*, no matter how they hide.
- Cost: false positives. `pyproject.toml` and `package.json` hold dependencies
  and scripts the developer legitimately changes; judging whole files traps
  the developer or sends the planner every time. Judging only the *test*
  tables needs a parser per format. A new `conftest.py` in a new directory is
  not "a change to a file that existed", so the rule needs a path pattern,
  and then any helper fixture the developer needs is blocked.
- Misses: a plugin installed in the environment, an env var
  (`PYTEST_ADDOPTS`), the test command itself in project settings, `-k`.
  The list grows without end.

### C. The review must cite each plan check run (`approve_needs = ran`)

The reviewer already runs commands in its sandbox and Foreman checks the
commands it cites. Require a citation of each plan check's own run, and
report skips.

- Cheapest to build: a role setting and a prompt line.
- Costs: it relies on a model noticing; the reviewer would run the same
  neutralised configuration and see "1 skipped" in a long output. It checks
  after the cost of a whole develop and test cycle. It is a good *second*
  line, not the guard.

### D. Foreman runs each check by its node id with a per-project template

After develop, Foreman runs each `test` check separately with a command
template (`pytest {id} -p no:cacheprovider --junitxml={report}`), and treats a
skip, a deselect or "0 collected" as failure.

- Stronger than A when the run uses its own configuration (for example the
  merge-base's `pytest.ini` and `conftest.py` copied into a scratch
  checkout), because then the developer's configuration is not in play.
- Costs: a template per language and project; the second run costs the time
  of the checks; running with the *developer's* configuration gains nothing
  over A (a conftest skip still skips), and running with the *base*
  configuration breaks legitimate new fixtures and plugins the product change
  needs. It is the design with the most moving parts and the most false
  failures.

## Comparison

| | Catches skip/deselect/exclude | Catches forged report | False failures | Build cost | Languages |
|---|---|---|---|---|---|
| A report must show each check passed | yes | no | low (id mapping) | small | any JUnit runner, mapping per runner |
| B config judged as frozen | partly, list grows | no | high | medium | per format |
| C review cites each run | by a model, sometimes | no | low | very small | any |
| D run by node id, base config | yes | yes | high | large | template per language |

## Recommendation

**Adopt A now; add C as the second line; keep D as a later hardening only if
forgery is ever seen.**

- A answers the stated failure ("not skipped") for every language with a JUnit
  writer, reuses the report Foreman already reads, and is fail-closed: a
  check that did not demonstrably pass is not passed. Skipped, absent and
  excluded all look the same to it, so the list of tricks does not need to be
  maintained.
- B is rejected as the guard: it forces a growing list and traps legitimate
  edits to files a developer must change.
- C costs almost nothing and covers a report Foreman could not map: set
  `approve_needs = ran` for the plan's check runs in the code reviewer's
  role once A exists, so a review cites what A found.
- D's gain over A is only the forged-report case, which is deliberate
  forgery; it costs the most and fails good work.

If the owner agrees, the work is, in order:
1. the reader keeps outcomes of the cases matching the plan's checks
   (`test_report.py`), and a `plan_checks_ran` result on the test step;
2. the id matcher for pytest and the frontend runner, with a project setting
   to override the mapping;
3. the failure text naming each check and why, fed back to Develop;
4. an amendment to ADR-0035 (checks are read by name) and ADR-0041 (what a
   plan guarantees), and a MANUAL note.

## Questions for the owner

1. Is a plan check that cannot be mapped to a testcase (unknown runner) a
   failure (recommended: the plan said it is a test) or a note to the
   reviewer?
2. Should the failure go back to Develop with the check named (recommended),
   or to a person?
3. Is a forged report worth designing against now (D), or accepted as
   deliberate forgery and left to review?
