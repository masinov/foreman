# ADR-0052: The code reviewer runs the change's tests, on the project's model, and a refused review is done again once

- Status: accepted
- Date: 2026-12-07
- Task: FOR-221; sharpened by FOR-239 (decisions 2 and 3, and "A retry's
  commands" below) and FOR-259 (decision 2, "A result checked against the
  exit status") and FOR-361 (decision 2, the project's own test program)
- Amends: ADR-0023 (decision 2, as already amended by ADR-0041 section 5),
  ADR-0041 section 2 (what an approval needs)
- Builds on: ADR-0042 (a step's record), ADR-0041 section 5 (the sandbox)
- Amended by: `docs/adr/ADR-0054-a-test-result-is-established-once.md` (decision 1: with the engine's result on record for
  the branch head, the reviewer runs the tests of the change and not the
  project's whole test command; decisions 2 to 4 stand)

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
   command it ran, `command` exactly as run, `result` (one of `passed`,
   `failed`, `could_not_run`) and `detail` (how many passed or failed, or what
   stopped the tests from running).
2. **An approval lists a test run that passed.** A new role setting,
   `[completion.output] approve_needs_tests` (default false, true for the
   shipped `code_reviewer`), makes an APPROVE disagree with its outcome unless
   `tests` has at least one entry that carries it. Every command listed under
   `tests`, for any decision, is looked up among the commands the review ran,
   as `ran` already is. An entry carries an approval when all of these hold
   (FOR-239; before it, any listed command that had run did, `ls` included,
   whatever its result said):
   - its command is one that runs tests: the project's `test_command`, that
     command with paths or selectors added, the project's own test program (the
     script or, since FOR-361, the Python module `test_command` starts, or
     `node --test`) with any arguments, or a recognised test runner (pytest, unittest,
     `npm|pnpm|yarn test`, vitest, jest, `dotnet test`, `cargo test`,
     `go test`, `mvn|gradle test`, ctest, `make test|check`, tox, nox). The
     rule is one function, `foreman/engine/testing_commands.py`
     (`runs_tests`), and its docstring is the list. A module that does more
     than run tests (`python -m coverage`, `python -m django`) counts only as
     the configured command with words added; an option that says where the
     results go (`--report x`) may be left out of any of them. A refusal says
     what differs from the project's command (`why_no_tests`), so the one
     attempt that follows can succeed (finding FOR-F342);
   - no option on it stops tests from running (`--collect-only`, `--co`,
     `--help`, `--version`, `--list`, `--dry-run` and each runner's own), on
     the command cited and on the command that ran: option flags may otherwise
     differ between the two, but a `pytest --collect-only tests/x.py` that ran
     does not stand for a cited `pytest tests/x.py`;
   - its `result` is `passed`, or `could_not_run` with what stopped it in
     `detail`. A test that could not run still counts when its command ran
     and the reviewer says why: the person reading the review sees it. An
     approval whose entries all say `failed` (a failure or an error), or
     `could_not_run` with no reason, is refused with the reason. A failed
     entry beside one that passed does not refuse it: whether a failure the
     change did not cause blocks is the reviewer's finding to make.

   The commands the review ran must be known for this: an approval checked
   without them (`commands` is None) is refused, not taken on its word. Both
   backends (Claude Code and Codex) report each command a run makes, so the
   engine always knows them; no backend is exempt. The role loader refuses
   `approve_needs_tests = true` on a role that cannot run a command or whose
   verdict has no `tests` field with `command`, `result` (a choice with those
   three values) and `detail`.

   **A result checked against the exit status** (FOR-259, finding FOR-F59).
   The `result` is the reviewer's word, and a reviewer that saw its tests
   fail could write `passed`. Both backends now record how each command
   ended: `agent.command` carries an `id`, and `agent.command_result`
   (`{id, exit_code, failed}`) follows it when the command ends (Claude Code:
   the Bash tool's result, `Exit code N` on an error, 0 without one; Codex:
   the finished `commandExecution` item's `exitCode` and `status`). An entry
   whose `result` is `passed` is refuted when the last run of its command
   ended in failure by an exit status that is the tests' own, and an approval with
   such an entry is refused, even beside an entry that passed: it says
   something false of what ran. A line's exit status is the tests' own when
   the test command is its last simple command and the line has no `|`,
   `||` or `&` (`cd w && pytest x` and `cd w; pytest x` do): `pytest x | tail`
   ends with `tail`'s status, `pytest x || true` with 0, `pytest x; echo`
   with `echo`'s. Where no exit status
   speaks for an entry (the runner recorded none, as for a command sent to
   the background or a run from before FOR-259, or the line pipes the tests
   into another command), the entry is taken as said, and the approval's
   detail names it: "Test results that no exit status confirms".
   The last run decides even when its exit cannot be read (FOR-F81): an
   earlier failure is not used in its place, so a suite run again piped or
   in the background is unconfirmed, not refused. The runs of the cited line
   as written come before runs with other option flags (`pytest x -q
   --ignore=y` is another command when `pytest x -q` itself ran), and stand
   for it only when the line itself did not run.
3. **The code reviewer runs on the project's default model**, with 30
   minutes and 15 USD (it was a fixed `claude-sonnet-5-5`, 10 minutes and
   5 USD). It builds and runs what it reviews, so it gets the model, time and
   spend the project gives its development. A project that wants a smaller
   one names it in its own copy of the role, as before (ADR-0024).
   A limit (FOR-239): the role's backend is fixed (`claude_code`) and the
   project's `default_model` is handed to it unchanged. Foreman has no record
   of which models a backend takes (the only check is asking the Claude Code
   program about a model when a role is saved, `runner/model_check.py`), so
   it cannot fall back to the backend's own default when the project's
   default model belongs to another backend. A project whose `default_model`
   is not a Claude model names a Claude model in its own copy of
   `code_reviewer`.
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

**A retry's commands.** The commands a verdict is checked against are those
of the session the verdict comes from. A retry that resumes the review's
session is checked against the whole session, the first attempt's commands
included. When the backend refuses the resume and the retry starts a fresh
session with the whole prompt, the first session's commands no longer count:
a retry that ran nothing cannot cite them (FOR-239).

The other reviewers are unchanged: `security_reviewer` keeps ADR-0023's three
reading tools and its fixed model, and `triage_reviewer` and
`frontier_reviewer` are still given the change in their prompt.

## Consequences

- A review takes minutes, not seconds, and costs what a test run on the
  project's model costs; the role's 30 minutes and 15 USD cap it. A project's
  `time_limit_per_run_minutes` and cost ceilings still win over the role's.
- A project whose tests cannot run in the review sandbox (a service the
  sandbox cannot reach) gets reviews whose `tests` say so (`could_not_run`,
  with the reason in `detail`); the approval is still possible, and a person
  reading the review sees what did not run.
- Running a command counts as reading for the unread-approval guard, so with
  `approve_needs_tests` a shipped review that approves has always "read";
  that guard still protects a role without the rule.
- A project that tests with a command Foreman does not recognise as a test
  runner names it in its `test_command`: that command, a narrowing of it and
  its own script then count.
- A project's own copy of `code_reviewer` that set `approve_needs_tests`
  between FOR-221 and FOR-239 with a free-text `result` is refused when it
  loads, with the fields it needs.
- A project's own copy of `code_reviewer` written before this keeps working:
  without `approve_needs_tests` its approvals are not asked for tests, and a
  record without a `tests` field is read as before.
