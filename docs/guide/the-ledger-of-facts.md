# The ledger of facts: what each step established, and who established it

Since FOR-273 (ADR-0053 decision 3), what a task's steps established is a
**fact**, a row of the table `facts` (migration 69), kept for good beside
the moves (`docs/guide/the-ledger-of-moves.md`). Before it, a step's facts
were only in the payloads of its events (`engine.step_changes`,
`engine.merge`, `engine.test_run`, `engine.review_recorded`) and in its run's
record, put together when asked (`foreman/engine/evidence.py`, ADR-0018);
nothing said, fact by fact, whether the engine ran it, saw it in a session,
or was told it, and events are pruned with old runs.

Events are unchanged: they stay the detail. Since FOR-284 (ADR-0053 decision
3, "A gate declares what it needs"), each ledger-backed merge check is a named
requirement in `foreman/domain/merge_requirements.py`, declared as `requires`
on a workflow's `_builtin:merge` step. The merge guard evaluates those declared
requirements directly against the ledger (falling back to `CompletionEvidence`
only for pre-ledger tasks that have no ledger fact of that kind) and records
its evaluation as a `merge.guard` fact. Four repository and task-state checks
that have no ledger fact (`frozen_files_touched`, `no_code_delta`,
`docs_only_impl_task`, `missing_acceptance_criteria`) stay unchanged outside
`requires`. `foreman/engine/evidence.py` still builds `CompletionEvidence` for
reviewer prompts, the API, and legacy fallback.

## What a fact records

