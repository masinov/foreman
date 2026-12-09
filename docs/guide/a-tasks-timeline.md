# A task's timeline: how the ledger is read into visits

Since FOR-276 (ADR-0053, build order step 2), one reader turns a task's
ledger into what the owner asked for: "what has been done at every step and
what has been passed as evidence".

    foreman task timeline <task> [--json]
    GET /api/v1/tasks/<id>/timeline

`--json` prints the document the API returns; the manual
(`docs/MANUAL.md`, "A task's timeline") lists every key. This topic says how
the document is made from the records, so that a reader knows what each
part rests on.

## What it reads

The task's moves (`transitions`), its facts (`facts`), the revoked
overrides (`override_revocations`) and its workflow instance
(`workflow_instances`): records kept for good. Of the runs it reads only
whether each run the ledger names is still kept, with its prompt and its
events (`RunStore.runs_kept`), to mark the detail that pruning removed. It
reads no event and no run's content, so a pruned task's timeline is the
same as it was, with its `kept` marks changed and its runs listed under
`runs_not_kept`. `tests/test_task_timeline.py` prunes a task and compares.

The code: `foreman/domain/timeline.py` (`build_timeline`, pure),
`ReportService.timeline` (`foreman/services/reports.py`), the text in
`foreman/cli/tasks/timeline.py`. Both surfaces show a person by login
(`show_actors`), so the two documents are one.

## How a visit is found

- A **visit** is a step and the visit's own number (`tasks.step_visit_numbers`:
  one more each time the engine enters the step, never given back; FOR-F120).
  Every fact written under a step and a number, and every move made from
  one, belong to that visit. A move from no step, or from a step no visit
  of which had started (no number), and a fact with no step or no number,
  are entries of their own (`move`, `fact`).
- The **move out** is the visit's first move that leaves it: to another
  step, or the step's own outcome sending it to the same step again. A
  person's move that leaves the task where it is (a merge waiver) is listed
  under the visit's `moves`. A move written under the visit's number after
  it was left (a person's move from a step the engine had not entered
  again) is an entry of its own.
- **When it started**: the latest move to the step after the step's
  previous visit ended and not after the visit's first record; with none,
  the first record. **When it ended**: its move out.
- **What it was given** is its latest `step.given`; its parts are compared
  by name, in order, with those of the latest previous visit of the same
  step that has one (`same`, `changed`, `added`; the names not given now
  are `removed`). `step.given` and `step.sent` are not listed again among
  its facts.
- **The engine's facts and what was said**: `engine_ran` and `engine_saw`
  under `engine`, `worker_said` (a worker's `step.added`), `agent_said` and
  `person_said` under `said`, in the
  ledger's order. A `review.tests` (what the review says of each test it
  ran) carries the review check's comparison from the visit's
  `review.command` facts (what the engine saw it run, with the exit):
  `confirmed`, `contradicted`, `no_exit_recorded`, `not_seen`, or
  `not_compared` for a result other than passed, which the check does not
  compare (`foreman/engine/verdict.py` `exit_contradicts`). Nothing is
  judged again: the comparison reads what the check recorded.
- **A step passed over**: a move whose route a condition chose
  (`facts_json`) and that did not go where the default route goes names the
  default's step as passed over, with the conditions that held and their
  values as they were read.

## Blocks

`block.started` and `block.ended` are not a visit's facts: each block is an
entry of its own, the start with the end that follows it, with the kind,
the scope and who (the level and the actor of each). A block replaced by
another ends with `how: replaced`; an end with no start on record (a block
made before FOR-273) has `started: null`.

## The order

Entries are ordered by time: a visit by its start, a block by its start, a
move or a fact by its own. At the same instant a move comes before the
visit it leads to.
