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
(`workflow_instances`): records kept for good. Beside them it reads the
task's runs still on record (`RunStore.runs_on_record`): each run's role,
step, status and start, when its `workflow.step_started` event was written,
and whether its prompt and its events are still kept; never a run's
content. A pruned task's timeline is the same as it was but for when each
visit started (read from its first ledger record once its runs are gone,
`start_read_from: ledger`), its runs' `kept` marks, and its runs listed
under `runs_not_kept`. `tests/test_task_timeline.py` prunes a task and
compares.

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
- **Its runs**: every run its records name, in the order they started. A
  corrective retry is a second run of the same visit, and an answer's
  record is the run of its move out. What was handed over belongs to a run:
  each run lists every `step.given` of it (with the fallback), every
  `step.sent` (what its attempts were sent after the hand-over) and every
  `step.added` (what a worker says it added), each as the fact itself, so
  nothing of them is left out; they are not listed again among the visit's
  facts. A run's `kept` says whether its record, its prompt and its events
  are still kept; `prompt` is null for a run that never had one (a
  built-in step's, or a pruned run with no `step.given`).
- **When it started** is its own first record, not the move that brought
  the task to the step: its earliest run's `workflow.step_started`, else
  that run's start (`runs.started_at`, else `created_at`), else, its runs
  pruned, its first record in the ledger (`start_read_from`). So a visit
  after a question, a quota pause (which leaves no move) or a block at the
  step starts after it. **When it ended**: its move out.
- **What it was given** (`given`) is its hand-over, its first run's first
  `step.given`, read whole (`read_from`): for a short message to a session
  it resumes (an answer, a retry's instruction), which carries a fallback,
  its fallback, the whole prompt it would start with; for any other, its
  own prompt, which is whole, including one that resumes its session with
  the whole prompt and so has no fallback (a developer's visit after a
  review's deny). Its parts are compared by name, in order, with the step's
  last hand-over before it (`compared_with_visit`, `compared_with_run`):
  never a retry's short message, which is a later run's. A visit compared
  with nothing is the step's first. `same`, `changed`, `added`; the names
  not given now are `removed`.
- **Rows numbered before migration 70** were numbered by the cap's count,
  which a question or a quota gave back: one number may be two visits'.
  They are read apart: a fact after the visit's move out, or a hand-over to
  another run after a block ended since the visit's facts, starts the next.
  Each visit of such a number is marked `shares_number`; since migration 70
  no two visits share one.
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

## Runs before the ledger

The runs of the task that the ledger names nowhere and that started before
its first record are listed apart (`before_ledger`): a task that ran before
moves (migration 68) and facts (69) were kept has only these, and the text
says so and points to `foreman task show` and `foreman transcript`, instead
of "Nothing on record yet.", which is kept for a task that never ran.

## The text

The text prints the same. A fact's value is printed `field=value`, the
fields its registry entry names first (what it must hold, then what it
may), then the rest by name; the fields it must hold are always printed,
each cut to 100 characters with `...`, the others while the line is under
240, and those left out are named in a mark, `[cut: ...; --json has it
whole]`. So a test result shows its exit code and whether it timed out, and
a merge its commit and target. A part of size 0 was given nothing and is not
listed (the JSON keeps it). A run's `step.given`, its fallback and
`step.sent` are printed as `task show` printed them before the timeline:
`prompt <digest> (<size> bytes)`, `resumes its session`, the files, the
parts; `attempts 1: prompt <digest>; 2: fallback <digest>`.

## What a move rested on

A move whose route a condition chose keeps the conditions it read
(`transitions.facts_json`: the trigger, the conditions that held and not,
their values, and, for a path condition, the changes read at a commit), and
the text names that commit. Those conditions are not facts of the ledger:
they have no level and no actor, and a move names no fact (no fact's id),
so which of the visit's facts an outcome rested on (a review's verdict, a
merge's) is not on record. The timeline does not guess it; the task's
facts are listed under its visit, beside the move.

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
