# TESTING

## Principle

Foreman testing should verify durable workflow behavior, not just syntax.
Compilation-only checks are insufficient.
String-presence assertions are acceptable for bootstrap seams, but not as the
final validation strategy for finished product surfaces.

## Current baseline

The repo is still pre-release, so the current mandatory checks include both
repo-memory validation and code-level regression coverage:

- `./venv/bin/python scripts/validate_repo_memory.py`
- `./venv/bin/python -m py_compile scripts/repo_validation.py`
- `./venv/bin/python -m py_compile scripts/validate_repo_memory.py`
- `./venv/bin/pip install -e . --no-build-isolation`
- `npm --prefix frontend run lint`
- `npm --prefix frontend test`
- `npm --prefix frontend run build`
- `./venv/bin/python scripts/dashboard_dev.py --help`
- `./venv/bin/python -m pytest tests -n auto -q`: the whole Python suite,
  one worker per processor core (pytest-xdist), about a minute on a
  16-core machine where one worker took five. The tests are unittest
  `TestCase`s, so `./venv/bin/python -m unittest discover -s tests` still
  runs them one at a time. While working, run the touched modules alone:
  `./venv/bin/python -m pytest tests/test_x.py`.
- Foreman supports Python 3.12 only (ADR: `docs/adr/ADR-0048-python-3-12-only.md`); the
  virtual environment is a 3.12 one.
- `./venv/bin/ruff check foreman tests scripts` (install with
  `./venv/bin/pip install -e ".[dev]"`)
- `./venv/bin/lint-imports`: the layers contract in `.importlinter`
  (ADR-0032). A module imports only from its own layer and the ones below

CI (`.github/workflows/ci.yml`) runs the suite, ruff, the layers contract, the repo-memory
validation, and the frontend tests and build. The built bundle under
`foreman/dashboard_frontend_dist` is not in git: the Python job builds it
before the tests, and the tests that serve it skip when it is absent.

## Testing what runs at the same time

A test of several places (`tests/test_parallel_tasks.py`,
`tests/test_backend_step_cap.py`, `tests/test_settings_changed_while_running.py`)
must pass on a busy server (FOR-328):

- Do not assume which task's thread goes first. Force it, and run the test
  once with each first (`_goes_first`).
- Nor which task merges first: the other is then brought up to date and tested
  again (ADR-0026), so it has two test runs. Before counting them, force the
  order with the test command (`_merges_first`) and run the test with each first.
- Wait for what the test then reads (`_until`), not for a fixed time, and not
  for something written just before it: a wait is open before its event is
  written. A fixed pause is only for showing that something does not happen.
- Hold a step open with a gate the test opens, not with a `sleep` that has to
  outlast another thread.
- To imitate a busy server, delay the thread or the write inside the test
  (`_slow_down`). Never load the machine: other projects share it.

## Running the suite inside a task worktree

Foreman runs every task in its own git worktree (ADR-0012), and the engine runs
this repository's own `test_command` in that tree. Two things follow, and both
are load-bearing:

**1. The CLI suite must not repoint the operator's virtualenv.**
`tests/test_cli.py` used to run `pip install -e .` in `setUpClass` so the
`venv/bin/foreman` console script matched the checkout under test. Inside a
worktree that is actively harmful: the worktree borrows the operator's `venv/`
through a symlink, so the reinstall would repoint the operator's own `foreman`
command at a temporary tree that `mark_done` later deletes.

The suite now:

- probes which `foreman` package the interpreter imports on its own (no
  `PYTHONPATH`, run outside the repository), and **skips the reinstall**
  whenever that is a different checkout — recording the reason on
  `ForemanCLISmokeTests.reinstall_skipped_for`;
- runs every CLI subprocess as `python -m foreman` with `PYTHONPATH` pinned to
  the checkout the test file lives in, so the code under test is always this
  checkout regardless of what the virtualenv is wired to;
- uses `sys.executable` rather than a hard-coded `venv/bin/python`, because a
  worktree need not have a `venv/` at all.

The reinstall still happens in the normal case — running the suite from the
operator's own checkout — so the console entry point stays fresh there.

**2. The test command needs the local tooling.** A worktree is a clean
checkout, so `./venv/bin/python` does not exist in it until the project's
`worktree_link_paths` setting names `venv`. For this repository:

```bash
./venv/bin/foreman config foreman --set 'worktree_link_paths=["venv"]'
```

