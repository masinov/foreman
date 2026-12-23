# ADR-0053: Workflows On Record

- Status: Accepted (owner, 2026-12-08: "I agree with you" on the five
  principles as revised after the outside review; "I agree with your
  recommendations" on block scope, fresh agents and a step's recorded
  context; "I agree with your note's proposal" on notes. The words, and what
  each answered, are in the two directions named below)
- Date: 2026-12-08
- Amends: ADR-0018 (the facts before a merge become the facts of any step,
  kept in a ledger), ADR-0025 (a sprint is finished by its workflow's last
  steps), ADR-0027 rules 4 and 5 (they hold for a workflow that merges),
  ADR-0033 (a note may be about more than one task), ADR-0051 decision 2 (a
  task that asked a question gives its place back) and decision 3 (a task
  waiting for a person still counts in what conflicts), ADR-0045 (a finding
  may carry a note)
- Builds on: ADR-0024 (definitions in the database), ADR-0038 (facts are
  recorded when a step ends), ADR-0041 (routes on facts), ADR-0043 (holds),
  ADR-0046 (a system's records; "rests on"), ADR-0047 (workers), ADR-0050
  (who may decide), ADR-0051 (several tasks at once; resources)
- Roadmap: stage 8 (above the task) and the first part of stage 9 (memory)
- Evidence and reasoning:
  `docs/proposals/2026-12-07-workflow-structure-research.md` (a review of the
  research of 2025 and 2026, with the models each result was tested on),
  `docs/proposals/2026-12-08-outside-review-of-the-workflow-design.md` and
  `docs/proposals/2026-12-08-outside-review-of-notes-between-agents.md` (two
  reviews by another model, which read this repository)
- Directions: `docs/directions/workflows-above-the-task.md`,
  `docs/directions/a-memory-foreman-keeps-and-loads.md`

## Context

**What the owner asked for.** Workflows at sprint level, ways to pass over a
step, and workflows shown as graphs; and, in the owner's words, "our goal is
not just to succeed at a task but have repeatable controlable and auditable
workflows where we know what has been done at every step and what has been
passed as evidence". And: "solid, robust, versatile and open for
customization, but not just fit everything in ... elegant, abstract, for
things to 'make sense', instead of plagued by many small bread crumb
additions".

**What exists.** A task's workflow is a graph in TOML: steps, and transitions
fired by a step's outcome, some chosen by conditions on recorded facts
(`when`, ADR-0041). The facts before a merge are built by
`foreman/engine/evidence.py` and judged by a guard written in code
(ADR-0018). A person can waive some of the guard's checks. A reviewer's
claims are compared with the commands its session ran. A step's repository
facts are recorded when it ends (ADR-0038). Agents report what is wrong as
findings (ADR-0045). Every step starts a fresh agent, whose prompt the
engine assembles from named parts; the backend's own memory is off. A
sprint's life is written in code (ADR-0025).

**What the research says** (the first proposal named above; most of it is
measured on coding work):
- Structure inside an agent's step (prescriptive prompts, fixed limits, more
  agents) costs strong models and helps weak ones. The main source is a
  preprint of December 2026, not reviewed or replicated, and it tests no step
  graph, gate or approval.
- Structure between steps has measured value where it runs something: tests
  as a gate, a reviewer given what was run, a permitted way to stop and ask.
- An agent's account of its own work is wrong often enough to matter, and
  instructions barely change that. What helped: checks the agent cannot
  change, an outcome that asks a person, and checking the work, not the
  report.
- A step is not repeatable, at any setting.
- Nothing measured was found on hooks, on rules that skip a step, or on how
  to draw a workflow. Those parts below rest on practice and argument.

**What the outside review found in the code** (the second proposal; each
checked by reading):
- A run, a worker's step and a usage record must belong to a task, so nothing
  above the task can run a step.
- A workflow that does not test, merge and mark done is refused (ADR-0027),
  and the merge guard's rules are in code, with a workflow's and a step's
  name written in them.
- The workflow is the project's, not the task's, and a task does not keep the
  one it started with.
- A waiver is its own record, apart from the task's other moves, and its
  authority is weaker than the approval's.
- A task's events are deleted with it, and old events are pruned, so the
  record of what was passed as evidence is not durable.

## Decision

### 1. One kind of workflow, at the task and above it

- **A workflow instance** is one owner going through one definition: the
  definition as it was when the instance started, the step it is at, its
  visits and its moves. A task has one. A sprint has one.
- **A task keeps the workflow it started with.** The definition is pinned when
  the task's first step starts, and a later edit of the project's workflow
  does not reach it. A task names its workflow; without a name it takes the
  project's. A project may say which workflow its tasks get by their type and
  labels (`workflow_rules`), and the rule that chose is recorded. A run
  records which version of its role's definition it ran with.
