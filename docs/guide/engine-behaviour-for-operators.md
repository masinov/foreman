# What an operator can count on from the engine

Behaviour that changed what a person running Foreman sees, from sprint 56 and
from the step facts of sprint 62 (ADR-0038). Moved from `docs/STATUS.md` on
2026-11-26.

## What sprint 56 changed

- A cancelled task is never written to or merged by the engine; a blocker
  signal stops the workflow; a crash between steps costs one step.
- Completion evidence states facts tied to the branch head (tests, review,
  and the criteria an approving review covers) and has no score (ADR-0018).
  The criteria judge was removed on 2026-11-19.
- Guidance written for a task reaches its next agent step and shows as
  waiting or read.
- Retries continue the interrupted session; a quota stop needs the CLI's
  own notice or wording; a pause survives an engine restart; `foreman run`
  answers engine commands; a crash of `foreman serve` exits non-zero.
- Autonomous mode works inside a per-task worktree and degrades, not
  blocks, when the agent does not name its task.
- The database refuses statuses and types outside the vocabulary.

## Step facts from the repository (2026-11-24)

- A step's panel says what it did to the repository (ADR-0038, sprint 62
  slice 4). Only steps run after this change have Changed, Main before and
  Brought in; Session works for every run. A path in Changed is text: the
  Changes tab cannot be opened at a file.

## What a copy of the database refuses (FOR-411, FOR-416, 2026-12-29)

- The copy a review is given, and the one `scripts/review_screenshots.py`
  makes, say that they are copies. On one, Start worker, Run next, `foreman
  serve`, `foreman run` and a worker are refused, with the reason, before
  anything is started or written. `foreman serve` and `foreman run` exit with
  status 78, which systemd does not retry.
- A copy's projects are the real checkouts. Whatever would change one, its
  worktrees, its branches, its remote or its `.foreman/`, or start an agent, is
  refused in the dashboard and on the command line, with one sentence that says
  so (409 `database_copy`; exit status 1): starting or finishing a sprint where
  Foreman writes the copies, cancelling a task that has a worktree, pruning
  worktrees, and the manager's chat, which starts an agent in the project's
  checkout and keeps its drafts there. Nothing of it is kept in the copy either.
- What stays in the copy works: filing, editing, blocking, deciding, settings.
  So does what a page reads from the repository: changes, files, commits.

## An engine restarts itself when Foreman's code changes (FOR-F211, 2026-12-22)

- An engine and a dashboard keep the shipped roles and workflows they started
  with; a merge into the checkout they run from no longer reaches them.
- An engine lets its running tasks end and starts again on the new code by
  itself, in the same process. Nobody has to restart it after a merge.
- Until they end it starts nothing more, though a place is free. `foreman
  board`, the sprint's page and the task's page say so and name the tasks it
  waits for (FOR-372).
- After a merge that adds a migration, the engine goes on with the old code
  and raises an attention turn. Run `foreman db migrate` and it restarts
  within a minute. `foreman serve <project> --check` says whether it would.
- The dashboard is still restarted by hand.

## A setting changed while the engine runs counts from the next step (FOR-F174, 2026-12-22)

- The engine reads the project again before each step of a task, before each
  step of a sprint, and before it chooses the next task. What `foreman config`
  or the settings page changes (`test_command`, a limit, a policy) is used by
  the next step that starts; nothing has to be restarted. The `engine.test_run`
  event of a test step names the command it ran.
- A step that is running keeps the settings it started with.
- `parallel_tasks` counts from the next choice of a task. With one task at a
  time that is when the running task stops. Lowered, the running tasks go on
  and no other starts until fewer run than the new number.
- A changed `workflow_id` or `workflow_rules` counts for the tasks that start
  after it; a task under way keeps the workflow it started with (below).

## A role or workflow edited while the engine runs counts too (FOR-F263, 2026-12-23)

- An edited role, the project's own or the workspace's, is used by the next
  step that starts, in tasks under way too; a step that is running keeps the
  role it started with. Before, a running pass kept the roles and workflows it
  began with until it ended or a project setting changed.
