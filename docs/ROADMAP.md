# ROADMAP

## Principle

Roadmap items should preserve the product identity defined in the Foreman spec:

- SQLite-backed structured state,
- declarative roles and workflows,
- spec-driven project initialization,
- explicit sprints, tasks, runs, and events,
- reviewable autonomous execution,
- repo-local context projection under `.foreman/`,
- a dashboard aligned with the design in `docs/design/dashboard-v7/`.

Incremental slices must still aim at durable production architecture. Bootstrap
status does not justify implementation shapes that are knowingly meant to be
replaced wholesale.

## The roadmap from 2026-11-19 (owner)

Since 2026-11-27 the order of the stages is the timeline below
("The timeline from 2026-11-27").

Agreed with the owner on 2026-11-19 after sprint 60. It replaces the
milestones below, which are kept as history, and orders the owner's
directions, one file each in `docs/directions/`. Each stage gets an ADR before its
code, and before each subsystem's ADR the existing tools are surveyed.

What Foreman is becoming: a software factory. People talk with clients,
write the specs and documentation (fed in from outside later), accept,
supervise and correct; agents build. Work done through Foreman is fully
registered: nothing is developed without being listed. Foreman runs on a
central server shared by the company, with workers on other machines, and
coordinates several harnesses and models.

### Stage 1 — the core, proven (sprint 61, done 2026-11-20)

Outcome numbers per project, role and model; the lease fencing token checked
on writes; the carried engine items; the seven functions over 200 lines; the
CLI's reads through services. Then Assay runs a whole sprint unattended and
what that shows is fixed. Everything later stands on an engine that can be
left alone, and is judged by the numbers.

### Stage 2 — the manager and people

The design agreed on 2026-11-19 is in
`docs/directions/the-manager-and-people.md` (owner decisions, 2026-11-19). In order:

