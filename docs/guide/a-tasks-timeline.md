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
step, status, backend, model, cost and start, when its `workflow.step_started` event was written,
and whether its prompt and its events are still kept; never a run's
content. A pruned task's timeline is the same as it was but for when each
visit started (read from its first ledger record once its runs are gone,
`start_read_from: ledger`), its runs' `kept` marks, and its runs listed
under `runs_not_kept`. `tests/test_task_timeline.py` prunes a task and
compares. And it reads when migration 70 was applied
(`schema_migrations.applied_at`, below).

The rule: the timeline is a reading of the record and adds nothing to it
(FOR-302). A visit is the records of one step and one number; every run of
the task on record is shown once; a sentence is printed only when the
record says it.

The code: `foreman/domain/timeline.py` (`build_timeline`, pure),
`ReportService.timeline` (`foreman/services/reports.py`), the text in
`foreman/cli/tasks/timeline.py`. Both surfaces show a person by login
(`show_actors`), so the two documents are one.

## How a visit is found

- A **visit** is a step and the visit's own number (`tasks.step_visit_numbers`:
  one more each time the engine enters the step, never given back; FOR-F120).
  Every fact written under a step and a number, and every move made from
  one, belong to that visit, in whatever order a write put them: a gate a
  person decides writes its move, then its `gate.decision`, and both are
  the gate's one visit. A move from no step, or from a step no visit
  of which had started (no number), and a fact with no step or no number,
  are entries of their own (`move`, `fact`).
- The **move out** is the visit's first move that leaves it: to another
  step, or the step's own outcome sending it to the same step again. A
  person's move that leaves the task where it is (a merge waiver) is listed
  under the visit's `moves`. A move written under the visit's number after
  it was left (a person's move from a step the engine had not entered
  again) is an entry of its own.