- An edited or new workflow is used by the tasks that start after it. A task
  that names a workflow made a moment ago starts with it.
- A stored role or workflow that does not load (a save refuses one, so it was
  written another way) cuts no running step and no task that holds its place: the engine logs
  `definitions.change_refused`, starts no other task, and its pass ends as
  held by it (the next section).

## A role or workflow that cannot be used holds the project, once (FOR-F125, FOR-F179, 2026-12-23)

- A stored role or workflow can stop being usable after it was saved: a newer
  Foreman checks more, or no longer ships a workflow a rule names. Before each
  task it starts, the engine checks every role and workflow the project runs
  with, and every workflow named by the project, its `workflow_rules`, its
  active sprint and that sprint's To do tasks.
- While one cannot be used the engine stays up and starts nothing for that
  project. No task is blocked, so there is nothing to unblock. Before, a role
  that did not load ended the engine, which its unit started again without
  limit, and a workflow that was gone blocked each matching task in turn.
- It is said once, with the definition and why: an attention notice
  (`definitions_unusable`), `engine.definitions_unusable` on the project's
  record, and "Held" in `foreman engine status` and on the board for as long as
  it lasts. An engine started again does not repeat the notice; another
  definition that fails is a new one, and so is one that was corrected and
  breaks again, also while another still holds the project. The correction of
  one of several is recorded (`engine.definitions_unusable` with those left)
  without a notice.
- Correct it with `foreman role show` and `foreman role set` (or `workflow`),
  or on the settings page, where it is listed with its reason and opens as
  text. The project then goes on by itself (`engine.definitions_usable`).
- A save is refused for what it breaks, not for another definition that was
  broken before it, so two broken ones are corrected one after the other.
- `foreman run` and `foreman serve --once` end with exit status 1 when held;
  `foreman serve <project> --check` refuses, naming the definition.
- A task under way goes on with the definitions it has. One that gave its place
  back, to wait for the project's merge or another resource, stays at that step
  while the project is held, and goes on from it once the definition is corrected.
- A task of the backlog, of a planned sprint, or one that is blocked, holds
  nothing up with the workflow it names.

## Criteria changed after an approval are reviewed (FOR-395, 2026-12-27)

- A code or security approval counts only for the acceptance criteria its
  review was given when it started. Edit them while the review runs, or after
  it approved, and the task does not merge on that approval.
- At its merge such a task goes back as a branch brought up to date does
  (`completion:updated`): in the shipped workflows to its test step and then
  its review, not to development. Its tests run once more, and tests that fail
  then send it to development as they always do. The reviewer is shown the lines
  removed and added. Where a person approves merges, they are asked again.
- Nothing is to be done for a project with its own copy of a workflow: the
  copies have had that route since ADR-0026. In a workflow without it the task
  is blocked at its merge, and the reason gives the command that moves it to
  its review (`foreman task move <task> --to <review step> --reason ...`).
  Unblock alone tries the merge again. Add the transition from the merge step
  on `completion:updated` to the test step for later tasks. A workflow that
  sends `updated` elsewhere sends such a task there too.
- To merge without another review (a typo put right), move the task to its
  merge with `--pass-over criteria_changed`. It holds for the criteria as they
  are then.
- An approval given before this change counts as it did. A change of blank
  lines or trailing spaces is no change; one of the title or the description
  is not looked at. With `completion_guard_enabled` off nothing is compared.

## A branch is brought up to date before its test step (FOR-315, 2026-12-15)

- When a task enters its test step (`_builtin:run_tests`) in a workflow that
  merges, the engine checks whether the task branch is behind the default
  branch before starting the test command.
- If behind and the merge is clean, it merges the default branch into the
  task's worktree, records `engine.branch_sync` with the test step
  (`mode: "test_update"`), and runs the test command on that merged commit
  (packing and sending the updated commit to the worker when
  `tests_run_on = "worker"`).
