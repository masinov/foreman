# Resources: what tasks share

A resource is anything outside a task's working copy that a step uses and
that is not unlimited: a device or a screen an application is driven
through, a licence, a test environment, a database, a fixed port, a GPU, a
cluster's queue, an API with a rate limit, a deployment target
(ADR-0051 decision 9; the proposal's section 9,
`docs/proposals/2026-12-07-several-tasks-at-once.md`). Foreman keeps one
registry of them.

**What works today, and what does not.** Resources are recorded, listed with
their number and who holds them, and removed (FOR-248). A workflow step
declares what it needs, and the engine holds it for the step (FOR-249,
below), and a project's merges are taken one at a time as its built-in
`merge` resource (FOR-251, below), and an agent holds one for a single
command (FOR-250, below), and a backend's steps are capped as a resource
of the server (FOR-254, below). The dashboard shows them (FOR-341, below): a
project's, the server's and the workers' under Resources. A resource says which task or person made it and how to remove
it, and a task lists what it made (FOR-366, below). An agent's step reports
what it made outside the repository, and an owner confirms it (FOR-367,
below). Not yet: asking for approval before a step makes something in a
shared system; a worker's one step as a resource (R4), and a job submitted
to a manager outside (R6).

## What a resource says

- **Its name**: lower-case letters, digits, `.`, `_` and `-`.
- **Where it lives**:
  - **the server**: shared by the projects that name it; host-level
    (ADR-0017);
  - **a project**: that project's own;
  - **a worker**: its machine's (a screen, a GPU); it goes when the worker is
    revoked.
- **Who decides its use**:

  | Who decides | Given with | Meaning |
  |---|---|---|
  | nobody | (neither option) | recorded only; any number of steps use it |
  | Foreman | `--holders N` | at most N holders at once (1 is exclusive) |
  | a manager outside | `--manager NAME` | a cluster's scheduler decides; Foreman counts nothing |

- **A description**, **where it is** (`--where`: an address, a bucket's
  name), and **where its secret is kept** (`--secret-ref`): a reference with
  a scheme, such as `env:STAGING_TOKEN`, `file:/etc/foreman/staging.key` or
  `vault:kv/staging`. The secret itself is never recorded; a value with no
  scheme is refused.
- **Who made it** (`--made-by-task KEY`): the task that made it, by key or
  id. Without it, the person who records it made it (signed in, by login; else
  the terminal's operating system user).
- **How to remove it** (`--remove-how TEXT`): plain words or a command. See
  [Who made it, and how to remove it](#who-made-it-and-how-to-remove-it).

A server's resource has a name no project or worker resource uses, so a
name a step asks for means one thing. Two workers may each have a `gpu`.

## Who may change what

- **The server's and a worker's resources** are host-level (ADR-0017): they
  are changed only at the server's terminal, with `foreman resource` (and
  `foreman worker add|change --resource`). Signed in (`foreman login`), the
  person must be an administrator. No API route changes them.
- **A project's own resources** are changed by an owner of the project (or
  an administrator).
- **Which of the server's resources a project uses** is named by an owner of
  the project: `foreman resource use <name> --project <project>`, and
  `--off` to stop. A project cannot remove a server's resource:
  `foreman resource remove <name> --project <project>` on one is refused, and
  says how to stop using it.
- A resource something holds now is not removed until it is given back.

## Who made it, and how to remove it

```bash
foreman resource add demo-bucket --project alpha --where s3://alpha-demo \
    --made-by-task ALP-12 --remove-how "aws s3 rb s3://alpha-demo --force"

# Later: set or correct any of them, by whoever may change that resource
foreman resource change demo-bucket --project alpha --remove-how "Ask Ana, who owns the account"
foreman resource change demo-bucket --project alpha --made-by-task ALP-14
foreman resource change demo-bucket --project alpha --made-by-me       # no task made it
foreman resource change demo-bucket --project alpha --remove-how ""    # nothing is recorded any more
foreman resource change demo-bucket --project alpha --where s3://alpha-2 --secret-ref env:DEMO_KEY
```

