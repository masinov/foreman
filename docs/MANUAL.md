# Foreman Usage Manual

A complete operator's guide to running Foreman — the autonomous development
engine for spec-driven software delivery.

This manual is the detailed reference. For product intent and architecture see
`docs/specs/engine-design-v3.md` (system behavior) and
`docs/mockups/foreman-mockup-v6.html` (UI). For contributor rules see
`AGENTS.md`.

> Convention used throughout: run every Python entry point through the repo
> virtualenv — `./venv/bin/foreman ...`, `./venv/bin/python ...`. Never use a
> system `python`/`pip`.

### What a step did to the repository (ADR-0038)

When an agent step ends, the engine compares the task branch's head with the
head just before the agent started (after any branch refresh) and, when they
differ, records `engine.step_changes` on the run: `from_sha`, `to_sha`,
`files` (`path`, `added`, `removed`, `status` of `added`, `modified`,
`deleted` or `renamed`; null counts for a binary file; at most 200, with
`files_total`), `added` and `removed`, and `from_default_branch`. A landed
merge adds `target_before`, `commits` (`sha`, `subject`, oldest first, at
most 50, with `commits_total`) and `changes` to `engine.merge`. A git read
that fails leaves its field out and never fails the step. The step's panel
on the Activity tab shows these as Changed, Main before and Brought in, and
Session ("New", or "Continued from attempt N", read from the runs' stored
session ids). A step recorded before this shows none of them.

---

## Table of contents