Verify both properties after changing either:

```bash
git worktree add --force /tmp/wt-selftest HEAD --detach
ln -s "$PWD/venv" /tmp/wt-selftest/venv
(cd /tmp/wt-selftest && ./venv/bin/python -m pytest tests -n auto -q)
# then confirm the operator venv still points at the operator checkout:
./venv/bin/python -c "import foreman, pathlib; print(pathlib.Path(foreman.__file__).parent)"
git worktree remove --force /tmp/wt-selftest
```

## The suite needs a Postgres

The store runs on Postgres only (ADR-0047 §2, FOR-191), and so does the suite.
Start a throwaway server of your own (rootless Docker works; version 13 is the
oldest Foreman supports) and name it:

```bash
docker run -d --name foreman-test-pg -e POSTGRES_PASSWORD=<a password> \
  -p 127.0.0.1:55432:5432 postgres:13-alpine -c fsync=off -c max_connections=400
export FOREMAN_TEST_POSTGRES_URL=postgresql://postgres:<a password>@127.0.0.1:55432/postgres
./venv/bin/python -m pytest tests -n auto -q
docker rm -f foreman-test-pg     # when done
```

Take a password that is not an ordinary word, and never `foreman`: an error's
text has every occurrence of the password hidden, so with that one "Run
`foreman db migrate` first" reads "Run `*** db migrate` first" and the tests
that look for it fail. `tests/test_ci_workflow.py` checks CI's own.

`FOREMAN_TEST_POSTGRES_URL` is the address of the server's maintenance
database, with the right to create databases. Never point it at a server
anything else uses, and never at Foreman's own database. Without it, every
test that opens a store is skipped, with the reason, and the rest run; with
`FOREMAN_REQUIRE_POSTGRES=1` a missing or unreachable server fails instead. CI
runs the suite once, on Python 3.12, with a Postgres 13 service and
`FOREMAN_REQUIRE_POSTGRES=1`.

**How a test gets its database.** From the fixtures in `tests/conftest.py` (always
a `postgresql://` address):

- Each test run builds a template database with the current schema, makes a
  database of its own for each test from it, and drops it when the test ends
  (a name `foreman_tpl_*` or `foreman_test_*`). Each pytest-xdist worker has
  its own template, so `-n auto` works.
- Function tests take the `store`, `database`, `blank_database`, or
  `make_database` fixtures. The `database` fixture gives a migrated address;
  `blank_database` gives an empty one; `make_database` creates multiple
  databases in one test; a test that reopens a store takes `store.location`,
  not `store.db_path` (which hides the password).
- `unittest.TestCase` subclasses get `self.new_database(migrated=True)` (and
  `cls.new_class_database(migrated=True)` for `setUpClass`) bound lazily by
  `tests/conftest.py`: a test that never asks for a database runs without
  Postgres (such as the Windows worker CI job), and one that asks without a
  server skips with `SKIP_REASON`. Every database created is dropped when the
  test (or class) ends. A file path is refused everywhere.

The test databases are made `LC_COLLATE 'C'`, as the store requires (it refuses
a database that sorts text by a locale: `initialize`, `check_schema` and
`upgrade` say so, with the statement that makes a right one).

**Writing a test.** SQL given to a store's connection is Postgres's: `%s`
placeholders, and a literal `%` written `%%` in a statement that has
parameters. A constraint's error is `INTEGRITY_ERRORS`, any other
`DATABASE_ERRORS` (`foreman.store`), never the driver's own. The printed
address is `store.db_path`. A time written as `…+00:00` comes back as `…Z`, and
a JSON object's text comes back as written; a test that reads a time back
compares instants.

The store's own cases: opening, migrating and checking a database
(`tests/test_store_engines.py`), projects, sprints and tasks
(`tests/test_store_projects_sprints_tasks.py`, which includes two connections
allocating task keys at once), runs, events, commands and leases
(`tests/test_store_runs_events_commands_leases.py`: two writers numbering events
while a reader never skips one, the `NOTIFY` doorbell waking the stream, the slow
poll delivering when the listener is away, and a stale lease holder's write refused
by its fencing token), and findings, gates, notifications, tokens, proposals,
definitions, the manager's turns and the overview (`tests/test_store_the_rest.py`).
Moving an old install's SQLite file is `tests/test_move_to_postgres.py`.
That a live-update stream keeps the database off the dashboard's event loop is
`tests/test_live_updates_off_the_loop.py`: it takes every connection of the shared
pool while a stream reads, and asks for another page.
`tests/test_manager_chat_off_the_loop.py` does the same for a manager's reply, and
covers a reply whose reader leaves. `tests/test_async_code_opens_no_store.py` reads every
async function of `foreman/api` and `foreman/manager`, routes included, and fails on one
that opens or uses a store itself; an async route it names becomes a plain `def`, or runs
the call on a worker thread.