- **The upper level is one step kind, not a second engine.** `_builtin:run_tasks`
  runs its owner's tasks to their end, each through its own workflow, under
  `parallel_tasks`, their dependencies and their resources (ADR-0051), and
  ends when every one is done or cancelled.
- **A sprint's workflow** is a workflow whose instance the sprint owns. The
  project names it (`sprint_workflow`), a sprint may name another, and it is
  pinned when the sprint starts. The shipped default does what the engine
  does today: the tasks, then the decision to finish (a human gate under the
  `sprint_completion` policy, ADR-0025), then the close (the sprint completed,
  its checkpoint, tag, changelog and copies, and the next sprint started:
  ADR-0036, ADR-0037, ADR-0040).
- **A check that fails sends the sprint back to its tasks.** A step after the
  tasks (a command on the integrated branch, say) that fails goes to a step
  that creates a fix task (decision 5), then back to the tasks step, which
  runs only what is not finished, then to the check again. The loop is
  bounded by the steps' `max_visits`; at the cap the sprint is blocked for a
  person.
- **No step is placed between particular tasks.** A check one task needs
  before another starts is a step of the first task's workflow, or a task the
  other depends on.
- **Not built now:** an agent step that belongs to a sprint (a role that looks
  at the whole sprint), and an instance that owns sprints (a goal). The record
  allows both.
- **One mechanism in the end.** Until a task's own place moves into the
  instance record, a task keeps its fields and the two are read through one
  seam; nothing new reads the task's fields directly. Moving them is a task
  of its own, last.

### 2. Every move is on record, with who made it

- **A transition** is one move of an instance from a step to a step. It
  records: the steps, the outcome that fired it, **who made it**, the commit
  or other subject it was about, and when. Who made it is one of:
  - `step`: the step's own outcome chose a declared edge. A person's answer
    at a gate step is the gate's outcome, with the person named.
  - `policy`: a project setting answered in a person's place (an automatic
    merge approval), with the setting named.
  - `override`: a person moved the instance where the step's outcome did not
    lead, or past a check that refused. It names the person, a reason, where
    the outcome would have led and each check passed over.
- **A route chosen by a condition** records the facts that held, with their
  values as they were (the commit, the paths that matched, the path groups'
  patterns), and the step the default route would have gone to. A step passed
  over is then on record as passed over, with why.
- **Conditions read recorded facts only** (ADR-0041's `when`), never a
  model's judgement.
- **A waiver is an override.** The merge waivers become override moves and
  are no longer a record of their own. An override needs the authority the
  decision it replaces needs: the task's responsible person or an owner of
  the project (ADR-0050).
- **The record outlives the work.** Transitions (and the facts of decision
  3) are a ledger: they are not deleted with a task and not pruned with old
  events. Events stay the detail; the ledger is what is kept.
- **Not built:** hooks or callbacks. Every case found for one has a home
  already: an event and its webhook, an ordinary step, a resource, a step's
  recorded fact. And no split into branches that run at once inside one
  task's workflow: tasks in parallel under a sprint cover it.

### 3. Every fact says who established it and what it is about

- **Four levels of who established a fact:**
  - `engine_ran`: the engine ran it and read the result (a test command's
    exit code, a merge, a file's digest);
  - `engine_saw`: the engine saw it in an agent's session (a command the
    agent ran and its exit code, the files it read, the commits it made);
  - `agent_said`: an agent's statement or judgement (a review's verdict, a
    criterion marked covered, a report);
  - `person_said`: a named person's decision or statement.
- **The subject** is what the fact is about: a commit, or an artefact's
  digest, a dataset's snapshot, a job, or several together. "The commit" is
  the common case, not the rule.
- **A fact is written when its step ends** (ADR-0038), into the ledger, with
  the run that produced it. The tests' result, a review's verdict and the
  commands confirmed for it, a gate's decision and a merge are facts; so is
  what a command step ran (decision 4).
- **A gate declares what it needs.** The requirements of a workflow's merge
  step are declared on the step, each naming a fact and the level it must
  have. The shipped workflows declare what the guard of ADR-0018 requires
  today, unchanged; the guard reads the declaration and the facts, and no
  longer names a workflow, a step or a kind of review in code.
- **The record shows which gates were mechanical and which were a
  judgement.** A requirement met by `agent_said` or `person_said` is shown as
  that, never as proved by the engine.
- **What a step was given is on record.** The named parts a step's prompt
  was assembled from are a fact of the step, each part with its digest; the
  run keeps the text. A note or a statement given to a step is named there
  by its id.

### 4. A task is a unit of work with its own workflow, whether or not it merges