| Field | What it is |
|---|---|
| `instance_id` | The task's workflow instance (`workflow_instances`). Empty for a fact written before the task's first step pinned one. |
| `step`, `visit` | The step the fact belongs to, and the number of its visit (`tasks.step_visit_numbers`): one more each time the engine enters the step, never given back nor set back, so `(step, visit)` names one visit. Not the cap's count (`step_visit_counts`), which a question, a quota or an unblock gives back or sets back (FOR-F120). A fact written before migration 70 holds the count. |
| `run_id` | The run that produced it. Kept when the run is pruned: there is no reference to `runs`. |
| `name` | One of the registry's names (below): a closed list in code, `foreman/domain/facts.py` `REGISTRY`. |
| `value_json` | The value, of the shape the name's entry gives. A field the entry does not name is refused. |
| `level` | **Who established it**, one of five, held by the table's check too (migration 73): `engine_ran` (the engine ran it and read the result), `engine_saw` (the engine saw it in an agent's session), `worker_said` (a worker's statement of what it did on its machine, which the server did not see: FOR-298), `agent_said` (an agent's statement or judgement), `person_said` (a named person's decision or statement). |
| `actor` | The role (`developer`, `code_reviewer`, `_builtin:run_tests`, ...), the person, the setting with its value, or `foreman` for the engine itself. |
| `subject_json` | What the fact is about: `{"commit": ...}` in the common case; the shape also holds `artefact` (a digest), `dataset` (a snapshot) and `job`, several together. A block's start and end are about the commit the move written with them names, or else the last one the task's moves named. |
| `at`, `seq` | When it was established, and the order the ledger lists a task's facts in. |

## The registry: every fact, its levels, and when it is written

A fact is refused when its name is not here, its level is not one its entry
allows, its value does not have the entry's shape, or it names no actor
(`FactError`). `make_fact` checks it, and the store checks it again as it
writes, so a fact made by hand cannot reach the ledger either. The tests'
result is `engine_ran`, and can never be written as said by an agent.

| Name | Levels | When it is written | Value | Subject |
|---|---|---|---|---|
| `tests.result` | `engine_ran` | With each test run's `engine.test_run` event, on the test step's own run (`_builtin:run_tests`): a task's, or a sprint's check of the default branch's head (a fact of the sprint's instance, FOR-280). | `command`, `exit_code` (null when it timed out or could not run), `timed_out`, `duration_seconds`, `counts` read from the JUnit reports (ADR-0035; null when none could be read), `on` and `worker` for a run on a worker, `output_digest` (sha256 of the whole output), `output_tail` (its last lines), `task_base` (the merge base handed in `FOREMAN_TASK_BASE`, absent when none was given), and `uncommitted` when the tree it ran in was not the commit alone (see "A command's result" below). | The commit tested. |
| `tests.passed_later` | `engine_ran` | With a passing `tests.result`, in the same write, when the same command had not passed on the same commit before, for the same task or sprint's check (see "A pass after a failure" below). | `command`; `run_number` (2 for the second run on the commit); `failures`, each earlier run that did not pass, with `fact_id` and `run_id`, `at`, `exit_code`, `ended` (`tests_failed`, `no_test_named`, `timed_out`, `not_run`) and, for `tests_failed`, `not_shown` (how many of its failed tests the reports do not show to have passed since); `changed_tests`, each with `suite`, `name` and `failure` (the fact of the last run it failed in). | The commit tested. |
| `tests.plan_checks` | `engine_ran` | With the `tests.result` of a run that ended by itself, in the same write, for a task whose applied plan has a `test` check (see "The plan's checks" below). | `plan_run_id`; `outcome`: `failed` when a check failed, was skipped or is absent, else `not_matched` when one could not be told, else `passed`; `checks`, each with `criterion`, `how` (the test, as the plan names it; at most 300 characters), `outcome` (`passed`, `failed`, `skipped`, `absent`, `not_matched`) and `detail` (why); `uncommitted` as for the result. | The commit tested. |
| `tests.plan_checks_before` | `engine_ran`, `engine_saw` | After a planner's step whose plan has a `test` check, before the plan is applied, with the `engine.plan_checks_run` event (see "The plan's checks before the work" below): `engine_ran` when the checks were run, `engine_saw` when they were not. | `plan_run_id`; `outcome`: `sent_back` when a check passed, was skipped or is absent, `shown` when each failed, else `not_shown`; `checks` as in `tests.plan_checks`, with the outcome `not_run` too, `failure` (the test runner's text, bounded) and `shown_at` (the earlier commit it failed at, for a check not run again); `why` when they were not run; `uncommitted`; and, when they ran, the fields of `command.result`. | The planner's commit. |
| `command.result` | `engine_ran` | With each `engine.command_run` event, on a command step's own run (`_builtin:command`, ADR-0053 decision 4): a task's, or a sprint's check of the default branch's head. | As `tests.result` without `counts`: `command`, `exit_code`, `timed_out`, `duration_seconds`, `on` and `worker`, `output_digest`, `output_tail`, `task_base` (absent when none was given), and `uncommitted` when the tree it ran in was not the commit alone. | The commit it ran on. |
| `step.given` | `engine_ran` | **When the step's prompt is handed over** (to the backend on the server, or into the queue for a worker), not when the step ends; one per run of an agent step, a corrective retry's run included, and written again on worker claim when a worker's machine notes change what is handed to that worker. See "What a step was given" below. | `digest` and `size` of the whole prompt; `parts`, in order, each with `name`, `place` (`template`, `field`, `section`, `message`), `digest`, `size` and, where it came from a record, `records`; `files` written for it to read, each with `path`, `digest` and `size`; `resumes_session`; `fallback` for a step that resumes a session. | The commit the step starts from and the prompt's digest (`artefact`). |
| `step.sent` | `engine_ran` | **When the run's agent ends**, however it ends, and only when the engine's own retry (`runner/base.py` `run_with_retry`, on the server) sent an attempt anything but the prompt as it was handed over: the message to go on in the session after a failure of its own, or the fallback when the backend refused the session. Written by the server from what its retry loop said in the run's stream (`engine/step_given.py` `SentLog`), never from an event read back; a worker may not post what it is read from (`agent.infra_error`). See "What a step was given" below. | `attempts`, in order, each with `attempt` (from 1), `sends` (`prompt`, `fallback`, `resume_message`), and `digest` and `size` of the text the engine sent. | The commit the step starts from and the first attempt's digest (`artefact`). |
| `step.added` | `worker_said` | **When the run's agent ends**, one for each attempt of a step on a worker that the worker reported a part for (`agent.given_part`, accepted at the route: see "What a worker may report" below). The worker's word, by the worker (`worker:<name>`, the name the server gave when it handed it the step); never the engine's. | `attempt`, `added` (each message added after the text, with `name`, `place` (`message`), `digest` and `size`), and `digest` and `size` of the text the worker says the agent was sent. | The commit the step starts from and that text's digest (`artefact`). |
| `step.changes` | `engine_saw` | With the `engine.step_changes` event, when an agent's run moved the task branch (ADR-0038). | `from_sha`, `to_sha`, `from_default_branch`, `files` (at most 200, each with lines added and removed), `files_total`, `added`, `removed`. | The commit it ended on. |
| `report.claims` | `agent_said` | With the completed run of an agent's step that returns a developer's report. | The claims the engine reads (`engine/report_words.py`): `summary`, each criterion with `verified` and `verification`, and `not_verified`. | The run's commit. |
| `review.verdict` | `agent_said` | With the `engine.review_recorded` event, when a decision role's run ends with a decision. | `outcome` (the run's, as the guard's evidence reads it), `decision`, `review_kind` (`code`, `security`, or none), and `criteria`: the acceptance criteria the review was given when it started, as `digest` and `text` (null or absent in a verdict recorded before FOR-395). See "Which criteria a review judged" below. | The branch head it decided on. |
| `review.criteria` | `agent_said` | With the verdict, when its record lists criteria. | Each criterion with the `status` the reviewer gave it (`verified`, `judgement`, ...). | As the verdict. |
| `review.tests` | `agent_said` | With the verdict, when its record lists tests. | Each test command with the `result` the reviewer gives it (`passed`, `failed`, `could_not_run`) and its `detail`. | As the verdict. |
| `review.command` | `engine_saw` | With the verdict: one per command its record cites (a criterion's `ran`, or `tests`) that the review check confirms the review ran (`engine/verdict.py`). | `command`, `cited_as` (`ran` or `tests`), `exit_code` and `failed` as the runner recorded them (null when it recorded none; a test's is the run that gives its result, `exit_of_test`), and `ran` when the line run differs. | As the verdict. |
| `gate.decision` | `agent_said`, `person_said` | `agent_said` only for the manager in charge (`docs/guide/the-manager-in-charge.md`), which sends back at a gate and never approves a task's; it meets no requirement that asks for a person. Else when a person decides at a human gate (`foreman approve`, `foreman deny`, the dashboard's decision or Send back), and a sprint's decision to finish (`foreman sprint complete`, a fact of the sprint's instance, written with its move). A gate a setting answers (`merge_approval=auto`, `sprint_completion=auto`) writes none: its move says `policy`. | `decision`, `note`, `policy`. | The commit decided on (for a sprint, the default branch's head). |
| `merge.guard` | `engine_ran` | With the completed run of a `_builtin:merge` step (or `_builtin:mark_done` when its guard blocks) whenever `completion_guard_enabled` is on (FOR-284, ADR-0053 decision 3). | `passed` (true or false), `requirements` (each declared requirement with `name`, `required_level`, `status` — `met`, `passed_over`, `unmet`, or `not_applicable` — and the fact id/level/actor or policy transition that met it, who passed it over, or why it was unmet), and `other_refusals` (non-ledger checks that refused or were passed over). | The commit evaluated. |
| `merge.landed` | `engine_ran`, `person_said` | With the `engine.merge` event, when the merge step lands the branch or names the merge that carried its work (`engine_ran`); when a person records a merge they made outside the engine with `foreman task done --merged` (`person_said`). | `sha`, `target`, `target_before`, `branch`, `branch_head`, `commits` (at most 50) and `commits_total`, `changes`, and `carried_by` for work another merge carried. | The merge commit. |
| `merge.corrected` | `person_said` | When a person corrects which commit is recorded as a merged task's merge, with `foreman task correct-merge`. The `merge.landed` it corrects stays. | `sha`, `target`, `merged_at`, `target_before`, `branch`, `branch_head`, `commits`, `commits_total` and `changes` of the commit it is now; `reason`; `earlier`, the record it replaces (`sha`, `merged_at`, `event_id`, and `by_hand` and `by` when a person made the merge). | The corrected merge commit. |
| `sprint.commit` | `engine_ran` | With the `engine.checkpoint` event, when a sprint's close step (`_builtin:close_sprint`, FOR-279) committed its checkpoint note, the changelog folded from the change files, or the generated copies onto the default branch: a fact of the sprint's instance. | `sha`, `paths` (what the commit wrote), `note_path`, `changelog_path`. | The commit. |
| `sprint.tag` | `engine_ran` | With the `engine.checkpoint` event, when a sprint's close step tagged the default branch (spec 6.4, ADR-0036): a fact of the sprint's instance. | `tag`, `sha`, and `remote` when the tag was pushed. | The tagged commit. |
| `tasks.created` | `engine_ran` | In the write that moves a sprint out of a creating step (`_builtin:create_tasks`, ADR-0053 decision 5, FOR-280) that created tasks: a fact of the sprint's instance, written with the tasks, their origins and the move. A step that ends `capped` creates nothing and writes none. | `tasks` (each with `id`, `key`, `title`), `made_from` (`template` or `failure`), `cap` and `created_before` (what the step had created in the instance before); for a fix from a failure, `failed_step`, `failure_fact` (the check's `tests.result` or `command.result`) and `merges` since the check last passed (each with `task_key` and `sha`). | The default branch's head. |
| `block.started` | `engine_ran`, `agent_said`, `person_said` | In the write that blocks the task, or that replaces its block with one of another kind: `person_said` for a person's Block (named, also when it waited for the step to end), `agent_said` for an agent's blocker or question (the role) and for the manager's Block while it is in charge, else `engine_ran` (`foreman`). | `kind` (`domain/blocks.py`), `scope`, `resume_at`, `reason`, and `replaced` (the kind before) for a replacement. | None. |
| `block.ended` | `engine_ran`, `agent_said`, `person_said` | In the write that takes the task out of blocked: `person_said` when a person ended it (Unblock, a gate's answer, a question answered, a cancel, a close by hand), named; `agent_said` when the manager in charge did; `engine_ran` when a setting let a gate's wait go (the setting named) or the engine itself did. | `kind` of the block that ended, `status` after it, `how` (the move's outcome: `unblock`, `approve`, `answered`, `released`, ...). | None. |

## A command's result

The test step and a command step are one implementation
(`engine/builtins/command.py`), and their facts have one shape: `tests.result`
is a `command.result` with the counts of the test report. Both are written
from the step's closing event (`engine.test_run`, `engine.command_run`) in
the transaction that saves it, and only on a built-in step's own run.

- `output_digest` is `sha256:` and the digest of the whole output (standard
  output, then standard error). The whole output is in the event, as it was
  before; the fact keeps the digest and `output_tail`, the last 20 lines and
  at most 2000 characters.
- **`task_base`.** For a task's test or command step, the single merge base
  of the task's `HEAD` and the project's default branch that the engine gave
  the command in `FOREMAN_TASK_BASE` (on the server and on a worker alike).
  Absent when there was no single base (unreadable default branch, unrelated
  histories, or several merge bases) and for a sprint workflow's check, which
  has no task.
- **`uncommitted`.** On the server a command runs in the task's tree. When
  that tree had changes that were not committed (files git ignores do not
  count), the fact says `uncommitted: true`: a result of that tree, not of
  the commit it names. The same when the command itself moved the branch or
  changed files git tracks (a fixer); what it leaves beside them (a report,
  a build) is no change. A tree git cannot read is not taken for its
  commit. A worker runs in a copy of the commit, so its results never carry
  the mark. The merge's `tests_passed` is not met by a marked result, pass or
  fail (FOR-334).
- **Every result is a run.** A step that is entered runs its command; no
  result is copied from an earlier one (ADR-0054 decision 5).

To count how often a command ran again on a commit it had already run on:
facts named `tests.result` or `command.result` of one task with the same
subject.

## Which criteria a review judged

An approval is of a commit and of acceptance criteria (ADR-0018, amended by
[docs/adr/ADR-0063-approval-of-criteria.md](../adr/ADR-0063-approval-of-criteria.md)).

- **What is recorded.** The criteria as the task had them when the review's
  step started, which is what its prompt gives, not as they are when the
  verdict comes back: a person can edit the task meanwhile. A review resumed
  with the answer to a question is always given the criteria as they are
  then, also when the task has none left, and its verdict is of those.
- **What is compared.** `code_review` and `security_review` compare the
  digest with the task's criteria at the merge, read from the database then.
  Blank lines and trailing white space are no change
  (`foreman/domain/judged_criteria.py`). When they differ the approval is not
  met, by the check `criteria_changed`, and the `merge.guard` fact holds the
  reason.
- **What the text is for.** The next review of that kind is shown the lines
  removed and added since the approval, as the prompt's part
  `criteria_changed`.
- **Older verdicts** name no criteria and count as they did: for the commit
  alone.

## A pass after a failure

A pass on a commit where the same command had failed is real, and is not a
plain pass: nothing changed between the two runs
(`docs/adr/ADR-0062-a-pass-after-a-failure-is-marked.md`, FOR-396).
`foreman/domain/passed_later.py` compares the passing `tests.result` with the
owner's earlier ones, of the same command and the same commit, and
`engine/step_facts.py` writes `tests.passed_later` beside it. Three cases are
told apart:

- **Tests that changed their answer** (`changed_tests`): named as failed in an
  earlier report, and shown to have passed now. Only these are called
  unstable, and each becomes a finding (`docs/guide/findings.md`). A report
  names only failed tests, so the counts are asked too: when the passing run
  left no report, skipped more tests, or passed no more than the failing one,
  no test is named and `not_shown` counts them.
- **A run that says nothing about a test:** `timed_out`, whatever part of a
  report it had written, and `not_run` (a lost worker, a command that could
  not be started; a shell's exit 126 or 127 with no report is that too).
- **A failure whose report names no test:** `no_test_named`.

A result marked `uncommitted` is compared with nothing, on either side. The
step's outcome, its route and the merge's requirements are the same with the
fact as without it. The reviewer reads it in the completion evidence's Tests
line; the task's page says it on Checks (`facts.tests.passed_later` of `GET
/api/v1/tasks/<id>/checks`), beside the merge's decision and in the Timeline.
A command step's result is not compared.

## The plan's checks

Exit 0 does not say that a planner's check ran: it may have been skipped,
deselected or left out (`docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`,
FOR-398). `foreman/engine/plan_checks.py` looks up each `test` check of the
applied plan in the reports of the test step's run:

- **`passed`:** it is there, and none of its cases failed or was skipped.
- **`failed`, `skipped`, `absent`:** the step ends as a `failure`, even when
  the command exited 0, and its detail names each check. The merge's
  `tests_passed` is not met, and the completion evidence says `failed`. A
  check is `absent` only when the file has the whole name, its classes or
  `describe`s too, and no case that ran could be it under another.
- **`not_matched`:** Foreman could not tell, and `detail` says why and what to
  do. It does not fail the step and is never said to have passed: the reviewer
  is told to run it, and the task's page says it on Checks
  (`facts.tests.plan_checks` of `GET /api/v1/tasks/<id>/checks`), beside the
  merge's decision and in the Timeline.

A run that timed out or could not run has no such fact. The merge reads the one
written by the same run as the latest `tests.result`.

## The plan's checks before the work

A check that passes before the work proves nothing after it. With the project's
`chosen_tests_command` the engine runs the plan's `test` checks on the planner's
commit (`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`, FOR-399;
the setting: `docs/guide/checks-that-fail-before-the-work.md`):

- **`shown`:** each check failed. `failure` says how; the reviewer is given it.
- **`sent_back`:** one passed, was skipped or did not run. The plan is not
  applied, and the move from the planner's step to itself rests on this fact.
- **`not_shown`:** nothing says that they fail: there is no setting, the work
  had begun, or Foreman could not tell. It is never said that they failed.

The task's page reads the one of the applied plan
(`facts.plan_checks_before` of `GET /api/v1/tasks/<id>/checks`). A plan applied
before FOR-399 has none, and is said not to have been shown.

## What a step was given

Since FOR-274 (ADR-0053 decision 3, "What a step was given is on record"),
an agent step's prompt is assembled as named parts
(`foreman/domain/given.py` `AssembledPrompt`;
`foreman/engine/prompts.py` `PromptBuilder.assemble`), and the engine writes
`step.given` for the step's run when it hands the prompt over
(`foreman/engine/agent_step.py` `_execute_in`, through
`foreman/engine/step_given.py`). It is written before the agent starts, in
a transaction of its own, so a step that is lost (the engine stopped, its
lease or its worker gone) has it. The fact is kept when the run is pruned.
The prompt's text is unchanged by this: `tests/test_step_given.py` compares
it, for fixed inputs, with the text the engine rendered before
(`tests/data/prompts_before/`).

**One function makes the text** (since FOR-296). The text an agent is sent
is made from its parts by `compose` (`foreman/domain/given.py`), and by
nothing else: `AssembledPrompt.text` is what its parts make, never a string
given beside them. Each part has a `place`, and the separators are the
function's, not the part's:

- `template`: the role's template, the first part; its placeholders are
  filled with the `field` parts of the same names;
- `field`: a placeholder's value, as the template puts it;
- `section`: after the text before it, with that text's trailing white
  space off, a blank line, the part, and a newline (the notes, the
  documents and the frozen files' changes added after the template);
- `message`: after the text before it and a blank line, or alone at the
  start (an answer, a note, a correction, a resumed session's message).

So a part's text is its own words only, and the same words have the same
digest wherever they are placed (FOR-F140 item 1: `frozen_changes` added
after a template used to carry the newline that closed it, and its digest
differed from the same text as a placeholder's). With the recorded parts'
places and their texts, `rebuild` makes the text again, by the same
function, and refuses one whose parts it lacks or whose digest is not the
record's.

**A role's template is checked where it enters** (FOR-298). A placeholder
`compose` can fill is a name alone in braces (`{task_title}`); one with an
index (`{task_title[0]}`), an attribute (`{task_title.upper}`), a conversion
(`{task_title!r}`), a format spec (`{task_title:>9}`, a nested one
`{a:{b}}`) or no name (`{}`) cannot be. One check says so,
`placeholders` (`foreman/domain/given.py`): `compose` makes it before it
fills a template, and a role whose template fails it is refused when it is
loaded or saved (`definitions/roles.py` `parse_role`; `foreman role set`,
the dashboard's editor, a project's or the workspace's stored role), with
the placeholder named. A step on such a role that is stored anyway (loaded
by an older version) opens its run and ends as an error with the reason
(`agent.error`, `preflight`), nothing handed over and no `step.given`; it
does not raise before its run is opened and leave the task in progress.

**A text the parts do not make is refused, not recorded as a remainder.**
`AgentStepRunner.execute` checks the texts it is handed against the
handover's parts (`Handover.accounts_for`); a text changed beside them
(something appended as a string) is never handed to the backend, no
`step.given` is written, and the step ends as an error (`preflight`, its
`agent.error` event marked `unaccounted_text`). A remainder would record a
digest of words nobody named, and the record would no longer say what the
agent got; a refusal makes the rule hold, and a test that hands over such a
text fails at once.

**Who adds what, and where it is recorded.**

| Added by | What | When the server knows it | Recorded in |
|---|---|---|---|
| The engine (`engine/prompts.py`, `workflow_runner/agent_steps.py`) | Everything assembled before the run opens: the template, its fields, the sections and messages below. | Before the hand-over. | `step.given`'s `parts`. |
| The engine (`engine/agent_step.py`) | `postgres_note` (a Codex step that cannot reach the project's Postgres), `database_note` (a sandboxed review whose database copy could not be made): added to the prompt and to the fallback, as parts of their own (`Handover.noted`). | Before the hand-over. | `step.given`'s `parts`, and its `fallback`'s. |
| The runner (`runner/base.py` `run_with_retry`) | On a failure of its own, the next attempt is sent the message to go on in the session (`RESUME_AFTER_INFRA_ERROR_PROMPT`, the part `resume_after_infra_error`), the fallback when the backend refused the session, or the same text again. The `agent.infra_error` event says which (`next_sends`). | During the run, from the stream. | `step.sent`, an attempt each. |
| A worker (`worker/checkouts.py`, `worker/program.py`) | `worker_conflict_note` (files its checkout left with conflict markers) and `worker_merge_target_note` (the `refs/foreman/base/<default_branch>` ref fetched for a conflict with the default branch), each a message after the text it was sent. It reports each part (`agent.given_part`: name, text, place, `by`), placed by the same function. | During the run, from the stream, as the worker says it. | `step.added`, the worker's word (`worker_said`). |

The server writes `step.sent` and `step.added` from what the stream told it,
when the run's agent ends (in `_execute_in`, however the agent ends; a lost
lease leaves them unwritten), in one transaction. It does not read the
events back, so pruning them takes nothing from the record. A run whose
every attempt the engine sent the prompt as it was handed over has no
`step.sent`; one no worker added to has no `step.added`.

**What a worker may report** (FOR-298). The server did not see what a
worker did to the text on its machine, so what it says of it is its word,
on a level of its own, and nothing it says is the engine's. It may report
one thing about what a step was given: a message it added after the text
handed over (`agent.given_part` with a `name`, a `text`, `place` `message`
and `by` `worker`; the last two may go unsaid). A part with any other place
(`template`, `field`, `section`), one said to be added by anyone but the
worker, or one with another field is refused at the route
(`domain/given.py` `reported_part`, through `domain/workers.py`
`refused_worker_event`), and the whole batch with it. An accepted one is
read only on a step a worker took (after the server's own
`agent.worker_acquired`, which names it) and is written as `step.added`,
`worker_said`, by `worker:<name>`. The server's retry loop's choice of text
(`agent.infra_error`'s `next_sends`) is the engine's: a worker's stream may
not carry `agent.infra_error` at all, so every `next_sends` read is the
server's own, and `step.sent` stays `engine_ran`. What else a worker's
stream may carry is in `docs/guide/workers.md`.

**The texts a run keeps, and which digest each is checked against.**
`runs.prompt_text` is written with `step.given`, in the same transaction,
after the engine's notes: it is the text the server handed over, and
`sha256(runs.prompt_text)` is `step.given`'s `digest`. Nothing after the
hand-over changes it: not the engine's retry (each attempt's text is
`step.sent`'s), and not a worker (what it says it added is `step.added`'s;
until FOR-298 a worker's note on the first attempt replaced the run's
text, so a worker's word changed the engine's record). `runs.fallback_text`
(migration 71) is the fallback as handed over, written with `step.given`:
`sha256(runs.fallback_text)` is `step.given`'s `fallback.digest`. Pruning
old prompts nulls both.

What is not kept as text, and why: the message an attempt is sent to go on
after a failure is the same constant every time (its text is in the code,
and its digest is `step.sent`'s for that attempt); a worker's note is kept
only as its digest and size in `step.added` (the server did not make it,
and its words are the worker's: the `agent.given_part` event carries them
until the run's events are pruned). The `agent.prompt` event still carries the text
the run was opened with, before the engine's notes; it is pruned with the
run's events, and no digest is checked against it.

**The cost.** A run of a step that resumes a session now keeps a second
text, its fallback: the whole prompt, about as large as the run's first
prompt (most are 10 to 40 KB). Only a run that resumes a session with a
message has one (a person's answer, a corrective retry); every other run
stores what it stored before, its text now with the notes the engine added.
`step.sent` is a few hundred bytes, for the few runs that need it.

**The parts, in order.** First the role's template as rendered
(`template`: the role's own words; a project's copy of the role has its own
digest), then each placeholder it fills, once, in the order the template
first names it, with the text the prompt carries for it (`task_title`,
`task_description`, `acceptance_criteria`, `sprint_context`,
`project_status`, `repo_instructions`, `environment_rules`,
`test_command`, `time_limit`, `previous_feedback`, `previous_output`,
`developer_report`, `git_status`, `changed_files`, `recent_commits`,
`completion_evidence`, `completion_diff`, `plan`, `task_documents`, the
role's own `signal_format`, `record_format`, `ask_format`,
`completion_marker` ...: whatever the template names). A placeholder with
nothing to give is listed with size 0. Then each section or message added
after the template, in the order it is added:

| Part | Place | What it is | Records |
|---|---|---|---|
| `frozen_changes`, `task_documents` | `section` | Added after a project's own template that does not place them. | The documents, as below. |
| `guidance` | `section` | A person's notes to the step (`## Guidance from a user`). | Each note, `note` and its event's id. |
| `notes_to_the_developer` | `section` | The notes a reviewer is shown as context. | As above. |
| `earlier_answers` | `message` | The questions a person answered on the task, as context. | Each answer's run. |
| `answer` | `message` | The answer to the step's own question. | The answer's run. |
| `carried_while_waiting` | `message` | What the task carried while the step waited, for a session it resumes. | None. |
| `retry_instruction` | `message` | The correction of a corrective retry (`### Output Correction`). | None. |
| `postgres_note`, `database_note` | `message` | The notes the step is told when its backend cannot reach the Postgres the project gives, or its sandbox was given no database. | None. |
| `notes` | `section` | Operational notes (ADR-0053 decision 7) delivered to a working role (`## Notes for this step`), kept first then newest up to `max_notes_per_step`. | Each note, `note` and its id. |
| `notes_told_to_the_working_role` | `section` | The same operational notes shown to a deciding role (`## Notes the working role was told`, ADR-0033 framing). | Each note, `note` and its id. |

For a session the step resumes, the prompt is what is sent as its next
message (the answer, a retry's correction): its parts are messages from the
start, and `fallback` describes the whole prompt the step starts with
instead if the backend refuses the session.

**The records a part came from** (`records`, a list of `{"kind", "id"}`):
`role` for the template (the role's id; the run's `role_digest` is its
version); `document` for `task_documents`, each document the task rests on
as `path#heading@commit`, at the commit it was named at; `run` for
`previous_feedback` (the newest run whose result the feedback holds),
`developer_report` and `previous_output` (the run whose report or words
they are) and `plan` (the planner's run); `note` for a person's task note
(its event id) or an operational note (its note id, ADR-0053 decision 7).

**The files** are those the engine wrote under the context directory for
the step to read (`.foreman/context.md` and `.foreman/status.md`, in the
checkout and in the task's worktree), each with its path from the
project's root, its digest and its size as written.

Two steps given the same part have the same digest for it, and a part that
changed between two visits of a step is told by its digest alone. The same
whole prompt has the same `digest`, which is also the fact's subject.

## When a fact is written

**With the record of what it records** (since FOR-290), in the same
transaction, as the step makes it: `step.given` when the prompt is handed
over (above); `tests.result` with each `engine.test_run` event, and
`merge.landed` with the `engine.merge` event, of a built-in step's run
(`workflow_runner/builtin_steps.py` `persist_builtin_event`); `step.changes`
with the `engine.step_changes` event, and `report.claims` with the agent's
completed run that holds the report (`workflow_runner/agent_steps.py`
`_execute_and_record`); the review's facts with the `engine.review_recorded`
event (`_settled_outcome`). `engine/step_facts.py` builds the facts of one
record, and `RunRecords.emit_event` and `complete_run` take them (`facts=`)
and write them through `store.save_event_with_facts` and
`save_run_with_facts`: the record and its facts commit together or neither
does.

Before FOR-290 a step's facts were read from its runs once the step had
ended and queued on the task for the step's closing write. Between the two
they were only in memory: an engine that stopped after a merge landed, an
error after the step (a `GitError` in a check before the route), or a
person's cancel in that window lost them, and nothing rebuilt them
(FOR-F114, FOR-F119). Now a merge that landed is in the ledger even when the
engine stops before the task's move, and the task's later writes have
nothing of the step's to carry. A fact is still about its step and its
visit, and names its run.

**Who established it comes from who wrote the record** (FOR-F121): a fact
the engine ran (`tests.result`, `merge.landed`) is built only from an event
on a run the engine itself made, a built-in step's (`step_facts.is_engine_run`:
backend `builtin`, role `_builtin:...`), and the merge's evidence reads the
tests' result from those runs only (`engine/evidence.py`). An agent's run is
never read for an `engine.*` event, and a worker may not post one: the
server takes from a worker's stream only `agent.*`, `signal.*` and
`command.*` types, and of those not the server's own (FOR-298,
`domain/workers.py` `refused_worker_event`, from `mutations/workers.py`
`record_step_events`; `docs/guide/workers.md`).

`record_fact` (`domain/facts.py`) queues a fact on a task, and
`update_task_engine_state`, `write_task_change` and `save_task` (`store/tasks.py`) write the
queued facts with the task and its moves, in one transaction. A write
refused because the task was cancelled drops them, as it drops its moves.
A person's decision at a gate is queued in `mutations/gates.py` and written
with the gate's move. A hand merge's fact is written with the merge's
`engine.merge` event (`store.save_event_with_facts`), inside the transaction
that records the merge, its run and the task's close
(`mutations/merges.py`).

**A block and its end** are written by the store itself, from the task's
record before and after the write (`domain/facts.py` `block_facts`, read
under the row's lock): every path that blocks or unblocks a task writes
through it, so none is missed. Who acted is the move made in the same
write (a person's `override`, a gate's answer naming the person, a setting's
`policy`); a Block applied when the step ends names who asked
(`store/holds.py`); a question answered names who answered, and a gate's
wait a setting let go names the setting (`store/tasks.py`
`claim_answered_question`, `release_gate_wait`).

## Declared merge requirements (`merge.guard`)

Since FOR-284 (ADR-0053 decision 3), a workflow's `_builtin:merge` step
declares the ledger-backed requirements it needs in `requires` (a closed list
of names in `foreman/domain/merge_requirements.py`, with no expression
language):

| Requirement | Ledger facts read | Lowest level | Policy allowed |
|---|---|---|---|
| `tests_passed` | `tests.result`, with the `tests.plan_checks` of its run | `engine_ran` | No |
| `code_review` | `review.verdict` (`review_kind = "code"`) | `agent_said` | No |
| `security_review` | `review.verdict` (`review_kind = "security"`) | `agent_said` | No |
| `merge_approved` | `gate.decision` | `person_said` | Yes (at `person_said`, via a `policy` transition) |

- **Raising, never lowering a level.** A workflow may list a plain name
  (`"code_review"`) or ask for a higher level (`"code_review:person_said"` or
  `{ name = "code_review", level = "person_said" }`), under the strength order
  `engine_ran > engine_saw > person_said > worker_said > agent_said`. Asking
  for a level below the registry's floor is refused when loaded and when saved.
- **The tests are never left out.** A `requires` without `tests_passed` is
  refused when a workflow is loaded or saved (ADR-0053 decision 4). Text
  already in the database (`kept` in `parse_workflow`: a stored workflow, a
  task's pinned one) still loads; `workflow_use_errors` refuses it for a task
  that starts, and the guard's check `tests_not_required` refuses its merge,
  for every kind of task, and reads the tests all the same.
- **Whose approval.** `merge_approved` reads only decisions and policy moves
  at the merge's own gates (`WorkflowDefinition.merge_gates`): the human gates
  whose approval leads to the merge step directly or through built-in steps
  alone. A plan's approval is not the merge's. The latest decision about the
  commit counts, at whichever of those gates: a denial takes away an earlier
  approval of the same commit, a person's or a setting's, until it is approved
  again. A decision about another commit changes nothing. A workflow that
  names `merge_approved` with no such gate is refused as one without the tests
  is (`unapproved_merge_errors`); for a task already pinned to one, the merge's
  refusal says that no gate gives the approval.
- **Shipped workflows.** `development`, `development_planned` and
  `development_tiered` declare `requires = ["tests_passed", "code_review"]`;
  `development_secure` declares
  `requires = ["tests_passed", "code_review", "security_review"]`.
- **Stored workflows without `requires`.** A project's or workspace's stored
  workflow (or an older pinned instance) whose merge step omits `requires` is
  given the list the old rules would have applied to it by one function,
  `legacy_merge_requirements` (`foreman/definitions/workflows.py`), which is
  the only place the old rules remain. It needs the workflow's roles, which say
  whether a security review is one of them, and refuses without them. Saving the workflow (`save_workflow`)
  writes the resolved `requires` list out into the stored TOML.
- **Evaluation and `merge.guard`.** The guard (`foreman/engine/builtins/completion.py`,
  which names no workflow, step, or kind of review in code) evaluates the
  declared requirements against the task's `facts` and `transitions` for the
  commit to be merged (falling back to `CompletionEvidence` only when the
  ledger holds no matching fact for a pre-ledger task). A requirement cleared
  by an override is reported as `passed_over` with the person and transition.
  The result is written as a `merge.guard` fact (`engine_ran`) with the merge
  step's completed run, and shown by `foreman task timeline` split into what
  the engine ran/saw versus what was said.
- **Non-ledger checks.** Four checks that read repository or task state
  directly rather than the `facts` table (`frozen_files_touched`,
  `no_code_delta`, `docs_only_impl_task`, `missing_acceptance_criteria`) remain
  unchanged outside `requires`, and implementation-only scoping
  (`feature`/`fix`/`refactor`) is preserved so no existing merge decision
  changes.

## Kept for good

Nothing deletes a fact or changes one: the table refuses both (trigger
`facts_kept`). Pruning old runs and events (`foreman/store/runs.py`,
`foreman/engine/retention.py`), deleting a sprint or a task, leave the rows;
a row keeps its run's id when the run is gone. An engine of the version
before this writes no facts and reads none; a task under way when FOR-273
landed has facts from its next step's end, and its older steps are not
rebuilt.

## Reading it

`foreman task timeline <task> [--json]` and `GET /api/v1/tasks/<id>/timeline`
show the facts by visit (a visit's own number: the visit that asked a
question and the one that ran with its answer are two, and so are a capped
step's last visit and the one an unblock runs), what the engine established
(`engine_ran`, `engine_saw`) beside what was said (`worker_said`, `agent_said`,
`person_said`), each with its actor and subject; a visit's `step.given` as
its parts, compared with the step's previous visit; a review's tests beside
what the review check saw of them; and a block and its end between visits:
`docs/guide/a-tasks-timeline.md`. `foreman task show` and `GET
/api/v1/tasks/<id>` no longer list them (FOR-276). Each run in a task's
`runs` still carries `given`: its `step.given` value, or null for a run that
was given no prompt (a built-in step) or that ran before FOR-274. The
dashboard does not show them yet: the views are drawn first
(`docs/design/navigation-draft/`).