### A Postgres for an agent's steps

The developer's and the reviewer's steps need a Postgres to run the suite at
all (every test that opens a store), or the
review approves what it could not run (sprint 74's defects were approved so: its
reviewer had no Postgres). The owner's decision (2026-12-03,
`docs/directions/central-server-and-workers.md`): use Docker for it for the time
being. So a project that asks gets a **container Foreman starts**, never a server
named in the configuration and never the one Foreman runs on:

```bash
./venv/bin/foreman config foreman --set agent_test_postgres=true
```

It is a host-level setting (the dashboard cannot change it). Docker (rootless
works) or Podman must be on the machine, and `postgres:17-alpine` pulled once.
Foreman's own containers run Postgres 17, not 13: the step's login may make roles
and end their connections (`CREATEROLE`, `pg_signal_backend`), because the suite's
manager turns make a session login and a test database is dropped `WITH (FORCE)`.
From Postgres 16 such a login reaches only the roles it made, and it acts as them
(`createrole_self_grant`), not as Foreman's superuser. CI's own service stays on 13,
the oldest version Foreman supports.

**One container for each step.** A step runs code nobody has read, so what it can
reach in its server is everything in it: each step has a container of its own,
which holds nothing but the step's own, and is removed when the step ends (a few
seconds to start). One that an engine which died left behind is removed when the
next step starts. The step has `FOREMAN_TEST_POSTGRES_URL` set to its login and
`FOREMAN_REQUIRE_POSTGRES=1`, so a Postgres case that cannot run **fails** instead
of skipping. A step that was to have one and cannot (no runtime, no image, a server
that does not answer) is refused, not run without. A role's own `[agent.env]` and
the host's environment cannot name another.

**The step's commands may use it.** Inside an agent's step the `foreman` command
line refuses every database but one on this server (FOR-320): to try a command by
hand there, make a database with the step's login and name it with `--db`. It
must not be the server Foreman's own database is on: every database there is
refused, whichever `FOREMAN_TEST_POSTGRES_URL` names.

**The test step carries the same mark** (`FOREMAN_AGENT_STEP`), since it runs code
an agent wrote. This suite takes it off as it starts (`tests/conftest.py`), and
has a configuration directory of its own, so the commands it runs act on
databases of the test server and find neither the live one nor a sign-in.

**The test step has one too.** The run that counts (`_builtin:run_tests`, on the
server) gets a container in the same way, and waits for a person when it cannot
be made: it does not pass with the database tests skipped. An engine that was
started with `FOREMAN_TEST_POSTGRES_URL` set uses the server it names instead.
Tests that run on a worker use that worker's own.

**What the step's login is.** Not the superuser: a role of its own, with a
password, that owns a database of its own (the one its address names) and may
create databases, which is what the Postgres cases do. It cannot run a program,
read a file, create a role, or connect to any other database of the server
(`PUBLIC` may connect to none, nor create in `public` of `postgres` and
`template1`). **No role is trusted**: `pg_hba.conf` has `scram-sha-256` for all,
and the superuser's password is Foreman's alone, in a `0600` file of the
container's state directory, which is never the directory a step is given.

**How a review's sandbox reaches it.** Claude Code's Linux sandbox runs commands
without a network of their own (`--unshare-net`): `127.0.0.1` is the sandbox's own
loopback, and a published port is not reached. The container has **no network at
all** (`--network none`: nothing in it reaches the machine's other addresses, the
dashboard included) and no TCP listener; it has a unix socket in a directory of the
host (`<state>/sockets/<id>`, `<state>` being `$XDG_STATE_HOME/foreman/postgres`,
else `~/.local/state/foreman/postgres`; the container's own state, with the superuser's
password, is in `<state>/s/<id>`, which a step is never given and so is closed whole:
a review's Read rules are listed when it starts, and a directory made beside the
allowed one later would not be), and the address is
`postgresql://login:password@/database?host=<that directory>`. For a sandboxed step
that directory is readable and creating unix sockets is allowed (which closes the
host's own socket directories to it); **no host is opened** for the database, since
a host in `sandbox_allowed_hosts` matches every port on it. The socket's path may be
107 bytes at most: a longer one is refused with the directory to shorten. The
container is named from its state directory, so two homes never meet.

**Codex steps are not given it.** Codex's sandbox refuses the unix socket (its
seccomp filter), and has no network, so a Codex step cannot reach any container.
It is not given `FOREMAN_TEST_POSTGRES_URL` or `FOREMAN_REQUIRE_POSTGRES` (every
Postgres case would then fail), and its prompt says the Postgres cases are skipped
and are not to be reported as passed. Until Codex can allow it, a project's Postgres
cases are reviewed by a Claude Code step.

