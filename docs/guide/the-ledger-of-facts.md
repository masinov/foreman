# The ledger of facts: what each step established, and who established it

Since FOR-273 (ADR-0053 decision 3), what a task's steps established is a
**fact**, a row of the table `facts` (migration 69), kept for good beside
the moves (`docs/guide/the-ledger-of-moves.md`). Before it, a step's facts
were only in the payloads of its events (`engine.step_changes`,
`engine.merge`, `engine.test_run`, `engine.review_recorded`) and in its run's
record, put together when asked (`foreman/engine/evidence.py`, ADR-0018);
nothing said, fact by fact, whether the engine ran it, saw it in a session,
or was told it, and events are pruned with old runs.

Events are unchanged: they stay the detail. The guard and
`foreman/engine/evidence.py` still build the merge's evidence from the
events and runs (ADR-0018); `tests/test_facts.py` shows the ledger holds
every fact that evidence is built from, with the same values. Reading the
guard's requirements from the ledger is a later task (ADR-0053 decision 3,
"A gate declares what it needs").

## What a fact records

| Field | What it is |
|---|---|
| `instance_id` | The task's workflow instance (`workflow_instances`). Empty for a fact written before the task's first step pinned one. |
| `step`, `visit` | The step the fact belongs to, and its visit as the task counted it. |
| `run_id` | The run that produced it. Kept when the run is pruned: there is no reference to `runs`. |
| `name` | One of the registry's names (below): a closed list in code, `foreman/domain/facts.py` `REGISTRY`. |
| `value_json` | The value, of the shape the name's entry gives. A field the entry does not name is refused. |
| `level` | **Who established it**, one of four, held by the table's check too: `engine_ran` (the engine ran it and read the result), `engine_saw` (the engine saw it in an agent's session), `agent_said` (an agent's statement or judgement), `person_said` (a named person's decision or statement). |
| `actor` | The role (`developer`, `code_reviewer`, `_builtin:run_tests`, ...), the person, the setting with its value, or `foreman` for the engine itself. |
| `subject_json` | What the fact is about: `{"commit": ...}` in the common case; the shape also holds `artefact` (a digest), `dataset` (a snapshot) and `job`, several together. Empty when a fact is about none (a block). |
| `at`, `seq` | When it was established, and the order the ledger lists a task's facts in. |

## The registry: every fact, its levels, and when it is written

A fact is refused when its name is not here, its level is not one its entry
allows, its value does not have the entry's shape, or it names no actor
(`FactError`). `make_fact` checks it, and the store checks it again as it
writes, so a fact made by hand cannot reach the ledger either. The tests'
result is `engine_ran`, and can never be written as said by an agent.

