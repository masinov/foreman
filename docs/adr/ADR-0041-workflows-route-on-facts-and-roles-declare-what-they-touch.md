# ADR-0041: Workflows Route On Facts, And Roles Declare What They Touch

- **Status:** accepted (owner, 2026-11-25, in the conversation that settled
  the method proposal: "Agreed", on the facts a route may test, and "I agree
  with all of your suggestions")
- **Date:** 2026-11-25
- **Roadmap:** stage 3
- **With:** ADR-0040, the method that runs on this model
- **Extends:** ADR-0024 (a project's roles and workflows live in the
  database) and ADR-0027 (a workflow is sound before it is saved). The
  spec's §3 (roles), §5 (workflows) and §6.5 (context projection) are
  amended as each part lands.

## Context

The method in ADR-0040 needs a plan step that runs for some tasks and not
others; checks the developer cannot change; reports and verdicts with a
fixed structure; capped review rounds; and a question to a person from any
step. Fitting only the plan step would add one special case. The owner
asked instead what the workflow and role model would need for such things
to fit in general.

**What the model has today:**
- **Routes.** A route is a step plus that step's outcome, for example
  `triage` + `escalate` goes to `review`. A step can be reached only by a
  route.
- **What passes between steps.** Free text (`carry_output`).
- **Guards.** Each one is written in code, such as the completion-proof
  guard at merge. The limits a workflow declares are its cost and time
  gates. The project setting `max_step_visits` blocks a task stuck in a
  loop.
- **Waiting for a person.** Only `_builtin:human_gate`, with approve, deny
  or steer, where the workflow places it. An agent's only way to stop is
  `blocked`.
- **Roles.** A role lists its tools, its outcomes and a prompt template. A
  tool list cannot say "write tests, nothing else".
- **What the developer is given.** The prompt pastes the whole `AGENTS.md`
  (326 lines), the sprint's whole task list and every sprint since the
  start. Claude Code also loads `AGENTS.md` itself through `CLAUDE.md`, so
  it arrived twice (FOR-59's transcript). In FOR-50 to FOR-59 the developer
  made 2 to 10 reads before its first edit, all targeted, because the task
  descriptions named the files.

## Decision

### 1. Routes may depend on facts

A route may name facts that must all hold, as well as the outcome. Routes
from one step and outcome are tried in order, and the first whose facts
hold is taken. A route with no facts is the default, and every step and
outcome that has routes needs one.

The facts are a fixed list defined by Foreman, matched simply. A workflow
never contains a free expression: with fixed facts it can still be checked
before it runs (ADR-0027), and every route taken can be explained.

| Fact | Holds when | Example use |
|---|---|---|
| `label:<name>` | the task carries that label; labels are defined per project, and an undefined one fails validation | `unclear` → plan; `security` → security review |
| `no_criteria` | the task has no acceptance criteria | → plan, or a question to a person |
| `changed:<group>` | at least one changed path is in the group; path groups are named per project as path patterns | `frontend` → a screenshot check |
| `changed_only:<group>[,<group>]` | every changed path is in those groups | `docs` → skip the Python suite (a test tier) |
| `planned` | a planner's plan was applied to the task (an `engine.plan_recorded` event); `not:planned` is the first plan | `label:unclear` and `not:planned` → plan, once |
| `frozen_touched` | the change modified a file an earlier step froze | → refused, or a question to a person |
| `visits:<step>>=<n>` | the step has run at least n times for this task | review sent it back twice → ask a person, or a stronger reviewer |

The facts about a change exist only once a step has committed. A route
that tests them before Develop fails validation. A plan route is chosen
by a routing step that has no agent: `_builtin:route`, whose outcome is
`go`, so that its routes carry the facts.

Every route taken is recorded with the facts that chose it, and the
Activity shows them ("Took the plan route: no criteria").

### 2. Step results are records

A role declares the record it produces, with named fields. Records already
planned:
- the plan: criteria, checks and expected files;
- the developer's report (ADR-0040);
- the reviewer's verdict, per criterion, with findings and severities;
- a question to a person.

Foreman checks the shape and stores the record with the step's run. A
malformed record counts as an error outcome and is routed like one. Later
steps receive records as declared inputs (section 5), and the dashboard
shows them. Free text stays as the record's summary field.

### 3. Rules that hold across steps

A workflow may declare two rules. Foreman enforces both.
- **Freeze.** A step may freeze what it committed. A later change to those
  files makes `frozen_touched` true, and the merge refuses a branch where
  it holds, as it refuses one without completion proof.
- **Caps.** A step may set `max_visits`. Reaching it blocks the task with
  that reason. The project's `max_step_visits` stays as the overall stop.

### 4. A question to a person, from any step

`ask` becomes an outcome any agent role may declare:
- **The record:** the question, the options and a recommendation.
- **Waiting:** the task waits the way it waits at a gate, and holds the
  queue (ADR-0039).
- **The answer:** it goes back into the same step. The step resumes its
  session when the role keeps one, and otherwise receives the answer as an
  input.

The human gate's approve, deny and steer become one fixed question. The
question goes to the owner today, and to the task's responsible person
once stage 2 lands.

### 5. Roles declare what they touch, run, see and produce

- **Write scope.** The paths a role may change: `none`, a list of path
  patterns, or `all`. Frozen files are always excluded. Foreman checks the
  step's commits against the scope and refuses the step when they fall
  outside it, as it does for a branch violation. Examples: the planner
  writes tests only; a reviewer writes nothing.
- **Run scope.** Where a role may run commands:
  - `none`;
  - `sandbox`: a throwaway copy of the branch, discarded after the step. A
    reviewer runs the checks and opens the application there;
  - `branch`: the developer.
- **Inputs.** The role lists what it receives: the task, the criteria,
  named records of earlier steps, the change, the test results and the
  evidence. Its prompt template may use only those inputs. Another
  session's reasoning is never an input.
- **Output.** The record kind it produces (section 2) and its outcomes,
  as today.

### 6. What each step is given: three layers, pointers not contents

1. **The project.** It is the same for every step, so the prompt cache
   makes it cheap. It holds:
   - a short `AGENTS.md`, loaded once through the backend's own mechanism.
     Claude Code reads it through `CLAUDE.md`, and Codex reads it natively.
     Foreman no longer pastes it;
   - a short code map, `ARCHITECTURE.md` (ADR-0040).
2. **The task.** Where to start:
   - the criteria;
   - the expected files, with why each one matters;
   - the ADRs and spec sections that apply, by path and heading.

   The planner writes these, or the person or manager who files the task.
3. **The step.** The declared input records, such as the report, the
   findings and failing tests with file and line, and the change so far.

The sprint's whole task list and the project's sprint history leave the
developer's prompt. They remain an input a role may declare.

Agents still search the code themselves; the layers tell them where to
start. A generated code map, like Aider's repo map, is a later survey
(`docs/directions/code-map-for-agents.md`). The layers are judged by measurement: Foreman counts,
for each step, the reads before the first edit and the tokens used.

### 7. Existing definitions keep working

- A route without facts is today's route.
- A role without scopes keeps today's behaviour, where its tool list
  decides.
- A role that declares no record produces only its summary, as
  `carry_output` does today.

The built-in roles and workflows move to the new model as the build items
of ADR-0040 land.

## Consequences

- **The plan step needs no special case.** It is a planner role (write
  scope: tests; output: the plan record), a route on `no_criteria` or
  `label:unclear`, and a freeze on what it committed.
- **The same parts serve more than the plan step:**
  - test tiers, as routes on changed path groups (`docs/directions/tests-designed-not-only-watched.md`);
  - a security review only when sensitive paths change;
  - capped review rounds;
  - the legitimate way out (ADR-0040);
  - a reviewer that runs checks.
- **Validation grows** (ADR-0027). A workflow is refused when:
  - a route names an undefined label or path group;
  - a step and outcome have no default route;
  - a route tests the facts of a change before any step could commit;
  - a frozen file falls inside a later role's write scope without a route
    for `frozen_touched`.
- **Roles and workflows in the database (ADR-0024) gain fields.** Projects'
  own definitions are migrated with defaults that keep their behaviour.
- **The workflow format stays declarative.** If a need ever outgrows fixed
  facts, the answer is a new fact, or a deliberately limited real language.
  Expressions inside strings are not.
- **Not decided here:** the exact TOML syntax, and how a role's record is
  returned. That might be a fenced JSON block, or the backend's structured
  output. Each is settled with its build item, from the shapes above.

## Amendment (2026-11-26, owner: "The moving up the ladder must be configurable"): a step moves up its role's models only after failures of its own work

Decided with the owner on 2026-11-25 (`docs/directions/the-size-label-goes-and-a-step-moves-up-after-failures.md`),
built as FOR-71. It replaces the rule of ADR-0010, where a role's
`model_ladder` moved up one model on every visit to the step. A send-back
after a merge conflict, or a restart, climbed it too.

**What a role sets.** A workspace's default roles and a project's own roles
(ADR-0024) each say it, in the role's TOML and in the role editor:

- `[agent] model_ladder`: its models, cheapest first. One model never moves
  up. None means the project's default model.
- `[agent] escalate_after`: how many failures on one model before the next.
  At least 1, default 2, so the cheaper model gets another pass with the
  review's findings.

**What a task sets,** with the overrides that already exist
(`executor_overrides`): a model pinned for a step never moves up, and
`ladder_start` names the model of the ladder a step starts on, by the model
(a role that does not list it starts on its first). The size label may still
choose the first model until FOR-72 removes it.

**What counts as a failure of a step's own work:**

- its run ended without a result (an error, or no completion after the
  retry), whatever the step;
- the review sent the work back (deny or steer, which already need an S1 or
  S2 finding), counted against the step the workflow sends the work back to;
- the tests failed after it, counted against the step they send the work
  back to.

Not counted: an engine restart, a step cut by Stop (ADR-0043), a
send-back after a conflict or a branch brought up to date, a failed merge, a
wait for usage limits, an infrastructure error (git, the sandbox, the
network, a preflight), a limit the project set, a test run with no test
command, a person's send-back at a gate. Failures are kept on the task per
step and model (`tasks.step_failures`), so they survive a restart; a
person's unblock or reopen starts them over.

**The step's model** is the first model from where it starts whose failures
are fewer than `escalate_after`. Each move up is one line in the task's
Activity, "Develop moves up to claude-opus-5-5 · the review sent it back
twice", and the step's details say which model ran and whether it had moved
up. A run that ended without a result in a workflow with no route for that
outcome is run again on the next model rather than blocking, when its role
has more than one.

**Past the last model,** after `escalate_after` failures on it, the task
blocks for a person: "Develop failed twice on claude-opus-5-5, the last of
its models." A step with several models is limited by them, not by
`max_step_visits`; a role with one model keeps the loop limits.

**The session.** Both runners pass the model on every resume: Claude Code
starts `--resume <session> --model <model>`, and Codex sends `model` with its
`thread/resume`. A step that moves up therefore resumes its session on the
new model, and the new model sees what the earlier one did. When no session
exists for the role (it keeps none, or none ran yet) the step starts fresh
from its records: the task, the report, the findings.

`foreman outcomes` shows, per role and model, the steps, the failures of its
own work, the send-backs by review and the moves up to it, with the cost.
The word "escalate" stays the reviewer's ESCALATE signal; users read "moves up"
and "models".

## Amendment (2026-11-26, FOR-92; `docs/directions/assay-and-foreman.md`): a review says how it verified each criterion, and Foreman checks what it can

Section 2 says the reviewer's verdict is a record per criterion. A criterion
had a status and free-text evidence; nothing said whether the reviewer ran a
check, read the code or took the developer's report. An agent's word about
its own work is one line of evidence, and the developer's report repeated by
the reviewer adds nothing.

**Each criterion records its basis.** Three plain fields beside `criterion`,
`status` and `evidence` (records nest one level, ADR-0042): `ran` (a list of
the commands it ran for the criterion), `read` (a list of the files or parts
of the diff it read) and `from_report` (true when it relied on the
developer's report or the test step's output).

**Foreman checks what it can.** Each command under `ran` is looked for among
the `agent.command` events of the review: this run's, and those of the
earlier runs of the same session since the task's last other agent step (a
replay that resumes the session continues the same review, and is never
taken unchecked). A cited command counts only when each of its simple
commands ran as a whole simple command, program and arguments word for word;
option flags may differ, a `cd` before it, a pipe after it, a redirection and
a shell wrapper (`bash -lc '...'`) do not matter. Running one test file is not
running the suite, and `echo pytest x` or `grep 'pytest x'` is not `pytest x`.
One that was not run makes the verdict disagree with its outcome, as the other
verdict checks do, with the reason, and the step is replayed once. `read` is
the reviewer's word: every reviewer is given the diff, so a file of it read in
the prompt is read.

**What an approval needs is a property of the reviewer role,** in
`[completion.output]`, beside `approve_needs_reading`:

- `checked` (default): each criterion marked verified has a command it ran or
  a file it read; or is marked `judgement` with its reason in `evidence`. A
  criterion whose only basis is `from_report` is not verified.
- `ran`: each has a command it ran, or is marked `judgement` with its reason.
- `stated`: the reviewer's word, as before.

It is set where models are: the workspace's role is every project's default
and a project's own role overrides it (ADR-0024). There is no separate project
setting and no rule per task type. The role editor shows it only for a role
whose record is a `review_verdict`.

The reviewer's prompt says its own role's rule (`{approve_needs_rule}`), not
a list of the three. A role that cannot run a command (no tools, or a Claude
Code tool list without Bash) cannot ask for `ran`: it would never approve, so
it is refused when it loads. A reviewer role written before criteria had a
basis (its record declares no `ran`) is taken on its word, as `stated`.

*After an independent review (2026-11-27).* As first built, a replay that
resumed the session was not checked at all, and a cited command counted when
it appeared anywhere inside a recorded one; both let an approval through on a
command that never ran. Fixed in `fix/sprint-66-review`, with tests through
the engine.

## Amendment (2026-11-27, FOR-93; `docs/directions/assay-and-foreman.md`): a task names the documents it rests on, with the commit it named them at

Section 6's task layer says the ADRs and spec sections that apply are given
"by path and heading", and until now that was prose in the description:
nothing checked the path and nothing recorded which version the work was
planned against.

**A task names what it rests on.** It has a list of documents of the
repository: a path, and optionally a heading (`docs/adr/ADR-0041-....md`,
section 6; `docs/specs/engine-design-v3.md`, a section). For each, Foreman
records the commit of the project's default branch at the moment it was named.
The commit is captured, not typed. A document already on the list keeps its
commit when the list is edited, also when only its heading changes (a new
heading of a path already named takes that path's commit); only a new path is
stamped. The text form is `path` or `path#heading`; a space before the `#`
(`path #heading`, or `path #` with none) separates them when the path itself
has a `#`. A path and a heading are each one line.

**A path that is not a file on the default branch is refused,** with the
reason, wherever the list is set: the task form and page, `foreman task add`
and `foreman task edit`, `foreman backlog add`, a new sprint's first tasks
(the sprint is then not made either), the manager's proposals, the planning
prompt and the intake API (where the field `rests_on` is optional). A directory,
a symbolic link and a submodule are not files; a project whose repository is
not on the machine is refused with that reason. A manager's proposal checks
and stamps its documents when it is made, not when it is confirmed, so a merge
in between is reported to the task.

**Each agent step is given them in the task layer:** a section
"Documents this task rests on" with the path, the heading and the commit, as
pointers and not the text. It is added to every role's prompt, a project's own
templates included, unless the template places `{task_documents}` itself. The
task page's Overview lists them with their commits and opens each as it was at
that commit.

## Amendment (2026-11-27, FOR-94; `docs/directions/assay-and-foreman.md`): a task hears when a document it rests on changes

Assay's "stale binding" check, kept small. At each merge Foreman compares the
files the merge changed (the default branch before and after) with what each
unfinished task of the project rests on (in triage, todo, in progress or
blocked, wherever it is, the backlog included, and a paused task too; not done,
cancelled or declined; not the merging task). For each changed path that
matches, once per merge however many headings of it the task names:

- the task's Activity gets one line, a run of the engine's own records named
  "Document changed": "docs/adr/ADR-0041.md changed in FOR-80's merge (abc1234)
  since this task named it at def5678", with an `engine.document_changed`
  event holding both commits;
- the task page's "Rests on" says the document changed and opens the diff from
  the commit it was named at to the merge's;
- the task's next agent step has a section "Changed since this task was
  planned" in the task layer, naming the document, the merge and the commit it
  was named at.

**Nothing in the task is changed and it is not stopped.** Its description,
criteria and documents stay as they were; a person or the manager decides what
the change means for it (Assay: "Nothing downstream is edited automatically").
A person ends the notice by marking the document as read: "Mark as read at
<commit>" beside the changed document on the task page, or `foreman task edit
<task> --restamp PATH[#HEADING]`, stamps that entry with the default branch's
commit now (the notice belongs to the commit it was named at). Changing only
the heading keeps the commit, and so the notice.
A merge git cannot compare notes nothing: the merge is done whatever happens.

`foreman task list <project> --rests-on PATH[#HEADING]` lists every task that
rests on the document, finished ones and the backlog's included.

## Amendment (2026-11-28, FOR-108): the syntax of a route's facts, and how they are chosen and recorded

Section 1 left the TOML syntax open. Decided here (Claude, 2026-11-28):

```toml
[[transitions]]
from = "route"
trigger = "completion:go"
to = "plan"
when = ["no_criteria"]          # every fact must hold

[[transitions]]
from = "route"
trigger = "completion:go"
to = "develop"                  # no `when`: the default
```

- `when` is a list of facts, all of which must hold. A transition without it
  is the default of its step and trigger.
- Routes from one step and trigger are tried in the file's order and the
  first whose facts all hold is taken. Every step and trigger that has routes
  has exactly one default, and it comes last. Without `when` anywhere, a
  step and trigger have one transition, as before.
- The facts are written `label:<name>`, `no_criteria`, `changed:<group>`,
  `changed_only:<group>[,<group>]` and `visits:<step>>=<n>`, matched by
  these forms and nothing else. `not:` before a fact holds when the fact does
  not (`not:label:ui`). `frozen_touched` is a fact too, with `freeze` on a
  step (ADR-0040 build item 8).
- What a change is: the paths changed between the merge base of the task's
  branch with the default branch and the branch's head. A task with no branch
  has changed nothing; `changed_only` is false for a change that touched
  nothing.
- `_builtin:route` is a step with no agent whose outcome is always `go`.
- A workflow is refused before it runs (ADR-0027) when a fact is not one of
  the list; when a step and trigger have routes but no default, or a default
  that is not last; when `visits:` names a step the workflow does not have;
  and when a route tests `changed` or `changed_only` from a step that can be
  reached before any step that commits (a role with `run_scope = "branch"`;
  the committing step's own route is allowed). A route that names a label or
  path group the project does not name is refused where the project is known:
  when a workflow is set for a project (`foreman init`, the settings), and
  when the engine starts work on the project.
- Every route taken where a step and trigger have facts is recorded on the
  task: a `workflow.route_taken` event (the route, the facts that held, and
  for the default the facts of the earlier routes that did not) on a system
  run whose line is the Activity's: "Took the route to plan: no criteria", or,
  for the default, "No route's facts held: the default, to develop".
- A workflow with `when` is edited as text: the form has one next step per
  outcome and would drop the routes, so it refuses to save over them.

## Amendment (2026-11-28, FOR-114): a step outside its write scope blocks the task

Section 5 says Foreman "refuses the step" when its commits fall outside the
role's write scope. It means this, decided here (Claude, 2026-11-28):

- `write_scope` is `[agent] write_scope`: `"none"`, `"all"` or a list of path
  patterns, in the form and with the validation of a project's path groups
  (`check_pattern`, `matches_pattern`). A role without it has none and is not
  checked (section 7).
- It is about the task's branch: a role with `run_scope` `none` or `sandbox`
  may declare only `"none"`, and the loader and the editor refuse any other.
- After every agent step that ran on the branch, the paths changed by the step's
  own commits (the branch head when it started to its head when it ended;
  renames count both paths) are matched with the scope. Commits the default
  branch already has (the engine's branch sync, the agent merging the default
  branch) are not the step's own and are not checked. A merge commit counts only
  its own changes, the paths whose result differs from every parent (`git
  diff-tree --cc`): a clean merge adds nothing, a conflict resolution or an
  edit made inside the merge counts (FOR-117). A merge of the default branch
  that keeps none of its change to a path (`-s ours`, a conflict resolved to the
  branch's side) counts that path, since merging the branch back would revert
  the change: the result differs from git's clean three-way merge of the file
  (or the merge conflicts and the result is the first parent's), so a branch
  that already held the change is not blamed (FOR-122); a rename counts its source path even when a later commit edits
  the destination (FOR-119).
- The head the step began at is stored on the task (`step_start_step`,
  `step_start_head`, and `step_start_dirty`, the uncommitted files with a hash
  of each) right before the step runs. It is cleared once the step's checks have
  run, so a step that is cut off is checked from it when it runs again but a
  later, unrelated visit never reuses it. **A stored start is never dropped
  unchecked** (FOR-122): wherever Foreman would clear one that no check has
  consumed (a person's Block, a cap, limit or models-exhausted block, a Block
  that waited for the step, an unblock, a cancel, a mark done, a reopen, the
  block for an error) it first runs the step's checks on that range, the write
  scope and the freeze accounting (`settle_frozen`). A finding blocks the task
  with its reason added to any other (a mark done or reopen is refused, the
  task blocked; a cancel goes ahead and records it); a check that cannot run
  blocks the task saying so and keeps the start, and a person's next Unblock,
  cancel, mark done or reopen accepts a range that still cannot be checked,
  recorded as `accepted_unchecked` (sprint 70 review: an uncheckable range must
  not trap a task). A task whose worktree is gone has its commits checked alone. An unknown start head (reset, then garbage collected) is reported as
  a rewrite of history. A branch that no longer holds that head (a reset, an
  amend, a rebase) blocks the task with its own reason, since the step's commits
  cannot be told. Out-of-scope paths the step left uncommitted in the task's
  worktree (untracked included, ignored not) block it the same way: only files
  that are new or changed since the step began, and none for a role with
  `run_scope` `sandbox` or `none`, which never works there (FOR-119).
- Unblocking a write-scope block **accepts** those commits and files: the
  unblock event records the paths (`accepted_write_scope`; the first 200 and a
  count, as the violation event) and the workflow starts over as for any block;
  the step is not run again by the unblock. Accepted uncommitted files are not
  blamed on a later step, because that step's own start note holds them; they
  stay in the worktree until committed or removed.
- A path outside the scope **blocks the task** at that step, as the branch
  violation does (a reason naming the role, the scope and up to ten paths; an
  `engine.write_scope_violation` event with all of them; a line in the
  Activity), and a person clears it as any block. It does not send the task back
  to the step: a step that writes where its role may not is a fault of the
  definition or of the agent, and a person should see it.
- Frozen files (section 3) are handled with the freeze, not by this check.


## Amendment (2026-11-28, FOR-116): the plan record, and what completing a plan does

Decided here (Claude, 2026-11-28):

- The record `plan` has `summary`, `criteria` (`criterion`, `added`, `check` of
  `test`, `command` or `judgement`, `how`) and `expected_files` (`path`, `why`).
  At least one criterion is required, and an expected path is relative to the
  repository.
- When a planner step completes with `done`, a task without criteria takes the
  plan's. A task with criteria keeps them as filed; the plan appends only a
  criterion it marks `added` that is not already listed ("left a criterion
  unchecked" means the list lacks something the task needs).
- The plan is read back from the step's run for later prompts (`{plan}`), which
  carry the checks and expected files and never the summary. It is not copied
  onto the task.
- `development_planned` routes on `label:unclear`, so a project must name that
  label (ADR-0041 amendment, FOR-108) before it can use the workflow.


## Amendment (2026-11-28, FOR-120): a frozen file is touched by its content

An independent review of the freeze (FOR-115) found that `frozen_touched`,
accounted commit by commit and step by step, was lost by every path around the
accounting: a rewritten branch, a merge resolved to one side, a step blocked
before the accounting, an unblock restarting the workflow, and a freezing step
that accepted a touch by freezing again.

Decided here (Claude, 2026-11-28): **whether a frozen file was touched is
judged by its content, whenever it is asked.**

- A frozen file is untouched when its content at the branch head (or
  uncommitted in the task's worktree) equals its content at the freeze, or
  equals the clean three-way merge of the frozen content with the default
  branch's change to that file since the freeze's merge base. (Corrected by
  FOR-123 below: when the default branch changed the file, only the clean merge
  counts, not the frozen content.) Anything else is
  touched, including a deletion and a conflict resolved to either side. The
  freeze keeps each file's content and the merge base; `frozen_touched` is
  computed this way when a route asks and when the merge step runs. The
  per-step record of which step touched a file stays only to name a step in
  messages.
- **Re-freezing.** A later visit of the freezing step freezes the files its own
  commits changed, at their new content. It does not accept a touch it did not
  itself re-commit: a frozen file another step changed stays touched. The
  freezing step's prompt gets the touched files with the diff since the freeze,
  so a send-back to it can judge them. A freezing step that ends in error is
  neither a freeze nor a touch.
- **A person accepts a change.** `foreman task accept-frozen <task> [--path P
  ...]`, the API and a control on the task page set the frozen content of the
  touched files to the current head's, recorded with who and when. This
  replaces the merge waiver as the documented way to clear the merge refusal
  for frozen files, and does not depend on the head staying where it was, so it
  survives an unblock.
- **The merge refuses regardless of `completion_guard_enabled`.**
- **Validation.** A `frozen_touched` route must not lead to the merge or a step
  after it unless it goes to a human gate; a `frozen_touched` route from a step
  no freezing step can precede is refused; steps before the freezing step count
  as after it when the workflow can restart (every unblock restarts at the first
  step).

### The rule, corrected (FOR-123, decided 2026-11-28)

An independent review of FOR-120 found that "head equals the frozen content"
was judged untouched first, so when the default branch had changed a frozen file
and the branch kept its frozen version (a conflict resolved to the branch's side,
or a merge followed by a restore), the task's merge reverted the default
branch's change unseen. Decided here (Claude, 2026-11-28):

- **The rule.** When the default branch changed a frozen file since the
  freeze's merge base (as far as the branch has taken the default branch), the
  file is untouched only if its content equals the clean three-way merge of the
  frozen content with that change; equal to the frozen content is then touched,
  as is any conflict, whichever side it was resolved to. When it did not, the
  file is untouched only if it equals the frozen content. A change of the
  file's mode is a touch (the freeze keeps the mode with the content). A file
  the default branch renamed or deleted counts as touched: the frozen path has
  no clean merge there, so a person accepts or the freezing step freezes again.
- **Committed and uncommitted.** The content at the branch head and the content
  uncommitted in the worktree are each judged; a file is touched if either fails
  the rule, so a restore in the worktree does not hide a committed touch. The
  merge judges the commit it lands (the approved commit, when a gate approved
  one), not the head.
- **Accepting.** Accepting pins what the branch head holds, never worktree
  content: an uncommitted-only touch is refused with "commit it first". The
  person names the head they looked at (`expected_head`: the task page sends it,
  the API takes it, the CLI prints it and takes `--head`); a branch that moved
  since is refused. Only the frozen record is written, as a compare-and-set on
  what was read, and the engine adopts the stored record between steps, so an
  acceptance is not written over by the engine's next save.
- **Who is told.** Only a step that sets `freeze` gets the touched files with
  their diff and the "commit the version you stand by" words; another role gets
  at most the frozen file list in `{plan}`. A diff cut at its limit closes its
  code fence.
- **Naming.** A touch is "noticed after step X": the record names the step that
  was running when it was seen, which is not always the step that changed it.
- **Validation.** A `frozen_touched` route is also refused when walking forward
  from its target through built-in steps alone (and the routes between them)
  reaches the merge before an agent step or a human gate.
- **Housekeeping.** Reading (a route, a prompt, a judgement) writes no keep-ref;
  `refs/foreman/frozen/<task>/` is deleted when the task is done or cancelled. A
  git error while reading a file raises instead of reading as "no such file".

### The planned workflow's frozen loop (FOR-121, decided 2026-11-28)

An independent review of FOR-116 found the loop blind: nothing told the
developer its checks were frozen, and the planner was not shown the change.
As built:

- **The planner judges.** On `frozen_touched` the planner, a separate mind, is
  shown the touched files and their diff. It restores its check (untouched
  again by content) or rewrites it (its own commit freezes the new version), or
  asks a person. Its optional `decision` in the plan record is what `plan →
  develop` carries (`carry_output`); its summary and reasoning are still never
  an input.
- **The developer is told.** `{plan}` lists the frozen files: do not edit
  them; say so in the report or ask if a check is wrong. The cap
  (`max_visits = 3` on `plan`) ends a loop in a person's hands.
- **Checks the planner cannot trap.** Its scope is anchored (`tests/**`,
  `frontend/src/**/*.test.*`, `frontend/src/testing/**`), its checks fail now
  and sit in new files, and a plan whose `test` check names a file its commits
  did not add, or a not-added criterion the task does not list, is refused.
- **An applied plan answers `unclear`.** The `label:unclear` fact does not
  hold once a plan was applied, so a restart does not plan again.


## Amendment (2026-11-28, FOR-124): `planned` is a fact, and the planner's own files
An independent review of FOR-121 found these, as built:

- **`unclear` is no longer a special case.** `label:<name>` is only the label.
  The fact `planned` holds once a plan was applied to the task, read from the
  task's events by `foreman.history.routes`, so the engine, a gate decision
  and a proposal's card give the same answer. `development_planned` writes the
  route `when = ["label:unclear", "not:planned"]` (the amendment above that
  said an applied plan answers the label is replaced by this).
- **The planner's own check files** are the files its steps' commits wrote
  that the default branch did not have, wherever the branch took it in
  (several commits, and the steps of a refused plan, count), or that an
  earlier plan froze. What the default branch had is read at the merge bases
  of the default branch with the branch head when the step started and when
  it ended (all of them, for a criss-cross history), never at the default
  branch's current head: a file the step merged or fast-forwarded in is
  shared, and one the default branch gained that the branch has not taken is
  not. A plan whose step modified a shared file is refused as malformed: it is
  not the planner's to freeze. A file this task froze is the planner's to
  rewrite only while the default branch has neither added nor changed it since
  the base its pin was taken against; otherwise the step may leave it as the
  clean three-way merge of the two, accept it, or ask, and any other content
  (a restore of its old version included) is refused, naming the file. The
  file named by a `test` check may be written in backticks, quotes, with `./`
  or a trailing colon. (As built by FOR-140; FOR-124 read the default
  branch's head, and FOR-128 one merge base before the step.)
- **Every touched file is decided** (FOR-128, FOR-140). The planner is shown
  every touched frozen file: their paths first, never cut, then the diffs
  sharing the room, each getting some of it. A plan that leaves one
  undecided (neither restored, rewritten in its own commit, nor in `accept`,
  where `./a` names `a`) is refused at once, so an idle planner does not loop
  to the cap; the refusal names the files and what a person can do.
- **Unblock at the planner's cap** (FOR-140). The cap's `workflow.step_cap`
  event at a freezing step records the frozen files touched when it blocked.
  Unblock goes past the step, to where its own end leads, only when that
  list is not empty, a person's acceptance after the block covers every file
  on it, no frozen file is touched now, and a plan was applied; otherwise the
  step runs once more with the text it was carrying (section 3 as first
  written). An older event without the list counts as empty, and a git error
  while deciding keeps the task blocked and the acceptance. FOR-128 went past
  whenever nothing was touched, whether or not anybody had accepted.
- **The planner can accept.** The plan record's optional `accept` lists touched
  frozen files whose developer version is right; Foreman pins them as `foreman
  task accept-frozen` does and records an `engine.frozen_accepted` event naming
  the planner step. Accepting a file that is not touched refuses the plan.
- **The developer's words match.** `{plan}` says a wrong frozen check is a
  question to a person (the `ask` outcome); a report never reaches the
  planner. The frozen files and those words come first in `{plan}` and are
  never cut; the reviewer is told only which files are frozen.
- **Bounds.** Every field of a plan is bounded: 600 characters for a criterion,
  `how`, `path` and `why`, 2000 for `summary` and `decision`. (Replaced on
  2026-12-22 by one limit on the whole plan: see the last amendment, FOR-325.)

## Amendment (2026-11-30, FOR-127): sprint 70's final review, write scope and freeze

Decided by Claude, 2026-11-30, on the findings of sprint 70's final review:

- **A merge's own paths follow renames.** `git diff-tree --cc` does not: when
  the default branch renamed a file the branch edited, a clean merge's new path
  differs from both parents by path and was blamed on the step. A path the
  merge took across a rename (read with `-M --combined-all-paths`) is not the
  merge's own when its content is exactly git's clean three-way merge of the
  parents' files over the merge base's, with a parent's mode; an edit inside
  the merge, or a result that leaves one side's change out, still counts.
- **The loose files' note.** A staged path carries its staged content only
  where the worktree differs from the index, so staging a file as it is
  changes nothing. A submodule or nested repository is noted with a digest of
  its head and its own loose files (full content hashing is bounded on large
  untracked trees, falling back to size and mtime past the cap), so one that was
  dirty when the step began
  is blamed when the step changes it; a note from before (the bare
  `nested-repository`) blames it on nobody.
- **The engine does not write over a person's acceptance.** A task as read
  carries the frozen record it was read with (`Task.frozen_read`); the engine's
  save (`update_task_engine_state`) reads the stored record inside a
  `BEGIN IMMEDIATE` transaction (`_write_immediate`) and, when a person changed it since, writes the two joined
  (`Frozen.merged`): the files a person pinned anew keep the person's pin and
  are not touched, every other pin is the engine's, the files are both sets,
  and a file either side found touched stays touched.
- **Unblocking a finding added to another reason accepts it.** A write-scope
  block is told by the latest `engine.write_scope_violation` event's finding
  being the task's reason or a part of it (a person's Block, or a refused
  cancel or unblock, that the check of a cut-off step added it to), so its
  Unblock records `accepted_write_scope`.
- **The merge lands what its guards judged.** The branch head is read once,
  before preflight, `_merge_message`, `_brings_adrs`, and the guards; the
  frozen check judges it and the merge lands it. A branch whose evidence was
  built from another head (it moved meanwhile) goes back to be tested and
  reviewed (`engine.merge_retest`). If a commit arrives on the branch while the
  merge itself runs, the merge still lands the judged commit, records
  `engine.merge_retest`, and returns the task to test instead of marking it done.
- **Commits made directly on the default branch are not checked (F2, decided
  against; the owner, 2026-11-30).** A scoped step runs as the operator and is
  not sandboxed from the repository (unlike a sandboxed reviewer), so it can
  commit onto the default branch in the operator's checkout; the write-scope and
  branch-leak checks look at the task branch only, and the next sync merges such
  a commit in as the default branch's own movement (or the next push carries it
  to the remote when `merge_push_remote` is set). Git cannot tell an agent's commit there from
  the operator's or from Foreman's own docs commits, so a check would block on
  the operator's hand-made commits and still not stop a deliberate agent. The
  fix is the developer sandbox (FOR-105); the reproduction is kept as an
  expected failure that names it.
- **Smaller.** The block for an engine error reads the project's definitions
  fresh via `project_definitions`, as person-side paths (`Mutations` / fallback
  `account_for_step_start`) do while the running engine uses its run-loaded
  definitions, so a definition that does not load
  is a range that could not be checked, not a second error; a step that ended
  and was refused (its plan, a leak) is said to have ended, not to have been
  cut off; a waiting Block with no start to check writes nothing; the task
  page's "Accept all" names the files it showed.

## Amendment (2026-12-22, FOR-325): a plan is refused for its length only by one limit against runaway output

The bounds on each field (600 and 2000 characters) and on the counts (40
criteria, 60 files) are gone. On 2026-12-22 they stopped a feasible task over
the length of one explanation, after the planner had written and committed good
tests (finding FOR-F251); and a task with a filed criterion of over 600
characters could not be planned at all, since the planner must keep it word for
word. The owner, 2026-12-22, on the four points below: "Agreed. It is just a
runaway protection, not something that should block perfectly feasible tasks."

- **No field and no count is a reason to refuse a plan.** What a plan says is
  still checked as before: whose test file a check names, a filed criterion
  changed, a bad or repeated path, a line break in a criterion, `accept` of a
  file nobody touched.
- **The planner is asked for short explanations, and told why.** A `why` is a
  sentence or two, because the developer and the reviewer are given the plan,
  and it says what is checked and where, not how to build it.
- **What the plan states is never cut.** The developer and the reviewer are
  given every criterion, how it is checked, every frozen file and every expected
  path whole. Over 16,000 characters only the explanations (`why`) are
  shortened, the longest first and to no less than 200 characters, and a
  shortened one ends "… (shortened)". The text may then be longer than 16,000:
  a long prompt costs less than a missing criterion. The planner's `decision`
  reaches the developer whole, and the task page shows the plan whole.
- **One limit on the whole plan: 100,000 characters**, counted on the record as
  compact JSON (`MAX_PLAN_CHARS`, `foreman/engine/plan.py`). It is an estimate,
  not a measurement of the recorded plans, which an agent's step cannot read: a
  plan of 40 criteria and 60 files, the most taken before, with 300 characters
  in every field is about 65,000, and the limit is half as much again. It is
  about 25,000 tokens, which the later prompts still have room for.
- **A plan over the limit goes back once.** It uses the one corrective retry
  (ADR-0042), which now says why: the size the plan had and the size allowed
  (reason `plan_too_long`). Before, the retry said only that the form was wrong.
  A second plan over the limit is the step's error, and the task blocks with
  both numbers in its reason. The size is told alone: what else is wrong with
  runaway output could be as long as the output.

## Amendment (2026-12-27, FOR-398): the plan's test checks must be in the test report as passed

A frozen check file could be kept from running without being touched. The test
step now looks each `test` check of the applied plan up in its reports, and one
that failed, was skipped or is absent is a failure that goes back to the
developer: `docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`.

## Amendment (2026-12-27, FOR-399): the plan's test checks are shown to fail before the work starts

The planner was told to write checks that fail, and nothing ran them. With the
project's `chosen_tests_command`, Foreman now runs them on the planner's commit
before the plan is applied. A plan with a check that passed, was skipped or did
not run is not applied: it goes back to the planner, within the step's visits.
A plan made again once the work has begun is not asked for this:
`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`.
