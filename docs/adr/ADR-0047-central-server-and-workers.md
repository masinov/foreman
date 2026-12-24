# ADR-0047: One Foreman Server Per Company, Postgres, Its Own Sign-In, And Workers That Connect Out

- **Status:** accepted (owner, 2026-12-03: "I agree with the postgres
  suggestions. Container is acceptable yes."; the decisions the owner made are
  cited where they are used, the rest is Claude's design from the survey)
- **Date:** 2026-12-03
- **Direction:** `docs/directions/central-server-and-workers.md`
- **Survey:** `docs/proposals/2026-12-03-central-server-and-workers-survey.md`
  (superseded in part by the owner's decisions of 2026-12-03)
- **Builds on:** ADR-0005 (migrations), ADR-0011 (the resident engine and the
  project lease), ADR-0012 (a worktree per task), ADR-0013 (intake tokens),
  ADR-0026 (a branch is current before it is merged), ADR-0039 (one task at a
  time), ADR-0041 (steps and records), ADR-0044 (the sandbox), ADR-0046
  (systems; its §11 is an input here)
- **Leaves to:** the people ADR (roles, responsibility, notices; roadmap stage
  2), the sprint workflows' ADR (phase 3)

## Context

Foreman runs on one machine. Its state is one SQLite file per installation.
A resident engine per project holds a lease (ADR-0011), runs one task at a time
(ADR-0039), creates a worktree per task (ADR-0012), and runs each step there:
the agent sessions of Claude Code or Codex, tests, and the merge into the
default branch in an integration worktree. People are not users: whoever runs
the CLI or opens the dashboard is the operator.

The owner wants one Foreman shared by a company, used from a browser, with
work running on other machines, chosen by what they have: an operating system
such as Windows, or installed software (2026-11-18, 2026-12-01). The owner
decided OAuth for sign-in and, if a CI/CD runner is used, one the company
already has (2026-12-02). On 2026-12-03 the owner decided: one server per
company; Postgres, an existing one or Foreman's own; model credentials are API
keys.

Facts that shape the decision (survey):
- **A CI job cannot hold an agent session.** GitLab drops a job after one hour
  without output and has no pause and resume. Every product that runs coding
  agents on CI caps a session at about an hour (Copilot: 59 minutes). Foreman's
  sessions run for hours and wait for a person.
- **The runners companies already have are often shared and trusted:** a
  shell executor, or privileged containers, on a machine other projects use. A
  job there runs with the runner's rights, and a privileged one can take
  control of the machine.
- **Claude Code runs unsandboxed on native Windows.** Its sandbox needs Linux,
  macOS or WSL2.
- **Foreman's store is written for SQLite:** 18 modules use `sqlite3`, with 72
  SQLite-only constructs (`INSERT OR`, `BEGIN IMMEDIATE`, `strftime`,
  `json_extract` and the like), and 157 test modules run on SQLite.

## Decision

### 1. One server per company

**A Foreman server serves one company.** A second company runs its own server
(owner, 2026-12-03). Inside it, people work on systems and projects
(ADR-0046) with the roles the people ADR decides. There is no organization or
tenant key: the server is the tenant. A single-machine install is the same
server with one worker on the same machine (§4).

### 2. The database is Postgres, everywhere

- **Postgres is Foreman's only database,** on a company's server and on a
  single machine (owner, 2026-12-03: "Postgres okay"; "Single machine can use
  postgres too, not a problem"). SQLite is retired once installs have moved.
- **Only the server has a database.** Workers, the CLI and the browsers of the
  people who use Foreman need none.
- **Nobody sets up Postgres by hand to install Foreman** (owner, 2026-12-03:
  "should clients also install postgres and set up a postgres database? That i
  dont see"). Setting up a server either points Foreman at an existing Postgres
  (a connection address, and a database and a role made for Foreman) or lets
  Foreman start its own: a Postgres container with its data in a volume,
  started and upgraded with Foreman's own, which needs Docker or Podman on the
  server's machine (owner, 2026-12-03: "Container is acceptable yes. I'd keep
  both options").
- **On an existing Postgres server, Foreman has a database and a role of its
  own.** It never needs the server's superuser and never touches another
  database. Its SQL works on PostgreSQL 13 and later, so it runs on the
  servers companies already have.
- **Workers never connect to the database.** They read and write through the
  server's API (§4), so every check is made in one place.
- **Data access stays Foreman's own:** hand-written SQL through the store
  layer, now on `psycopg` 3 with its connection pool, and Foreman's numbered
  migrations (ADR-0005), rebased on a Postgres baseline. No ORM is adopted:
  with one engine, an ORM's dialect layer buys nothing.
- **`foreman db migrate-to-postgres`** moves an install: with the engine
  stopped, it builds the schema with Foreman's migrations on an empty database,
  copies each table with explicit conversions (UTC `timestamptz`, booleans,
  `jsonb`), resets the sequences, and checks the row counts.
- **The project lease stays a row** with its holder, an expiry on the
  database's clock and a fencing token, taken by a conditional
  `UPDATE ... RETURNING`. Advisory locks give no token and are not used.
- **Events are numbered per project in commit order.** Postgres sequences are
  not commit-ordered, and a reader that reads "after the last id" can skip a row
  that commits late. Each project keeps its event counter on its own row, as it
  keeps `task_key_seq`. An event takes the next number under that row's lock,
  in the same transaction, so numbers commit in order.
- **A write wakes the dashboard stream with `NOTIFY`,** a doorbell and not a
  log: the stream then reads by number from the table. One direct connection
  listens, and a slow poll remains as the fallback, because a notice sent while
  the listener is away is lost.
- **Tests run on Postgres.** Each test run gets its own database created from
  a template, on a Postgres on the developer's machine or in CI, never on a
  shared server.

### 3. Foreman's own sign-in, and OAuth for its tokens

- **Foreman keeps its own accounts and signs people in itself** (owner,
  2026-11-19: "a simple identity system of its own, which a company-wide one
  can replace later"; "We shouldn't be blocked by something so simple"). It
  depends on no outside provider: nothing waits for a company to register an
  application anywhere (owner, 2026-12-03).
  - A person has a name, a login and a password, stored as an Argon2 hash.
  - The first owner is created when the server is set up. After that an owner
    adds people: Foreman shows a one-time link that sets the password, so no
    mail server is needed. An owner can reset a password the same way, and
    disable a person.
  - Roles are Foreman's; which roles there are is the people ADR's.
- **OAuth 2 is the protocol of Foreman's own tokens** (owner, 2026-12-03:
  "Oauth is a protocol, not something we need to depend on anyone for").
  Foreman is its own authorization server, for the clients that are not a
  browser:
  - **the CLI** signs in with a device code (RFC 8628): it shows a code, the
    person approves it in a signed-in browser, and the CLI receives Foreman's
    tokens;
  - **scripts** use personal tokens: prefixed, stored hashed, with an expiry.
    Intake tokens (ADR-0013) stay;
  - **workers** have credentials of their own (§4).
- **The browser holds only a cookie:** an `HttpOnly`, `Secure`, `__Host-`
  session cookie. Every request that changes something carries a custom header
  against CSRF.
- **An outside provider can be added later,** as another way to sign in to the
  same person (OpenID Connect: GitLab, Google, Microsoft), when a company wants
  it. It is not needed to start.
- **Every action records who did it and for whom.** An event, a decision or a
  write stores `actor` (a person, an agent role, a worker, the engine) and
  `on_behalf_of` (the person it acts for, if any). An agent acts with the
  intersection of the person's rights, its role's allowed actions and its
  task. **Deciding a gate can never be delegated:** no agent records a decision
  under a person's name.

### 4. Workers connect out, over a protocol of Foreman's own

**The server keeps the engine; workers run steps.** The orchestrator, the
workflows, the gates and the step records stay on the server, as they are. A
step that runs code (an agent session, tests, a build) is sent to a worker. The
merge stays on the server (§6).

**No existing tool carries this work.** A CI runner cannot hold a session
across a person's absence. Of the durable-execution engines, only Temporal fits
workers behind a firewall, and it would add a server of several services and a
second store of state, and would still not carry the live events. Foreman's
protocol copies the design the GitLab, GitHub and Buildkite runners share:

| Call | What it does |
|---|---|
| enrol | an admin creates the worker on the server (its labels, the projects it may serve, optionally the addresses it may connect from) and gets a one-time token; the worker exchanges it for its own credential, stored hashed on the server |
| session | the worker opens a session with its credential and gets a short-lived session token |
| poll | the worker long-polls (about 50 seconds) for a step its labels match |
| acquire | the worker takes the step under a lease with a fencing number, and gets a credential for that step only, bound to worker, task and run |
| renew | every minute; the answer carries a cancellation or a pause when there is one |
| events | numbered batches, buffered on the worker's disk and sent again from the last acknowledged number after a reconnect |
| finish | the step's result and records (ADR-0041) |

- **A task stays on its worker.** Its first step goes to a worker whose labels
  match the project's or the step's requirements (an operating system,
  installed software). Its later steps go to that worker only, because its
  session and worktree exist only there. While that worker is away, the task
  waits, shown as waiting for that worker.
- **A lost worker is a decision, not a silent retry.** When a lease expires,
  the server marks the step lost and refuses anything that carries the old
  fencing number. The task is blocked with the reason. A person may move it to
  another worker, which starts fresh from the branch and the step records, as a
  handoff between harnesses already does.
- **Revoking has two levels:** stop a worker from opening new sessions, or
  also end every session and step credential it holds.
- **A single-machine install runs a worker on the same machine,** over the
  same protocol, so there is one way of running steps.

**A company's existing CI runner is an optional executor for bounded steps.**
Tests, builds and checks, which end and never wait for a person, can be sent
to a CI project the runner serves, by the step's configuration. For GitLab: a
dedicated jobs project holding one pipeline that takes the task, repository,
ref and step as inputs, started with a trigger token, followed and cancelled
with an API token, on the runner's tags. That is how Foreman "points at an
existing runner" (owner, 2026-12-02). Code a task wrote runs in those jobs, so
Foreman's jobs must run under a runner entry of their own, unprivileged and
tagged for Foreman, never on a shared or privileged entry. The runner's admin
makes that entry.

**Temporal stays a later option** behind the same seam, if keeping workers
alive proves costly. One step maps to one of its Standalone Activities.

Found building the protocol (build order, 4; Claude's, 2026-12-05; the owner
has not been asked to rule on them):

- **The engine sends a step to a worker where the harness is started,** not
  above it: `WorkerStepRunner` is one more `AgentRunner`, so the engine's
  retries, its lease, a person's Stop and the run's records are the ones it
  has. The worker runs one attempt and reports how it failed.
- **A project chooses,** with the host-level setting `steps_run_on`
  (`engine`, the default, or `worker`). "A single-machine install runs a
  worker" is not true yet: the engine still starts the harness itself unless
  the project says otherwise. Making the worker the only way is a later
  change of that default.
- **A worker renews every 15 seconds,** not every minute: a person's Stop
  reaches the harness with the next renewal or batch of events. The lease is
  3 minutes.
- **A lost step ends as a failed step** that is not counted against its own
  work, and the workflow's route decides. Moving a task to another worker as
  a person's decision is not built: the next step of a task whose worker was
  revoked goes to any worker.
- **Not built yet:** the short-lived session token (a worker polls with its
  credential); events buffered on the worker's disk (they are held in
  memory); revoking at two levels (there is one: everything ends); steps
  that are not an agent's (tests and builds run on the server); a page for
  workers.
- **The worker needed the server's disk and was sent the harness's
  environment** when the protocol was built. Model keys are kept from it since
  FOR-201 (§7), and it has a disk of its own since FOR-202 (§6).

### 5. Workers on Windows, and workers that drive a desktop application

- **A worker that drives a desktop application runs as a process in an
  interactive session** of a dedicated user, not as a service, because the
  application needs a desktop.
- **Where an agent runs unsandboxed** (Claude Code on native Windows), **the
  machine is the boundary.** It holds no forge credential (§6) and no model key
  (§7), and its outgoing traffic is limited to Foreman's server and what the
  project allows. Codex's Windows sandbox (`elevated` or `mxc`) is used for
  agent steps that run on Codex.
- **Isolating such a machine between tasks** (a virtual machine reset to a
  checkpoint) depends on the application and its licence, and is settled when
  the first such worker is built (§9).

Found building the stop at a worker's machine (FOR-207, 2026-12-05; the
owner's direction, `docs/directions/central-server-and-workers.md`; the shape
is Claude's):

- **The person at a worker's machine can stop it without the server.** The
  stop is a file on that machine, so it holds across restarts of the program
  and the computer, and needs no network. The server learns of it as a step
  its worker gave up, never as the agent's failure.
- **A worker never starts by itself unless its machine's owner asked.**
  `foreman worker install` is the only thing that sets it up, and it is a
  per-user file, not a service.

Found building tests on a worker (FOR-206, 2026-12-05; Claude's, the owner
has not ruled on them):

- **A command is a step like a harness's.** The `command` backend travels the
  same protocol (lease, fencing, events, cancel), so nothing new is trusted:
  a worker already runs what the server's project tells an agent to run.
- **Tests run in a copy of the commit,** not in the task's checkout on the
  worker, so they see what the server holds and leave nothing behind. The
  cost is a clean build each time.
- **A worker that cannot run the tests blocks the task;** only a command that
  ran and failed sends the developer back.
- **What a worker's machine gives its agents is its owner's to say**
  (`foreman worker pass-env`), not the server's: the names are kept on the
  worker.

Found using it over a link that dropped (FOR-212, 2026-12-06; the owner's
decision, `docs/directions/central-server-and-workers.md`). It changes "a lost
worker is a decision, not a silent retry" above:

- **A lost step is sent to a worker again** before anybody is asked, as any
  other infrastructure failure is retried (`max_infra_retries`). Nothing is
  silent: each attempt is an event on the run. Two harnesses never work on
  one task: the task's steps go to its own worker, which takes one step at a
  time and is refused on the lost one (the fencing number) before it takes
  the next.
- **The lease's length is the project's** (`worker_step_lease_seconds`, 180
  by default), because how long a link may be down is a fact of where the
  worker is.
- **A task blocked by a lost step stays at that step** (`workflow.step_lost`),
  and Unblock runs it again. Moving the task to another worker is still a
  person's decision, and still not built.
- **A step whose events the server refuses is not a lost step** (FOR-375,
  2026-12-24; Claude's, the owner has not ruled on it). The refusal is the
  server's own decision, and the same events would be refused again: the step
  ends at once with the reason on its run, and the task waits at that step for
  a person instead of being sent to a worker again.

Found building the worker for Windows (FOR-205, 2026-12-05;
`docs/guide/workers.md`; Claude's, the owner has not ruled on them):

- **A step's processes are a Windows job object,** where POSIX has a process
  group. The harness is created suspended, put in a job that ends when its
  last handle closes, and then let run: stopping a step ends everything it
  started, and so does the worker's own death. Putting a running child in
  the job loses what it started first (a launcher starts its program within
  milliseconds; seen in CI).
- **A sandboxed step does not run on a Windows worker.** The sandbox Foreman
  uses is Claude Code's on Linux; "the machine is the boundary" above is not
  taken as leave to run a step that must be sandboxed without one. The
  host-level setting `sandboxed_steps_run_on` (`worker`, the default, or
  `engine`) lets a project keep those steps on the server, which has the
  branch and a sandbox.
- **Unless the project and the machine's owner both say otherwise** (FOR-210,
  2026-12-05; the owner's ruling, `docs/directions/central-server-and-workers.md`).
  A review on the server cannot build or run what only the worker's machine
  has. `sandboxed_steps_run_on=worker_unsandboxed` on the project and
  `foreman worker allow-unsandboxed` on the worker let such a step run there
  without a sandbox. Neither side can decide it for the other; a machine with
  the sandbox still uses it; the step's record says it ran without one.
- **The worker's clone is the server's bytes:** `core.autocrlf=false`, so a
  commit made on Windows changes no line end the agent did not change.
- **Only the worker runs on Windows.** The server's own code (its Postgres
  container's lock, the engine's process handling for tests) stays POSIX.
- **CI runs the worker's system tests on Windows** (`windows-worker` in
  `.github/workflows/ci.yml`): real children and their children stopped and
  orphaned, a stand-in harness started as npm installs Claude Code, the shell
  prefix under Git Bash, a checkout made and its commits returned.

### 6. Repositories: only the server talks to the forge

- **Workers fetch from the server and send to the server.** The server keeps
  each project's clone, as today. A worker keeps one cache clone per project
  (full history, so merge-base checks work; blobs fetched on demand) and a
  worktree per task, removed whole when the task ends.
- **A worker never holds a forge credential.** It sends its commits to the
  server as a git bundle under its step credential. The server checks the
  bundle (the files it touches against the role's write scope and frozen
  files, ADR-0041; secrets) and pushes the task branch with the one token the
  server holds. GitLab offers no short-lived push token outside its own CI, and
  cannot confine a token to Foreman's branches, so this is the only way to keep
  a long-lived token off a machine where an agent may run unsandboxed.
- **The merge stays on the server,** in its integration worktree, with the
  currency check (ADR-0026). The server's clones ignore hooks and local config
  that a task branch brings. Forge merge queues are not used.

Found building the transport (FOR-202, 2026-12-05; `docs/guide/workers.md`).
These are Claude's, for the owner to rule on:

- **Bundles travel over the worker protocol,** in both directions: the
  worker asks for the step's commit and names what it holds, and sends its
  commits as the body of one request. No git server and no second port.
- **The server's task checkout stays the task's truth.** A worker's commits
  are fast-forwarded into it, so everything after an agent's step (the tests,
  the write scope and frozen files of ADR-0041, the merge, the push) is the
  code it was. The bundle itself is checked for one thing: that it continues
  the branch. The files it touches are judged by the engine after the step,
  as for a step on the server.
- **Two ways of working, decided by the server:** on the task's branch
  (commits come back) only for a step in the task's own checkout; on a copy
  (nothing comes back) for a sandboxed step and any other.
- **A worker keeps its own disk unless enrolled with `--shared-disk`.** A
  worker on the server's machine may use either.
- **The whole history is cloned,** not a partial clone, and the worker's
  clone is bare with a worktree for each task.
- **Not built yet:** the secrets scan of a bundle; the project's worktree
  setup command and linked paths on a worker; removing a task's checkout when
  the task ends; a step's test database on a worker; Windows.

### 7. Secrets: model keys stay on the server

- **Agents reach their models through a gateway on the server** that adds the
  API key (owner, 2026-12-03: API keys) and counts tokens and cost per task.
  Claude Code and Codex are pointed at it by their base URL. No model key
  reaches a worker or an agent's environment.
- **Other secrets a step needs** (a test's database login) are sent with that
  step, held in memory for it, and never written to the worker's disk. Steps
  that need them run apart from the agent step where the workflow allows.
- **Transcripts are redacted on the worker** before they are sent, and
  scanned on the server. Masking is not relied on.

Found building the gateway (FOR-201, 2026-12-05; `docs/guide/workers.md`).
These are Claude's, for the owner to rule on:

- **The gateway is a route of the server's own API,**
  `/api/v1/gateway/<provider>/...`, not a second program: a worker already
  reaches the server there, and one address is all a worker's machine needs
  to be allowed.
- **A step has a gateway credential apart from its step credential.** The
  agent can read its harness's environment, so what is there must not be
  able to send the step's events or end it. The gateway credential opens the
  relay alone, while the step runs and its lease holds.
- **The server's key is in a file of its own** (`gateway.toml`, `0600`) or in
  `FOREMAN_GATEWAY_ANTHROPIC_API_KEY`. The variable's name does not start with
  `ANTHROPIC_`, so it is never among the variables an agent on the server is
  started with.
- **The server never sends a model key to a worker,** with or without a
  gateway: the variables that hold one are taken out of a step's environment.
  A role whose `[agent.env]` passes a key gets it on the server only.
- **The relay lets through a list:** messages, token counting, the list of
  models. Batches, files and the administration API are refused.
- **Tokens are counted per step, task and model,** from the answers
  themselves. Cost is not computed by the gateway: it has no price list, and
  the harness's figure is in the run's record.
- **Not built yet:** Codex and the OpenAI API (a Codex step on a worker uses
  the machine's sign-in); a limit on what one step may spend through the
  gateway, or on which models it may ask for; the other secrets a step needs
  and redacting transcripts on the worker (the two other points above); a
  place for the counts in the dashboard.

### 8. What ADR-0046 asked of the schema

ADR-0046 §11 is met: systems above projects, with their capabilities, rules,
functions and goals, keys per system, goals whose tasks are in several
projects (on several workers), records resting on another system's, and
history queries across a system's projects, all in the server's one Postgres
database. A system's owner is a person of §3.

### 9. Left open

- **Workers that drive a desktop application:** how a step drives it, and
  whether the machine can be reset between tasks (§5). Settled with the first
  such worker.
- **Several tasks at once:** each worker runs one task's steps at a time at
  first, and the server runs one task per project at a time (ADR-0039). Running
  several, on several workers, is its own decision
  (`docs/directions/several-tasks-at-once.md`,
  `docs/directions/dependencies-across-sprints.md`).
- **Roles and permissions** are the people ADR's.
- **The deployment guide:** how a server is installed and run (a service user,
  TLS, backups with point-in-time recovery, the Postgres container's upgrades).
- **Retention** of runs, prompts and events (FOR-81), now on a table that may
  need partitions.

## Build order

1. **Postgres:** the store on `psycopg` 3, the Postgres baseline migration,
   event numbering and `NOTIFY`, the test suite on Postgres,
   `foreman db migrate-to-postgres`, and setting up a server against an
   existing Postgres or Foreman's own container (FOR-88: the database leaves
   the repository).
2. **Sign-in:** accounts, passwords and one-time links, sessions, the device
   code for the CLI, personal tokens, `actor` and `on_behalf_of` on every
   record. The people ADR's roles land on it.
3. **ADR-0046's tables** in the Postgres schema.
4. **The worker protocol, with the worker on the same machine:** the engine
   sends steps instead of running them, and a single-machine install keeps
   working.
5. **Repositories and secrets:** bundles in, pushes from the server only, and
   the model gateway.
6. **A worker on another machine,** Linux first, then Windows.
7. **An existing CI runner as an executor for bounded steps.**

## Consequences

- People sign in to Foreman with accounts of its own, and every action carries
  a name; the operator of today becomes one person among others.
- The engine's behaviour does not change: workflows, gates and records are
  where they were. What changes is where a step's code runs.
- The whole store and test suite move to Postgres. It is the largest piece of
  work here and comes first, because everything after it writes to the shared
  database.
- Two things Foreman builds that a tool might have given: the worker protocol
  and the model gateway. Both are small surfaces, copied from proven designs,
  and Temporal can replace the protocol's transport later.
- The server holds the forge token and the model keys. It is the one machine
  that must be guarded; the workers, including those where agents run
  unsandboxed, hold nothing worth stealing.
- An existing CI runner is used only where its semantics fit, and only under
  an entry its admin makes safe for code that agents write.