`tests/test_postgres_container.py` starts containers of its own (skipped without a
runtime and the image, and in CI) and checks all of this. Its sandbox case builds a
`bwrap --unshare-net` command from the sandbox's own settings (`claude_settings`:
what is denied is empty, the allowed paths come back) and checks that a step
connects through the address it is given and makes databases, and that it is
refused as the superuser (no password, a wrong one), refused every other database,
cannot read the password file or reach another step's socket or the machine's own
address, and that the container reaches no address of the machine either. The
service is `foreman/store/postgres_container.py` (`PostgresContainer`: `private`,
`ensure_running`, `create_login`, `create_database`, `drop`, `sweep`, `release`;
`sweep_stale`); a review's copy of the database goes in the step's container
(FOR-175).

## A new request, writer or program, on a copy of the database

Nothing done on a copy of the database reaches a project's real repository
(`docs/adr/ADR-0066-work-on-a-copy-stays-in-the-copy.md`). Two tests in
`tests/test_a_copy_leaves_the_repository.py` fail until a change keeps it so:

- A new route that is not a GET is sent to a copy and to the live database. If it
  needs more than the ids of `NAMES` and an empty body, give it a good request in
  `REQUESTS` (`tests/api_requests_support.py`).
- A new function that writes a file or starts a program calls
  `refuse_on_a_copy()` (`foreman/domain/on_a_copy.py`) before it, or is named in
  `NEED_NOT_ASK` with the reason.

## A worker's tests on Windows

A worker runs on Windows (ADR-0047 section 5); the server does not. CI's
`worker on Windows (3.12)` job (`.github/workflows/ci.yml`) runs the tests of
what a worker does on its own machine, on `windows-latest`, with no Postgres:

    venv\Scripts\python -m pytest tests/test_windows_worker.py tests/test_worker_machine.py tests/test_worker_self_update.py tests/test_worker_checkouts.py tests/test_workers.py -q -p no:cacheprovider -rs

A worker's checkouts are tested there without a server process: the
`..._alone_...` tests of `tests/test_worker_checkouts.py` drive
`foreman.worker.checkouts.Checkouts` against the server's task checkout on the
same disk (`_ServerDisk`), so carrying a stopped step's uncommitted work forward
when the task's branch has moved (FOR-213), conflict markers included, runs on
Windows as it does for real (FOR-228). The same file's other tests run the same
paths through the server's routes and the store, on Linux. The files these tests
write are written as bytes: Python on Windows would write each newline as CRLF.

The job has no Postgres, so every test that opens a store is skipped there with
the reason `no Postgres for the tests: set FOREMAN_TEST_POSTGRES_URL ...`. They
run in the Linux job. They are:

- `tests/test_worker_checkouts.py`: each test that takes the `database` fixture
  (`test_a_worker_works_in_its_own_checkout_and_its_commits_reach_the_servers_branch`,
  `test_the_next_step_starts_from_what_the_server_has_and_fetches_only_what_is_new`,
  `test_commits_the_server_did_not_take_go_with_the_tasks_next_step`,
  `test_uncommitted_work_of_a_stopped_step_is_carried_when_the_branch_moves`,
  `test_uncommitted_work_that_does_not_collide_is_carried_without_a_word`,
  `test_a_step_that_commits_nothing_sends_nothing`,
  `test_a_sandboxed_step_works_on_a_copy_that_goes_with_it_and_sends_nothing_back`,
  `test_only_the_step_that_holds_a_branch_sends_commits_to_it`,
  `test_a_checkout_that_cannot_be_made_fails_the_step_before_any_agent_runs`,
  `test_a_worker_keeps_its_own_checkouts_unless_it_is_enrolled_on_the_servers_disk`,
  `test_the_test_step_runs_its_command_on_a_worker_in_a_copy_of_the_tasks_commit`,
  `test_tests_that_fail_on_a_worker_fail_the_step_with_their_count`,
  `test_tests_no_worker_could_run_block_the_task_and_are_not_a_failure`,
  `test_tests_whose_worker_stopped_answering_are_sent_to_a_worker_again`,
  `test_a_worker_stopped_at_its_machine_ends_its_step_and_takes_no_more_until_resumed`)
  and `EngineOnAWorkerWithItsOwnDiskTests`.