- If the merge conflicts, the test step emits `engine.merge_conflict`, runs
  no test command, and routes back to develop (`completion:conflict`) with
  the conflict as guidance.
- That needs a `completion:conflict` transition out of the test step, which
  the shipped workflows have. In a project's own workflow without one (or a
  task that started on such a version of its workflow), a conflict does not
  stop the task there (FOR-322): the task's Activity says "Could not bring the
  branch up to date: conflict" and names the missing transition
  (`engine.branch_sync_conflict`, `mode: "test_update_conflict"`), the tests
  run on the branch as it is, and the merge step meets the conflict. To have
  it resolved before the tests, add the transition to the workflow, from the
  test step to the step that reconciles the branch, with
  `carry_output = true`. Saving such a workflow warns of it (FOR-371).
- Up-to-date branches enter the test step unchanged. The merge step keeps
  its own check (ADR-0026) for commits that land on the default branch while
  tests, review, or merge approval are under way.

## Code that names a new ADR's file goes back before its tests (FOR-360, 2026-12-23)

- The merge renames `docs/adr/new-<slug>.md` and is not tested, so it rewrites
  the references in documents (`.md`, `.markdown`, `.rst`, `.adoc`) only.
- When a branch brings a decision and its code names a `new-<slug>.md`, the
  test step ends as a failure without running the tests. The developer gets
  each file and line, and what to write instead: `ADR <slug>`. The task's
  Activity shows the same list (`engine.adr_references`).
- The merge step looks again and sends the task back the same way: a workflow
  may have no test step, and a branch may have been tested before this rule.
- A decision that a merge by hand left as `new-<slug>.md` on the default branch
  is numbered by the next task that brings one, so that task is told about the
  code that gives a path to it too, even in files it did not change.

## A task names its workflow, or the project's rules choose it (FOR-270, 2026-12-08)

- When a task's first step starts its workflow is the one it names (`foreman
  backlog add --workflow`, `foreman task edit --workflow`, `--no-workflow`,
  the API's `workflow`), else the first of the project's `workflow_rules`
  that matches its type and labels, else the project's. The instance records
  which chose, and for a rule its position and text as they were.
- A project with no `workflow_rules`, and a task that names none, run as
  before: through the project's workflow. Nothing changes until a setting or
  a name does.
- A name is refused once the task has started (it has its instance), and so
  is one for a workflow the project does not have or cannot use (a route
  naming a label it does not name, a step needing a resource it may not
  use). A rule is checked when saved, and again when a label or path group it
  reads is changed; a workflow a rule or a waiting task names cannot be
  removed.
- Rules are read when the task starts: labels given before count, labels
  changed afterwards do not. Choosing by changed paths stays in a workflow's
  conditional routes (ADR-0041).
- If the chosen workflow cannot be used when the task starts, the task
  blocks with the reason, as for a workflow that does not load.
- `label_needs` may name a step of any workflow the project's tasks may run
  through: its own, a rule's, or one a task that has not started names. It is
  refused when none has the step, and so is a change of the workflow or the
  rules that takes the step's last workflow away, going back to the shipped or
  the workspace's version of a workflow included (FOR-371). Once the waiting task that
  named the only such workflow has started, the entry stays and stops nothing.
- Removing a resource, or the project's use of a server's, is refused while a
  step of any of those workflows (or of its sprints') or a `label_needs` entry
  needs it; the refusal names the resource, the workflow, the step and what
  names the workflow (FOR-288). So it is while an unfinished task that has
  started has a step still ahead that needs it in the workflow it pinned,
  whether or not the project still uses that workflow; the refusal names the
  task and the step (FOR-379).
- `foreman task show` says what chose the workflow (`named by the task`,
  `chosen by workflow rule N: {...}`, `the project's`), and before the first
  step what would choose now; `foreman config` lists the rules in order. The
  manual's "A task keeps the workflow it started with" (section 8) says the
  rest, with an example.

## A task keeps the workflow it started with (FOR-269, 2026-12-08)

