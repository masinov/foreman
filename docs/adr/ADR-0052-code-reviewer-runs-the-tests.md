# ADR-0052: The code reviewer runs the change's tests, on the project's model, and a refused review is done again once

- Status: accepted
- Date: 2026-12-07
- Task: FOR-221
- Amends: ADR-0023 (decision 2, as already amended by ADR-0041 section 5),
  ADR-0041 section 2 (what an approval needs)
- Builds on: ADR-0042 (a step's record), ADR-0041 section 5 (the sandbox)

## Context

Over two sprints of another project (2026-12-05 and 2026-12-06), every
`code_reviewer` step took 7 to 27 seconds on `claude-sonnet-5-5` and built
nothing: the prompt told it not to run the suite again when the evidence
showed the tests passing, and only to run what it doubted. One task was
blocked twice by the review guards (an approval of a cut diff with no file
opened; a criterion citing a command the review had not run), each time
waiting for a person. The engine had already asked once again in both cases,
but the correction did not say what was refused and told the reviewer "Do not
do more review work", so the reviewer could not run the command it had cited
and returned the same verdict.

ADR-0023 made the reading reviewers read only (`Read`, `Grep`, `Glob`).
ADR-0041 section 5 gave `code_reviewer` `Bash` inside a throwaway sandbox
clone. Neither required it to run anything.

## Decision

1. **The code reviewer runs the change's tests.** Its prompt tells it to run
   the tests that cover the change (the test files it adds or changes and the
   tests of the modules it changes), or the project's test command exactly as
   written when it cannot tell which, whatever the completion evidence says.
   Its verdict record has a new required field, `tests`: one entry per test
   command it ran, `command` exactly as run and `result` (passed or failed and
   how many, or what stopped it from running).
2. **An approval lists the tests it ran.** A new role setting,
   `[completion.output] approve_needs_tests` (default false, true for the
   shipped `code_reviewer`), makes an APPROVE with an empty `tests` disagree
   with its outcome. Every command listed under `tests`, for any decision, is
   looked up among the commands the review ran, as `ran` already is. The role
   loader refuses `approve_needs_tests = true` on a role that cannot run a
   command or whose verdict has no `tests` field of `command` and `result`.
   A test that could not run still counts as run if its command ran: the
   reviewer says why in `result`, and the person reading the review sees it.
3. **The code reviewer runs on the project's default model**, with 30
   minutes and 15 USD (it was a fixed `claude-sonnet-5-5`, 10 minutes and
   5 USD). It builds and runs what it reviews, so it gets the model, time and
   spend the project gives its development. A project that wants a smaller
   one names it in its own copy of the role, as before (ADR-0024).
4. **A review a guard refused is done again once, told why.** When the
   verdict disagrees with its outcome (a cited or listed command not run, no
   tests listed, a criterion missing or unchecked, a deny with no serious
   finding) or an approval of a cut diff opened no file, the review step runs
   once more with the guard's reason in its prompt, word for word, and is told
   to do the review work the reason needs (run what it cites, run the tests,
   read the files) rather than only to rewrite its answer. The reason is kept
   on the `engine.output_contract_retry` event (`refusal`) and shown on the
   task page. Refused a second time, the task blocks for a person, as before.
   Format mistakes (a missing record, a malformed decision) are still asked
   for again without more work.

The other reviewers are unchanged: `security_reviewer` keeps ADR-0023's three
reading tools and its fixed model, and `triage_reviewer` and
`frontier_reviewer` are still given the change in their prompt.

## Consequences

- A review takes minutes, not seconds, and costs what a test run on the
  project's model costs; the role's 30 minutes and 15 USD cap it. A project's
  `time_limit_per_run_minutes` and cost ceilings still win over the role's.
- A project whose tests cannot run in the review sandbox (a service the
  sandbox cannot reach) gets reviews whose `tests` say so; the approval is
  still possible, and a person reading the review sees what did not run.
- Running a command counts as reading for the unread-approval guard, so with
  `approve_needs_tests` a shipped review that approves has always "read";
  that guard still protects a role without the rule.
- A project's own copy of `code_reviewer` written before this keeps working:
  without `approve_needs_tests` its approvals are not asked for tests, and a
  record without a `tests` field is read as before.