- `tests/test_workers.py`: every test but
  `test_the_worker_tables_are_private_and_never_copied` and
  `test_a_steps_configuration_and_its_failures_survive_the_wire`, which run.
  Each other test takes the `store` or `database` fixture, or is
  `EngineOnAWorkerTests`.

`tests/test_windows_worker.py`'s
`test_the_shell_prefix_runs_a_command_under_the_systems_bash` skips with `no
bash on this machine` where no Git Bash is found; the runner has one. Its
two tests that skip off Windows (`a job object is Windows' own`, `a shortcut
with a key is Windows' own`) run there. A test the job skips that is not
listed here is a fault of this list: the job prints its skips (`-rs`), and on
GitHub the first twenty are in the job's notice.

## A dashboard test is a signed-in person's

Every dashboard route needs a session, and a request that changes something
needs the CSRF header (ADR-0050). A test about something else builds its app
with `signed_in_dashboard_app(database, ...)` from `tests/sign_in_support.py`:
`create_dashboard_app`, wrapped so each request carries the cookie of an
administrator made for the test and the header. `add_signed_in_person` gives a
session of another person (a member, say). Sign-in itself is tested in
`tests/test_sign_in.py`, which builds the plain app and sends its own cookie;
a client there uses an `https://` base address, or a loopback one, as a
browser must.

## Slice coverage that exists today

The current suite covers:

- `tests/test_store.py` for store round-trips, status-filtered reads, run
  totals, recent-event slices, incremental event cursors, sprint-scoped event
  queries, and event retention pruning
- `tests/test_store_engines.py` for opening, migrating and checking a store on
  each engine (the ledger, a refused older or newer schema, a failed migration
  rolled back, `atomic`, rows read by name, times and JSON read as text, the
  placeholder translation, `foreman db` on an address) and
  `tests/test_postgres_schema.py` for the schema comparison
- `tests/test_store_safety.py` for WAL and busy handling, hot-write retries
  under a foreign lock, sequence-based task keys under concurrent writers,
  dependent-aware deletes and pruning, atomic migrations, the v13 to v14
  upgrade on a legacy database, and settings validation at the orchestrator,
  dashboard, and CLI boundaries
- `tests/test_runner_lifecycle.py` for the managed-process layer with real
  subprocesses (silent ticks, stderr floods, process-group kills, the SIGTERM
  handler), silent-agent time gates in both runners, the Codex startup
  timeout, the test built-in timeout, and orchestrator tick, shutdown, and
  lease-loss handling
- `tests/test_output_contract.py` for the decision grammar (prefixes,
  placeholders, ambiguity, undeclared verdicts), fence-aware and multi-line
  signal parsing, Claude result-signal deduplication, role-declared outcomes,
  review kinds and signal allowlists, the final-message marker rule, and a
  custom TOML reviewer plus tiered review flowing through the merge guard
- `tests/test_workflow_gates.py` for the shipped workflow shapes (test before
  review, a policy-governed `merge_approval` gate), gate policy settings and
  per-task overrides, auto-approval with a decision record, a human gate that
  pauses and resumes to merge, and test failures returning to develop before
  any review
- `tests/test_dashboard_safety.py` for token authentication on `/api`
  (header, alternate header, query), open shell and assets, CORS off by
  default and allowlisted origins, manager routes forbidden when disabled,
  the bounded events page, the bind security policy and its CLI flags, and
  repository path validation on project creation
- `tests/test_roles.py` and `tests/test_workflows.py` for shipped declarative
  configuration loading and validation
- `tests/test_runner_env.py` for role `[agent.env]` value resolution and
  missing-secret preflight classification
- `tests/test_stash_guard.py` for the `git` an agent finds first: two
  worktrees cannot take each other's work through the stash, every runner
  starts its agent with it, and other commands and repositories are untouched
