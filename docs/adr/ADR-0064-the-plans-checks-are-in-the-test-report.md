# ADR-0064: The Plan's Checks Are In The Test Report As Passed

- **Status:** accepted (the owner agreed with the point on 2026-12-27; the
  details marked *developer* are FOR-398's, and the owner may change them)
- **Date:** 2026-12-27
- **Proposal:** the "after" half of section 1 of
  `docs/proposals/2026-12-27-what-a-passing-result-is-worth.md`, option A of
  `docs/proposals/2026-11-30-making-sure-the-plans-checks-ran.md`
- **Builds on:** ADR-0041 (the plan and its frozen files), ADR-0053 (the ledger)
- **Amends:** ADR-0035 (the reports are also read for named tests)

## Context

A planner writes checks and Foreman freezes their files. Freezing protects the
file; it does not make the check run. A `conftest.py` that skips it, a
`--deselect` in the configuration or a file left out of the run all gave
exit 0, and the task went on as tested.

The reports the test step already reads say how each test ended, but every
tool writes names its own way, and a project with unittest already runs this
workflow. A check called absent because its name is written differently would
send good work back again and again, for something no developer can change.

## Decision

1. **The test step looks up each `test` check of the applied plan in its run's
   JUnit reports.** One that failed, was skipped (an expected failure
   included) or is absent makes the step a `failure`, whatever the command's
   exit. The step's detail, which the developer is given, names each and what
   happened to it. A check with several cases (parameters, subtests) passes
   only when none of them failed or was skipped.
2. **It is the fact `tests.plan_checks`**, `engine_ran`, about the commit,
   written with its `tests.result`. The reviewer reads it in the completion
   evidence, and the merge's `tests_passed` is not met when it says `failed`.
   No fact is written for a task without a plan, for a plan with no `test`
   check, or for a run that timed out or could not run.
3. **A check is absent only when that is certain** (*developer*). Three things
   must hold: every report was read; the reports' cases can be traced to files
   of the repository of that kind; and either no case is of the check's file,
   or the file, as committed, has a test of that whole name and no case that
   ran could be it.
   - *The whole name* includes the classes or `describe`s before the test. In
     Python the named class must have the test, itself or from a class of the
     file it inherits from.
   - *Could be it:* the same test in a class that inherits from the one named,
     or in a class the file's text does not have (made as the module runs). In
     vitest the text is not read for what is inside what, so the titles are
     counted: when at least as many cases ran under that title as the file
     writes it, the test may have run under another `describe`.
   - So a test deselected from one of two classes that both have it is absent,
     and one whose class the plan writes wrong, or names by its base, is not.
     How the test ended under the other class still counts: when a case there
     failed or was skipped, the check did not pass.
4. **Otherwise it is `not_matched`: the step does not fail for it, and nothing
   says that it passed** (*developer*). The step's detail, the reviewer (who is
   told to run it), the Checks tab, the merge's decision and the Timeline all
   say that Foreman could not tell, why, and what a person can do.
   - *Why not a failure:* the developer can change neither the project's test
     command, nor the frozen file, nor the plan. The task would go round with
     no way out.
   - *Why not a block:* a project whose tool writes no report, or one Foreman
     cannot read, would stop at every planned task. That project is where it
     was before, and is now told so.
5. **Names are matched by what the tools write** (*developer*,
   `engine/plan_checks.py`): pytest and unittest-xml-reporting by the module's
   dotted path, which may lack the first folders when the tool ran below the
   repository's root; vitest by the file's path from its own root and the
   titles, a parametrised title standing for each of its cases. The functions
   and classes `parameterized` makes (`test_x_0`, `ShopTests_1_name`) are the one
   they are made from, unless the file has one of that very name. The text of
   the check's own file, which is frozen, says which words of `how` are names.
   A case that fits two files of the repository is not taken for either.
6. **Memory stays bounded.** What is looked for is known before a report is
   read, and only counts are kept for each name and file.

## Consequences

- The configuration that keeps a check from running needs no list of tricks:
  skipped, deselected and left out all show in the report.
- The developer is told to ask a person when nothing on the branch can make a
  check run. The person sets the project's `test_command`, or moves the task
  on and passes over the merge's check, with a reason.
- **What it does not catch:**
  - a change that makes the run write no report at all, or an unreadable one,
    is `not_matched`: the reviewer sees it and the diff, and nothing stops it;
  - one case of a parametrised test deselected while others ran, unless the
    plan names that case;
  - a vitest test deselected from one of several `describe`s that have its
    title, when it is parametrised or is a `describe` itself, so that the
    others give as many cases as the title is written: it is `not_matched`;
  - a report forged by the tests' own code (option D of the proposal).
- A worker sends back at most 200 report files and 4 MB. A check not found
  when some were left out is `not_matched`, not absent.
- A tool of another language is matched when its cases name their file, by
  `file` or `classname`; otherwise it is `not_matched`.
- **Rejected:** a setting for how a project's names map. No project needs one
  yet, and `not_matched` says when one would.