| Name | Levels | When it is written | Value | Subject |
|---|---|---|---|---|
| `tests.result` | `engine_ran` | When the test step ends (`_builtin:run_tests`), one per test run. | `command`, `exit_code` (null when it timed out or could not run), `timed_out`, `duration_seconds`, `counts` read from the JUnit reports (ADR-0035; null when none could be read), `on` and `worker` for a run on a worker. | The commit tested. |
| `step.changes` | `engine_saw` | When an agent's step that moved the task branch ends (ADR-0038). | `from_sha`, `to_sha`, `from_default_branch`, `files` (at most 200, each with lines added and removed), `files_total`, `added`, `removed`. | The commit it ended on. |
| `report.claims` | `agent_said` | When an agent's step that returns a developer's report ends. | The claims the engine reads (`engine/report_words.py`): `summary`, each criterion with `verified` and `verification`, and `not_verified`. | The run's commit. |
| `review.verdict` | `agent_said` | When a decision role's step ends with a decision (`engine.review_recorded`). | `outcome` (the run's, as the guard's evidence reads it), `decision`, `review_kind` (`code`, `security`, or none). | The branch head it decided on. |
| `review.criteria` | `agent_said` | With the verdict, when its record lists criteria. | Each criterion with the `status` the reviewer gave it (`verified`, `judgement`, ...). | As the verdict. |
| `review.tests` | `agent_said` | With the verdict, when its record lists tests. | Each test command with the `result` the reviewer gives it (`passed`, `failed`, `could_not_run`) and its `detail`. | As the verdict. |
| `review.command` | `engine_saw` | With the verdict: one per command its record cites (a criterion's `ran`, or `tests`) that the review check confirms the review ran (`engine/verdict.py`). | `command`, `cited_as` (`ran` or `tests`), `exit_code` and `failed` as the runner recorded them (null when it recorded none; a test's is the run that gives its result, `exit_of_test`), and `ran` when the line run differs. | As the verdict. |
| `gate.decision` | `person_said` | When a person decides at a human gate (`foreman approve`, `foreman deny`, the dashboard's decision or Send back). A gate a setting answers (`merge_approval=auto`) writes none: its move says `policy`. | `decision`, `note`, `policy`. | The commit decided on. |
| `merge.landed` | `engine_ran`, `person_said` | When the merge step lands the branch, or names the merge that carried its work (`engine_ran`); when a person records a merge they made outside the engine with `foreman task done --merged` (`person_said`). | `sha`, `target`, `target_before`, `branch`, `branch_head`, `commits` (at most 50) and `commits_total`, `changes`, and `carried_by` for work another merge carried. | The merge commit. |
| `block.started` | `engine_ran`, `agent_said`, `person_said` | In the write that blocks the task, or that replaces its block with one of another kind: `person_said` for a person's Block (named, also when it waited for the step to end), `agent_said` for an agent's blocker or question (the role), else `engine_ran` (`foreman`). | `kind` (`domain/blocks.py`), `scope`, `resume_at`, `reason`, and `replaced` (the kind before) for a replacement. | None. |
| `block.ended` | `engine_ran`, `person_said` | In the write that takes the task out of blocked: `person_said` when a person ended it (Unblock, a gate's answer, a question answered, a cancel, a close by hand), named; `engine_ran` when a setting let a gate's wait go (the setting named) or the engine itself did. | `kind` of the block that ended, `status` after it, `how` (the move's outcome: `unblock`, `approve`, `answered`, `released`, ...). | None. |

## When a fact is written

**When its step ends** (ADR-0038), in the same transaction as the step's
move where there is one. The runner (`workflow_runner/base.py`) notes the
runs a step starts with, and when the step has ended reads the runs it made
(`engine/step_facts.py` `facts_of_step`: the events and records listed
above). It queues the facts on the task right before the write that ends
the step: the move it follows, the block it ends in, or the wait for a
person's answer. No save before that writes them. `record_fact`
(`domain/facts.py`) queues a fact on a task, and `update_task_engine_state`
and `save_task` (`store/tasks.py`) write the queued facts with the task and
its moves, in one transaction. A write refused because the task was
cancelled drops them, as it drops its moves.

A person's decision at a gate is queued in `mutations/gates.py` and written
with the gate's move. A hand merge's fact is written in the transaction that
records the merge (`mutations/merges.py`).

**A block and its end** are written by the store itself, from the task's
record before and after the write (`domain/facts.py` `block_facts`, read
under the row's lock): every path that blocks or unblocks a task writes
through it, so none is missed. Who acted is the move made in the same
write (a person's `override`, a gate's answer naming the person, a setting's
`policy`); a Block applied when the step ends names who asked
(`store/holds.py`); a question answered names who answered, and a gate's
wait a setting let go names the setting (`store/tasks.py`
`claim_answered_question`, `release_gate_wait`).

## Kept for good

Nothing deletes a fact or changes one: the table refuses both (trigger
`facts_kept`). Pruning old runs and events (`foreman/store/runs.py`,
`foreman/engine/retention.py`), deleting a sprint or a task, leave the rows;
a row keeps its run's id when the run is gone. An engine of the version
before this writes no facts and reads none; a task under way when FOR-273
landed has facts from its next step's end, and its older steps are not
rebuilt.

## Reading it

`foreman task show` lists the facts under **Facts**, by step and visit, each
with its level, its actor and its subject. `foreman task show --json` and
`GET /api/v1/tasks/<id>` give them as `facts`: a list of groups
`{"step", "visit", "facts": [...]}` in the order each step's visit was first
reached, each fact with `name`, `value`, `level`, `actor`, `subject`,
`run_id`, `instance_id`, `seq` and `at`. The dashboard does not show them
yet: the views are drawn first (`docs/design/navigation-draft/`).