- A task's first step pins its workflow: an edit of the project's workflow,
  or a switch to another, reaches the tasks that start afterwards, and a task
  half way goes on through the definition it started with: its steps, its
  gates, its caps, its routes and its merge's guard. Before, every step read
  the project's workflow again.
- A task under way when this landed gets its instance at its next step, from
  the project's workflow as it is then: nothing changes for it until the
  project's workflow does.
- Roles are not pinned: a corrected role reaches the next step. Each run
  records the digest of its role's text (`role_digest`).
- `foreman task show` prints `Workflow:` with the digest and whether the
  project's has changed since; `--json` and the task's API carry `workflow`
  and each run's `role_digest`. The manual's "A task keeps the workflow it
  started with" (section 8) says the rest.
- A pinned workflow is loaded with the roles of the moment: removing a role
  a running task's workflow names blocks that task at its next step, with
  the error.

## A block is on record, and Unblock reads it (FOR-267, 2026-12-08)

- Every block is written on the task with its kind, its step and what
  carrying on needs; Unblock does what the kind says, whatever was pruned
  since. `foreman task show` prints it as `Block:`. What the record holds and
  what Unblock does for each kind: `docs/guide/a-blocks-record.md`.
- A task blocked before is given its record once, on its first read, by the
  rules of that time; nothing changes in what it shows or what Unblock does.

## The dashboard shows a spent usage window and offers Try again (FOR-232, 2026-12-08)

- The project page's Work row says, for each backend whose usage window the
  worker waits for, until when and which steps wait ("Codex usage limit
  until 14:30", "Waiting: FOR-13 Develop, FOR-14 Code review"), with **Try
  again**: it sends the `retry` engine command for that backend, and the line
  goes when the worker has lifted the wait.
- `foreman engine status` lists the waiting steps under each wait; its JSON
  gives them as `backend_waits[].steps`.
- The engine records each wait's start and end on the project
  (`engine.usage_window_spent`, `engine.usage_window_back`), which also
  makes an open page read again.

## A spent usage window holds only its backend's steps (FOR-245, 2026-12-07)

- The resident engine keeps one wait per backend (ADR-0051). A spent Codex
  window holds only the steps whose role runs on Codex; a task whose next
  step is Claude Code's, or a built-in, runs, and a task not started starts
  when its workflow's first step is another backend's. Before, any spent
  window held every agent step and started no task.
- The engine log names the backend (`serve.quota_exhausted`,
  `serve.quota_wait_over`, `serve.quota_wait_lifted` carry `backend`), and so
  does `foreman engine status` ("Spent usage windows: codex until …").
- `foreman engine retry <project> --backend codex` lifts one backend's wait;
  without `--backend` it lifts every wait.

## A spent usage window holds only the agent steps (FOR-F4, 2026-12-07)

- When a backend's usage window runs out, the resident engine no longer waits
  for the reset for the whole project. It goes on with the steps that need no
  model (tests, merge, done), starts no task, and a task at an agent step
  waits there for the reset. A To do task parked at such a step (one a person
  unblocked at its merge, say) is taken too; before FOR-242 only tasks in
  progress were.
- `foreman engine retry <project>` lifts the wait once the account serves
  again (MANUAL §15, "Backend quota exhaustion").

## A workflow can run a command as a step (FOR-277, 2026-12-09)

- **A command step.** `_builtin:command` runs the `command` its step names,
  in the task's worktree, and ends `success` (exit 0) or `failure` (anything
  else, a timeout included). Its limit is the step's `timeout_seconds`
  (1800 when left out, 0 for none). The manual's "A command as a step" has
  the example.
- **Where it runs.** On the server, or on a worker when the project's steps
  run on one (`steps_run_on=worker`); the tests still follow `tests_run_on`.
- **Its record.** `foreman task timeline <task>` shows the step with its
  fact, `command.result`; `foreman task show` prints its output
  (`engine.command_output`, `engine.command_run`).
- **Could not be run.** When no worker answers after the retries
  (`max_infra_retries`), the task is blocked, not failed; Unblock runs the
  step again.