1. A simple identity system inside Foreman (owner, 2026-11-19: "We
   shouldn't be blocked by something so simple"). People sign in to Foreman
   itself; a company-wide identity service can replace it later.
2. The manager as project lead: sees everything, investigates freely,
   operates Foreman directly when asked (recorded under the person's name),
   writes no product code. Its vocabulary gains per-task model and policy
   overrides, notes to the developer, the workflow before a task starts,
   and engine control. Built (2027-01-02): a person can put it in charge of a
   project, for a goal and up to a daily cost
   (`docs/guide/the-manager-in-charge.md`). Next in the same sprint: it wakes
   when something happens, and its side panel.
3. People in a project: owner and member; a responsible person per task,
   separate from whether the task is accepted; handing over; a change to
   someone else's work is a request to them; a change based on an
   out-of-date task is refused, saying what changed and by whom.
4. Notices to the responsible person and always to owners, with a view of
   pending work.
5. One manager conversation per person per project.
6. The record closed at `main`: only Foreman's merge moves it, and a commit
   on `main` with no task behind it is reported.

### Stage 3 — a method for the agents

A way of working built into Foreman's roles, workflows and generated
`AGENTS.md`: planning before code, tests with the change, commits and
branches, which docs a change updates, what the developer reports and with
what evidence, when to stop and ask, how a reviewer judges. The planner step
per task (criteria and a protected test written by someone other than the
developer) belongs here. Claude writes a proposal for the owner to correct.

**Decided 2026-11-25:** ADR-0040 (the method, the repository layout, parallel
work, and the build order) and ADR-0041 (the workflow and role model, and
what each step is given).

### Stage 4 — resources and environments

Project resources (databases, service accounts, secrets, buckets) recorded
with where they live, which task created them, how to remove them, and a
reference to their secret, never its value. Per-run environments through
the test and worktree set-up commands, with a documented pattern. A step
that creates something outside the repository is recorded and gated by
policy when it touches shared systems. The record is the registry of
resources of ADR-0051 decision 9 (one registry, owner 2026-12-07): it exists
since FOR-248, at the server, a project or a worker, with who decides its use
(`docs/guide/resources.md`), and a workflow step holds the resources it
needs while it runs since FOR-249; a project's merges are taken one at a
time as its built-in `merge` resource since FOR-251; an agent holds one for a
single command (`foreman resource hold`) since FOR-250; a resource
says which task or person made it and how to remove it, in words Foreman
shows and never runs, and a task lists what it made, since FOR-366; an
agent's step reports what it made outside the repository, and an owner
confirms the record, since FOR-367
(`docs/adr/ADR-0061-agents-report-resources.md`). Still to come: asking for
approval before something is made in a shared system (the policy that gates
such a step), and per-run environments. Foreman does not remove a resource
itself: a person does.

### Stage 5 — navigation: a left bar

Views per project: board and sprints, backlog, resources, docs (spec, ADRs,
status read in place; the spec editor may grow from it), people, activity,
statistics, tests (what must be tested, suites, coverage), settings.
Workspace level: projects, shared roles and workflows, later machines. The
views are designed together as one system before any one is built (owner,
2026-11-23; `docs/directions/the-views-as-one-system.md` and
`docs/directions/tests-designed-not-only-watched.md`). The June rule against
a code browser no longer holds (owner, 2026-11-23).

**Decided 2026-12-23, by Claude as Foreman's steward, for the owner to confirm
or change** (FOR-338), under the owner's words of 2026-12-22: "You are to be
the steward of Foreman until 9 in the morning, moving it forward towards the
generally agreed direction [...] Decisions that I would be prompted to take
will be approved by yourself (unless ABSOLUTELY critical [...]) following your
own advice and recommendation." The left bar is a tree and is the navigation,
with the path in a strip over the page, one project at a time through a
switcher, and a drawer on a phone. The structure is in
`docs/design/dashboard-v7/README.md`; the drawings and the questions with their
alternatives are in `docs/design/navigation-draft/` (FOR-255), of which 1 to
18, 20, 21, 23, 24 and 26 to 30 are decided as recommended or proposed.

- **Built next,** one view at a time, each so that it can be changed without
  the others: the bar, the strip, the switcher and the drawer (built, FOR-339); a task's
  Timeline tab (built, FOR-340); a project's Resources, and Machines and workers
  (built, FOR-341; the time each resource kept steps waiting, FOR-353); notes beside
  findings (built, FOR-342, without Edit on a kept note); a workflow as a graph with a task's path,
  and a sprint's own (built, FOR-343); finding a thing by its
  key (built, FOR-344). A node appears in the bar only when its page exists.
- **Changed 2026-12-27 by the owner** (`docs/directions/resources-navigation-and-text.md`):
  the bar is not a tree. It shows one level at a time, the workspace's pages or one
  project's, and search is in the top bar (built, FOR-401).
- **Later, when their data exists:** tests, docs, statistics, and the
  repository's files and history (one node, Repository, not in the bar until
  either is built).
- **Waiting for the owner:** goals or milestones above sprints (question 19),
  links between projects (22), and where systems stand in the tree (25).
  Nothing is built on them.

### Stage 6 — central server and workers (`docs/directions/central-server-and-workers.md`)

One Foreman on a server, agents run as a service user created at
installation; sign-in through stage 2's identity, replaceable by the
company's; a worker program per machine that connects out, works in its own
clones and sends events and branches back; machines carry labels and steps
state what they need. Alongside: the database out of the repository,
migrations as a deploy step, a deployment guide. First case: a worker on
Windows.

Several tasks at once is decided in
`docs/adr/ADR-0051-several-tasks-at-once.md` (accepted 2026-12-07; the
proposal `docs/proposals/2026-12-07-several-tasks-at-once.md`). The engine
runs up to `parallel_tasks` tasks of a project at once since FOR-253, each in
a place of its own (`docs/guide/several-tasks-at-once.md`); the dashboard's
Work line showing them all, and why a task waits, is build item 7. A cap on
one backend's steps at once (item 8) is the server's resource
`steps.<backend>` since FOR-254 (`foreman resource max-parallel-steps`).

### Stage 7 — a fleet of harnesses

Codex runs development and review with the worker's own sign-in
(FOR-310–313, [configuration and live tests](guide/workers.md#configure-codex-roles)).
Foreman records per-turn tokens. Dollar pricing, a comparison of the
same task across harnesses and routing by capability or price remain open.

### Stage 8 — above the task (`docs/directions/releases-and-deployment-through-ci-cd.md` and `docs/directions/workflows-above-the-task.md`)

A declarative sprint workflow (plan, tasks, checks on the integrated `main`,
fix tasks into the same sprint until they pass); roles that look at a whole
sprint; releases through existing CI/CD, whose connector also reads CI
checks on task branches.

Landed (FOR-279): a sprint runs through a declarative workflow, pinned when
it is activated: its tasks (`_builtin:run_tasks`), the decision to finish,
the close (`_builtin:close_sprint`); `sprint_default` behaves as the code it
replaced. Landed (FOR-280): a step that creates tasks under a cap
(`_builtin:create_tasks`, from templates or a check's failure), a command or
test step of a sprint run on the default branch's head in a tree of its own,
and the shipped `sprint_checked` (the tests after the tasks, a fix and back
to the tasks when they fail, a person at the caps). Landed (FOR-309): a sprint's check (`_builtin:run_tests` or `_builtin:command`)
runs on a worker when `tests_run_on` or `steps_run_on` says so, in a copy of
the default branch's head, holding its labels and declared resources under the
sprint's workflow instance (`docs/adr/ADR-0057-sprint-step-on-a-worker.md`). Still
to come: an agent's step at the sprint's level (refused in a sprint's workflow
until it is built).

**Proposed, not decided** (FOR-376, 2026-12-24): releases and deployment, and
CI checks on a task's branch. The design, its build tasks and the questions for
the owner are in `docs/proposals/2026-12-24-releases-and-deployment.md`. Nothing
of it is built before the owner answers and an ADR records the answers.

Landed (FOR-382), the smaller step before it: Foreman reads what CI said of the
default branch at GitHub and tells a person when it failed
([ADR](adr/ADR-0068-ci-on-the-default-branch.md),
[guide](guide/ci-on-the-default-branch.md)). Reading is a part of its own
(`foreman/forge`), which the connection to a forge takes over. Still to come there:
GitLab, and everything that writes.

### Stage 9 — memory

Lessons from reviews and failed attempts fed back into a project's
instructions or retrieved for the task at hand; per-role memory;
company-level knowledge across projects. A first step can come with stage 3:
repeated review findings proposed as additions to the project's
instructions.
The owner's direction of 2026-11-27 and Claude's notes for its ADR:
`docs/directions/a-memory-foreman-keeps-and-loads.md`.

### Later, recorded but not scheduled

Shared compute through a cluster manager (`docs/directions/shared-compute-through-a-cluster-manager.md`); ticketing apps
in both directions; replying from notifications; recurring and
event-triggered loops; projects over several repositories; the spec editor.

### Dependencies

Stage 1 before everything. Stage 2 before 5 and 6. Stage 3 before 7. Stage 4
before 5. Stage 6 before the owner's colleagues use Foreman. Stages 7, 8 and
9 in any order after 6.

### Order changed on 2026-11-24: stage 3 before stage 2 (owner)

The method for the agents comes before the manager and people. It depends
on nothing else, and it makes every later stage cheaper while Foreman
develops itself. Sprint 62, the first run through Foreman, showed the cost
of not having one:
- reviews passed in seconds;
- a layout went unchecked at phone width;
- a reference was invented;
- tasks collided on shared files;
- each send-back cost a develop pass, a test run and the owner's attention.

The postponed research is done with it, as one subject, because stage 3
already lists "which docs a change updates":
- the method for the agents;
- how a repository is organised (`docs/directions/how-a-repository-is-organised.md`);
- the rules that let several tasks work in parallel without colliding.

A proposal comes first, for the owner to correct, then an ADR, then the
build through Foreman.

The proposal: `docs/proposals/2026-11-24-method-repository-parallel-work.md`
(written 2026-11-24, corrected by the owner 2026-11-25).

## The timeline from 2026-11-27 (owner)

Claude laid every direction in `docs/directions/` and every stage above on
one timeline, by priority and dependency. The owner: "My colleagues don't
need foreman soon. We can settle whatever you need to settle first. I agree
with your recommendations. Proceed." The stages above keep their content;
this sets their order. Sprint numbers are a guide: an ADR and a survey of
existing tools come before each marked phase, and stage 6 is the largest.

| Phase | Sprints | What | Needs |
|---|---|---|---|
| 1 | 67 | **The core can be left alone:** a supervisor and no agent left by a hard kill (FOR-91), the review sandbox enforced (FOR-75), a branch moved after approval goes back to test (FOR-97), a skipped branch update recorded (FOR-77), which `AGENTS.md` an agent loads (FOR-73), migrations as a deploy step (FOR-87), the intermittent test (FOR-66), reads counted right (FOR-74) | nothing |
| 2 | 68–73 | **Stage 3 finished** (ADR-0040 items 7–10): routes on facts, caps and a question to a person; the planner role, write scope and frozen checks (done, sprint 70); findings and the escape log (71); the triage agent and automatic decisions on findings (72); the layout in `foreman init` (73) | 1 |
| 3 | 74–75, ADR | **Sprint workflows, moved up from stage 8:** steps before and after a sprint's tasks (plan, checks on the integrated `main`, a review of the whole sprint, fix tasks into the same sprint until its checks pass, the sprint's records closed); runs that belong to a sprint. Survey Temporal, Hatchet and DBOS first, which may also carry stage 6 | 2 |
| 4 | 76–79, ADR | **Stage 2, people:** sign-in and a name on every decision, owner and member; responsible and accepted, handing over, notices, what waits on whom; one manager conversation per person per project, which proposes a sprint's tasks from the spec; requests for others' work, out-of-date changes refused, the record closed at `main` | 2 |
| 5 | 80–81, ADR | **Stage 4, resources, environments and deployment targets:** resources with where they live, who made them, how to remove them and a reference to their secret; per-run environments; a project's deployment targets (staging, production, a model registry) with their approval policy | 4 |
| 6 | 82–86, ADR | **Stage 6, the central server and workers:** the database out of the repository (FOR-88), a service user, many users on one server; a worker per machine that connects out; machine labels; several tasks at once and dependencies across sprints; a default retention (FOR-81); a deployment guide. First case: a worker on Windows | 4, 5 |
| 7 | 87–88, ADR | **Stage 8, releases and deployment through CI/CD:** a version cut behind a gate, the pipeline started for a target and followed, CI checks on a task's branch (proposal, not decided: `docs/proposals/2026-12-24-releases-and-deployment.md`) | 3, 5, 6 |
| 8 | after | **Stage 7, harnesses** (Codex made real, runner profiles, ladders chosen by facts) and **stage 9, memory** | 2, 6 |

- **Changed from the stage order above (owner, 2026-11-27):** sprint
  workflows come before stage 2, because they do what Claude does by hand
  after every sprint (the suite on the integrated `main`, an independent
  review, fixes), which found faults in sprints 63, 65 and 66. A small
  sprint of fixes to the core comes first.
- **Changed on 2026-11-29 (owner):** the escape log became part of findings,
  what agents, reviews and people report and a gate turns into tasks
  (`docs/directions/agents-report-the-bugs-they-find.md`,
  `docs/adr/ADR-0045-findings-and-the-escape-log.md`). Phase 2 ends at sprint 73,
  and the later phases move by three.
- **Changed on 2026-12-01 (owner):** Phase 2 continues through its
  findings/escape tightening and layout items, while the finding triage agent of
  sprint 72 (ADR-0045 §7) is deferred to the remote-worker run model (runs not
  owned by a task; parked on `spike/findings-triage-agent`). Foreman then pauses
  before Phase 3 (sprint workflows) to move up multi-user / multitenant
  central-server consumption and remote workers (Phase 4 / Phase 6) so
  Windows-only work can run first
  (`docs/directions/central-server-and-workers.md`).
- **Changed on 2026-12-02 (owner):** what a project consists of
  (capabilities, rules, elements, functions, goals;
  `docs/directions/what-a-project-consists-of.md`) gets its ADR before the
  central server's schema, because a capability spans repositories and the
  server needs a level above the repository. Its pages wait for a design
  pass and come after the central-server work. The ADR, accepted 2026-12-03:
  `docs/adr/ADR-0046-what-a-project-consists-of.md` (a system above the project;
  its §9 is an input to the central server's schema).
- **Decided on 2026-12-02 (owner), for the central server's survey:** work run
  through a CI/CD runner goes to a runner the users or admins already have,
  which Foreman is configured to point at; sign-in through OAuth
  (`docs/directions/central-server-and-workers.md`).
- **2026-12-03 (owner), the central server's ADR, accepted:**
  `docs/adr/ADR-0047-central-server-and-workers.md`. One server per company;
  Postgres, an existing one or one Foreman starts in a container; its own
  sign-in, with OAuth for its tokens; workers that connect out over Foreman's
  own protocol; an existing CI runner for bounded steps only. Its build order starts with Postgres.
  The move to Postgres runs as seven tasks, with the store on both engines
  until the cutover (`docs/guide/moving-the-store-to-postgres.md`).
- **The architect** of spec §3.3 and §5.2 is not built as a role: the
  manager proposes a sprint's tasks from the spec and a person confirms
  (phase 4; owner, 2026-11-27). The spec is revised when it lands
  (`docs/guide/conflicts-spec-design-code.md`).
- **Stage 5, the views and the left bar,** runs beside phases 4 to 8: one
  design reference for every view first, then each view when its data
  exists (people with phase 4, resources with 5, machines with 6, releases
  with 7; statistics any time).
- **Tests designed, not only watched,** lands in parts: tiers as routes and
  a tester role (phase 2), slow checks on `main` (phase 3), machine labels
  (phase 6), the tests view (stage 5).
- **Assay** (`docs/directions/assay-and-foreman.md`), beside phases 2 and 3:
  Assay's S3 and S4; then a task's briefing in and bindings out at merge,
  for one project; findings into intake after Assay's S5 and S6, with
  FOR-82 to FOR-84 first.
- **Recorded, not scheduled:** a cluster manager (Ray), ticketing apps,
  replies from notifications, recurring and event loops, projects over
  several repositories, the spec editor as its own app, a code map for
  agents (measured first, FOR-74).

## History: milestones 0 to 23

## Milestone 0: Repo reset and bootstrap

Goal: make the transplanted scaffold belong to Foreman.

Deliverables:

- Foreman-specific `AGENTS.md`
- current sprint and backlog docs
- architecture baseline and roadmap reset
- wrapper-script alignment
- repo validation that matches the actual project inputs

Status:

- completed on `chore/foreman-autonomy-bootstrap`

## Milestone 1: Core package and CLI shell

Goal: create the first runnable Python package and CLI entrypoint.

Target deliverables:

- `pyproject.toml`
- `foreman/` package scaffold
- `foreman.cli` entrypoint
- `foreman init`, `foreman projects`, and `foreman status` command stubs
- smoke tests for command wiring

Status:

- completed on `feat/cli-package-bootstrap`

## Milestone 2: Structured store and models

Goal: land the SQLite data model described in the spec.

Target deliverables:

- dataclasses or typed models for projects, sprints, tasks, runs, and events
- SQLite CRUD layer
- migration or bootstrap DDL
- tests for round-trips and query helpers

Status:

- completed on `feat/sqlite-store-baseline`

## Milestone 3: Roles, workflows, and scaffold generation

Goal: make projects configurable through TOML plus generated repo artifacts.

Target deliverables:

- role loader
- workflow loader
- prompt rendering
- scaffold generator for `AGENTS.md`, `docs/adr/`, and `.foreman/`
- `.gitignore` update helpers

Status:

- completed on `feat/init-scaffold-generator`
- role and workflow loading, prompt rendering, scaffold generation, and
  `.gitignore` update helpers are now in place

## Milestone 4: Orchestrator and built-ins

Goal: execute one task through a workflow with durable state transitions.

Target deliverables:

- task selection logic
- step transitions and loop limits
- built-ins for tests, merge, mark-done, and human gates
- context projection into `.foreman/context.md` and `.foreman/status.md`

Status:

- completed on `feat/human-gate-resume`
- directed task selection, workflow transitions, loop limits, built-ins for
  tests, merge, mark-done, human-gate pause, human-gate resume, and runtime
  context projection now exist
- bootstrap CLI approvals can defer agent-backed next steps until the native
  runner milestone lands

## Milestone 5: Claude and Codex runners

Goal: move beyond bootstrap wrappers into native runner support.

Target deliverables:

- agent runner protocol
- Claude Code backend
- Codex backend
- structured event capture
- infrastructure retry handling

Status:

- completed on `feat/codex-runner`
- the shared runner protocol, Claude Code backend, Codex backend, retry
  normalization, and orchestrator integration now exist
- native human-gate resume now proceeds immediately when the next backend and
  repo are available, while still persisting deferred state when they are not

## Milestone 6: Monitoring surfaces

Goal: expose Foreman state through CLI and a web dashboard.

Target deliverables:

- board and watch terminal views
- cost and history queries
- project, sprint, and task detail APIs
- web implementation aligned to `docs/mockups/foreman-mockup-v6.html`

Status:

- completed across `feat/monitoring-cli`, `feat/dashboard-shell`,
  `chore/sprint-11-multi-project-polish`, and
  `feat/dashboard-approve-deny-integration`
- the terminal monitoring CLI first exposed board, history, cost, and an
  initial watch surface directly from SQLite
- the dashboard now exposes project overview, sprint board, task detail,
  direct SQLite-backed JSON APIs, human message input, activity filtering,
  project switching, and approve or deny workflow resume actions
- the live transport milestone was deferred to a dedicated follow-up slice so
  the dashboard shell could land first without inventing a separate read model

## Milestone 7: Runner contract ADR baseline

Goal: accept the first explicit runtime contract for native runner sessions,
approval boundaries, and backend telemetry.

Target deliverables:

- accepted ADR for session scope and persistence
- accepted ADR for workflow-versus-runner approval handling
- accepted ADR for backend telemetry and unsupported-backend behavior

Status:

- completed on `docs/runner-session-backend-adr`
- `docs/adr/ADR-0001-runner-session-backend-contract.md` is now the active
  runner contract baseline
- cross-invocation session continuity is now an explicit implementation area
  owned by the next milestone

## Milestone 8: Session continuity

Goal: close the documented session-reuse gap from ADR-0001.

Target deliverables:

- reload last compatible native session from SQLite on fresh orchestrator
  invocations
- preserve role-level session policy across Claude Code and Codex
- add regression coverage for cross-invocation reuse and human-gate resume

Status:

- completed on `feat/persistent-session-reload`
- the store and orchestrator now reload the last compatible persisted
  `session_id` for persistent roles on fresh process starts
- regression coverage now covers Claude Code, Codex, and the negative case for
  non-persistent reviewer sessions

## Milestone 9: Dashboard live transport

Goal: replace polling-only dashboard refresh with an explicit event transport
that can evolve into the product's live activity surface.

Target deliverables:

- dedicated dashboard transport endpoint for incremental events
- UI subscription path that keeps activity and task state current
- documented boundary between dashboard live transport and the current bounded
  `foreman watch` model

Status:

- completed on `feat/dashboard-streaming-transport`
- the dashboard now exposes a dedicated sprint event stream for incremental
  persisted activity delivery
- the dashboard client now subscribes to live sprint activity and refreshes
  board state on incoming events without full-list polling
- the dashboard server now runs on a threaded HTTP boundary so long-lived
  streams do not block action endpoints

## Milestone 10: Engine DB discovery

Goal: remove the bootstrap requirement for explicit `--db` selection in normal
SQLite-backed CLI flows.

Target deliverables:

- a default engine database discovery path for repo-local usage
- CLI wiring that uses discovery by default while preserving `--db` override
  semantics
- documentation and tests for initialization, inspection, monitoring, and
  human-gate resume behavior under discovery

Status:

- completed on `feat/engine-db-discovery`
- normal repo-local CLI flows now discover an existing `.foreman.db` by
  walking up from the current working directory
- `foreman init` now defaults to `<repo>/.foreman.db` while `--db` remains a
  deterministic override
- scaffolded repos now keep the default DB file gitignored

## Milestone 11: Security review workflow runtime

Goal: make the shipped secure workflow variant execute end to end with
orchestrator and CLI coverage.

Target deliverables:

- orchestrator coverage for `development_secure` through `security_review`
- explicit approve and deny outcome tests for the security review step
- docs for when bootstrap project initialization should choose the secure
  workflow variant

Status:

- completed on `feat/security-review-workflow`
- `development_secure` now runs end to end through code review, security
  review, test, and merge in orchestrator coverage
- security-review approval and denial paths are now explicit in tests and
  bootstrap docs

## Milestone 12: Native backend preflight checks

Goal: fail fast when required Claude Code or Codex native backend
prerequisites are unavailable or misconfigured.

Target deliverables:

- explicit preflight validation for required `claude` and `codex`
  executables and backend startup assumptions
- clearer persisted and operator-facing errors for preflight failures
- tests and docs for preflight failures and recovery

Status:

- completed on `feat/native-backend-preflight-checks`
- Claude Code and Codex now validate executable availability before
  long-running execution starts
- malformed Codex startup responses now surface as explicit preflight
  failures instead of retryable runtime crashes
- preflight failures now record one explicit error without consuming
  infrastructure retries

## Milestone 13: Event retention pruning

Goal: bring event retention behavior in line with the spec while preserving
history that still belongs to active work.

Target deliverables:

- store support for deleting old events by project and cutoff
- orchestrator startup pruning when `event_retention_days` is configured
- protection for events attached to blocked or in-progress tasks
- tests and docs for retention behavior and operator expectations

Status:

- completed on `feat/event-retention-pruning`
- the store now prunes old project events by cutoff while preserving blocked
  and in-progress task history
- orchestrator startup now honors `event_retention_days` and emits
  `engine.event_pruned` when rows are removed
- retention currently applies only to `events`; `runs` remain intact

## Milestone 14: Watch live-tail alignment

Goal: align `foreman watch` with the dashboard live transport and the spec's
live-tail intent.

Target deliverables:

- an explicit streaming model for `foreman watch`
- incremental persisted activity delivery in the CLI without bounded polling
- tests and docs that explain the boundary between CLI watch and dashboard
  streaming

Status:

- completed on `feat/watch-live-tail-alignment`
- `foreman watch` now delivers recent persisted activity followed by
  incremental live updates instead of repeated polling snapshots
- project, sprint, and run scopes are now explicit, with project watch
  defaulting to the active sprint when one exists
- the CLI and dashboard now share the same persisted-event cursor model even
  though the dashboard still delivers it over SSE

## Milestone 15: Production hardening reset

Goal: correct repo guidance so bootstrap status cannot be read as permission
for prototype-grade product architecture.

Target deliverables:

- tightened repo instructions and architecture rules
- accepted UI and API boundary ADR for the product dashboard
- a ranked hardening detour covering dashboard replacement and other
  half-implemented or structurally weak surfaces

Status:

- completed on `docs/production-hardening-reset`
- bootstrap language now explicitly applies to repo memory and feature
  coverage, not acceptable code quality
- a dedicated React frontend plus Python API boundary is now the accepted
  dashboard direction

## Milestone 16: Dashboard API extraction

Goal: separate dashboard backend contracts from the embedded Python-served UI.

Target deliverables:

- explicit backend modules for dashboard reads, actions, and streaming
- stable JSON and incremental event contracts
- tests and docs that let a separate frontend consume the dashboard API

Status:

- completed on `refactor/dashboard-api-extraction`
- `foreman/services/` now owns dashboard reads, actions, and
  incremental stream payload assembly
- the dashboard runtime wrapper now delegates backend behavior through that
  service layer instead of assembling responses inline

## Milestone 17: Dashboard backend foundation

Goal: replace the raw stdlib dashboard server with an actual product backend
foundation.

Target deliverables:

- FastAPI app and uvicorn runtime for the dashboard
- preserved current JSON and SSE route behavior on the new backend
- backend tests that hit the ASGI app directly

Status:

- completed on `feat/dashboard-backend-foundation`
- `foreman/api/app.py` now owns FastAPI routing and SSE delivery
- `foreman dashboard` now runs through uvicorn instead of stdlib HTTP server
- the legacy shell is still present, but it now rides on the real backend

## Milestone 18: React dashboard foundation

Goal: replace the embedded dashboard shell with a dedicated React frontend.

Target deliverables:

- frontend app scaffold and build pipeline
- initial React implementation of current dashboard surfaces
- integration with the FastAPI backend and extracted dashboard service layer

Status:

- completed on `feat/react-dashboard-foundation`
- `frontend/` now contains the dedicated React and Vite dashboard app
- `foreman/api/runtime.py` no longer embeds product HTML, CSS, or
  browser logic
- `foreman/api/app.py` now serves the built frontend assets while
  preserving the existing JSON and SSE backend contract
- frontend component tests and bundle-build validation now accompany the
  existing dashboard backend regression suite

## Milestone 19: Product surface hardening

Goal: remove or finish known placeholder and structurally weak product
surfaces.

Target deliverables:

- removal or implementation of stub CLI product commands
- remediation of known mockup and settings gaps
- stronger API, frontend, and end-to-end validation for shipped surfaces

Status:

- completed on `feat/dashboard-settings-and-creation`
- dashboard runtime and service naming are now explicit through
  `foreman/api/runtime.py` and `foreman/services/`
- local dashboard development now has Vite `/api` proxying plus
  `npm --prefix frontend run dev:full` for a combined frontend and backend
  loop
- shipped CLI product commands no longer depend on the generic `handle_stub`
  fallback for project, sprint, task, run, or config flows
- settings panel, sprint creation, and task creation now run end-to-end from
  React components through FastAPI endpoints to SQLite persistence
- 15 integration tests cover settings read/update, sprint creation, and task
  creation through both the service layer and FastAPI transport

## Milestone 20: Migration framework bootstrap

Goal: introduce an explicit schema migration path for future SQLite
evolution.

Target deliverables:

- versioned migration metadata for the store
- an ordered upgrade runner for existing databases and fresh initialization
- tests and docs for migration expectations and operator workflow

Status:

- completed on `feat/store-migration-framework`
- `foreman/store/migrations.py` owns the append-only `MIGRATIONS` list; migration 1
  is the current baseline schema
- `ForemanStore.initialize()` creates a `schema_migrations` tracking table and
  applies any unapplied migrations in version order via `migrate()`
- `ForemanStore.schema_version()` returns the highest applied version
- 17 tests in `tests/test_migrations.py` cover integrity, fresh install,
  idempotency, and incremental upgrade
- `docs/adr/ADR-0005-schema-migration-strategy.md` accepted

## Milestone 21: History lifecycle expansion

Goal: extend retention and cleanup beyond `events` after migration support
exists.

Target deliverables:

- lifecycle policy for `runs`, stored prompts, and related history
- retention-safe migrations for expanded cleanup behavior
- docs for operator-facing history lifecycle expectations

Status:

- completed on `feat/history-lifecycle-expansion`
- migration 2 adds `idx_runs_project_completed`; `test_partial_db_upgraded_to_latest`
  now passes
- `ForemanStore.prune_old_runs()` hard-deletes terminal runs and cascades to
  their events; protects runs on blocked/in-progress tasks
- `ForemanStore.strip_old_run_prompts()` nulls prompt text on old terminal
  runs while preserving run records and telemetry
- orchestrator `prune_old_history()` reads `run_retention_days` and
  `prompt_retention_days` from project settings alongside `event_retention_days`

## Milestone 22: Autonomous task selection

Goal: implement `task_selection_mode="autonomous"` in the orchestrator so the
engine can create and execute tasks without human task assignment.

Target deliverables:

- `_select_next_task_autonomous()` in `ForemanOrchestrator`
- placeholder task creation persisted to SQLite with `created_by="orchestrator"`
- per-sprint `max_autonomous_tasks` safety bound (default 5, configurable)
- agent populates task via existing `signal.task_started` handler
- 8 new regression tests in `AutonomousTaskSelectionTests`

Status:

- completed on `feat/autonomous-task-selection`
- `select_next_task()` now dispatches to `_select_next_task_autonomous()` for
  autonomous projects; resumes in-progress tasks first, then creates placeholder
  tasks up to the per-sprint limit

## Milestone 23: `foreman db` CLI surface

Goal: expose schema version inspection and explicit migration application
through the CLI so operators can manage database schema without calling Python
directly.

Target deliverables:

- `foreman db version` — report current schema version; warn when
  `schema_migrations` table is absent
- `foreman db migrate` — apply pending migrations, report each by version and
  description; confirm when already up to date
- `ForemanStore.initialize()` returns `list[int]` of applied versions
- 7 new tests in `DbCommandTests`

Status:

- completed on `feat/db-migrate-cli`
- `foreman db version` and `foreman db migrate` are now shipped CLI surfaces
- the `--db` discovery chain applies to both, consistent with all other
  database-backed commands

## Near-term priorities

- See "The roadmap from 2026-11-19" at the top of this file.