- **A workflow without a merge step is sound.** Its tasks end without a
  merge, and their branches are kept as what they produced. ADR-0027's rules
  4 and 5 hold for a workflow that has a merge step: the end is reached only
  through the merge, and the merge only with the tests passed since the last
  step that may have changed the code. So a merge step's `requires` always
  names `tests_passed` (decided for the owner, 2026-12-23): a list without it
  is refused when the workflow is saved or a task starts with it, and a task
  already pinned to one is told so at its merge, not merged.
- **The rule that protects a branch is separate:** nothing an agent or a
  person judged reaches a protected branch except through a task's review
  and merge. What the engine writes by rule (an ADR's number, the generated
  copies, a checkpoint) is a step, as today.
- **A command step.** `_builtin:command` runs a command the workflow names,
  on the server or on a worker, with the resources it declares, and records
  what it ran as an `engine_ran` fact: the command, the exit code, the
  subject, the time, a digest of the output. The test step is a command step
  that also reads the test report (ADR-0035). The executor is entered through
  start, follow and cancel, so a job on an outside manager (ADR-0051 decision
  9) fits behind the same seam later.

### 5. A step may create tasks, under a cap; finished work is not rewritten

- **`_builtin:create_tasks`** creates tasks in its owner sprint, from
  templates the workflow declares or from the recorded failure of a step.
  They are accepted by the step: the workflow's declaration is the decision,
  and the transition records it. The step has a cap on the tasks it may
  create in one instance, beside its `max_visits`.