- **Foreman only records and shows how to remove it. Nothing in Foreman runs
  that text**, whether it reads like a command or not: a person does what it
  says. `foreman resource remove` takes the resource out of the registry, and
  leaves the bucket, the database or the machine where it is.
- **Never write a secret in it; give a reference.** Everybody who may see the
  resource reads the text. Where it needs a secret, write where that is kept
  (`env:STAGING_TOKEN`, `vault:kv/staging`), as for `--secret-ref`, or a
  variable (`$STAGING_TOKEN`). A text that gives a password, a token or a key
  its value (`DB_PASS=...`, `--token ...`, `Bearer ...`, `sshpass -p ...`,
  `mysql -p...`, a login in an address), or that holds a token of a well known
  shape, is refused. The refusal names the word before the value, never the
  value. Where a resource is (`--where`) follows the same rule, and a
  `--secret-ref` that is the secret itself (`password:...`, `secret:...`,
  `credentials:...`, an address with a login) is refused.
- **The check is a help, not a wall.** What it cannot tell:
  - a secret that nothing in the text says is one is taken (`log in as ana with
    hunter2`), and so is one given to an option the check does not know
    (`tool -k hunter2`);
  - anything with the form of a reference is taken as one, whether or not a
    secret is kept there: a scheme, a colon and some text, so `password=http:abc`
    is taken;
  - after a name and a colon, a word of letters alone with another word after it
    on the line is read as plain words: `delete the secret: it is unused` is
    taken, and so is `password: swordfish then delete it`;
  - one word alone, or one with a digit or a sign in it, is read as a value:
    `the secret: unused` is refused. Write it another way: `the secret is unused`.
- **A change is recorded** on the resource: who made the last one and when
  (`changed_by`, `changed_at`), also when a worker's number or a backend's cap
  is set again. `foreman resource show` prints it. Only the last is kept.
- **Not recorded** is said in words: a resource recorded before FOR-366 was
  made by "not known" and its removal is "not recorded", until somebody says.
- **A task of another project is not named** to a project's people: "a task of
  another project". They do read how to remove a server's resource the project
  uses.
- **A task lists what it made** and is still recorded: `foreman task show`, the
  API (`resources_made`) and the task's page, also after it finished or was
  cancelled. A resource of another project's is said there without its name.
- **A deleted task** leaves its key on the resource: "task ALP-12, no longer
  there".
- A project's `merge` and a backend's cap are Foreman's own: `resource change`
  refuses them.

## What an agent reports it made

An agent that makes something outside its working copy which stays after its
step (a database, a bucket, a service account, a container) reports it, from
any backend, on the server or on a worker
(`docs/adr/ADR-0061-agents-report-resources.md`):

    FOREMAN_SIGNAL: {"type": "resource", "name": "demo-db", "where": "db.example, database demo", "remove_how": "dropdb -h db.example demo", "secret_ref": "env:DEMO_PASSWORD"}

`name`, `where` and `remove_how` are required; `secret_ref` is where its
secret is kept, when it has one. A throwaway thing removed within the step is
not reported. The shipped developer and planner may send it; a role whose
`[signals] allowed` does not name `resource` may not.

- **Recorded at the project, and not yet confirmed.** It is recorded only
  (nobody decides its use, it caps nothing), made by the task. It stops
  neither the task nor its merge.
- **An owner of the project decides**, at the terminal:

  ```bash
  foreman resource list --project alpha                        # what waits, with the command for each
  foreman resource confirm demo-db --project alpha             # it is right as recorded
  foreman resource change demo-db --project alpha --where ...  # correct it, which confirms it too
  foreman resource remove demo-db --project alpha              # take the record away; the database stays where it is
  ```

  A wrong name is corrected by removing the record and adding it again
  (`foreman resource add ... --made-by-task KEY`). Resources, narrowed to the project, shows
  what waits too.
- **Until then no step may name it** in `needs` or `label_needs`, nor hold it
  for a command: the refusal says who confirms it, and how.