- **Its runs**: every run its records name, and every run on record that
  no record names and that started while the visit was open (from the end
  of the step's visit before it to its own move out; a visit with no move
  out was open until the step's next visit began, or still is): the run
  that entered a gate and waited for the person, a step still running.
  The visit the task is at now is shown, with its run, before the ledger
  holds anything of it. In the order they started. A corrective retry is a
  second run of the same visit, and an answer's record is the run of its
  move out. What was handed over belongs to a run:
  each run lists every `step.given` of it (with the fallback), every
  `step.sent` (what its attempts were sent after the hand-over) and every
  `step.added` (what a worker says it added), each as the fact itself, so
  nothing of them is left out; they are not listed again among the visit's
  facts. A run's `kept` says whether its record, its prompt and its events
  are still kept; `prompt` is null for a run that never had one (a
  built-in step's, or a pruned run with no `step.given`).
- **When it started** is its earliest record, not the move that brought
  the task to the step: the earliest of its runs' `workflow.step_started`
  (else a run's start, `runs.started_at`, else `created_at`) and its first
  record in the ledger (`start_read_from`: `step_started`, `run`,
  `ledger`). So a gate's visit starts when the gate was entered, not when
  the person decided, and a visit after a question, a quota pause (which
  leaves no move) or a block at the step starts after it. **When it
  ended**: its move out.
- **What it was given** (`given`) is its hand-over, its first run's first
  `step.given`, read whole (`read_from`): for a short message to a session
  it resumes (an answer, a retry's instruction), which carries a fallback,
  its fallback, the whole prompt it would start with; for any other, its
  own prompt, which is whole, including one that resumes its session with
  the whole prompt and so has no fallback (a developer's visit after a
  review's deny). Its parts are compared by name, in order, with the step's
  last hand-over before it (`compared_with_visit`, `compared_with_run`):
  never a retry's short message, which is a later run's. A visit compared
  with nothing is called the step's first only when it is the step's visit
  1; a later one (the ledger began after the step's first visits) has no
  earlier hand-over on record, and the text says that. `same`, `changed`, `added`; the names
  not given now are `removed`.
- **Rows written before migration 70** was applied were numbered by the
  cap's count, which a question, a quota or a set-back gave back: one
  number may be two visits'. The ledger began at migrations 68 and 69, and
  a database that ran an engine between them and 70 holds such rows
  (Foreman's own did, for some hours on 2026-12-08), so they are still read
  apart, but only they: whether a record was written before is read from
  the database's own record of when migration 70 was applied
  (`schema_migrations.applied_at`), never from the order of two writes. In
  such a number a fact after the visit's move out starts the next visit
  unless it names the run the move names (the same write: a gate's
  decision and its move), and so does a hand-over to another run after a
  block ended since the visit's facts. Each visit of such a number is
  marked `shares_number`; records written since are one visit.
- **The engine's facts and what was said**: `engine_ran` and `engine_saw`
  under `engine`, `worker_said` (a worker's `step.added`), `agent_said` and
  `person_said` under `said`, in the
  ledger's order. A `review.tests` (what the review says of each test it
  ran) carries the review check's comparison from the visit's
  `review.command` facts (what the engine saw it run, with the exit):
  `confirmed`, `contradicted`, `no_exit_recorded`, `not_seen`, or
  `not_compared` for a result other than passed, which the check does not
  compare (`foreman/engine/verdict.py` `exit_contradicts`). Nothing is
  judged again: the comparison reads what the check recorded. A merge step's
  `merge.guard` fact carries `guard`, grouping its declared requirements into
  `met_by_engine` (`engine_ran`, `engine_saw`), `met_by_said` (`agent_said`,
  `person_said`, `worker_said`, `policy`), `passed_over` (with who passed it
  over), `unmet`, and `not_applicable`; the text prints each requirement on
  its own line with its level and actor or override.
- **A step passed over**: a move whose route a condition chose
  (`facts_json`) and that did not go where the default route goes names the
  default's step as passed over, with the conditions that held and their
  values as they were read. When the default was taken, the steps the routes
  tried before it lead to are `not_taken` (FOR-340). The move does not record
  them: they are read from the instance's pinned workflow, only for a move of
  that instance, and only for a route with a condition the move says did not
  hold.

## On the dashboard

The task's Timeline tab (`frontend/src/pages/task/TimelineTab.jsx`, drawing
`docs/design/navigation-draft/09-task-timeline.html`) draws the document the
API returns. Its words are in `timelineWords.js`:

- A visit's number in the tab is its place in the task; the step's own number
  follows it as "visit 2".
- A step passed over is a row after the visit it was passed over from. When a
  condition did not hold and the pinned workflow is not on record, the row says
  the step is not on record.
- A note is read as it is now (`GET /projects/<id>/notes/<note>`) when what a
  step was given is opened. It is "kept" when a person wrote it or kept it
  before the step was given it, else "reported", with what it is now beside it.
- A run pruning removed no longer names its role: an agent's fact of the visit
  still does, or a fact only a built-in step writes (`tests.result`), else the
  tab says who ran it is not on record.
- A command is cut after its second line, with Show all. In one visit, the same
  command that ended the same way is one line with how many times ("3 times"):
  one that differs in anything its line says (who established it, its exit, its
  commit, its counts) keeps a line of its own, and each output is kept
  (`factLines`). The document the API returns still lists every fact.
- A fact with no words of its own is shown field by field, so a new name in
  the registry is never hidden.
- Of a `before_ledger` run the tab says only that it started before the task's
  first record, not why: Foreman's own records (role `_builtin:orchestrator`,
  such as `document_changed`) are made on tasks that have not started. A task
  with only those and its filing reads "Nothing has run on this task yet".
- The path laid over a drawn workflow (`frontend/src/pages/workflow/drawingWords.js`
  `pathOf`) is counted from these same rows, and every move a person made has a
  place in it: on its edge between two steps; over the step it led to when the
  task was parked at none ("put here by an override"); over the step it left for
  none ("taken off by an override") or left the task at (a waiver, "override
  here"); and one from no step to no step is told in the drawing's key.

## Runs apart

Every run of the task on record is in a visit's `runs` or in `runs_apart`,
once (`tests/test_timeline_adds_nothing.py` counts them for a task with a
gate waited at, a block and its end, a person's move and a step still
running). A run no visit holds is listed apart with what it is (`as`):

- `filing`: the task's `file` (or `intake`) run, the filing of the task,
  not a step it ran. The text prints it as `Filed: <when> by <role>`; a
  task filed and not started reads `Not started: nothing in the ledger
  yet.`, and once started its filing is not a run before the ledger.
- `before_ledger`: a run the ledger names nowhere that started before its
  first record, or that has no record to start before. Two kinds are: a run
  from before moves (migration 68) and facts (69) were kept, and a record
  Foreman made itself (role `_builtin:orchestrator`, such as
  `document_changed`), which a task that has not started may have too. So the
  text says when such a run started and never why it is apart. A task with
  only its filing and Foreman's own records reads `Not started: nothing in the
  ledger yet.`, then `Foreman made 1 record about this task:`. One that ran
  reads `No move or fact of this task is on record; 2 runs of it are:`, and
  points to `foreman task show` and `foreman transcript`.
- `of_no_visit`: a run named only by a move or a fact of no visit
  (`named_by`), or one that started when no visit of its step was open (a
  person's record of a block, an unblock or a move, when it is a run of
  its own).

"Nothing on record yet." is kept for a task with no run and no record.

## The text

The text prints the same, and says only what the record says: a visit
whose start is read from the ledger says "its run is not kept" only when
it names a run that is not there (a visit whose only record is a person's
move names none); "the step's first hand-over" only for visit 1; and a
task with no workflow instance that has run reads `Workflow: none on
record`, not "no step has started", which is kept for a task that has
not. A fact's value is printed `field=value`, the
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

A move names the records of the ledger its outcome was read from
(`transitions.rested_on_json`, migration 86, FOR-301; which they are for each
step: `docs/guide/the-ledger-of-moves.md`). The timeline finds each by its id
and shows it as `rested_on`, with its level, its actor, the commit it is about
and the step and visit it was established at: at the merge, the merge, its
approval, and the tests and the review the guard was met by. A record that is
a move (a setting's approval, a check a person passed over) has who made it
(`policy`, `override`) as its level and its outcome as its name.

`rested_on` is empty for a move whose outcome was read from no record, and
null for one written before moves named them. The text says "it names no
fact" of both, and of the second why; the tab the same. Neither is worked out
from the facts that stand beside the move. The text says it of a visit's move
out only.

A move whose route a condition chose keeps the conditions it read too
(`transitions.facts_json`: the trigger, the conditions that held and not,
their values, and, for a path condition, the changes read at a commit), and
the text names that commit. Those conditions are not facts of the ledger:
they have no level and no actor, and say why the route was taken, not what
the outcome was read from.

## Blocks

`block.started` and `block.ended` are not a visit's facts: each block is an
entry of its own, the start with the end that follows it, with the kind,
the scope and who (the level and the actor of each). A block replaced by
another ends with `how: replaced`; an end with no start on record (a block
made before FOR-273) has `started: null`.

## What the manager decided

While a person has put the manager in charge of the project
([the manager in charge](the-manager-in-charge.md)), each thing it decided
about the task is an entry of its own (`decision`): what it did, why, the
person on whose behalf, the mandate and the proposal. What came of it, a
move, a block, a gate's decision or an answer, stands where it always does
and names `agent:manager`, never the person.

## The order

Entries are ordered by time: a visit by its start, a block by its start, a
move, a fact or a decision by its own. At the same instant a move comes
before the visit it leads to, and a decision before what came of it.