- **A step that is entered runs.** Neither the test step nor a command step
  skips its command because an earlier run passed on the same commit. A
  first version of FOR-277 did; it was withdrawn the same day (ADR-0054
  decision 5). Which steps a task enters is the workflow's routes' to say;
  no route reads a step's recorded result today.
- **A run on a tree that is not the commit alone says so.** When the task's
  tree had changes that were not committed, or the command changed files git
  tracks, the result's fact has `uncommitted: true`. The completion evidence
  then has `tests_status` `uncommitted`, pass or fail, and the merge step sends
  the task back through its test step instead of counting the run (FOR-334).
- **In the dashboard.** The workflow editor's form edits a command step's
  **Command** (one line) and **Time limit, seconds** (empty for the 1800s
  default, `0` for no limit) directly under **Done by** when a step is
  **A command** (`_builtin:command`), and shows `"Enter the command this step
  runs."` at **Command** when saved without one (FOR-305). The loader's own
  refusal stays unchanged for the text editor and `foreman workflow set`.
- **It may run `foreman`.** A command step is the project's own command and is
  not marked as an agent's. The test step is (`FOREMAN_AGENT_STEP`, FOR-336), a
  sprint's check with it: a `test_command` that ran `foreman` against the live
  database is now refused, and belongs in a command step. So is a
  `worktree_setup_command` that did (FOR-357), and a git hook that did when
  Foreman's own git starts it (FOR-358).
- **What this does not change.** No shipped workflow has a command step, and
  a project that changes nothing behaves as before.

## A plan's checks must be in the test report as passed (FOR-398, 2026-12-27)

- For a task a planner planned, exit 0 is not enough: each `test` check of the
  plan must be in the JUnit reports as passed. One that is skipped, failed or
  missing sends the task back to the developer, named.
- Nothing to set for a project whose `test_command` writes pytest,
  unittest-xml-reporting or vitest reports to `FOREMAN_TEST_REPORT_DIR`.
- Where Foreman cannot match a check with the reports, the task goes on as
  before, and the step, the reviewer and the task's page say that it is not
  known and what to do. Look for "Foreman could not tell" on the Checks tab.
- It holds from a task's next test step. MANUAL, "Planning a task first", has
  the names that are matched;
  `docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md` has the reasons.

## A plan's checks are shown to fail before the work (FOR-399, 2026-12-27)

- Set `chosen_tests_command` for a project that plans its tasks, and Foreman runs
  the plan's checks before the developer starts. A plan with a check that does
  not fail goes back to the planner, up to the plan step's `max_visits`, which
  it shares with the rounds about changed frozen files.
- Nothing changes in what runs until you set it. Until then a planned task's page and its
  reviewer say that the checks were not shown to fail before the work.
- How to write it for pytest, unittest and vitest, and what each result means:
  `docs/guide/checks-that-fail-before-the-work.md`.

## A task's whole test command runs once (2026-12-09)

- The test step's run is the one that counts: its result is recorded for the
  commit, and the review and the merge read it (`docs/adr/ADR-0054-a-test-result-is-established-once.md`).
- The developer is asked to run the tests its change touches while it works,
  no longer the whole command before it hands over. Expect a few more
  failures at the test step; they come back to the developer with the output.
- The reviewer does not run the whole command again when the evidence says
  the tests passed at the branch head. It still has to run something of its
  own to approve: the tests the change adds or changes, a test it doubts, a
  fix's new test without the fix.
- A reviewer that runs the whole command anyway is not refused. `foreman task
  timeline <task>` shows the commands a review ran.
- Give the project's `test_command` its report
  (`--junitxml="$FOREMAN_TEST_REPORT_DIR/pytest.xml"` for pytest; the manual
  lists others), so the record and the Checks tab have the counts and the
  tests that failed.

## A review runs the change's tests, and a refused review is done again (FOR-221, 2026-12-07)

(What the review runs changed on 2026-12-09: see the section above.)