- **A fix task is linked, not blamed.** A task created from a failed check
  carries the failure (the command, its output's end, the commit) and the
  merges since the check last passed. Which task let the defect in is set
  after it is diagnosed (ADR-0045 `introduced_by`); the engine does not
  decide it by running the check over the merges.
- **A merged task is not reopened.** Work on what it merged is a new task
  that names it (it depends on it), or a finding against it when what it
  merged is wrong (ADR-0045). A task that has run is cancelled, never deleted. Correcting
  which commit is recorded as a task's merge stays possible, as its own
  audited act (ADR-0049).
- **Both refusals read what is kept** (FOR-293, finding FOR-F123). A merge
  is read from `task_merges` and a started step from the task's workflow
  instance, both kept for good, not from the `engine.merge` and
  `workflow.step_started` events or the runs that retention prunes; the
  events are read only for a task without a key and a task whose steps
  started before instances were recorded.
- **Deleting a sprint keeps the rule** (FOR-319, finding FOR-F91). A sprint
  is deleted with its tasks, so one with a task that ran or merged is
  refused, whole; it is cancelled instead, or stays when it is finished.
- **As built** (FOR-280). The cap is `max_tasks`, required, counted over
  the tasks the step created in the instance (`task_origins`); a creating
  step routes `created` and `capped`. A sprint's step with `max_visits`
  counts its entries since a person last decided (a gate a person answered,
  or a person's move), so a person who sends the sprint back gets the check
  again. "Since the check last passed" is in the sprint (since its start
  when it has not). A sprint's check runs on the server in a clone at the
  default branch's head; on a worker is left for later.

### 6. A block holds what depends on it

- **A task that cannot go on without a person** (it asked a question, or it
  is blocked) holds itself, the tasks that depend on it, and the tasks that
  conflict with it by ADR-0051 decision 3. Every other task of the project
  goes on.
- **It gives its place back and keeps its conflicts.** ADR-0051 decision 2
  let a blocked task give its place back and a question keep it, which with
  one place held the queue; and a task without a place no longer counted in
  what conflicts. Now neither holds a place, and both still count in what
  conflicts. When the person has answered, the task takes the next free
  place, before tasks that have not started.
- **What it holds, exactly** (FOR-292, finding FOR-F122). A waiting task
  holds the tasks that depend on it and the tasks whose plans overlap its
  own; it does not hold a task it depends on, which goes on. On the `alone`
  label it holds nothing and is held by nothing: `alone` means nothing else
  moves while the task runs, and a waiting task does not move. Once it goes
  on, it is a candidate like any other and the `alone` rule applies to it.
- **A task at a gate keeps its place,** as ADR-0051 decision 2 says. What a
  person approves there is a commit, and work that lands ahead of it changes
  what would merge. More places (`parallel_tasks`) is how other work goes on
  beside a gate.
- **A block has a scope:** the task (the default) or the project. A question
  may be asked with the project's scope when its answer concerns every task
  (a gate that fails for any branch); the engine sets it where it can tell
  (a resource every task needs is not there); a person may widen or narrow
  it. A project-scoped block holds the queue, as ADR-0039 rule 1 did for
  every waiting decision.

### 7. Notes for whoever works next

- **The word.** ADR-0033's note is written by a person about one task, for
  the agent doing the work. This decision adds notes about more than a task,
  which an agent may write too. ADR-0033's delivery rule holds for both: a
  note is delivered to the role doing the work, and a role that ends in a
  decision is shown it only as what the working role was told.
- **What a note is.** A short text, written as "when ..., do ...". **What it
  is about** is one of: the project, a machine (a worker), a resource, or a
  backend. **Who wrote it:** the run, or a person. **Its reason:** an open
  finding, a date, or a person's keeping it.
- **Writing.** An agent writes a note by a signal, when it judges that
  whoever works next would want it. Nothing requires one and the engine
  writes none. A finding's signal may carry a note ("until this is fixed,
  ..."). A person writes one from the command line or the dashboard, and may
  keep an answer to an agent's question as a note. Notes count against the
  task's filing limit (`max_filings_per_task`).
- **Reading.** A step is given the notes about its project, its backend, the
  resources it holds and, once a worker has claimed it, that machine: kept
  ones first, then the newest, up to a limit. Each is shown with who wrote it
  and whether a person has kept it.
- **Only a person makes a note stand.** A note an agent wrote is `reported`
  until a person keeps it, turns it into work (a finding's fix) or discards
  it. A note tied to a finding ends when the finding is closed. A later agent
  may report a note wrong, which hides it and puts it before a person.
- **What contains a reported note:**
  - it is advice, shown as an agent's, and changes no gate's requirements;
  - it is not shown outside its project: a note about a shared machine or
    resource reaches other projects only once a person keeps it for them;
  - a role that ends in a decision is shown it only as what the working role
    was told (above);
  - a project may set that only kept notes are shown (`note_acceptance`).
- **What is not a note.** Knowledge about the code is written in the
  repository, in the task that learned it or through a finding. Knowledge
  about the product or its domain belongs to the project's evidence base
  (`docs/directions/assay-and-foreman.md`): Foreman is given statements for
  a scope, by id and snapshot, and proposes statements with their evidence;
  that link is not built here. Notes are off by default (`notes`) and are
  tried on one project first.
- **Not taken:** the backend's own memory (off since FOR-73; one backend, one
  machine, not on record); a store of model-written facts found by
  similarity; notes written by the engine from what it observed (what it
  observes is a finding). Compared with Claude's notes of 2026-11-27 in the
  direction: notes are not scoped to a role (a role's guidance is in its
  definition), and "rests on" for a note and measuring a note's effect are
  left for later.

## Left for later, on record

- The task's own place in its workflow moves into the instance record.
- An agent step that belongs to a sprint, and a role that judges a whole
  sprint (`docs/directions/workflows-above-the-task.md`).
- Following a job on an outside manager behind the command step's seam.
- For searches over candidates (the owner's `agts`, as one example of a
  method to express and not to build in): a task that starts from another
  task's commit, a limit that is spent and not given back (an evaluation
  budget is a limit, not a resource), and a check run where the working agent
  cannot read it.
- The rates the ledger makes available: how often a step passes first time by
  model, how often an agent's account differs from what the engine
  established, how often a gate approves and is contradicted, and telling a
  gate that fails at random from one that fails for the change.
- The views in the dashboard: a task's timeline of visits and moves with the
  engine's facts beside the agent's account, a workflow drawn as a graph, a
  sprint's workflow, notes beside findings. They are drawn in
  `docs/design/navigation-draft/` for the owner to correct and are built only
  when approved. Until then the command line and the API serve them.
- Shortening the shipped roles' prompts (owner, 2026-12-08: "deferred for way
  further along the road").

## Consequences

- The engine keeps one runner for a task's steps for now and gains a small
  one for a sprint's instance; both read the same definitions, transitions
  and ledger.
- A project that changes nothing sees no change: its workflow, its sprints
  and its merges behave as before. The shipped sprint workflow is today's
  life of a sprint.
- Each piece of this replaces a special case and removes it: the waiver
  record, the guard's rules in code, the sprint's life in code, unblocking by
  reading a reason's words.
- Migrations in this work add tables and columns only. A column or table that
  is no longer read is dropped in a later task of its own.
- The ledger grows with every step and is never pruned; its rows are small.
- A reported note is the one place where an agent's judgement reaches later
  agents without a review. The four rules that contain it are part of the
  decision, not an option.

## Build order

1. The ground: a block's kind is recorded and read (no reading of a reason's
   words); a merged task is not reopened and a run task is not deleted; a
   task keeps its workflow; a workflow without a merge is sound.
2. The record: what a step was given; transitions; an override as a move;
   facts with who established them; the merge's requirements declared on the
   step; a task's timeline from the command line and the API.
3. The command step.
4. Above the task: an instance a sprint owns; the sprint's workflow with the
   tasks step and the close; tasks created by a step and the checked sprint;
   a block's scope.
5. Notes: the record and the signals; delivery to steps; a person's
   decisions.
6. The design reference for the new views.