1. [Mental model](#1-mental-model)
2. [Installation & environment](#2-installation--environment)
3. [Quickstart](#3-quickstart)
4. [Core architecture](#4-core-architecture)
5. [Data model](#5-data-model)
6. [CLI reference](#6-cli-reference)
7. [Roles](#7-roles)
8. [Workflows](#8-workflows)
9. [The multi-model fleet](#9-the-multi-model-fleet)
10. [Completion evidence & the proof gate](#10-completion-evidence--the-proof-gate)
11. [Tiered review](#11-tiered-review)
12. [The meta-agent (manager) & supervision](#12-the-meta-agent-manager--supervision)
13. [Autonomy & task selection](#13-autonomy--task-selection)
14. [Human gates, approvals & merge waivers](#14-human-gates-approvals--merge-waivers)
15. [Cost & time gates](#15-cost--time-gates)
16. [Project settings reference](#16-project-settings-reference)
17. [The dashboard & HTTP API](#17-the-dashboard--http-api)
18. [Monitoring & history](#18-monitoring--history)
19. [Event taxonomy](#19-event-taxonomy)
20. [Database & migrations](#20-database--migrations)
21. [Validation](#21-validation)
22. [Stopping and interrupting a run](#22-stopping-and-interrupting-a-run)
23. [Talking to the resident engine](#23-talking-to-the-resident-engine)
24. [Worktrees](#24-worktrees)
25. [Intake API](#25-intake-api)
26. [Troubleshooting](#26-troubleshooting)

---

## 1. Mental model

Foreman turns a written spec into reviewed, merged code by driving cheap and
frontier LLM "agents" through a declarative workflow, one task at a time.

The hierarchy:

```
Project   one repository + spec + workflow + autonomy level
 └─ Sprint        an ordered batch of work
     └─ Task          one unit of change (a branch, acceptance criteria)
         └─ Run           one agent/builtin invocation at one workflow step
             └─ Event         the append-only audit trail (prompts, outcomes, gates)
```

Two hard commitments shape everything:

- **Postgres is the source of truth.** Projects, sprints, tasks, runs, and events
  all live in the database `foreman db setup` configured, outside every
  repository. Markdown docs are projection,
  not primary state.
- **`.foreman/` is runtime projection, not committed state.** The orchestrator
  writes context files there for agents to read; it is gitignored and
  disposable.

Roles and workflows are **declarative TOML** (`foreman/data/roles/*.toml`,
`foreman/data/workflows/*.toml`), not hard-coded. **Claude Code and Codex** are
first-class agent backends, and **agy** (the Antigravity CLI) runs roles that
need no sandbox (`docs/guide/agy.md`).

---

## 2. Installation & environment

Foreman expects a virtualenv at `./venv`.

A server for people on a network, with a worker on another machine, is set up
in order in `docs/guide/deploying.md`.

```bash
python3 -m venv venv
./venv/bin/pip install -e . --no-build-isolation
./venv/bin/foreman --version
```

Backend prerequisites (validated by preflight before any long run):

- **Claude Code backend:** a `claude` executable on `PATH`.
- **Codex backend:** a `codex` executable on `PATH` plus a working app-server
  initialize + thread-start handshake.
- **agy backend:** an `agy` executable on `PATH`, signed in (`agy login`);
  `foreman worker check-agy` checks it and lists its models.

Preflight failures stop *before* `agent.started`, produce exactly one failed
run, and consume no infrastructure retries — so a missing backend never burns
the retry budget.

---

## 3. Quickstart

```bash
# 1. Initialize a repo as a Foreman project (registers it in the database
#    `foreman db setup` configured; it creates no database file).
./venv/bin/foreman init /path/to/repo \
    --name "My Project" \
    --spec docs/spec.md \
    --workflow development

# 2. Plan a sprint.
./venv/bin/foreman sprint add <project-id> \
    --title "Auth slice" --goal "Ship token auth"

# 3. Activate it.
./venv/bin/foreman sprint activate <sprint-id>

# 4. Promote a task into the sprint.
./venv/bin/foreman task add <project-id> \
    --title "Add JWT issuance" \
    --type feature \
    --criteria "issue_token() returns a signed JWT; tests pass" \
    --sprint <sprint-id>

# 5. Run the engine against the project (sequential task execution).
./venv/bin/foreman run <project-id>

# 6. Watch it work.
./venv/bin/foreman watch <project-id>
```

`foreman run <project-id>` advances the active sprint task-by-task through the
project's workflow until it finishes, blocks, or hits a human gate. Use
`foreman run <project-id> --task <task-id>` to drive a single task.

The engine runs one task at a time (ADR-0039). A task stopped at a gate for
your decision (a merge approval, say) holds its place, which with one place is
the queue: no other task starts until you decide, and then that task is merged
before the next one starts, from the default branch it left. A run that stops
there reports `waiting_for_decision`.

**A question or a block holds only what conflicts with it** (ADR-0053
decision 6, from FOR-268). A task whose agent asked a question, or that is
blocked (by a failure, a limit or a person), gives its place back. It still
holds the tasks that depend on it, those whose plan's expected files overlap
its own and, if it or they carry the `alone` label, every task; each of those
waits, and `foreman board` says why, naming it. Every other task goes on.
Once you answer or unblock it, it takes the next free place before any task
that has not started. **This changes what every project does:** before, with
one place, a question stopped the whole project. To have a question stop the
project as before, give its block the project's scope (`foreman task scope
<task> project`, below); an agent may ask for that scope itself.

**A block's scope.** A block holds its task (scope `task`, the default) or
the project's queue (scope `project`): nothing new starts in the project
until it ends, while tasks already part-way go on. A question's record may
ask for the project's scope (`"scope": "project"`, for a question whose
answer concerns every task); the engine gives it to a block whose cause is
not the task's own: a resource a workflow step needs that the project can no
longer have (`resource_refused`). A person widens or narrows it:

```bash
foreman task scope FOR-110 project    # nothing new starts until FOR-110's block ends
foreman task scope FOR-110 task       # only what depends on it or conflicts with it waits
```

or `POST /api/tasks/{id}/block-scope` with `{"scope": "project"}`. Who set
it and when is on the block's record (`scope_set_by`, `scope_set_at`: the
person, `agent:<role>` or `foreman`), shown by `foreman task show` on its
`Block:` line, and a person's change is a `human.block_scope_changed` event.
A paused task's block holds nothing (ADR-0043).

`foreman serve <project-id>` is the same engine kept resident: instead of
exiting when the queue empties it waits and picks up work added later, from any
process. See [§6.1](#61-foreman-serve-the-resident-engine).

Signed in with `foreman login`, the commands that read and change a project's
work go through the server's API and need no database; the server's own commands
need its database. Section 6 says which is which: [Where a command
runs](#where-a-command-runs). Most commands accept `--db` with a `postgresql://`
address and then work on that database directly.

---

## 4. Core architecture

Four subsystems (preserved from the spec — do not collapse them):

| Subsystem | Module | Responsibility |
|---|---|---|
| **Agent Runner** | `foreman/runner/` | Launch a native `claude`/`codex` process, normalize its stream into `AgentEvent`s, retry on infrastructure errors. |
| **Role System** | `foreman/definitions/roles.py`, `foreman/data/roles/*.toml` | Declarative agent identity: backend, model(s), tools, prompt template, env. |
| **Workflow Engine** | `foreman/definitions/workflows.py`, `foreman/data/workflows/*.toml` | The state machine: steps, outcomes, transitions, gates, fallback. |
| **Orchestrator** | `foreman/engine/orchestrator.py`, `foreman/engine/` | Ties it together: selects tasks, builds prompts, runs steps, resolves transitions, enforces gates, persists everything. |

A single step executes like this:

1. Orchestrator picks the next runnable task and the current workflow step.
2. It resolves the **model** for the step (overrides → ladder → role → project
   default), emitting `workflow.model_selected`.
3. It builds the **prompt** from the role template + task context (+ completion
   evidence/diff for decision roles).
4. The runner streams the agent; events are persisted against the run.
5. The agent's terminal output is normalized to a canonical **outcome**.
6. The workflow engine finds the **transition** for `(step, outcome)` and moves
   on — or blocks/pauses/finishes.

Built-in (non-agent) steps are prefixed `_builtin:` — `_builtin:run_tests`,
`_builtin:command`, `_builtin:merge`, `_builtin:mark_done`,
`_builtin:human_gate`, `_builtin:route`.

### What an agent is given (the runner)

A Claude Code agent starts in the task's worktree. It is given that
worktree's own `CLAUDE.md` and `AGENTS.md`, once each (the main checkout's
copies are not loaded), and the prompt Foreman builds. It is **not** given the
operator's Claude Code memory: the runner starts every Claude Code agent, and
the manager's sessions, with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, so the notes
under `~/.claude/projects/<repository path>/memory/` are not loaded and Claude
Code does not write to them. An agent with Bash or Write runs as your user,
though, and could still write those files on purpose: the setting stops the
loading, not the access. (`--bare` is not used: it also stops `CLAUDE.md`
loading.) A role's `[agent.env]` can set the variable back to `0`.

---

## 5. Data model

All entities live in Postgres (`foreman/store/` is the only data-access layer).

- **Project** — `id`, `name`, `repo_path`, `spec_path`, `workflow_id`,
  `default_branch`, `autonomy_level` (`directed`/`supervised`/`autonomous`),
  `settings` (JSON).
- **Sprint** — `id`, `project_id`, `title`, `goal`, `status`
  (`planned`/`active`/`completed`), `order_index`, `started_at`/`completed_at`.
- **Task** — `id`, `sprint_id`, `project_id`, `title`, `description`,
  `task_type` (`feature`/`fix`/`refactor`/…), `status`
  (`triage`/`todo`/`in_progress`/`blocked`/`done`/`cancelled`),
  `acceptance_criteria`,
  `branch_name`, `depends_on_task_ids`,
  `executor_overrides` (per-step model pins and per-task policy), plus workflow
  runtime fields
  (`workflow_current_step`, `workflow_carried_output`, `step_visit_counts`,
  `completion_evidence`).
- **Workflow instance** — the workflow a task runs through, pinned when its
  first step starts (ADR-0053 decision 1): its owner (`task`, and later
  `sprint`, and the id), the project, the workflow's id, the definition's text
  as it was resolved and its digest, how it was chosen (`task`, `rule` with
  the rule's position and text as it was, or `project`), and when it started
  and ended. Kept for good: nothing deletes one, not even
  its task's deletion. See [A task keeps the workflow it started with](#a-task-keeps-the-workflow-it-started-with).
- **Transition** — one move of an instance from a step to a step (ADR-0053
  decision 2): the two steps, the outcome, who made it (`step`, `policy`,
  `override`), the actor, a reason, the subject commit, the run, the visit,
  when, and for a route a condition chose the facts that held and the default
  route's step. A ledger: nothing deletes or changes one, and pruning leaves
  them. See [Every move is on record](#every-move-is-on-record).
- **Fact** — one thing a step established (ADR-0053 decision 3): its name
  from a closed registry (`tests.result`, `step.changes`, `review.verdict`,
  `gate.decision`, `merge.landed`, `block.started`, ...), its value, **who
  established it** (`engine_ran`, `engine_saw`, `agent_said`,
  `person_said`), the actor, the subject (a commit, or an artefact's digest,
  a dataset's snapshot, a job), the instance, step, visit and run, and when.
  A ledger beside the transitions. See
  [Every fact says who established it](#every-fact-says-who-established-it).
- **Run** — one invocation (what it was given is its `step.given` fact,
  shown on it as `given`): `role_id`, `role_digest` (the version of its
  role's definition it ran with; none for a built-in step), `workflow_step`,
  `agent_backend`, `status`, `outcome`, `outcome_detail`, `model`, `cost_usd`,
  `token_count`, `duration_ms`, `retry_count`, `session_id`.
- **Event** — append-only audit row: `run_id`, `event_type`, `payload` (JSON),
  `timestamp`. See [§19](#19-event-taxonomy).
- **Gate** — a pending human decision attached to a paused task.
- **Finding** — something believed to be wrong (ADR-0045): `finding_key`
  (`FOR-F12`), `title`, `detail`, `severity` (`S1`–`S4`), `evidence`, `path`,
  `source`, who reported it and the task, run and commit it was found at, and
  a person's decision (`accepted` into a new task, `duplicate` of a finding,
  `declined`). Its state is worked out, not stored
  ([Findings](guide/findings.md)). Its events carry `finding_id`.
- **Task merge** — one row of `task_merges` per `engine.merge` event (ADR-0045
  rule 5): the project, the task's key, the time, the merge commit and the
  default branch's commit before it. Kept for good: retention and deleting
  the task or its sprint leave it.

---

## 6. CLI reference

Top-level: `init · projects · project · sprint · task · run · serve · engine ·
status · board · watch · cost · history · transcript · approve · deny ·
waive-merge · revoke-waiver · worktree · roles · workflows · config · db ·
dashboard`, and the others listed next.

### Where a command runs

Only the server has a database (ADR-0047 §2). A command that reads or changes a
project's work runs from any machine: it speaks the server's `/api/v1` as you,
and never opens a database.

```bash
foreman login --server https://foreman.example    # once; approve the code in a browser
foreman projects                                  # from here on, over the API
```

A script or a CI job sets two variables instead of signing in: `FOREMAN_TOKEN`,
a token a person made for it (Workspace settings, Your tokens), and
`FOREMAN_SERVER`, the server's address. Such a token does not decide a gate or
make another token (`docs/guide/signing-in.md`).

**From any machine, signed in, with no database address:**

| Work | Commands |
|---|---|
| Projects | `projects`, `project`, `config` (host-level settings are refused, below), `status`, `member`, `token`, `notify` |
| Sprints and tasks | `sprint`, `task`, `backlog` (every subcommand) |
| Findings, notes, proposals | `finding`, `note`, `proposal` (every subcommand) |
| CI of the default branch | `ci show`, `ci aside` |
| Gates and holds | `approve`, `deny`, `waive-merge`, `revoke-waiver`, `pause`, `resume`, `block`, `unblock` |
| Reports | `board`, `watch`, `cost`, `outcomes`, `history`, `transcript` |
| The engine | `engine status`, `engine run-task`, `engine retry`, `engine shutdown` |
| Worktrees (the server's) | `worktree list`, `worktree prune` |
| Definitions | `role`, `workflow` (every subcommand) |
| People and the server (an administrator) | `user`, `worker add` (without `--resource`), `worker list`, `worker revoke` |
| Resources and model keys, read only | `resource list`, `resource show`, `gateway status`, `gateway usage` |

**Only on the server's machine, with its database address:**

| Work | Commands |
|---|---|
| The database | `db` (every subcommand) |
| The engine and the dashboard themselves | `run`, `serve`, `dashboard`, `service install` |
| The project's repository on that machine | `init`, `changelog`, `copies` |
| Changes to resources | `resource add`, `resource change`, `resource confirm`, `resource remove`, `resource use`, `resource max-parallel-steps`, `worker change`, `worker add --resource` |
| Host-level settings (ADR-0017) | `config --set` of a setting that decides what runs on the host: `worktree_setup_command`, `worktree_root`, `steps_run_on` and the like; the refusal names the setting |

`gateway set-key` and `gateway remove-key` also run on the server's machine:
they write its key file and open no database. The rest need neither a sign-in nor
a database: `login`, `logout` and `whoami`; `roles` and `workflows`, which list
what this installation ships; the `worker` commands of a worker's own machine
(`enrol`, `run`, `setup`, `status` and the like); and `resource hold`, inside a
step.

**Inside an agent's step, in the project's tests, in the
`worktree_setup_command` and in a git hook that Foreman's own git starts**
(`$FOREMAN_AGENT_STEP` is set, which Foreman does for all four, since the last
three run code an agent wrote) only `resource hold`,
`roles` and `workflows` run, from any directory. Every other command is refused and exits 1, whatever sign-in or `--db` it is given,
unless the database it names is on the step's own test server
(`$FOREMAN_TEST_POSTGRES_URL`) and that is not the server Foreman's own database
is on (`foreman db setup`). A `test_command`, a `worktree_setup_command` or a
hook that needs `foreman` for more than that therefore fails (§24 says what to
do instead); a workflow's command step (`_builtin:command`) is not marked, and may
run it.

Elsewhere, how a command chooses, first match first:

1. **An address is named** with `--db`, `$FOREMAN_DATABASE_URL` or `$FOREMAN_DB`:
   it works directly on that database, signed in or not. Signed in, it acts as
   you, except under `.foreman/` or in a manager's session.
2. **It runs under `.foreman/`** (a task's worktree or a sandbox) or in a turn
   of the manager's chat: it never uses your sign-in, nor `FOREMAN_TOKEN`. Under
   `.foreman/` it is refused. A terminal marked as the manager's session
   (`foreman manager shell`) uses your sign-in only to read and to propose.
3. **It is in the first table and you are signed in**, or `FOREMAN_TOKEN` is
   set: it goes through the API, on the server's machine too.
4. **Otherwise** it opens the database `foreman db setup` configured on this
   machine. With none, it says so, names both ways on, and exits 1.

So a host-level setting is refused to a signed-in command even on the server's
machine: name the database's address there, or sign out first. Over the API the
server checks your role and what you may see as it does for the dashboard. A
refusal is printed as the command's error, and the command exits 1; a sign-in
that has ended says to run `foreman login` again.

### Project lifecycle

```bash
foreman init <repo_path> --name NAME --spec SPEC \
    [--db DB] [--workflow WORKFLOW] [--default-branch BRANCH] [--test-command CMD]
foreman projects                      # list all tracked projects
foreman project <project-id>          # inspect one project
foreman status                        # cross-project overview
foreman config <project-id> [--set key=value]   # read / mutate settings
```

`--workflow` defaults to `development`; use `development_secure`,
or `development_tiered` as needed, or a workflow the workspace defines. Run
again on a project that is already registered, `foreman init` keeps the
workflow the project has, whether it is shipped, the workspace's or the
project's own. The workflow and its roles are checked against the roles and
workflows that project runs with (its own over the workspace's over the
shipped ones, ADR-0024). An unknown id fails with `Unknown workflow: <id>`.

When initializing a repository, `foreman init` detects existing language stacks
read-only (Python, JavaScript/TypeScript, Go, Rust, and C#/.NET via `.sln`/`.csproj`)
and writes a `<!-- foreman:layout -->` section into a newly created `AGENTS.md`
(naming source folders, test layout, and test commands), plus starter
`docs/adr/README.md` (with `<!-- foreman:adr-index -->`), `changes/README.md`, and
`docs/ARCHITECTURE.md` files only when absent. Existing `AGENTS.md` and project
docs are never overwritten.

With no `--test-command`, a new project's `test_command` is taken from what
the repository shows, and only where the command can be stood behind:
`npm test` only when `package.json` has a `test` script that is not npm's
"no test specified" placeholder (with `-- --run` only when the script is
vitest's), `dotnet test` only when one solution or project file is at the
root (a single solution one folder down is named: `dotnet test src/App.sln`).
Of two stacks, the certain one is written. When none is certain, the project
gets no test command: `foreman init` prints `Test command: none.` with the
command that sets one, lists what it detected as a suggestion, and the
generated `AGENTS.md` says the same.

A task of a project with no test command does not fail its tests: its test
step blocks the task for a person, with the reason naming
`foreman config <project-id> --set test_command=...`. Set the command, then
`foreman task unblock <task>`: the task goes on from its test step, and the
development step is not run again.

Settings › Runners (`GET /api/v1/runners`) lists, for each agent program, the
models roles use as each project resolves them: the shipped roles with the
workspace's and then each project's own laid over them. A model that only an
override uses is listed; a shipped model no role uses any more is not.

### Sprints

```bash
foreman sprint add <project-id> --title TITLE --goal GOAL [--workflow WORKFLOW]
foreman sprint activate <sprint-id>
foreman sprint list <project-id>
foreman sprint complete <sprint-id> [--pass-over STEP ...] [--note TEXT]
foreman sprint send-back <sprint-id> [--note TEXT]
```

`sprint activate` also reopens a finished sprint (the dashboard's "Reopen
sprint"), when no other sprint is active. A cancelled sprint cannot be
reopened.

A sprint runs through a workflow ([A sprint's workflow](#a-sprints-workflow)):
the project's `sprint_workflow`, or the one `--workflow` names (the API's
`workflow` on a new sprint, or a `PATCH` of `workflow` before the sprint is
activated). `sprint activate` pins it. `sprint list` says, under each sprint,
which workflow it runs through, how it was chosen and the step it is at:

```
workflow=sprint_default (the project's) | step=tasks
workflow=sprint_default (the project's) | step=none: pinned when it is activated
```

(`--json`, and the sprint's API, give it as `workflow`: `workflow_id`,
`pinned`, `chosen_by`, `digest`, `instance_id`, `step`, `visits`, `named`.)
`sprint complete` is a person's answer at the sprint's decision to finish: it
is refused while a task of the sprint is not done or cancelled, as before.
When a check of the sprint (a command or test step of its workflow, such as
`sprint_checked`'s tests) last failed, finishing passes over it, and is
refused unless `--pass-over` names it; the move is then an override that
records the check and the result passed over (the API: `PATCH
/api/sprints/{id}` with `status`, `pass_over` and `note`). `sprint
send-back` is a person's other answer at a sprint's gate (its `deny`): the
sprint goes back to its tasks (the API: `POST /api/sprints/{id}/send-back`
with a `note`). See [A sprint that checks its branch](#a-sprint-that-checks-its-branch-sprint_checked).

### Tasks

```bash
foreman task add <project-id> --title TITLE --criteria CRITERIA \
    [--type TYPE] [--description DESC] [--sprint SPRINT_ID] \
    [--depends-on id1,id2] [--rests-on PATH[#HEADING] ...] [--label NAME ...]

foreman task override <task-id> \
    [--step STEP=MODEL ...] [--ladder-start MODEL] \
    [--gate POLICY=auto|human] [--triage auto|human] \
    [--notification none|attention|all] [--clear]

foreman task list <project-id> [--sprint SPRINT_ID] [--rests-on PATH[#HEADING]]
foreman task show <task-id>           # task + worktree + recent runs + events
foreman task timeline <task-id>       # its visits in order: what each was given, the engine's facts beside
                                      # what was said, each move with who made it (see "A task's timeline")
foreman task accept <task-id>         # triage → todo
foreman task block <task-id> --reason "..."  # only a task that has not started; a started one is stopped or closed
foreman task unblock <task-id> [--reset-visits]
foreman task done <task-id> --reason "..."   # finished outside the engine; nothing is checked
foreman task done <task-id> --merged COMMIT --reason "..."  # merged by hand: checked, recorded as the task's merge
foreman task correct-merge <task-id> --merged COMMIT --reason "..."  # the recorded merge commit was wrong
foreman task move <task-id> --to STEP --reason "..." [--pass-over CHECK ...]
                                      # a person's move to a step of the task's workflow (§14)
foreman task reopen <task-id>         # done or cancelled → todo, workflow from the start; never a merged task
foreman task edit <task-id> [--title T] [--type TYPE] [--priority N]
                            [--description TEXT | --description-file PATH|-]
                            [--criteria TEXT | --criteria-file PATH|-]
                            [--edit description|criteria]
                            [--rests-on PATH[#HEADING] ...] [--no-rests-on]
                            [--label NAME ...] [--remove-label NAME ...]
                            [--restamp PATH[#HEADING] ...]
                            [--depends-on ID ...] [--no-dependencies]
                            [--workflow WORKFLOW | --no-workflow]
                                      # what it waits for, and the workflow it names,
                                      # can change only before it starts
foreman task cancel <task-id>         # also removes the task's worktree
```

Wherever a command takes a task, give its id or its key (`FOR-56`). A key is
unique within a project; one that several projects carry is refused, naming
them, and you give the id instead.

`task edit` changes what the dashboard's Edit changes, through the same
mutation, and a change to a task an agent is working on is recorded as
`human.task_edited` (via `cli`). A text comes one of three ways: on the line
(`--description TEXT`, `--criteria TEXT`; an empty text clears it, as in the
dashboard), from a file or standard input (`--description-file PATH`,
`--criteria-file -`; the way for long texts and scripts), or in your editor
(`--edit description` or `--edit criteria`, one field per run). The editor is
`$VISUAL`, else `$EDITOR`, else `nano`, else `vi`; it opens a temporary file
holding the current text, and closing it unchanged or emptied changes nothing
("Description unchanged."). It opens only with `--edit` and only on a
terminal; elsewhere the command refuses and points to `--description-file -`.

**Priority.** `--priority N` (on `task edit` and `backlog add`;
0 is the default) orders work one way everywhere: a **higher number goes
first**, in a sprint (the engine's choice, `foreman board`, the dashboard's
lists) and in the backlog (its list, `docs/sprints/backlog.md`, and the work
Foreman takes from it on its own). Equal priorities keep the order they were
planned or filed in. Until 2026-12-07 a sprint ran a lower number first;
migration 59 negated the priority of every unfinished task in a sprint then,
so no sprint changed its order (FOR-252).

**Documents a task rests on.** `--rests-on PATH` or `--rests-on PATH#HEADING`
(repeat for several; on `task add`, `task edit` and `backlog add`) names a file
of the repository the work is judged against, such as an ADR section or a spec
heading. The path must be a file on the project's default branch, or the
command is refused saying so. Foreman records that branch's commit when each
is named (never typed); `task edit --rests-on` replaces the list, and a
document already on it keeps the commit it was named at, also when only its
heading changes; `--no-rests-on` clears it. A path with a `#` in it is written
with a space before the heading's `#`: `--rests-on "docs/a#b.md #Heading"`, or
`"docs/a#b.md #"` for the whole file. A directory or a symbolic link is refused. The task page's Overview lists them with their commits and opens
each as it was then, and every agent step is given them as pointers: path,
heading and commit, not the text (ADR-0041 section 6).

**Labels.** A task carries labels, the names a project gives in its `labels`
setting (`foreman config <project-id> --set labels='{"ui": "changes what a person sees"}'`).
`--label NAME` (repeat for several) gives them on `task add` and `backlog add`;
on `task edit` it adds one to what the task has, and `--remove-label NAME` takes
one off (also one the project no longer names). A label the project does not name
is refused, and the refusal lists the names it does. A new project, from
`foreman init` or the dashboard, names one: `alone`, for a task beside which
nothing else runs (`docs/guide/several-tasks-at-once.md`, which says how a
project made before names it). Removing a label from the
setting edits no task: it keeps the label, and the task page shows it as
"(unknown)" under Labels in its details. The dashboard API
returns `labels` and `unknown_labels` on a task and takes `labels` (the whole
list) when a task is created, filed or edited. Routes read them as the fact
`label:<name>` (ADR-0041 section 1). A label a person adds
or removes while a step runs reaches the route after that step: the engine reads
a task's labels again, with the other fields a person edits, just before it
chooses the route.

**When a document it rests on changes.** A merge that changes a document that a
task in triage, todo, in progress or blocked rests on (in a sprint or in the
backlog, a paused one too) adds one line per changed file to
that task's Activity ("docs/adr/ADR-0041.md changed in FOR-80's merge (abc1234)
since this task named it at def5678"), the task page's "Rests on" says so and
links "See what changed" (the diff between the two commits), and the task's next
agent step is told in a section "Changed since this task was planned". The task
is not changed or stopped; a person or the manager decides. Once read, the
document is marked as read: "Mark as read at <commit>" beside it on the task
page, or `foreman task edit <task-id> --restamp PATH[#HEADING]`, stamps that
entry with the default branch's commit now, which clears the notice.
`foreman task list <project-id> --rests-on PATH` (or `PATH#HEADING`) lists every
task that rests on a document, finished, cancelled and backlog ones included,
so a person who supersedes an ADR sees what was built on it.
A text option with its `-file` form, `--edit` with an option for the same
field, and two texts from `-` are refused. The command prints which fields
changed, with a text counted in characters, never printed.

A task an agent filed while working on another says so: `foreman task show` prints
"Filed by the developer while working on FOR-12", and the task's Overview
says the same under Details, with FOR-12 linking to the filing step on that
task's Activity. If that task has since been deleted it reads "while working
on a task that no longer exists". Tasks filed by a person or another system
show nothing new.


`task done` is for work that was finished without the engine (merged by hand,
done elsewhere). It runs none of the task's remaining steps and verifies
nothing; the reason is recorded and shown on the task as "Marked done by
hand". It refuses a task an engine is running, a task in the backlog and a
task that is already closed, and leaves the worktree for `worktree prune`.
`task reopen` refuses a task whose sprint is finished.

`task done`, `task cancel`, `task block`, `task unblock`, `task reopen`,
`task accept`, `task answer`, `task accept-frozen`, `backlog decline`,
`backlog unplan` and deleting a task or a sprint change the task you saw: if an engine took it, or somebody else changed it, since it was read, the
command is refused and nothing is changed. Look at the task again and repeat
it. They are refused too while a worker still runs a step of the task, naming
the worker (a block of a task under way waits for the step instead, and
unblocking it then withdraws the block). A refused delete leaves the task's
worktree in place.

Finished work is not rewritten (ADR-0053 decision 5). `task reopen` (and the
API's `POST /api/tasks/{id}/reopen`, the dashboard's Reopen) refuses a task
whose merge is recorded, by Foreman or by hand, and changes nothing: more work
on what it merged is a new task that depends on it (`foreman task add
<project> ... --depends-on <task>`), and a defect in what it merged is a
finding against it (`foreman finding add <project> ... --task <task>`,
ADR-0045). The refusal names both commands. A task closed by hand without a
merge, and a cancelled task, are reopened as before.

Deleting a task (`DELETE /api/tasks/{id}`, the task page's More → Delete) is
for a task filed by mistake: once a step has started for it (its
`workflow.step_started` event), or its merge is recorded, it is refused, with
the advice to cancel it (`foreman task cancel <task>`), and its runs and
events stay. Filing, accepting and planning a task write records, but they are
not a step, and do not stop a delete. Both refusals come back from the API as
any refused change does (400, with `error`). Correcting which commit is
recorded as a task's merge is its own command, `task correct-merge`, below.

Deleting a sprint (`DELETE /api/sprints/{id}`, the sprint page's More →
Delete) deletes its tasks with it, so it follows the same rule: when a step has
started for one of its tasks, or a task's merge is recorded, it is refused,
naming those tasks, and nothing is deleted. Cancel the sprint instead; a
finished sprint stays.

`task done --merged COMMIT` is for a task a person merged into the default
branch by hand. Foreman checks that the commit is on the default branch and
holds the head of the task's branch (when the branch is gone, the last commit
a step of the task recorded), and that it is the commit that brought the head
in, not a later one; it refuses otherwise, changing nothing. It
then records, with the close, the person's approval at the merge-approval
gate and the merge itself, as a run of the merge step and an `engine.merge`
event naming the person (`by`, `by_hand`): every count of merges (the
findings a merge fixes, the review collecting, the outcome numbers) counts
it, and a hand merge never counts as work that passed by itself. The task's
Steps table reads Merge "Merged by hand as <commit>" and Merge approval
"Approved", both by the person; the steps that ran keep their results. A task
already marked done by hand can have its merge recorded the same way; its
close stays as it was. A task's merge is recorded once: a second is refused.
The person is the one running the command (the OS user), as on every CLI
change. See `docs/guide/closing-a-task-by-hand.md`.

`task correct-merge --merged COMMIT --reason "..."` (the API's
`POST /tasks/{id}/correct-merge`, with `merged` and `reason`) corrects which
commit is recorded as a finished task's merge, whoever merged it. The commit is
checked as `task done --merged` checks one. The correction is recorded as
`human.merge_corrected`, naming the person, the reason and the earlier record,
which is kept and no longer counts (every record since the task was last
reopened, if more than one stands); the task is not reopened. It works however
old the merge's events are: retention does not touch what it reads. Only a person may
do it, not an agent, a manager's proposal or a script's token.

### Backlog

Work that is filed or accepted and not yet planned into a sprint (ADR-0021).
The engine never runs it, and it is not listed among sprints. Work flows one
way: filed, accepted, planned.

```bash
foreman backlog list <project-id> [--status filed|accepted|declined] \
    [--query TEXT] [--limit N] [--offset N] [--json]
foreman backlog add <project-id> --title TITLE [--type TYPE] [--criteria C] \
    [--description D] [--rests-on PATH[#HEADING] ...] [--label NAME ...] \
    [--workflow WORKFLOW] [--priority N] [--accept]
foreman backlog accept <task-id>      # filed → accepted (same as task accept)
foreman backlog decline <task-id> [--reason TEXT]
foreman backlog plan <project-id> <task-id>... --sprint SPRINT_ID
foreman backlog plan <project-id> <task-id>... --new-sprint TITLE [--goal G]
foreman backlog unplan <task-id>      # a task that has not started goes back
```

`add` files backlog work: what a person files is never a request. Work an
agent (`signal.task_created`) or another system (intake) files follows the
project's `triage` policy (§14): `human` makes it a request, `auto` makes it
backlog work at once. `backlog accept` turns a request into backlog work,
which matters where Foreman starts backlog work itself; `backlog plan` puts
a request or backlog work into a sprint, and planning a request accepts it.

### Notes

A **note** is a short text for whoever works next, written as "when ...,
do ..." (ADR-0053 decision 7), with a key of its own (`FOR-N3`). It is
about the project, a machine (a worker), a resource or a backend. An agent
writes one by a signal when it judges the next agent would want it; a person
writes one here; the engine writes none. Notes are off by default (`notes`,
§16): with them off the signals are refused and an agent's prompt is what it
was, character for character. What notes are and how they are contained is
in [docs/guide/notes.md](guide/notes.md).

```bash
foreman note add <project-id> --text "When ..., do ..." \
    [--about project|worker:<name>|resource:<name>|backend:<name>] \
    [--until 2026-12-31] [--for <project>|all ...] [--all] [--json]
foreman note list <project-id> [--to-decide] [--state STATE ...] [--about KIND ...] [--json]
foreman note show <note> [--project P] [--json]
foreman note keep <note> [--project P] [--for <project>|all ...] [--all] [--json]
foreman note discard <note> --reason TEXT [--project P] [--json]
foreman note fix <note> [--project P] [--severity S1..S4] [--title TITLE] [--json]
```

- **The record.** The text (500 characters at most), what it is about, who
  wrote it (the run and its role, of which task, or a person), its state
  (`reported` by an agent, `kept` by a person, `discarded`, `reported_wrong`,
  `ended`), its reasons (an open finding it is tied to, a date it ends, a
  person keeping it), its project, the other projects (or all projects) a
  person kept a shared note for, and the history of decisions on it.
- **A person's note is kept from the start**, by them. `--for` keeps a note
  about a worker, a resource or a backend for other projects too (the person
  must be of each); `--for all` or `--all` keeps it for every project
  (requires an administrator). A note about the project stays in it.
- **A person's decisions.** Only a person makes a note stand (ADR-0053
  decision 7); the authority is the same as a finding's decision (a member,
  owner or administrator of the project, acting as a person — never an agent,
  the engine, a policy or the manager).
  - `foreman note keep <note>` keeps a `reported`, `reported_wrong` or
    already `kept` note. For a note about a worker, a resource or a backend,
    `--for <project>` keeps it for named other projects (membership required
    in each) and `--for all` / `--all` keeps it for every project
    (administrator). A shared note reaches another project only after it is
    kept for that project or for all.
  - `foreman note discard <note> --reason TEXT` discards a standing or
    `reported_wrong` note, recording the reason, who discarded it and when.
  - `foreman note fix <note>` files a finding from the note (ADR-0045;
    `--severity` defaults to `S3`, `--title` defaults to the note's text),
    ties the note to that finding, and keeps the note until the finding is
    closed.
  - A note reported wrong (`reported_wrong`) is kept again with `keep` or
    discarded with `discard`.
  - Every decision records who made it and when; `foreman note show` prints
    who wrote the note and its decision history in order.
- **Ending.** A note tied to a finding ends when the finding is closed
  (declined, marked duplicate of a closed finding, or its fix task merged or
  closed by hand), written as `ended` by the code that closes findings. A
  note with a date ends after it (a date alone is the end of that day, UTC).
- **The list** shows the notes waiting for a person first: reported wrong,
  then reported, then the rest, newest first. `--to-decide` lists only what
  waits for a person (`reported_wrong` and `reported`).
- **Keeping an answer as a note.** `foreman task answer <task> ... --keep-note
  <about>` (with optional `--note-text`, `--until`, `--for`, `--all`) keeps
  the person's answer as a note, written by them and kept from the start, in
  the same command.
- **Which notes a step sees.** With `notes` on, an agent step is given the
  standing notes about its project, its backend, the resources it holds and,
  once a worker claims the step (`POST /api/v1/worker/steps/<id>/acquire`),
  that worker's machine (added on the server for the claiming worker alone;
  another worker's notes are never included). A step that runs on the server
  receives the notes about its project, its backend and the resources it
  holds (including any server-placed resource it holds; the server itself is
  not a worker in the registry, whereas a worker enrolled on the server's
  machine gets its own machine notes when it claims a step). Notes are
  ordered kept first, then newest, up to `max_notes_per_step` (default 8;
  §16). Each note is shown with its key, subject, who wrote it (role and
  task, or person), when, and whether a person kept it or an agent reported
  it unconfirmed. A role that ends in a decision (`extract_decision = true`,
  such as a reviewer) sees the notes only under "Notes the working role was
  told" (`notes_told_to_the_working_role`), never as guidance for its own
  decision (ADR-0033). No gate, route or merge check reads notes. With
  `notes` off, or with no matching note to show, the prompt is unchanged
  character for character.
- **How to see what a step was given.** Each agent step's `step.given` fact
  in the ledger (`docs/guide/the-ledger-of-facts.md`) names the notes part
  (`notes` or `notes_told_to_the_working_role`) and lists every note given
  to the step by id under `records` (`{"kind": "note", "id": ...}`),
  updated on claim if a worker's machine notes changed what was handed over.
  Inspect a task's steps with `foreman task timeline <task> --json`,
  `foreman task show <task> --json` (each run's `given`), or
  `GET /api/v1/tasks/<id>/timeline`. Inspect a note's reach with
  `foreman note show <note>` (and `GET /api/v1/projects/<id>/notes/<note>`),
  which reports how many steps were given the note and the last step
  (`given_to`).
- The API: `GET /api/v1/projects/<id>/notes` (`?to_decide=true`, `?state=`,
  `?about=`), `POST /api/v1/projects/<id>/notes` (`text`, `about`, `until`,
  `kept_for`, `kept_for_all`; the signed-in person writes it),
  `GET /api/v1/projects/<id>/notes/<note>` (with `given_to` and `history`),
  `POST /api/v1/projects/<id>/notes/<note>/keep` (`kept_for`, `kept_for_all`),
  `POST /api/v1/projects/<id>/notes/<note>/discard` (`reason`), and
  `POST /api/v1/projects/<id>/notes/<note>/fix` (`severity`, `title`).
  `POST /api/v1/tasks/<id>/answer` accepts `keep_note` (with optional
  `note_text`, `note_until`, `note_for`, `note_for_all`). In the
  dashboard, the project's Settings have a **Notes** tab
  (`/dashboard/projects/<id>/settings/notes`) where a person keeps, fixes, discards and
  writes notes; **Needs you** has one line for each project whose agents'
  notes wait to be decided.

### Findings

What agents, reviews and people find wrong, and each unstable test the engine
sees (one that failed and then passed on the same commit), is a finding
(ADR-0045), not a task, with a key of its own (`FOR-F12`). A person decides each one; its state
(open, being fixed, fixed, closed by hand, open again, declined) is worked out
from that decision and the task it was accepted into. The same report again
is a sighting, not a second finding. The states, the rules for repeats and
duplicates, and the API are in [docs/guide/findings.md](guide/findings.md).

```bash
foreman finding add <project-id> --title T --severity S1..S4 [--detail D] \
    [--evidence E] [--path P] [--task TASK] [--run RUN] [--commit SHA] [--json]
foreman finding list <project-id> [--state STATE ...] [--severity S ...] \
    [--query TEXT] [--limit N] [--offset N] [--json]
foreman finding show <finding> [--project P] [--json]   # with its sightings
foreman finding accept <finding>... [--title T] [--label NAME ...]
foreman finding decline <finding> --reason TEXT
foreman finding duplicate <finding> --of <finding>
foreman finding severity <finding> S1..S4
foreman finding undo <finding>       # the task it was accepted into is left alone
foreman finding collect <task>       # retry collecting a merged task's review findings
foreman finding escape <finding> [--introduced-by TASK] [--missed-by WHO] \
    [--missing-check TEXT] [--clear FIELD ...]   # what let a defect through
foreman finding check <finding> (--path P --task TASK | --note TEXT | --clear)
foreman finding escapes <project-id>   # the escape log, open first
foreman finding reviews <project-id> <task>   # every finding of every review of a task
```

`accept` always makes one new accepted `fix` task in the backlog for all the
findings named, with their criteria; all or none. Findings are never attached
to an existing task (ADR-0045 rule 1): there is no `--task`, and naming a task
is refused on every surface. A title is one line (line breaks become spaces).
A finding links a task by its key, and any merge of that task after the
acceptance fixes it.

In the dashboard, the Backlog page has two tabs: **Tasks**
(`/dashboard/projects/<id>/backlog`), with the work agents filed to accept and the
accepted work to plan into a sprint, and **Findings**
(`/dashboard/projects/<id>/findings`). What is picked in either opens beside the
list, on a phone as a page of its own; the address says which
(`?task=<key>`, `?finding=<key>`), so it can be linked and the back button closes it.
Findings shows what waits to be decided, S1 and S2 first, one line for each; the
filters are search, state (To decide, All states or one), severity and `Only escapes`. The
opened finding has its detail, evidence, sightings, duplicates and escape state,
and what a person does with it: accept, decline, correct its severity, mark it a
duplicate, set its escape, record its check, undo the decision. Several findings
picked in the list are accepted into one new fix task. **Needs
you** shows one line per project counting undecided S1 and S2 findings and links
straight to the tab filtered to them (S3 and S4 never appear in Needs you);
each task's **Overview** details list findings fixed by and reported on it.

#### Escapes: recording, closing and reading them

An **escape** is a defect that got past the checks (ADR-0045 section 5). A
person says which task let it in (`--introduced-by`, a task of the same
project, by id or key; the key is stored), which of six things should have
caught it first (`--missed-by`: `criteria` the criteria or the plan, `tests`,
`review`, `caught_by_review` a review already caught it in a finding that did not
stop the merge, `person` a person's gate, `no_check` nothing of that kind exists
yet)
and the check to add (`--missing-check`, one line, as a title is). Set them on
`foreman finding add`, or later with `foreman finding escape FOR-F12 ...`
(`--clear missed_by` empties a field). Only a person sets them.

Whether the finding **is** an escape is worked out, never stored: some
recorded merge of `introduced_by` is earlier than the report (a task that
merged, had the defect reported and merged again is one; merges are kept after
retention and after the task is deleted), and the finding was not collected
from that task's own review (its source and any review sighting of it — including
through duplicate findings — are read). Setting `introduced_by` on a finding
that is not an escape is allowed;
every surface says why it is not one ("no recorded merge", "reported before
any merge", "came from its own review"). While that task's review findings
are still waiting to be collected, or failed to be (`foreman finding collect`
retries), Foreman cannot tell whether its review knew of the finding and says
so instead of counting it. Setting `introduced_by` (on `finding add` or `finding
escape`) shows every finding of all
that task's reviews (approved, denied and steered, every severity): a review
that caught the problem in a deny is not collected, and wording differs, so
you decide by reading them (`foreman finding reviews <project> <task>` shows
them again, and says when older reviews were pruned by retention). Declined
findings and duplicates are never counted.

Accepting an escape makes its missing check a criterion of the new fix task.
A finding that becomes an escape after it was accepted does not change its
task's criteria: `finding escape` says so when you set it on an accepted
finding.

Record the check as added, one of two ways (`foreman finding check`):

- **verified**: `--path tests/test_x.py --task FOR-40`. Foreman requires that
  a recorded merge of that task strictly after the finding was reported added or
  modified the path, and that the path
  is a file on the default branch now. It judges from git (the default
  branch's commit before the merge against the merge's commit), not from the
  merge event's list of files, which may be cut off. It refuses, saying which
  failed: the task has no recorded merge, the merge did not touch the path,
  the path is gone from the default branch, a merge has no commit or none
  before it (`target_before` is empty when git failed to read it), git no
  longer has the commits, or git cannot answer. It never guesses. Any merge of
  the named task may verify it, also after the task was deleted.
- **a person's word**: `--note "what was added and where"`, required, for a
  check outside the repository (a role kept in the database, a CI setting).
  It is shown everywhere as "a person's word, not verified".

`--clear` takes a recorded check back.

An escape is **closed** only when its finding is fixed (or closed by hand) and
its check is recorded as added. The rule is worked out, so a fix task that is
cancelled makes it open again. `foreman finding escapes <project>` lists them,
open first, with what each waits for (the fix, the check, or both), then the
findings that name a task but are not escapes, with why. `foreman outcomes`
(and `GET /projects/{id}/outcomes`, key `escapes`) adds the numbers: escapes
open and closed, by `missed_by`, by the role that built the task and the one
that reviewed it (kept when the task was named, so a deleted task still
counts), and as a share of merged tasks; a project with none says
`Escapes: none recorded`. A cause that repeats is the reason to add a rule to
`AGENTS.md`; a person adds it.

Agents report findings as they work with `signal.finding` (title, severity,
detail, evidence, an optional path), which every shipped role may send: a
defect in the task's own change is fixed by the developer or put in the
reviewer's verdict; a defect elsewhere is reported, and is neither fixed in
the task nor a reason to send it back. Text fields are limited (title 300,
path 500, detail and evidence 20,000 characters): past a limit the signal is
recorded as `signal.invalid` naming the field and the limit, and the step goes
on. A path is stored relative to the repository, whichever checkout it came
from; a path outside it is kept in the detail. The same signal from the same
task and step seen again is one finding.

Where the project has notes on (`notes`, §16), a role that may send `note`
writes notes for whoever works next (§ Notes above):
`{"type": "note", "text": "When ..., do ...", "about": "project|worker|backend|resource:<name>", "until": "YYYY-MM-DD"}`.
`worker` is the worker the step runs on (refused when it runs on none),
`backend` the run's backend, `resource:<name>` the project's resource of
that name, else the server's the project names, else the step's worker's;
`worker:<name>` and `backend:<name>` name one. A finding's signal may carry
a `note` ("until this is fixed, ..."): a note about the project, tied to
that finding. `{"type": "note_wrong", "note": "<key>", "reason": "..."}`
reports a note of the project (or kept for it) wrong: it is hidden from
steps and waits for a person. With notes off each of the three is refused
as a malformed signal is (`signal.invalid`, "notes are off") and nothing is
written: a finding that carries a note is refused whole. A role whose
`[signals] allowed` does not name `note` may send neither a note nor a
finding with one. Shipped roles that list no signals (the developer, the
planner) may; the reviewers, which name theirs, may not.

An agent reports a resource it made outside its working copy (a database, a
bucket, a service account, a container) with
`{"type": "resource", "name": "...", "where": "...", "remove_how": "...", "secret_ref": "env:NAME"}`;
`secret_ref` is optional. It is recorded at the project as reported and not
yet confirmed: an owner confirms, corrects or removes the record at the
terminal, and until then no step may name it in `needs`
(`docs/guide/resources.md`). A report that is malformed or holds a secret is
`signal.invalid`, and one whose name is in use `signal.rejected`, each with
the reason; the step goes on. The shipped roles that list no signals may send
it; the reviewers may not.

When a task merges, the S3 and S4 findings of its reviews become findings,
once per task (ADR-0045 section 2): for each review step, its last approving
verdict that Foreman accepted, from before the merge. A later deny, steer or
escalation does not cancel it, and nothing asks whether the work changed
afterwards (an outdated finding costs one decline; a dropped one is lost).
A verdict Foreman refused and asked again about (an approval of a diff it had
not read) never counts. An S1 or S2 in a deny that a custom workflow overrules
is not collected; the shipped workflows send those back. Each finding names
the commit its review read (`finding show` says "Reviewed commit"). Every item
is collected: one with no line that shows is titled "A review finding with no
title", a title loses all its leading bullets and numbers, text past a limit
is cut with a note, and half of a surrogate pair is replaced as it comes in,
also in the agent's final message. The merge leaves a waiting row in
`review_collections`; the findings, the mark and the Activity line are one
transaction, so a kill in between is collected at the next engine start
(before retention runs) and nothing is collected twice. A merge with nothing
to collect adds no line. A task with any earlier merge (also one from before
the upgrade) is not collected again, and a task marked done by hand collects
nothing.

Collecting never fails the merge step or a start: an error is recorded on the
row with an Activity line saying how to retry, and one task's error never
stops another's. Until it is collected, retention keeps the task's runs. A
person retries a failed or waiting collecting with `foreman finding collect
<task>` or `POST /api/v1/projects/{id}/findings/collect` (`{"task": ...,
"requested_by": ...}`); nobody else may, who did it is recorded, and a
collected one is refused. The line that says a collecting failed gives the
command, with `--project`; a retry that fails answers with its reason.


`foreman task answer <task> --option <n> | --text <words>` answers the question
an agent asked ([Asking a person](#asking-a-person-the-ask-outcome)). `task
unblock` refuses a task parked at a human gate (use `foreman approve` or
`foreman deny` for those) or waiting for an answer, and clears the engine's dead letters — see
[Dead-letter kinds](#dead-letter-kinds). Unblocking resets the step visit
counts and starts the workflow over, except for a task a step's own cap
blocked ([Capping a step](#capping-a-step-max_visits)): that one resumes at the
capped step, its counts kept, and `--reset-visits` (or `reset_visits` in the
API) starts every count over. A step that ended for a reason that was not its
work (a lost worker, tests that could not run, a merge refused by a dirty
worktree) also resumes at that step, counts kept
([Dead-letter kinds](#dead-letter-kinds)).

`--depends-on` ids are validated to exist in the same project. Only a `done`
dependency releases the task; if a dependency is **cancelled**, the engine blocks
the dependent task ("Dependency cancelled: …", attention trigger
`dependency_cancelled`) for a person to re-plan, unblock, or cancel it. A task
with a running agent step cannot be cancelled while an engine is resident:
stop it first with `foreman engine stop-task`. `task override`
step ids are validated against the task's workflow, and its policy flags are
validated against the policy matrix (section 14). `task accept` moves work out
of `triage`, the status filed work waits in until a person takes it; `task
cancel` works from `triage` too. Example:

```bash
foreman task override task-123 --step develop=MiniMax-M2 --ladder-start claude-opus-5-5
foreman task override task-123 --gate merge_approval=human --notification all
foreman task override task-123 --triage ""      # drop just that override
```

### Execution

```bash
foreman run <project-id> [--task TASK_ID] [--json-logs] [--db DB]
foreman serve <project-id> [--poll-seconds N] [--once] [--check] [--db DB]
```

### Output for other programs, and errors

Every read command takes `--json` and prints one JSON document instead of
text: `projects`, `project`, `status`, `board`, `cost`, `outcomes`,
`history`, `transcript`, `sprint list`, `task list`, `task show`, `task timeline`,
`backlog list`, `note list`, `note show`, `ci show`, `proposal list`, `proposal show`, `worktree list`,
`token list`, `user list`, `member list`, `notify list`, `notify deliveries`, `engine status`,
`roles`,
`workflows`, `role list`, `role show`, `workflow list`, `workflow show` and
`db version`. The text and the document come from the same read, the one
the dashboard's API uses where there is one, so they never disagree.
`foreman watch` is a live tail and has no single document.

A command that fails prints one line starting `foreman:` and exits 1. An
error that is a bug in Foreman exits 70 and says so; set `FOREMAN_DEBUG=1`
to get the traceback. An interrupted command exits 130.

### Steering a resident engine

```bash
foreman engine status <project-id> [--limit N]      # who holds it, and recent commands
foreman engine pause <project-id> [--by WHO]        # stop taking new work
foreman engine resume <project-id> [--by WHO]       # start again
foreman engine shutdown <project-id> [--by WHO]     # stop and release the lock
foreman engine run-task <project-id> <task-id>      # run this task next
foreman engine retry <project-id> [--backend NAME] [--by WHO]  # try a spent backend's steps again now
foreman engine stop-task <project-id> <task-id>     # stop it and block it
```

Each verb queues a row in `engine_commands` and prints the command id; `--by`
defaults to the OS user name. A pause stays in force until a `resume`: an
engine restarted while the project is paused starts paused. A `run-task`
command is `acknowledged` while it waits and `completed` once its task has
run. A one-shot `foreman run` also answers these commands while it works; it
stops for `pause`, `shutdown` and `stop-task` and refuses `run-task`. See
[§23 Talking to the resident engine](#23-talking-to-the-resident-engine).

### Human gates & waivers

```bash
foreman approve <task-id> [--note NOTE]
foreman deny <task-id> [--note NOTE]
foreman task move <task-id> --to STEP --reason "..." [--pass-over CHECK ...]  # a person's override
foreman waive-merge <task-id> --project P --type CHECK --reason "..."  # pass over one check, in place
foreman revoke-waiver <waiver-id>
```

### Worktrees

```bash
foreman worktree list <project-id>    # the trees Foreman owns, and whose they are
foreman worktree prune <project-id>   # drop trees of done/cancelled tasks + dangling ones
                                      # (only git worktrees of this repo; other
                                      # directories under the root are kept)
```

Every task runs in its own git worktree; see [§24 Worktrees](#24-worktrees).

### People

```bash
foreman user add <login> --name "NAME" [--administrator]   # print the one-time link that sets the password
foreman user list                                          # administrator, disabled, no password yet
foreman user reset <login>                                 # end their sessions, print a new link
foreman user disable <login>                               # no sign-in; records keep the name
foreman user enable <login>
foreman user administrator <login> [--remove]
foreman member list <project>                              # a project's owners and members
foreman member add <project> <login> [--owner]             # a member unless --owner
foreman member role <project> <login> owner|member
foreman member remove <project> <login>                    # the only owner stays
foreman task responsible <task> <login>|--nobody           # who is responsible; nobody is the owners
foreman login [--server URL] [--name NAME]                 # sign the command line in: approve a code in the browser
foreman whoami
foreman logout
foreman worker add <name> [--label L]... [--project P]... [--resource NAME=N]...  # on the server: print the worker's one-time token
foreman worker list
foreman worker change <name> [--resource NAME=N]... [--drop-resource NAME]...  # on the server: a worker's resources
foreman worker revoke <name>                               # its step is lost and its resources removed
foreman worker enrol --server URL --token TOKEN [--shared-disk]  # on the worker's machine
foreman worker run [--once]                                # on the worker's machine: take steps and run them
foreman worker setup [--check] [--yes]                     # on the worker: install git and the sandbox's programs
foreman worker pass-env [NAME...] [--remove NAME]         # on the worker: variables of the machine given to every step
foreman worker allow-unsandboxed [--off]                   # on the worker: a sandboxed step may run without a sandbox here, if the project allows it too
foreman worker stop                                        # on the worker: end the running step and take no more, also after a restart
foreman worker resume                                      # on the worker: take steps again
foreman worker status                                      # on the worker: enrolled, stopped, starts at login
foreman worker install [--no-stop-key]                     # on the worker: start it at login (opt-in); Windows adds a stop key
foreman worker uninstall
foreman worker forget
foreman gateway status                                     # on the server: which model keys it holds
foreman gateway set-key anthropic [--url URL]              # keep a model key on the server (read from standard input)
foreman gateway remove-key anthropic
foreman gateway usage [<project>]                          # tokens the gateway counted, by task (or sprint) and model
foreman resource add <name> [--project P | --worker W] [--holders N | --manager NAME] [--description D] [--where W] [--secret-ref env:NAME] [--made-by-task KEY] [--remove-how TEXT]
foreman resource change <name> [--project P | --worker W] [--made-by-task KEY | --made-by-me] [--where W] [--secret-ref env:NAME] [--remove-how TEXT]  # correct its record
foreman resource confirm <name> --project P                # a resource an agent reported it made is right as recorded
foreman resource list [--server | --project P | --worker W] [--json]  # with their number and who holds them
foreman resource show <name> [--project P | --worker W] [--json]
foreman resource remove <name> [--project P | --worker W]  # a project cannot remove the server's
foreman resource use <name> --project P [--off]            # a project names a server's resource it may use
foreman resource hold <name> [--wait-seconds S] [--limit-seconds S] -- <command>  # inside a step: hold it for one command
foreman resource max-parallel-steps <backend> [N | unlimited]  # how many of a backend's steps run at once on this server (host-level)
```

A resource is what tasks share and a project has a fixed amount of: a test
environment, a device, a licence, a GPU, a cluster
(`docs/guide/resources.md`). It lives at the server (the default; host-level,
changed only at the server's terminal), at a project, or at a worker's
machine, and says who decides its use: nobody (recorded only), Foreman
(`--holders N` at once) or a manager outside (`--manager`). A secret is
recorded only as a reference (`--secret-ref env:NAME`). It also says which
task or person made it and how to remove it, which Foreman shows and never
runs. A workflow step
holds what it names in `needs` while it runs (section 8, [A step's
resources](#a-steps-resources-needs)); `foreman board` and `foreman task show`
say what a waiting step waits for and who holds it. An agent holds one for
a single command with `foreman resource hold` ([A command's
hold](#a-commands-hold-foreman-resource-hold)).

`foreman resource max-parallel-steps claude_code 2` lets at most two Claude
Code steps run at once on this server, over every project (ADR-0051 decision
6); without a number it says the cap in force, and `unlimited` (the default)
lifts it. The cap is the server's resource `steps.claude_code`, which every
agent step of that backend takes with its other resources: a step over it
waits at its step, keeping its place, and `foreman board` says
`waits_for_resources=steps.claude_code (Claude Code runs 2 steps at once
here; held by FOR-40, FOR-41)`. Built-in steps and the other backend's steps
do not take it. Host-level: set only at the server's terminal.

A worker runs agents' steps for the server on its own machine
(`docs/guide/workers.md`). It keeps its own clones and checkouts: the
repository travels to it and back as git bundles, and only the server talks
to the forge. A worker on the server's own machine can be enrolled with
`--shared-disk` to work in the server's checkouts. With a model key kept on the server
(`foreman gateway set-key`), a worker's agent reaches its model through the
server and the worker's machine holds no key.

Signed in (`foreman login`), every command acts as that person and is held to
their role. The commands that read and change a project's work, `foreman user`
and `foreman member` among them, then go through the server's API and run from
any machine with no database address; so do they for a script with
`FOREMAN_TOKEN` and `FOREMAN_SERVER`. The server's own commands (`db`, `run`,
`serve`, `dashboard`, `service`, `init`, `changelog`, `copies`, and changes to
resources) need its machine and its database address: [Where a command
runs](#where-a-command-runs) lists both. With no sign-in, a command on the
server's machine works on its database and acts as the server, which is how the
first administrator is added (`docs/guide/signing-in.md`).

### API tokens

```bash
foreman token create <project-id> --name NAME   # print the secret once
foreman token create <project-id> --name NAME --scope intake
foreman token create <project-id> --name NAME --responsible LOGIN   # what it files is that person's
foreman token list <project-id>                 # id, name, scopes, last use
foreman token revoke <project-id> <token-id>    # stop it authenticating
```

The credential other systems use to file work; see [§25 Intake API](#25-intake-api).

### Monitoring

```bash
foreman board [<project-id>]          # terminal task board
foreman watch <project-id>            # tail active sprint (live)
foreman watch --sprint <sprint-id>    # tail one sprint
foreman watch --run <run-id>          # tail one run
foreman cost <project-id>             # cost / token totals, with the input / output /
                                      # cache-read / cache-write split when runs report it
foreman outcomes <project-id>         # how well the agents do: first-time passes,
                                      # send-backs by cause, a person's part, cost
                                      # per merged task, by role and model, and
                                      # escapes (what let a defect through)
foreman history <task-id>             # run + event history for a task
foreman transcript <run-id>           # full persisted transcript for one run
```

### Introspection & DB

```bash
foreman roles                         # list shipped roles
foreman workflows                     # list shipped workflows
foreman role list <project>            # the roles a project runs with, and where each comes from
foreman role show <project> <id>       # one role as TOML
foreman role set <project> --file F    # save a role for the project (its id is in the file)
foreman role reset <project> <id>      # back to the shipped role
foreman workflow list|show|set|reset   # the same for workflows (ADR-0024)
foreman role list --workspace          # the workspace's defaults: every project without its own version runs with them
foreman role show --workspace <id>     # (also set --file F, reset <id>; the same four for `foreman workflow`)
foreman db setup --container          # Foreman's own Postgres, set up and migrated
foreman db setup --existing           # an existing Postgres (address on standard input)
foreman db start                      # start Foreman's own Postgres container
foreman db migrate-to-postgres --container   # move an install from before, with a SQLite .foreman.db, into Postgres
foreman db version                    # current schema version
foreman db migrate                    # apply pending migrations
foreman dashboard                     # start the web dashboard
foreman service install [PROJECT...] [--start | --restart | --print]   # the dashboard and an engine per project as systemd user units (Linux; 6.2)
```

### 6.1 `foreman serve`: the resident engine

```bash
foreman serve <project-id> [--poll-seconds N] [--once] [--check] [--db DB]
```

`foreman run` exits the moment no runnable task is left. `foreman serve` keeps
the same engine resident: it runs a pass, and when the pass has nothing to do it
sleeps until either another process writes to the database or `--poll-seconds`
(default 5) elapses, then runs another pass. Work queued by the CLI, by the
dashboard, or by another machine sharing the database is picked up without
anyone pressing Run.

A stored role or workflow that cannot be used does not end it: it starts
nothing for the project, says which one and why (once as a notice, and as
`Held:` in `foreman engine status`), and goes on once the definition is
corrected (`foreman role show` and `set`, or the settings page). `foreman run`
and `serve --once` then end with exit status 1 and the stop reason
`unusable_definitions`.

**One engine per project.** Before it touches a task, `serve` takes a lease with
`resource_type="engine"` on the project id, and holds it for the whole session.
`foreman run` takes the same lock. A second `serve` — or a `run` — exits
non-zero with a message naming the holder:

```
Another Foreman engine is already running project 'foreman' (lock holder
5e29e543-…, lease expires 2026-09-04T11:54:36Z). Stop it, or wait for its lease
to expire, before starting another.
```

The lock is renewed every 20 seconds from a timer thread on its own database
connection, so a silent agent never costs the engine its project. It is released
on every exit path: a normal stop, `--once`, SIGTERM/SIGINT, and an unhandled
error. After a `kill -9` the project is free again once the 120-second lease
expires. See [ADR-0011](adr/ADR-0011-resident-engine-and-project-lock.md).

**A failed task does not stop the service.** If running a task raises, that task
is marked `blocked` with the error as its `blocked_reason`, an
`engine.attention_needed` event is raised for the supervision digest, and the
engine continues after a backoff — 5 s, doubling per consecutive failure, capped
at 5 minutes, reset after a clean pass. Errors that are not task-scoped (an
unknown project, an invalid `task_selection_mode`) still end the service.

**It restarts itself when Foreman's code changes.** An engine that runs from a
git checkout keeps the code, roles and workflows it started with. When the
checkout moves to a commit that changes the `foreman/` package, the engine lets
the running tasks end, releases the project and starts again in the same
process (`serve.new_code`). Meanwhile a project with several places starts
nothing more, though a place is free: the board, the sprint's page and the
task's page say so and name the tasks it waits for. It first asks the new code whether it would start,
with `foreman serve <project-id> --check`, which checks the database's layout
and the project's roles and workflows and starts nothing. While the answer is
no (`foreman db migrate` has not been run, or the code is broken), the engine
goes on with the code it has, asks again each minute, and raises one
`new_code_refused` attention turn with the reason (`serve.new_code_refused`).
The dashboard does not restart itself. See
[the ADR](adr/ADR-0058-an-engine-runs-one-version.md).

**Structured logs, no printing.** `serve` writes nothing to stdout. Every
lifecycle event goes to stderr as one JSON object per line, and so does every
event the engine persists, so the process log alone tells the story of a run:

```json
{"ts":"2026-09-04T11:52:36.931Z","level":"INFO","event":"serve.lock_acquired","project_id":"foreman","holder_id":"5e29e543-…","lease_id":"lease-087fc41d0f20"}
{"ts":"2026-09-04T11:52:36.932Z","level":"INFO","event":"serve.pass_completed","project_id":"foreman","blocked_task_ids":[],"executed_task_ids":["task-12"],"stop_reason":"idle"}
{"ts":"2026-09-04T11:52:36.932Z","level":"INFO","event":"serve.idle","project_id":"foreman","stop_reason":"idle"}
```

Lifecycle events: `serve.started`, `serve.lock_acquired`, `serve.lock_busy`,
`serve.pass_completed`, `serve.idle`, `serve.paused`, `serve.quota_exhausted`,
`serve.quota_wait_over`, `serve.quota_wait_lifted`,
`serve.task_failed`, `serve.task_lease_lost`, `serve.lock_lost`,
`serve.stopping`, `serve.stopped`, `serve.lock_released`, and the command
lifecycle (`serve.command_acknowledged`, `serve.command_completed`,
`serve.command_rejected`, `serve.command_interrupting`). A refused start logs
`serve.lock_busy` (with the holder and the lease expiry) at ERROR before it
exits, so a supervisor reading only the log can tell a refusal from a crash.
`serve.idle` and `serve.paused` are narrated once at INFO and then repeated at
DEBUG, so a service that is idle or paused all day does not fill its own log.
`foreman run` can opt into the same format with `--json-logs`.

Mirrored engine events are levelled by family: `engine.*`, `workflow.*`,
`gate.*`, `signal.*`, and the agent step lifecycle (`agent.started`,
`agent.session`, `agent.message`, `agent.command`, `agent.file_change`,
`agent.completed`, `agent.error`, `agent.infra_error`, `agent.killed`,
`agent.rate_limit`) are **INFO**; the per-token, per-tool-call firehose
(`agent.raw_output`, `agent.prompt`, `agent.tool_use`, `agent.tool_result`,
`agent.cost_update`, `agent.tick`) is **DEBUG**, so a resident engine's own
lifecycle is not buried in agent chatter. Every event is still persisted in
full either way; the mapping lives in `foreman.history.logs.event_log_level`.

`--once` runs exactly one pass and exits, for cron-style deployment and for
tests. Retention pruning and crash recovery run at startup and after any pass
that executed work — never on an idle wake, so an idle engine does nothing
between wakes but re-read `store.data_version()`.

Exit codes: `0` on a clean stop (including SIGTERM), `1` when the lock is
refused, when it is lost to another engine, or on a project-level error.

---


### 6.2 Keeping the engines and the dashboard running (systemd, Linux only)

`foreman service install [PROJECT...]` writes two systemd **user** units into
`~/.config/systemd/user`: `foreman-dashboard.service` (`foreman dashboard`)
and the template `foreman-engine@.service`, one instance per project
(`foreman-engine@<project>.service`, `foreman serve <project>`). It then
prints the `systemctl --user` steps that enable and start them and keep them
running without a login (`daemon-reload`, `enable --now`, `loginctl
enable-linger`); `--start` runs them instead, `--print` shows the units and
writes nothing. Run again, it never restarts a running unit by itself (that
would end an engine's running step): it names the running units that still run
a changed file's old text and the `systemctl --user restart` for each, and
`--restart` restarts exactly those. systemd is Linux's: elsewhere the command says so and does
nothing. The full guide: `docs/guide/running-the-server-as-services.md`.

```bash
./venv/bin/foreman service install foreman --host 0.0.0.0 --port 8080
./venv/bin/foreman service install foreman --start      # the same, and run the steps
systemctl --user status foreman-dashboard.service foreman-engine@foreman.service
journalctl --user -u foreman-engine@foreman.service -f
```

Both units log to the journal, read the server's environment file
`~/.config/foreman/server.env` (`KEY=VALUE` lines, written empty and `0600`
when missing; `--env-file` names another), and are given a fixed `PATH`: the
program's own directory, `~/.local/bin` and the system's, not your shell's.
An agent program (`claude`, `codex`) elsewhere needs a `PATH=` line in
`server.env`; the command says so when it sees one. Both start again after
any exit, a crash or a SIGKILL included, sixty seconds later, with no limit:
a database that is down for an hour leaves no unit failed, and each is back
within a minute of it. Meanwhile the dashboard says "no worker" with Restart,
`systemctl --user status` shows `activating (auto-restart)` and `journalctl`
the message. A database whose schema is not this Foreman's (older: run `foreman
db migrate`; newer: upgrade Foreman) is not retried at all: `foreman serve`
and `foreman dashboard` exit with status 78 and the units name it in
`RestartPreventExitStatus=78`, so systemd leaves them stopped. The engine
also writes the reason to its log, `.foreman/serve.log`. An engine exits with
the same status on a copy of the database (a review's, or a preview's), which it
never runs on; the journal alone says so.

`systemctl --user stop foreman-engine@<project>.service` ends the running
step as `foreman engine shutdown` does: systemd sends SIGTERM to `foreman
serve` alone (`KillMode=mixed`), which ends its agents, settles the run as
killed with the task resumable, releases the engine lock and exits. `foreman
engine shutdown` exits 0, so under the unit the engine starts again: ending
an engine holds nothing (ADR-0043). An engine started again takes over the
project's engine lock when the dead one's lease has expired (up to two
minutes after a SIGKILL; the starts before that fail and are retried) and
carries on the task it was on, as after any engine restart.

Units installed by hand from `deploy/systemd/` before this command were named
`foreman-worker@<project>.service`; the command names that file when it finds
it. Disable its instances and remove it, or two engines contend for one
project. Run `foreman db migrate` before starting after an update (section
20). To remove: `systemctl --user disable --now <unit>` and delete the file.

A killed worker leaves no agent behind: each agent has a small guard process
that, when the worker's end of a pipe closes, kills the agent's process group
and every process it saw below the agent. Claude Code runs each tool command in
a session of its own, outside the group, so the guard looks at the agent's
process tree every two seconds; a tool started in the last two seconds before
the worker died can be missed. Under the systemd unit, systemd ends everything
left in the unit's control group as well.

## 7. Roles

A role is a declarative TOML file describing one agent identity. Shipped roles:

| Role | Model (default) | Session | Purpose |
|---|---|---|---|
| `developer` | project default | persistent | Implement the change on the task branch. |
| `planner` | project default | ephemeral | Write a task's criteria and checks before the developer starts (in `development_planned`; see [Planning a task first](#planning-a-task-first)). |
| `code_reviewer` | project default | ephemeral | Agentic review in a sandbox: reads the change and runs its tests (see [What a code review does](#what-a-code-review-does)). |
| `security_reviewer` | `claude-sonnet-5-5` | ephemeral | Security-focused review (in `development_secure`). |
| `triage_reviewer` | `claude-haiku-5-5` | ephemeral | Cheap payload-only triage; can `ESCALATE`. |
| `frontier_reviewer` | `claude-opus-5-5` | ephemeral | Tool-less frontier adjudication of a curated diff. |

### Role TOML anatomy

```toml
id = "developer"
name = "Developer"

[agent]
backend = "claude_code"            # or "codex", or "agy"
model = "claude-sonnet-4-6"        # "" → project default_model
session_persistence = true         # reuse --resume session across runs
permission_mode = "bypassPermissions"
# Optional: models to move up after failures of the step's own work (see §9):
model_ladder = ["claude-sonnet-5-5", "claude-opus-5-5"]
escalate_after = 2                 # failures on one model before the next
# Optional: what the role may change on the task's branch (see "Write scope"):
write_scope = "all"                # "none", "all", or ["docs/**", "*.md"]

# What the agent can use (ADR-0023). A non-empty `allowed` is its whole tool
# set; `disallowed` is taken away on top. Both empty: every tool.
[agent.tools]
allowed = []                       # e.g. ["Read", "Grep", "Glob"] for a reviewer
disallowed = []

# Optional per-endpoint environment (see §9):
[agent.env]
ANTHROPIC_BASE_URL = "https://api.example.io/anthropic"
ANTHROPIC_AUTH_TOKEN = "env:EXAMPLE_API_KEY"
CLAUDE_CONFIG_DIR = "env:EXAMPLE_CONFIG_DIR?~/.foreman/claude-example"

[completion]
# How the engine interprets this role's final message.
[completion.output]
extract_decision = true            # decision role: parse APPROVE/DENY/STEER/ESCALATE
approve_needs_reading = true       # an approval of a cut diff with no file opened is sent back once, then stops the task
approve_needs = "checked"          # a reviewer's approval needs: "checked" (default), "ran" or "stated"
approve_needs_tests = true         # an approval lists the test commands the review ran (its verdict's `tests`)

[prompt]
template = """..."""                # supports {task_title}, {acceptance_criteria},
                                    # {completion_evidence}, {completion_diff}, …
```

`{environment_rules}` is filled from the repository's `AGENTS.md`: when it names
a virtual environment (`./venv`, `.venv`), the value is a bullet forbidding the
system `python`, `python3` and `pip` and naming that environment's binaries;
otherwise it is empty. Put it alone on a line; an empty value removes the line.
A role without it renders as before.

**How a reviewer checked each criterion.** A role whose record is a
`review_verdict` lists, for each acceptance criterion, its `status`
(`verified`, `not_verified`, `judgement`) and `evidence`, and three fields of
its basis:

| Field | Type | What it says |
|---|---|---|
| `ran` | list of text | The commands it ran for the criterion, exactly as it ran them. |
| `read` | list of text | The files, or parts of the diff, it read for it. |
| `from_report` | true or false | True when it relied on the developer's report or the test step's output. |

Foreman checks what it can: each command under `ran` is looked for among the
commands it recorded during that review run (the `agent.command` events). A
command that was not run makes the verdict disagree with its outcome, with the
reason ("criterion 2 cites `pytest tests/test_x.py`, which the review did not
run"), and the step is replayed once like any verdict that disagrees. A replay
that resumes the review's session is checked against the whole session. A
cited command counts only when it ran as a whole command, program and
arguments word for word (option flags may differ; a `cd` before it, a pipe
after it and a shell wrapper do not matter): running one test file is not
running the suite. `read` is the reviewer's word.

`approve_needs` in `[completion.output]` says what an approval needs of each
criterion marked `verified`:

- `checked` (the default): a command it ran, a file it read, or the criterion
  marked `judgement` with its reason in `evidence`. A criterion whose only
  basis is `from_report` is not verified.
- `ran`: a command it ran, or `judgement` with its reason.
- `stated`: the reviewer's word, as before.

The reviewer's prompt says its own role's rule. A role that cannot run a
command (no tools, or no Bash) cannot ask for `ran`: the role is refused when
it loads. A reviewer role written before criteria had a basis (its record
declares no `ran`) is taken on its word.

It is a property of the role, set where models are: the workspace's role is
every project's default and a project's own role overrides it (ADR-0024), in
the role's TOML or in Settings › Roles, "An approval needs", shown only for a
role whose record is a `review_verdict`. There is no separate project setting
and no rule per task type. The task page shows each criterion's basis in the
review step's details, the commands as code, and marks the ones Foreman saw
run.

### What a code review does

The shipped `code_reviewer` builds and runs what it reviews (FOR-221,
`docs/adr/ADR-0052-code-reviewer-runs-the-tests.md`):

1. It runs in its sandbox, a throwaway clone of the branch head (see
   [The review sandbox](#the-review-sandbox)), on the project's
   `default_model`, with up to 30 minutes and 15 USD (the role's
   `timeout_minutes` and `max_cost_usd`; a project's own limits win).
2. It reads the change: the diff in its prompt, and the changed files in full
   when the diff was cut.
3. It runs tests of its own. When the completion evidence says the tests
   passed at the branch head, the engine has run the project's `test_command`
   on that commit and the result is a fact: the reviewer does not run the
   whole command again. It runs what the engine has not: the test files the
   change adds or changes, the tests of a module it doubts, and a fix's new
   test against the code without the fix. When the evidence shows no test run
   at the branch head, it runs the tests that cover the change, or the
   `test_command` exactly as written when it cannot tell which
   (`docs/adr/ADR-0054-a-test-result-is-established-once.md`).
4. It checks each acceptance criterion and returns its verdict: each
   criterion's status and basis, the findings with their severities, and
   `tests`, each test command it ran with its result:

   | Field | Type | What it says |
   |---|---|---|
   | `tests[].command` | text | The command, exactly as it ran it. |
   | `tests[].result` | choice | `passed`, `failed` (a failure or an error), or `could_not_run`: the command ran and the tests could not. |
   | `tests[].detail` | text | How many passed or failed; for `could_not_run`, what stopped the tests. |

Foreman checks the verdict before it is taken. With `approve_needs_tests =
true` (the shipped `code_reviewer`), an APPROVE that lists no test command
is refused ("the reviewer returned APPROVE without running the tests that
cover the change"); for any decision, a command listed under `tests` that the
review did not run is refused, as a command under `ran` is. An APPROVE also
needs at least one entry that is a test run that passed ("the reviewer
returned APPROVE with no test run that passed under `tests`", FOR-239):

- its command runs tests: the project's `test_command`, that command with
  paths or selectors added, the project's own test program (the script or the
  Python module `test_command` starts, `python -m tests.run`, or `node --test`)
  with fewer or other options or with chosen tests, or a recognised test
  runner (pytest, `python -m pytest`, unittest,
  `npm|pnpm|yarn test`, vitest, jest, `dotnet test`, `cargo test`, `go test`,
  `mvn|gradle test`, ctest, `make test|check`, tox, nox). `ls`, a grep or a
  build is not a test run. A project that tests with anything else names it
  in `test_command`. A refusal says what differs from the project's command
  ("the option --suite is missing", "it starts `grep`, not ...");
- nothing on it stops the tests from running: `--collect-only`, `--co`,
  `--help`, `--version`, `--list`, `--dry-run` and the like, on the command
  listed and on the command that ran;
- its `result` is `passed`, or `could_not_run` with what stopped it in
  `detail` (tests the sandbox cannot run do not stop an approval; the person
  reading the review sees why). Entries that all say `failed` do not approve.

A retry after a refusal is checked against the commands of its own session:
the first attempt's commands count only when the retry resumed that session.

A role that cannot run a command, or whose verdict has no `tests` field with
`command`, `result` (a choice with those three values) and `detail`, cannot
set `approve_needs_tests`: the role is refused when it loads. A project's own
copy of the role written before this, without the setting, approves as
before.

The role has no model of its own (`model = ""`) on a fixed `claude_code`
backend, so it is handed the project's `default_model` unchanged. Foreman does
not know which models a backend takes: a project whose `default_model` is not
a Claude model names a Claude model in its own copy of `code_reviewer`.

**A refused review is done again once.** When a guard refuses a review (its
verdict disagrees with its decision for any of the reasons above, or it
approved a cut diff without opening a file), the review step runs again once,
with the guard's reason word for word in its prompt and leave to do the work
the reason asks (run the command it cited, run the tests, read the files).
The task page's step shows "The review was refused ... Asked to review
again", with the reason below it (the `refusal` of the
`engine.output_contract_retry` event). Refused a second time, the task blocks
for a person, with the second reason. A malformed answer (no usable record, no
decision line) is still asked for once again without more work. For a record
that is not usable, of a review or of any other step, that request says what
was wrong with it, word for word (an undeclared field, an absolute expected
path), and the task page shows the same text (the event's `refusal`, with the
reason `record_format`). A decision that cannot be read (`decision_format`) and
a question that is not usable (`question_format`) are treated the same way: the
request names the problem (two different verdicts, a verdict the role does not
declare, one option only), or says that no line of the message gives a decision.

What the first attempt read counts for the second one's approval when the
second resumed its session, as its commands do: a review sent back for a
command it cited in a shortened form, or for its record, need not open the
files again. An approval of a cut diff that neither attempt read for, or that
comes from a fresh session that read nothing, stops the task for a person.

`extract_decision = true` marks a role as a **decision role**: it receives the
completion-evidence block and the curated `{completion_diff}` payload, and its
output is parsed into a canonical reviewer decision.

---

### The output contract

The engine reads the role's contract from the agent's **final message** (the
Claude `result`, the Codex `final_answer`, or the last message otherwise).
A developer must end that message with the completion marker; a marker
mentioned earlier in the transcript does not count. A decision role must
state exactly one verdict there: `APPROVE`, `DENY: <reason>`,
`STEER: <action>`, or `ESCALATE: <why>`, optionally prefixed with
`Decision:` or `Verdict:`. Two different verdicts in one message, or a verdict
the role does not declare, are errors; the engine replays the step once with
a correction that says which it was and lists the role's own options. A verdict
a review guard refused is replayed once with the guard's reason (see
[What a code review does](#what-a-code-review-does)). A developer that ends
without the marker is asked once the same way. The replay resumes the
agent's session, so it is sent the correction alone, not the task again;
only when there is no session to resume is the first prompt sent with the
correction after it.

Role files declare the contract:

```toml
[completion]
marker = ""
outcomes = ["approve", "deny", "escalate"]   # what this role may return
review_kind = "code"                          # or "security"; used by evidence

[signals]
allowed = ["progress", "blocker", "finding"]  # reviewers may not create tasks
```

`outcomes` defaults to approve/deny/steer for decision roles and
done/blocked/error otherwise. Workflow validation checks every transition
against the declared outcomes, and completion evidence counts the latest
`code` and `security` verdicts by `review_kind`, so a new reviewer role needs
no engine change. Signals a role is not allowed to emit are recorded as
`signal.rejected` and never applied; signals inside code fences or quoted
lines are ignored, and the same signal is applied once per step.

#### What agents may file

An agent's `signal.finding`, `signal.task_created` and `signal.note` are
limited so that one step cannot flood the backlog (ADR-0045 section 4,
ADR-0053 decision 7):

- **A limit per task.** One task's agents may file `max_filings_per_task`
  (default 10) findings, tasks and notes together, counted over all the task's runs:
  a retry, a resumed session, an Unblock or a loop gets no fresh allowance,
  and a worker restart does not reset it. Past it a filing is refused: a
  `signal.rejected` event says so, the task's Activity shows it, and the step
  carries on. The count comes from what is kept for good (the tasks the
  signals filed, the findings' own events and the notes, by the task's key),
  so pruning events or deleting a filed task does not lower it. A finding
  that carries a note counts as two: the finding first, then its note, which
  alone is refused when the finding took the last place. A `note_wrong` does
  not count.
- **What does not count.** A sighting of a finding already there, a refused
  filing, a finding collected from a review at the merge, and anything a
  person or the intake API files.
- **No repeats.** A `task_created` whose title, with case, spacing and
  punctuation evened out as findings' are, repeats a task of the project that
  is filed, open, planned, in progress, blocked or declined is refused,
  and the `signal.rejected` event names the task it repeats. A title that
  repeats only a done or cancelled task is filed.
- **Resources have a count of their own.** One task's agents may report
  `max_filings_per_task` resources they made (`signal.resource`), whatever
  they filed besides, so that a thing left outside is not lost to a full count.
- **Once.** The same signal sent again (a resumed stream, a retried step)
  files nothing new, and a refused one is recorded once.

---

## 8. Workflows

A workflow is a state machine over steps. Shipped workflows:

| Workflow | Entry | Shape |
|---|---|---|
| `development` | `develop` | develop → test → review → merge_approval → merge → done |
| `development_planned` | `route` | route → (plan →) develop → test → review → merge_approval → merge → done; see [Planning a task first](#planning-a-task-first) |
| `development_secure` | `develop` | develop → test → code_review → security_review → merge_approval → merge → done |
| `development_tiered` | `develop` | develop → test → **triage** → (escalate) **frontier review** → merge_approval → merge → done |
| `sprint_default` | `tasks` | a sprint's: tasks → finish (the decision, under `sprint_completion`) → close; see [A sprint's workflow](#a-sprints-workflow) |
| `sprint_checked` | `tasks` | a sprint's: tasks → check (the tests on the default branch) → finish → close; a failure files a fix and goes back to the tasks; see [A sprint that checks its branch](#a-sprint-that-checks-its-branch-sprint_checked) |

Tests run before any review so reviewers judge with real test results in the
engine evidence, and a failing suite goes straight back to develop. Every
shipped task workflow ends in a `merge_approval` gate governed by policy (section
14). A workflow of a project's own need not merge at all: see
[A workflow without a merge step](#a-workflow-without-a-merge-step).

### A sprint's workflow

A sprint runs through a workflow too (ADR-0053 decision 1, FOR-279): one
kind of workflow, at the task and above it. Its steps are of three kinds:

- `_builtin:run_tasks` runs the sprint's tasks to their end, each through
  its own workflow, under `parallel_tasks`, their dependencies and their
  resources. The engine runs a sprint's tasks only while the sprint is at
  this step. It ends (outcome `done`) when every task of the sprint is done
  or cancelled.
- `_builtin:human_gate`, the decision to finish. With `policy =
  "sprint_completion"`, the project's `sprint_completion=auto` answers it
  (the move says `policy`, naming `sprint_completion=auto`); otherwise the
  sprint waits for a person, who is told once (`engine.sprint_ready` and a
  `sprint_resolved` attention turn), and `foreman sprint complete` is their
  answer (`approve`, with a `gate.decision` fact). A task added to (or
  reopened in) a sprint waiting there sends it back to its tasks step
  (outcome `unfinished`): the decision is about finished work.
- `_builtin:close_sprint`, what completing a sprint does: the sprint
  completed and its block lifted, its checkpoint, tag, changelog and copies
  (ADR-0036, ADR-0037, ADR-0040), recorded as `sprint.tag` and
  `sprint.commit` facts (`engine_ran`). Where the setting decided, the
  engine records `engine.sprint_completed` and starts the next planned
  sprint, or raises a `sprint_resolved` turn when there is none; after a
  person's decision the next sprint waits for a person to start it.

The shipped `sprint_default` is the tasks, then the decision to finish, then
the close; with it a sprint behaves as before. A project names its sprints'
workflow with `sprint_workflow`, and a sprint may name another. The
definition is pinned in the sprint's instance when the sprint is activated
(`foreman sprint activate`, or the engine starting the next sprint), and a
later edit of the workflow does not reach it. A sprint that was active
before this gets its instance on the engine's next pass, at the step that
matches its state: its tasks, or the decision when they are all finished.

Every move of a sprint is a transition in the ledger of moves, written by
the function that moves a task (`owner_kind` `sprint`): the start, the end
of its tasks, the decision (`step` with the person, or `policy` with the
setting), the close, and a person's cancel or reopen (`override`).

**Sound for a sprint.** A workflow with a tasks step or a close is a
sprint's: it needs no merge step, it has a close, every step is reached and
can reach the close, and its gates take `sprint_completion` or no policy.
Besides those, it may run a check (`_builtin:command`, `_builtin:run_tests`)
and create tasks (`_builtin:create_tasks`), below. An agent's step in it is
refused for now (not built, ADR-0053), as is a task's own step (a merge,
marking a task done, a route), and a step of it needs no resources (a
resource is held for a task's step). A task's workflow may contain neither
a tasks step, a close nor a creating step, and a task, a workflow rule or
the project's `workflow` cannot name a sprint's workflow.

### A sprint that checks its branch (`sprint_checked`)

Each task is tested on its own branch before it merges. What no task's test
sees is the default branch once several have merged into it: two changes
that pass alone and fail together. A sprint's workflow can check that, and
file the fix (ADR-0053 decisions 1 and 5, FOR-280).

**A check of the sprint.** A command step or a test step in a sprint's
workflow runs on the **default branch's head**, wherever the project says its
tests (`tests_run_on`, for `_builtin:run_tests`) or steps (`steps_run_on`, for
`_builtin:command`) run (FOR-309, `docs/adr/ADR-0057-sprint-step-on-a-worker.md`):

- **On the server:** in a tree of its own, a clone made for it, provisioned as
  a review's tree is (linked with `worktree_link_paths`, set up with
  `worktree_setup_command`), and removed when it ends. It never runs in the
  tree the engine merges in, nor in a task's.
- **On a worker:** in a throwaway copy of the default branch's head on a
  worker matching the project's `worker_labels` (and pinned to the worker
  whose resource the step holds, if any), removed when it ends. With no
  matching worker running, the sprint waits and says what it waits for until
  one arrives. A worker lost mid-check is retried (`max_infra_retries`) while
  the sprint keeps its step; if retries are exhausted or the worker is
  revoked, the sprint stays at its step, blocked, and unblocking runs the
  check again. A command step runs its own `command` line (never
  `test_command`), so a sprint can run a full suite where tasks run a subset.
- **Records and resources:** its run and events belong to the sprint's
  workflow instance with no task, its result is a `tests.result` or
  `command.result` fact of the sprint, and it holds any shared resources
  declared in `needs` (waiting in turn when another task or sprint holds them,
  and renewing its holds on a timer until the check ends). One that cannot run
  (no `test_command`, a tree that cannot be made, an unusable resource) blocks
  the sprint with the reason; `foreman unblock <project> --sprint <sprint>`
  runs it again.

**A step that creates tasks.** `_builtin:create_tasks` creates tasks in
its sprint, either the ones it declares or one fix from a check's failure:

```toml
[[steps]]
id = "docs"
role = "_builtin:create_tasks"
max_tasks = 2                 # required: the most it creates in one sprint

[[steps.tasks]]               # one table per task
title = "Update the guide"
type = "docs"                 # feature (the default), fix, refactor, docs, spike, chore
description = "..."
criteria = "..."
labels = ["docs"]             # labels the project names
workflow = "development"      # a task's workflow the project can use

[[steps]]
id = "fix"
role = "_builtin:create_tasks"
from_failure = "check"        # a command or test step of the workflow
max_tasks = 2
```

- The tasks are **accepted by the step** (`todo`, whatever the triage
  policy): the workflow's declaration is the decision. The move out of the
  step names them, a `tasks.created` fact lists them, and each task says
  which step of which sprint made it, from what (`foreman task show`:
  "Created by step fix (visit 1) of sprint ..., from the failure of check";
  the API's task, `created_by_step`). Their `created_by` is `foreman`.
- **A fix from a failure** is one task of type `fix` that carries the failed
  check's command, its exit code, the end of its output and the commit it
  ran on, and the merges onto the default branch since that check last
  passed in the sprint (since the sprint started, if it has not): their
  tasks' keys and commits. It does **not** say which task let the defect
  in: whoever diagnoses it says so on a finding (`introduced_by`,
  [Findings](#findings)). The step is entered only from that check's
  `failure`.
- **The cap.** `max_tasks` is required: a workflow without it is refused.
  It counts what the step created in the sprint, whatever became of those
  tasks since. When what it would create does not fit, it creates nothing
  and ends with its own outcome, `capped`; the workflow must route both
  `created` and `capped`.
- A step of a sprint's workflow with `max_visits`, entered more often than
  that since a person last decided (a gate's answer, a person's move), does
  not run: it ends `capped`, which the workflow must route.

**`sprint_checked`.** The shipped workflow that does this: the tasks; then
the project's tests (`test_command`) on the default branch's head; when
they pass, the decision to finish (under `sprint_completion`) and the
close; when they fail, a fix task from the failure and back to the tasks,
which runs only what is not finished (the fix), then the tests again. The
tests run at most three times (`max_visits = 3`) and the fixes are at most
two (`max_tasks = 2`). At either cap the sprint waits at the gate `stuck`,
for a person (no setting answers it), who either:

- sends it back to its tasks: `foreman sprint send-back <sprint>`, after
  adding or fixing what is needed; the tests' cap counts again from there
  (the fixes' cap is the sprint's, and does not); or
- finishes it: `foreman sprint complete <sprint> --pass-over check`. With
  the tests failing that is an override that passes over the check, and it
  is recorded as one: the move is `override`, names the person and the note,
  and `passed_over` names the check, its last result's fact, command, exit
  code and commit. Without `--pass-over` it is refused.

**When to choose it.** `sprint_checked` is not the default. Choose it
(`foreman config <project> --set sprint_workflow=sprint_checked`, or
`foreman sprint add --workflow sprint_checked` for one sprint) when tasks
merge in parallel or in quick succession and their combination can break
what each passed alone, or when tasks run only the tests their change touches
and leave the full suite to the sprint's check on the server or on a worker
(`tests_run_on=worker`, or a custom sprint workflow with `_builtin:command`
and `steps_run_on=worker`). Keep `sprint_default` when tasks merge one at a
time, each already tested in full on a branch up to date.

### A task keeps the workflow it started with

A project names its workflow (`--workflow` when it is registered, the
project's settings), and a task runs through the one its project had **when
its first step started** (ADR-0053 decision 1). That step pins the
definition: the engine records the task's *workflow instance*, with the
workflow's text as it was resolved (the project's own over the workspace's
over the shipped one, ADR-0024) and its digest (SHA-256). Every later step of
the task reads the pinned definition, and so does everything else that reads
the task's workflow: its gate steps and their policies, a step's
`max_visits`, its routes, the merge's guard, unblocking, a gate decision,
`foreman task override`. An edit to the project's workflow, or a switch to
another one, reaches the tasks that start afterwards; a task half way goes on
as it started. A task no step has started for has the workflow that would be
chosen for it now (below).

A sprint may own a workflow instance too. A run, its events and a worker's
step then belong to the sprint's instance and have no task; a task's carry
its task's instance (from when it started; older ones carry none). A
sprint's cost, tokens and time (`foreman sprint show`, `foreman cost`, the
sprint's cost limit) count its own runs with its tasks'. No engine runs a
sprint's step yet: the store and the worker protocol are ready for it.

**Which workflow a task gets.** When its first step starts, a task's
workflow is, in this order:

1. **the one it names**: `foreman backlog add --workflow <id>`, `foreman
   task edit <task> --workflow <id>` (`--no-workflow` names none again), or
   the API (`workflow` in `POST /api/v1/projects/<id>/backlog` and `PATCH
   /api/v1/tasks/<id>`, `null` names none). It must be a workflow the project
   has (its definitions load only when sound) and can use: its routes name
   only labels and path groups the project names, its steps need only
   resources the project may use. A name is refused once the task has its
   instance (its first step started): its workflow is chosen, and it keeps it;
2. else **the first of the project's `workflow_rules` that matches it**;
3. else **the project's workflow**.

The instance records which of the three chose, and for a rule its position
and its text as they were. A project without rules, and a task without a
name, run as before: through the project's workflow.

`workflow_rules` is an ordered list. A rule has `types` (task types) or
`labels` or both, and a `workflow`. It matches a task whose type is one of
its `types` (when given) and which carries every one of its `labels` (when
given); the first rule that matches chooses. A rule with neither `types` nor
`labels` is refused (that is the project's workflow), and so is one whose
labels the project does not name or whose workflow does not exist or cannot
be used by the project. They are checked when the rules are saved, and again
when a setting they read changes (a label taken away, a route's path group).
A workflow a rule or a task that has not started names cannot be removed
until the rule or the name is changed. Example: tasks carrying the label
`security` go through `development_secure` (its security review before the
merge), every other task through the project's workflow:

```bash
foreman config foreman --set 'labels={"security": "Touches sign-in, secrets or permissions"}'
foreman config foreman --set 'workflow_rules=[{"labels": ["security"], "workflow": "development_secure"}]'
foreman backlog add foreman --title "Rotate the API tokens" --label security
foreman config foreman
#   Workflow rules (the first that matches a task without its own workflow chooses):
#   1. labels=security -> development_secure
#   Otherwise: development
```

The rule is read when the task's first step starts: a label given or taken
away before then counts, one changed afterwards does not (the task keeps its
workflow). Choosing by the paths a task changes is not a rule: the paths are
not known when a task starts. It is a workflow's conditional route
(`when = ["changed:<group>"]`, ADR-0041).

A rule that an earlier one shadows never chooses: `foreman config` and the
workflow page warn of it. Put the more specific rule first.

If a workflow that a rule, a To do task of the active sprint or the project
names cannot be used (Foreman no longer ships it, or it names a label the
project no longer has, say), nothing starts for the project and one message says
which and why (6.1). No task is blocked for it.

- **Roles are not pinned.** A corrected role reaches the next step of every
  task. A run records which version of its role's definition it ran with:
  `role_digest`, the SHA-256 of the role's text.
- **A task under way when this was built** has no instance: it gets one at
  its next step, from the project's workflow as it is then.
- **An instance ends with its task** (done or cancelled), goes on again when
  the task is reopened, and is never deleted.
- **A pinned workflow is loaded with the project's roles of the moment.** If
  a role it names was removed since, or no longer has an outcome it routes
  on, the task blocks with the error at its next step, as for a workflow that
  does not load; put the role back, or cancel the task.
- `foreman task show` prints `Workflow: <id> (digest <first 12>, <what
  chose it>, kept since <time>; the project's | workflow <id> is the same now
  | has changed since: ...)`: for a task given the project's workflow it
  compares with the project's workflow now, for one a rule or the task named
  with that workflow's definition now. What chose it reads `named by the
  task`, `chosen by workflow rule 2: {"labels": ["security"], "workflow":
  "development_secure"}` or `the project's`. Before its first step it shows
  what would choose now. Each run's `role_digest` is shown too. `--json` and
  the task's API (`GET /api/v1/tasks/<id>`) carry `workflow` (`workflow_id`,
  `digest`, `pinned`, `named_workflow`, `chosen_by`, `rule_position`,
  `rule_text`, `chosen`, `started_at`, `ended_at`, `now_workflow_id`,
  `now_digest`, `changed_since`, none when it cannot be read now) and each
  run's `role_digest`.

The pinned text is written from the definition, not copied from its file:
the same definition has the same text and digest wherever it is kept, and the
text loads back to it (comments are not kept).

### Every move is on record

Every move of a task from a step to a step is one **transition**, kept for
good (ADR-0053 decision 2): the two steps, the outcome that fired it, **who
made it**, the actor, a reason, the commit the step ended on, the run, the
visit, and when; for a route a condition chose, the facts that held with
their values as they were and the step the default route would have gone
to; and the facts its outcome was read from. Who made it is one of three:

- `step`: the step's own outcome, including a person's answer at a gate
  (named as the actor);
- `policy`: a setting answered in a person's place, such as
  `merge_approval=auto` (named as the actor);
- `override`: a person moved the task by another road: a block, an unblock
  (starting the workflow over or resuming at a step), a close by hand
  (`foreman task done`), a cancel, a reopen, a move to a step (`foreman task
  move`), a merge waiver. It names the person and the reason they gave, or
  the action's name; a move to a step and a waiver also where the task's last
  outcome had led and each check passed over (§14).

`foreman task timeline` shows them, each as the move out of the visit it
left (see "A task's timeline" below). Pruning old runs and events leaves
them, and nothing deletes one. A task under way when
this was built has its moves from then on. What each field holds, and how the
engine keeps one writer of the step: `docs/guide/the-ledger-of-moves.md`.

### Every fact says who established it

What a step established is a **fact**, kept for good beside the moves
(ADR-0053 decision 3): the tests' result, what an agent's step changed, a
review's verdict, the criteria it lists, the tests it says it ran and the
commands the engine saw it run with their exit codes, a developer's report's
claims, a person's decision at a gate, a merge, a block and its end. Each
fact says **who established it**:

- `engine_ran`: the engine ran it and read the result (the tests, a merge,
  a block the engine made);
- `engine_saw`: the engine saw it in an agent's session (the commits the
  step made and the files they changed, a command the review ran and its
  exit code);
- `agent_said`: an agent's statement or judgement (a review's verdict and
  what its record lists, a developer's report, an agent's blocker or
  question);
- `person_said`: a named person's decision or statement (a gate's answer, a
  Block, an Unblock, a hand merge).

A name allows only some levels, and a fact written with another is refused:
the tests' result is `engine_ran`, never an agent's word. A gate a setting
answered (`merge_approval=auto`) has no `person_said` fact: its move says
`policy`. Each fact also names its actor (the role, the person, or
`foreman`), its subject (the commit, by default), and the step, visit and
run it belongs to. Facts are written when the step ends, in the same
transaction as the step's move.

`foreman task timeline` shows them by visit, what the engine established
beside what was said (see "A task's timeline" below). Pruning old runs and
events leaves them, and nothing deletes one. The merge's guard still reads the events (ADR-0018),
and the ledger holds the same values. Every name, its levels and when it is
written: `docs/guide/the-ledger-of-facts.md`.

**What a step was given** is a fact too, `step.given` (`engine_ran`),
written for each run of an agent step when its prompt is handed to the
agent program, or queued for a worker: before the agent starts, so a step
that is lost (the engine stopped, its worker gone) still has it. It names
each part the prompt was assembled from, in order (the role's template, the
task, its criteria, the sprint, the project's status, the repository's
instructions, the feedback carried from the step before, the developer's
report, the evidence, a person's notes and answers, a retry's correction,
...), each with the SHA-256 of its text and its size, and the record it came
from where there is one (the role, a document the task rests on at its
commit, the run whose words it carries, a note); and the files the engine
wrote for the step under `.foreman/`, with theirs. Two steps given the same
part have the same digest for it, so a part that changed between two visits
of a step shows in the fact alone. The run keeps the prompt's text, as
before, and the text is unchanged. In `foreman task show --json` and
`GET /api/v1/tasks/<id>`, each run carries its `given`; `foreman task
timeline` shows each visit's parts by name, and which of them differ from the
step's previous visit.

### A task's timeline

    foreman task timeline <task> [--json]
    GET /api/v1/tasks/<id>/timeline

answer the question "what has been done at every step, and what has been
passed as evidence" (ADR-0053; FOR-276). It reads the ledger (the moves, the
facts, the revoked overrides) and the task's workflow instance, and beside
them only the task's runs still on record (when each started, and whether
its prompt and events are still kept): a task whose runs and events were
pruned still has every visit, and the detail no longer kept is marked. `--json` prints the same document the API returns. Before it,
`foreman task show` listed the moves and the facts (**Moves**, **Facts**) and
`foreman task show --json` and `GET /api/v1/tasks/<id>` carried them as
`transitions` and `facts`; those are gone, and `task show` names the command.

The document:

| Key | What it is |
|---|---|
| `task` | `id`, `project_id`, `task_key`, `title`, `status`, `workflow_current_step`, and `open_visit`: `[step, number]` of the visit the task is at, or null when it is done, cancelled or at no step. |
| `instance` | The workflow it runs through as it was pinned (`id`, `workflow_id`, `digest`, `chosen_by`, `rule_position`, `rule_text`, `started_at`, `ended_at`), or null before its first step. |
| `entries` | What happened, in order of time, each with a `kind` (below). |
| `runs_not_kept` | The runs the ledger names that pruning removed, sorted. |
| `runs_apart` | The task's runs no visit holds, each `{id, role_id, step, status, started_at, as, named_by, kept}`, where `as` is what it is: `filing` (its `file` or `intake` run: the task was filed), `before_ledger` (named nowhere and started before the ledger's first record, or there is no record: a run from before moves and facts were kept, migrations 68 and 69, or a record Foreman made itself, role `_builtin:orchestrator`, such as `document_changed`, which a task that has not started may have too) or `of_no_visit` (named only by the moves or facts of no visit in `named_by`, or started when no visit of its step was open). Every run of the task on record is in a visit's `runs` or here, once. |
| `database` | The database read, its password hidden. |

An entry of kind **`visit`** is one visit of a step, known by the step and
the visit's own number:

| Key | What it is |
|---|---|
| `step`, `visit` | The step, and the visit's number (one more each time the engine enters the step, never reused). |
| `shares_number` | True when another visit of the step carries the same number. Only rows written before migration 70 was applied (the database's `schema_migrations`) can: they were numbered by the cap's count, which a question, a quota or a set-back gave back, and are read apart by their records (a fact after the move out that names another run than the move, or a hand-over to another run after a block ended). Rows written since are one visit to a number, in whatever order they were written (a gate's move, then its decision). |
| `run_id` | The visit's last run. |
| `runs` | Each run of the visit (a corrective retry is a second run of it), in the order they started: those its records name, and those no record names that started while it was open (the run that entered a gate and waited, a step still running); the visit the task is at is listed with its run before the ledger holds anything of it: `{id, role_id, backend, model, cost_usd, started_at, start_read_from, given, sent, added, kept}`. `role_id`, `backend`, `model` and `cost_usd` are the run's record's, null once it is pruned. `given`, `sent` and `added` are every `step.given`, `step.sent` and `step.added` of the run, each as a fact (below), so nothing of them is left out. `kept` is `{run, prompt, events}`: whether the run's record, its prompt and its events are still kept; `prompt` is null for a run that never had one (a built-in step's, or a pruned run with no `step.given`). |
| `started_at`, `start_read_from` | When the visit started: its earliest record, of its runs' `workflow.step_started` (`step_started`), else a run's start (`run`), and its first record in the ledger (`ledger`); not the move that brought the task to the step, so a gate's visit starts when the gate was entered. |
| `ended_at` | When it left (its move out); null while it has not. |
| `open` | Whether the task is at this visit now. |
| `started_from`, `subject` | The commit the step started from (its hand-over's), and the one it is about: its move out's, else its latest fact's. |
| `given` | Its hand-over (its first run's `step.given`), compared with the step's last whole hand-over before it, or null (a built-in step, a run before FOR-274): `run_id`; `read_from`, `fallback` for a short message to a session it resumes (an answer, a retry's instruction), read whole by its fallback, else `prompt` (a hand-over that resumes its session with the whole prompt has no fallback and is read by its own); `compared_with_visit` and `compared_with_run`, the hand-over it is compared with (never a retry's short message), or null on the first; `parts`, each `{name, place, digest, size, records?, change}` where `change` is `same`, `changed`, `added`, or null when nothing is compared; and `removed`, the names given then and not now. |
| `engine` | The facts the engine established (`engine_ran`, `engine_saw`), in the ledger's order, each `{id, seq, at, name, level, actor, run_id, subject, value}`. A merge step's `merge.guard` also carries `guard`: `{met_by_engine, met_by_said, passed_over, unmet, not_applicable}`, separating requirements met by what the engine ran or saw from those met by what was said (or policy) and any passed over with who passed them over. |
| `said` | What was said (`agent_said`, `person_said`), the same way. A review's `review.tests` also carries `checks`: for each test the review says it ran, `{command, said, engine_saw, check}`, where `engine_saw` is what the review check saw of the command (`exit_code`, `failed`, `ran`; from `review.command`, or null) and `check` is `confirmed` (said passed, exited 0), `contradicted` (said passed, failed), `no_exit_recorded`, `not_seen` (the engine did not see the review run it) or `not_compared` (said failed or could not run: the check reads a pass only). |
| `moves` | Moves made while the task stayed at the step (a merge waiver), in order. |
| `move_out` | The move that left the visit, or null. |

A **move** (a visit's `moves` and `move_out`, and an entry of kind `move`)
is `{id, seq, at, from_step, to_step, outcome, made_by, actor, reason,
subject, run_id, visit, conditions, rested_on, led_to, passed_over}`, and `revoked`
when it passed checks over. `rested_on` lists the records of the ledger its
outcome was read from, each `{kind, id, on_record, name, level, actor, subject,
step, visit, at}`: a `fact`, or a `move` that counted as one (a setting's
approval, a check a person passed over), whose `name` is its outcome and whose
`level` is who made it (`policy`, `override`). It is empty when the outcome was
read from none, and null on a move written before moves named them. `made_by` is `step`, `policy` or `override`, and
`actor` the person (by login), the setting, or null. `conditions` is null
unless a condition chose the route; then it is `{trigger, default_taken,
held, not_held, default_step, passed_over_step, not_taken, changes?}`, where `held` and
`not_held` are `{condition, value}` with the value read when the route was
chosen, and `passed_over_step` is `{step, why}` when the route taken was not
the default one: the default's step was passed over, and `why` is the
conditions that held. `not_taken` is, when the default was taken, each step a
route tried before it leads to, `{step, why}`, with the conditions of that
route that did not hold; the steps are read from the workflow as it was
pinned, so it is empty when the move has no pinned workflow. `led_to` is where the task's last outcome had led, and
`passed_over` each check a person passed over (`{check, branch, commit,
base}`), for a person's move to a step or a waiver.

An entry of kind **`block`** is a block and its end, between visits:
`{at, block_kind, scope, started, ended}`, where `started` is the
`block.started` fact (`at`, `level`, `actor`, `step`, `visit`, `subject`,
`kind`, `scope`, `resume_at`, `reason`, `replaced`) and `ended` the
`block.ended` one (`at`, `level`, `actor`, `kind`, `status`, `how`), or null
while it holds. A block another block replaced ends with `how: replaced`; an
end whose start is not on record has `started: null`.

An entry of kind **`move`** is a move out of no visit: the start of the
workflow, an unblock or a cancel from no step, a waiver given before the
ledger named its step, a move from a step no visit of which had started.
An entry of kind **`fact`** is a fact of no visit (a merge recorded by hand),
with the keys of a fact above.

The text form prints the same, one visit after another: its time, the
commit it started from and the one it is about; **Given**, its hand-over's
parts against the visit it is compared with (`(changed)`, `(added)`, what is
not given now; a part of size 0 is not listed); each **Run**, with its role
and start, and under it what it was given, its fallback and what it was sent
after, as `task show` printed them before (`Given: prompt <digest> (<size>
bytes) resumes its session; 4 files; parts: ...`, `Fallback: prompt ...`,
`Sent: attempts 1: prompt <digest>; 2: fallback <digest>`), and what of it
is no longer kept (a built-in step never had a prompt and is not marked for
one); **Engine established** and **Said** with the review check's result
under each test; the move out with its conditions, the commit they were
read at, the step passed over and the checks passed over. A fact's value is
printed `field=value`, the fields its registry entry names first (what it
must hold, then what it may), then the rest: the fields it must hold always,
each cut to 100 characters with `...`, the others while the line is under
240 characters, and those left out are named, `[cut: ...; --json has it
whole]`; so a test result shows its exit code and whether it timed out, a
merge its commit and target. A visit whose number another shares says so
(only rows written before migration 70). A hand-over compared with nothing
is "the step's first" only at visit 1; a later visit's says no earlier
hand-over of the step is on record. A visit whose start is read from the
ledger says its run is not kept only when it names a run that is gone. A
filed task prints `Filed: <when>`, and one not started `Not started:
nothing in the ledger yet.`, also when Foreman made records about it itself
(a document it rests on changed): those are listed under `Foreman made 1
record about this task:`, and are not steps. A task that ran and has no move
or fact on record says `No move or fact of this task is on record`, lists its
runs and points to `foreman task show` and `foreman transcript`;
runs of no visit are listed with what names them; "Nothing on record yet."
is for a task with no run and no record. A task that has run with no
workflow instance reads `Workflow: none on record`; "no step has started"
is for one that has not.

A move names the facts its outcome was read from (`rested_on`; since FOR-301):
a review's move its verdict and the commands the engine saw it run, the merge's
the merge, its approval, and the tests and the review it rested on. Under **Move
out** the text lists them (**Rested on**), each with its level, who, the commit
and the step and visit it is of. A move that names none says "it names no
fact", and one written before moves named them says so. The conditions of a
route (`conditions`) are not among them: they say why the route was taken.

The dashboard draws the same document in the task's **Timeline** tab
(`/dashboard/tasks/<id>/timeline`): the visits numbered in order, each with who
ran it, when and at what cost, the move out and who made it, the facts in two
groups with who established each in words, what the move out rested on, and what
the step was given, folded.
A step a condition passed over is a row of its own with no number. What the
record does not hold is said to be missing. A timeline of more than 12 rows
opens on the latest; **Show the ... earlier** gives the rest.

**See its path on the workflow** opens the project's **Settings, Workflow**
with the task's path laid over the drawing
(`/dashboard/projects/<id>/settings/workflow?task=<task id>`): the way it went
in a bright, heavier line with its visits counted, a person's override dashed and named, a step a
condition passed over dashed and named, and where it is now. The drawing is of
the version the task started with, and says so when the project's is another.
**Lay a task's path over it** chooses another task. The table under the drawing
says the same in words, then what the merge requires.

A sprint's tab **Checks and releases** (`/dashboard/sprints/<id>/checks`) draws
the sprint's own workflow the same way: where the sprint is, its visits, and the
fix task a failed check created with the failure it carries. **Roles and
workflows** draws each shared workflow in its row.

### Workflow TOML anatomy

```toml
id = "development"
entry = "develop"

[[steps]]
id = "develop"
role = "developer"

[[steps]]
id = "review"
role = "code_reviewer"

# ... _builtin:run_tests, _builtin:merge, _builtin:mark_done ...

[[steps]]
id = "merge_approval"
role = "_builtin:human_gate"
policy = "merge_approval"       # resolved through the policy matrix (section 14)

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"

[[transitions]]
from = "test"
trigger = "completion:success"
to = "review"

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "merge_approval"
carry_output = false

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "develop"
carry_output = true          # feed the reviewer's reason back to develop

# Conflict recovery resets the step-visit budget:
[[transitions]]
from = "merge"
trigger = "completion:conflict"
to = "develop"

[fallback]
message = "Unhandled workflow outcome. Requires human review."
```

### A sound workflow

A workflow is checked as a whole before it is loaded or saved (from a TOML
file, the dashboard or `foreman workflow set`), and one that fails is refused
with the step and the path that break the rule (ADR-0027, ADR-0053 decision
4):

1. the first step is not the merge or the step that marks the task done;
2. every step is reached from the first;
3. a step marks the task done (`_builtin:mark_done`), and it can be reached
   from every step;
4. **in a workflow that has a merge step**, the end is reached only through a
   successful merge;
5. **in a workflow that has a merge step**, a merge is reached only with the
   tests passed since the last step that may have changed the code (an agent
   step that does not end in a decision).

The merge step is the step whose role is `_builtin:merge`, whatever its id: a
step called `merge` that runs a reviewer is not one, and a `_builtin:merge`
step called `land` is. A workflow without one is sound when rules 1 to 3 hold.
The guide's topic, `docs/guide/a-sound-workflow.md`, gives each refusal's
words and what to change.

A workflow with a test step before its merge that has no `completion:conflict`
transition is saved with a **warning**: a conflict with the default branch is
then met only at the merge step, after the tests ran on the branch as it was.
`foreman workflow set` and `foreman workflow show` print it to standard error,
the definitions API gives it in the workflow's `warnings`, and the dashboard
shows it on the workflow settings and in the editor.

Going back to the version below (`foreman workflow reset`, "Back to the default
workflow") is checked as saving that version is: it is refused when the
project's `label_needs` names a step it does not have, or its routes and steps
name labels, path groups or resources the project does not have.

### A workflow without a merge step

A task is a unit of work with its own workflow, whether or not it merges
(ADR-0053 decision 4). A task that reaches the end of a workflow without a
merge step:

- is **done, with no merge recorded**: the merge's guard (tests, review,
  criteria, frozen files, ADR-0018) is not asked, since nothing is merged;
  the step still refuses a worktree with uncommitted changes;
- **keeps its branch** as what it produced: its worktree is removed as any
  finished task's is, its branch is never deleted, and nothing of it reaches
  the default branch. To land it later, file a task that depends on it;
- is recorded with an `engine.task_ended_without_merge` event (its branch,
  the branch's commit as it ended, the default branch), so it is **never read
  as merged**: `foreman task show` prints `Finished: ended without a merge
  ... its branch is kept at <commit>`, and the API's task and the sprint's
  board (`GET /api/v1/tasks/{id}`, `GET /api/v1/sprints/{id}/tasks`) give
  `finished.how = "ended_without_merge"` with `finished.sha` the branch's
  commit. `foreman outcomes` counts it as *ended without a merge*, not as
  merged or not finished.

The mark-done step asks the task's own workflow (the one it started with)
whether it has a merge step. Where it has one, everything is as before: a
`feature`, `fix` or `refactor` task whose work is not merged is refused at the
end. A workflow's description (`GET /api/v1/projects/{id}/workflow`, `GET
/api/v1/workflows`) says `merges` (true or false); without a merge step its
`requirements` are empty, since they are what a merge needs.

No shipped workflow is without a merge step. A project saves one as its own
(`foreman workflow set <project> --file investigation.toml`, or the
dashboard's Settings) and gives it to a task by name (`foreman backlog add --workflow
investigation`) or by a rule (`workflow_rules`). An investigation whose
product is a report and a branch:

```toml
[workflow]
id = "investigation"
name = "Investigation"
methodology = "development"

[[steps]]
id = "investigate"          # the developer writes the report on the task's branch
role = "developer"

[[steps]]
id = "review"
role = "code_reviewer"

[[steps]]
id = "done"                 # no merge: the task ends here, its branch kept
role = "_builtin:mark_done"

[[transitions]]
from = "investigate"
trigger = "completion:done"
to = "review"

[[transitions]]
from = "review"
trigger = "completion:approve"
to = "done"

[[transitions]]
from = "review"
trigger = "completion:deny"
to = "investigate"
carry_output = true
```

What protects the default branch is unchanged: nothing reaches it except
through a merge step, or the commits the engine writes by rule (an ADR's
number, the generated copies, a checkpoint).

### Routes chosen by facts (ADR-0041)

A transition may carry `when`: facts that must all hold for the route to be
taken. The routes from one step and trigger are tried **in the file's order**;
the first whose facts all hold is taken. The **last** has no `when`: it is the
default, and every step and trigger that has routes needs exactly one.

| Fact | Holds when |
|---|---|
| `label:<name>` | the task carries the label (the project names its labels, section 16) |
| `no_criteria` | the task has no acceptance criteria |
| `planned` | a planner's plan was applied to the task (see Planning a task first) |
| `changed:<group>` | a changed path is in the path group (the project names its groups, section 16) |
| `changed_only:<group>[,<group>]` | every changed path is in one of the groups |
| `visits:<step>>=<n>` | the step has been visited `n` times or more for this task |

`not:` before a fact holds when the fact does not: `not:label:ui`. There are no
other expressions. A change is the paths changed between the merge base of the
task's branch with the default branch and the branch's head; a rename counts
as both its paths (moving code out of `src` into `docs` is not "only docs
changed").

| Fact | Holds when |
|---|---|
| `frozen_touched` | after a step froze files (`freeze = true`, below), one of them no longer has the content it was frozen with (judged by content, below) |

`frozen_touched` is a fact like the others and can be used with `not:`.

`_builtin:route` is a step with no agent whose outcome is always `go`, so a
workflow can choose a path before any agent has run:

```toml
[[steps]]
id = "route"
role = "_builtin:route"

[[transitions]]
from = "route"
trigger = "completion:go"
to = "plan"
when = ["no_criteria"]          # no criteria: plan first

[[transitions]]
from = "route"
trigger = "completion:go"
to = "develop"                  # no `when`: the default, last

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "docs_test"
when = ["changed_only:docs"]    # a change of the docs group only

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
```

Routes are followed wherever a task moves on, not only after an agent's
step: a person's decision at a human gate (approve, deny, steer), the
retest of a branch that moved after its approval, and what a card says a
decision leads to all take the route the task's facts choose, and the
Activity records it.

A workflow is refused before it runs when a fact is not in the list, when a
step and trigger have routes but no default or a default that is not last,
when `visits:` names a step the workflow lacks, when a route tests `changed`
or `changed_only` from a step a task can reach before any step that commits
(a role with `run_scope = "branch"` and a tool to change a file with: a
reviewer with only Read, Grep and Glob commits nothing), when it tests them
after the merge step (the branch is then on the default branch, so nothing
reads as changed), and when routing steps alone send a task round in a loop.
A route that names a label or path group the project does not name is refused
when the workflow is set for the project, when the project's `labels` or
`path_groups` change, when the workflow's text is saved for a project that
uses it (or for the workspace, for every project on it), and when the engine
starts. A workflow
with routes is edited as text in Settings, not in the form.

Every route taken is recorded on the task with the facts that chose it, and the
task's Activity shows it as a "Took a route" row: "Took the route to plan: no
criteria"; when none of the facts held, "No route's facts held: the default, to
develop".

### A command as a step: `_builtin:command`

A workflow can run a command of its own as a step: a lint, a build, a
deploy, a group of tests (ADR-0053 decision 4). It is an ordinary step, with
an outcome, a record and a place in the graph.

```toml
[[steps]]
id = "unit"
role = "_builtin:command"
command = "./venv/bin/python -m pytest tests/unit -q"
timeout_seconds = 600           # optional; 1800 when left out, 0 for no limit
needs = ["test-db"]             # optional, as on any step

[[transitions]]
from = "unit"
trigger = "completion:success"  # the command ended with 0
to = "review"

[[transitions]]
from = "unit"
trigger = "completion:failure"  # anything else, a timeout included
to = "develop"
carry_output = true
```

- **`command` is required,** one line, given to the shell of the place it
  runs in, exactly as the project's `test_command` is. A workflow whose
  command step names none is refused when it is saved. Only a command step
  names a `command` or a `timeout_seconds`.
- **Where it runs.** In the task's worktree, at the commit the task is at;
  never in the tree the engine merges in. On a worker when the project's
  steps run on one (`steps_run_on=worker`), in a copy of the task's commit,
  as the tests do there; a step that needs a worker's resource (`needs`) is
  refused for a project whose steps run on the server.
- **What it is told (`FOREMAN_TASK_BASE`).** For a task's command step,
  Foreman works out the single merge base of the task's `HEAD` and the
  project's default branch on the server and sets `FOREMAN_TASK_BASE` to that
  commit's SHA, on the server and on a worker alike (sent in the step's
  environment, `AgentRunConfig.env`). Because the base is an ancestor of
  `HEAD`, `git diff --name-only "$FOREMAN_TASK_BASE" HEAD` works in a
  worker's detached copy as well as on the server, without needing any branch
  ref in the copy. When there is no single base (the default branch cannot be
  read, the histories are unrelated, or there are several merge bases),
  `FOREMAN_TASK_BASE` is not set and the command still runs; a command that
  needs it says so itself. A command step in a sprint's workflow has no task
  and gets no `FOREMAN_TASK_BASE`.
- **What it records.** A fact the engine ran, `command.result`: the command,
  the exit code, whether it timed out, how long it took, where it ran, the
  digest of its whole output and the output's last lines, and `task_base`
  (the commit handed in `FOREMAN_TASK_BASE`, absent when none was given),
  about the commit it ran on. The whole output is kept with the step's run
  (`foreman task timeline`, the task's page).
- **A Stop** ends the command and what it started, and nothing else.
- **A command that could not be run** (no worker answered) is not a failure:
  the task waits for a person, and Unblock runs the step again.
- **It may run `foreman`.** The command is the project's own, so it does not
  carry the mark of an agent's step (`FOREMAN_AGENT_STEP`), under which the
  command line refuses a person's commands. The test step does carry it, a
  task's and a sprint's, and so do the `worktree_setup_command` and the git
  hooks Foreman's own git starts: they run code an agent wrote. Do not have a command step run the branch's own code
  where the server's sign-in or database matters: give that to the test step.
- **It is not the tests.** A merge is still reached only with the test step
  (`_builtin:run_tests`) having passed since the code last changed; a
  command step's failure is not counted as a test failure against the step
  it sends the work back to.
- **No new trust.** Whoever may write a workflow may already set
  `test_command`, which is a command too.

**A step that is entered runs.** The test step and a command step run their
command every time a task enters them, whatever is on record: a failure is
run again, and so is a pass. Which steps a task enters is the workflow's to
say, in its routes ("Routes chosen by facts", above). No route reads a
step's recorded result today: that fact would be added to the routes if the
record showed runs worth sparing
(`docs/adr/ADR-0054-a-test-result-is-established-once.md`, decision 5).

**The record says what the result is of.** On the server a command runs in
the task's tree. When that tree had changes that were not committed, or the
command itself changed files git tracks, its fact says `uncommitted: true`:
a result of that tree, not of the commit it names. The merge does not count
such a test run: the task goes back through its test step.

### Outcomes

Agent/builtin terminal results normalize to a canonical set
(`foreman/domain/outcomes.py`): `success`, `failure`, `error`, `killed`, `paused`,
`conflict`, `done`, `go` (a routing step, above), plus reviewer decisions `approve`, `deny`, `steer`,
`escalate`, and `ask` (a question to a person, which is not routed: see
[Asking a person](#asking-a-person-the-ask-outcome)). Transitions are keyed `completion:<outcome>`. Unknown agent
outcomes normalize to `error` (deterministic fallback).

The merge step (`_builtin:merge`) ends in `success`, `failure`, `conflict` or
`updated` (ADR-0026). `updated` means the branch was behind the default branch,
Foreman merged the default branch into it in the task's worktree and did not
merge the task. A workflow of a project's own needs a transition
`from = "merge"`, `trigger = "completion:updated"`, `to = "test"` (the shipped
workflows have it). Without one the outcome has no transition: the task takes
the workflow's `[fallback]` and blocks, and the `workflow.no_transition` event
names the step and the outcome `updated`.

The test step (`_builtin:run_tests`) ends in `success`, `failure` or, in a
workflow that merges, `conflict`: the branch was behind the default branch and
the default branch could not be merged into it, so no test ran. A workflow of a
project's own routes it with `from = "test"`, `trigger = "completion:conflict"`,
`to = "develop"`, `carry_output = true` (the shipped workflows do). Without
that transition the step does not end in `conflict`: the task's Activity says
which transition is missing, the tests run on the branch as it is, and the
merge step meets the conflict.

Foreman knows a workflow's steps by their roles and edges, never by their ids,
so a workflow of a project's own may name its steps as it likes:

- the merge step is the step whose role is `_builtin:merge`, whatever its id:
  the mark-done step looks for a successful run of that role, and a workflow
  without such a step ends its tasks without a merge (above);
- a security review is asked for when a step's role declares
  `review_kind = "security"` (as the shipped `security_reviewer` does), in a
  workflow of any id: the merge then needs that review's approval;
- the task branch is brought up to date with the default branch before the
  step the merge step's or the test step's `completion:conflict` transition
  goes to (`develop` in the shipped workflows), and before the test step runs.

### Loop protection

Each step visit increments `step_visit_counts[step]`. Exceeding
`max_step_visits` (default 5) blocks the task with a `workflow.loop_limit`
event and a `loop_limit` supervision trigger. The `completion:conflict`
transition explicitly **resets** the visit budget (emitting
`workflow.step_visit_reset`) so conflict recovery doesn't starve the loop.

### A step that reaches its time limit

Every agent step has a time limit, chosen by the project's
`time_limit_per_run_minutes`:

- **a number above zero**: that many minutes for every step, whatever its
  role's `timeout_minutes` (it replaces the role's, up or down);
- **`0`** (the default): each role's own `timeout_minutes` (60 for the
  developer, 30 for the code reviewer). `0` is **not** "no limit";
- **`off`**: no time limit at all for any step of the project
  (`foreman config <project> --set time_limit_per_run_minutes=off`). A step
  then runs until it ends, or until a person stops it.

Any other value (a negative number, a fraction, another word) is refused when
it is set. `foreman config <project>` shows the rule and, under "Step time
limits", the limit each agent step of the project's workflow runs with and
where it came from, for example
`- develop (developer): 60 minutes (the role's timeout_minutes)`. Each step's
`workflow.step_started` event carries the limit it was started with:
`time_limit_seconds` (0 for none) and `time_limit_source`, one of `project`,
`role`, `project_off` (the project set `off`) or `none_set` (neither sets one).

Reaching the limit kills the agent. The run ends `timeout`, the task blocks
with the reason "Run exceeded time limit." and a person is told. The run is not
the step's own failure: it never moves a step up its models and is not retried
by the engine, as an infrastructure error is.

Which step Unblock returns to depends on what the step could have changed:

- **A step that writes nothing to the branch** (a role with `write_scope =
  "none"`, as the code reviewer): the task stays at the step (its
  `workflow.step_timed_out` event). Unblock runs that step again with the text
  it was given, and the develop and test steps before it are **not** repeated.
  The step's visit count is kept, so `max_step_visits` (and the step's own
  `max_visits`) still cap how often it can be run again; `--reset-visits`
  starts the counts over.
- **Any other step** (the developer): Unblock starts the workflow over, as for
  any other block.

There is no automatic second run: the person sees the block first. The
shipped reviewer prompts tell the reviewer its time limit, the project's
`test_command`, and not to run the whole suite again when the completion
evidence shows the tests passing on the branch head.

### A step's resources: `needs`

A step may name the resources it needs (ADR-0051 decision 9;
`docs/guide/resources.md`):

```toml
[[steps]]
id = "test"
role = "_builtin:run_tests"
needs = ["staging"]
```

A name is one the project may use: its own resource, a server's resource it
uses (`foreman resource use <name> --project P`), or a resource of a worker
that may serve it. A workflow that names anything else is refused where it is
loaded for the project: its engine does not start on it, it is not saved as
the workflow the project runs, and the project cannot change to it. A human
gate takes no `needs`. The project's `label_needs` setting (section 16) adds
to a step's needs for a task that carries a label.

Before the step starts, the engine takes every resource it needs together,
in one fixed order, as leases (a holder: the task and its run; five minutes,
renewed by the task's heartbeat), and gives them back when the step ends,
however it ends; an engine that is killed renews nothing, and its holds lapse.
A resource is taken while its holders, and the steps that asked for it first
and still wait, are fewer than its number: the steps of every project take
it in the order they asked. A step that cannot take its resources waits at
that step, before it is counted: the task keeps its step and its place (no
other task of the project starts in it), the engine goes on with other work
it may do and asks again at every pass. The task's Activity says when it
started to wait and for what (`engine.resource_wait`), and how long it waited
for each resource when it took them (`engine.resource_waited`).

Where a resource is a worker's, the step runs on that worker only: taking
the resource picks the worker (the task's own worker first, when it has the
resource). Only an agent's step (with `steps_run_on = worker`), a command step
(with `steps_run_on = worker`), or the test step (with `tests_run_on = worker`)
can need a worker's resource — in a task's workflow or as a sprint's check;
the merge and the other built-in steps run on the server. A resource nobody
decides, or a manager outside decides, is not counted: a step that names a
project's or the server's such resource takes nothing for it.

### A command's hold: `foreman resource hold`

A step that needs a resource only in short bursts (a developer that tries
its change on a shared device now and then) does not name it in `needs`,
which would hold it for the whole step. Its agent runs the command that uses
it as:

```bash
foreman resource hold staging -- ./scripts/smoke-test.sh
foreman resource hold screen --wait-seconds 1200 --limit-seconds 300 -- npm run e2e
```

- **In turn.** It takes the resource as a step does, in the order of every
  step and command of any project that asked for it first, and waits up to
  `--wait-seconds` (600 by default), saying once what it waits for and who
  holds it. A turn that does not come exits 75 without running the command.
- **A time limit.** `--limit-seconds` (900 by default, at most 21600): the
  command and what it started are ended there (exit 124) and the resource
  is given back. The hold's lease never runs past it, whatever the command
  does. Otherwise the exit status is the command's own.
- **Refused, with the reason** (exit 3), when the step already holds another
  resource (its `needs`, or another command's hold) and this one is not
  free: waiting for one while holding another could make two tasks wait for
  each other. A resource the step holds already, or one nobody counts,
  runs the command without a hold, and says so.
- **Where it works.** In any agent's step the engine runs, and on a worker
  (the worker passes it to the server; a worker's own resource is held only
  by a step on that worker). The agent is given `FOREMAN_HOLD_URL` and
  `FOREMAN_HOLD_TOKEN`, for that step only; outside a step there is nothing
  to ask (exit 2). The project's `merge` is not held this way. A Codex step
  whose sandbox has no network cannot reach it.
- **Recorded.** The step's run has `engine.resource_hold_wait`,
  `engine.resource_hold_taken`, `engine.resource_hold_refused`,
  `engine.resource_hold_left` (it stopped waiting) and
  `engine.resource_hold_ended` (how: `done`, `limit`, `lost`,
  `interrupted`, `step_ended`), on the task's Activity.

### Capping a step: `max_visits`

A step may set `max_visits = <n>` (a positive integer):

```toml
[[steps]]
id = "review"
role = "code_reviewer"
max_visits = 2
```

When the task is about to enter the step for the (n+1)th time it is blocked
instead, before the step runs: the reason names the step and its cap ("Review
ran twice, its cap: a person decides."), a `workflow.step_cap` event is
recorded, and the task keeps the step as its resume point. A step's own cap is
checked first; `max_step_visits` stays the overall stop for a loop through a
step without a cap. A step that moves up its role's models on failure gets
the same room for those failures under its cap as under `max_step_visits`:
they are the ladder's, not rounds. A human gate takes no `max_visits` (the
workflow is refused): it already waits for a person, so cap the step that
sends the task back to it.

The block is a dead letter of the `engine` kind: clear it with
`foreman task unblock` or Unblock on the task page. The step then runs once
more, and the count is **not** reset: the capped step's count drops by one (to
n−1), the other counts stay, and the next entry blocks again. Say
`foreman task unblock <task> --reset-visits` (the API's `reset_visits`) to start
every count over, so the step has its n visits again. Only a block the cap
made is taken for one (its `workflow.step_cap` event and reason): another
block of a task that happens to sit at a capped step with its count at the
cap (a cost or time limit, no model left, a person's block) unblocks as any
other block does.

**At a step that freezes** (the planner's `plan`), the cap's event also records
which frozen files were touched when it blocked (`touched`), and the reason
names them. Unblock goes past the step, to where the step's own end leads (the
route chosen by facts, a line in the Activity), only when all of this holds:
that list is not empty; a person's acceptance (`foreman task accept-frozen`,
a `human.frozen_accepted` event) made after the block covers every file on
it; no frozen file is touched now; and, for a planner, a plan has been
applied. The next step is then told that a person accepted those files, and
the capped step's count stays at the cap. Otherwise Unblock runs the step once
more with the text it was carrying, as above: nothing touched, only some files
accepted, the content changed after the acceptance, a file restored by hand,
an acceptance from before the block, a planner that never applied a plan, an
older cap event without the list, or any capped step that does not freeze.
`--reset-visits` always runs the step. The reason says which of these Unblock
will do, offers accepting only when files are touched and an acceptance could
take the task past the step, and names the step it would go on to when the
facts can be read. A git error while Unblock decides leaves the task blocked,
the reason saying so, with the acceptance kept: unblock again once git
answers; the step never runs over an acceptance because of it. Unblock makes
every decision git can fail first and changes the task, and records what the
person accepted, in one transaction, so an error leaves the step start and the
records as they were. A git error while the planner's files are checked refuses
the plan (nothing applied or frozen) and blocks the task with the error.

Use `max_visits` when the answer to "it has gone round enough" is a person.
When the workflow has another path at a count (send it to a different step,
or to a person through a gate of its own), put the fact `visits:<step>>=<n>`
on a route instead (see Routes); a cap has no path of its own.

### Asking a person: the `ask` outcome

Any agent role may declare `ask` among its outcomes (ADR-0041 section 4); the
shipped `developer`, `code_reviewer` and `frontier_reviewer` do:

```toml
[completion]
outcomes = ["done", "blocked", "error", "ask"]
```

A role that declares it is told, in its prompt, how to ask (`{ask_format}`, put
after the template's own text; a template without the placeholder gets it
appended). The shipped developer prompt says **when**: the task cannot be done
as specified, the specification contradicts itself or the code, or a decision
is one only the owner can take. It asks instead of guessing or blocking, and
asking is not failing. The shipped reviewers may ask instead of returning a
verdict they would have to guess at.

**The record.** The question is returned as the step's `foreman-record` block,
as the other records are, marked by `"outcome": "ask"`:

```json
{
  "outcome": "ask",
  "question": "Which store holds it?",
  "options": ["SQLite", "A file"],
  "recommendation": {"option": 1, "why": "It is the source of truth."}
}
```

`question` is text, `options` are two or more different texts, and
`recommendation.option` is the number (from 1) of one of them, with `why`. Anything
else is a malformed record: the step ends as an `error` outcome ("The step's
question is not usable: ..."), is asked once, with that reason, to return it
again, and is routed like any error. The record is kept on the step's run.

**Waiting.** The task waits `blocked` at the step that asked (kind
`question`, see [Dead-letter kinds](#dead-letter-kinds)), its lease released,
and gives its place back (ADR-0053 decision 6): the tasks that depend on it or
conflict with it wait, and every other task goes on. A question whose answer
concerns every task (a gate that fails for any branch, say) may add `"scope":
"project"` to its record: then nothing new starts until it is answered, as
every question did before FOR-268. Once answered, the task takes the next free
place before tasks that have not started. It appears in Needs you as "Answer question", and on the task page the question,
its options, the recommendation (marked, with its reason) and a field for an
answer in a person's own words are the first thing shown. A notification goes
out as for a gate.

**Answering.** A person answers with an option, with their own words, or both:

```bash
foreman task answer FOR-110 --option 2
foreman task answer FOR-110 --text "Use a file, under /var/lib/foreman."
foreman task answer FOR-110 --text "When running on lab-1, use Postgres 16." --keep-note worker:lab-1 [--for p2]
```

on the task page, or `POST /api/tasks/{id}/answer` with `{"option": 2,
"text": "...", "requested_by": "ada"}` (`option` and `text` each optional, one
required; optional `keep_note`, `note_text`, `note_until`, `note_for`,
`note_for_all` keep the answer as a note written by the person and kept from
the start). The answer is recorded as a run of its own (outcome `answered`,
backend `human`), whose record says who answered (the user, else the channel)
and when, with a `human.question_answered` event; the Activity shows the
question and the answer. Foreman records it and leaves the task at the step that
asked, for the project's engine to run (as a gate decision does).

**Going back into the step.** The step runs again with the question and the
answer. When the role keeps its session (`session_persistence = true`) the
session is resumed and the answer is the next message: the session already has
the work. Otherwise the step runs again with its whole prompt and the question
and the answer as a section of it. The question is not a visit: the step's visit
count is given back when it asks, so it is the same after the answer as it
would have been, and `max_visits` and `max_step_visits` do not count it.

**What the human gate still does.** The gate keeps its approve, deny and steer
for now (`foreman approve`, `foreman deny`, Send back). Making it one fixed
question, as ADR-0041 section 4 intends, is a later task.

### Branch refresh before a develop pass

A task can wait a long time between develop visits (a human gate, a quota
reset, a review round) while the default branch moves. Before every
`develop` step the engine merges the default branch into the task branch when
the branch is behind and the merge is clean, recording `engine.branch_sync`
with `mode="refresh"` and `commits_behind`, and tells the developer in the
carried feedback. A refresh that conflicts is aborted (the tree stays clean)
and handed to the developer as guidance (`engine.branch_sync_conflict`,
`mode="refresh_conflict"`). An unconcluded merge left in the working tree by
an interrupted pass is never aborted: the developer is told to finish it
(`mode="merge_in_progress"`). Merge-time conflicts still route through the
`completion:conflict` transition described above.

---

## 9. The multi-model fleet

Foreman runs cheap models (MiniMax, DeepSeek, GLM, Kimi, or an OpenRouter/LiteLLM
proxy) through the **unchanged Claude Code harness** by pointing a role at an
Anthropic-compatible endpoint. There are no worker pools or parallel worktrees —
execution is sequential.

### Per-role endpoint injection

Add `[agent.env]` to a role. Values resolve at run-config build time (resolved
secrets are **never** persisted):

| Form | Meaning |
|---|---|
| `"literal"` | used as-is |
| `"env:NAME"` | host env var `NAME`; missing → preflight failure (one failed run, no retries) |
| `"env:NAME?fallback"` | host env var, else the literal fallback |

Keys ending in `_DIR`/`_PATH` are `expanduser`-expanded. **Use a distinct
`CLAUDE_CONFIG_DIR` per provider** so resumed sessions don't mix endpoint state.

```toml
[agent]
backend = "claude_code"
model = "minimax-m3"
session_persistence = true
permission_mode = "bypassPermissions"

[agent.env]
ANTHROPIC_BASE_URL = "https://api.minimax.io/anthropic"
ANTHROPIC_AUTH_TOKEN = "env:MINIMAX_API_KEY"
CLAUDE_CONFIG_DIR = "env:FOREMAN_MINIMAX_CONFIG_DIR?~/.foreman/claude-minimax"
```

Manual smoke:

```bash
claude --print --model minimax-m3 'Reply with exactly: minimax-ok'
```

### Write scope

A role may say which paths its commits may change, under `[agent]`:

```toml
write_scope = "none"               # a role that changes nothing: a reviewer
write_scope = "all"                # any path: the developer
write_scope = ["tests/**", "docs/**", "*.md"]   # only these
```

A list holds path patterns relative to the repository, in the form a project's
path groups use (`docs/**`, `*.md`, `src/app.py`; `/`-separated, not absolute,
no `..`, no `!`). A role that does not say has no write scope and is not
checked, as before: a project's own copy of a role keeps working without it.
Settings › Roles shows the field ("Files it may change on the task's branch")
and saves it, and so does the role API (`write_scope`: `null`, `"none"`,
`"all"` or a list).

A write scope is about the task's branch, so a role with `run_scope = "none"`
or `"sandbox"` may only declare `"none"`: any other is refused when the role
is loaded or saved.

After each step whose role's scope is not `"all"`, Foreman checks three things:

- **Commits.** The paths the step's own commits changed, from the branch's head
  when the step began to its head when it ended. A rename counts both its
  paths. Commits the default branch already has do not count, so what the
  engine's branch refresh or the agent's merge of the default branch brought in
  is not checked. A merge commit counts only its own changes, the paths whose
  result differs from every parent: a clean merge adds nothing, a conflict
  resolution or an edit made inside the merge counts. So does a merge of the
  default branch that keeps none of its change to a path (`git merge -s ours`,
  or a conflict resolved to the branch's side): merging the branch back would
  revert that change, so the path counts. A rename counts its source path even
  when a later commit edits the destination. A merge follows renames: when the
  default branch renamed a file the branch edited, a clean merge of the two is
  not the step's, while an edit made inside that merge is.
- **History.** The branch must still hold the head the step began at. A step
  that rewinds or rewrites it (`reset --hard`, `commit --amend`, a rebase)
  blocks the task with its own reason, "the step rewrote the branch's history",
  because the commits it made or lost cannot be told.
- **Uncommitted files.** Paths the step left uncommitted in the task's
  worktree (untracked ones included, ignored ones not) outside the scope, so a
  role cannot leave files for the next step's `git add -A`. Foreman notes the
  uncommitted files, with a hash of each, when the step starts, and blames the
  step only for files that are new or whose content changed since (staging a
  file as it is changes nothing; a nested repository is noted by its head and
  its own loose files, so changing one that was already dirty counts). A file an
  earlier step left is not its, and a role with `run_scope` `sandbox` or `none`
  (the reviewers) never works in the worktree, so it has none to check.

The head the step began at (and those files) is written right before the step
runs, and kept on the task until the check has run, so a step that was cut off
(a quota pause, an engine stop or restart, a Stop or steer, a lost lease) is
checked from the same head when it runs again. **A stored start is never
dropped unchecked.** Wherever Foreman would clear one that no check has used (a
person's Block, a cap, limit or models-exhausted block, a Block that waited for
the step, an unblock, a cancel, a mark done, a reopen, the block for an error),
it first runs the step's checks on that range: the write scope, and the frozen
files (a step that freezes freezes what it committed; a change to a frozen file
is named). If they find something, the task is blocked with that reason, added
to any other, and a mark done or reopen is refused with the task blocked
instead (a cancel goes ahead: a cancelled task merges nothing, and the finding
is recorded); if a check cannot run (a git error), the task is blocked saying
so and the start is kept, so the next attempt checks it again. A range that
still cannot be checked never traps a task: the next Unblock, a cancel, a mark
done or a reopen accepts it, recorded as `accepted_unchecked` on the person's
event. A task whose worktree is gone has its commits checked alone. The check looks at the task's branch only: a scoped step runs as the operator and is not sandboxed from your checkout (unlike a sandboxed reviewer), so a commit made directly on the default branch is not noticed; it is already on the default branch and reaches the remote at the next push when `merge_push_remote` is set (the developer sandbox, FOR-105, is the fix). Person-side checks in `Mutations` and fallback `account_for_step_start` read `project_definitions` fresh from the store, whereas the running engine uses the definitions loaded when the run started. A later visit of
the step then starts from its own head, not an old one. A start with no note of
the loose files (from before the note existed) takes one at its next check, and
blames none of them. A submodule or nested repository is named as one that
cannot be checked. A path outside the role's scope blocks the task at that step, as a branch
violation does. The reason names the role, its scope and up to ten of the paths;
the `engine.write_scope_violation` event lists the first 200 (`paths`, with
`committed_paths` and `uncommitted_paths`) and counts them all (`path_count`),
and the task's Activity has a line for it.

Look at the branch and its worktree, then clear the block as any other, with
`foreman task unblock` or from the task page. **Unblocking accepts those commits
and files**: the commits are not checked again, and the unblock event records
the paths in `accepted_write_scope`. Files left uncommitted stay in the worktree,
but the next step starts with them in its note and is not blamed for them; commit
or remove them if they should not stay (a later change to one counts again). The
workflow starts over, as for any other block; the step does not run again on its own. The shipped
`developer` is `"all"`, and the four reviewers (`code_reviewer`,
`triage_reviewer`, `frontier_reviewer`, `security_reviewer`) are `"none"`.

### Planning a task first

The shipped `planner` role and `development_planned` workflow put a plan step
before the developer (ADR-0040 section 1, ADR-0041 section 2). Everything else
in `development_planned` is the `development` workflow, which is unchanged.

**The workflow.** Its first step, `route`, is a `_builtin:route` step: it runs
no agent and goes to `plan` when the task has no acceptance criteria
(`no_criteria`) or carries the label `unclear` and has no applied plan yet
(`when = ["label:unclear", "not:planned"]`: the fact `planned` holds once a
plan was applied, so a workflow restart, such as an unblock, does not plan
again), and to `develop` otherwise. The `plan` step has `freeze =
true` and `max_visits = 3`.

**The frozen loop.** The developer's `{plan}` lists the frozen files first, never cut, with "do
not edit these; if a check is wrong, ask a person" (a report never reaches the
planner; the `ask` outcome does). The reviewer's `{plan}` only lists them. When the developer
edits one anyway (`frozen_touched`), `develop` routes back to `plan`, and the
planner, a separate mind, is shown the touched files and their diff. It
restores its check (the file is then untouched again by content), rewrites
it because it was wrong (its own commit freezes the new version), accepts the
developer's version as it is by listing the paths in the plan's optional
`accept` (Foreman freezes that version as `foreman task accept-frozen` does,
with an `engine.frozen_accepted` event naming the planner step), or asks a
person; it says which and why in the plan's optional `decision`. `plan` then
goes to `develop` carrying that `decision` and nothing else of the planner's.
The planner is shown every touched file: the list of their paths comes
first and is never cut, and the diffs share the room left (12,000 characters),
each getting some of it. It must decide every file listed (restore, rewrite or
`accept`, where `./tests/x.py` names `tests/x.py`), or ask: a plan that leaves
one undecided is refused at once (the task blocks, naming the files and what a
person can do: accept the change, or restore the files, then unblock), so an
idle planner does not loop to the cap. Each round costs a visit of `plan`, and
the fourth is refused by the cap, so a person decides (see Capping a step:
accepting every touched file, then unblocking, goes on to `develop`).

**The role.** `planner` has `run_scope = "branch"`, no session (a separate mind
from the developer), and the outcomes `done`, `blocked`, `error` and `ask`
(it asks when the task cannot be planned). Its `write_scope` is anchored to the
test locations: `tests/**`, `frontend/src/**/*.test.*` and
`frontend/src/testing/**` (a pattern such as `**/test_*.py` would also match a
product module like `foreman/engine/builtins/test_report.py`). The prompt shows
the scope. A project whose tests live
elsewhere edits its own copy of the role (Settings › Roles, or `foreman role`)
and lists its paths. A planner commit outside the scope blocks the task, as any
write-scope violation does (see Write scope). It writes one check that fails now per checkable criterion (not skipped, xfail
or todo), each in a new test file of its own, never editing an existing test
file or a shared `conftest.py` (a frozen shared file would trap the developer),
commits them, and writes no product code.

**The `plan` record.** The planner returns a `foreman-record` block of kind
`plan`: `summary`; `criteria`, each with `criterion`, `added` (true when the
task did not list it), `check` (`test`, `command` or `judgement`) and `how`
(the test path and name, the command, or why the reviewer's judgement is the
only check); and `expected_files`, each with `path` and `why`. A plan with no
criterion, a check outside the three, a blank `how`, a missing field or an
absolute, backslash, `..` or repeated path (`./a` and `a` are one), a
criterion with a line break, or a plan over the one limit on its length is an
error outcome, routed like any step error.
No field has a limit of its own, nor has the number of criteria or files. The
limit is on the plan as a whole, against runaway output only: 100,000
characters, counted on the record as compact JSON. A plan over it goes back to
the planner once, told the size it had and the size allowed (the
`engine.output_contract_retry` event's reason is `plan_too_long`, with the
sizes in `refusal`); a second one over it blocks the task, with both numbers in
the reason. The planner is asked for short explanations: a `why` is a sentence
or two, saying what is checked and where, not how to build it.
`accept` is an optional list of paths. After the step Foreman also refuses
(blocks the task, with an `engine.plan_refused` event, applying and freezing
nothing) a plan with a `test` check naming a file that is not the planner's own
(a file its steps' commits wrote that the default branch did not have, in any
number of commits and including those of a refused plan, or one an earlier plan
froze; the name may be in backticks or quotes, with `./`, or followed by a
colon), a step whose commits modified a file the default branch had, unless
this task froze it, an `accept` of a file that is not a touched frozen file,
and a criterion marked not `added` that is not, as normalised text, one the
task lists. What the default branch had is read where the branch took it in:
the merge bases of the default branch with the branch head when the step
started and when it ended (all of them, when a criss-cross history has
several). A file any of them has is not the planner's, whether it was there
before the task or the step merged or fast-forwarded it in; the default
branch's current head is never read, so a file it gained that the branch has
not taken stays the planner's. A file this task froze is the planner's to
rewrite only while the default branch has neither added nor changed it since
the base its pin was taken against; otherwise the planner may leave it as the
clean three-way merge of the two (the content the freeze's rule allows),
`accept` it, or ask, and any other content, a restore of its old version
included, is refused, naming the file, for it would drop the default branch's
version.

**What Foreman does when the planner step completes.**
- A task **without** criteria takes the plan's as its acceptance criteria, so
  `no_criteria` stops holding.
- A task **with** criteria keeps them exactly as filed. The plan adds a
  criterion only when the planner marks it `added` (the filer's list left
  something the task needs unchecked) and it is not already listed (equal as
  normalised text); those lines are appended in the style the criteria were
  filed in (bulleted or one per line). A person can edit the criteria afterwards.
- It records an `engine.plan_recorded` event (counts, whether it set the
  criteria, the criteria it added) and a line in the Activity: "Planned: 4
  criteria, 3 checks, 5 expected files" (a check is a criterion checked by a
  test or a command).
- The plan stays with the step's run. The developer's and the reviewers'
  prompts receive it as the `{plan}` placeholder (the checks and the expected
  files, with why each will change): the shipped `developer` and
  `code_reviewer` have it, and a project's own copy of a role that lacks the
  placeholder has the text added before its completion instructions. Every
  criterion, how it is checked, every frozen file and every expected path is
  given whole. When the text is over 16,000 characters only the longest
  explanations (`why`) are shortened, to no less than 200 characters, and each
  ends "… (shortened)". The planner's summary and reasoning are
  never an input, and the planner is not given a plan.
- Only an applied plan (one with an `engine.plan_recorded` event) is read back
  as the plan, for prompts and the task page; a refused one is not.
- The task page's criteria list is the task's own criteria, as filed (so every
  one is shown, one a person added after the plan too), with the plan's check
  attached to each by its normalised text and a muted word for who wrote it
  (filed or planner: the first plan that set the criteria, and every plan's
  added list, decide, not the latest plan); a criterion the plan has no check
  for shows none. Beside each is what the latest review said of it, when the
  review names it. "Files the plan expects" lists the expected files.

**The plan's checks must fail first.** When the project has a
`chosen_tests_command`, Foreman runs the plan's `test` checks on the planner's
commit, before it applies the plan
(`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`). When one passed, was
skipped or did not run, the plan is not applied (`engine.plan_sent_back`): the
planner's step runs again, told which, as one more visit of the step. At its cap
the task blocks, and the reason names the checks. How each check failed is kept
with the fact `tests.plan_checks_before` and given to the reviewer, who judges
whether it failed for want of the change. Without the setting, or when Foreman
cannot tell, the task goes on and its page and the reviewer say that the checks
were not shown to fail. A plan made again after the work began is applied
without a run. Commands for pytest, unittest and vitest, and the names a test
file may have: `docs/guide/checks-that-fail-before-the-work.md`.

**The plan's checks must run.** After the test command, Foreman looks up each
`test` check of the applied plan, by its name, in the JUnit reports of that run
(`docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`). A check that failed,
was skipped (`xfail` and `todo` too) or is not in the report fails the test
step, even when the command exited 0. The task goes back to `develop` with
each such check and what happened to it. A task without a plan, or whose plan
has no `test` check, is not affected.

| Tool | The plan writes | What is matched |
|---|---|---|
| pytest | `tests/test_x.py::TestShop::test_a` | every set of parameters of it; `test_a[1-x]` only that one |
| unittest with unittest-xml-reporting | `tests/test_x.py::ShopTests::test_a` (or `ShopTests.test_a`) | also when discovered with `-s tests`; its subtests; the cases `parameterized` makes, and the classes of `parameterized_class` (`ShopTests_0`) |
| vitest | `src/x.test.jsx::Shop > says so`, or the last title | also when it runs in a folder such as `frontend/`; `adds %i to %i` is each of its cases |

A class, a `describe` title or a file alone stands for every test in it.

When Foreman cannot tell whether a check ran, it says so and why: in the step's
result, to the reviewer (who is asked to run the check), on the task's Checks
tab and beside the merge's decision. The task goes on, and nothing says that
the check passed. What you can do:

- *"the test command wrote no report"*: have `test_command` write one
  ([How many tests ran](#how-many-tests-ran));
- *"no test of the reports can be traced to a … file"*: the tool names its
  tests in a way Foreman does not know. Have it write each test's file, as the
  `file` or the `classname` of its case;
- *"not every report was read"*: a worker sends back at most 200 files and
  4 MB. Write fewer files, or run the tests on the server (`tests_run_on`);
- *"no test of the file is called …"*: the plan's name is not the test's. See
  whether one of the file's tests is the check;
- *"… under another class or title than …"*: the test ran and passed, and the
  class or `describe` the plan names is not certain to be its own: the name is
  written differently, or it is a base class whose test ran in a class that
  inherits it. See whether it is the check.

When a check is absent for a reason nobody can change on the branch (the
project's `test_command` does not run its file), the developer is told to ask.
Correct the setting, or move the task on yourself with
`foreman task move <task> --to <step> --reason ...`; at the merge step the
check to pass over is `proof`.

**Turning it on for a project.** The route names the label `unclear`, and a
project may only run a workflow whose routes name labels it has, so name it
first, then set the workflow:

```
foreman config <project-id> --set labels='{"unclear": "needs planning before it is built"}'
foreman config <project-id> --set workflow_id=development_planned
```

(Keep any labels the project already names in the first command.) A task that is sent back from review goes to `develop`, not to `plan`.

### Freezing what a step committed

A workflow step may set `freeze = true`. Only a step whose role commits can
(an agent role with `run_scope = "branch"` and a tool that changes a file).

```toml
[[steps]]
id = "plan"
role = "planner"
freeze = true
```

When a freezing step ends with any outcome but `error`, the files its own
commits added or changed (renames count both paths; the same list the write
scope check uses) are frozen for the task: each is kept on the task as the
content it was frozen at (a hidden reference keeps it in the repository), with
the commit and the step. A step that is blocked by its write scope, or ends in
`error`, freezes nothing, and is not a touch either. Each freeze is an
`engine.files_frozen` event and a line in the task's Activity ("Froze 3
files"). The task page lists the frozen files, the step and the commit, in a
muted list inside the acceptance criteria area, with the touched ones marked.

**Whether a frozen file was touched is judged by its content, whenever it is
asked**, never from who committed what. A frozen file is untouched when its
content equals what was frozen when the default branch has not changed that file
since the freeze. When it has, the file is untouched only if it equals the clean
three-way merge of what was frozen with the default branch's change
(`git merge-file`): so a branch that takes the default branch's edit to a frozen
file, by merge or by rebase, is untouched, and one that keeps its own frozen
version over that edit is touched (the merge would revert the default branch's
change unseen). Anything else is touched: an edit, a deletion, a change of the
file's mode, a conflict resolved to either side, and a file the default branch
renamed or deleted (a rename counts, so a person accepts it or the freezing step
freezes again). A rewritten branch, a step blocked before it
was accounted, an unblock that starts the workflow over and a merge resolved to
one side cannot hide a change, because nothing depends on the commits' history.
`frozen_touched` is computed this way when a route asks and when the merge step
runs; the task keeps the step that was running when a file was first seen
touched, only to name it in messages. Both the content at the branch head and the
uncommitted content in the task's worktree are judged, and a file is touched if
either fails the rule: an uncommitted restore does not hide a committed change,
and an uncommitted change counts like a committed one (it is not a write-scope
violation). The merge judges the commit it lands (the approved one, when a gate
approved one). A touch is named "noticed after step X": the step running when it
was seen, not always the step that changed it.
The step that changed it is not blocked by its write scope for that file; a new
touch is an `engine.frozen_touched` event and a line in the Activity, and a
route on the fact can send the task back or to a question:

```toml
[[transitions]]
from = "develop"
trigger = "completion:done"
to = "plan"
when = ["frozen_touched"]

[[transitions]]
from = "develop"
trigger = "completion:done"
to = "test"
```

**Freezing again.** A later visit of the freezing step freezes the files its
own commits changed, at their new content, and joins them to the set. It does
not accept a touch it did not itself commit again: a frozen file another step
changed stays touched, and the Activity line says so ("Froze again 1 file:
b.md; touched files stay touched: a.md"). The freezing step's prompt carries
the touched files with the diff since the freeze (the `{frozen_changes}`
placeholder; a role template without it gets the text appended), so a task sent
back to it can judge each change: commit the version it stands by, or leave it
for a person. Only a step that sets `freeze` is given this; another role gets at
most the list of frozen files in `{plan}`.

**A person accepts a change.** When a change to a frozen file is right:

```bash
foreman task accept-frozen <task> [--path P ...]            # shows the touched files and the head
foreman task accept-frozen <task> [--path P ...] --head <sha>   # accepts what that head holds
```

(or the API, `POST /api/v1/tasks/<id>/accept-frozen` with `{"paths": [...],
"expected_head": "<sha>"}`, or Accept on the file in the task page's frozen list,
which sends the head it showed; its "Accept all" names the files it showed) makes the content the branch head holds of the
touched files, or of the `--path` ones, what is frozen, recorded with who
and when (an `human.frozen_accepted` event and an Activity line naming the
files). It names the head the person looked at: a branch that moved since is
refused ("the branch moved since you looked"), so nobody accepts content they
did not see. A change that is only in the worktree, not committed, is refused
("commit it first"). Only the frozen record is written, and only if it is as it
was read, so an acceptance cannot write over the engine. It survives an unblock;
a later change is touched again. Unblock a task blocked at the merge
afterwards. This replaces the merge waiver as the way to clear the merge refusal
for frozen files (a `frozen_files_touched` waiver still clears the commit it
names).

A workflow is refused when:

- a step after a freezing step has a role whose write scope can cover the
  freezing role's scope (`"all"`, a role that declares none, or patterns that
  may overlap) and the workflow has no route on `frozen_touched` from that step.
  Steps before the freezing step count as after it too, since every unblock
  restarts the workflow at its first step. The message names the steps. Giving
  the later role a scope that cannot overlap (`["src/**"]` against
  `["docs/**"]`), or `"none"`, needs no route;
- a route on `frozen_touched` leads to the merge or a step after it, unless it
  goes to a human gate: the merge's refusal is not what decides. Walking forward
  from its target through built-in steps and their routes counts: a route to a
  test step whose success goes on to the merge is refused, unless an agent step
  or a human gate comes first;
- a route on `frozen_touched` is from a step no freezing step can precede.

**The merge refuses a branch where `frozen_touched` holds**, whether or not the
completion guard is on, as it refuses one without completion proof: the task is
blocked at the merge with the files and the step that changed them named
(`engine.completion_guard`, with the touched files in the event). To clear it,
send the task back to the step that froze them (its next freeze, with the files
committed again, lets the change go), or accept the change as above and unblock
the task.

### Moving up a role's models

Give a role its models, cheapest first, and how many failures of its own work
on one model it takes to move to the next (ADR-0041; also in Settings › Roles,
for the workspace's roles and a project's own):

```toml
[agent]
model_ladder = ["claude-sonnet-5-5", "claude-opus-5-5"]
escalate_after = 2   # failures on one model before the next; default 2
```

One model (or `model`) never moves up; none uses the project's default.

A step moves up only after `escalate_after` failures of its own work on its
model: its run ended without a result, the review sent the work back with an
S1 or S2 finding, or the tests failed after it. These never count: an engine
restart, a Stop, a send-back after a conflict, tests that fail right after the
merge step brought the branch up to date, a wait for usage limits, an
infrastructure error, a run stopped by a cost or time limit, and a reviewer
that approved unread. Those block the task for a person as before, or run the
step again without counting. After `escalate_after` failures on the last model
the task blocks for a person with the reason. The counts are kept on the task
per step and model; unblocking or reopening the task starts them over. A step
that moves up still has a visit limit: `max_step_visits` plus
`escalate_after` × its number of models.

Every move up is a line in the task's Activity ("Develop moves up to
claude-opus-5-5 · the review sent it back twice"), and `foreman outcomes`
compares models.

### Per-task overrides

A manager differentiates dispatch per task:

```bash
foreman task add <project> --title ... --criteria ...
foreman task override <task-id> --step develop=MiniMax-M2 --ladder-start claude-opus-5-5
```

**Model resolution precedence** (`resolve_step_model_selection`):

1. A model pinned for the step (`--step`): it runs on every visit and never
   moves up.
2. The role's models: the step starts on the task's start model
   (`--ladder-start MODEL`; the role's first when it does not list it) and
   moves up after `escalate_after` failures of its own work on each.
3. Role `model`.
4. Project `default_model` setting.
5. `None` (harness default).

Every agent step emits `workflow.model_selected` with `{step, model,
visit_count, source}` where `source` is `override|ladder|role|project_default`.

> Ladder rungs share one role's `[agent.env]`. If different rungs need different
> endpoints, model them as **different roles per step**, not per-model env maps.
> See `docs/adr/ADR-0009` and `ADR-0010`.

---

## 10. Completion evidence, declared merge requirements & the proof gate

Before a decision role reviews — and before a merge — the engine builds a
**completion evidence** object: changed files, branch diff stat, criteria
checklist, builtin test result, and a `proof_status` of
`pending | passed | failed` (ADR-0018). It is built **only for decision roles**
and is rebuilt afresh for each review and merge.

### Declared merge requirements (`requires`, ADR-0053 decision 3)

A workflow's `_builtin:merge` step declares the ledger-backed requirements it
needs in `requires`, naming entries from the closed registry
(`foreman/domain/merge_requirements.py`; no expression language):

```toml
[[steps]]
id = "merge"
role = "_builtin:merge"
requires = ["tests_passed", "code_review"]
```

| Requirement | Ledger facts read | Lowest level | Policy allowed |
|---|---|---|---|
| `tests_passed` | `tests.result`, with the `tests.plan_checks` of its run | `engine_ran` | No |
| `code_review` | `review.verdict` (`code`) | `agent_said` | No |
| `security_review` | `review.verdict` (`security`) | `agent_said` | No |
| `merge_approved` | `gate.decision` | `person_said` | Yes (at `person_said`, via a `policy` transition) |

A workflow may ask for a higher establishment level than the registry's floor
(e.g. `"code_review:person_said"` or `{ name = "code_review", level = "person_said" }`,
ordered `engine_ran > engine_saw > person_said > worker_said > agent_said`),
never a lower one: asking for a lower level is refused when loaded and when
saved.

A merge always rests on passed tests (ADR-0053 decision 4), so a merge step's
`requires` must name `tests_passed`: `[]`, or a list without it, is refused
when the workflow is saved, naming what is missing. A stored workflow that was
saved so before this was checked still loads, and the project's other
workflows go on, but no task starts with it: the task is blocked with the
reason. A task that had already started with one is stopped at its merge by the
check `tests_not_required`. It keeps the workflow it started with, so correct
the workflow and file the work as a new task, or, if the tests passed on the
commit, pass over that check by name (§14); the tests are read all the same.

`merge_approved` is met only by a decision at a gate before the merge: a human
gate whose approval leads to the merge step directly or through built-in steps
alone. The approval of a plan does not count. The latest decision about the
commit counts, at whichever of those gates: a denial takes away an earlier
approval of the same commit, a person's or a setting's, until it is approved
again. A decision about another commit changes nothing. A workflow whose merge
step names `merge_approved` while no such gate leads to it (there is none, or an
agent's step comes between the approval and the merge), or asks for it at a
level above `person_said`, could never merge: it is refused when it is saved,
and the refusal says between which steps the gate is missing. One stored
before this was checked is treated as one without the tests: it loads, and no
task starts with it.

Shipped workflows declare what the guard required of them before:

| Shipped workflow | Merge step `requires` |
|---|---|
| `development` | `["tests_passed", "code_review"]` |
| `development_planned` | `["tests_passed", "code_review"]` |
| `development_tiered` | `["tests_passed", "code_review"]` |
| `development_secure` | `["tests_passed", "code_review", "security_review"]` |

A stored project or workspace workflow whose merge step omits `requires` is
given the list the old rules would have applied to it when loaded (by one
function, `legacy_merge_requirements`), and saving the workflow writes the
list out into the stored TOML. The list includes a security review when one of
the workflow's roles does one, so such a workflow is refused when it is loaded
without its roles.

The merge-time **completion guard** (`completion_guard_enabled`, default on)
evaluates the declared requirements against the ledger of facts for the commit
to be merged (naming no workflow, step, or review kind in code), and records
its evaluation as a `merge.guard` fact (`engine_ran`) showing each requirement,
the fact or policy that met it and at what level, or who passed it over.
`foreman task timeline` displays which requirements were met by what the engine
ran or saw (`Met by engine:`) and which by what was said (`Met by said:` /
`Passed over:`).

Four repository and task-state checks that do not read the `facts` ledger stay
unchanged outside `requires`:

- `frozen_files_touched`: files frozen by an earlier step changed after the freeze (for every task type, even with `completion_guard_enabled = false`),
- `no_code_delta`: an implementation task (`feature`/`fix`/`refactor`) whose branch has no file changes,
- `docs_only_impl_task`: an implementation task whose change is only documentation or tests, and
- `missing_acceptance_criteria`: an implementation task with no acceptance criteria.

Implementation-task scoping (`feature`/`fix`/`refactor`) applies to the
declared requirements as before so existing projects see no change in merge
decisions.

A blocked guard emits `engine.completion_guard` and raises an
`engine.attention_needed` supervision turn tagged `evidence_failed` (when the
proof gate failed) or `task_blocked`. A person can pass over a criteria-based block
with `foreman waive-merge`, and any of the guard's checks, by its name, with
`foreman task move --to merge --pass-over CHECK` (§14).

### Acceptance criteria

An approving code review of the branch head covers a task's acceptance
criteria. Nothing else checks them: until the review approves, each criterion
is recorded as `unverified` and the proof is pending. An approval of an older
commit does not cover them, nor does one of other criteria: the verdict
records the criteria its review was given when it started, and the merge
compares them with the task's as they are then. When they differ (blank lines
and trailing spaces aside), also when you edited them while the review ran,
the task goes from its merge back through the test step to its review
(`completion:updated`), not to development, and the reviewer is shown what
changed. A workflow with no such route keeps the task at its merge, and its
reason gives the command that moves it to the review. The criteria judge, an optional model call that
marked each criterion, was removed on 2026-11-19 (ADR-0010 amendment);
evidence it recorded still loads and shows as it was.

---

## 11. Tiered review

`development_tiered` spends frontier tokens only on hard cases:

```
develop → triage
triage  --approve--> test
triage  --deny-----> develop (carry reason)
triage  --escalate-> review            (frontier_reviewer)
review  --approve--> test
review  --deny/steer-> develop (carry reason)
test/merge/done identical to development (including completion:conflict)
```

- `triage_reviewer` is a cheap decision role. It reads the evidence block plus a
  curated `{completion_diff}` and returns exactly `APPROVE`, `DENY: <reason>`,
  or `ESCALATE: <why this needs the senior reviewer>`. It is told to escalate
  (never approve) when unsure or when the diff is security-sensitive.
- `frontier_reviewer` is a **tool-less** decision role: it adjudicates purely
  from the curated payload (task + criteria + evidence + `{completion_diff}` +
  developer summary) and returns `APPROVE` / `DENY:` / `STEER:`.

The diff payload is capped by `review_diff_max_chars` (default 16000, head/tail
truncated) and is injected **only** into `extract_decision` roles. The agentic
`code_reviewer` stays available as the tool-enabled escape hatch.

---

## 12. The meta-agent (manager) & supervision

The meta-agent is a durable, store-backed chat session per project — the primary
human↔manager interface, intended to seat a **frontier** model that plans
interactively, promotes plans into tasks, and assigns them to cheaper workers.

### Persistence & state

- Sessions and turns persist in the database (`meta_sessions`, `meta_turns`,
  migration 11). History survives dashboard restarts.
- Every turn is prefixed with a freshly regenerated **state header** — a compact
  snapshot of project/workflow/autonomy, sprint list + task counts, the active
  sprint's task table (id, status, type, title, model override, truncated
  blocked reason), pending gates, and the last few noteworthy events. It states
  explicitly: *trust this over your memory of earlier turns.*
- The first turn of a session injects the **operating contract**: the read
  commands, the proposal format, and the hard rules. The manager changes
  nothing itself (ADR-0022): it proposes with `foreman proposal create`, and a
  person confirms. Inside its session (`FOREMAN_MANAGER_SESSION` is set) every
  other state-changing `foreman` command is refused.
- The person's message and an empty reply marked `in_progress` are stored
  *before* the model is invoked. The reply is saved as it grows (at most once a
  second), so anyone with the side bar open sees it being written, and is
  completed when the turn ends, flagged `interrupted` if it broke off. A
  dashboard that starts marks a reply left `in_progress` as interrupted
  (ADR-0022, 2026-11-18).
- One message at a time: while a reply is being written, another message,
  a supervision turn and clearing the conversation are refused.
- The manager's process is killed when its turn ends, however it ends.
- **Start a new conversation** forgets the conversation and declines the
  proposals still waiting in the project. The dialog says how many.
- The manager model is set by the `meta_agent_model` project setting (`--model`;
  empty → harness default).

### Supervision turns (engine → manager)

When the engine needs a decision it raises **one** `engine.attention_needed`
event. Triggers:

| Trigger | Raised when |
|---|---|
| `task_blocked` | a task transitions to blocked (gate, branch violation, signal.blocker, …) |
| `evidence_failed` | a completion/merge guard block where `proof_status` is `failed` |
| `loop_limit` | a task exceeds `max_step_visits` |
| `new_code_refused` | Foreman's own code changed and its engine cannot start with it, so it goes on with the old code |
| `definitions_unusable` | a stored role or workflow cannot be used, so nothing runs for the project until it is corrected |
| `sprint_resolved` | a sprint finishes and the engine stops (supervised/directed handoff, or no further work) |
| `day_limit` | the project spent what it may in a day while the manager is in charge; told once for each day and limit |
| `ci_failed` | CI failed on a commit of the default branch; told once for each commit |
| `ci_unread` | CI of the default branch could not be read for an hour; told once until it is read again |

The dashboard (or an operator) calls
`POST /api/projects/{id}/meta/supervise` with `{ "event_id": ... }`. The engine
builds a compact **attention digest** (`foreman/manager/digest.py`) and runs one
supervision turn through the persisted session:

- the turn is flagged `origin="supervision"`,
- the consumed `event_id` is recorded; a replayed event is rejected with **409**,
- in every project the digest asks the manager to answer or propose; in
  **`directed`** projects it also says it may not run state-mutating commands.

### Proposals: the manager proposes, a person confirms

A proposal is a reason and an ordered list of operations: `create_sprint`,
`edit_sprint`, `activate_sprint`, `finish_sprint`, `file_task`, `accept_task`,
`decline_task`, `plan_tasks`, `unplan_task`, `edit_task`, `block_task`,
`unblock_task`, `cancel_task`, `send_back`, `approve_gate`, `answer_question`,
`accept_findings`, `decline_findings` (ADR-0022 lists the
fields). `create_sprint`, `file_task` and `add_task` take a `ref`, a name that
later operations of the same proposal use wherever they take a sprint or task
id. One proposal can create a sprint and add tasks to it, or file tasks and
plan them into it.

`answer_question` answers the question an agent asked (`task_id`, and `option`,
`text` or both) and says what it is `about`: `"work"`, how the work is done, or
`"product"`, what the product does. `accept_findings` (`finding_ids`, `title?`)
accepts findings into one new fix task, and `decline_findings` (`finding_ids`,
`reason`) declines them; findings are named by key. Confirming one does what
`foreman task answer`, `foreman finding accept` and `foreman finding decline`
do. It is refused when the question was answered or replaced, or a finding was
decided, after the proposal was made.

```bash
foreman proposal create <project> --json proposal.json   # or --json - for stdin
foreman proposal list <project> [--state proposed,failed] [--json]
foreman proposal show <proposal-id>
foreman proposal confirm <proposal-id>     # applies it, whole or not at all
foreman proposal decline <proposal-id>
```

`create` checks every operation in order against the project as it is now and
stores nothing if one is refused, saying which and why. `confirm` applies them
in order in one transaction, as you; if one is refused because the project
moved on, nothing is applied and the proposal is marked `failed` with the
reason. In the dashboard a proposal appears as a card in the manager side bar
with **Not now** and **Confirm**.

### The manager in charge

An owner of a project or an administrator can put the manager in charge of it,
for a goal, until a time and up to a daily cost. It then decides some things at
once, under its own name, and asks for the rest.
[The manager in charge](guide/the-manager-in-charge.md) says which.

```bash
foreman manager charge <project> --goal "..." --sprint <sprint-id> [--sprint ...] \
  --until <time|finished> --daily-limit <dollars>
foreman manager show <project> [--limit N] [--json]   # the terms, today's spending, what it decided and why
foreman manager change <project> [--goal ...] [--sprint ...] [--until ...] [--daily-limit ...]
foreman manager end <project> [--reason "..."]
foreman manager shell <project> [--print]             # a terminal to run `claude` in, under the same mandate
```

Auto-invocation policy (poll-and-call vs. a human button) is a frontend/ops
concern — the backend only provides the endpoint.

### CI on the default branch

Merges rest on Foreman's own test step, so CI can fail on the default branch
unnoticed. For a project whose remote is at github.com, its resident engine
reads what CI said of each commit it sees pushed there, and tells a person when
it failed. No task waits for it, and it proves nothing for a task.
[CI on the default branch](guide/ci-on-the-default-branch.md) says what is
read, how often, how to switch it off and how to name a token.

```bash
foreman ci show <project> [--limit N] [--json]   # whether CI passes, what waits, and the last commits; asks no forge
foreman ci aside <project> [--commit <sha>] [--reason "..."]   # the failure no longer waits for a person; it stays on record
```

`foreman config <project>` says the same in a line, or why CI is not read.

---

## 13. Autonomy & task selection

Two related knobs:

- **`Project.autonomy_level`** (`directed` / `supervised` / `autonomous`)
  governs how far the engine advances on its own:
  - **`sprint_completion`** setting (`human` / `auto`; in the dashboard,
    "Finishing a sprint: A user / Foreman, which starts the next", under
    Approvals). It alone
    decides who finishes a sprint (ADR-0025 amendment); the autonomy level
    no longer does.
  - `human` (the default) — the engine never finishes a sprint. When every
    task is `done` or `cancelled` the sprint stays
    `active`, the pass stops with `sprint_resolved`, and one `sprint_resolved`
    attention turn (with `engine.sprint_ready`) says it is ready to be
    finished. Both are the sprint's own records, not a task's (ADR-0037).
    The sprint page's State reads "Ready to finish" from its tasks, whether
    an engine runs or not, and Needs you lists it with a Finish button. Later passes
    over the same resolved sprint add nothing; a task added to it is run,
    and the turn is raised again once it is resolved. A person finishes the
    sprint (dashboard "Finish sprint", `foreman sprint
    complete`, or a confirmed `finish_sprint` proposal). The next planned
    sprint then waits for a person to activate it ("Activate sprint",
    `foreman sprint activate`, or Start on the engine row when no sprint is
    active): the engine never starts a planned sprint on its own (owner,
    2026-11-21), so a sprint created while it runs stays planned until its
    tasks are planned and someone starts it.
  - `auto` — completes the resolved sprint (`engine.sprint_completed`),
    activates the next planned sprint and keeps going; when there is none it
    stops `idle` with the `sprint_resolved` turn.
- **`task_selection_mode`** setting (`directed` / `autonomous`; in the
  dashboard, "Unplanned backlog work: Never started / Started by Foreman"): what a person planned
  into the active sprint always runs first. In `autonomous` mode, when nothing
  planned can run, the engine takes the next accepted backlog task into the
  active sprint itself (higher priority first, then the order filed), up to
  `max_autonomous_tasks` per sprint. It never takes a request, which is work
  an agent or another system filed that no person has accepted, and it
  invents no tasks (ADR-0028).

When a sprint resolves and the engine stops (a directed or supervised sprint
left active for a person, or one Foreman finished with no further sprint), it raises a
`sprint_resolved` supervision turn so the manager can decide the next move.

---

## 14. The policy matrix, human gates & merge waivers

### The policy matrix

Autonomy in Foreman is a policy, not a mode. One matrix
(`foreman/domain/policy.py`, ADR-0014) answers every question of the form "does a
person do this?":

| Decision | Values | Default | What it governs |
| --- | --- | --- | --- |
| `triage` | `auto`, `human` | `human` | whether work filed through the intake API (§25) is runnable on arrival, or waits in `triage` for a person |
| `plan_approval` | `auto`, `human` | `human` | who confirms a plan the manager proposes (Plan this sprint, Split into smaller tasks), and a workflow gate that names it |
| `merge_approval` | `auto`, `human` | `auto` (a new project is created with `human`) | the merge gate every shipped workflow ends in |
| `notification` | `none`, `attention`, `all` | `attention` | how much a project wants to be told: nothing, attention turns and human gates, or those plus task completions |

Each decision is resolved from three layers, **most specific first**:

1. **the task's override** — `executor_overrides.policy` (any decision), or the
   older `executor_overrides.gates` (the two gate decisions only),
2. **a task-type rule** — the `policy_rules` setting, shaped
   `{"<task_type>": {"<decision>": "<value>"}}`,
3. **the project default** — the setting named after the decision, else the
   built-in default from the table above.

```bash
# A project that merges docs unattended but wants a person on features:
foreman config <project-id> --set merge_approval=human
foreman config <project-id> --set policy_rules='{"docs": {"merge_approval": "auto"}}'

# One task that must not merge without a person, whatever the project says:
foreman task override <task-id> --gate merge_approval=human
```

`foreman config <project-id>` prints the resolved matrix and its rules.
`policy_rules` is validated on write: an unknown task type, decision, or value
is refused there rather than ignored at run time.

Resolution records **where** each value came from — `task_override`,
`task_type_rule` (plus the type), `project_default`, or `built_in_default`.
Every task's first step writes one `policy.resolved` event carrying all four
decisions with their sources, so the audit trail answers why a person was or
was not asked. `GET /api/projects/{id}/policy` returns the same thing, and
`?task_id=` adds the resolution for one task; the dashboard's task drawer shows
it, and the settings panel edits the defaults and the rules.

The `notification` value is stamped as `notify` on each announceable event and
drives a durable delivery queue. `attention` sends engine attention requests
and human gates; `all` adds task completion; `none` queues nothing.

Configure a webhook destination by project:

```bash
foreman notify add <project> --name ops \
  --url https://hooks.example.test/foreman \
  --secret-env FOREMAN_WEBHOOK_SECRET
foreman notify test <project> ops
foreman notify list <project>
foreman notify deliveries <project> [--status pending|delivered|failed]
foreman notify remove <project> ops
```

`--header 'Name: value'` adds a static request header and may be repeated.
`--secret-env` stores only an environment-variable name; when set, each send
reads the key from that variable and adds an HMAC-SHA256 signature. Every
process that drains deliveries must have the variable in its environment.

**What reaches a destination.** Under `attention` (the default), each of
these moments queues one notice per destination; `all` adds a task reaching
done:

| Moment | Event | The notice's answer |
| --- | --- | --- |
| a task the engine blocked: a step whose outcome no transition handles, a built-in step that blocked (the merge, the completion guard), a blocker signal, an engine error, a limit | `engine.attention_needed` (`task_blocked`, `evidence_failed`) | `foreman task unblock <key>`, or the task's page |
| a task waiting at a human gate (`merge_approval`, `plan_approval`) | `workflow.paused` (`human_gate`) | `foreman approve <key>` (or `foreman deny <key>`), or the task's page |
| a question an agent asked a person | `workflow.paused` (`question`) | `foreman task answer <key> --option <1-n>` when the question has options, `foreman task answer <key> --text "..."` when it has none, or the task's page |
| Foreman's own code changed and the engine cannot start with it | `engine.attention_needed` (`new_code_refused`) | what `foreman serve <project> --check` says is in the way, often `foreman db migrate` |
| a stored role or workflow cannot be used, so nothing runs for the project | `engine.attention_needed` (`definitions_unusable`) | `foreman engine status <project>`, which says which and why, or the project's workflow settings |
| a sprint with no task left to run, left open for a person | `engine.attention_needed` (`sprint_resolved`) | `foreman sprint complete <sprint>`, or the sprint's page |
| a sprint Foreman finished (`sprint_completion = "auto"`) with no sprint after it | `engine.attention_needed` (`sprint_resolved`) | `foreman sprint add <project> ...`, or the project's page |
| work an agent filed, waiting for triage | `engine.attention_needed` (`triage`) | `foreman backlog list <project>`, or the task's page |
| CI failed on a commit of the default branch: the commit, the tasks merged with it and the jobs that failed | `engine.attention_needed` (`ci_failed`) | a later pass ends it; `foreman ci aside <project>`, or the project's page |
| CI of the default branch could not be read for an hour | `engine.attention_needed` (`ci_unread`) | `foreman ci show <project>`, which says why, or the project's settings |

A block a person made (`foreman task block`) and the engine waiting out a
backend's usage window are not announced: nobody else needs telling. One
block is told once: a step's run raises at most one attention turn, however
many paths see the block (the merge blocking, then the workflow finding no
transition for it).

Each notice says, by itself, what waits, why, and what answers it. The JSON
body carries `text`, ready to show as it is:

```text
Blocked: FOR-12 Add the export
Reason: Missing completion marker `TASK_COMPLETE`.
Answer: foreman task unblock FOR-12, or https://foreman.example.org/dashboard/tasks/task-add-the-export
```

and the same in fields: `moment` (`task_blocked`, `human_gate`, `question`,
`sprint_resolved`, `new_code_refused`, `definitions_unusable`, `triage`, `ci_failed`, `ci_unread`, `task_completed`),
`reason`, and `answer`
(`command`, `page`, `url`), beside `summary`, `project`, `task` and the whole
`event`. No free text leaves as it was written: the reason, a question, a
task's title and every text of the event have what reads as a secret hidden
(a database address's password, the login of any other address, a token named
as one or shaped like one; shown as `***`), and a text longer than 300
characters is cut at the end of a line or a word and ends with where the whole
of it is (`foreman task show <key>`). The hiding is a net, not a promise: a
secret nothing marks as one is not recognised. The link is the dashboard's address, read from
`FOREMAN_DASHBOARD_URL` in the environment of the process that runs the
engine; without it a notice names the page's path (`/dashboard/tasks/<id>`).

The orchestrator only queues rows. `foreman serve` sends a bounded batch
between engine passes and `foreman run` drains once before returning, so
receiver latency cannot hold a task open. Failed attempts use exponential
backoff and remain visible in `foreman notify deliveries`; after the fifth
failure the row stays failed and Foreman emits `notification.failed`.

### What the merge gate reads in a review

The merge gate rests on the approving review of the branch head (§10). Foreman
accepts that approval only when the verdict agrees with it: no S1 or S2
finding, each of the task's criteria listed, each one verified or the
reviewer's judgement, and, as the reviewer role's `approve_needs` asks (§7),
each verified criterion resting on a command the review ran (`ran`), or on one
it ran or a file it read (`checked`, the default). A criterion resting only on
the developer's report is not verified, and a command the verdict cites that
the review did not run ends the step as an error.

### Human gates

A workflow may contain `_builtin:human_gate` steps. A gate step may declare a
`policy` (`merge_approval` or `plan_approval`), which the matrix resolves:

- **`auto`** — the engine approves the gate itself, completes the run with
  outcome `approve`, emits `workflow.gate_auto_approved`, and writes a
  `human_gate_decisions` row with `decided_by="policy:<name>"`.
- **`human`** — the task **pauses** (`workflow.paused`) until a person acts.

Gate steps without a policy always pause. For production projects set
`merge_approval=human` (or override it per task with
`foreman task override <id> --gate merge_approval=human`) so a person
authorizes every merge. Resume a paused gate with:

```bash
foreman approve <task-id> --note "ship it"
foreman deny <task-id> --note "rework error handling"
```

Approve and deny record a decision; they do not run anything. The task moves
to the step the decision leads to and the project's engine continues it. If a
resident engine (`foreman serve`) is running it picks the task up at once. If
none is, the command prints `foreman run <project-id>` to continue, and the
dashboard says the task waits at its step until the engine is started. See ADR-0011.

The dashboard exposes the same via `POST /api/tasks/{id}/approve|deny` and the
gates endpoints.

### Moving a task: a person's override (ADR-0053 decision 2)

A person moves a task where its last outcome did not lead, or past a check
of the merge that refused:

```bash
foreman task move <task-id> --to STEP --reason "..." [--pass-over CHECK ...]
```

or `POST /api/v1/tasks/<id>/move` with `{"to_step", "reason", "pass_over"}`.
The task goes to `STEP` of its own workflow (the one it started with),
queued for the engine, its block cleared and its visit counts and models
started over, as an unblock starts them. The move is recorded in the task's
ledger of moves as an `override`: you, your reason, where the task's last
outcome had led, and each check you passed over (`foreman task show`).

- **Who may**: the task's responsible person, or an owner of the project
  (or an administrator), signed in. Another member and a script's token are
  refused.
- **Refused**: without a reason; while a step of the task runs (stop it
  first); a task that is done, cancelled or in the backlog; a task waiting
  for an answer to its question (answer it); a step that is not in the
  task's workflow (the refusal lists its steps).
- **To the merge step**, the merge's checks still apply. Each check that
  refuses the merge now must be named with `--pass-over CHECK` in the same
  command, or the move is refused with each check's name and reason. A name
  that is not a check, or a check that does not refuse, is refused, and
  checks are passed over only on a move to the merge step. Each check passed
  over is recorded with you and the branch's commit, and the merge step lets
  the merge past it at that commit (by the rule waivers have, below).
- **Past the merge**: whether a move leaves out the merge is read from the
  workflow's graph, whatever the steps are called. When the merge step lies
  between where the task is and where you put it (the target comes after
  the merge and nothing reaches it from the start of the workflow but
  through the merge, and the task cannot reach it without passing through
  the merge; a move back to a step before the merge leaves nothing out), and no merge of the task is on record, the move is recorded as
  passing over the merge, and the task is not merged by Foreman. To the step
  that ends the workflow (`done` in the shipped workflows) the task is closed
  by hand, as `foreman task done` closes one. To a step after the merge (a
  workflow that announces or deploys after it) the task runs on from there,
  and its end says it was not merged: `foreman task show` reads "Finished:
  not merged", naming you and your reason. Moving it back to the merge step
  spends the pass-over: its merge then runs.
- **Where it is checked**: that no step of the task is running is checked
  when the task is read and again in the transaction that writes the move,
  with the task's lease, as the engine's own writes check theirs: the move
  takes the task's lease and gives it back as it is written. A task an
  engine took in between, or whose status, step, step start or last move
  changed since it was read, is refused and nothing is written: what the
  checks of a step that was cut off find is written with the move, never
  before it.

The merge's checks, by name (`foreman task move --help` lists them), in the
order the guard reads them. A check passed over lets through what it names
and nothing more: every other check is still read, and refuses on its own.
The proof (the tests passed on the branch's head, and an approving code review
of the head covers the criteria) is three checks, so that each part of it you
pass over is named in the ledger: `missing_acceptance_criteria`,
`tests_not_run` and `proof` for the rest of it. A task with no criteria whose
tests never ran is refused by both of the first two, and passing over one
leaves the other refusing. Each refusal is headed by its own check (the
missing criteria, the tests that have not run, or what else the proof
lacks) and says nothing of a part passed over; a blocked merge says the
most pressing part that refuses first.

| Check | Passing it over lets through |
|---|---|
| `frozen_files_touched` | files an earlier step froze, changed after the freeze (for every kind of task, whatever the completion guard's setting) |
| `tests_not_required` | a workflow whose merge step does not require passed tests, for every kind of task; the tests are read all the same, and refuse by their own name |
| `no_code_delta` | a feature, fix or refactor task whose branch has no file changes |
| `docs_only_impl_task` | a feature, fix or refactor task whose change is only documentation or tests |
| `missing_acceptance_criteria` | a feature, fix or refactor task with no acceptance criteria, and nothing else of its proof |
| `tests_not_run` | a feature, fix or refactor task whose tests have not run at all; not tests that failed, nor tests that ran on an older commit or with uncommitted changes |
| `proof` | the rest of the proof: tests that failed, or ran on an older commit than the branch's head or with uncommitted changes, a code review's approval of an older commit, acceptance criteria no approving review covers yet; not missing criteria, criteria changed after an approval, nor tests that never ran |
| `code_review` | a code review whose outcome is not an approval, or no code review |
| `security_review` | a security review the task's workflow declares whose outcome is not an approval, or none |
| `criteria_changed` | a code or security review's approval of other acceptance criteria than the task has now; only for the criteria as they are when it is passed over |
| `merge_approved` | a merge approval the task's workflow requires that neither a person nor policy gave for the commit |

A branch whose tests and review are only out of date is not refused: the
merge step sends it to be tested and reviewed again. With the completion
guard off, only `frozen_files_touched` applies.

A task whose acceptance criteria changed after its approval goes back to
review by itself when it reaches its merge. A move straight to the merge is
refused by `criteria_changed`, which you may pass over by name (a typo put
right, say); change the criteria once more and that pass-over no longer
holds.

Tests that ran in a tree with uncommitted changes (`uncommitted: true` on
their result) are not the tests of the branch's head, whether they passed or
failed. The merge step sends such a task to be tested and reviewed again too:
discard or commit the files and unblock it. A move straight to the merge is
refused by `proof`, which you may pass over by name. Do that when the test
command itself always changes files git tracks, since running it again gives
the same mark; the better cure is to commit what it changes, or to stop it
changing them.

**Merge waivers** are the same override for one check, given without moving
the task: `foreman waive-merge <task-id> --project P --type CHECK --reason
"..."` passes over `frozen_files_touched`, `no_code_delta`,
`docs_only_impl_task` or `missing_acceptance_criteria` at the branch's
current commit (for frozen files `foreman task accept-frozen` is the
documented way). It is recorded as an `override` move of the task to the step
it is at, and the task stays where it is: unblock it after. A waiver asks
what a move asks: the task's responsible person or an owner, signed in.
(Before ADR-0053 it was an owner's alone; see
`docs/guide/conflicts-spec-design-code.md`.)

A check passed over, by a waiver or a move, covers the task branch's diff
against the default branch at the commit it was given at. It continues to
hold after `foreman task unblock` even if the default branch moves and is
merged into (or rebased under) the task branch, as long as the branch's own
diff against the default branch stays the same. Any change to the branch's
own content (or a conflict resolution that alters its diff against the
default branch), or revoking it, requires a new one. `foreman revoke-waiver
<waiver-id>` (the waiver's id is its move's id: `foreman task timeline --json`)
revokes what a waiver or a move passed over; the move stays on record. The
waivers given before this release were copied into the ledger by migration 72
and still hold. How it is recorded: `docs/guide/the-ledger-of-moves.md`.

---

## 15. Cost & time gates

Per-task and per-sprint ceilings stop runaway spend. When a ceiling is hit the
task blocks and a gate event fires:

| Setting | Gate event |
|---|---|
| `cost_limit_per_task_usd` | `gate.cost_exceeded` (scope task) |
| `cost_limit_per_sprint_usd` | `gate.cost_exceeded` (scope sprint) |
| `time_limit_per_task_ms` | `gate.time_exceeded` |
| the day's limit of the manager in charge (`foreman manager charge --daily-limit`, no setting) | `gate.day_limit_reached` (scope day): no step starts until tomorrow or until a person raises it; no task blocks, and a step under way finishes |
| `runner_max_cost_usd` | lowers the per-run ceiling a role sets (`[completion] max_cost_usd`); the lower of the two is passed to Claude Code as `--max-budget-usd`, which stops the run when it is reached |

> Third-party Anthropic-compatible endpoints usually report
> `total_cost_usd = 0` while token counts stay accurate. Foreman tracks
> `zero_cost_token_runs` and surfaces it in project/sprint totals so the UI can
> show "tokens (cost unknown for N runs)". USD precision for those endpoints is
> out of scope — do not rely on dollar gates for zero-cost endpoints.

### Backend quota exhaustion

A usage quota running out mid-step (Claude Code's "You've hit your session
limit · resets …" result after a `rate_limit_event` with a status other than
allowed) is an infrastructure condition, not a task failure. The runner raises
`QuotaExhaustedError` with the reset time the backend reported; the retry
loop surfaces it once without spending infrastructure retries; and the
orchestrator **pauses** the task instead of blocking it:

- the task stays `in_progress` with its resume point persisted
  (`workflow_current_step` and the carried output), exactly as a human gate
  persists it, and its step visit is refunded;
- the run is recorded as `failed` with `failure_type="quota"` and an
  `engine.quota_exhausted` event carrying the `backend` and `retry_after`;
- the task lease is released and the checkout restored, so the next pass
  (this engine or another) resumes the task at the same step.

`foreman run` prints the backend and the reset time and exits **75**
(`EX_TEMPFAIL`). `foreman serve` logs `serve.quota_exhausted` with the
`backend` and holds **that backend's** steps until the reset (the reported
time plus a few seconds, clamped to one minute to six hours, or fifteen
minutes when the backend did not say). Only those steps wait, not the project
nor the other backend (FOR-F4, ADR-0051); the engine keeps one wait per
backend:

- a pass goes on with the steps of the other backend and the steps that need
  no model: a task at its tests, its merge or its done step runs them, so an
  approved merge does not wait for the reset;
- a task whose next step is the spent backend's (the role of the step says
  which) waits there, resumable, no visit counted, as the task that hit the
  quota does, and is passed over; a task not started is read by its
  workflow's first step, so a task whose first step is the other backend's
  starts;
- a change to the project (an approval, a command) wakes the engine during
  the wait for another such pass, and the wait ends at the first reset; each
  backend's wait ends at its own (`serve.quota_wait_over`, with the `backend`);
- `foreman engine retry <project> [--backend codex|claude_code]` says "try
  again now": it lifts every backend's wait, or the named one's, for a person
  who has fixed the account or raised the limit, and the next pass runs those
  steps again (`serve.quota_wait_lifted`). A `foreman engine run-task` runs its
  task's agent steps whatever the wait.

`foreman engine status` names each backend the engine waits for, until when,
and the reset the backend reported, and under each the steps that wait for
it: the active sprint's tasks, not paused or blocked, whose next step is an
agent's of that backend ("- codex until … / waits: FOR-13 develop | …"). The
running engine keeps the waits and publishes them in the `backend_waits`
table for that; they are its own, and an engine that starts clears what one
before it left: restarted during a wait, it tries the step again, which costs
one refused call. It records the start and the end of each wait on the
project (`engine.usage_window_spent`, `engine.usage_window_back`, with the
backend, and the person when a retry lifted it).

On the dashboard, the project page's Work row has a line for each wait
("Codex usage limit · until 14:30 · Waiting: FOR-13 Develop") with **Try
again**, which sends the `retry` for that backend
(`POST /api/v1/projects/{id}/engine/commands` with `{"command": "retry",
"backend": "codex"}`; the workspace's `usage_waits` carries the waits). The
line goes when the worker has lifted the wait.

---

## 16. Project settings reference

Set with `foreman config <project-id> --set key=value` (or the dashboard
settings endpoint). Validated by `foreman/domain/settings.py`: an invalid value is
rejected at `--set` time and by the dashboard endpoint, and `foreman run`
refuses to start a project whose stored settings fail validation, naming the
offending value, rather than running on silent defaults.

The same command sets the project's own fields, which are not settings:
`workflow_id`, `default_branch`, `spec_path` and `autonomy_level`
(`foreman config <project-id> --set workflow_id=development_planned`). A workflow
that does not exist, or whose routes name a label or path group the project does
not name, is refused.

| Setting | Default | Meaning |
|---|---|---|
| `task_selection_mode` | `directed` | `directed` / `autonomous` task pickup |
| `max_autonomous_tasks` | 5 | cap on autonomously selected tasks |
| `parallel_tasks` | 1 | how many of the project's tasks may be under way at once (ADR-0051): each holds a place from its start until it is done, cancelled, blocked or waiting for an answer; a task at a gate keeps its place; a blocked or asking task still holds what depends on it or conflicts with it, and a block of the project's scope holds the queue (ADR-0053 decision 6); "Run next" waits for a free place. Above 1, a value at or above `max_live_worktrees` is refused. `docs/guide/several-tasks-at-once.md` |
| `max_parallel_tasks` | 3 | the ceiling on `parallel_tasks` on this server: a project's value above it is cut to it. Host-level |
| `max_step_visits` | 5 | loop-limit per workflow step |
| `max_filings_per_task` | 10 | the most findings, tasks and notes one task's agents may file by signal, over all its runs (0 to 1000; 0 lets them file none; see "What agents may file"); the same number, counted apart, for the resources they report |
| `notes` | `false` | notes for whoever works next (ADR-0053 decision 7, `docs/guide/notes.md`): on, steps receive standing notes about their project, backend, held resources and claiming worker (up to `max_notes_per_step`), and a role that may send `note` is told what a note is for and may write one, and `note_wrong`; off, those signals (and a finding that carries a note) are refused and the prompt is unchanged character for character |
| `note_acceptance` | `reported` | which notes a step may be shown: `reported`, an agent's note at once; `kept`, only those a person kept |
| `max_notes_per_step` | `8` | the most notes one agent step is given, kept ones first, then newest (0 to 100; 0 gives none) |
| `test_command` | `""` | command run by `_builtin:run_tests`; while it is empty, the test step blocks the task for a person |
| `chosen_tests_command` | `""` | the project's own way to run some test files, with `{tests}` where they go (a word of its own, outside quotes), such as `./venv/bin/python -m pytest --continue-on-collection-errors --junitxml="$FOREMAN_TEST_REPORT_DIR/checks.xml" {tests}`: a planner's checks are shown to fail with it before the work starts; empty, they are not run and are said not to have been shown (`docs/guide/checks-that-fail-before-the-work.md`) |
| `test_timeout_seconds` | 1800 | wall-clock cap for `_builtin:run_tests` and for `chosen_tests_command`; the process group is killed on expiry; 0 disables |
| `time_limit_per_run_minutes` | 0 (each role's `timeout_minutes`) | an agent step's wall-clock cap, in minutes: above 0, for every step; 0, each role's own; `off`, no limit at all (see "A step that reaches its time limit") |
| `time_limit_per_task_ms` | 0 (off) | per-task cumulative time cap |
| `cost_limit_per_task_usd` | 0 (off) | per-task cost ceiling |
| `cost_limit_per_sprint_usd` | 0 (off) | per-sprint cost ceiling |
| `runner_max_cost_usd` | unset (role ceiling applies) | per-run cost ceiling; can lower a role's, never raise it |
| `runner_permission_mode` | `auto` | native runner approval policy |
| `event_retention_days` | unset (off) | prune events older than N days at engine start; a sprint's own events and a finding's events are kept |
| `run_retention_days` | unset (off) | prune terminal runs older than N days; gate decisions keep their record with the run link nulled |
| `prompt_retention_days` | unset (off) | null stored prompt text on terminal runs older than N days |
| `max_infra_retries` | 3 | infrastructure retries per agent step; also how many times a step whose worker stopped answering is sent to a worker again |
| `worker_step_lease_seconds` | 180 | how long a worker may be silent before its step is lost and run again (60 to 86400); raise it for a worker on an unreliable link |
| `active_run_recovery_timeout_minutes` | 0 (derived) | stale-run ownership window for crash recovery |
| `context_dir` | `""` | override for `.foreman/` projection dir |
| `worktree_root` | `""` | where per-task worktrees live; empty means `<repo>/.foreman/worktrees` (see §24) |
| `worktree_link_paths` | `[]` | repo-relative paths symlinked from the operator's checkout into every new worktree; shares your environment rather than isolating it (see §24) |
| `max_live_worktrees` | `4` | ceiling on live task worktrees; the engine reclaims clean, idle trees oldest-first to stay under it. `0` disables the cap (§24) |
| `worktree_setup_command` | `""` | shell command run once in each new worktree to build that tree's own environment (§24) |
| `agent_env_passthrough` | `[]` | names of host environment variables given to every agent process on top of the short list all agents get (ADR-0023); for example a database address the tests need |
| `sandbox_allowed_hosts` | `[]` | hosts a review sandbox may reach, as names or `*.example.com`; none by default, `localhost` always works (host-level; §24) |
| `sandbox_read_paths` | `[]` | absolute paths (`~/` allowed) a review sandbox may read although they lie under your home directory or beside the repository: a toolchain, a package cache (host-level; §24) |
| `sandbox_allow_unix_sockets` | `false` | lets a review sandbox's commands create unix sockets, which a browser needs for the screenshots script; the host's `/run` and temporary directories are closed to it (host-level; §24) |
| `sandbox_database_copy` | `false` | gives a review sandbox a copy of this project's records (a database of its own whose address is in `.review/live.url`, dropped when the step ends), without other projects, tokens, notification destinations or the manager's conversations (host-level; §24) |
| `agent_test_postgres` | `false` | gives every agent step of this project a Postgres to test against: a container of the step's own that Foreman starts with Docker or Podman (no network, a unix socket, no trusted role) and removes when the step ends, and a login in it that is not the superuser, as `FOREMAN_TEST_POSTGRES_URL` with `FOREMAN_REQUIRE_POSTGRES=1`, so the Postgres cases fail instead of skipping. A review sandbox reaches it through the socket and no host is opened; a step that cannot be given one is refused; a Codex step is not given one and is told so. The test step on the server has one too, unless the engine was started with a `FOREMAN_TEST_POSTGRES_URL` of its own. Host-level (docs/TESTING.md, "A Postgres for an agent's steps") |
| `steps_run_on` | `engine` | where an agent's step and a `_builtin:command` step (for a task or a sprint) run: `engine` (the engine starts the harness or command itself) or `worker` (the step is sent to a worker, `foreman worker run`; with none running the step waits). Host-level (`docs/guide/workers.md`) |
| `tests_run_on` | `engine` | where the test step (for a task or a sprint's check) runs `test_command`: `engine` (on the server, in the task's worktree or a sprint check tree) or `worker` (on a worker with the project's labels, in a throwaway copy of the task's commit or the default branch's head; its output and JUnit reports come back). Host-level |
| `sandboxed_steps_run_on` | `worker` | with `steps_run_on=worker`, where a step that must be sandboxed runs: `worker` (where the others go), `engine` (the server runs it), for a project whose workers have no sandbox (Windows), or `worker_unsandboxed` (on a worker, without the sandbox where its machine has none and its owner ran `foreman worker allow-unsandboxed`). Host-level |
| `worker_labels` | none | the labels a worker must have to take this project's steps, as a list or comma-separated (`windows,cad`). Host-level |
| `write_checkpoint_notes` | `false` | when a sprint is finished, commit a note of its goal, tasks and follow-ups to `docs/checkpoints/<tag>.md` on the default branch before the sprint is tagged (ADR-0036). The tag is made either way |
| `generate_changelog` | `false` | when a sprint is finished, fold the `changes/<task key>.md` files into a section of `CHANGELOG.md` (newest sprint first, above what the file held before) and remove them, in the checkpoint's commit (ADR-0040). Off: the file and `changes/` are left as they are. `foreman changelog <project> [--sprint <id>]` does the same by hand |
| `generate_copies` | `false` | Foreman writes `docs/STATUS.md` and `docs/sprints/current.md` from its database when a sprint starts and when it finishes (in the checkpoint's commit), and a finished sprint's archive copy `docs/sprints/archive/sprint-<n>-<slug>.md` (ADR-0040); a sprint's finish and the command also write `docs/sprints/backlog.md`. An archive file written by hand is never replaced. No task edits them. `foreman copies <project> [--sprint <id>]` writes them by hand |
| `labels` | `{}`; a new project names `alone` | the labels a task may carry: `{"<name>": "<one-line meaning>"}`. A name is lowercase words joined by `-` or `_` (`ui`, `needs-docs`). Set by `foreman config <project-id> --set labels='{"ui": "changes what a person sees"}'`; a bad name or an empty or many-line meaning is refused. Not host-level. Removing one edits no task (see Tasks › Labels) |
| `label_needs` | `{}` | what a task's label adds to a workflow step's `needs` (section 8): `{"<label>": {"<step>": ["<resource>", ...]}}`, such as `{"ui": {"test": ["screen"]}}`: a task labelled `ui` takes the resource `screen` too at its test step. The label must be one the project names, the step one that a workflow its tasks may run through has (the project's, a `workflow_rules` rule's, or one a task that has not started names), and each resource one it may use: refused when set otherwise. Not host-level |
| `path_groups` | `{}` | named groups of path patterns, for the routes' facts `changed:<group>` (any changed path is in the group) and `changed_only:<group>` (every changed path is in the listed groups): `{"<name>": ["<pattern>", ...]}`, such as `{"frontend": ["frontend/**"], "docs": ["docs/**", "*.md"]}`. A pattern is gitignore-style and relative to the repository: one with no `/` except a trailing one (`*.md`, `docs/`) matches at any depth; one with a `/` at its start or in its middle is anchored at the root (`docs/*.md`); a trailing `/` matches a directory only (`docs/` is everything under any `docs` directory, not a file named `docs`); `**` crosses directories; a directory matches everything under it. No leading `/` or `~`, no `..`, no `!`, no `./`, `//` or `/./`, and no `[[:class:]]`: a pattern is refused when the setting is saved, not when it is first used. A path in no group counts for none, so it defeats `changed_only:`. Not host-level |
| `adr_dir` | `docs/adr` | the folder whose decisions are numbered when a task merges (ADR-0040): a branch writes `<adr_dir>/new-<slug>.md`; the merge commit renames it to `ADR-NNNN-<slug>.md` (next free number), sets the number in its title line, rewrites references to it in documents (code names it `ADR <slug>`, and code that names the file goes back to the developer at the test step) and regenerates the folder's `README.md` index from each ADR's title and status (the hand-written part above the list is kept). A merge that would leave two ADRs with one number is refused, naming the files. Empty, or no such folder: left alone |
| `merge_push_remote` | `""` | name of the git remote the default branch is pushed to after each merge (for example `origin`). Empty: merges stay on this machine. A push that fails is recorded (`engine.push_failed`) and the merge stands |
| `read_ci` | `true` | what CI said of the default branch's commits is read from the forge the repository's remote is at, and a failure is told to a person. Only github.com is read; `foreman config <project-id>` says why where nothing is. `false` switches it off (`docs/guide/ci-on-the-default-branch.md`) |
| `ci_token_env` | `""` | the name of the variable, in the environment of the server's engines, that holds the token CI is read with: a private repository needs one. Never the token itself: a value that looks like one is refused. Agents' steps do not get the variable. Host-level |
| `worktree_setup_timeout_seconds` | `1800` | wall-clock cap for `worktree_setup_command`; `0` disables the timeout |
| `completion_guard_enabled` | `true` | enforce the merge proof gate |
| `merge_approval` | `auto` | `auto` or `human`: whether the `merge_approval` gate needs a person (§14) |
| `sprint_completion` | `human` | `auto` or `human`: whether the engine finishes a resolved sprint and starts the next (ADR-0025) |
| `sprint_workflow` | `sprint_default` | the workflow a sprint runs through unless it names its own (`foreman sprint add --workflow`): a sprint's workflow, with a tasks step and a close (§8, [A sprint's workflow](#a-sprints-workflow)). Refused when it is not one of the project's sprint workflows. A sprint keeps the one it was activated with. `sprint_checked` also tests the default branch after the tasks and files a fix when the tests fail ([A sprint that checks its branch](#a-sprint-that-checks-its-branch-sprint_checked)) |
| `plan_approval` | `human` | `auto` or `human`: whether a person confirms a plan the manager proposes (§14) |
| `triage` | `human` | `auto` or `human`: whether filed work is runnable on arrival or waits in `triage` (§14) |
| `notification` | `attention` | `none`, `attention`, or `all`: what the project wants to be told about (§14) |
| `policy_rules` | `{}` | per-task-type policy overrides, `{"<task_type>": {"<decision>": "<value>"}}` (§14) |
| `workflow_rules` | `[]` | which workflow a task that names none gets, by its type and labels: an ordered list of `{"types": [...], "labels": [...], "workflow": "<id>"}` (`types` or `labels` or both); the first that matches chooses, none matching gives the project's workflow. Checked when saved: the labels must be the project's, the workflow one it has and can use. `foreman config` shows them in order. See [A task keeps the workflow it started with](#a-task-keeps-the-workflow-it-started-with) (§8). Not host-level |
| `default_model` | `""` | fallback model when a role pins none |
| `meta_agent_model` | `""` | `--model` for the manager chat session |
| `review_diff_max_chars` | 16000 | diff cap in reviewer prompts |

---

## 17. The dashboard & HTTP API

Start the packaged product surface:

```bash
./venv/bin/foreman dashboard          # serves built React assets via FastAPI
```

For frontend development with Vite HMR against the live backend:

```bash
npm --prefix frontend run dev:full    # backend :8080 + frontend :5173/dashboard
npm --prefix frontend run dev         # frontend only; proxies /api → :8080
```

The backend (`foreman/api/`) is a thin FastAPI transport over the
services (`foreman/services/`, one per area, put together by `Services`); the
services are the only thing that touches the store. Fresh services are
constructed per request and
holds no process handles: everything Run and Pause do survives request
boundaries because it lives in the database, not in the web process.

### Finding a thing by its key

The field at the top of the bar finds a task, sprint, finding or note from any
page. `/` or Ctrl+K (Cmd+K) goes to it, except while you type in a field.

- **A key** (`FOR-246`, `FOR-F62`, `FOR-N3`, or `Sprint 58` for a sprint whose
  title begins so) and Enter opens the thing.
- **Words** list the titles that have all of them (a note's text stands for its
  title), the current project's first, at most eight of each project. The arrow
  keys move in the list and Enter opens; Escape empties the field, then goes
  back to where you were. Backlog work closed by hand without a sprint is found
  by its key only.

`/dashboard/<key>` (`/dashboard/FOR-246`) leads to the same page. A key of a
project you cannot see answers as one that does not exist.

### Run, Pause, and the engine header

The header reports the engine, not a subprocess: **resident** (an engine holds
the project's engine lock and is heartbeating it), **paused**, or **not
running**, with the age of the last heartbeat.

| Control | What it does |
|---|---|
| **Run** | Enqueues `resume`. A task-scoped start also enqueues `run_task`. If no engine is resident, a detached `foreman serve` is spawned first (see below) and picks the commands up on its first pass. |
| **Pause** | Enqueues `pause` and returns immediately. The engine terminates its running agent step and settles that run as `killed` with the task **resumable**; no task status changes. |
| **Stop** on a task card | Enqueues `stop_task`. The engine blocks the task if it is the one running, and rejects the command with a reason if it is not. |

The dashboard never kills an engine. If a `foreman serve` must go away
entirely, that is `shutdown` (`foreman engine shutdown <project>`), which
releases the lock and exits 0.

The fallback spawn is for the single-machine case: with nothing resident there
is no engine to send `resume` to, so the service starts
`foreman serve <project>` detached (the database's address in its environment,
not in its arguments), with stdout and stderr appended
to `.foreman/serve.log` in the project's context directory. The requester is
recorded on the queued command either way, so the command log answers "who
started this".

### Dead-letter kinds

`blocked` covers three different situations, and the dashboard, `foreman task
show`, `foreman board`, and `foreman status` all name which one:

| Kind | Means | Cleared by |
|---|---|---|
| `gate` | The task is parked at a `_builtin:human_gate` step, waiting for a decision. | `foreman approve` / `foreman deny`, or Approve/Deny on the card |
| `question` | An agent asked a person a question and its step waits for the answer. | `foreman task answer`, or Answer on the task page |
| `engine` | The engine's dead letter: loop limit, unhandled outcome, cost or time gate, branch violation, failure isolation, or a `stop_task`. | `foreman task unblock`, after fixing whatever stopped it |

The kind is a mapping of the block's record (FOR-267): whoever blocks a task
writes on it what kind of block it is, from a closed list, the step, and what
carrying on needs (the step to resume at, the route to choose again, a write
outside the role's scope to accept). A gate and a question are shown as
themselves, every other kind as `engine`. Unblock does what the kind says;
nothing reads the reason's words or the task's events to learn it.
`foreman task show` prints it as a `Block:` line, and the task's API payload
carries it as `block`, with its `scope` (`task` or `project`) and who set it. `docs/guide/a-blocks-record.md` lists every kind and
what Unblock does for each; a task blocked before this was given its record
once, on its first read, by the rules of that time.
A step that ended for a reason that was not its work (its worker was lost
after every retry, the backend failed after every retry, the tests could not
be run on a worker, the project has no `test_command`), or a merge its trees refused (an `engine.merge_blocked`
block: the task's worktree or the integration worktree has uncommitted changes,
the integration worktree cannot be made, the task has no worktree to bring its
branch up to date in, decision numbers clash), keeps its place: the block
is a `step_lost` block and Unblock runs that step again, not the
workflow from its first step. A merge the completion guard refused
(`engine.completion_guard`) still starts over, and so does one refused because
the branch is gone or has nothing to merge (reasons `missing_source`,
`missing_target`, `same_branch`, `no_delta`): running the merge again would
block again.
`foreman task unblock` prints the step the task resumes at.
**A block by a limit is the engine's, wherever the task stands.** A task stopped
by a project limit (the step's visits, the task's or the sprint's cost, the
task's time) or for lack of a model, whose resume point is a human gate step
(a task resumed at `merge_approval` over its cost limit, or one whose review
pushed the cost over just before the gate), is an `engine` block, not a `gate`:
the gate never ran, and Approve is not the way on. Needs you shows it as
"Unblock", and the task page names the limit. Unblock puts the task back at the
gate once the limit allows (raise it first, or the task is blocked again); the
gate then decides as it would have, and a gate that waits for a person is a
`gate` block from then on. The block is told by its own record: its kind is
`project_limit` or `models_exhausted`.

A `question` is a task whose block's kind is `question` (written when the step
asks, cleared by the answer); its reason reads "Waiting for an answer to a
question".
Project summaries carry `blocked_gate`, `blocked_question` and `blocked_engine`
counts; `foreman status` counts a question with the tasks waiting on a person.

### Access and exposure

The dashboard binds to `localhost` by default. People sign in with a login
and a password on any bind (ADR-0050; `docs/guide/signing-in.md` has the
whole of it):

```bash
./venv/bin/foreman user add ada --name "Ada Lovelace" --administrator   # prints a one-time link
./venv/bin/foreman dashboard
```

- Every `/api` request needs a signed-in person's session, except signing in,
  the one-time link that sets a password, and intake (§25). Without one the
  answer is **401** and the dashboard shows its sign-in page.
- The browser holds one cookie (`__Host-foreman-session`: `HttpOnly`,
  `Secure`). A browser keeps it only over HTTPS, so a dashboard bound with
  `--host` to a network address needs a TLS proxy in front; `foreman
  dashboard` says so when it starts. Opened as `http://localhost` (on the
  server or through a port forward) it works as it is, and so it does at each
  address named with `--plain-http-host` (or `FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS`),
  for a VPN or a private network: there passwords and session cookies travel
  unencrypted, and HTTPS keeps working beside it (`docs/guide/signing-in.md`).
- A request that changes something carries the `X-Foreman-Csrf` header, which
  the dashboard sends and a page on another origin cannot.
- The **manager chat** runs an agent session with a shell on the server. It is
  enabled on loopback binds and disabled elsewhere (its routes answer **403**)
  unless you pass `--allow-remote-manager`, in which case every signed-in
  person can run that agent. Its `foreman` commands cannot change project state
  (ADR-0022), but the shell itself is not sandboxed.
- Cross-origin browser calls are refused with **403**, not only left without
  CORS headers: a request whose `Origin` is not the dashboard's own is
  rejected, and so is a write the browser labels cross-site. The shipped
  frontend is same-origin (served by FastAPI, or proxied by Vite). Pass
  `--allowed-origin <origin>` (repeatable) if another web app must call the
  API from a browser.
- On a loopback bind the dashboard answers only to `localhost`, `127.0.0.1`,
  `::1` and the bind host: a request under another host name (a name
  re-pointed at this machine) is refused with **403**. On any other bind the
  `Host` header is not checked; the public name is the proxy's to check.
  There is no shared dashboard token any more: every request is a signed-in
  person's (ADR-0050).
- Request bodies must be sent as `Content-Type: application/json`.
- Settings that decide what runs on the host cannot be changed through the
  API or the Settings screen (they answer **403** and are shown read-only):
  `worktree_setup_command`, `worktree_root`,
  `worktree_link_paths`, `context_dir`, `merge_push_remote`,
  `agent_env_passthrough`, `ci_token_env`. Set them
  on the server's machine with
  `foreman config <project-id> --set <key>=<value>`, signed out or with the
  database's address named: signed in, the command goes through the API. A role's `backend` and
  `permission_mode` are likewise changed only in its TOML file. See ADR-0017.
- The intake endpoint (§25) is exempt from these three rules; it
  authenticates its own project API token. See ADR-0016.
- `POST /api/projects` accepts only an existing git repository path; set
  `FOREMAN_DASHBOARD_REPO_ROOTS` (`os.pathsep`-separated) to confine projects
  to specific directories.
- `GET /api/sprints/{id}/events` caps `limit` at 500.

Every change is recorded with the signed-in person who made it
(`docs/guide/signing-in.md`). The one exception is the intake endpoint (§25),
which takes a named per-project API token instead and records which token
filed each task.

### Endpoint map

| Method & path | Purpose |
|---|---|
| `GET /api/projects` · `POST /api/projects` | list / create projects |
| `GET /api/projects/{id}` | project payload (incl. `engine`, `blocked_gate`/`blocked_engine`, totals) |
| `GET/PATCH /api/projects/{id}/settings` | read / update settings |
| `GET /api/projects/{id}/policy` | the policy matrix: defaults, rules, and (with `?task_id=`) the resolution for one task (§14) |
| `GET/POST /api/projects/{id}/sprints` | list / create sprints |
| `GET /api/sprints/{id}` · `PATCH` · `DELETE` | sprint detail / edit / delete |
| `GET /api/sprints/{id}/tasks` · `POST` | list / create tasks |
| `GET /api/sprints/{id}/events` | paginated sprint events |
| `GET /api/sprints/{id}/activity` | what happened to the sprint's tasks, newest first: runs and what a person did by hand; `only=problems` for send-backs, failures and blocks |
| `GET /api/sprints/{id}/needs-you` | what waits for a person in the sprint, as the project's |
| `GET /api/sprints/{id}/findings` | the findings its tasks reported, the latest first, each with its state |
| `POST /api/tasks/{id}/order` | move a task not started one place `up` or `down` in its sprint's order; past a task of another priority it takes that priority |
| `GET /api/sprints/{id}/workflow` | the workflow the sprint runs through as pinned, where the sprint is, and its visits |
| `GET /api/tasks/{id}/workflow` | the workflow the task runs through, at the version it started with |
| `GET /api/sprints/{id}/stream` | **SSE** live activity (waits on `store.watch_changes()`) |
| `GET /api/tasks/{id}` · `PATCH` · `DELETE` | task detail / edit / delete |
| `POST /api/tasks/{id}/stop\|cancel\|approve\|deny\|accept` | task actions; `accept` moves a `triage` task to `todo` (§14) |
| `POST /api/tasks/{id}/messages` | post a human message to a task |
| `POST /api/projects/{id}/intake` | **file work from another system** (project API token, not a person's session — §25) |
| `GET /api/projects/{id}/agent/status` | engine residency, pause state, heartbeat age, current task, recent commands |
| `POST /api/projects/{id}/agent/start\|stop` | queue `resume` (spawning `foreman serve` if none is resident) / queue `pause` |
| `GET /api/projects/{id}/engine/commands` | recent engine commands (`limit`, `status`) |
| `GET /api/projects/{id}/worktrees` | the trees Foreman owns, the root, and `max_live_worktrees` |
| `POST /api/projects/{id}/worktrees/prune` | remove done, cancelled, and unclaimed trees (§24) |
| `POST /api/projects/{id}/meta/message` | one manager chat turn (NDJSON stream) |
| `GET /api/projects/{id}/meta/history` | paginated chat history (`limit`/`before`/`has_more`) |
| `DELETE /api/projects/{id}/meta/session` | clear the manager session; declines the proposals still waiting (`declined_proposals`) |
| `GET /api/projects/{id}/proposals` | the manager's proposals, newest first (`state`, `limit`, `offset`) |
| `GET /api/projects/{id}/mandate` · `POST` · `PATCH` · `POST .../mandate/end` | who put the manager in charge, until when, today's spending and what it decided (`limit`); put it in charge, change it, end it (an owner or an administrator) |
| `GET /api/projects/{id}/ci` · `POST .../ci/aside` | what CI said of the default branch's last commits (`limit`), what waits, or why it is not read; put the failures aside up to `commit` (`reason`) |
| `GET /api/proposals/{id}` · `POST /api/proposals/{id}/confirm\|decline` | read, apply or decline one proposal |
| `POST /api/projects/{id}/meta/supervise` | run one supervision turn from an attention event |
| `GET/POST /api/projects/{id}/gates` · `PATCH /api/gates/{id}` | human gates |
| `GET /api/roles` · `PATCH /api/roles/{id}` | role inspection / edit |

### Streaming efficiency

The SSE loop and `foreman watch` both gate their expensive query on the
`NOTIFY` doorbell a committed write rings: the stream waits on
`store.watch_changes()` and `foreman watch` reads `store.data_version()` each
0.25 s tick, and each runs the sprint-events query only when a write has been
committed, or at the slow poll (5 s) as the fallback. Heartbeats
keep the stream alive when idle.

---

## 18. Monitoring & history

- `foreman board [project]` — a terminal task board grouped by status, with the places in force and every task whose step is running (`Places:`, `Running (n):`; ADR-0051). A To do task the engine passed over says why, as the engine recorded it, naming the tasks it waits for and since when (`waits=depends on FOR-1, ...`, `waits=its expected files overlap those of FOR-1 (...)`, `waits=every place is taken (FOR-2)`, `waits=the project's queue is held by FOR-1`, `waits=the engine starts nothing more until FOR-2 ends and it restarts onto new code`); a blocked task whose block holds the project says `scope=project`. `--json` carries it as each task's `start_wait` and `block_scope`, as does the API's task payload.
- `foreman watch <project|--sprint|--run>` — incremental live tail (shares the
  dashboard's persisted-event cursor model).
- `foreman history <task-id>` — the run + event history for one task.
- `foreman transcript <run-id>` — the full persisted transcript of one run
  (every prompt, message, and outcome).
- `foreman cost <project-id>` — cost and token totals, including the
  zero-cost-token-run count.
- `foreman outcomes <project-id> [--sprint <sprint-id>] [--json]` — outcome
  numbers (ADR-0034), also `GET /api/v1/projects/{id}/outcomes?sprint=`:
  - **Tasks:** started, merged by the engine, closed by hand, ended without
    a merge (done through a workflow without a merge step), cancelled, not
    finished. A task filed and never run is not counted.
  - **Passed first time:** merged with no send-back; a second figure leaves
    merge conflicts aside, since those are usually caused by other work.
  - **Send-backs:** each return to the step that builds the change, by
    cause: `tests`, `review` (and which reviewer), `person` (a send-back at
    a gate), `merge_conflict`.
  - **A user:** decisions a gate asked for, with the median wait and how
    many still wait; and times a person stepped in unasked (a note, an
    edit, a block, a cancel, closing by hand, reopening).
  - **Cost:** in total, per merged task, and on tasks not merged; tokens per
    merged task, split into input, output, cache read and cache write.
  - **Time to merge:** median, from the first step to the merge.
  - **By role and model:** runs, failed runs, cost and tokens; send-backs a
    reviewer caused, on the model it ran; and for the role that builds, the
    tasks it built that merged and how many of them passed first time,
    credited to the model of the task's first build.

  The numbers are computed from the kept runs and events, so a project that
  prunes its history loses the pruned part from them.

History hygiene: when `event_retention_days` is set, the orchestrator prunes old
`events` rows on startup (emitting `engine.event_pruned`), but **preserves**
events for `blocked` and `in_progress` tasks regardless of age, a sprint's own
events, and a finding's events (they have no run or task and are its only
history, ADR-0045). The runs and events of a sprint's workflow instance, which
have no task, are kept while the instance has not ended and pruned like a
task's after. Otherwise a task's history is pruned run by run and event
by event: a task whose history spans the cutoff keeps its newer runs and
events and loses the older ones, and `foreman outcomes` counts what is left.
Every merge of a task is kept for good in `task_merges` (written by a trigger
with each `engine.merge` event), which retention never touches, so a
finding's state does not change when the merge's event is pruned.

---

## 19. Event taxonomy

Events are the append-only truth of what happened. Families:

- **`agent.*`** — `prompt`, `session` (the backend's session id, model,
  permission mode, and tool count), `message`, `command`, `file_change`,
  `tool_use`, `tool_result` (a capped preview with `is_error` and the full
  length), `raw_output` (every content line of the backend stream, capped at
  8,000 characters with `truncated` and `length` when cut), `cost_update`,
  `rate_limit` (only when the backend reports a status other than allowed),
  `completed`, `error`, `infra_error` (a retried attempt), `killed`. Each
  `infra_error` increments the run's `retry_count`. Progress-only lines from
  the backend (thinking-token counters, allowed rate-limit notices) become
  `agent.tick` heartbeats and are never persisted.
- **`finding.*`** (ADR-0045; on `finding_id`, with no run, task or sprint,
  never pruned) — `reported`, `sighted` (an exact repeat), `severity_corrected`
  (both values), `accepted`, `marked_duplicate`, `duplicate_moved`,
  `declined`, `decision_undone`. Each names `via` and `by`.
- **`workflow.*`** — `step_started`, `step_completed`, `transition`,
  `model_selected`, `paused`, `resumed`, `loop_limit`, `step_visit_reset`,
  `no_transition`, `autonomous_contract_missing`.
- **`engine.*`** — `role_policy`, `completion_evidence`, `completion_guard`,
  `task_created`, `merge`/`merge_blocked`/`merge_conflict`, `branch_violation`,
  `quota_exhausted` (the backend's usage window ran out; the task is paused
  at its step with `retry_after`),
  `resource_wait` (a step started to wait for its resources: `needs`,
  `waits_for`), `resource_waited` (it took them: `waited`, the seconds for
  each resource), `resource_refused` (a resource it needs is gone; the task
  blocks), `resource_hold_wait`/`resource_hold_taken`/`resource_hold_refused`/
  `resource_hold_left`/`resource_hold_ended` (an agent's hold of a resource
  for one command, `foreman resource hold`),
  `sprint_started`/`sprint_ready` (a directed or supervised sprint is fully resolved and waits for a person)/`sprint_completed` (autonomous projects only), `attention_needed`,
  `crash_recovery`, `event_pruned`/`run_pruned`, `test_run`/`test_output`,
  `command_applied`/`command_rejected` (one per engine command, carrying
  `command_id`, `command`, `requested_by`, `task_id`, and `detail`).
- **`intake.*`** — `task_created`, one per task filed through the intake API
  (§25), on a synthetic `intake` run. Carries the `source` object, the task
  key, the sprint it landed in, and the filing token's `token_id` and
  `token_name` — never the secret.
- **`gate.*`** — `cost_exceeded`, `time_exceeded`, `day_limit_reached`.
- **`mandate.*`** — `given`, `changed`, `ended` (the manager put in charge; never pruned).
- **`signal.*`** — agent-emitted signals the engine consumes: `task_created`,
  `blocker`, `finding`, `resource`, `note`, `note_wrong`; `invalid` (with `signal` and
  `reason`), `rejected`.
- **`engine.note_written`** (`note_key`, `about_kind`, `about_id`, `state`,
  and `finding_key` for a finding's note) / **`engine.note_reported_wrong`**
  (`note_key`, `reason`) — on the run that sent the signal.
- **`engine.step_notes_failed`** (`worker`, `worker_step_id`, `task_id`,
  `step`, `error`) — the notes about a worker's machine could not be added when
  it took a step, and the step went to it without them; on the step's run (the
  project's, when the run is not known).
- **`engine.worktree_kept`** (`path`, `holds`) — a worktree that was not
  removed because it holds work on no branch, on the task's latest run (the
  project's, when no task claims the tree).
- **`engine.resource_reported`** (`resource_id`, `name`, `where`) — on the run
  that sent `signal.resource`, when it was recorded.
- **`engine.finding_reported`** / **`engine.finding_sighted`** — on the run
  that sent `signal.finding`: the finding's key, title and severity.
  **`engine.review_findings_collected`** (`count`, `reported`, `sighted`,
  `findings`, and `retried_by` for a person's retry) /
  **`engine.review_findings_failed`** (`error`, `retry`: the command) — on the
  merge's run. Each is written in the transaction of the change it records.

---

## 20. Database & migrations

The schema evolves through an **append-only** migration ledger
(`foreman/store/migrations.py`): a list of `(version, description, sql)` tuples applied
in order and tracked in `schema_migrations`. Never renumber or rewrite a landed
migration.

```bash
foreman db version          # current applied schema version
foreman db migrate          # apply any pending migrations
```

**Setting up a server's database.** `foreman db setup --container` starts
Foreman's own Postgres (Docker or Podman; its data in a named volume, reached
through a unix socket only the operator opens) and `foreman db setup --existing`
uses a database and role a person made (the role owns the database and is not a
superuser; the address is read from standard input). Either way the database is
migrated and its address is kept in `~/.config/foreman/database.toml` (`0600`),
which every command then uses unless `--db`, `$FOREMAN_DATABASE_URL` or
`$FOREMAN_DB` says otherwise, or it goes through the API because you are signed
in ([Where a command runs](#where-a-command-runs)). `foreman db start [--upgrade]` starts the container
(a command that needs it starts it too). Postgres is Foreman's only database
(ADR-0047 §2): there is no `.foreman.db`. An install from before, with a SQLite
`.foreman.db` (at schema version 48; an older one is migrated first by the last
Foreman that ran on SQLite, commit `bef1cb91`), moves once with
`foreman db migrate-to-postgres --container` (or `--existing`), with its engines
and dashboard stopped: every table is copied in one transaction and checked by
count, and the SQLite file is kept. Every other command refuses the file and
says so. See `docs/guide/setting-up-the-database.md`.

**Upgrade steps.** Migrating is a deploy step: stop `foreman serve` and the
dashboard, update Foreman, run `foreman db migrate`, start them again. The
store no longer repairs the schema when it opens. **Only `foreman db migrate`
migrates.** Every other command (`foreman run`, `foreman backlog list`, `foreman
task show`, and the worker and dashboard) creates a new database at the latest
version but refuses an existing one at another version, and changes nothing in
it, with a message naming what to do: run `foreman db migrate` when it is
older than the code, upgrade Foreman when it is newer (a database cannot be
taken back). `foreman serve` and `foreman dashboard` then exit with status 78,
which the systemd units do not restart (section 6.2).

A command uses the configured database, never a file in the repository it runs
in. A task worktree or sandbox under Foreman's runtime directory `.foreman/`
is refused it unless given `--db`, `$FOREMAN_DATABASE_URL` or `FOREMAN_DB`, and
says so. Code an agent wrote never gets `FOREMAN_DB`, even when the engine's
own environment has it: not the agent, not the test command, not the
worktree setup command. A project cannot pass it through
(`agent_env_passthrough` refuses it), and `worktree_link_paths` refuses the
database, `.foreman/` and `.git`.

Each migration is applied atomically: its statements and its ledger row run
inside one transaction, under an advisory lock, so a failing migration leaves the
database at the previous version and raises `MigrationError`. Two processes
that initialize the same database at once cannot double-apply a version.

A write waits up to 30 s for the writers' lock, so the engine, the dashboard,
and the CLI can share one database.

Recent migrations:

| # | Contents |
|---|---|
| 11 | `meta_sessions`, `meta_turns` + index (manager persistence) |
| 12 | `tasks.executor_overrides_json`, `tasks.complexity` (dropped by 33) |
| 13 | `projects.task_key_prefix`, `tasks.task_key` (Jira-style keys) |
| 14 | gate tables rebuilt with `ON DELETE` rules, `events(task_id, timestamp)` index, `projects.task_key_seq` + unique task keys |
| 15 | `engine_commands` + `(project_id, status, requested_at)` index (the control channel to a resident engine) |
| 16 | `tasks.worktree_path` (the Foreman-owned checkout a task runs in) |
| 17 | `api_tokens` + unique `token_hash` index; `tasks.source_system`/`source_ref`/`source_url`/`reporter` + `(project_id, source_system, source_ref)` index (intake, §25) |
| 22 | `proposals` + `(project_id, created_at)` and `turn_id` indexes (the manager's proposals, ADR-0022) |
| 41 | `findings` + indexes (one by the task a finding was found at), `projects.finding_key_seq`, `events.finding_id`, `task_merges` + the triggers that write a row for each `engine.merge` event, filled in from the merges already recorded (findings, ADR-0045) |

---

## 21. Validation

```bash
# Repo-memory scaffold checks
./venv/bin/python scripts/validate_repo_memory.py

# Full backend suite, one worker per core
./venv/bin/python -m pytest tests -n auto -q

# CLI surface smoke
./venv/bin/foreman --help && ./venv/bin/foreman roles && ./venv/bin/foreman workflows

# Frontend (only when API payloads changed)
npm --prefix frontend test && npm --prefix frontend run build
```

Work is not "done" if it only compiles, or if it lands a user-facing surface
through an architecture already known to be unacceptable (see `AGENTS.md`).

---

## 22. Stopping and interrupting a run

`foreman run` and `foreman serve` both install SIGTERM and SIGINT handlers.
Stopping the engine (Ctrl+C, `kill <pid>`, or the dashboard's Stop) terminates
every child process group Foreman started (the agent and anything it spawned, or
the test command), records the active run as `killed` with an `agent.killed`
event (`gate_type="shutdown"`), releases the task lease, and leaves the task
`in_progress` at its persisted workflow step so the next run resumes it.

Stopping does **not** touch your checkout — the engine never had it checked out
in the first place (§24). The task's worktree is left exactly as the agent left
it, half-finished edits and all, which is what makes resuming at the same step
meaningful.

The two commands differ only in exit code. `foreman run` exits **130**: the
one-shot run it was asked to complete did not complete. `foreman serve` exits
**0** and logs `serve.stopping` then `serve.stopped`: stopping a resident
service is a requested state change, not a failure, and a supervisor
(systemd, a container runtime) must not treat it as a crash loop. `serve` also
releases the project engine lock on its way out, so a replacement engine can
start immediately.

This holds from the moment `serve.started` is logged, before the first pass
too. A signal that arrives while the engine is already ending (a second Ctrl+C,
or a stop just as it is about to start again on newer code) does not cut the
end short, and the engine is not started again. A real failure while the engine
starts is logged as `serve.crashed` or `serve.failed` and exits **1**.

While an agent is silent, the runner wakes every 15 seconds to enforce the
time and cost gates and to heartbeat the task lease. If another engine has
taken the lease meanwhile, the run is recorded as `killed`
(`gate_type="lease_lost"`) and this engine exits without touching the task.

A third exit code, **75**, means `foreman run` stopped because the agent
backend's usage quota ran out; the task is paused at its step, not blocked
(see §15, "Backend quota exhaustion"). `foreman serve` does not exit in that
case: it runs the steps of other backends and those that need no model,
waits for the reset (or a `foreman engine retry`) for the spent backend's,
and resumes.

---

## 23. Talking to the resident engine

A `foreman serve` process has no terminal. Signals are the only thing an
operating system offers, and a signal cannot say "run *that* task", cannot be
queued for an engine that is not up yet, and leaves no record of who sent it.

So a resident engine (the project's worker) takes messages through a table.
`engine_commands` is the **only** channel to a worker: the CLI, the
dashboard, and the intake API all write rows to it, and whichever worker
holds the project lock consumes them. The row is the audit trail — it records
who asked, when, and what the worker did about it.

Whether the work may go on is not a message to a worker: it is a user's holds
on the work (ADR-0043, "Holds on the work" below), which every worker reads.

### The commands

| Command | Effect |
|---|---|
| `run_task <task-id>` | Run that task next, regardless of sprint order. Refused for a task a user holds. |
| `steer_task <task-id>` | Interrupt the running agent step of that task so it starts again with a user's guidance. |
| `shutdown` | Cut the running step (its task stays resumable), release the lock, exit 0. The work stays as it is: another worker carries on with it. |

`pause`, `resume` and `stop_task` were retired by ADR-0043. A worker that
finds one rejects it, saying where it went.

### Holds on the work

| | Pause | Block |
|---|---|---|
| On | a task; a sprint's or the workspace's Pause pauses each unfinished task there | a task, a sprint, or the workspace |
| A running step | finishes first (`--now`, Stop: is cut, and runs again on Resume) | finishes first |
| Lifted by | Resume, on the task or on any level above | Unblock, where it was set |
| In Needs you | no | yes, with its reason |

A held task is skipped when the worker chooses the next task (it does not
hold the queue), and parked before its next step, built-in steps included, so
it never merges or becomes done. What waits for it waits too, its sprint is
not finished, and the next sprint does not start. A blocked sprint or
workspace holds everything in it the same way. A cut visit does not count
against the step's visit limit.

```bash
foreman pause <project> --task FOR-56 [--now]   # or --sprint <id>; --all for the workspace
foreman resume <project> --sprint <id>          # or --task, or --all
foreman block <project> --sprint <id> --reason "..."   # or --all
foreman unblock <project> --sprint <id>         # or --all
```

Resume, and Unblock on a sprint, only let the work run; they start no engine. Each names
the engine on the project, or says that none is running and that
`foreman serve <project>` starts one.

### Lifecycle

Every command moves `pending` → `acknowledged` (the engine has picked it up) →
`completed` or `rejected`, always with a `result_detail` explaining the
outcome, and always leaving an `engine.command_applied` or
`engine.command_rejected` event behind — on a system run for the task involved,
or on a project-level run when no task is involved.

Rejections are ordinary, not errors. A `run_task` naming a task that is
`blocked`, `done`, held, or owned by another project is rejected with the
reason.

### When no engine is resident

A command that describes *work* outlives the process, so a pending `run_task`
is honoured by the next worker to start. A command that describes a
*process* does not: a starting worker rejects every pending `shutdown` and
`steer_task` with `result_detail = "no engine was resident"`, rather than
stopping a service nobody asked to stop. `foreman engine` tells you which of
the two will happen when it queues the command.

### How fast a command lands

An idle engine wakes on `store.data_version()`, and the insert's commit rings
the `NOTIFY` doorbell, so a queued command wakes the engine within one tick
(0.5 s) rather than waiting out the poll interval. An engine that is mid-task
checks for commands, and for a user's Stop, before every workflow step, on
every `agent.tick` and every few seconds while a runner streams, and every two
seconds while tests run, so a Stop reaches an agent that has been working
quietly for twenty minutes.

An engine that is *deliberately* waiting — backing off after a failed task, or
sitting out a backend quota reset that can be six hours away — also cuts that
wait short when a command arrives. An engine that ignored `shutdown` until the
quota reset would not be controllable, so the wait re-reads `data_version()` each
tick and only looks in `engine_commands` when a write has been
committed.

### Worked example

```console
$ foreman engine status foreman
Engine status
Database: postgresql://foreman:***@/foreman?host=/home/you/.local/state/foreman/server/socket
Project: foreman | Foreman
Resident engine: 5e29e543-0e1c-4a6f-9a9e-1c2f1b6d40aa
State: running
Heartbeat: 6s ago (at 2026-09-04T12:31:02.114Z)
Acquired: 2026-09-04T12:14:31.882Z | Lease expires: 2026-09-04T12:33:02.114Z
Current task: task-49 | Add the engine command table
Recent commands (0):
- none

$ foreman engine stop-task foreman task-49 --by carla
Queued engine command: stop_task
Database: postgresql://foreman:***@/foreman?host=/home/you/.local/state/foreman/server/socket
Project: foreman | Foreman
Command id: cmd-9f1c2a7b41e0
Requested by: carla
Task: task-49
Resident engine: 5e29e543-0e1c-4a6f-9a9e-1c2f1b6d40aa

$ foreman engine status foreman
...
Recent commands (1):
- [completed] stop_task | id=cmd-9f1c2a7b41e0 | task=task-49 | by=carla | at=2026-09-04T12:31:08.402Z
    Stopped task 'task-49': the agent process group was terminated, its run
    settled as killed, and the task is blocked (Stopped by carla).
```

The task is now `blocked` with `blocked_reason = "Stopped by carla"`, its run is
`killed`, and the engine is still resident and ready for the next task.

See [ADR-0011](adr/ADR-0011-resident-engine-and-project-lock.md).

---

## 24. Worktrees

**Foreman never changes which branch is checked out in your repository.**
Every task runs in its own git worktree that Foreman creates, owns, and
deletes.

If your checkout is on the default branch, each merge brings its files
along, as a fast-forward `git pull` would (ADR-0031). Your untracked files
and unstaged edits are kept. Where the update would overwrite one, or you
have staged changes, your checkout is left as it is, and the task's activity
says "The project's folder still shows an older main" with the reason. A
checkout on any other branch is never touched.

```
<repo>/.foreman/worktrees/FOR-102/       # one per task, on the task branch
<repo>/.foreman/worktrees/_integration/  # shared, always on the default branch
```

`.foreman/` is already ignored, so those trees never show up in your
`git status`. Set `worktree_root` to move the whole layout somewhere else (an
absolute path puts it on another filesystem).

### What runs where

| Step | Working directory |
|---|---|
| developer, reviewers (native role steps) | the task's worktree |
| `_builtin:run_tests`, `_builtin:command` | the task's worktree (on a worker: a copy of the task's commit) |
| refresh-before-develop, conflict-recovery merges | the task's worktree |
| `_builtin:merge` (`--no-ff` into the default branch) | the integration worktree |
| context projection | your `context_dir` **and** the worktree's own `.foreman/` |

### What your checkout sees

Never touched: your current branch, your index, your working-tree files, your
stash. Changed: **refs** — the default branch advances when a task merges, and
task branches appear and move. If you are sitting *on* the default branch when
a task merges, your files are brought to the merge as a fast-forward pull would
bring them (ADR-0031); where that would overwrite something of yours, they are
left as they were and the task's activity says why.

### Lifecycle

A worktree is created on a task's first develop visit — from the existing task
branch, or a new one cut from the default branch. It is **kept** across human
gates, quota pauses, review rounds, and engine restarts: resuming at the same
step is only useful if the tree is still there. It is removed when the task is
marked done, when you cancel or delete it, and by `foreman worktree prune`.
Removing a worktree never removes the branch.

**A worktree that holds work on no branch is not removed**, though its task is
finished: a commit made with HEAD detached, or an uncommitted file. The task is
done all the same. `foreman task show`, the task's page and its Activity
(`engine.worktree_kept`) say where the tree is and what it holds. To keep a
commit, put it on a branch: `git -C <worktree> branch <name>`. Commit, move or
delete the files. Then run `foreman worktree prune <project-id>`, or leave it: the
engine looks again at its next start. To give the work up, remove the tree
yourself: `git worktree remove --force <worktree>`. Cancelling or deleting a
task gives up its uncommitted files, as before, but keeps a tree with such a
commit and warns you. A task that is still running and whose tree is on such a
commit blocks at its next step and names the commit, instead of being moved
back to its branch.

`foreman task show <task-id>` prints the path, and so does the dashboard's task
drawer. The path is persisted in `tasks.worktree_path`.

```bash
foreman worktree list <project-id>
# Worktrees
# Root: /repo/.foreman/worktrees
# - FOR-102 | branch=feat/task-worktrees | task=FOR-102 | status=in_progress
#   /repo/.foreman/worktrees/FOR-102
# - _integration | branch=main | role=integration
#   /repo/.foreman/worktrees/_integration

foreman worktree prune <project-id>   # done/cancelled tasks + dangling entries
```

### How many tests ran

Foreman names an empty directory in `FOREMAN_TEST_REPORT_DIR` each time it
runs the tests. A `test_command` that writes JUnit XML reports there tells
Foreman how many tests ran, and the pages say "Passed · 1,599 tests"
(ADR-0035). A command that writes none still runs; the count is unknown.

```bash
# pytest
pytest --junitxml="$FOREMAN_TEST_REPORT_DIR/pytest.xml"
# vitest
npx vitest run --reporter=default --reporter=junit --outputFile.junit="$FOREMAN_TEST_REPORT_DIR/vitest.xml"
# unittest, with unittest-xml-reporting installed
python -m xmlrunner discover -s tests -o "$FOREMAN_TEST_REPORT_DIR"
```

The same reports show whether a planner's checks ran (see "The plan's checks
must run" under [Planning a task first](#planning-a-task-first)): a project
that uses `development_planned` needs them. Its `chosen_tests_command` writes
them to the same directory.

### What the task changed (`FOREMAN_TASK_BASE`)

Beside `FOREMAN_TEST_REPORT_DIR`, Foreman sets `FOREMAN_TASK_BASE` for every
task command it runs—both the test step (`_builtin:run_tests`) and a command
step (`_builtin:command`), on the server and on a worker alike. Its value is
the single merge base of the task's `HEAD` and the project's default branch,
worked out on the server (so it remains the commit the task grew from even
after the default branch moves on).

A `test_command` or command script that runs only the tests a task's change
touches can ask git directly:

```bash
git diff --name-only "$FOREMAN_TASK_BASE" HEAD
```

That works on a worker too: the worker runs commands in a detached copy of
the task's commit that has no local or remote branch refs, and the merge base
is already an ancestor of `HEAD` in that copy.

When there is no single base—the default branch cannot be read, the task's
branch and the default branch share no history, or a criss-cross merge leaves
several merge bases—`FOREMAN_TASK_BASE` is not set and the command still
runs; a command that requires it should check for it and say so itself. A
test or command step in a sprint's workflow has no task and gets no
`FOREMAN_TASK_BASE`. The base commit handed to the command is recorded as
`task_base` on `tests.result` and `command.result` (absent when none was
given).

### Giving each worktree its own environment

A worktree is a clean checkout: it has none of your ignored local build state.
If your `test_command` needs a virtualenv or `node_modules`, the fresh tree
does not have one, and `_builtin:run_tests` fails with a "no such file or
directory" for your interpreter — a confusing first symptom of a missing
setting.

**`worktree_setup_command` is how you fix that.** It is a shell command run
once inside each newly created tree, before any step runs there, with the tree
as its working directory:

```bash
foreman config <project-id> --set \
  'worktree_setup_command="$FOREMAN_REPO_PATH/venv/bin/python" -m venv venv && ./venv/bin/pip install --quiet setuptools wheel && ./venv/bin/pip install --quiet -e .'
```

These variables are exported for it:

| Variable | Meaning |
|---|---|
| `FOREMAN_WORKTREE_PATH` | the tree being provisioned |
| `FOREMAN_REPO_PATH` | your checkout — use it for the base interpreter or toolchain |
| `FOREMAN_WORKTREE_BRANCH` | the branch checked out in the tree |
| `FOREMAN_DEFAULT_BRANCH` | the project's default branch |
| `FOREMAN_AGENT_STEP` | `1`: the command runs the branch's code (below) |

**It may not run `foreman` on your behalf.** Install scripts and build hooks are
the branch's code, which an agent may have written, so the command carries the
mark of an agent's step, as the tests do, wherever Foreman runs it: a task's
tree, a review's sandbox and a sprint's check. A `foreman` command in it is
refused from any directory: it neither opens Foreman's database nor uses your
sign-in (§6 lists the few that run). If your `worktree_setup_command` ran
`foreman` on purpose, that command now exits 1, and where it fails the setup, no
step runs in the tree. Take it out, and instead:

- run it yourself, once, if it does not have to happen for each task;
- or give it to a command step (`_builtin:command`) at the start of the
  project's workflow, which is not marked (§8). It starts in the task's tree,
  under `.foreman/`, where `foreman` is refused too, so change to a directory
  outside it first (`cd / && foreman ...`). It gets none of the variables in the
  table above, runs each time the task enters the step, and must not run the
  branch's code.

**The same holds for the repository's git hooks.** Foreman's git commands start
them as yours do: `post-checkout` when a task's tree is created,
`pre-merge-commit`, `commit-msg`, `post-merge` or `post-commit` at the merge,
`pre-push` at a push. Where `core.hooksPath` names a tracked folder (husky, for
example), the hook that runs is the branch's, which an agent may have written. So
a hook Foreman starts gets `FOREMAN_AGENT_STEP=1`, none of the other variables in
the table, and no database address. It runs as before, except that a `foreman`
command in it is refused; in a hook that can stop git, such as `pre-merge-commit`,
that failure stops the merge. Hooks started by your own git are not marked. To
skip the command only under Foreman, write
`[ -n "$FOREMAN_AGENT_STEP" ] || foreman ...`.

It runs **once per tree**, not once per step, tracked by a marker inside the
tree's git admin directory (so it never dirties the tree). Change the setting
and every tree reprovisions on its next visit. `worktree_setup_timeout_seconds`
caps it (default 1800; `0` disables the timeout).

The shared `_integration` tree is not provisioned — only the merge runs there,
and it needs git rather than your toolchain.

If the command fails, the task does not run in that tree: an environment that
was never built produces test failures that describe the environment rather
than the task. The tree is left on disk for you to inspect, and the next visit
retries.

> **Anything the command creates must be gitignored.** A tree with untracked
> files is dirty, and a dirty task tree blocks `_builtin:merge`. `venv/`,
> `node_modules/`, and `*.egg-info/` are already in most `.gitignore` files;
> check yours before pointing this at something exotic.

#### The alternative: `worktree_link_paths`

`worktree_link_paths` names repository-relative paths that Foreman *symlinks*
from your checkout into every new worktree:

```bash
foreman config <project-id> --set 'worktree_link_paths=["node_modules"]'
```

It costs nothing, but the tree then **shares** your environment rather than
having its own: a task that upgrades a dependency to make its tests pass
changes your interpreter and every other task's. Use it for tooling that is
expensive to build and genuinely read-only; prefer `worktree_setup_command`
for anything a task might modify. This repository uses the setup command above
and leaves `worktree_link_paths` empty.

#### The review sandbox

The code reviewer (`run_scope = "sandbox"`) runs as you, with Bash. It is kept
from your credentials, from other projects and from the network by **Claude
Code's own sandbox** (bubblewrap), which Foreman turns on for the step with
`claude --settings` (ADR new-claude-code-sandbox, amending ADR-0041 section 5).
Foreman builds no sandbox of its own.

What is enforced, and by what:

| What | How |
|---|---|
| The step never runs without its sandbox, and no command runs outside it | `failIfUnavailable` and `allowUnsandboxedCommands = false`; Foreman also checks for `bwrap` and `socat` first. A machine without them fails the step with the reason. |
| Commands write only in the step's own working copy and its own temporary directory | the sandbox's file system is read-only everywhere else. Each step gets a temporary directory of its own (`/tmp/foreman-sbx-…`, its `TMPDIR` and Claude Code's), removed with the sandbox; Claude Code's per-user directory `/tmp/claude-<uid>`, which every session of yours shares, is closed to it. A write into a closed directory may seem to work: it lands in a throwaway copy nothing outside sees. |
| Nothing in the branch under review configures the step | the clone is the step's working directory, so its `.claude/settings.json` is the branch's: Foreman loads no project settings (`--setting-sources user`) and turns every hook off (`disableAllHooks`). A hook, a status line or an `apiKeyHelper` runs outside the sandbox, as you; a branch could otherwise commit one. |
| The step does not reach the Claude Code session you started the engine from | the variables of that session (`CLAUDE_CODE_MESSAGING_*`, `CLAUDE_CODE_SESSION_*`, `CLAUDECODE`, …) are never given to an agent; with them, and unix sockets allowed, a command could talk to your interactive session. |
| Commands reach no host but the ones you list | the sandbox's proxy refuses every other host (`github.com`, a package index), whatever the command does with proxy variables. `localhost` works, so the project's dashboard preview can be served and fetched in one command. `sandbox_allowed_hosts` lists more. |
| Commands cannot read your home directory, or the directory the repository sits in (your other projects) | `denyRead` of both, with these opened inside: the step's working copy, the repository's `.git/objects`, what `worktree_link_paths` links in, and `sandbox_read_paths`. What is closed is invisible to a command (`No such file or directory`). |
| The Read, Grep and Glob tools read the same | the sandbox does not cover them; Foreman gives them permission rules that deny every entry of those directories except what is opened (a deny rule wins over an allow, so the entries are listed). |
| Commands do not see the backend's keys | `ANTHROPIC_*`, `OPENAI_*`, `CODEX_*` and `CLAUDE_CODE_OAUTH*` in the step's environment are masked from commands (`sandbox.credentials`). |
| Nothing the step does to git reaches your repository | the working copy is its **own clone** of the commit under review: objects shared, **no remote**, its own refs and config. A ref moved, a tag made or a config changed in it stays in it; a linked worktree would write your repository's refs. The task's branch is still checked after the step, put back if it moved, and the step fails. |

Codex (`run_scope` on `backend = "codex"`):

- `none`: the thread runs in Codex's `read-only` sandbox without network, with
  an approval policy that asks about every command (`untrusted`) and the
  shell tools switched off; Foreman declines each request.
- A role that is only not given Bash (a reviewer with Read, Grep and Glob):
  the same, but with the shell on, since Codex reads files through it. Codex
  runs the commands it trusts as read-only (`cat`, `ls`, `grep`) and asks
  about the rest, which Foreman declines.
- `sandbox`: Codex's sandbox cannot keep reads of your home directory, your
  credentials or other projects from a step, so **a `sandbox` role on Codex is
  refused when the role loads**. A role that accepts the open reads writes
  `accept_open_reads = true` under `[agent.flags]`: it then runs in Codex's
  `workspace-write` sandbox, in the clone, without network and without the
  host's `/tmp` and `$TMPDIR` (`exclude_slash_tmp`, `exclude_tmpdir_env_var`),
  and is never allowed out of it (approval policy `never`). Foreman reads back what the app
  server applied and refuses to run the step in another sandbox.
- Checked against codex-cli 0.159.3's app server for what it applies
  (`thread/start`); its enforcement of a command was not run live, as the
  engine's Codex login was refused (401) when this was written.

What the machine needs: Linux with `bubblewrap` (`bwrap`) and `socat`, and
Claude Code with sandbox support. Foreman installs the two programs with the
machine's package manager, after showing the command and asking: `foreman db
setup` ends with that check on the server, `foreman worker enrol` on a
worker's machine, and `foreman worker setup` runs it at any time on either
(FOR-203, FOR-204).

What a project sets, all host-level (`foreman config <project> --set`):

- `sandbox_allowed_hosts`: hosts the step may reach (default none).
- `sandbox_read_paths`: what the toolchain needs that lies under your home or
  beside the repository (a Python or Node you installed under `~`, a cache,
  and the base interpreter a `worktree_setup_command` venv points to). A
  reviewer that cannot start `python` or `node` is missing one.
- `sandbox_allow_unix_sockets`: needed for a browser (the screenshots script).
  Off, creating a unix socket is refused. On, Foreman closes `/run` and the
  temporary directories (where your session bus, container engine, ssh agent
  and X server have their sockets, and `/run/user/<uid>/cc-socks` your Claude
  Code sessions' messaging sockets); nothing under them is opened again but
  the step's own temporary directory. `/etc/resolv.conf` is a link into
  `/run` on many systems and disappears too: a name lookup that does not go
  through the proxy fails.
- `worktree_setup_command` builds the clone's environment, as for a task
  worktree, outside the sandbox and with network. Build a venv and
  `node_modules` of its own there; a path linked with `worktree_link_paths`
  is **read-only** to the step (a build that writes into a linked
  `node_modules` fails). The clone is given the repository's git identity
  (`user.name`, `user.email`), as your `~/.gitconfig` is closed to it.
- `sandbox_database_copy`: gives the clone a copy of **this project's**
  records, its address at `.review/live.url`, for `scripts/review_screenshots.py` (which
  cannot read the main checkout). Off by default. The copy is a database and
  role of its own in a container Foreman starts, dropped when the step ends;
  every other project's rows, the API tokens, the
  notification destinations and deliveries, the manager's conversations and
  the leases are left out. What is left (this
  project's tasks, runs, transcripts) is readable by the reviewer.

A server's admin login (Assay's `.env.admin`) or any other secret is **never
linked or listed in `sandbox_read_paths`**: whatever the step can read, it can
quote in its review.

Where it stops:

- **The developer step is not sandboxed.** It runs as you, in the task's
  worktree, with your credentials and the network. Sandboxing it is a separate
  task.
- Anything the reviewer is allowed to read is in its context, and so with the
  model provider. The backend's own keys are kept from commands, not from
  Claude Code itself.
- A host in `sandbox_allowed_hosts` is open to everything the step runs.
- A sandbox a killed engine left behind is removed when an engine starts for
  the project again.
- A service on your machine (a database on `localhost:5432`, a server on your
  LAN) is out of reach: `localhost` inside the sandbox is the sandbox's own,
  and a host in `sandbox_allowed_hosts` is reached only through the proxy,
  which a database driver does not use. Tests that need such a service must
  be skipped for the reviewer (for instance with a variable in its role's
  `[agent.env]`).

### Bounding disk use

One live task means one full checkout, plus whatever `worktree_setup_command`
builds inside it. Several tasks paused at gates used to mean several of each,
with nothing but a manual prune to give the space back.

**`max_live_worktrees` (default 4) caps how many task worktrees exist at
once.** Set `0` to disable the cap.

```bash
foreman config <project-id> --set max_live_worktrees=8
```

The engine enforces it just *before* it creates a tree, so the cap bounds peak
disk use. It reclaims, in order:

1. never the integration tree, never the tree of the task about to run, and
   never the tree of a task that holds a lease or has a running run, clean or
   not: another task of the project may be working in it (ADR-0051),
2. trees of done, cancelled, and deleted tasks first,
3. then the least recently used of the rest.

**A tree with uncommitted changes, or with a commit that is on no branch, is
never reclaimed**, also when its task is finished. That work is nowhere else, so
removing the tree would destroy it. Everything else is safe to take:
the task keeps its branch and its place in the workflow, and its next visit
recreates the checkout — and reprovisions its environment — from the same
branch. The only cost of being reclaimed is one checkout and one setup run.

So the cap is a ceiling the engine reaches for, not one it can always hold. If
every candidate tree is dirty or in use, the project sits above its cap and the
engine records `engine.worktree_limit_exceeded` naming the trees it refused to
take (`retained_dirty`, `retained_in_use`).
Losing an agent's unfinished work to a disk limit would be worse than exceeding
the limit and saying so.

A half-removed tree (a removal that stopped midway: the folder is there, but its
`.git` file, or the folder in the repository's `.git/worktrees/` that file names,
is not) is cleared by the engine, when it needs the room or when the
tree's own task starts, if every file left in it is on the task's branch or
ignored. If not, the folder is kept: it counts as dirty, and its own task blocks
with the names of the files. Move what you want to keep, remove the folder and
unblock the task.

| Event | Meaning |
|---|---|
| `engine.worktrees_reclaimed` | trees removed to make room, and the new count |
| `engine.worktree_limit_exceeded` | the cap could not be met; the dirty trees and the trees of tasks in use that blocked it |
| `engine.worktree_reclaim_failed` | the reclaim, or the check or removal of the tree in `worktree`, failed; the other trees were still tried and the task still got its tree |

They are the project's records, not a task's: `for_task_id` names the task
that needed the room (ADR-0037). A tree kept for the work it holds is also said
on its own task, once: `engine.worktree_kept` (`path`, `holds`).

To reclaim on demand rather than waiting for the cap, use
`foreman worktree prune <project-id>` or the dashboard control below. Both drop
only done, cancelled, and unclaimed trees, so neither can take a tree a live
task is using. Both keep a tree that holds work on no branch, and say what it
holds.

### From the dashboard

Open **Settings → Task working copies** to inspect retained task checkouts
and their disk-use limit. These are separate values, not an agent-concurrency
counter. The folder path is available under **Storage details**.

```
Stored copies              2
Configured storage limit   4
[ Remove unused copies ]
```

Remove unused copies runs the same policy as `foreman worktree prune`. The count excludes the
shared integration tree, which is never pruned.

### Refusals

`foreman run` and `foreman serve` refuse to start when the worktree root is not
ignored by git, or when git is too old for `git worktree` (< 2.5). Both name the
fix. The check runs once, before any task is leased, so you never discover it
halfway through a step.

See [ADR-0012](adr/ADR-0012-worktree-per-task.md).

---

## 25. Intake API

The CLI and the dashboard both assume a person and a sprint. The intake
endpoint is the door for everything else: an incident tracker, a chat bot, a CI
job. One `POST` files a task; Foreman decides where it lands.

### The token

Intake is authenticated by a **project API token**, not a person's session.
The two are deliberately separate credentials: a session is a person in a
browser, while an API token is named for the system that holds it, scoped to
one project, revocable on its own, and recorded on every task it files.

```bash
./venv/bin/foreman token create foreman --name pagerduty
```

```
API token created
Project: foreman | Foreman
Token: tok-3e69a2a2649c | pagerduty
Scopes: intake

  fmn_M2jJs9H9bkn9-C3u471JJwfFg51jIiJw1CH1L1ONceA

This secret is shown once and is not stored — only its SHA-256 is.
Copy it now; if it is lost, revoke this token and create another.
```

The secret is shown exactly once. Only its SHA-256 reaches the database, so a stolen
database yields no usable credential and there is no "show me the token again".
Lost it? `foreman token revoke` and create another.

- `foreman token list <project>` shows id, name, scopes, creation, and last
  use — never a secret.
- `foreman token revoke <project> <token-id>` is a timestamp, not a delete: the
  row stays so old tasks' `created_by = "api:<name>"` still resolves.
- The only scope today is `intake`. `--scope` is repeatable, and the column
  stores a list, so later scopes need no migration.

### Filing work

```bash
curl -sS -X POST http://localhost:8000/api/projects/foreman/intake \
  -H "Authorization: Bearer $FOREMAN_INTAKE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "title": "Disk full on web-3",
        "description": "web-3 crossed 98% disk; the log rotation job is not running.",
        "acceptance_criteria": "Free space stays above 20% for 24h.",
        "task_type": "fix",
        "source": {
          "system": "pagerduty",
          "external_ref": "INC-42",
          "url": "https://pd.example.com/incidents/INC-42",
          "reporter": "ana"
        }
      }'
```

| Field | Required | Notes |
|---|---|---|
| `title` | yes | |
| `description` · `acceptance_criteria` | no | free text |
| `rests_on` | no | documents of the repository the task rests on: a list of `"path"`, `"path#heading"` or `{"path", "heading"}`. A path that is not a file on the default branch refuses the request (400) with the reason; each is stored with the default branch's commit when it was named |
| `task_type` | no | defaults to `fix` (not `feature`: most work arriving from outside is a problem report) |
| `priority` | no | integer; a higher number goes first, 0 is the default |
| `complexity` | no | Accepted and ignored: Foreman keeps no task size. A system that still sends it is not refused, and what it sends is not read (not even an unknown value) |
| `source` | no | `system`, `external_ref`, `url`, `reporter` — all strings |
| `sprint_id` | no | omit to file into the project's backlog |

The response is the task exactly as `GET /api/tasks/{id}` serializes it, plus
`created`. **201** with `"created": true` means a new task; **200** with
`"created": false` means this work was already filed.

### Idempotency

Intake is idempotent on `(project, source.system, source.external_ref)`. Post
the same incident five times — because your webhook retried, or the alert
re-fired — and there is one task. A caller that sends no `source.system` or no
`source.external_ref` has given Foreman nothing to match on, so every call
files new work; send both if you want the guarantee.

A repeat returns the existing task **unchanged**. Intake does not edit tasks:
a second call with a different title does not rename the first.

### Where the task lands

With `sprint_id`, the named sprint (it must belong to the project). Without it,
the project's **backlog** (ADR-0021): one per project, id `<project>-backlog`,
created on first use. The backlog is not a sprint and the engine never runs
it; work there runs once a person plans it into a sprint (`foreman backlog
plan`, `POST /api/v1/projects/{id}/backlog/plan`). Databases that had an
intake queue sprint (`<project>-intake`) had its waiting work moved into the
backlog by migration 21.

**The `triage` policy decides the arriving status** (§14), resolved for the
task's type:

- `human` (the default) — the task lands in **`triage`**. The engine never
  selects a `triage` task, and one `engine.attention_needed` turn with trigger
  `triage` is raised so a person sees it. Accept it with `foreman backlog accept
  <task-id>` (or `foreman task accept`), `POST /api/v1/tasks/{id}/accept`, or
  the board's **Accept** button; decline it with `foreman backlog decline`.
- `auto` — the task lands accepted (`todo`) in the backlog with no person
  involved, and waits there until it is planned into a sprint.

```bash
# Trust CI to file runnable work, but keep a person on everything else:
foreman config <project-id> --set policy_rules='{"chore": {"triage": "auto"}}'
```

The `intake.task_created` event records the resulting `status` and the resolved
`triage` decision with its source.

### The audit trail

Every intake task records where it came from:

- `created_by` is `api:<token name>` — `api:pagerduty` above,
- `source_system`, `source_ref`, `source_url`, and `reporter` are columns on
  the task, returned as `source` in the API and shown in the dashboard's task
  drawer (the reference links back when a `url` was sent),
- an `intake.task_created` event on a synthetic `intake` run carries the source
  and the token's **id and name**. The secret appears in no row and no event.

### Errors

| Status | Meaning |
|---|---|
| **401** | No bearer token, an unknown or revoked one, or the dashboard's shared token (it is not accepted here) |
| **403** | A live token belonging to another project, or one without the `intake` scope |
| **400** | Missing `title`, an unknown `task_type`, or a malformed `source` |

A project API token is refused with **403** on every other `/api` route: a
leaked intake token can never be replayed as a dashboard session.

See [ADR-0013](adr/ADR-0013-intake-endpoint-and-api-tokens.md) and
[ADR-0014](adr/ADR-0014-autonomy-as-policy.md).

---

## 26. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| One failed run with `preflight_failed: true` | Backend executable missing or a required `[agent.env]` `env:NAME` var is unset. Install/repair the backend or export the variable; no retries were consumed. |
| Task blocked with `engine.completion_guard` | The merge proof gate failed (weak/docs-only/criteria). Strengthen the change, or `foreman waive-merge` for a criteria-only block. |
| Task blocked at a step with `workflow.loop_limit` | The step bounced `> max_step_visits` times. Inspect `foreman history`; raise `max_step_visits` only if the loop is legitimately long. |
| Manager chat "forgot" recent state | It shouldn't — the state header is regenerated each turn from the DB. If stale, confirm the dashboard is hitting the right database. |
| `meta/supervise` returns 409 | The `engine.attention_needed` event was already consumed by a prior supervision turn (idempotency guard). |
| Cost shows `$0.00` but tokens are counted | Expected for third-party Anthropic-compatible endpoints; see `zero_cost_token_runs` in totals. |
| Dashboard header says "not running" while work is happening | Residency is the engine lease. A `foreman run` that crashed leaves the lease until it expires (120 s); an engine started outside the dashboard shows as resident as soon as it takes the lock. |
| Dashboard Pause seems to do nothing | `pause` is queued, not signalled. Check `foreman engine status <project>`: a `pending` command means no engine is resident to apply it, and it will be rejected as stale when one starts. |
| `Another Foreman engine is already running project ...` | A resident `foreman serve` (or another `run`) holds the project engine lock. Stop it with `foreman engine shutdown <project>`, or wait out its 120 s lease if the holder was killed. |
| `serve` never picks up a queued task | Check the task is `todo` in the **active** sprint and its dependencies are satisfied. `serve.idle` with `stop_reason` tells you which; for `unusable_definitions`, `foreman engine status <project>` names the role or workflow to correct. |
| SSE/watch feels laggy | Both gate on the `NOTIFY` doorbell a committed write rings; they only re-query after a write commits, or at the slow poll (5 s) when a notice was lost. |
| Run refuses to start: "git does not ignore …" | The worktree root would be committed. Add `.foreman/` to `.gitignore`, or point `worktree_root` somewhere ignored (§24). |
| `_builtin:run_tests` fails with "no such file or directory" | The test command needs ignored local state the fresh worktree does not have. Set `worktree_setup_command` to build it (§24). |
| `worktree_setup_command failed with exit code …` | The tree's environment could not be built, so no step ran in it. The tree is still on disk — reproduce the command there by hand. If the output says `refused. This runs inside an agent's step`, the command runs `foreman`, which it may not (§24). Fixing the setting reprovisions every tree on its next visit. |
| A task's tests pass in your checkout but fail in its worktree | The tree has its own environment now. Something your checkout has is missing from `worktree_setup_command` — or the tree is correct and your checkout is stale. |
| `engine.worktree_limit_exceeded` in the event stream | Every reclaim candidate had uncommitted work or belonged to a task in use (a live lease or a running run), so the cap yielded rather than destroying it. Finish or cancel those tasks, or raise `max_live_worktrees` (§24). |
| A paused task's worktree disappeared | It was reclaimed under `max_live_worktrees`. Nothing was lost — the tree was clean, so its branch has everything, and the next visit recreates it (§24). |
| Your checkout suddenly shows a large uncommitted diff | You are sitting on the default branch, a task merged into it, and your checkout could not be brought along (the task's activity says "The project's folder still shows an older main" and why: usually staged changes). Commit or unstage them, then `git merge --ff-only main` or `git reset --hard main` if nothing of yours is in it. |
| Intake answers 401 with a token you just created | Something other than the project API token was sent — intake takes only the `fmn_…` secret from `foreman token create`. |
| Intake answers 403 | The token is live but belongs to another project (or lacks `intake`). `foreman token list <project>` shows which project's tokens exist. |
| A route other than intake answers 403 with "only valid on … /intake" | An `fmn_…` API token was sent to a dashboard route. Those take a signed-in person's session. |
| Intake keeps returning 200 and never creates a task | It is idempotent on `(system, external_ref)`: that pair was filed before. Send a new `external_ref`, or omit `source` to force a new task. |
| Intake tasks are filed but never run | They are in the backlog, which never runs. Accept them if they are filed, then plan them into a sprint: `foreman backlog plan <project> <task-id>... --sprint <sprint-id>`. |
| `.foreman/worktrees/` keeps growing | Trees of tasks that never reached `mark_done`. Lower `max_live_worktrees`, or run `foreman worktree prune <project>` (or Settings → Task working copies → Remove unused copies) to remove anything done, cancelled, or unclaimed. One it keeps holds work on no branch, and it says which (§24). |

---

*Generated as part of the review-roadmap closeout. Keep this manual current when
CLI flags, settings, roles, workflows, or API endpoints change.*