- `tests/test_worktrees.py` for the per-task git worktrees: layout and the
  `worktree_root` override, create/reuse/remove/prune, the refusal paths
  (no branch, a path outside the worktree root, a root git would commit, a
  git without worktree support), migration 16, and the engine guarantees —
  the operator's checkout never moves during a task, agent steps and the test
  command run in the task's tree, the merge lands through the integration
  worktree, gate and quota pauses keep the tree, and `mark_done` removes it
- `tests/test_scaffold.py` for generated `AGENTS.md`, idempotent `.gitignore`
  updates (`.foreman/`), and repo re-initialization behavior
- `tests/test_context.py` for `.foreman/context.md` and `.foreman/status.md`
  rendering
- the engine tests, split by what they cover, all on the fixtures in
  `tests/engine_support.py` (`RepoTestCase`, `OrchestratorTestCase`, scripted
  executors and runners):
  `test_engine_workflow.py` (a task through the shipped workflows),
  `test_engine_branches.py` (refresh, conflicts, the default branch),
  `test_engine_gates.py`, `test_engine_agent_step.py` (backends, sessions,
  retries, heartbeats), `test_engine_recovery.py` (leases, stale runs,
  crashes), `test_engine_task_control.py` (operator changes, limits,
  dependencies), `test_engine_signals.py`, `test_engine_selection.py`,
  `test_engine_model_selection.py`, `test_engine_evidence.py`,
  `test_engine_completion_guard.py`, `test_engine_prompts.py`,
  `test_engine_sprints.py`, `test_sprint_workflow.py` (a sprint's workflow: pinning,
  adoption, its moves, the close's facts, soundness by owner)
- `tests/test_git.py` for the git helpers against real repositories
- `tests/test_store_concurrency.py` for several connections writing at once
  (lease races, event writes, task keys, cancel against engine writes)
- `tests/test_cli.py` for CLI smoke paths, explicit `--db` address
  override semantics, secure workflow initialization, live watch tails,
  monitoring command subprocess behavior, and the shipped project, sprint,
  task, run, and config command flows
- `tests/test_runner_claude.py` for Claude Code command construction, startup
  preflight, optional env passing, event mapping, signal extraction, and
  failure handling
- `tests/test_runner_codex.py` for Codex app-server startup, thread start or
  resume, startup preflight, optional env passing, approval responses, streamed
  event mapping, and failure handling
- `tests/test_dashboard.py` for the extracted dashboard service contract,
  FastAPI HTTP routes, built frontend shell delivery, frontend-dev redirect
  behavior, task detail data, human message persistence, incremental
  sprint-event stream payloads, and approve or deny integration behavior
- `frontend/src/api/` tests for the `/api/v1` client and its error envelope,
  `useResource` (stale responses ignored, errors as sentences, reload, the
  200 ms placeholder delay), and the workspace loader against fake API
  answers
- `frontend/src/app/` tests for the route table (every ADR-0020 route,
  not-found, and the terminal commands a route without a page names) and the
  shell: the not-built page naming those commands
  and linking nowhere, `/dashboard/legacy` rendering not-found, anchors,
  in-app navigation and back; `places.test.js` for the bar's entries and,
  through the whole route table, which one is selected; `Frame.test.jsx` for the bar, the path, the
  switcher and the drawer (`testing/phone.js` gives jsdom a width);
  `Find.test.jsx` for the search, its keys and the address of a key alone
- The frontend tests have a clock of their own: in every one today is
  30 December 2026, whatever the real date is (`frontend/vitest.setup.js`), so
  a date of 2026 is printed without its year and an earlier one with it. Only
  the date is set; it runs on, and the timers are the real ones. A test that
  needs another day sets it (`vi.useFakeTimers({ toFake: ["Date"], now })`) and
  ends with `vi.useRealTimers()`; `frontend/src/testing/clock.test.js` holds
  both
- `frontend/src/ui/` one test file per primitive (`Choices.test.jsx` holds the
  check box, the radio button, the select and figures)
- `frontend/src/bundle.test.js` builds the bundle as `foreman dashboard` does and
  fails when a page, a stylesheet or a script names another host; it also holds
  the fonts, their licences and the tab icon
- `frontend/src/pages/workspace/WorkspacePage.test.jsx` for rows from API
  data, the empty Needs you, Approve calling the approve endpoint and
  reloading, an API error shown, placeholders after 200 ms, and the cap of 5
- `frontend/src/styles/rules.test.js` for the design rules: no colour, size,
  radius or line weight outside `tokens.css`, no token that nothing reads, the
  breakpoints as recorded, the wordmark, no inline styles, no `fetch` in pages
  or primitives
- `frontend/src/styles/contrast.test.js` computes from `tokens.css` that text and
  the status colours have a contrast of at least 4.5 to 1 on every ground; quiet
  text is the secondary grey on the two lightest grounds, and a rule that sets
  one of them without saying so fails

## Checking the look

Tests run in jsdom and cannot see a page. `scripts/dashboard_shot.mjs` can:
it drives the installed Chrome headless and writes a PNG, after clicking,
hovering or typing if asked.

```bash
node scripts/dashboard_shot.mjs http://localhost:8080/dashboard/projects/foreman /tmp/project.png
node scripts/dashboard_shot.mjs http://localhost:8080/dashboard /tmp/add.png "click:Add project"
node scripts/dashboard_shot.mjs http://localhost:8080/dashboard/projects/foreman /tmp/phone.png --size=390x844
node scripts/dashboard_shot.mjs http://localhost:8080/dashboard /tmp/zoom.png --scale=3 --size=700x300
```

How anything is drawn is in `docs/design/look/README.md`, with a drawing for each
kind of page; put the picture beside its drawing. What a change to the frontend
is checked against, before a person sees it:

1. Tabs change what a page shows. Anything that opens another page is a
   button or a link and is never in a tab row.
2. Every step of the path and every node of the bar is a place: clicking it
   lands on a page that shows that path. No tab names.
3. One way to each place; no two adjacent controls go to the same page.
4. A block's title stands on its band, over what it names and on one left edge
   with it. It is a short name; its count and its actions are on the band too.
5. A count is a figure beside its label: smaller, a fixed gap away, on the
   baseline. It is the white number only when it counts things that wait for a person.
6. A status is a word in its colour: blue runs, red failed or is blocked, and
   the rest is plain. Nothing is orange or yellow: what needs a person is in Needs you. Green is only for lines added.
7. The same thing is said the same way on every page (checks, task counts,
   engine state).
8. Text on one line shares a baseline (check at `--scale=3`); numbers sit
   under their header.
9. A highlight stays inside its container and content does not touch its
   edge; rows of one list are one height.
10. Nothing wraps that would fit; keys and short facts never break.
11. Never show an id, a placeholder or a filler line.
12. Long lists say N of M and offer the rest; a pick shows its result beside
    the list.
13. A list with nothing in it says so in one sentence, or is not there.
14. Icons accompany words.
15. Hints say plainly what to type.

Take the shot at 1440 wide and at 390 wide. Open every dialog and menu the
change touches. Use a copy of the database when a step would change state:
nothing done on one reaches the real repository or starts an agent. What would is
refused there with a sentence, so its result cannot be looked at on a copy.

## Expected testing layers

Unit tests:

- model validation
- store round-trips
- role and workflow parsing
- signal parsing
- dashboard service payloads and action behavior
- dashboard FastAPI route behavior over ASGI transport
- dashboard shell and asset delivery over the dedicated frontend boundary
- dashboard frontend-dev redirect behavior and local proxy assumptions
- dashboard live transport serialization
- git helper behavior that can be isolated
- frontend component behavior in the dedicated React app

Integration tests:

- per-task worktree lifecycle across a full workflow run
- project initialization
- sprint and task lifecycle
- orchestrator transitions
- `development_secure` approval and denial paths through `security_review`
- event-retention pruning with preserved blocked and in-progress task history
- CLI live-tail watch behavior across project, sprint, and run scopes
- built-in test, merge, and human-gate steps
- context projection into `.foreman/`
- cross-invocation native session reuse for Claude Code, Codex, and
  non-persistent reviewer roles
- dashboard API contract behavior independent of the frontend implementation
- local dashboard dev-runner smoke behavior where practical

Runner smoke tests:

- Claude Code runner wiring
- Codex runner wiring
- preflight classification plus event capture and retry behavior

UI validation:

- manual checks against `docs/design/dashboard-v7/`
- project dashboard navigation
- sprint board interactions
- activity feed behavior and live stream updates
- alignment between dashboard sprint streaming and CLI watch tailing
- human message, filter, and approve or deny flows
- browser-driven validation for the dedicated frontend

### The browser tests

Browser tests (`tests/test_e2e.py`) are skipped in an ordinary run: the
pytest-playwright plugin is off by default (`addopts` in `pyproject.toml`),
because once loaded it leaves an event loop running on its worker and later
`asyncio.run()` calls there fail. They are a pytest run of their own, after the
ordinary one, by this one command:

```bash
npm --prefix frontend run build && FOREMAN_REQUIRE_BROWSER_TESTS=1 ./venv/bin/python -m pytest -o addopts="" tests/test_e2e.py -n 4 -q --junitxml="$FOREMAN_TEST_REPORT_DIR/browser.xml"
```

- It builds the frontend first: the tests open the built bundle, and an old one
  would pass for the new. It needs `frontend/node_modules`
  (`npm --prefix frontend ci`), the `e2e` extra, and a throwaway Postgres in
  `FOREMAN_TEST_POSTGRES_URL`.
- The browser is Playwright's own Chromium, or the installed Google Chrome where
  that is not there. `--browser-channel chrome` takes Chrome in any case.
- `-n 4` runs four at a time, each with a browser and a dashboard of its own:
  about two minutes with the build (126 to 128 s for 578 tests, on 12 cores with
  Google Chrome, 2026-12-31). CI runs them one at a time, in about ten.
- The report is a file of its own, so the ordinary run's
  (`$FOREMAN_TEST_REPORT_DIR/pytest.xml`, say) stays beside it, and Foreman
  counts both. By hand, name a directory first:
  `export FOREMAN_TEST_REPORT_DIR="$(mktemp -d)"`.
- With `FOREMAN_REQUIRE_BROWSER_TESTS=1` a browser test that would be skipped,
  for whatever reason (no bundle, no Postgres, no Playwright), fails.

To run them before every merge, a project's `test_command` is the ordinary
command, `&&`, and this one. Until it is, Foreman's test step skips them, and CI
runs them after the merge (the job `browser` in `.github/workflows/ci.yml`): run
them yourself when you change how anything is drawn. `-k TestTheLook` measures
every route at five widths against `docs/design/look/README.md`
(`tests/look_support.py`), and `-k TestOneThingOneBox` how each is divided into
blocks (`tests/one_box_support.py`; `docs/guide/dashboard-page-layout.md`,
"Checking it").

**A page is measured only once it is drawn.** Call `drawn(page)`
(`tests/drawn_support.py`) before anything that reads a size, a place, a colour
or a picture, or reads the page at once (`.all()`, `.count()`), and again after
whatever changes the page: a press, another width, a style the test adds. It
waits until the page's requests are answered, its text is in its own faces, the
pattern is there, nothing moves, and two frames change nothing; a page that
never gets there fails with what is missing. `page.goto` says less: the load
event comes before the dashboard has asked for its data. So does a wait for
`document.fonts`, or for a network that is quiet, which counts once for each
page opened. Never wait for a time instead, and never widen a tolerance for a
slow machine. `tests/test_drawn_support.py`, in the ordinary run, fails on a
test that measures without it. A test that makes a browser context itself calls
`follow(context)` first.

A picture is no exception: the tests route the browser's requests, a browser
whose requests are routed keeps no files, and a newer Chromium asks for the
pattern again as soon as a style is added to the page. A picture taken at once
shows none (FOR-417).

**Text is as wide as in a person's browser.** Playwright's headless Chromium
fits each letter to whole pixels, and a line of Hanken Grotesk is 4% longer
there than in a window: a title that fits one line needs two. The tests start it
with `--font-render-hinting=none` (`browser_type_launch_args` in
`tests/test_e2e.py`), and it measures as Google Chrome does. A script that starts
a browser of its own to measure needs the option too.

Playwright matches a link's name by a part of it:
give `exact=True` for a name that others contain. A review
sandbox takes screenshots with `scripts/review_screenshots.py`, which uses
the playwright package directly and does not need the plugin.

## Definition of done

Do not mark a task done unless:

- the relevant automated checks pass,
- new behavior is covered by tests when practical,
- user-visible changes include validation notes,
- the docs reflect the new reality.

For product UI work, "done" should include API contract coverage, frontend
behavior coverage, and browser or bundle-level validation rather than only
backend tests that inspect HTML strings.

If a slice cannot reasonably add tests yet, explain why in the developer's report and
record the follow-up explicitly.