- **Refused, and the step goes on:** a report with a field missing or too
  long, a name already used (the project's, the server's or a worker's), or a
  secret written out. The task's Activity has the refused signal with the
  reason, never the value. One task's agents report at most
  `max_filings_per_task` resources, counted apart from findings, tasks and
  notes.
- **The same report again**, from any step of the task, changes nothing, also
  after an owner corrected or removed the record.

## Commands

```bash
# The server's: a staging environment one step at a time, a cluster, a bucket recorded only
foreman resource add staging --holders 1 --description "The staging environment" \
    --where https://staging.example --secret-ref env:STAGING_TOKEN
foreman resource add hpc --manager "slurm at hpc-1"
foreman resource use staging --project alpha        # alpha's steps may use it
foreman resource use staging --project alpha --off  # no longer

# A project's own
foreman resource add test-db --project alpha --holders 2

# A worker's machine: when it is added, or later
foreman worker add box --resource screen=1 --resource gpu=2
foreman worker change box --resource gpu=4 --drop-resource screen

# Reading: everything, the server's, a project's (its own and the server's it uses), a worker's
foreman resource list [--server | --project P | --worker W] [--json]
foreman resource show <name> [--project P | --worker W] [--json]
foreman resource change <name> [--project P | --worker W] [--made-by-task KEY | --made-by-me] [--remove-how TEXT]
foreman resource remove <name> [--project P | --worker W]
```

`foreman resource list` prints one line a resource: its name, where it
lives, who decides its use, its number and who holds it now, for the
server's the projects that use it, who made it and how to remove it. `foreman worker list` adds each worker's
resources.

## On the dashboard

The pages read only; a resource is changed at the terminal, as above.

- **Resources narrowed to a project** (`/dashboard/machines/resources?project=<id>`;
  the choice of a project is at the right of the tabs, and the old address
  `/dashboard/projects/<id>/resources` leads there) lists the project's
  own, the server's it uses, those of the workers that may serve it, and the
  caps on a backend's steps: how many may hold each, who holds it, who waits
  and since when. A row opens to the order, who made the resource and how to
  remove it, and a resource's name leads to its own page, which says the same,
  with the project's notes about it. A hold or a wait of another
  project is shown as "Another project", without its task.
- **How long each kept steps waiting** (FOR-353) is in the column "Waited this
  sprint" ("42 min in 6 waits"), on the resource's own page, and in the tab
  **Waits**, the longest first: the resource at the top bounds the project.
  It counts the project's own waits, of its steps, its agents' commands and a
  sprint's commits, asked while the active sprint was the active one, whichever
  sprint the task is in now. A wait still open counts up to when its engine
  last asked. A step that waits for two resources counts for both, so the
  times are not to be added up. With no active sprint nothing is shown.
- **Resources** in the workspace's left bar (`/dashboard/machines`) lists
  the workers, and in the tab Shared resources the server's and the workers' with whose
  task holds each. Both are an administrator's; with a project chosen, Workers has only those
  that may serve it. Anyone else chooses one of their projects and sees what it uses. A worker's page has the notes about its machine.

## Over the API

The API and the CLI read the same service (`foreman/services/resources.py`):

- `GET /api/v1/resources`: the whole registry; an administrator's.
- `GET /api/v1/projects/{project}/resources`: the project's own (`resources`),
  the server's it uses (`uses`), those of the workers that may serve it
  (`of_workers`) and the caps on a backend's steps (`caps`), for the project's
  people. A server's
  resource read here does not say which other projects use it, and a hold by
  another project's task is shown without naming it. Each resource has
  `waited_this_sprint`, `{"seconds": 2520.0, "waits": 6}`: how long it kept
  this project's own steps waiting in the active sprint, and how many times;
  null when no sprint is active.
- `GET /api/v1/projects/{project}/resources/{name}`: one of them.

Each has `held_by` and `waiting` (first asked first): the task or the sprint,
its step, `kind` (`step`, or `command` for an agent's hold of one command) and
since when (`acquired_at`, `asked_at`).

Each has `made_by`: its `kind` (`task`, `person`, `foreman` for a project's
merge, or `unknown`), the task's id, key and title, whether it is still there
(`task_exists`) or another project's (`another_project`), and `words`, which
say it in every case. `remove_how` is the text or null, and `remove_how_words`
says when nothing is recorded. A task (`GET /api/v1/tasks/{id}`) has
`resources_made`.

## A step that needs resources

A workflow step names what it needs:

```toml
[[steps]]
id = "test"
role = "_builtin:run_tests"
needs = ["staging"]
```

and a task's label can add to it, in the project's settings:

```bash
foreman config alpha --set label_needs='{"ui": {"test": ["screen"]}}'
```

- **Checked when loaded.** Each name must be one the project may use: its
  own resource, a server's resource it uses, or a resource of a worker that
  may serve it. Otherwise the project's engine does not start on the
  workflow, the workflow is not saved as the one the project runs, the
  project cannot change to it, and a `label_needs` naming it is refused. A
  resource that a project's steps need cannot be removed, nor its use
  stopped, until the needs change. Both read every workflow the project's
  next tasks may run through: its own, each `workflow_rules` rule's, and each
  one a task that has not started names. So a label's needs may name a step
  only a rule's workflow has (`security_review` of `development_secure`), and
  the refusal to remove a resource says which workflow and step need it.
- **A task that has started keeps what it needs.** Removing a resource, or
  `use --off`, is refused too while an unfinished task has a step still ahead
  that needs it in the workflow it started with, also through its label and
  also when the project no longer uses that workflow; the refusal names the
  task and the step. Ahead are the step the task is at and every step its
  routes can lead to, a route back included; for a blocked task, what an
  unblock leads to. Let the task finish, or cancel it: a finished or cancelled
  task holds nothing. A worker's resource is refused so only when no other
  worker would do for the step; revoking the worker takes its resources away
  all the same.
- **Taken together, given back at the end.** Before the step starts (before
  its visit is counted) the engine takes every resource of the step at once,
  in one fixed order (by the resource's id), or none. Each is a lease: a
  holder (the task, and its run once the step has one), a time limit of five
  minutes, renewed by the task's heartbeat. The step gives them back when it
  ends, however it ends: done, failed, blocked by a limit, stopped, or its
  engine shut down. A killed engine renews nothing, and its holds lapse.
- **In turn.** A resource of N holders is taken while its holders, and the
  steps that asked for it before and still wait, are fewer than N. So the
  steps of every project that wait for one resource take it in the order
  they asked. A wait whose engine stopped asking for a minute lapses, and
  the steps behind it go on.
- **Waiting.** A step that cannot take its resources waits at that step,
  uncounted: its task keeps its step and its place (no other task of the
  project starts in it), and the engine goes on with other work it may do,
  asking again at every pass (a resident engine passes at least every five
  seconds while it waits). `foreman board` says
  `waits_for_resources=staging (held by FOR-40)`, and `foreman task show`
  says the step, since when, and for what; a task of another project is
  said without naming it. The engine's pass ends `waiting` and says the
  same. The dashboard says it on the task's row and card in its sprint and on
  the project's Overview: "Test, after FOR-40, which has staging", "after
  FOR-40's test run (test-database)" when the holder runs its tests under it,
  "after FOR-40's merge", "after FOR-40's Claude Code step".
- **Recorded.** The task's Activity has `engine.resource_wait` when its step
  starts to wait (what for, and who holds it), and `engine.resource_waited`
  when it takes them: the seconds it waited for each resource, counted while
  that resource was the one it could not take.
- **A worker's resource picks the worker.** Where a name is a worker's, every
  worker that may serve the project and has it (all of the step's worker
  resources) is a choice, the task's own worker first; the step is sent only
  to the worker whose resource it took. Only an agent's step (with
  `steps_run_on = worker`) or the test step (with `tests_run_on = worker`)
  can need one: the merge and the other built-in steps run on the server.
- **Not counted.** A resource nobody decides, or a manager outside decides,
  is not held: a step that names one takes nothing for it (a worker's such
  resource still picks the worker).
- **Blocked, not waiting forever.** A step whose resource is removed, or no
  longer used by the project, after its workflow was loaded blocks the task
  with the reason (`engine.resource_refused`); name it again or change the
  needs, then unblock the task.

## A project's merge

Every project has one resource of its own that nobody adds: `merge`, which
Foreman counts, with one holder (ADR-0051 decision 4). It is made with the
project (a project made before FOR-251 got it from schema version 62) and is
kept as long as the project: it cannot be removed, and no resource at the
server, a project or a worker can be added with that name.

- **The merge step holds it.** A `_builtin:merge` step needs the project's
  merge whatever its workflow says, so the engine takes it as it takes a
  step's other resources: before the step, and given back when it ends. It
  is held from the merge's preflight to its landed commit, so two merges of
  one project never use the integration worktree at once.
- **The next merge waits, in turn.** A task whose merge cannot take it waits
  at its merge step, keeping its place, and the merges that wait take it in
  the order they reached the merge step. `foreman board` says
  `waits_for_resources=merge (held by FOR-40)`.
- **Brought up to date.** The merge that goes second finds its branch behind
  the default branch: it is brought up to date and goes back through its
  tests (and review and the gate, as the workflow says) before it merges
  (ADR-0026, unchanged).
- **Checked before git lands.** The merge step checks, when it starts and
  again just before git lands the merge, that no other task holds the
  project's merge. One whose hold lapsed meanwhile (its engine stalled past
  the lease's five minutes) walks away as a lost lease and resumes at its
  merge, in turn.
- **A sprint's commits hold it too.** Foreman commits a finished sprint's
  checkpoint note, changelog and copies in the same worktree, and the copies
  when a sprint starts or by `foreman copies`, and the changelog by
  `foreman changelog`. Each holds the merge while it writes, commits and
  pushes, and waits its turn behind the merges that asked before (FOR-258),
  for ten minutes at most: longer than a killed engine's hold lasts. A
  command or a request that finishes or starts a sprint waits with it. The
  wait is on the sprint's Activity (`engine.resource_wait`, then
  `engine.resource_waited`); past the ten minutes nothing is written, and
  the reason, with who holds the merge, is the event
  `engine.checkpoint_failed` or `engine.copies_failed` (`foreman changelog`
  prints it). A checkpoint that only tags writes nothing there and does not
  wait. A resource list names the sprint as the holder.
- **Seen.** `foreman resource list` shows it at the project with its holder,
  the task by its key and the engine that runs it:
  `- merge | project alpha | Foreman counts it: 1 holder at once, held by 1: FOR-40 (engine …)`.

## A backend's steps at once: `max_parallel_steps`

A subscription's usage window is spent faster by three sessions than by
one; the operator who pays for it says how many of a backend's steps run at
once on this server (ADR-0051 decision 6, the proposal's section 4). The
default is unlimited.

```bash
foreman resource max-parallel-steps claude_code 2          # at most two Claude Code steps at once
foreman resource max-parallel-steps claude_code            # the cap in force
foreman resource max-parallel-steps claude_code unlimited  # no cap (the default)
```

- **A resource of the server.** The cap is the server's resource
  `steps.<backend>` (`steps.claude_code`, `steps.codex`), Foreman counting
  the number set, with a fixed id. It is never added, used or removed by
  name: `foreman resource add` refuses a name beginning `steps.`, `use` and
  `remove` on it say to use `max-parallel-steps`. Host-level (ADR-0017):
  only at the server's terminal, by an administrator when signed in.
- **Every agent step of the backend takes it**, of every project on the
  server, whatever its workflow says: the backend is the step's role's
  (`agent.backend`), and the step takes the cap with its other `needs`,
  together, before it is counted, and gives it back when it ends. A step
  sent to a worker counts too. Built-in steps (tests, merge, gates) and the
  other backend's steps take nothing.
- **A step over the cap waits**, at its step, keeping its place, as for any
  resource, in the order the steps asked. `foreman board` says
  `waits_for_resources=steps.claude_code (Claude Code runs 1 step at once
  here; held by FOR-40)`; the task's `engine.resource_wait` says the same,
  and `engine.resource_waited` the seconds it waited.
- **Changing it** stops no step that runs. A lower number holds the next
  steps until fewer run; `unlimited` lets the waiting steps go at the next
  pass. A cap set again counts the holds of the steps still running.
- **A command's hold is not refused for it.** A step holding its backend's
  cap may still wait for a resource for one command (`foreman resource
  hold`): the cap is only ever taken at a step's start, holding nothing
  else, so no task waits for it while holding what this one waits for.
- **Not the usage window.** A spent usage window is a time to wait for, not
  a number of holders: it stays its own wait
  (`docs/guide/engine-behaviour-for-operators.md`).

## A command's hold: `foreman resource hold`

For a step that needs a resource only in short bursts, so that it is free
in between: the agent runs the command that uses it as

```bash
foreman resource hold staging -- ./scripts/smoke-test.sh
foreman resource hold screen --wait-seconds 1200 --limit-seconds 300 -- npm run e2e
```

- **In turn, first come first served.** The hold is a lease, taken as a
  step's are: while the resource's holders and the steps and commands of any
  project that asked before and still wait are fewer than its number. A
  command that cannot take it waits (a command wait, apart from its step's,
  so a waiting command never moves its step's place), asks again every two
  seconds, and says once what it waits for and who holds it. Its turn not
  come within `--wait-seconds` (600), it stops waiting and does not run the
  command (exit 75).
- **A time limit.** `--limit-seconds` (900; at most six hours, a longer use
  is the step's `needs`): at the limit the command and every process it
  started are ended (exit 124) and the hold is given back. The lease has the
  limit too (`limit_at`), so the resource is free at the limit even if the
  command did not end it; a command that stops renewing (killed) lets it
  lapse within a minute. Otherwise the exit status is the command's.
- **Refused, with the reason** (exit 3): when the task already holds another
  resource, its step's `needs` or another command's hold, and this one is
  not free now. Waiting while holding could make two tasks wait for each
  other; the refusal waits for nothing and holds nothing. Name both in the
  step's `needs` instead (taken together, in one order), or ask when the
  step holds nothing else.
- **Without a hold**: a resource the step holds already (its `needs`), or
  one nobody counts, runs the command at once, saying so. The project's
  `merge` is never held this way; a worker's resource only by a step that
  runs on that worker.
- **Where the command asks.** The agent has no database (FOR-101). The
  process that runs it opens, for the step's length, an endpoint on the
  loopback address with a secret of its own, given to the agent as
  `FOREMAN_HOLD_URL` and `FOREMAN_HOLD_TOKEN`: the engine answers from the
  database; a worker passes each ask to the server
  (`POST /api/v1/worker/steps/{id}/holds/{ask|renew|give-back|leave}`, with
  the step's credential, which the agent never sees). When the step ends,
  whatever a command still holds is given back. Outside a step there is
  nobody to ask (exit 2). `foreman` must be on the agent's `PATH` (the
  service units put the program's directory first). A Codex step whose
  sandbox allows no network cannot reach the endpoint.
- **Recorded on the task**, as events of the step's run:
  `engine.resource_hold_wait` (it started to wait, for what),
  `engine.resource_hold_taken` (with the seconds waited and the limit),
  `engine.resource_hold_refused` (the reason), `engine.resource_hold_left`
  (it stopped waiting) and `engine.resource_hold_ended` (`done`, `limit`,
  `lost`, `interrupted` or `step_ended`, the exit status and the seconds
  held).
- **The shipped roles say when.** The developer runs a command that uses a
  shared resource through it, holding it for that command, never the whole
  step; the code reviewer runs such a test the same way, and a refusal or a
  turn that did not come is a test that could not run.

## Where it is kept

The tables `resources` and `project_resources` (schema version 60), and
`resource_waits` (schema version 61): one open wait a task, with when it
asked, when its engine last asked again, what blocked it and the seconds it
waited for each resource. A hold is a lease in `leases`, with
`resource_type = 'resource'`, the resource's id, and the task and run that
hold it (`task_id`, `run_id`), as the engine lock and the task leases are:
active and not expired is a holder. A resource of N holders may have N
active leases (the one-active-lease index leaves this kind out). Since
schema version 63 a lease says who holds it (`hold_kind`: `step` or
`command`) and, for a command, the time it is given back by (`limit_at`);
a wait says whose it is (`kind`), and a task has at most one open wait of
each kind. Since schema version 82 a resource has who made it (`made_by`, or
the task's id, key and project, kept without a reference to the task's row),
`remove_how`, and who last changed it and when. An agent's session login reads the registry and never changes it.