- The `code_reviewer` step now builds and runs what it reviews. In its
  sandbox it reads the change and runs the tests that cover it (or the
  project's `test_command` when it cannot tell which), and its verdict lists
  each test command it ran with the result, under `tests`. An approval that
  lists none, or lists one the review did not run, is refused.
- It runs on the project's `default_model` (no longer a fixed smaller
  model), with up to 30 minutes and 15 USD. Expect a review to take minutes
  and to cost about what a test run on that model costs. A project that wants
  a cheaper review names a model in its own copy of the role.
- When a review guard refuses a review (a command cited or listed that did
  not run, no tests listed, a criterion missing, an approval of a cut diff
  with no file opened), the review is done once more with the guard's reason
  in its prompt, and may run and read what it needs. The task page shows the
  reason under "Asked to review again". Only a second refusal blocks the task
  for a person. What the first attempt read counts for the second when it
  resumed the same session (FOR-324).
- MANUAL §7, "What a code review does", and
  `docs/adr/ADR-0052-code-reviewer-runs-the-tests.md` have the details.

## The order a sprint's tasks run in, and what they wait for (FOR-224, 2026-12-07)

On 2026-12-06 a sprint chained with `foreman task edit --depends-on` ran
tasks before ones a person believed they waited for. The rule the engine
follows (`foreman/engine/selection.py`, `tests/test_task_dependency_order.py`):

1. A task left part-way (in progress, at a step) is resumed first.
2. Otherwise the engine takes the first **To do** task, in the order
   `foreman board` lists them: **higher priority number first** (0 is the
   default; `--priority 1` goes before it), then the sprint's order.
3. A To do task is **passed over**, not waited on, while any task it waits
   for is not **done**: the engine takes the next one that waits for nothing
   unfinished. A task it waits for that is blocked, paused or in another
   sprint holds it just the same; one that was cancelled blocks it for a
   person to re-plan. Deleting a task (or a sprint with its tasks) releases
   the tasks that waited for it: it is taken out of what they wait for, and
   the deletion says which tasks no longer wait.
4. In autonomous mode, with nothing planned to run, the next accepted
   backlog task is taken by the same dependency rule, and in the same
   direction: higher priority first (FOR-252; ADR-0028).

Since FOR-247 the choice is one pure function, `choose_tasks`
(`foreman/engine/selection.py`, `tests/test_task_choice.py`), from the
candidates in start order, the tasks under way and the number of free places
to the tasks to start and, for each other one, its reason (ADR-0051, proposal
section 2): `depends_on` (a dependency not done, or a chain of dependencies
with a task under way), `alone` (it, or a task under way, carries the
project label `alone`), `overlaps` (its plan's expected files meet a task
under way's, on one path or a directory and a path below it; a task without a
plan meets nothing) and `places_taken`. The engine still has one place, so
today only the dependency rule ever holds a task back.

What did not keep the rule, and is fixed: a run on request (the dashboard's
**Run next**, `foreman engine run-task`, `foreman run --task`) started a task
whatever it waited for. Now Run next is not offered on such a task, a request
for one is refused with what it waits for ("FOR-3 waits for FOR-2 (todo)"),
and `foreman run --task` stops with `Stop reason: waiting` and the same words.
A task already in progress is not checked again: what it waits for cannot
change once it has started.

The cause of 2026-12-06, found on 2026-12-07: `--depends-on` took only a
task's id, and the sprint was chained by keys (`--depends-on FOR-12`). Each of
those commands was refused ("Dependency task not found in this project") and
left the task waiting for nothing, so the tasks ran in board order. A
dependency is now named by id or by key, here and in `foreman task create`
and the API.

Two things to check when the order looks wrong:

- `foreman task edit <task> --depends-on X` **replaces** what the task waits
  for; it does not add to it. Give every task it waits for in one command,
  repeating `--depends-on` (`--depends-on FOR-1 --depends-on FOR-2`). The
  command prints "Waits for:" with the list now in force.
- `foreman task show <task>` prints `Waits for:` with each task and its
  status, and `foreman board` prints `waits_for=` on a task held by an
  unfinished one, under a line stating the order rule.
