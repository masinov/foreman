# Changelog

All notable changes to this repository should be documented here.

The repo is still pre-release, so entries currently track milestone and repo
memory changes rather than versioned product releases.

<!-- foreman:changelog - sprints below, newest first; earlier history follows -->

## Sprint 75: the Postgres store made sound (2026-12-04)

### fix-findings-tab-test-waits-for-the-title: Two dashboard tests wait for the page title

- The Findings tab's and the project page's tests read the page's title at once, though it takes the project's name only once that has loaded; on CI's slower runner the Findings test lost the race and failed the frontend job. Both now wait for the title.

### fix-session-login-refusal-said: A refused session login says how to fix it

- When Foreman refuses the manager's session a login because everyone may create objects in schema `public` (Postgres before 15, FOR-183), the log says so with the fix (`REVOKE CREATE ON SCHEMA public FROM PUBLIC`, as the schema's owner), and the manager's message names both causes, instead of only "grant CREATEROLE", which the person had already done.

### fix-tests-a-time-ending-in-z-on-python-3-10: CI is green again: tests read Postgres times on Python 3.10, and engine tests wait for the doorbell

- Two tests (`tests/test_store_engines.py`, `tests/test_findings.py`) read a time Postgres returned (`…Z`) with `datetime.fromisoformat`, which Python 3.10 cannot read. They now turn `Z` into `+00:00` first, as Foreman's own readers do. The `python (3.10, sqlite)` job, which also runs the Postgres cases, had failed on every run since FOR-170.
- Four engine tests in `tests/test_serve.py` failed now and then on Postgres. They write from another connection during a fake clock's tick, and on Postgres the engine hears of a write only when its `NOTIFY` arrives, a moment later. They now wait for the notice (`_heard`) before the engine's next check.

### FOR-173: Postgres writers take turns as on SQLite

- Every Postgres write transaction takes one transaction-level advisory lock first, as SQLite's BEGIN IMMEDIATE does: double confirms, lost updates, the frozen-record race and lock-order deadlocks cannot happen.
- A write's wait is bounded (lock_timeout from the busy timeout), and lock timeouts, deadlocks and serialization failures are retried like "database is locked".
- The freeze-race test runs on both engines, and a double-confirm test, an opposite-order test and a timeout test are added.

### FOR-174: The lease's fencing token guards merges, events and runs, and a lapsed holder stops writing

- An engine's events, runs and task saves for a task it holds are written only under a live lease: refused once another engine took the task, or once its own lease lapsed, even before anyone took over (FOR-F17, FOR-F27).
- The merge step checks the lease before it starts and again before git lands the merge; the engine that lost its lease stops without merging or recording the merge.

### FOR-175: A review's Postgres copy is in Foreman's own container, one snapshot, always dropped, and its failures are said

- The copy is made in a Postgres container Foreman starts for the step, reached by a unix socket, never on the server the live database is on; its role reaches nothing else, and nothing of the live address's options reaches its address (FOR-F29, FOR-178's container service).
- The copy reads every table in one repeatable-read transaction and inserts self-referencing rows (duplicate findings) parents first (FOR-F30).
- A failed copy is logged and written to `.review/copy-failed.txt`; a failed drop is logged (FOR-F23).
- A shutdown mid-copy drops the half-made database, role and container (FOR-F31).
- The Postgres cases run in the container where a runtime exists (FOR-F22).
- CI pulls the Postgres image and runs the copy tests, which fail rather than skip without a runtime; one snapshot and a duplicate stored before its original are tested.

### FOR-176: Postgres connections recover: a pool, a listener that reconnects, a slow poll for the engine, the address's options kept

- A Postgres store takes its connections from psycopg's pool, checked when taken: a killed or restarted backend is replaced on the next call instead of failing every later one.
- The engine's change watcher reconnects a dropped listener (at most once a second) and moves at the slow poll's pace, so an idle engine hears a write whose notice was lost within five seconds.
- `options` in a Postgres address (`statement_timeout`, `search_path`) are kept; Foreman adds `timezone=UTC`, and `lock_timeout` unless the address sets one.

### FOR-177: The Postgres password never leaks: printed addresses, errors, argv, paths and agent sessions

- A Postgres address's password is hidden wherever it is shown: in the login (also with an unencoded `#`, `/`, `?` or `@`) and in `?password=`; every printed line is redacted, and a driver error that quotes the address is scrubbed.
- A resident `foreman serve` is given a Postgres address by environment (`FOREMAN_DATABASE_URL`), no longer as an argument that shows in `ps`.
- A refused schema's log is no longer written under a folder made from the address (`postgresql:/user:PASSWORD@host/`).
- A manager session on Postgres gets a role of its own (no `CREATEDB`/`CREATEROLE`, owns nothing, dropped when the session ends) instead of the server's login, and no database where none can be made.

### FOR-178: Postgres checks and tests: the full schema comparison, the C collation, marked tests justified, and a Postgres container for the agents' steps

- The schema test compares exact column types (a `timestamptz` turned into `text` or a `varchar` is a difference), defaults, CHECKs as Postgres deparses them, foreign key actions, `MATCH` and deferral (also unique keys), each index as Postgres writes it (method, order, nulls, operator class, collation, predicate), column collations, each merge trigger's level, `WHEN`, enabled state, function and body, and that there is no row-level security, rule or security-definer function; every kind of drift has a test that fails.
- Postgres whole numbers are `bigint` (migration 48, both engines): a priority of 3000000000 fits on both. A Postgres database that does not sort text by bytes is refused by `initialize`, `upgrade` and `check_schema`, with the statement that makes one that does.
- A project's `agent_test_postgres` (host-level) gives every agent step a Postgres of its own to test against (the owner's decision of 2026-12-03: Docker, for the time being): a container Foreman starts with Docker or Podman for the step and removes with it, with no network, a unix socket a review's sandbox can reach, and no trusted role; the step's login is not the superuser and reaches no other database, and the superuser's password is Foreman's alone. `FOREMAN_TEST_POSTGRES_URL` and `FOREMAN_REQUIRE_POSTGRES=1` make the Postgres cases fail rather than skip; a step that cannot be given one is refused, and a Codex step, whose sandbox refuses the socket, is told its Postgres cases are skipped. The service (`foreman/store/postgres_container.py`) starts or finds a container, makes logins and databases, drops them, sweeps what a dead engine left and removes the container.
- Each `sqlite_only` mark carries a reason and is listed in `tests/test_sqlite_only_marks.py`; the merge-trigger, vocabulary, schema-refusal, CLI board/status/projects, filed-from and step-record tests now run on Postgres.
- Tests for the checkpoint match, the merge order of a pruned event and the review copy keeping only its project's events, which no test failed for before.
- The placeholder translation reads code only, JSON escapes are cleaned only in JSON columns (and the check that asks the server leaves an open transaction as it was), and `json_text` gives text on both engines.
- An event stream goes by number: the first page and "load more" both, and `save_event` checks existence inside its write transaction.
- The two committed wheels are removed; `rows.py` no longer imports `sqlite3`; the NOTIFY waits and the resident-engine test wait on conditions.

### FOR-179: A taken-over engine writes nothing

- The lease check for events, runs, task saves, requested blocks, gate decisions and an agent's findings and filings runs inside a transaction that already holds the writer lock, so a takeover cannot commit between the check and the write (both engines).
- A refused write after a takeover is a lost lease everywhere: also from the error path that settles open runs, and from the resident engine's block for an engine error, which no longer unfences the task or blocks one another engine holds.
- Postgres: a busy timeout under 1 ms is 1 ms, not "wait forever", and a failed notice or COMMIT rolls back so the writer lock is released.
- Tests: `tests/test_taken_over_engine_writes_nothing.py`, including the merge's late lease check; the guide states what is and is not covered.

### FOR-180: Postgres connections fail fast and say why

- A wrong password, a missing database or a server that is down fails at once with the server's own message (the first connection is made directly, before the pool), not after 30 s with "pool initialization incomplete".
- Every Postgres connection has a connect timeout (10 s, the listener's 3 s) and TCP keepalives, unless the address sets them, so a host that drops packets no longer holds the engine's tick for minutes.
- The dashboard's requests share one pool per process (closed when the dashboard stops) instead of opening a pool and a worker thread each.
- A review copy's source connection starts read only on every connection its pool makes, as well as in its `READ ONLY` transaction.
- Tests: the listener and slow-poll tests now fail without the slow poll or the committed write, and drive the engine's wait.

### FOR-181: The Postgres password really never leaks: the API, agents' environments, the session role, every spelling of an address, and the suite green

- An address is read by libpq's rules before it is shown: a `?password=` followed by an `@`, an encoded key, `sslpassword` and a quote in the password are hidden; every `Database:` line redacts its own value.
- `GET /api/machine` and the Machine settings show the redacted address, not the password.
- No child of the engine that is not Foreman (git hooks, `npm`, the model check, tests, agents) gets the store's address under any name; a role's `env:` reference to the database variables and a project's passthrough of them are refused.
- The manager's session role cannot create in `public`, is dropped from every database (`DROP OWNED`) with a loud error if it cannot be, expires after twelve hours, and leftovers are swept at the next start.
- A session or review copy's address carries only its own login (a `?user=`/`?password=` of the live address no longer overrides it); `.review/live.url` is created `0600`.
- A manager on a Postgres server that will not make it a role says so and runs nothing, instead of falling back to a stale local SQLite file.
- The live-server leak tests use a random password and the two outdated tests expect the new behaviour.

### FOR-182: Agents' Postgres ready to turn on: review steps pass with it, a failed copy is told to the reviewer, and the container's and copy's leftovers

- With `agent_test_postgres` on, the review-copy tests skip where a step has a Postgres but no container runtime; only `CI` or `FOREMAN_REQUIRE_CONTAINER_RUNTIME` make a missing runtime fail them (FOR-F75).
- A reviewer whose database copy could not be made is told so in its prompt, with the reason, and `scripts/review_screenshots.py` prints it instead of "No database at ..." (FOR-F76).
- A review copy reads the schema the store's search path finds, not always `public`; `live.url` is `0600` from its creation; a SQLite review never sweeps Postgres containers or needs Docker (FOR-F77).
- A step with no Docker is a preflight failure, not infrastructure; a failed `create_login` removes the container and its role; a sweep cannot remove a container's directory as it starts; a private container's socket is apart from its state, so another step's password file is never beside what a sandbox may read (FOR-F66).
- The schema comparison now sees a deferrable constraint trigger, a `NOT VALID` foreign key, a function with its own settings, an invalid index, an unlogged table, an extra view or sequence, and a policy on a table without row-level security (FOR-F66).

### FOR-183: The manager's session login is dropped under a normal production login, the environment filter catches every form of the password, and the sweep is scoped to this install

- A session role is dropped under a CREATEROLE login that is no superuser (the login joins the role first, as `DROP OWNED` needs); where `public` is not the login's own and the role could plant objects there, no session login is made.
- The sweep of left-over session roles drops only this install's (role names carry a hash of the database's name), and the messages say the next session login sweeps.
- The environment filter drops any variable with the password anywhere in it (a URL, a connection string, a longer value), `PGPASSWORD`/`PGPASSFILE`/`PGSERVICE*` by name, and no longer drops `USER=foreman` for a short password.
- The sweep test uses names of its own, so parallel workers and other users of a server no longer race.

### FOR-184: The dashboard's Postgres pool stays small and lets go

- The pool a dashboard shares is 3 connections at most and closes idle ones after 10 s, so the suite and a production dashboard no longer exhaust the server's connections.
- A dashboard request while Postgres is down fails within the connect timeout and says why; the pool is dropped, so the first request after recovery is not held by the pool's backoff, and a burst opens one pool, not one waiting on another.
- The change listener's once-a-second retry counts from the end of the attempt.
- A test names that a review's copy opens its source read only.

### FOR-185: A task merged by hand shows its merge, and who merged and approved it

- `foreman task done KEY --merged <commit> --reason ...` records a merge a person made by hand: Foreman checks the commit is on the default branch, holds the task branch's head and is the commit that brought it in (and refuses otherwise), then records it as the task's merge, by that person, with their approval at the merge gate. It also works for a task already marked done by hand.
- Every count of merges counts it (`task_merges`, the review collecting, the findings a merge fixes, the outcome numbers); it never counts as work that passed by itself. The decision is `docs/adr/new-a-hand-merge-is-the-tasks-merge.md`.
- The task's Steps table reads Merge "Merged by hand as <commit>" and Merge approval "Approved", by the person, not "a user"; the steps that ran keep their results. Develop says what it did, not "Took a route".
- The sprint's list reads "Done · merged by hand" (or "Done · closed by hand"), with who, when, the commit and the reason on hover; the board's card names the person; the task's Details say it in a sentence.
- A gate decision made from the CLI names the person who made it.

### FOR-186: The suite passes in a review step with Postgres on, and on CI's Postgres leg

- Tests that make or end roles (a session login, a login with its own password) skip when the test server's login is not a superuser, instead of failing.
- `test_a_sqlite_review_never_touches_docker` is marked `sqlite_only`, so it no longer reaches for Docker or the real state directory on the Postgres engine.
- The container tests run in CI (the workflow pulls the image) and fail there without a runtime, rather than skipping.
- The suite points `XDG_STATE_HOME` at a directory of its own, and a test that would put a Postgres container's state under the real `~/.local/state` fails by name, at the moment the directory is chosen.
- Every `foreman` logger is put back as it was after each test: a test that ran the CLI turned on its JSON logging (`propagate = False`), and a later test on the same worker saw no warning in `caplog`. With the container tests running in CI, `test_a_drop_that_fails_is_logged` failed that way, by the order the tests ran in.
- `test_a_directory_swept_between_opening_and_locking_is_held_again` removes the directory as `release` does (`ignore_errors`): under load the holder made `alive` again mid-removal and the test failed on "directory not empty".

### FOR-187: A Postgres store tells a busy pool from a dead server, and the listener reconnects off the engine's tick

- When no pooled connection comes within 5 s, the store asks the server directly. A server that is down still fails the statement at once and drops the pool. A server that answers while all the pool's connections are in use is busy: the statement keeps waiting, up to the busy timeout (30 s), as it would for the writers' lock. Dashboard reads no longer fail behind a long write, and the shared pool is no longer dropped under load. A server that answers while the pool has lost its connections gets a fresh pool at once.
- A dropped pool's threads are stopped in the background, without the "couldn't stop thread" warning.
- The change listener reconnects on a thread of its own, so a host that drops packets never holds the engine's ticks. Its attempts back off from 1 s, doubling to 30 s.

### FOR-188: A Postgres store recovers from any outage: a dropped pool is replaced, never left closed

- After a Postgres outage longer than the 5 s acquire timeout, a store's pool is replaced on its next statement instead of staying closed ("the pool is already closed"): the resident engine, the lease heartbeat, the CLI and the manager work again as soon as the server does, as the dashboard's shared pool does.
- Every Postgres store, not only the dashboard's, now fails a statement that gets no pooled connection in 5 s with an OperationalError that says why; it was the pool's 30 s timeout before.

### FOR-189: Foreman supports Python 3.12 only

- `requires-python` is `>=3.12`; the `tomli` dependency, the import-linter marker and the 3.10 CI job are gone, and the layers check runs on every Python job.
- The 3.10 shims are removed: `foreman/definitions/_toml.py` (`tomllib` is used directly), the `Z` workarounds, and the `contextlib.chdir` substitute. Times ending in `Z` and in `+00:00` are still both read, with tests.
- ADR on supporting Python 3.12 only, the owner's direction, and the docs say 3.12 is required.

## Sprint 74: the store on Postgres (2026-12-03)

### docs-adr-central-server-and-workers: ADR accepted: one Foreman server per company, Postgres, its own sign-in, and workers that connect out

- `docs/adr/ADR-0047-central-server-and-workers.md` sets out the central server. It serves one company. Postgres is the only database: only the server has one, and nobody sets it up by hand: Foreman points at an existing Postgres or starts its own in a container. People sign in with Foreman's own accounts, and OAuth 2 is the protocol of Foreman's own tokens (the CLI's device code, personal tokens), and every action records who did it and for whom.
- The server keeps the engine, and workers run steps. Workers connect out over a small protocol of Foreman's own, copied from the CI runners: enrol, poll, acquire under a lease, renew, send events, finish. A task stays on its worker. An existing CI runner can run bounded steps under an unprivileged entry of Foreman's own.
- Only the server talks to the forge and holds the model keys. Workers send commits as bundles and reach models through a gateway on the server.
- The survey behind it is `docs/proposals/2026-12-03-central-server-and-workers-survey.md`. The owner's answers of 2026-12-03 are in the central-server direction.

### docs-guide-moving-the-store-to-postgres: How the store moves to Postgres, in seven tasks

- `docs/guide/moving-the-store-to-postgres.md` sets the rules while the move runs. The store runs on SQLite and Postgres until the cutover, behind one seam in `foreman/store/`. Rows read the same on both. A baseline migration and a test that compares the two schemas. Tests on both engines, each run on a database of its own.
- It lists the seven tasks, from the seam to `foreman db migrate-to-postgres` and SQLite's retirement.

### FOR-167: The store opens a Postgres database: the seam, the baseline schema, and tests on both engines

- A store opened with a `postgresql://` address (`FOREMAN_DATABASE_URL`, or `--db` given one) runs on Postgres through psycopg 3; anything else is a SQLite file as before. `foreman db version` and `foreman db migrate` work on either.
- A Postgres baseline migration builds the schema SQLite has at version 46, under that number; later migrations are written for both. A test compares the two schemas and fails on any difference.
- The store fixture runs a test on each engine, each on a database of its own made from a template; without a Postgres the Postgres cases are skipped. CI has a Postgres 13 job. `docs/TESTING.md` says how to run them.

### FOR-168: Projects, sprints and tasks on Postgres

- The store's project, sprint and task modules run on SQLite and Postgres: the activity token, task keys (found in any case), the merge records of tasks keyed late, and a task's frozen record compare-and-set no longer use SQLite-only SQL; what differs is in `foreman/store/dialect.py`.
- Task keys are allocated without gaps or duplicates when two connections write at once; a test runs it on both engines.
- Tests of projects, sprints and tasks run on both engines and are in the Postgres CI job. Test databases sort text by bytes, as SQLite does.

### FOR-169: Runs, events, commands and leases on Postgres: events numbered in commit order, NOTIFY, and a fenced lease

- Events are numbered per project from a counter on the project's row, under its lock, in the writing transaction (migration 47 on both engines), so numbers commit in order and a reader that goes on from the last number never skips an event. Cursors continue from an event's number.
- On Postgres every committed write rings a `NOTIFY` doorbell; the dashboard's event stream listens on one direct connection and reads by number, with a slow poll as the fallback when the listener is away. `data_version()` also works on Postgres.
- A lease takes its fencing number and its expiry on the database's clock in one conditional statement, renews, releases and expires by conditional updates, and a write under a lease holds the lease's row until it commits, so a stale holder's write is refused by its token.
- Runs, events, commands and leases no longer use SQLite-only SQL (`rowid`, `json_extract`, `julianday`, `sqlite3` errors); tests of them run on both engines and are in the Postgres CI job.

### FOR-170: The rest of the store on Postgres, and no database driver outside it

- Gates, holds, findings, proposals, outcomes, notifications, API tokens, the manager's records, definitions and the overview run on SQLite and Postgres: JSON lists and paths, case-blind search, upserts, flags and ordering are written once in `foreman/store/dialect.py`, and no query orders by `rowid`. Postgres keeps JSON columns as `json`, so an object's key order and text come back as written.
- The whole test suite runs on both engines in CI (`FOREMAN_TEST_ENGINE=postgresql`: a store opened on a path opens a Postgres database of its own, in the test and in the commands it starts). Tests of the SQLite file itself are marked `sqlite_only`.
- Only `foreman/store/` imports `sqlite3` or `psycopg` (an import-linter contract and a test hold it), except a review's database copy until the next task. The CLI and the manager catch `foreman.store.DATABASE_ERRORS`; a resident engine, an engine lock's heartbeat and a manager session reopen the database by `store.location`, which keeps the password that `db_path` hides.
- Text Postgres cannot hold (a NUL, a lone surrogate in JSON) is replaced with U+FFFD on write instead of failing the step; sprint checkpoint matching compares instants, not text.

### FOR-171: A review's copy of the database on Postgres

- On Postgres a review sandbox gets a database and a role of its own, holding only its project's rows and none of the tokens, notification destinations and deliveries, manager conversations or leases; `.review/live.url` holds its address and it is dropped when the step ends, also when it fails.
- `scripts/review_screenshots.py` works on SQLite and Postgres (`--db` takes a path or an address, else `$FOREMAN_DATABASE_URL`).
- `FOREMAN_DATABASE_URL` is no longer passed to an agent's or a test command's process.

## Sprint 73: the project model ADR and the dashboard leftovers (2026-12-03)

### docs-adr-what-a-project-consists-of: ADR accepted: a system is capabilities and rules that its files serve, and the work is a tree of goals

- `docs/adr/ADR-0046-what-a-project-consists-of.md` gives the owner's model its records. A system sits above the project. Capabilities, rules and functions form one side, goals and tasks the other, with revisions, and rename, split, merge and retire as operations. Foreman's project keeps its name.
- The two sides meet in two ways. A goal or task can declare a change to a capability or rule, which is decided before the work starts. All other work is placed by the files a merge or a finding touches, through their functions. Changes nobody declared are found by the sprint's review.
- A task's parent, when it has one, is a goal. A fix goes under the goal of the task that let the defect in, while that goal is open. A defect does not write a rule.
- A repository that several systems use is a system of its own. One system uses another by resting its capabilities and rules on the other's. A goal may have tasks in the systems it uses.
- Goals close under a policy, `goal_closing`, which defaults to the manager. Agents propose. The system's owner decides capabilities and rules. Proposals drawn from documents, mails and transcripts pass a gate that is closed by default. §11 lists what the central server's schema must hold.
- The owner's words on runners and OAuth are added to the central-server direction: Foreman points at an existing GitLab runner, and sign-in uses OAuth.

### docs-directions-project-ontology: What a project consists of: the owner's direction and the survey behind it

- New direction `docs/directions/what-a-project-consists-of.md`. A project is described by capabilities (what an actor can ask for), rules (musts on them or on the code), elements (files for now) and functions (what an element serves). A feature is the name of a change, and goals form one tree whose leaves are tasks.
- The survey behind it is in `docs/proposals/2026-12-02-what-a-project-consists-of-survey.md`.
- `docs/ROADMAP.md`: the ADR for this model comes before the central server's schema; its pages come after a design pass.

### FOR-163: The Workflow tab shows freeze and max_visits, and each override says where its setting lives

- Settings › Workflow: a step that freezes what it commits says "Freezes the files it commits", and a capped step says "At most N visits"; `GET /projects/{id}/workflow` sends `freeze` and `max_visits` for each step.
- Task page › Overrides: each row names the setting it overrides: Project settings › General › Who decides, Settings › Roles › <role> › Models, or the project's default model.
- Tests: a save of `development_planned` through the dashboard API keeps its routes on facts, `carry_output`, `freeze` and `max_visits`; "Start on" offers only the models a role lists.

### FOR-164: Dashboard: named toasts and Decline, clear number messages, a kept draft for the agent, a fresh sprint count after a delete

- Toasts name the sprint or task they are about ("Cancelled Sprint 56: engine truthfulness.", "Declined FOR-14."); Decline on a task's page names the task in its dialog.
- A setting that must be 1 or more says "Enter 1 or more." for 0 and negative numbers, and a retention period says "Enter 1 or more days."
- The text typed in "Tell the agent" is kept for its task when you look at another task and come back; it is cleared when sent.
- After deleting a task or a sprint, the page you land on reads the sprint again at once, not showing its old task count.
- At phone width the top bar's work menu opens between the page's margins and is no longer cut off on the left.
- Tests: a field changed elsewhere is not sent back from Edit task or Overrides, and a field changed in both places is shown before saving.

## Sprint 72: tightening and safety fixes (2026-12-02)

### feat-rests-on-scroll-to-section: Scroll the `Rests on` document viewer to the linked section by default

- Opening a `Rests on` link with a heading (`path · heading`) now locates the referenced Markdown section in the document viewer, frames it quietly, and scrolls directly to it while keeping the rest of the document scrollable above and below (`frontend/src/pages/task/RestsOn.jsx`, `frontend/src/pages/task/documentSection.js`, `frontend/src/styles/task.css`).

### feat-rests-on-windowed-document-slice: Window oversized `Rests on` documents around the linked section

- `TaskReads.get_document` now centers its `200,000`-character slice around the referenced Markdown section (`window_start`) whenever that section would otherwise be cut off, snapping the window start to a non-fenced line boundary so headings still match cleanly (`foreman/domain/document_section.py`, `foreman/services/task_models.py`, `foreman/services/task_reads.py`).
- `DocumentDialog` in `frontend/src/pages/task/RestsOn.jsx` displays the character window range when `window_start > 0`.

### feat-workflow-editor-fact-routes-and-graph: Editable fact-routed workflows and clearer workflow graph

- Workflows with conditional `when` routes (such as Planned Development) are now fully editable in the Settings → Workflow step editor: add/remove/reorder steps, edit step names and roles, edit/add/reorder/remove conditional fact rules (`If` / `And` / `Go to`) and default `Otherwise` destinations, and save directly from the form while preserving `carry_output`, `freeze`, and `max_visits`.
- Task labels and path groups used by fact routes are now manageable directly in Project settings → General (`Labels and path groups`), and the workflow editor shows configured labels/path groups with their descriptions (using a static label display rather than a dead 1-option dropdown when only one is configured).
- Workflow graph labels now use concise, readable fact phrasing (`no criteria`, `label: unclear & not planned`, `frozen file changed`) with full hover tooltips and wider text room so labels do not clip.
- Replaced status-colliding gold/blue graph accents with a neutral selected node, solid neutral next-step rail, solid green skip-ahead lines, and dashed quiet send-back lines, separated overlapping node arrowheads with crossing-free vertical port spreading, and added an inline legend explaining each line kind.

### fix-add-from-backlog-picker-polish: Polish Add from backlog picker alignment, paging, and footer

- Aligned task keys to a consistent column width (`--activity-key-width`) inside `.choice-list--picker` so titles line up regardless of key length.
- Raised the picker page size to 100, moved `Load more (N remaining)` to the end of the scrollable list so new items appear in place, and placed the steady count (`N selected · M tasks`) in the dialog footer so modal height stays stable.

### fix-backlog-task-keys-and-picker-modal: Show task keys in backlog lists and fix the Add from backlog picker

- Added a monospace `Key` (`FOR-xxx`) column to both tables on the project Backlog page and added the task key before the title inside the sprint page's `Add from backlog` modal.
- Widened the `Add from backlog` modal (`dialog--wide`), added search filtering by title or key (`Filter by title or key`) with selections preserved across queries/pages, increased the scroll container height (`--choice-list-picker-max-height`), and replaced the `Show more / Show fewer` pager with a clean count and `Load more` footer.

### fix-dashboard-coherence-and-polish: Dashboard coherence and polish fixes

- Fix token rounding boundary (`999_950` -> `1M`), blank duration formatting, sub-cent row spend omission, and separate hover/focus toast holds including tablet overlay clearance.
- Set contextual `document.title` values across project, sprint, and task routes, avoid empty breadcrumb separators while parent/leaf labels load, and keep Sign out available in `UserMenu` if `/session` fails while a token is stored.
- Add a Stop control for active Manager replies (wiring `AbortSignal` to `postLines` reader cancellation), turn off `aria-live` chatter during streaming, preserve scroll offset when loading earlier Manager turns, show proposed `description` and `acceptance_criteria` on `edit_task` proposal cards, and widen `--proposal-term-width` to `76px`.
- Polish task Activity and backlog/sprint lists: hide zero spend summaries with no runs, warn on missing `?run=` deep links, fold oversized single-line printed output, debounce backlog and finished-sprint search inputs, fix empty finished-sprint copy, guard stale sprint plan targets, add Select all to Backlog Requests, disable `Remove unused` when all working copies are in use, and prevent `.activity-table` from collapsing its Subject column below readable width.

### fix-dashboard-review-followups-and-start-on: Dashboard review follow-ups and scoped Start on override

- Prevented live-refreshed forms (General settings, Edit sprint, Edit task, and Task overrides) from silently overwriting changes made elsewhere: untouched fields adopt fresh server values, Save sends only changed fields, and concurrent edits to the same field warn before overwriting (FOR-161).
- Fixed stacked dialog scroll-lock restoration (shared open-dialog refcount), restored keyboard focus and Escape handling after refused requests, fixed `WorkMenu` active-sprint scope detection across sprint and task pages, restricted red danger styling strictly to irreversible actions, restored disabled `Sprint blocked` / `Workspace blocked` indicators, aligned Agent side bar wording with ADR-0033, hid `Stop` / `Stop all` once already stopping under a block, named the task in Decline dialogs, clamped menus on narrow viewports, and fixed Codex no-tools, unchanged "every tool except X" saves, `max_visits` on human gates, and `escalate_after` on 1-model roles (FOR-161).
- Scoped **Start on** (`ladder_start`) in task overrides so it appears only when a workflow role lists multiple models (or the task already has one set to clear), offers only those ladder models, and shows where each override's setting lives (FOR-156).

### fix-dashboard-ux-data-loss-and-controls: Fix dashboard data-loss bugs, modal dismissal, and action/hold controls

- Prevent creating a new role or workflow from silently overwriting an existing definition with the same id, and preserve `[agent.tools] disallowed` as well as workflow step `freeze` and `max_visits` attributes when saving from Settings forms.
- Harden shared UI primitives: add a header close button, backdrop dismissal, scroll lock, and in-flight mutation locking to `Dialog` (fixing unclosable `Rests on` modals and protecting one-time API token secrets from accidental `Escape` dismissal); add a red `danger` button variant and menu item styling; fix disabled gold button contrast (`1.63:1` -> readable); add `.row-link` button reset; guard `Table` `onRowClick` against nested buttons; restore `LongText` line breaks and `ResizeObserver` re-measurement.
- Stop live background refreshes from wiping unsaved typing in `GeneralTab`, `EditTaskDialog`, `EditSprintDialog`, and `Overrides`; fix client-side settings validation (negatives and zero on positive-only settings), `Changelog`/`Status and sprint copies` On/Off labels, token scope spacing, and `NewTokenDialog`/`AddChannelDialog` project-load races.
- Align hold and action controls across Workspace, Project, Sprint, and Task: add confirmations and danger styling for `Stop all`, `Finish sprint`, `Decline` in Backlog, and definition resets/removals; add a visible workspace-block banner; keep `Stop` available while a post-block step finishes; show active sprint scope and workspace-block details in `WorkMenu`; wire confirmation toasts on Sprint actions; and replace `"Interrupt and tell it now"` in the Agent sidebar with safe guidance queueing (`"Save for next step"`).
- Fix UI polish and state bugs across `NeedsYou` (Reject busy label, preserving expanded view), `SprintsTab` (phantom Start copy), `AddFromBacklogDialog` (filed tasks when Foreman does not auto-start), `PlanNewSprintDialog` (`try/catch/finally`), `ManagerPanel` (mobile header close order, empty-thread loading flicker), `Breadcrumb` (dangling `/` separators), `ChangesTab` (narrow sticky overlay), `WorkflowTab`/`WorkflowGraph` (`model_ladder`, humanized backend, `Done` target label, mobile divider), and `ActivityTable`/`MilestoneTable` (`1 needs you`, non-develop step labels, workspace milestones).

### fix-dashboard-visual-spotcheck-bugs: Dashboard visual spot-check layout fixes

- Keep the 7-character commit SHA in Task Activity `Brought in` on one line without wrapping vertically across desktop and mobile.
- Let Task Checks `Check` and `Result` columns relax their fixed desktop widths at phone width so `Detail` no longer crushes mid-word.
- Preserve horizontal scrolling on the Workflow Settings step table at phone width instead of clipping `Otherwise` at the edge.
- Adjust phone-width `.activity-table` column widths via tokens so `Review attempt 2` and `"Approved by setting"` fit cleanly without awkward truncation.
- Hide secondary columns on Backlog and Sprint task tables at phone width so task titles wrap cleanly without right-edge clipping.
- Place `Working copies` and read-only `This machine` outside the General settings `<form>` so `Save changes` and `Discard` sit directly beneath the editable settings.

### fix-definition-editor-safety-and-codex-backend: Harden definition editors and add Codex backend support in RoleEditor

- Guard unsaved edits in `DefinitionDialog` when closing via `Cancel`/`Escape`/backdrop or toggling between form and TOML text, and catch name collisions for new definitions before submitting (`frontend/src/pages/settings/DefinitionDialog.jsx`).
- Add a `"Runs on"` backend selector (`claude_code`, `codex`) across `RoleEditor` and `definition_forms.py`, handle backends without per-tool checklists cleanly in `RoleEditor`, and clear stale Claude-only disallowed tool entries when switching backends (`foreman/services/definition_forms.py`, `frontend/src/pages/settings/RoleEditor.jsx`, `frontend/src/pages/settings/RolesTab.jsx`).
- Keep `"the task is done"` selectable on non-last workflow steps and clear stale gate policy when switching a step away from `A user` (`frontend/src/pages/settings/WorkflowEditor.jsx`, `frontend/src/pages/settings/WorkflowTab.jsx`).

### fix-engine-run-task-delete-cleanup-and-waivers: Resolve engine run-task keys, clean up deleted task/sprint artifacts, and preserve merge waivers across main moves

- `foreman engine run-task <project> <key>` now resolves a task key to its internal task ID before queueing the engine command instead of failing with a foreign-key error (and `EngineService.start_agent` passes the resolved `task.id`).
- Deleting a task now removes `refs/foreman/frozen/<task>/` keep-refs alongside its worktree, and deleting a sprint cleans up every sprint task's worktree and frozen keep-refs; any cleanup failure is returned as a warning naming what was left behind without aborting deletion.
- Merge waivers now stay valid after `foreman task unblock` when the default branch moves and is merged into (or rebased under) the task branch as long as the branch's own diff against the default branch is unchanged, while any edit to the branch's own content still requires a new waiver (and updated `docs/MANUAL.md`).

### fix-merge-commit-freeze-race-and-rebase-leak: Judge the merged commit, guard frozen updates with BEGIN IMMEDIATE, and catch git 2.26+ rebase picks

- `_builtin:merge` preflight, change-file merge message, and ADR check now inspect the exact commit being merged instead of reading the live branch tip; commits made while merging or after gate approval record `engine.merge_retest` and route back to test cleanly instead of failing as a blocked merge or abandoning commits.
- `update_task_engine_state` now runs its read-merge-write inside a `BEGIN IMMEDIATE` SQLite transaction (`_write_immediate`), `_nested_state` bounds full content hashing on large untracked nested repositories, and `docs/MANUAL.md` / `ADR-0041` reflect these rules.
- The branch-leak check now treats git 2.26+ and `rebase -i` pick operations (`rebase (pick)`, `rebase (reword)`, `rebase (edit)`, `rebase (squash)`, `rebase (fixup)`, `rebase (continue)`) in the task worktree as commits made there while still keeping rebases onto a moved default branch clean.

### fix-settings-workflow-and-agent-panel-coherence: Protect unsaved General settings and align Workflow, Agent panel, and Sprint activity

- Warn before leaving Project settings → General with unsaved edits on tab switches or page unloads, and display `max_live_worktrees = 0` as empty to match its "Empty: no limit" hint (`frontend/src/ui/Tabs.jsx`, `frontend/src/pages/workspaceSettings/ConfirmDialog.jsx`, `frontend/src/pages/settings/GeneralTab.jsx`, `frontend/src/pages/settings/SettingsPages.jsx`, `frontend/src/pages/settings/settingsForm.js`).
- Surface definition load failures on `WorkflowTab` and list inactive custom/changed project workflows under `Other workflows` so they can be edited directly (`frontend/src/pages/settings/WorkflowTab.jsx`).
- Bring `AgentPanel` and sprint activity into parity with `ActivityTab` by rendering `DeveloperReport`/`ReviewVerdict`, using `stepOutcome`, `runRole`, `stageOf(task, engine)`, test counts, and `"Approved by setting"` (`frontend/src/pages/task/AgentPanel.jsx`, `frontend/src/pages/shared/activityWords.js`).

### fix-task-page-report-question-and-coherence: Fix Task-page report, question, checks, and diff formatting coherence

- Render inline Markdown consistently across `InlineMarkdown` (`markdown__inline-code`), `ReviewVerdict`, `DeveloperReport`, `Plan`, `QuestionDecision`, and `ChecksTab`, switching criterion verification/evidence back from monospace `<pre>` dumps to folded body prose (`frontend/src/ui/Markdown.jsx`, `frontend/src/styles/ui.css`, `frontend/src/pages/task/ReviewVerdict.jsx`, `frontend/src/pages/task/DeveloperReport.jsx`, `frontend/src/pages/task/Plan.jsx`, `frontend/src/pages/task/QuestionDecision.jsx`, `frontend/src/pages/task/ChecksTab.jsx`).
- Restore missing `.decision__detail` / `.decision__moved` rules, add divider/proximity spacing in `.run-report` and `.run-report__criteria`, color `S1` findings red (`--color-red`), and give `QuestionDecision` its own `.question__radio` rule and empty-options guard (`frontend/src/styles/task.css`, `frontend/src/pages/task/QuestionDecision.jsx`).
- Strip numbered criterion prefixes (`1. `, `2) `) in `ChecksTab.jsx` and preserve line numbers on bare empty context lines inside `parseDiff` (`frontend/src/pages/task/diff.js`).

### fix-ui-coherence-overrides-and-row-links: Coherent link styling and cleaner Task overrides layout

- Removed repetitive per-row footnotes under Task overrides (`Who decides…` / `Model for…`), moving the note once onto the `SectionHeading` (matching every other section in the dashboard) and fixing `.overrides` row vs hint spacing so any hint on `Start on` sits tightly under its own control.
- Removed the inconsistent underline from `button.row-link` (used by `Rests on` and `Frozen files`) and `.run-facts__pick` so in-place links match the clean no-underline, gold-on-hover link style used everywhere else in Foreman.

### fix-workflow-pages-show-routes-on-facts: The workflow pages show a routing step and the routes chosen by a task's facts

- The planned workflow's first step, Route, showed `_builtin:route` as who does it and was connected to nothing in Settings › Workflow and in its editor. It is now "Foreman, from the task's facts". Each route is drawn and said with the facts that choose it: "if the task has no criteria", "if it is labelled unclear and it was not planned yet", otherwise Develop; Develop goes back to Plan "if a frozen file was changed".
- The editor's data carries every route of a step with its facts (`routes`, `routes_on_facts`). A workflow with such routes is shown in the editor with a note that the form cannot change them; it is edited as text, as before. Foreman's own steps are said to be done by "Foreman", as the design names them.

### FOR-132: Dashboard Findings tab, Needs you line, and task page findings (FOR-132)

- Added the **Findings** tab to the Backlog page (`/dashboard/projects/{id}/findings`) with open-first then severity ordering, state/severity/escape/search filters, expandable finding details (evidence, path, sightings, duplicates, escape log & check state), multi-select accept into a new fix task, decline/duplicate/severity/undo/report/escape/check actions, server refusal messages, and control hiding when `can_decide` is false.
- Added the per-project **Needs you** line for undecided S1 and S2 findings (never S3/S4), linking directly to the filtered Findings tab, plus `open_findings` counts and `finding_id` in project SSE events.
- Added **Fixes findings** and **Findings reported** rows to the task Overview Details panel and `reported_findings` to the task API response.
- Recorded the owner's 2026-12-01 roadmap direction prioritizing multi-user central server and remote Windows worker support ahead of Phase 3 sprint workflows (`docs/directions/central-server-and-workers.md`, `docs/ROADMAP.md`).

### FOR-147: Scaffold multi-stack repository layout in `foreman init` and propose cross-stack test/code layouts

- Added read-only multi-stack layout detection (`detect_repo_layouts` and `render_layout_block` in `foreman/repo/scaffold.py`) for Python, JavaScript/TypeScript, Go, Rust, and C#/.NET repositories, emitted inside `<!-- foreman:layout -->` in new `AGENTS.md` files.
- Updated `scaffold_repository` to scaffold `docs/adr/README.md` (with `<!-- foreman:adr-index -->`), `changes/README.md`, and a short `docs/ARCHITECTURE.md` when absent, preserving any existing user files.
- Brought `docs/directions/how-tests-are-recorded-and-laid-out.md` onto `main`, added `docs/proposals/2026-12-01-code-and-test-layouts.md` (FOR-147), and updated `docs/MANUAL.md`.

### FOR-158: Collapse repo-folder line numbers and worktree roots, top-level oversized signal types, and move cut-criteria notes to descriptions

- `classify_path` and `_where_relative` now collapse `<repo>/:<line>`, `<checkout>/:<line>`, and repo-internal `.foreman/worktrees` paths (with or without line numbers) to `OWN_FOLDER` / `OWN_FOLDER_KEY` instead of `NO_PATH` or uncollapsed repo paths (`foreman/domain/findings.py`, `foreman/mutations/findings.py`).
- Oversized signal fallback (`_too_large_event` in `foreman/runner/signals.py`) now reads `"type"` only when it appears as the first or last top-level JSON key inside `_SEEN_WITHIN`.
- When `task_created` criteria are cut at `FIELD_LIMITS["detail"]`, `_cut_lines` trims cleanly at a line break and records `[criteria cut at ...]` in `description` rather than appending a fake criterion.

### FOR-159: Tighten escape log accounting, duplicate review catches, verified checks, and pruned-review reporting

- Count review catches through duplicate findings (both `source = 'review'` duplicates and `finding.sighted` review events on duplicates) in `escape_facts` (`foreman/store/findings.py`).
- Verify `record_check_added` only against merges of the check task recorded strictly after the finding was reported (`foreman/mutations/findings.py`).
- Include `reviews_of_introducing_task` on `POST /projects/{id}/findings` and `foreman finding add --introduced-by` (`foreman/services/findings.py`, `foreman/cli/findings.py`).
- Add `caught_by_review` to `MISSED_BY` (`foreman/domain/escapes.py`), the `findings` table CHECK constraint (migration 46 in `foreman/store/migrations.py`), and the dashboard UI (`frontend/src/api/findings.js`).
- Track pruned review verdict runs (`tasks.runs_pruned`, `review_findings_of_task`, `foreman finding reviews`) and bound escape share of merged tasks at `1.0` via `count_merged_tasks` (`foreman/store/runs.py`, `foreman/services/escapes.py`).

### refactor-for-157-css-sizes-to-tokens: FOR-157: Move hardcoded CSS sizes into tokens.css

- Moved all remaining hardcoded sizes from `activity.css`, `sprint.css`, `task.css`, and `ui.css` into named custom properties in `tokens.css`.
- Defined `--board-scrollbar: 0px` default in `tokens.css` so `.board-frame--cut-left::before` / `.board-frame--cut-right::after` avoid an inline `0px` fallback.
- Emptied `KNOWN_OFFENCES` in `frontend/src/styles/rules.test.js` and enforced zero exceptions with matching layouts verified via screenshots at `1440` and `390`.

## Sprint 71: findings and the escape log (2026-11-30)

### docs-findings-and-the-escape-log: Findings and the escape log: the decision

- The findings ADR (`docs/adr/ADR-0045-findings-and-the-escape-log.md`) decides how defects that agents, reviews and people find are collected, decided and turned into tasks, and how an escape is recorded and closed (ADR-0040 item 9). Nothing is built yet.
- The owner's direction is in `docs/directions/agents-report-the-bugs-they-find.md`, and the roadmap's phase 2 now ends at sprint 73.

### fix-buttons-styled-as-row-links: Buttons written as row links no longer look like the browser's buttons

- "See what changed" and "Mark as read" under Rests on, and the accept buttons on a task's frozen files, showed as grey bordered browser buttons: the `row-link` class only set a hover colour, which suits a link and not a button. A button with that class now looks like a link, faintly underlined as an action picked in place.
- The design-rule tests read the stylesheets for the first time: in tests a stylesheet imported as text was empty, so no rule about colours and sizes had ever been checked. They now read the files, and list the 12 sizes written in stylesheets before then, which are to move into `tokens.css`.
- Rests on and a task's frozen files list each item in the same shape (`ui/FactRow`): what it is on one line; then, quiet, what is known (named at a commit, changed in a merge) with the actions together at the end of that line, on a line of their own at phone width. "Mark as read" no longer carries a commit in its name; its tooltip says which.

### fix-cli-config-project-fields: `foreman config --set workflow_id=...` sets the project's workflow

- `foreman config <project> --set` with `workflow_id`, `default_branch`, `spec_path` or `autonomy_level` now changes the project itself. Before, it stored a setting of that name, which was shown and never used, so the MANUAL's way of turning on `development_planned` left the project on its old workflow.
- The workflow is checked as the dashboard checks it: one that does not exist, or whose routes name a label the project does not name, is refused.
- A project field stored as a setting by the old command is dropped by the project's next change.

### fix-sprint-70-review: A task whose cut-off step cannot be checked is never trapped

- A range that still cannot be checked is accepted by a person's next Unblock, a cancel, a mark done or a reopen, and the person's event records it as `accepted_unchecked`. Before, every Unblock and Cancel refused, and only `task delete` got the task out.
- A cancel is never refused for what the checks find: a cancelled task merges nothing, and the finding is recorded.
- A task whose worktree is gone has its commits checked alone, instead of the check failing.

### fix-test-cli-never-installs-into-another-venv: The CLI smoke tests install only into the interpreter running them

- `tests/test_cli.py` installs Foreman (editable) only when the suite runs in the checkout's own `venv/`. Run under a second Python's virtualenv in a worktree whose `venv/` linked to the operator's, it repointed the operator's install at the worktree, and `foreman` stopped importing once the worktree was removed.
- A worktree with no virtualenv now runs `test_cli.py` instead of erroring.

### fix-tests-do-not-rest-on-an-editor: The test suite no longer depends on a git editor

- CI failed on `main` from cfae1c7 (FOR-135) to fe58b1d. One test ran `git rebase -i`, which needs an editor. Foreman's agents run with `GIT_EDITOR=true`, and the worker's test step had inherited it, so the test passed in both; GitHub's runner has no editor. The test now sets its own.
- `tests/conftest.py` gives every test a git editor that fails, whatever the suite was started with, so a test that relies on one fails everywhere and not only in CI.

### FOR-83: A cap on what one task's agents file by signal, and no repeated filings

- New project setting `max_filings_per_task` (default 10; 0 to 1000): the most findings and tasks one task's agents may file by `signal.finding` and `signal.task_created` together, over all its runs, so a retry, an Unblock, a loop or a worker restart gets no fresh allowance. Past it the filing is refused with a `signal.rejected` event (shown in the Activity) and the step carries on.
- A `task_created` whose title repeats a filed, open, planned, in progress, blocked or declined task of the project is refused, naming that task; one that repeats a done or cancelled task is filed.
- Sightings, refused filings, findings collected from reviews, and what a person or the intake API files do not count. The count is kept by the filing task's key (new table `agent_task_filings`, migration 44, and the findings' own events), so pruning events or deleting a filed task does not lower it.
- A `task_created` signal sent again files nothing new, and a refused signal sent again is recorded once.
- MANUAL: "What agents may file".

### FOR-118: Merging the default branch's new commits into a task branch is no longer blocked as a leak

- When the default branch moved during a step (another task merged, an operator pushed) and the agent merged, fast-forwarded, reset or rebased onto it, the task was blocked with `engine.branch_violation` although nothing of the task had reached the default branch. Those commits now count as the default branch's own.
- A commit counts as the task's only when the task branch's reflog shows it made there, no later than the default branch's reflog names it. A task's commit pushed to the default branch is still blocked, also when the default branch moved too, and the block names only the task's commits, not the operator's.
- Such a step now reaches the write-scope check, which does not count the merged commits against the role's scope.

### FOR-125: A frozen check can be skipped without editing it: options for making sure the plan's checks ran

- A proposal in `docs/proposals/` sets out four ways to make sure a plan's checks ran and passed (report by name, configuration judged as frozen, the review citing each run, a run by node id), with their costs, what other tools do, and a recommendation for the owner. No behaviour changes.

### FOR-127: Write scope and freeze: the remaining findings of sprint 70's final review

- A clean merge of a default-branch rename of a file the branch edited is no longer blamed on the step; an edit made inside such a merge, or one that drops the default branch's change, still is.
- The engine's save no longer writes over a person's acceptance of a frozen change made between a step's end and that save: the two records are joined, the person's pins kept.
- Unblocking a person's Block whose reason carries a cut-off step's write-scope finding records what it accepts (`accepted_write_scope`).
- The merge lands the branch head its frozen check judged, not one read again after it; a branch that moved meanwhile is tested and reviewed again.
- Staging an unchanged loose file is not a change, and a nested repository already dirty when a step began is blamed when the step changes it.
- The block for an engine error still blocks when the project's definitions do not load; a step that ended and was refused is not said to have been cut off; a waiting Block with no start writes nothing; the task page's "Accept all" names the files it showed.
- Decided against: commits an agent makes directly on the default branch are not checked (agents are not sandboxed from the checkout; FOR-105 is the fix). Documented in the MANUAL and ADR-0041.

### FOR-128: Planner, routes and questions: the rest of sprint 70's final review

- The task page matches each criterion to its check the way the engine does: criteria in other scripts, or that differ only by a sign such as "≤" and "≥", no longer all show the first check.
- At the plan step's cap, accepting the change to the frozen files and unblocking goes on to the developer instead of running the planner a fourth time; the block reason says what Unblock will do either way.
- The route after a step is read once: a git error on that reading blocks the task at the finished step instead of leaving it in progress, so recovery no longer reruns the step. A route chosen when a person unblocks is a line in the Activity.
- The bound on questions in a row restarts when a person unblocks, and the block reason quotes the last question, its options and the recommendation.
- A planner sent a changed frozen file must restore it, rewrite it or accept it; one that does none of these is refused instead of sending the task round again. Its files are judged against the default branch as it was before the task.
- A reviewer that runs on the branch is no longer told "Do not edit these files"; a `visits:` route past a step's cap is accepted when the role's model ladder makes it reachable; earlier answers in a prompt are bounded; a resumed session is not re-sent feedback it already had as "Carried while you waited".

### FOR-129: Findings: a record of what is found wrong, its worked-out state, and a person's decisions

- A finding (ADR-0045) is a record of its own with a key per project (`FOR-F12`): title, detail, severity S1–S4, evidence, path, who reported it and where it was found. Migration 41 adds the `findings` table, `projects.finding_key_seq`, `events.finding_id` and `tasks.merged_at`.
- Its state (open, being fixed, fixed, closed by hand, open again, declined) is worked out from the decision and the task it was accepted into, never stored. A finding names a task by its key, which is never reused: a cancelled or deleted fix task makes it open again, and no later task with the same title takes it over. Only a merge after the acceptance makes it fixed.
- `foreman finding add|list|show|accept|decline|duplicate|severity|undo`, and the same operations under `/api/v1/projects/{id}/findings`. Accepting makes one accepted `fix` task in the backlog for several findings, or attaches them to a task that has not started, whose description and criteria then name them; all or none.
- The same report again (line numbers left out however written) is a sighting on a match that still stands; only when every match is fixed is it a new finding naming the newest.
- Only a person decides: an agent, the engine and the manager are refused in the mutation layer.
- `foreman backlog list`, `foreman task show` and the task and backlog payloads name a task's findings.
- Retention keeps a finding's events, and prunes a task's history whole as before; when a task last merged is kept on the task, so `foreman outcomes` is unchanged.

### FOR-130: Agents report findings as they work, and reviews' small findings are collected at the merge

- Agents send `FOREMAN_SIGNAL: {"type": "finding", ...}` for a defect outside their task's change; it becomes a finding with the task, run and branch head, or a sighting of one already there. Every shipped role may send it, and the prompts say when to fix, put in the verdict, report or file a task.
- A finding's title, path, detail and evidence have limits (300, 500, 20,000, 20,000 characters); a signal past one is recorded as invalid, naming the field. Paths are stored relative to the repository from any checkout.
- When a task merges, the S3 and S4 findings of each review step's last approving verdict become findings, once per task, even across a restart (`review_collections`, migration 42: run `foreman db migrate` when deploying).
- The task's Activity says "Reported a finding", a sighting, "Collected 3 findings from review", or that collecting failed (the merge stands).

### FOR-131: The escape log: what let a defect through, the missing check, and when it is closed

- A person records, on a finding, the task that let the defect in (`introduced_by`), what should have caught it first (`missed_by`: criteria, tests, review, person or no_check) and the check to add (`missing_check`), when adding it or later (`foreman finding add`, `foreman finding escape`, the API). Whether it is an escape is worked out from every recorded merge of that task, never stored; a finding that is not one says why, and a task whose review findings are not collected yet is reported as "cannot tell yet".
- Setting the task shows every finding of all its reviews, so a person can see whether one already caught the defect.
- Accepting an escape makes its missing check a criterion of the new task.
- `foreman finding check` records the check as added: verified (a path and the task whose merge added or modified it, judged from git, the path on the default branch) or a person's word with a required note.
- An escape is closed only when its finding is fixed or closed by hand and its check is recorded; a dropped fix opens it again. `foreman finding escapes <project>` lists them, open first, with what each waits for.
- `foreman outcomes` and its API count escapes by `missed_by`, by role and as a share of merged tasks, leaving out declined findings and duplicates. New columns on `findings` (migration 45).

### FOR-133: The branch-leak check finds the task's commits again, whatever their messages say or where they were made

- A commit on both the task branch and the default branch counts as the default branch's own only when the reflogs show the default branch had it first; without that evidence it is the task's, and the task is blocked with `engine.branch_violation`.
- A commit message or branch name that reads like a git operation ("fast-forward", "reset:", "rebase") no longer hides a leak, nor does a commit made on another branch and reset or fast-forwarded onto, nor a task branch deleted and made again.
- A missing or cut-off reflog on either branch, or a git error, counts as no evidence. Merging, fast-forwarding, resetting or rebasing onto a default branch that moved during the step is still not a leak, also within the same second, and a leak still names only the task's commits.

### FOR-134: A review that reaches its time limit no longer costs a develop step, and reviewers plan for it

- The code reviewer's prompt says: do not run the whole suite again when the evidence shows the tests passing on the head; when it is needed, use the project's test command as written (the prompt gives it). Every shipped reviewer prompt gives the role's time limit.
- A review (a role that writes nothing to the branch) stopped by its time limit leaves the task at the review: Unblock runs the review again, not develop and test. Visit counts are kept, so `max_step_visits` still caps it. The engine does not rerun it by itself.
- MANUAL: "A step that reaches its time limit".

### FOR-135: A commit made in the task's own worktree counts as the task's, even when the default branch had it first

- The branch-leak check reads the HEAD reflog of the task's own worktree before comparing times: a commit made there (commit, amend, cherry-pick, revert, or merge commit) counts as the task's, whichever branch had it first. A commit made in the worktree with HEAD detached or on another branch, put on the default branch, and merged back into the task branch now blocks the task with `engine.branch_violation`.
- The rule applies only to a linked worktree with its own HEAD reflog. In the repository's main checkout, where an operator may commit too, and in a worktree whose HEAD reflog is gone, FOR-133's rule holds unchanged.
- A `pull` counts as making a commit only when git says it made a merge commit, so `git pull --rebase` onto a default branch that moved is still not a leak. Merging, fast-forwarding, resetting and rebasing onto a default branch that moved are still not leaks either.

### FOR-136: Findings: accepting always makes a new task, repeats match more carefully, and every merge is kept

- Accepting findings always makes one new `fix` task. `foreman finding accept --task` and the API's `task` field are gone, and naming a task is refused rather than ignored (the API also refuses any field it does not know). Attaching copied a finding's text into a task somebody else wrote, where an edit from an older copy could drop it, the planner could be skipped, and plain criteria merged into one. Attaching will be designed again in its own task, without copying text.
- A repeat is matched more carefully. In a title, word by word, only case, spacing, the sentence punctuation `. , ; : ! ?` at a word's end and then its quotation marks and backticks are evened out, and a step that would empty a word is skipped. So `','` and `';'`, `..` and `.`, "size < 0" and "size > 0", "C++", "C#" and "C", and "x != 0" and "x = 0" are all different findings. In a path, a line number is left out only where it cannot be part of the name: `:N`, `#LN` and their ranges, lists, columns and `L` forms, and a trailing `:`; `(N)`, ` line N` and ` (line N)` only right after a file extension that has a letter in it. `notes (2)`, `report(2024)`, `release-1.2(3)` and `docs/assembly line 2` are kept whole. Paths are composed (NFC) as titles are. `image:3` is read as a line number.
- Where a repeat lands: a sighting on the most recently reported match that is open, open again or being fixed. If there is none, the most recently reported match decides: a sighting if it is declined, and a new finding naming it if it is fixed or closed by hand. Recency goes by the keys of the matching findings only, never by a sighting, a decision, or the key of an original that does not match.
- Every merge of a task is kept permanently in a new `task_merges` table, which replaces `tasks.merged_at` in migration 41. Each `engine.merge` event writes one row in its own transaction: project, task key, time, merge commit, and the default branch's commit before it. Retention and deleting the task or its sprint leave the rows, and a task that gets its key during the upgrade gets its rows too. A finding is fixed by any merge after its acceptance, compared to the microsecond.
- A finding's title is one line. Line breaks and control characters become spaces, and a title with nothing visible in it (such as a lone zero-width space) is refused, so a title can no longer add a criterion to its fix task.
- An index for reading findings by the task they were found at. The docs now say that retention prunes run by run and event by event, not a task's history as a whole. `foreman outcomes` gives the same numbers as before findings (fa46447) on the same data, with each retention setting alone and with both.

### FOR-140: The planner at its cap, main's files, and files it was not shown

- Unblocking a task at a freezing step's cap goes past the step only when a person accepted, after the block, every frozen file that was touched when it blocked, nothing is touched now, and a plan was applied; otherwise the step runs once more with the text it was carrying. The cap's event records the touched files, the reason names them and says truly what Unblock will do, the next step is told a person accepted only when one did, and a git error leaves the task blocked with the acceptance kept.
- A planner's own file is one the default branch did not have where the branch took it in (every merge base before and after the step, never main's current head): a file it merged or fast-forwarded in is not its to change, and a frozen file main added or changed may only be left as the clean merge, accepted or asked about, so a restore no longer drops main's test.
- The planner is shown every touched frozen file: the paths are listed first and never cut, the diffs share the room, and a plan that leaves one undecided is refused with words telling the person which files and what to do. `accept` takes `./tests/x.py` as `tests/x.py`.
- Earlier answers in a prompt are bounded as a section; an answer still needed, and the latest, are always whole with their lines.
- The task page keys a criterion copied with a bullet or number as the engine does, checked on one table of cases shared by the Python and frontend tests.

### FOR-142: Collecting reviews' findings never touches the merge, loses nothing, and can be retried

- An error while collecting a merged task's review findings never fails the merge step or an engine start, and one task's error never stops another's. The failure and its Activity line are one write; if even that fails, the collection waits for the next start.
- Every S3 and S4 item of a verdict is collected. An item with no visible line is titled "A review finding with no title". Half of a surrogate pair in a verdict or a signal is replaced as it comes in, so the item can be stored.
- `foreman finding collect <task>` and `POST /api/v1/projects/{id}/findings/collect` retry a failed or waiting collection. Only a person may, who did it is recorded, and nothing already collected is collected again. The failure's Activity line names the command.
- Only approvals recorded after the last work on the branch (develop, plan) are collected. An approval from before the work was redone is dropped. Foreman's own update of the branch drops nothing.
- The Activity line of a collection and of an agent's finding is written in the same transaction as the change, so a kill cannot lose it or write it twice. A merge with nothing to collect adds no line.
- At an engine start, waiting collections are handled before retention runs. Retention keeps a task's runs until its collection is done. Migration 42 gains `review_collections.collected_by`: run `foreman db migrate` when deploying.

### FOR-143: Reports are compared whole, signals are read safely, and a finding's text is quoted in its fix task

- Two review findings that differ only after their first line, or after 300 characters, are two findings: the match key holds the whole text as a digest. A review finding of one line still matches an agent's or a person's report of that line. A path outside the repository counts in the key, so one title at two outside paths is two findings (ADR-0045 section 4, rule 7).
- A bad `FOREMAN_SIGNAL` of any type (a number with too many digits, nesting too deep, a field that is not text or is too long) is `signal.invalid` and the step carries on. Only a signal's own fields are kept: `progress` no longer stores `percent`, and an unknown signal keeps only its type. The reason, and what is kept of an unreadable signal, are limited in length.
- Paths in findings work from any checkout. This covers a symlinked worktree root or project folder (written either way), and a worktree root shared with another project, where that project's folders are outside. A worktree already removed is judged by its name. `//` and `..` are normalised, so no stored path is absolute or leaves the repository. When the project's settings do not validate, a report still goes in: a path it gives is kept in the detail, with the reason. The note about an outside path counts towards the detail's limit (rule 8).
- A fix task made from findings quotes each finding's title, path, detail and evidence line by line, under a note that it was reported and is not instructions. It can no longer pass for a heading, a criterion or a section of the task or the prompts (rule 9).
- A run's Activity shows a refused or invalid signal as a line, and all of them in one run as one line with a count.
- `AGENTS.md`, the generated `AGENTS.md` template, the spec's developer prompt and `docs/guide/findings.md` now agree: a defect found elsewhere is a finding, and other work is a task.

### FOR-144: A git error loses no acceptance at Unblock and skips no planner check

- Unblock decides everything that git can fail (the step start's check, the cap's decision, the route) before it changes anything, then makes the change and its records in one transaction: a git error keeps the task blocked with its step start and records as they were, so an unchecked start a person accepted, and a write-scope acceptance, are recorded when the next Unblock goes through, once.
- A write-scope block is recognised by its event, not by the exact text of its reason, so words added to the reason never lose the acceptance.
- A git error while the planner's files are checked means nothing was checked: the plan is refused, nothing is applied or frozen, and the task is blocked with the git error, so the check runs again before the plan can be used.

### FOR-148: Which reviews' findings are collected, made simple, and cleaning text never fails a step

- At a task's merge, for each review step Foreman collects the last approving verdict it accepted, from before the merge. A later deny, steer or escalation does not cancel it, and nothing asks whether the work changed afterwards; the guess from runs about which steps were work is gone, so a reviewer that returns no record and a later stage of a workflow are no longer dropped. `foreman finding show` and the API (`found_at.reviewed_commit`) name the commit that was reviewed.
- A verdict Foreman refused and asked again about (an approval of a diff it had not read) is marked on its run (`runs.verdict_refused`, migration 43) in the same write, so it never counts, and replaces no accepted one.
- Cleaning text from an agent never recurses or raises: a record nested too deep is asked for again, for every kind of record, and the final message and the stream's events are cleaned before they are read or saved, so half of an emoji in a verdict's own words no longer fails the task.
- A task with any earlier merge (also from before the upgrade) is not collected; the retry command names `--project`; a retry that fails gives its reason; a title loses all its leading bullets and numbers.
- A change made inside a caller's transaction is undone, and only it, when it fails, and a commit that fails rolls its transaction back, so a recorded failure is never beside half of what failed.

### FOR-150: Comparing a long review text takes linear time, and signals that worked before still work

- Collecting a review finding no longer takes quadratic time on a long run of punctuation (a 200,000-character word took more than 90 s, holding the write lock). Punctuation is taken off with `str.rstrip`, only the first 20,000 characters of a review's text are compared, and a path is bounded before its patterns run.
- A long `blocker` or `progress` message, `task_created` description or criteria is cut at 20,000 characters with a note, and the signal is read, as before. `criteria` may be a list of lines. Hard limits apply only to a finding's fields, and the raw line has only a loose bound, so a finding that JSON escapes is read.
- Any error while checking a path (a folder name too long for the disk) means the path is outside the repository, and the report is kept. A removed worktree is the project's only by the key of one of its tasks or merges. A relative path reads no settings, and one through `.foreman/worktrees/<key>/` is stored relative to the worktree.
- A path that is only the repository's own folder (`.`, `./`, `a/..`, `.:12`) is no path and is never stored as one.
- A failed collection can be retried by the key of a task that was deleted (`foreman finding collect`, the API).

### FOR-151: A resumed task keeps its resume point, label edits reach the next route, and a retry can fall back to the whole prompt

- A resumed task no longer loses its resume step and the text it carried when the engine leases it: they stay until the next step's own resume point replaces them. A block at a step's cap, by a project limit (visits, task or sprint cost, task time) or with the models exhausted keeps them, and a crash before the step runs leaves the task resumable at that step.
- Unblocking a task blocked by a project limit or with its models exhausted carries on at that step with its text, instead of starting the workflow over. The visit counts start over, as before.
- A label a person adds or removes while a task runs now reaches the next `label:` route: labels are refreshed between steps with the other fields a person edits, and a test fails when an editable field is left out.
- A corrective retry that resumes an agent session now passes the whole first prompt with the correction as its fallback, so a session the backend refuses starts again with the task, not the correction alone.

### FOR-155: A signal's size judged by its fields, a blocker too large still blocks, and a line number alone is no path

- A signal's size is judged by its decoded fields, not by its raw line: a finding within every field limit is read however JSON escapes it (an emoji is twelve characters). The raw line is bounded only against memory, at 8 MB. Past it, a blocker still blocks the task ("a blocker too large to read") and any other signal is recorded as invalid with its type. An unclosed signal of many long lines is read in linear time.
- A `criteria` that is cut is cut at a line break, and the note is a line after the last criterion. A review finding's text is read to 100,000 characters when it is collected.
- A path that is only a line number (`:12`, `:`, `./:12`, `:L3`) is no path. The repository's own folder (also a task's worktree folder itself, relative or absolute) has a key no file can have, and its detail says "the repository's own folder". A path through `.foreman/worktrees/<key>/` is stored relative to the worktree even when the settings do not validate.
- `foreman finding collect` for a deleted task's key that two projects have rows for asks which project; a retry for a deleted task says its reviews went with it.
- ADR-0045 rule 8 is corrected (ownership goes by a task's key, not the key prefix; only an absolute path reads the settings), and rules 10 and 11 are added.

### FOR-160: A limit reached at an approval step can be unblocked, and a label added during a step reaches that step's route

- A block by a project limit (visits, task or sprint cost, task time) or for lack of a model is an engine block wherever the task stands, a human gate step included. Needs you shows it as Unblock and not as an approval to give, and Unblock resumes the task at the gate once the limit allows; the gate then decides as it would have. This holds for a task resumed at the gate and for a review whose cost crosses the limit just before it.
- A label added or removed while a step runs reaches the route after that step: the fields a person edits are read again just before the route is chosen.
- Tests keep the reviewer's reproductions and its guards, including the one that fails when a retry after an answer is not given the whole task.

## Sprint 70: write scope, frozen checks and the planner (2026-11-28)

### fix-sprint-69-routes-review: The independent review of FOR-108: routes are followed everywhere a task moves on

- A person's decision at a human gate takes the route its task's facts choose, and the Activity records it, as the engine's own moves do; it took the first route, so an approval could skip a security review or go round for ever. The branch-moved retest and what a gate card says a decision leads to choose the same way.
- When a review or the tests send work back through routes, the step charged with the failure (and moved up its models) is the one the task goes to, not the first route's.
- A project's `labels` or `path_groups` changed, or a workflow's text saved, is refused when a workflow in use would name what the project does not; one such edit stopped the project's engine.
- A rename counts as both its paths in `changed:` and `changed_only:`; change facts after the merge step are refused (they could never hold); a loop of routing steps alone is refused; a reviewer that can change no file does not count as a step that commits.
- Facts said together read "only docs or tests changed and labelled ui"; the routing step's run reads "Routed".
- The route tests run on Python 3.10, as CI does.

### fix-verdict-command-wrappers: A review's cited command matches when it ran under `timeout` or `env`

- A command run as `timeout 600 npx vitest run …`, `env -u X pytest …`, `CI=1 pytest …`, `time`, `nice` or `nohup` now counts as the command a review cites without the wrapper, and the other way round. A reviewer was refused in sprint 70 for citing its tests without the `timeout 600` it ran them under.

### FOR-112: A question's answer reaches a session that was dropped and the rounds that follow, asks are bounded, and Needs you shows the question

- A step resumed with a person's answer whose session the backend refuses starts a fresh session with its whole prompt and the answer, not the answer alone. A resumed session is also given what the task carried while it waited (a refreshed branch's notice) and the answers given at other steps.
- A step that asks three questions in a row without work in between is blocked, and the reason and a `workflow.questions_exceeded` event name it (`MAX_ASKS_IN_A_ROW`).
- Every later round of a step, and every other step (the reviewer), is given the task's answered questions as context, so it does not ask them again or fault work that follows them.
- Needs you shows a question over up to three lines, with its facts on a line below, instead of a few words.

### FOR-113: A git error while choosing a route no longer reruns the step that had finished

- When git cannot be read while a route on change facts is chosen, the task blocks with the reason before the step's failure is charged, and unblocking chooses that route again instead of running the finished step once more.
- A `visits:<step>>=n` route with n above that step's own `max_visits` is refused when the workflow loads: the cap blocks first, so it could never be taken.

### FOR-114: A role declares its write scope, and a step's commits are checked against it

- A role may set `write_scope` under `[agent]`: `"none"`, `"all"` or a list of path patterns (the form of a project's path groups). A role without it is not checked.
- After a step that ran on the branch, the paths its own commits changed (renames count both; commits brought in from the default branch do not) must be inside the scope, or the task is blocked with the paths named and an `engine.write_scope_violation` event. `foreman task unblock` clears it.
- A role with `run_scope` `none` or `sandbox` may declare only `"none"`; the loader and the editor refuse the rest.
- The shipped `developer` is `all` and the four reviewers `none`. Settings › Roles and the role API show and save the field; the MANUAL documents it (ADR-0041 amendment).

### FOR-115: A step can freeze what it committed, and frozen_touched becomes a fact and a merge check

- A workflow step may set `freeze = true`: when it ends without an error, the files its own commits changed are frozen for the task with the commit they were frozen at (a numbered migration, `tasks.frozen_json`). A later visit freezes again. The Activity says "Froze 3 files" and the task page lists them.
- `frozen_touched` is now a route fact (usable with `not:`): a later step's own commits changed a frozen file; changes from the default branch do not count. The write-scope check no longer blocks that change.
- A workflow is refused when a step after a freezing step has a role whose write scope can cover the freezing role's and no route on `frozen_touched` from it.
- The merge refuses a branch where `frozen_touched` holds, naming the files and the step; `foreman waive-merge --type frozen_files_touched` clears it for that commit. The MANUAL documents all of it.

### FOR-116: A planner role writes a task's criteria and checks before the developer starts

- A shipped `planner` role (write scope: the test locations, no session, may ask) and a `development_planned` workflow: a route step sends a task with no criteria, or labelled `unclear`, to `plan`, which freezes the checks it commits, then on to `develop`. The `development` workflow is unchanged.
- A `plan` record: criteria each with how it is checked (a test, a command or the reviewer's judgement), and expected files each with why. A malformed plan is an error outcome.
- When the planner finishes, the task takes the plan's criteria (a task that had its own keeps them, plus any the plan marks as added), with an `engine.plan_recorded` event and the Activity line "Planned: 4 criteria, 3 checks, 5 expected files".
- The developer's and reviewers' prompts get the plan through a `{plan}` placeholder; the planner's reasoning is never an input. The task page shows the plan under the acceptance criteria. The MANUAL says how to turn it on.

### FOR-117: Write scope: merges, interrupted steps, rewritten history and uncommitted files

- A merge commit counts its own changes (a conflict resolution, an edit made inside the merge); a clean merge of the default branch adds nothing.
- The head a scoped step began at is kept on the task until its check has run, so a step that was cut off is checked when it resumes.
- A step that rewinds or rewrites the branch, or leaves out-of-scope files uncommitted in the worktree, blocks the task with its own reason.
- Unblocking a write-scope block accepts those commits and files (recorded on the unblock event) and starts the workflow over; the block message and the MANUAL say so.
- The role editor offers only "Nothing" for sandbox and `run_scope none` roles; a `write_scope` key outside `[agent]` is refused; a path's whitespace is matched as written.

### FOR-119: Write scope: a stale start head, a lost rename, and files other steps left

- A scoped step's start head is written right before the step runs and dropped by every block and unblock, so a later visit of a step never inherits another step's commits; an error that blocks a cut-off step runs the check at that block.
- A rename's source path counts even when a later commit edits the destination, and a merge of the default branch that keeps none of its change to a path counts that path.
- Uncommitted files are blamed on a step only when new or changed since it started (a content hash is noted at the start); sandbox and `run_scope none` roles skip the worktree check; files accepted by an unblock are not blamed again.
- The role editor keeps "Not said" for a sandbox or `run_scope none` role with no write scope; a `write_scope` outside `[agent]` is refused in any table; the violation and accepted-scope events list the first 200 paths and a count; `is_ancestor` raises on a git error.

### FOR-120: A change to a frozen file is judged by its content, and a person can accept it

- Whether a frozen file was touched is now read from its content (the frozen content, or its clean merge with the default branch's change), so a rewrite of the branch, a conflict resolved to one side, a blocked step or an unblock cannot hide a change; the merge refuses a touched file whether or not the completion guard is on.
- A freezing step that visits again freezes only the files it committed again and is shown the changes made to the others, with their diff (`{frozen_changes}`).
- `foreman task accept-frozen <task> [--path P ...]`, the API and an Accept control in the task page's frozen list accept a change, recorded with who and when; it replaces the merge waiver for frozen files.
- Workflows are refused for a `frozen_touched` route to the merge or past it without a human gate, or from a step no freezing step precedes; `load_workflows` now runs the freeze rule for shipped workflows.

### FOR-121: The planned workflow keeps the plan's checks: a seeing loop, an anchored scope, criteria kept

- On a change to a frozen check the planner is shown the diff and restores, rewrites or asks; its `decision` goes back to the developer, whose `{plan}` lists the frozen files and says not to edit them.
- The planner's write scope is anchored to test locations (no more `**/test_*.py`), its prompt shows it and asks for failing checks in new files; a plan naming a file it did not add, a line break, a not-added criterion the task lacks, or an oversized plan is refused.
- Criteria filed without bullets stay one each after a plan adds one; an added criterion is dropped only when it equals a filed one; only an applied plan is read back; an applied plan answers the `unclear` label.
- The task page shows each criterion's check inline, with who wrote it.

### FOR-122: A step's start is never dropped unchecked

- A step that was cut off (a pause, a restart, a lost lease) has its write-scope and frozen-file checks run on its range before anything clears its start: a person's Block, a cap, limit or models-exhausted block, an unblock, a cancel, a mark done, a reopen and the block for an error. A finding blocks the task; a check that cannot run blocks it saying so.
- A clean merge of the default branch into a branch that already held its change is no longer blamed on the step; a start head git no longer knows is reported as a rewrite of history.
- The snapshot of loose files includes staged content, reads large files in chunks and names a nested repository; a start with no snapshot takes one instead of blaming every loose file.

### FOR-123: Frozen files: the default branch's change is kept, uncommitted touches count, accepting does not race the engine

- A frozen file the default branch changed is untouched only if the branch holds the clean merge of both; keeping the frozen version (a conflict resolved to the branch's side, or a merge then a restore) is touched, so the merge no longer reverts the default branch's change unseen. A change of mode, and a rename or deletion by the default branch, are touches too.
- A touch is judged on both the branch head and the worktree's uncommitted content, and the merge judges the commit it lands (the approved one).
- `foreman task accept-frozen` shows the touched files and the head, and accepts with `--head <sha>`; the API takes `expected_head` and the task page sends the head it showed. A moved branch and an uncommitted-only touch are refused; only the frozen record is written, as a compare-and-set.
- Only a step that sets `freeze` is given the diff of a frozen file's change; a touch is named "noticed after step X". A `frozen_touched` route that reaches the merge through built-in steps is refused when the workflow loads.
- Reading writes no keep-ref, and a finished task's `refs/foreman/frozen/` refs are deleted.

### FOR-124: Planner: its own check files, every criterion shown, a planned fact, accepting as is

- A planner's check may be in a file it fixed in a second commit, or wrote in a refused step; a `test` check may name its file in backticks, quotes, with `./` or a colon. A plan whose commits modified a file that existed before the task is refused.
- The task page lists the task's own criteria with each plan check attached, and says who wrote each one correctly after a re-plan.
- New route fact `planned`; `development_planned` routes `["label:unclear", "not:planned"]`, and every caller of a route gives the same answer. `label:unclear` is no longer a special case.
- The planner's record may `accept` touched frozen files as they are; Foreman freezes them and records it as the planner's.
- The developer is told a wrong frozen check is a question to a person; the frozen section of `{plan}` comes first and is never cut, and every field of a plan is bounded.

## Sprint 69: routes on facts, a cap per step, a question to a person (2026-11-28)

### fix-sprint-68-review: The independent review of sprint 68: the review sandbox and the database

- A branch under review can no longer configure its reviewer: the step loads no project settings and runs no hook, so a `.claude/settings.json` committed on the branch does nothing.
- An agent is never given the Claude Code session the engine was started from (`CLAUDE_CODE_MESSAGING_*`, `CLAUDE_CODE_SESSION_*`, `CLAUDECODE`, …), and a sandbox allowed unix sockets no longer opens `/run/user/<uid>/cc-socks`: a reviewer could talk to the operator's own session.
- Each sandboxed step has a short temporary directory of its own, removed with it; Claude Code's shared `/tmp/claude-<uid>` is closed to it.
- The database copy in a sandbox is opt-in (`sandbox_database_copy`) and holds only the project's own rows, without API tokens, notification destinations, the manager's conversations or leases, vacuumed.
- Codex: a role only not given Bash keeps the shell it reads with (read-only, asked about the rest); a Codex sandbox excludes the host's `/tmp`; `CODEX_*` keys are masked; `accept_open_reads` is never passed to Claude Code.
- A sandbox clone has the repository's git identity, is recognised as Foreman's without its marker, and the suite sets its own identity, so the tests pass inside a sandbox.
- `FOREMAN_DB` is never given to the test command, the worktree setup command or an agent, and a project cannot pass it through; `worktree_link_paths` refuses the database, `.foreman/` and `.git`; discovery stops at `.foreman/`, and in a worktree says the database is out of reach on purpose.

### fix-sprint-69-review: The independent review of sprint 69: questions, caps, labels and cited commands

- A step that asks a person is checked for the task's commits on the default branch before it waits, as every other step is: committing to `main` and then asking no longer slipped the task's work past the check.
- A person's answer reaches the step it answers even when the engine wrote a run in between (a Stop, a pause, crash recovery, a notice that a document changed), and is used once.
- Two answers sent at once record only one; the other is refused. A person's name keeps its case in what the agent is told; `foreman run --task` on a waiting task says to answer it; a chosen option on the task page is cleared by choosing it again.
- A review no longer gets credit for a command it only named: heredoc bodies are not commands, and `(` or `{` opens a group only where a command starts (not in a function's definition, an array, `echo (…)` or `echo { …; }`). A read that takes a `$( )` substitution is still a read.
- A step's cap keeps its resume point when it blocks a resumed task; only a block the cap made is taken for one when unblocking; a human gate takes no `max_visits`; a step that moves up its models gets room for those failures under its cap.
- Adding a task without labels never reads the project's settings; path patterns that would crash or never match (`[z-a]`, `./docs`, `docs//a`, `[[:alpha:]]`, `C:/x`) are refused when saved, and a trailing `/` matches a directory only, as in gitignore.

### fix-verdict-ran-message: A refused review is told what its role accepts

- When a review's approval is refused for a criterion without what the role needs, the message now says only what that role accepts. A reviewer that must cite a command it ran was told it could "read the code", did so, and was refused again (FOR-108's review, 2026-11-28); it is now told that reading is not enough and to run a command that shows the criterion, or mark it judgement with its reason.

### FOR-107: Tasks carry labels, and a project names its labels and path groups

- A project names its labels (`labels`: a name and a one-line meaning) and its path groups (`path_groups`: a name and gitignore-style patterns relative to the repository) in its settings; both are validated, shown by `foreman config`, and not host-level.
- A task carries labels (migration 37; existing tasks get none): `foreman task add`, `task edit` and `backlog add` take `--label`, `task edit` also `--remove-label`; a label the project does not name is refused with the names it does, and removing a label from the setting leaves tasks as they are.
- The API returns `labels` and `unknown_labels` on a task and sets them on create, file and edit; the task page shows them as a muted line under its title, a label the project no longer names marked "(unknown)".
- `foreman.domain.labels` answers which path groups a set of changed paths falls in (`changed_in`, `changed_only_in`), for the routes that read `changed:` and `changed_only:`.

### FOR-108: Routes chosen by facts, and a routing step without an agent

- A transition may carry `when`, a list of facts that must all hold (`label:<name>`, `no_criteria`, `changed:<group>`, `changed_only:<group>[,<group>]`, `visits:<step>>=<n>`, each optionally prefixed `not:`). Routes from one step and trigger are tried in the file's order and the first whose facts hold is taken; the last has no `when` and is the default. Workflows without `when` behave as before.
- `_builtin:route` is a step with no agent whose outcome is always `go`, so a workflow can choose a path before any agent runs.
- A workflow is refused before it runs when a fact is unknown (`frozen_touched` by name, until write scope exists), a default is missing or not last, `visits:` names a missing step, a change fact is tested before any step that commits, or a route names a label or path group the project does not name (checked when a workflow is set for a project and when the engine starts).
- Every route taken is recorded on the task with the facts that chose it (`workflow.route_taken`) and shown in the Activity: "Took the route to plan: no criteria", or "No route's facts held: the default, to develop". The workflow form refuses to save over routes it cannot show.
- ADR-0041 has an amendment giving the syntax; the manual's Workflows section documents it.

### FOR-109: A step can be capped: max_visits on a workflow step

- A workflow step may set `max_visits = <n>` (a positive integer, validated when the workflow loads). Before the task enters the step for the (n+1)th time it is blocked, with a reason naming the step and the cap and a `workflow.step_cap` event; the project's `max_step_visits` still stops a loop in a step without a cap.
- `foreman task unblock` and the task page's Unblock clear it: the task resumes at the capped step, which runs once more with the counts kept. `foreman task unblock --reset-visits` (API `reset_visits`) starts every count over.
- The MANUAL documents `max_visits` and when to use it rather than a `visits:` route.

### FOR-110: An agent may ask a person a question, and the answer goes back into its step

- `ask` is an outcome any agent role may declare (the shipped developer and the code and frontier reviewers do). The question is a record with the question, two or more options and a recommendation; a malformed one is an error outcome.
- The task waits as at a human gate, holds the queue, and shows in Needs you ("Answer question") and as the task page's decision, with the options, the recommendation marked and a field for an answer in words.
- Answer with `foreman task answer <task> --option <n> | --text <words>`, on the task page, or `POST /api/tasks/{id}/answer`. Who answered and when is recorded and the Activity shows both. The same step resumes its session with the answer as the next message, or runs again with it in its prompt; its visit count does not grow.
- The human gate keeps approve, deny and steer for now (see the manual).

### FOR-111: A command run inside ( ) or { } is matched when a review cites it

- A line is split at a subshell's `(` and `)` and a group's `{` and `}`, so a command run in a group counts as a simple command of its own.
- `$( )` substitutions are looked into (the shell runs them); quoted text is not.

## Sprint 68: the database and the reviewer kept apart (2026-11-27)

### docs-direction-project-memory: A memory Foreman keeps, recorded as a direction

- `docs/directions/a-memory-foreman-keeps-and-loads.md` records the owner's direction (2026-11-27): a memory that Foreman keeps per project, workspace and role, and loads into the steps it is for, apart from a person's own memory. Roadmap stage 9.

### fix-sprint-67-review: Fixes from the independent review of sprint 67

- A review step that moved the task's branch and then pushed now has the branch put back; before, the push was reported and the branch stayed moved.
- `run_scope = "none"` refuses every Claude Code tool that runs a command (Bash, Monitor, PowerShell), not only Bash. The MANUAL now says what the review sandbox does not stop: an agent that sets out to push can still do so with your credentials, and on Codex the scope is not enforced.
- The manager's sessions, and the model check, are started with Claude Code's auto-memory off, as agents are. The MANUAL no longer says the setting keeps an agent from writing those files.
- A branch that changes while its task waits at the merge gate is tested and reviewed again and comes back to the gate, instead of being blocked for an unblock.
- A worker killed hard also ends the tools its agents started in sessions of their own (Claude Code runs each Bash command that way), and its guard processes are reaped.
- The systemd units are given the installer's `PATH`, so `claude` is found, and restart thirty seconds apart, so a worker killed hard gets back in once the dead one's lease runs out instead of systemd giving up.
- `scripts/review_screenshots.py` migrates its copy of the database, so a branch that adds a migration can be looked at.
- A skipped update over uncommitted work tells the developer once, and to commit that work rather than discard it.
- Reads before the first edit: a here-string (`<<<`) is not taken for a heredoc, and `open()` counts as a write only with a real write mode.
- The test that leaves an asyncio loop running is failed by name and the loop cleared, so the tests after it on the worker are not failed too.

### FOR-100: The reviewer runs in Claude Code's sandbox, in its own clone

- A sandboxed step (the code reviewer) runs with Claude Code's sandbox on: it writes only in its working copy, reaches no host but the project's `sandbox_allowed_hosts` (`localhost` works), cannot read your home directory or your other projects, and does not see `ANTHROPIC_*`/`OPENAI_*` keys. A machine without `bwrap` and `socat` fails the step with the reason.
- The working copy is a clone of the commit under review, with no remote; a ref or config changed in it never reaches your repository. The task's branch is still checked and put back. The git push guard in the environment is gone.
- New host-level project settings: `sandbox_allowed_hosts`, `sandbox_read_paths`, `sandbox_allow_unix_sockets` (a browser needs it; `/run` and the temporary directories are then closed). A snapshot of the database is put at `.review/live.db` for `scripts/review_screenshots.py`.
- Codex: a sandboxed step runs in Codex's `workspace-write` sandbox without network; a role that runs no command asks about each one and Foreman declines. A `sandbox` role on Codex is refused at load unless it sets `accept_open_reads = true` under `[agent.flags]`.
- The developer step is still not sandboxed. See the MANUAL's "The review sandbox" and the ADR `docs/adr/ADR-0044-claude-code-sandbox.md`.
- The test suite removes the git environment variables (`GIT_CONFIG_PARAMETERS`, `GIT_DIR`, ...) it is started with, so a run inside a push-guarded sandbox cannot be read as a push.

### FOR-101: Only `foreman db migrate` migrates the database

- Every command that opens the database (`foreman run`, `backlog list`, `task show`, the worker and the dashboard) creates a new one at the latest version but refuses an existing one at another version, changing nothing in the file. Older: run `foreman db migrate`; newer: upgrade Foreman.
- A command finds its database in the repository it runs in, never in a parent: the search stops at the first `.git`. A task worktree or sandbox finds none unless given `--db` or `FOREMAN_DB`.
- `foreman serve` and `foreman dashboard` exit with status 78 when they refuse the schema; the systemd units do not restart them (`RestartPreventExitStatus=78`), and the worker writes the reason to `.foreman/serve.log`.

## Sprint 67: the core can be left alone (2026-11-27)

### docs-direction-assay-any-client: Assay serves any client; Foreman is its first

- `docs/directions/assay-and-foreman.md` records the owner's decision of 2026-11-27: nothing in Assay names Foreman or bends to it. Foreman reads Assay's public API, and anything more it needs is built on Foreman's side.
- Assay's S4 is shaped from its own specification (briefing with a snapshot id, bindings with the client's revision and that snapshot, findings any client reads).

### docs-roadmap-timeline-2026-11-27: The roadmap's order is one timeline

- `docs/ROADMAP.md` lays every stage and owner direction on one timeline by priority and dependency (owner, 2026-11-27): fixes to the core, the rest of the method, sprint workflows, people, resources and deployment targets, the central server, releases.
- The spec's architect role is recorded as not built; the manager proposes a sprint's tasks instead (`docs/guide/conflicts-spec-design-code.md`).

### fix-sprint-66-gatever: Every approval names the version it was given on, and the merge lands only that

- Every Approve on the dashboard names a version: Needs you, the sprint's list and board send the commit the row shows; the task page sends the version the person is looking at ("Approving abc1234"), kept while the page reloads, taken from the diff when Changes is opened, and says when the branch moved or the plan changed since, with "Look at ..." to take the new one.
- The merge step refuses a branch that moved after its approval: the task goes back to the gate, blocked with "The branch moved after it was approved".
- A plan's version is the run that wrote it as well as its text, so a redone plan is a new version; the run is the last agent run of the step before the gate.
- The manager's approval proposals record the version when proposed; a confirmation after the branch or plan changed is refused.
- A malformed version (too short, not hexadecimal, or at a gate with nothing to name) is a 400 with the reason. An approval that named no version says what it was recorded against: "Approved FOR-51 (recorded at abc1234)". The Activity row no longer repeats the commit of its commit column.
- Engine automatic approvals carry the version on their `workflow.gate_auto_approved` record. See `docs/guide/gate-decisions.md`.

### fix-sprint-66-restson: The documents a task rests on: the gaps a review found, closed

- `foreman task list <project> --rests-on PATH` lists the backlog's tasks too (filed, in triage, accepted, declined), under a `Backlog:` line.
- A merge that changes a document tells tasks in triage as well, and writes one Activity line per changed file however many headings of it the task names.
- A changed document can be marked as read: "Mark as read at <commit>" beside it on the task page, or `foreman task edit <task> --restamp PATH[#HEADING]`, stamps that entry with the default branch's commit now and ends the notice. Changing only the heading keeps the commit, and the notice.
- Each entry opens at its own commit, also when one file is named under two headings (`GET /api/v1/tasks/<id>/documents?path=&heading=`).
- A manager's proposal stamps its documents when it is made, so a merge before it is confirmed is reported to the task. The proposal card lists the documents of a filed or edited task.
- Refused with the reason: a symbolic link, a project whose repository is not on the machine, a path or heading with a line break. A new sprint whose first tasks name a missing document is not made at all. A path with a `#` is written `path #heading` (or `path #`).

### fix-sprint-66-review: A review's checks are really checked (sprint 66, after an independent review)

- A cited command counts only when it ran as a whole command, program and arguments word for word (option flags, a `cd`, a pipe, a redirection and a shell wrapper do not matter). `echo pytest x`, `grep 'pytest x'` or one test file no longer count as running `pytest x` or the suite.
- A replay that resumes the review's session is checked against the whole session's commands; it was not checked at all.
- The reviewer's prompt states its own role's rule. A role that cannot run commands cannot ask for `ran`. A reviewer role written before criteria had a basis is taken on its word instead of never approving.
- A verdict must list each of the task's criteria once, by its text; a bullet that wraps is one criterion.
- `{previous_output}` is the developer's report for reviewers only; other roles keep the last run's words.

### FOR-66: A test that leaves an asyncio loop running is named, not blamed on a later one

- The intermittent `asyncio.run() cannot be called from a running event loop` failures in `tests/test_meta_agent.py` came from the pytest-playwright plugin, whose sync API keeps a loop running on the worker's main thread (fixed by turning it off by default, 5cb1e2a).
- `tests/conftest.py` now fails the test that leaves a loop running, by name, so a leak can no longer land on an unrelated test.

### FOR-73: Agents no longer get the operator's Claude Code memory

- Claude Code agents start with auto-memory off (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`), so a person's private notes for the repository do not reach them.
- An agent still gets its worktree's own `CLAUDE.md` and `AGENTS.md`; the MANUAL says what an agent is given.

### FOR-74: Reads before the first edit are counted right

- A Codex command is counted once, not as both the command and its tool use.
- A `>` inside quotes is no longer a write, and a newline separates commands.
- A Python script that opens a file for writing, `git apply`, `mv`, `cp` and `rm` count as changes.

### FOR-75: The review sandbox is enforced

- A role with `run_scope = "none"` is refused Bash, whatever its tool list says.
- A push from a sandbox cannot reach a remote: a push to an address goes nowhere, and a push to a configured remote is refused and fails the step, so it is on the task's record.
- A sandbox left by an engine killed hard is removed when an engine starts for the project again.
- The MANUAL says what a reviewer can read in a sandbox: the paths the project links, and never a server's admin login.

### FOR-77: A skipped branch update is recorded

- When a task's working copy has uncommitted changes, the update from the default branch is still skipped, but the skip is now recorded as an `engine.branch_sync` event (mode `refresh_skipped_dirty`) and the developer is told to save the work and merge the base.

### FOR-87: Migrations are a deploy step: the store no longer repairs the schema when it opens

- `foreman db migrate` is the only thing that changes the schema; migration 36 replaces the repair the store ran at every open.
- `foreman serve` and `foreman dashboard` refuse to start when the database's schema version is older or newer than the code's, with a message naming `foreman db migrate`.
- The MANUAL's database section gives the upgrade steps.

### FOR-91: A worker killed hard leaves no agent behind, and a supervisor restarts it

- A worker killed with SIGKILL (or by the out-of-memory killer) no longer leaves an agent's tools running: a guard per agent group kills the whole group when the worker is gone.
- Systemd user units for the worker (`foreman-worker@<project>`) and the dashboard ship in `deploy/systemd/`, start at boot and restart after a crash; the MANUAL (6.2) gives the install commands. Installing is the operator's step.
- Tests: a hard-killed worker leaves no agent or tool of its agent; a restarted worker takes over from a crashed one and resumes its task.

### FOR-97: A branch that moved after its merge was approved goes back to test

- A branch that moves after its merge approval is tested and reviewed again, then comes back to the gate; the person no longer has to unblock it twice.
- The merge lands the approved commit itself, not whatever the branch holds when git runs.

## Sprint 66: the evidence behind a review (2026-11-26)

### docs-direction-assay-and-foreman: Assay and Foreman: a direction

- `docs/directions/assay-and-foreman.md` records the owner's question of 2026-11-26 and the proposal they found sound: Assay stays a product of its own, connected to Foreman through each side's API (agent briefing in, bindings out at merge, findings through intake), and Foreman borrows three of its ideas now.
- First Foreman work on it: the reviewer's verdict records how each criterion was verified.

### FOR-76: A verdict must list each of the task's criteria

- A review verdict that lists fewer criteria than the task has is refused as an error, so a review can no longer skip one.
- A project's own reviewer that uses `{previous_output}` now gets the developer's report, as `{developer_report}` does, not only the words outside the record.

### FOR-92: A review says how it verified each criterion, and Foreman checks what it can

- Each criterion of a reviewer's verdict records its basis: the commands it ran, the files it read, and whether it relied on the developer's report.
- A command the verdict cites that the review did not run makes the verdict disagree with its outcome, with the reason.
- A reviewer role's `approve_needs` (`checked` by default, `ran`, `stated`) sets what an approval needs of each criterion; a criterion resting only on the developer's report is not verified. It is set in Settings › Roles, "An approval needs", for the workspace and for a project.
- The task page shows each criterion's basis in the review step's details and marks the commands Foreman saw run.

### FOR-93: A task names the documents it rests on, with the commit it named them at

- A task has a list of documents of the repository, each a path and optionally a heading; Foreman records the default branch's commit when each is named. It is set from the task form and page, `foreman task add`, `foreman task edit` and `foreman backlog add` (`--rests-on PATH[#HEADING]`), the manager's proposals and the intake API (`rests_on`).
- A path that is not a file on the default branch is refused, with the reason.
- The task page's Overview lists them with their commits, and each opens as it was at that commit.
- Every agent step is given them as pointers (path, heading and commit, not the text). ADR-0041 section 6 is amended to say so.

### FOR-94: A task hears when a document it rests on changes

- A merge that changes a document that an unfinished task (todo, in progress, blocked or paused) rests on adds one line to that task's Activity, with the merge and the commit the task named the document at. Nothing in the task is changed and it is not stopped.
- The task page's "Rests on" says the document changed and opens the diff between the two commits; the task's next agent step is told in its context. Naming the document again clears the notice.
- `foreman task list <project> --rests-on PATH[#HEADING]` lists every task that rests on a document, finished ones included. ADR-0041 section 6 is amended.

### FOR-95: A gate decision records the version it decided on

- A merge approval records the task branch's head commit and the default branch's head; a plan approval records a fingerprint of the task's description and criteria and the run whose plan it was. Older decisions open as before (migration 35).
- An approval that names a version (`foreman approve --version`, or the task page, which names the one it showed) is refused with the reason when the branch or plan has changed since; the page then shows the new version. Without a version the decision is recorded as before, and the CLI says which version it was recorded against.
- The task's Activity line reads "Approved at abc1234", and `foreman history` shows the commits (or plan fingerprint) on the decision.

### FOR-96: The generated copies link to docs/directions only where it exists

- `docs/STATUS.md` and `docs/sprints/backlog.md` name `docs/directions/` only when the project's repository has it on the default branch; otherwise the line is left out.

## Sprint 65: the method, second part (2026-11-26)

### fix-sprint-65-review: Sprint 65's work, fixed after an independent review

- A merge whose ADR numbering fails is undone, so the integration worktree is never left half merged; two new decisions in one branch that name each other are both numbered; references are rewritten only in the branch's own files; a branch without a decision merges as a plain merge (no pre-commit hook).
- A checkpoint, changelog or copies write that cannot be committed leaves the integration worktree clean, and the next write works; a change file that is not text is recorded as a checkpoint failure. Foreman refuses to write in a dirty integration worktree, and keeps a sprint archive written by hand.
- `foreman changelog` names a finished sprint and waits while one is active.
- The validator asks for the branch's own change file and names a branch that edits `CHANGELOG.md`. The sprint context shows the task's key.
- A step moves up its models only after failures of its own work: a run stopped by a cost or time limit, a runner that cannot start, a reviewer that approved unread, and tests that fail right after the merge step brought the branch up to date block or run again without counting. A step with several models is still bounded by visits, and a step run again keeps the review's findings.
- The shipped prompts no longer apply Foreman's own repository layout to every project. MANUAL §9 describes moving up; three ADRs point to the conflicts guide.

### FOR-67: A change writes its own change file, and Foreman generates CHANGELOG.md

- A task describes its change in `changes/<task key>.md` and never edits `CHANGELOG.md`; `AGENTS.md`, the developer's prompt, the code reviewer's prompt and `scripts/validate_repo_memory.py` say so.
- With the project setting `generate_changelog` on (Settings › General › Advanced › Changelog), finishing a sprint, by a user or by the engine, folds the change files into a new section at the top of `CHANGELOG.md` and removes them, in the checkpoint's commit. What the file held stays below the generated sections.
- A changelog that cannot be written is recorded as `engine.checkpoint_failed` with the reason; the sprint stays finished.
- `foreman changelog <project> [--sprint <id>]` writes it by hand.

### FOR-68: An ADR is numbered when it merges, and its index is generated

- A branch writes a decision as `docs/adr/new-<slug>.md` and refers to it by that path. When its task merges, Foreman renames it to `ADR-NNNN-<slug>.md` with the next free number, sets the number in its title line, rewrites the references to it and regenerates `docs/adr/README.md`. Two branches that each add a decision get different numbers.
- The numbering is in the merge commit, not a commit on the task's branch. The branch is not touched, so what lands is exactly what was tested and reviewed, and the number is chosen against the default branch as it is at that moment, so a merge that landed after the tests cannot take it.
- The index is generated from each ADR's title and status; the hand-written part above its marker line is kept.
- A merge that would leave two ADRs with the same number, from the branch or already on the default branch, is refused and the step's outcome names the files.
- The folder is the project setting `adr_dir` (default `docs/adr`; Settings › General). Empty, or a project without the folder, is left alone. `AGENTS.md`, the developer's prompt and `docs/adr/README.md` say how to add a decision.

### FOR-69: Foreman writes the status and sprint copies, and docs/prs is retired

- With the project setting `generate_copies` on (Settings › General › Advanced › Status and sprint copies; `foreman config <project> --set generate_copies=true`), Foreman writes `docs/STATUS.md` and `docs/sprints/current.md` from its database when a sprint starts and when it finishes (in the checkpoint's commit), and the finished sprint's archive copy, `docs/sprints/archive/sprint-<n>-<slug>.md`, from its record. `foreman copies <project> [--sprint <id>]` writes them by hand. `current.md` describes the active sprint (goal, tasks with keys, what each waits for, state) or says none is active and which comes next; `STATUS.md` names the last finished sprints, the active one, what is held or blocked, and the schema version.
- A merge commit's message is now `Merge <task key>: <title>` followed by the text of the branch's `changes/<task key>.md`.
- `docs/prs/` and its template are gone (git keeps them). `AGENTS.md`, the developer's and code reviewer's prompts, `README.md`, `docs/TESTING.md`, `docs/BRANCHING.md`, `docs/RELEASES.md` and `docs/ARCHITECTURE.md` no longer ask for a PR note or edits to the generated files; a conflict between spec, design and code is recorded in `docs/guide/conflicts-spec-design-code.md`. `scripts/validate_repo_memory.py` no longer requires `docs/prs/` or a PR note. New projects no longer get `write_pr_summaries` in their settings.
- What only the hand-written files held moved out first, nothing dropped:
- STATUS.md "Documented conflicts between spec, mockup and code" to `docs/guide/conflicts-spec-design-code.md` (with two entries for this change);
- "Running unattended" to `docs/guide/running-unattended.md`;
- "Operating decisions" to `docs/guide/operating-decisions.md`;
- "Validation baseline" to `docs/guide/validation-baseline.md`;
- "What sprint 56 changed for an operator" and "Step facts from the repository" to `docs/guide/engine-behaviour-for-operators.md`;
- the Assay, closing-by-hand, backend-layers and branches-and-checkout bullets of "Where the project is" to `docs/guide/assay-project.md`, `closing-a-task-by-hand.md`, `backend-layers.md` and `branches-and-the-operator-checkout.md`;
- the rest of "Where the project is", as dated history, to `docs/checkpoints/status-history-through-2026-11-26.md`;
- current.md's method, constraints and "Before the sprint / Before this sprint" for sprint 65 to `docs/checkpoints/sprint-65-opening.md` (its goal and tasks are in the database).

### FOR-70: Foreman writes the backlog's copy, and the owner's directions are one file each

- With the project setting `generate_copies` on, Foreman writes `docs/sprints/backlog.md` from its backlog (the filed, then the accepted work, by priority, with keys) in the commit of the checkpoint when a sprint finishes, and `foreman copies <project>` writes it by hand. A sprint's start leaves it alone. The setting's text (Settings › General › Advanced) names it.
- The owner's directions and the design decisions taken with the owner are one file each in `docs/directions/` (see its `README.md`), with their date and words as they were written. The backlog's copy links to the folder. `AGENTS.md` says the next work comes from Foreman's backlog and new directions go to `docs/directions/`; ADRs, `docs/ROADMAP.md`, `README.md` and the proposal that said "owner direction N" or "the backlog" now name the file.
- What the hand-written file held, and where each part went (nothing dropped):
- "A task's Activity, step by step", "The sprint page, step by step", "Activity, one stream at three depths", "Owner decisions, 2026-11-19: the manager and people": `a-tasks-activity-step-by-step.md`, `the-sprint-page-step-by-step.md`, `activity-one-stream-at-three-depths.md`, `the-manager-and-people.md`.
- "Owner directions, 2026-11-18": the framing and the base work (outcome numbers, Codex as a second harness) to `software-factory-and-meta-harness.md`; its ten directions to `central-server-and-workers.md`, `shared-compute-through-a-cluster-manager.md`, `releases-and-deployment-through-ci-cd.md`, `workflows-above-the-task.md`, `tests-designed-not-only-watched.md` (with the tiers and the survey), `the-views-as-one-system.md` (with the left bar), `how-a-repository-is-organised.md`, `code-map-for-agents.md`, `models-and-harnesses-set-by-the-user.md`, `dependencies-across-sprints.md`.
- Directions that were bullets among the faults: "Several tasks at once" to `several-tasks-at-once.md`; "Test tiers and a parallel suite" to `test-tiers-and-a-parallel-suite.md`; "For a later roadmap stage" to `for-a-later-roadmap-stage.md`; "Decided against: Python `Enum` classes for statuses" to `statuses-stay-strings.md`.
- The decision "Large tasks ran on the default model" (the size label goes, a step moves up only after failures): kept as the decision in `the-size-label-goes-and-a-step-moves-up-after-failures.md`, and built as FOR-71 and FOR-72.
- Filed in Foreman's backlog: AGENTS.md loading (FOR-73); reads before the first edit (FOR-74); the sandbox (FOR-75); records (FOR-76); a branch with a dirty working copy (FOR-77); "This machine" settings (FOR-78); a task moving between sprints (FOR-79); Codex cost, and Codex's commands without standard input (FOR-80); retention (FOR-81); the three safety items for intake (FOR-82 to FOR-84); browser tests (FOR-85); frontend types (FOR-86); schema drift (FOR-87); the database's place (FOR-88); the sprint stream's polling (FOR-89); motion for live data (FOR-90). Earlier proposals in full: FOR-43.
- Dropped, checked first: done or out of date (the sprint's tag and note, the finish control, `foreman init` and Settings › Runners, manager replies, a filed task naming its source, one event stream, the "Done since" list); "Agents stall on commands that wait for input" and standard input in the sprint 63 list (fixed on 2026-11-25; Codex is in FOR-80); "The Python suite runs one test at a time" (it runs in parallel); the sprint 63 list's account of three fix branches, and the closing notes on the sprint 62 run, which were history.
- `scripts/validate_repo_memory.py` requires `docs/directions/README.md`.

### FOR-71: A step moves up its role's models only after failures of its own work, as each role sets

- A role's models, cheapest first (`[agent] model_ladder`), and how many failures on one model before the next (`escalate_after`, at least 1, default 2) are set in the role's TOML and in the role editor (Settings › Roles, for the workspace and for a project's own). One model never moves up; none is the project's default.
- A step moves up only after failures of its own work: its run ended without a result, the review sent it back, or the tests failed after it. Not a restart, a Stop, a conflict send-back, a usage wait or an infrastructure error. The count is kept on the task per step and model.
- Every move up is a line in the task's Activity with its reason ("Develop moves up to claude-opus-5-5 · the review sent it back twice"); the step's details say which model ran and why.
- After `escalate_after` failures on the last model, the task blocks for a person ("Develop failed twice on claude-opus-5-5, the last of its models.").
- A model pinned for a step never moves up. The task page's overrides and `foreman task override --ladder-start MODEL` name the model a task starts on, by the model.
- `foreman outcomes` shows, per role and model, the failures of its own work, the send-backs and the moves up beside the runs and the cost.

### FOR-72: The size label goes

- A task has no size (small, medium, large). It only chose the first model of a role's ladder; a ladder now starts on its first model unless the task names one (`foreman task override --ladder-start`, or Overrides on the task page), and moves up only after failures.
- Gone from `foreman task add --complexity`, `foreman backlog add --complexity`, `foreman task edit --size` and `foreman task show`; from the New task and Edit task dialogs, the task page's details and the manager's cards; from the manager's planning prompt, its operations and the services, schemas and store. A migration drops `tasks.complexity` (a database from before it opens).
- The intake API accepts a `complexity` and ignores it, so systems that send one do not break; the MANUAL's "Intake API" says so.

## [Unreleased]

### Holds on the work (ADR-0043, 2026-11-26)

- A user holds the work, not the engine. **Pause** lets a running step finish, then nothing after it starts; **Stop** cuts the step now (it runs again on Resume, and the cut visit does not count against the step's limit); **Resume** lifts pauses. On a sprint or the workspace they act on each unfinished task there, and any task can then be resumed on its own. **Block** holds a task, a sprint or the workspace, with a reason, until Unblock; a blocked sprint is in Needs you. A hold holds what comes after: a held task never merges or becomes done, so what waits for it, its sprint's finish and the next sprint's start wait too. A held task does not hold the queue (ADR-0039 amended). Run next does not pass a hold.
- A Stop reaches an agent step within seconds even while it prints, and a test run within two seconds; a merge is never cut. A Block of a task whose step is running waits for the step to end.
- The CLI: `foreman pause|resume <project> --task|--sprint|--all [--now]`, `foreman block|unblock <project> --sprint|--all`. The engine's `pause`, `resume` and `stop_task` commands are retired; `foreman engine` keeps `status`, `run-task` and `shutdown`. The API: `POST /tasks/{id}/pause|stop|resume`, `/sprints/{id}/pause|stop|resume|block|unblock`, `/workspace/pause|stop|resume|block|unblock`.
- The dashboard: the engine leaves the page. A sprint's work has one status line ("Working · FOR-65 Develop · 1 paused", "Paused · 14:02", "Blocked · workspace", "Waiting · no worker"…), the same in the project's Work row, the sprint's Details, the top bar and the workspace's projects table. Pause, Stop (red) and Resume sit beside it; Block is in a sprint's More; "Pause all", "Stop all", "Resume all" and "Block all" are above the workspace's projects. "Start worker" appears only when no worker runs a project with work. "Activate sprint" is "Start sprint", and starting a worker no longer starts a sprint. A task's status says its hold ("Pausing · Develop", "Stopped · Test", "Blocked"), "Waiting · FOR-65" for a task that waits for another, and its Overview lists "Needed by". The project's Activity lists pauses and blocks; its engine is the Worker. On a phone, a hidden table header no longer widens the page.
- Migration 31: the task pause columns and the `holds` table. A project whose engine stood paused, or was last stopped with the engine's Stop, has its active sprint's tasks paused; a task blocked as "Stopped by …" becomes a paused task.

### After sprint 63

- The engine reads "Waiting", with a still dot, when it is up with nothing in hand, and "Running" only while it works on a task: on the project page, in the top bar and in the workspace's projects table (`engineWords` takes the engine, not its state). Pause and Stop are disabled while there is nothing to work on, that is no active sprint or an empty one (`engineHasWork`, `applicableCommands(state, { hasWork })`). The project page's sentence says what the engine does: "It works through the active sprint's tasks, one at a time." Owner's report, 2026-11-25.
- Every command a Claude Code step runs has `/dev/null` as standard input, so a program that reads it ends at once instead of waiting 20 minutes for the Bash timeout (the FOR-53 stall). Claude Code gave a command that holds a heredoc a socket as its input. The runner sets `CLAUDE_CODE_SHELL_PREFIX` to `foreman/data/shell/no-stdin.sh`, which runs the command with `< /dev/null`; the step stops in preflight if that file is missing or not executable, and a role can opt out with an empty value. Checked live with Claude Code 2.1.332.

### Sprint 63

- The code reviewer runs the checks and takes screenshots in a sandbox (ADR-0041 section 5). Roles gain `[agent] run_scope` (`none`, `sandbox` or `branch`; unset is `branch`, as before). A `sandbox` step runs in a detached git worktree at the commit under review, prepared with `worktree_setup_command` and `worktree_link_paths`, and removed when the step ends however it ends. If the step moved or deleted the task's branch, Foreman puts it back and fails the step with the reason; pushes are pointed nowhere. The shipped `code_reviewer` gets `run_scope = "sandbox"` and `Bash`, and its prompt asks it to run the tests it doubts, to screenshot `frontend/` changes at 1440 and 390 px with Playwright, and to cite what it ran.
- A step's details show the reads before its first edit (ADR-0041 section 6). When an agent run ends, the engine counts, from the run's stored tool events, the reading tool calls before its first change and records them as `engine.step_reads` (`foreman/domain/step_reads.py` holds the rules). The step's facts on the task page say "7 reads before its first edit" or "4 reads, no edit", beside its tokens, and `foreman outcomes` gives the median per role and model.

### Sprint 62

- The Python suite runs in parallel (owner, 2026-11-24): `pytest -n auto` (pytest-xdist) starts one worker per processor core, and the suite takes about a minute on this 16-core machine instead of five. All 1,680 tests passed in parallel three times in a row with no changes. pytest writes the JUnit report itself (`--junitxml`), so unittest-xml-reporting leaves the dev dependencies. CI, AGENTS.md and the docs run the suite this way, and so does Foreman's own test step.
- pydantic and starlette, which Foreman imports directly, are declared in `pyproject.toml`; they only came with FastAPI before.

- Needs you lists a sprint ready to finish (owner, 2026-11-24). An active sprint whose every task is done or cancelled, where a user finishes sprints, is a "Finish sprint" row on the workspace and project pages, with its tasks and a Finish button. It used to say "Ready to finish" only on its own page.

- The engine runs one task at a time (ADR-0039, owner 2026-11-24). A task waiting for a user's decision at a gate holds the queue: nothing else starts until it is decided, and then it is merged before the next task starts from the default branch it left. The side door that merged approved tasks inside another task's step is removed (ADR-0011's 2026-11-15 amendment withdrawn). A task blocked by a failure does not hold the queue.
- A reviewer is shown the evidence as it is now. It reused a copy saved on the task until the branch head moved, so a test run made again on the same commit went unseen and FOR-52 was sent back for checks that had passed.
- A review step reads as approved, not committed, in a task's Steps table when the merge step had brought the branch up to date; the finished sprints' Spend title sits with its figures.

- A merge refused for lack of proof says why in plain words, and what to do (sprint 62 slice 9, run through Foreman). `proof_refusal_text` (`foreman/engine/builtins/completion.py`) writes the blocked reason as sentences: a short heading chosen by precedence (the branch changed after it was tested and reviewed; the tests failed; no code review approved the latest change; the tests have not run), the facts said once ("Tests and review ran on 7d8423b; the branch is now at 8fa6655."), and the step a person can take ("Unblock it to test and review it again.", "Send it back to fix the tests."). No "proof_status", "Current:" or "Completion proof". Commit ids in the evidence's reasons are 7 characters. The structured evidence is unchanged. The task page's decision box shows the first sentence as its heading and the rest beneath it.

- After a decision, and while a task waits, the page says what happens next (sprint 62 slice 8, run through Foreman). A task the running engine is not on reads "Waiting · Develop" (hover: "The engine runs it after FOR-53"), its Steps row "Waiting here"; "Stopped" only where no engine runs. A pending Run next is `run_next: true` on the task and the sprint's task list (`ForemanStore.run_requested_task_ids`); the page shows a disabled "Runs next" button, "Runs next · Develop" and a "Runs next" step row, and the engine completes the `run_task` command when it starts the task instead of when the pass ends. A step a task was sent back to says why on its Steps row ("sent back: merge conflict", "sent back by review", "tests failed"). A gate's Attempts counts its pause and its decision as one. An approval or a send-back is one sentence built in `pages/shared/decisionWords.js` and by `decision_sentence` for the server's `message` ("Approved FOR-51. Foreman goes on with Merge.", "...It waits at Merge until the engine is started.", "Sent FOR-51 back to Develop."), without backticks and with "started" for the engine. Every success sentence after an action is now a shared toast (`ui/Toast`: `ToastProvider`, `useToast`, `useNotice`) in the window's bottom left corner for about 6 seconds; errors stay inline.

- `foreman task edit` changes every field a person can edit, and commands take a task's key (sprint 62 slice 7, run through Foreman). New `--type`, `--description`, `--criteria`, `--description-file` and `--criteria-file` (`-` reads standard input) and `--edit description|criteria` (opens `$VISUAL`, else `$EDITOR`, else `nano`/`vi`, only on a terminal; unchanged or emptied changes nothing), all through `Mutations.edit_task` with `via="cli"`; contradictory options are refused and the output names each changed field without printing the text. Every command that takes a task (`task show/edit/block/...`, `history`, `backlog`, `engine`, gates) accepts its key (`FOR-56`) as well as its id through `resolve_task_or_print`, backed by `ForemanStore.find_tasks_by_key`; a key in several projects is refused, naming them. The manager's operating contract names the options and keys.

- The project page's controls sit on its tab row, and its headings name groups (sprint 62 slice 5, run through Foreman). New sprint (Sprints) and the All | Sprints | Engine filter (Activity) are on the tab line at the right, built with the same `tabLine(controls)` as the sprint page, and wrap under the tabs on a phone. Sprints keeps two headings of one kind, "Active and planned" and "Finished", the latter folded (`SectionHeading` gained its own fold: `expanded`, `onToggle`) with its count and latest sprint beside it, replacing the gold "Finished sprints" line. Activity has no heading row (its table keeps the caption "Activity"). The milestone table's key column is headed "About" on the project and the workspace. The Sprints tab shows its count ("Sprints 2"). Design files 02, 09, 11 and the README updated.

- Spend is written one way everywhere (sprint 62 slice 5, run through Foreman). One shared `ui/Spend` writes every amount in the mono number font, with the amount before its tokens ("$0.09 · 3.5K tokens"); a zero is blank in a table column or a list row (projects, sprints, finished sprints, the task list, activity rows, an Agent step line, a run's story line) and "$0.00" in a details row or a heading (Details, Overview, the Steps heading, a step's Spend). A run's story line now puts the amount before its tokens.

- The manager's replies are formatted (sprint 62 slice 6). A finished reply in the side bar is rendered with the shared `Markdown` component (lists, `code`, code blocks, bold, headings; no raw HTML), in the side bar's text size. A reply still arriving stays plain text with its cursor until it ends, so the thread does not reflow as marks arrive; your own messages stay plain. Proposal cards are unchanged.
- A running task's page uses one event stream (sprint 62, run through Foreman). It opened the project's stream and the sprint's, which repeated the project's events; it now listens to the project's alone through `projectEvents`, and reloads on an event about its task as before. The sprint page never had a second stream.

- A task an agent filed names the task it came from (sprint 62 slice 6). The task's Overview says "Filed by the developer while working on FOR-12", FOR-12 linking to the filing step on that task's Activity; `foreman task show` prints the same line; a task that no longer exists reads "a task that no longer exists". Served as `filed_from` on the task detail, read in `foreman/services/views.py` from the filing event's `filed_from_task_id` and `filed_from_run_id`. Tasks filed by a person or another system show nothing new.

- `foreman init` and Settings › Runners use the project's own roles and workflows (ADR-0024, sprint 62 slice 6, run through Foreman). `init` accepts a workflow the workspace defines, and run again on a project keeps the workflow it has, whatever its source. Runners lists the models roles use as each project resolves them (shipped, then the workspace's, then the project's), read through the definitions layer; a model only an override uses is shown and one no role uses is not.

- Every test report is read in full (ADR-0035 amendment, owner 2026-11-24). Foreman stopped at 200 report files of 32 MB at most. Foreman's own suite writes 272, one per test class, so its count left out about 400 Python tests and all the frontend's. Reports are now read a piece at a time, however many and however large.

- A step's details say what it did to the repository (ADR-0038, sprint 62 slice 4, run through Foreman).
  - An agent step that changed the branch records `engine.step_changes` (files with lines and kind, totals; main's changes brought in by a branch refresh are not counted). Its panel shows Changed: the files and lines, what they are counted against ("since attempt 1's commit c248621", "since main at 0db4ca5, where the branch began"), each file, five and then "Show all N".
  - An agent step's panel shows Session: "New", or "Continued from attempt N", which picks that run.
  - A landed merge records where main was, the commits it brought in and what they changed. Its panel shows Main before, Brought in and Changed.
  - Steps recorded before this show none of these rows. Spec 2.5's event list is amended.

- The Agent side bar on a task page is closed until you open it (owner, 2026-11-24). It no longer opens by itself while a step is in progress. Opened or closed, it stays as you left it on every task and on the next visit, remembered apart from the manager's side bar (ADR-0029 amendment).

- A task's Status says what it is doing and at which step (owner, 2026-11-24).
  - The sprint's task list and the task's Overview head the column and the row "Status", not "Stage": the board's columns are the stages.
  - "Running · Develop", "Paused · Develop", "Stopped · Develop", and now "Blocked · Test" for a blocked task. It used to say "Running, develop" and only "Blocked".
  - A step is named as Activity names it everywhere: "Stopped at Test" in the decision box, "· at Test" in Needs you.

- A task's Activity lists every record the engine kept on it (owner, 2026-11-24).
  - Blocks the engine made, such as "Default branch 'main' HEAD changed", were listed on the sprint's Activity but hidden on the task's own. A task's Activity now shows at least what its sprint's shows about it.
  - The engine's worktree clean-ups (other tasks' worktrees removed to stay under `max_live_worktrees`) are the project's records, not the task's that needed the room.
  - A sprint's Activity does not list the sprint's own finish and tag: those are in its State and in the project's Activity (ADR-0037, decided).
  - A long unbroken value in a Details list, such as a full commit id in a block's reason, breaks inside its column instead of running past the page's edge.

- A record belongs to a run, a sprint or the project (ADR-0037, sprint 62 slice 3).
  - A sprint's records (it started, finished, is ready to finish, was tagged) and the project's (a command naming no task, a pruning) are no longer pinned to a task through a made-up run. Schema version 29 moves the old ones and deletes the 22 made-up runs in the live database.
  - A sprint keeps its tag when its first task moves to another sprint. Its records are never pruned, and are deleted with it.
  - An active sprint whose every task is done or cancelled says "Ready to finish" in State.
  - The project's Activity says a finished sprint's tag on hover ("3 tasks merged, tagged checkpoint-… at 6f79f4a"), or "Finished, not tagged" with why.
  - Spec 2.5 is amended: `run_id` and `task_id` may be empty, and `sprint_id` is added.

- The sprint's head, after the owner's look (2026-11-23).
  - The Tag and Note rows are gone. State says "Finished 20 Nov at 6f79f4a", with the tag's name on hover, or "Finished 20 Nov, not tagged", with the reason on hover.
  - The goal shows as many lines as fit beside the Details, instead of always four.
- "No code browser" is no longer a rule. A view of the code and one of the repository's history are open questions among the views of owner direction 6.

- A finished sprint is tagged, as spec 6.4 says (ADR-0036, sprint 62 slice 2).
  - Whether a user finishes it (dashboard, `foreman sprint complete`, a manager's proposal) or Foreman does, the default branch's head gets an annotated tag `checkpoint-YYYYMMDD-<sprint-title>`; a name already taken gets `-2`.
  - With the new setting "Checkpoint note" (`write_checkpoint_notes`, Settings › General › Advanced), a note of the goal, the tasks done and cancelled, and the follow-ups agents filed is committed to `docs/checkpoints/<tag>.md` first.
  - Both are pushed where merges are pushed.
  - The sprint's Details show the tag and the note. `foreman sprint complete` prints them.
  - A tag that could not be made leaves the sprint finished and says why ("Not tagged: …").

- A test step's result reads the same everywhere (owner, 2026-11-23).
  - The task's Overview says "Passed · 1,221 tests in 1 min 54 s" on its Test row, as Activity does.
  - The Checks tab's Tests detail is the sentence the step's log ends with: "186 tests passed in 2 min 58 s at 6332732", or "3 of 186 tests failed (exit code 1) in 12 s at 6332732" followed by the failed tests by name (up to 50, then "and N more").
  - The output's last line (the lone "OK") is no longer shown there.
  - The report reader keeps the failed tests' names.
- Foreman's own test command writes JUnit reports, and unittest-xml-reporting is in the dev dependencies, so a task's working copy has it.

- Foreman counts the tests (ADR-0035, sprint 62 slice 1).
  - It names an empty directory in `FOREMAN_TEST_REPORT_DIR` for each test run.
  - A test command that writes JUnit XML reports there tells Foreman how many tests ran.
  - A test step then reads "Passed · 1,599 tests, 1 skipped" in a task's Steps table and in its facts, and "1,599 tests passed (1 skipped)" in its story.
  - The Checks tab's Tests row says the count and no longer shows the output's last line (the lone "OK").
  - `engine.test_run` carries `report`, the API serves `facts.tests.counts` and `runs[].tests`, and `foreman` prints the counts with the event.
  - A report that declares a document type, is over 32 MB or is a link is not read.
- A built-in step's records are saved as they happen. The test step's start is recorded when the tests start, and their output while it prints.

### After sprint 61

- The dashboard's tab icon is the F of the wordmark (owner, 2026-11-22): Fraunces at weight 600, as the "Foreman" in the top bar is set. It used to be a drawn block F that matched nothing on the page.
- The task's Overview no longer ends its Steps table with "Every step and what it did is under Activity" (owner, 2026-11-22): the Activity tab is beside it.
- A task's pages say things one way (owner, 2026-11-22).
  - **Overview:**
    - The checks summary is gone; the Steps table and the Checks tab say it.
    - Details shows everything at once, with no "More details" and no "Times at each step" (the Steps table's Attempts column says it). The working copy and the tokens show only when there are some.
    - The description and the acceptance criteria are formatted as written (lists, `code`, bold), one line per line.
    - In the Steps table, a gate the setting decided reads "Approved by setting" in no colour, Merge reads "Merged" without "in 0.1 s", and the count column is "Attempts".
  - **Checks:**
    - It reads "Measured by Foreman".
    - The review is named by its role, without its APPROVE line.
    - Criteria show formatted, and no longer repeat "Code review approved …" on every row.
    - "Evidence files" shows only when there are some.
  - **A step's facts** say who decided a gate in the Details' words: "Foreman approves merges (project setting)".
- A task's Activity table lists the task's own steps (owner, 2026-11-22), headed "Steps" with their count. It leaves out the step that closes a task after its merge, and the engine's records that do not name the task: a sprint ready to finish, the engine resumed or shut down while another task ran, the default branch moving. An engine record that names the task (its step stopped or paused during it) stays, as "Interrupted". A step tried again says "attempt 2" after its name. A step that made a commit says "Committed". A gate the project's setting decided says "Approved by setting", in no colour. The Commit column names the commit each step was about, including the one tests ran on and the merge commit. `GET /tasks/{id}/runs` returns those steps with `attempt` and `step_commit`. The task's Overview no longer counts runs ("Spend" is money; "Every step and what it did is under Activity").
- A task's picked step has one shape for every kind of step (owner, 2026-11-22, from a mockup). The left side is what happened, in order: each line is a time, what happened in plain words, and what it ran, wrote or printed. An agent's step begins with "Sent the prompt · N lines", folded like any command. The right side holds the step's facts: Result, Why, Decided by, After, the commit it was about (Tested, Reviewed, Merge commit), By, Model, May use, Took, Spend and Next. After and Next pick the neighbouring step in place. One button downloads the whole transcript (prompt, every event, raw output). The step's bookkeeping is no longer in the story: "Started…", "…ended", "Next step", the model and tool lines, the agent's command line, usage-limit notes that allowed the run, events with no words, and JSON. Agents' words are formatted and lose their APPROVE, STEER and TASK_COMPLETE markers. A refused tool reads "Not run: this role may not use Bash". A gate the project's setting decided says so: "Approved without asking anyone", decided by the setting "Approve merges". This replaces "Show the raw output", "Show the prompt" and "No prompt was recorded". The Agent side bar's story follows the same rules.
- A run's story treats long text by one rule (owner, 2026-11-21). What an agent or a user wrote is shown whole; it used to fold after twelve lines on screen, so whether a message folded depended on the window's width. A command the agent ran, a tool's result, test output and a merge error show their first three lines with "Show all". Before, a tool's result and a merge error were cut to three lines with no way to open them, test output scrolled in a box of its own, and a long command was shown whole. This applies on the task's Activity and in the Agent side bar.
- The sprint page's top is redesigned (owner, 2026-11-21, from a mockup). The goal shows four lines, then "Show all", beside the sprint's Details (state, tasks, spend), as a task's Overview does. Below are two tabs: Tasks, as a list or a board, and Activity at its own address (`/sprints/{id}/activity`). Each tab's controls are on the tab line, at its right: Add from backlog, New task and List | Board on Tasks; By and All | Problems on Activity. By filters what one role, Foreman or users did (`GET /sprints/{id}/activity?by=`, with the roles present in `who`). On every activity list and on a task's Steps, By names the role ("Developer", "Code reviewer"), with the model on hover. The outcome line is off the sprint and project pages; the numbers stay in `foreman outcomes` and the API, and a statistics view is in the backlog (ADR-0034 amendment).
- The sprint's Activity gives the task's title more room: the Key column is as narrow as the task list's (72px, from 120), and What happened, By, Took and Spend are sized to what they hold. The title gets 496px, up from 392px. A title still longer is cut, all of it on hover.
- "User", not "person", wherever Foreman names someone (owner, 2026-11-21): the dashboard ("A user approves merges", "Asked a user"), CLI output, API refusals, the gate role's label, and the guidance an agent is given ("## Guidance from a user"). A recorded actor that is only a channel ("dashboard", "cli") shows as "a user". API field names (`person`, `people`) are unchanged.
- The project's Activity lists every change of the engine's state, its starts too, so a stop is never followed by another stop; a dashboard Start names who started the engine. The sprint's Activity has a Key column like its task list, the project's a sprint-name column, and the headings no longer repeat the tab ("Sprints and engine", "Runs"). The "Finish sprints" hint says that a sprint a user finishes leaves the next one waiting to be activated.
- Activity redesigned after the owner's review (owner, 2026-11-21). Every activity list is one table shape, one line per row with the same column widths: When, the subject (sprint, task or step; its title cut at the same width everywhere), What happened, By, and numbers where the level has them. Reasons are on hover and on the page a row opens. Each level lists its own things: the project and the workspace list sprints and the engine; a sprint lists what happened to its tasks, including closes, cancels and unblocks by hand, from `GET /sprints/{id}/activity` (which replaces `/runs`); a task lists its runs. Milestones lose the task kinds and the per-merge numbers, and an engine that stopped is one row at its stop. Paged lists read again while the page is open, so project Activity no longer goes stale. The outcome line is one short sentence.
- The engine no longer starts a planned sprint on its own (owner, 2026-11-21, ADR-0025 amendment). A sprint created while the engine runs stays planned until a person activates it, so it is not started before its tasks are planned; after a person finishes a sprint, the next one waits for "Activate sprint" too. Foreman finishing a sprint (`sprint_completion = auto`) still starts the next, and Start on the engine row still activates the first planned sprint when none is active. The engine row says "no sprint is active" when that is why nothing runs.
- Outcome numbers read timestamps ending in `Z` on Python 3.10, which the CI runs alongside 3.12. Before, 3.10 could not read them, so a merge's time, the median wait for a person and the median time to merge came out empty there.
- Project Activity and the workspace's Recent say what a lead needs to know. New milestones: a task blocked (by the engine, its agent, a visit limit or a step with no way on, with why), unblocked, closed by hand or cancelled (by whom, why), a person's decision at a gate, a plan confirmed (by whom, its reason). A merge says how it got there: "after 1 send-back (review) · 15 min · $0.45" or "first time". An engine's start and stop are one row ("Engine ran 21:33–21:59 (26 min), stopped by masis"); one that died or was killed reads "Engine stopped without a word" and is listed under Problems. Filters: All, Sprints, Merges, Problems, Engine. The `engine_started` and `engine_stopped` kinds are replaced by `engine_run` and `engine_lost`.
- The sprint page's Activity is built from runs (`GET /sprints/{id}/runs`): one row per step of each task, newest first, saying who did it, how it ended and why, how long it took and what it cost, with a filter for send-backs and failures. Steps that only keep a record (filing, marking done, the engine's own records) are left out. It used to list bare step events ("Merge approval · Approve", "Done · Success").
- Activity reads the same everywhere (owner, 2026-11-21). A run's words come from one place: a review that sends a task back says "Sent back" with the reviewer's reason in its row, not "Steer"; the engine's own steps are by "Foreman"; a filed task names who filed it; a gate the project setting decided says so; durations read "4 min 22 s". The task runs API carries each run's `outcome_detail`.
- Every activity table names its columns and every row leads somewhere: a milestone to its sprint or task, a sprint step to that run on the task's Activity (`/tasks/{id}/activity?run={run}` opens with the run picked). Milestones show the time as well as the day. Overview says when a step passed after sending the task back ("Approved after 1 send-back").
- The outcome numbers (ADR-0034) are on the dashboard: one line at the top of the project page for all sprints, and one under the sprint page's summary for that sprint. The line shows first-time passes, send-backs by cause, what you were asked and did, cost per merged task and time to merge, with a table by role and model behind "By role and model".
- A decision counts as waiting only while its task is open. A task closed or cancelled at a gate used to stay "waiting" in the outcome numbers forever (ADR-0034 amendment).

### Sprint 61 — the core, proven

- Closed on 2026-11-20. Assay's sprint 2 was planned by its manager, confirmed by the owner, and run by `foreman serve` with merges approved by Foreman: 8 of 8 merged, 7 first time, $0.36 per merged task, and nobody stepped in. No Foreman fault was seen, so this sprint has no fix from it.
- Every read command takes `--json`, and its text and its JSON come from the same service read (ADR-0032): `status`, `board`, `project`, `cost`, `history`, `transcript`, `task show`, `worktree list`, `token list`, `notify list`, `notify deliveries`, `roles`, `workflows`, `role list/show`, `workflow list/show` and `db version` gained it. The worktree list, tokens and notification channels are now read by the same code as the dashboard's API. The existing `--json` documents are unchanged.
- The seven functions over 200 lines are split into named parts, with no change in behaviour (ADR-0032): the agent step and its corrective retry now share one execute-and-record, the native runner's stream is folded by one tally, and the resident engine's loop keeps its state in one object. No function in `foreman/` is over 200 lines.
- A run left `running` by an engine that died is recovered at its step, not at the start of the task. The task keeps its step, what that step was handed and its visit counts; the step runs again, and a developer resumes the session the dead run recorded (a reviewer, which keeps no session, reviews afresh). It used to be reset to the entry step with its counts cleared, so an engine that died during review had the developer do the task again.

- A corrective retry (a developer that ended without its completion marker, a reviewer whose verdict was malformed or that approved a cut diff unread) resumes the agent's session and now sends the correction alone. It used to send the whole first prompt again with the correction after it, into a session that already held it, and the developer started the task over.
- A task lease's fencing number is checked on every task write the engine makes (ADR-0011 amendment). An engine whose lease on a task was taken over by another one used to learn it only at its next renewal, so a step that ended without one wrote the task over the new holder. The store now refuses that write in the same transaction, and the engine stops without touching the task, as it does when a renewal is refused. A lease that only lapsed, with nobody taking the task over, does not stop the write.
- `foreman outcomes <project> [--sprint ID] [--json]` and `GET /api/v1/projects/{id}/outcomes` show how well a project's agents do (ADR-0034): tasks that passed first time (and leaving merge conflicts aside), send-backs by cause (tests, review, a person, merge conflict), decisions a person was asked for and how long they waited, times a person stepped in unasked, cost and tokens per merged task, median time to merge, and the same per agent role and model. Computed from the recorded runs and events; nothing new is stored. The manager can run it.

### Sprint 60c — defaults from a terminal

- `foreman role` and `foreman workflow` (`list`, `show`, `set`, `reset`) take `--workspace` in place of a project to work on the workspace's default roles and workflows (ADR-0024 amendment). Naming a project works as before; naming both or neither is refused. A role saved as a workspace default still goes through the model check, and a refused save prints why and exits 1.

### Sprint 60b — engine findings of the supervised run

- The developer prompts forbid the system Python where the repository names a virtual environment. The fixed line "Use only ./venv/bin/python and ./venv/bin/pip" is replaced by the prompt variable `{environment_rules}`: when `AGENTS.md` names `./venv` or `.venv`, it forbids `python`, `python3` and `pip` from the system for anything, one-off scripts included, and names that environment's binaries; otherwise the prompt says nothing about Python. A role text without the placeholder still renders.
- A branch behind the default branch is updated and tested again before it is merged (ADR-0026). The merge step used to merge a branch without asking whether it contained the default branch's head, so what landed had not been tested or reviewed. Now it merges the default branch into the task branch in the task's own worktree, ends with the new outcome `updated` and an `engine.branch_sync` event (step `merge`), and the three shipped workflows send `updated` to the test step. A conflict gives `conflict` as before. A project's own workflow needs a `merge` + `completion:updated` transition, or the task blocks.

### Sprint 60 — what is there works and makes sense

- A finished sprint can be reopened ("Reopen sprint" on the sprint page, or `foreman sprint activate`), when no other sprint is active; a cancelled one cannot (sprint 60 decision 8, ADR-0025 amendment). In the backlog, Decline is the one way to say "we won't do this": an accepted backlog task's More menu offers Decline where it offered Cancel. The API still cancels a backlog task, since a confirmed split cancels the task it replaces.

- "Finish sprints: A person / Foreman" in Project settings, beside "Approve merges" (sprint 60 decision 5, ADR-0025 amendment). With Foreman, the engine finishes a sprint once every task is done or cancelled and starts the next one. The setting is `sprint_completion` (`human` by default); the autonomy level, which nothing could set, no longer decides it.

- The "Developer (worker fleet)" role is removed (sprint 60 decision 3). No workflow used it; it only pointed a developer at another model endpoint, which any role does with `[agent.env]` (MANUAL §9).

- A task finished before the judge was removed shows its criteria as covered when its approving review was of the branch head; its stored evidence said "unverified", which meant that no judge had looked.

- The criteria judge is removed (sprint 60 decision 1, ADR-0010 amendment). It never ran, since no page offered its endpoint. An approving code review of the branch head covers the acceptance criteria, and the task's Checks say "Covered by review"; until then "Not reviewed yet". Its four settings and `judged_by` are gone, and the merge waiver for partly met criteria went with it, since nothing produces that failure any more. Evidence the judge recorded still loads.

- A note is for the developer (ADR-0033, sprint 60 decision 6). A note written on a task is delivered only to the agent doing the work, at its next step. A reviewer is shown every note as context, with whether the developer has had it, and is never delivered one; before, a note written while a task waited for review went to the reviewer as instructions. The task page says "Save for the developer".

- The test command is edited in the dashboard (Project settings, General, Tests), the owner's decision (ADR-0017 amendment). It is no longer a host-level setting; the others stay terminal-only. An edit that empties it is refused, since the test step fails without one.

- The five longest modules are split by concern (ADR-0032): `engine/builtins` (run tests, merge, the completion guard, mark done), `engine/orchestrator` (a project pass, one task, resuming from a gate), `engine/workflow_runner` (the loop, checks, built-in steps, agent steps, transitions), `engine/resident` (the loop, the command table, waiting, `serve_project`) and `cli/tasks` (by kind of command). Each class is put together from its parts and imported from where it was. No behaviour changed. The longest module is now the append-only migrations list.

- One implementation of each change (ADR-0032). The CLI and the dashboard each had their own copies of adding a task to a sprint, creating a sprint, registering a project, changing a setting and pruning worktrees, and their rules had drifted. Each is now one operation in `foreman.mutations`, which both call. A test (`tests/test_layers.py`) fails if the CLI, the API or a service saves or builds a project, sprint, task, decision gate or merge waiver itself. Behaviour that changes: `foreman sprint add` follows the sprint rules (an empty title is refused); the dashboard's Run activates the next sprint through the sprint rules; `foreman task override` checks overrides as an edit does; a task's or sprint's id is made from its title by the one slug function.

- The backend in layers, slice 5 (ADR-0032), the last of the plan. `notifications` is a package split by concern (`policy`, `destinations`, `transport`, `delivery`). Of the 45 imports placed inside functions, three are left, each a late load of something heavy or platform-specific; the four `TYPE_CHECKING` guards are plain imports. Nothing but `__init__` and `__main__` is at the root of `foreman/`. ADR-0032 lists what the layers do not settle yet: the CLI does not go through the services, and five modules are still long.

- The backend in layers, slice 4 (ADR-0032). `DashboardService`, one class of 2,408 lines, is eleven services in `foreman/services/`, one per area, put together by `Services`. The six `dashboard_*` modules and `backlog` joined them, and `foreman/dashboard/` is `foreman/api/`. The import shim `dashboard_backend` is gone. The services' errors lost their `Dashboard` prefix (`NotFoundError`, `InvalidRequestError`, and so on), since the CLI meets them too. The bundle helpers are `api/assets`, so `api/runtime` and `api/app` no longer import each other. No behaviour or API changed.

- The backend in layers, slice 3 (ADR-0032): the manager's modules are one package, `foreman/manager/` (`agent`, which was `meta_agent`, `proposals`, `planning`, `digest`). The manager chat's routes import them at the top of the module, as every other route does.

- The backend in layers, slice 2 (ADR-0032). `Mutations` is a package with a part per area (`tasks`, `gates`, `backlog`, `sprints`) over `base`, composed like `ForemanStore`. A gate decision is written by `mutations/gates.py` for a person and for the engine alike, so the rules for a person's change no longer import the orchestrator, and the contract lists no exception. The writer of runs and events and the process log moved below both, to `foreman/history/`. No behaviour changed.

- The backend is built in layers (ADR-0032), slice 1. An `import-linter` contract (`.importlinter`, run in CI as `lint-imports`) states the stack, and an import that breaks it fails. The model and its rules moved to `foreman/domain/`, git, worktrees, the context projection and the scaffold to `foreman/repo/`, roles, workflows and the human-gate step rules to `foreman/definitions/`, and the engine's root modules into `foreman/engine/` (`serve` is `engine/resident`, `engine_lock` is `engine/lock`, `engine_control` is `engine/control`). The task lease heartbeat joined `engine/leasing`, so a lease is one module per layer instead of four. No behaviour changed, and logger names are the same.

- One look for containers and scrollbars (owner, 2026-11-18; the design README's "Look" is revised). A panel, in the tinted tone with the 3px radius, holds a group of things one may act on: Needs you, a task's decision, a board column, and now a manager's proposal, which was the one outlined component. An item on a panel is one step lighter (`--color-panel-item`, renamed from `--color-board-card`). Every scrollbar in the app, the page's own included, is thin and grey; before, only the board's were. The manager side bar has the page's ground, so a proposal in it reads as a panel; on the bar tone it barely showed.

- A sprint's board folds its columns (owner, 2026-11-18). A folded column is a narrow strip with its name read downwards and its count after it, and the count is gold when a task in it needs you. The caret at the end of a column's heading folds it, and the strip opens it again. An empty column starts folded, so a finished sprint shows Done with the steps beside it as strips. A person's own choice is remembered per project in their browser. "None" under an empty column is gone. Every open column is 272px wide, as Trello's lists are, and the board scrolls sideways when they do not fit. Done, open on its own, no longer stretches its cards across the page. The board fits in the window: a column with more cards than fit scrolls them under its heading, as Trello's lists do, so the sideways scrollbar is always in view. An edge where columns are cut off fades out. Before, a long column pushed the scrollbar below the window, and columns past the edge looked as if they had vanished. After trying five designs in a board lab with the owner, each column is now a panel (tinted, with cards one step lighter), as Trello's lists are, so a column cut at an edge reads as cut. The board is 160px taller than the room left in the window. Its scrollbars are thin and grey in the app's look, and a column's scrollbar sits in the panel's margin instead of against the cards.

- The manager's conversation, after what went wrong on Assay (ADR-0022 amendment, 2026-11-18):
  - **A reply is seen while it is written, by anyone looking.** The message and an empty reply marked `in_progress` are stored before the model is asked, and the reply is saved as it grows. While a reply is in progress, a new message, a supervision turn and clearing are refused. The side bar shows the reply with its cursor and reads the conversation again every 1.5 s while it is written (every 5 s otherwise). A dashboard that starts marks a reply left in progress as interrupted.
  - **The manager's process is killed when its turn ends.** A turn that failed on a long line used to leave it running, and it stored a proposal afterwards.
  - **Clearing the conversation declines its waiting proposals**, recorded as the person's decision. The dialog says how many. They used to stay waiting where nothing showed them.
  - **`ref` on `create_sprint` and `file_task`.** A later operation may name either by its ref wherever it takes a sprint or task id. One proposal can now create a sprint and fill it, where it took two confirmations.

- A new project starts with `merge_approval = human` and workers on `claude-sonnet-5-5` (found on Assay). `foreman init` gave `claude-sonnet-4-6`, an id no longer offered, and no merge policy, so the built-in `auto` merged without a person. A project added from the dashboard had no settings at all. Both now use `new_project_settings()`. Re-running `foreman init` on an existing project still sets no policy, and the built-in default of the matrix (ADR-0014) is unchanged.

- A project's folder on the default branch follows each merge (ADR-0031, amends ADR-0012). Before, the engine moved `main` under it and left its files at the commit before, so git listed the merged work as staged deletions (found on Assay). After a merge, `_builtin:merge` brings that checkout to the merge commit with `git read-tree -m -u` from the commit its index still shows, keeping untracked files and unstaged edits and refusing where it would overwrite one. It records `engine.checkout_updated` or `engine.checkout_behind` (with the reason). A checkout on another branch is untouched.

- Block exists only for a task that has not started (owner, 2026-11-18; ADR-0030 amended). A started task is stopped or closed. The task page no longer offers Block on a task in progress, so a running task has no More; `POST /tasks/{id}/block`, `foreman task block` and the manager's `block_task` refuse any status but `todo`.

- A list that shows more on request can be put back: "Show fewer" appears beside "Earlier steps" once more than the first page is shown, and alone at the end of the list. It applies to the activity of a sprint, a project and a task, the backlog, finished sprints and the dialog that adds backlog tasks to a sprint. There was no way back short of reloading the page.
- A task's Activity tab: pressing anywhere on a run's row shows that run under the list (only its time could be pressed); the picked row is shaded and its time is gold. A pick stays while newer runs arrive. The list is read again in place while the task runs: it was emptied and drawn again on every event, taking what was shown under it with it. A run that was not in the list opens into place, and what a picked run shows fades in. A file's row in the Changes tab is pressed the same way.
- Changing tab no longer redraws the page. Each tab of a task, a project, a sprint and the project settings was mounted as a new page, so the head went blank, the task (with its checks and changes) was read again, and then the tab's own data arrived: two redraws. The tabs of one thing are now one page and only what is under the tab bar changes.
- The window keeps room for its scrollbar, so the page no longer shifts sideways when a shorter tab fits the window and a longer one does not.
- Everything that opens more in place has one look: gold, in a control's size and weight, with a caret. That is "Show all" and "Show less" under a long description or acceptance criteria, the closed lines ("More details", "Finished sprints", a run's raw output and prompt, "Waits for"), and the buttons under a list that show the rest of it ("Show all 8", "Show more", "Earlier"). The words under a long text were in the text's own type and colour and read as one more line of it; the others were grey, some with a caret and some without.
- The manager no longer fails when something it reads is long. Its output was read with a 64 KB limit per line, and one tool result is one line, so reading a 71 KB specification ended the turn with "Separator is not found, and chunk exceed the limit". Found on the first project that is not Foreman.
- A task's actions are in plain sight (ADR-0030). Beside the title, what depends on the task's state is a button: Run next, Stop, or Reopen. Close ends a task by hand and asks how: "Not needed" (cancel) or "Already done" (mark done, with the reason). More now holds only Block, Split into smaller tasks and Delete; Unblock is no longer there a second time. A task the engine is running no longer offers Mark done, Cancel or Delete, which the API refused.
- In "Needs you", a blocked task's row says why it is blocked and the step it stopped at, and has an Unblock button; it showed the sprint's name and had no button. Its kind reads "Blocked". `GET /needs-you` items of kind `unblock` carry `blocked` (`reason`, `step`).
- "Needs you" rows start and end where the design draws them. The tinted surface has side padding by design; the rows added the table's own edge padding on top, so their words sat further in than the design's and the line between rows stuck out past them. The line between rows now runs from one edge of the surface to the other, as in every other list, and so does the highlight under the pointer; both stopped short at both ends.
- A task's decision bar has one shape: the question on its own line, its facts on the line below, the buttons to the right. Before, the facts sat beside the question when they happened to fit, so a blocked task was one line and a merge approval two, and the same bar changed shape with the window's width.
- On a task page the side bar is the conversation with the task's agents (ADR-0029). The top bar's button says "Agent" there and "Manager" on a project or a sprint. It lists the task's steps oldest first, each opening onto what the agent said and did; shows what a person told the agents where it was said; and has the one box to tell the agent something, with "Interrupt and tell it now" while a step is running. It opens by itself while a step is in progress. A running step's output is now followed as it is written, in the side bar and on the Activity tab; before, it was read only when a step started or ended. The box and the list of notes are gone from the Activity tab, which stays the full record. "Split into smaller tasks" takes the person to the sprint, where the manager answers. Fixed on the way: the side bar ended 45px below the window while the page was at its top, hiding the manager's Send button until the page was scrolled.
- Foreman starts backlog work, and acceptance is its permission (ADR-0028, spec §6.2 revised). Accepting a filed task used to change a status and nothing else, and nothing in the backlog ever ran without a person planning it. Now: with "Foreman starts backlog work" on (project settings, Task picking; `task_selection_mode = autonomous`), the engine runs what a person planned first and then takes the next accepted backlog task into the active sprint itself, up to a limit per sprint; the sprint says "Started by Foreman k of N". Work an agent or another system files that no person has accepted is a request: Foreman never starts one, and turning the setting on blesses none. Requests are listed apart, with Accept and one "Needs you" line per project, only in a project where Foreman starts backlog work; where a person plans everything the backlog is one list with Plan and Decline, and nothing asks to be accepted. A person planning a request accepts it. What a person files is never a request. A backlog task's own page has "Plan into a sprint" (it was a dead end after Accept). Removed: the mode in which the engine created an empty placeholder task for the agent to name and ignored the tasks a person had planned, and `signal.task_started`, which let an agent rewrite a task's title, type, branch and acceptance criteria.
- One place to tell a task's agent something: the "Tell the agent" box on the Activity tab, pinned to the bottom of the window under the agent's output. While an agent step is running it offers "Interrupt and tell it now" and "Save for its next step"; otherwise "Save for the next step"; a finished task has none. The separate "Guidance for the next agent step" box on Overview is gone, and what the agent was told is listed on Activity. The box added the day before sat below the whole output, screens down the page.
- "Interrupt and tell it now" (ADR-0011 amendment, migration 28). On a task's Activity tab, under the output of a step an agent is doing, a box to tell the agent something: "Interrupt and tell it now" stops that step and starts it again with the note, without pausing the engine or blocking the task; "Save for its next step" leaves the step alone. New engine command `steer_task` and `POST /api/v1/tasks/{id}/steer`. Fixed with it: guidance handed to a step that was then killed was counted as read and not given to the restarted step.
- A task's "Model for <step>" overrides are lists of the models the project has configured (its default, the ones its roles name, the known Claude models), with "No override" first. They were free-text boxes that took anything.
- A role is not saved with a model the agent program cannot run. When a save names a model the role did not have, Foreman asks Claude Code one short question with that model (`foreman/model_check.py`) and refuses the save with the program's own reason if it cannot: typing "minimax" is refused in about two seconds, where it used to be saved and then fail every task that reached the role. From the dashboard and from `foreman role set`. A model that runs costs a fraction of a cent to check; `FOREMAN_MODEL_CHECK=off` skips it. Codex roles are not checked.
- A role's model list ends with "Type a model id…" where it said "Another model", which read as the name of a model. In the workflow editor the chosen step's name, who does it and each ending's choice are one width, and the dialog is as wide as the graph and that column need.
- Workflow graph, after the owner's look: the way down from each step has an arrow tip like the lines that go back, and is drawn only where a task can take it; the drawing is as wide as what it says, so there is no empty band beside it; "Add a step" is a button beside the "Steps" label; the chosen step's dropdowns are as wide as their text.
- The workflow editor draws the workflow as a graph, the way git draws branches: the steps down a rail in the order a task goes through them, ending at Done, with a line beside the rail wherever a task leaves the order (back to an earlier step, or in blue ahead to a later one), and the same in a few words under each step ("fail ↩ 1", "approves ↪ 5"). Clicking a step shows that one step beside the graph: its name, who does it, where each ending leads, and Move up, Move down, Remove. The long list of every step's dropdowns is gone.
- The workflow editor is a sequence. A task enters at the first step and leaves after the last, done; the step that marks it done is the end of the list and no longer a row. The way a step ends well leads "on to" the step below it without being wired, and follows the order when steps are moved, added or removed. Every other way a step can end says where the task goes instead: "back to 1 · Develop", "ahead to 5 · Merge approval" or "stop and wait for a person". Choosing who does a step fills these in (on, and otherwise back to the last step that did the work). The tick for passing on what a step said is gone: an agent is told whenever a task did not simply move on. What is saved is unchanged in form; the three shipped workflows go through the editor and come out identical.
- A workflow is checked as a whole before it is loaded or saved (ADR-0027). Refused, with the step and the path named: a step nothing leads to, no step that marks the task done, a step from which the end cannot be reached, an end reached without a successful merge, a merge reached without the tests passing since the last change, a first step that cannot start a task. The loader accepted all of these before. The dashboard's "empty workflow" was one of them (develop, then done, which cannot finish a task); it is now develop, test, review, merge, done.
- The workflow editor shows how a workflow runs. The steps have a "Steps" label and column heads (Step, Done by); each step is numbered and the first is marked "start"; every way a step can end names the numbered step it goes to ("go to 2 · Test") or "stop and wait for a person"; the tick reads "and tell it what this step said". A step added with "Add a step" goes in before the step that marks the task done and joins the sequence: the step before it leads to it, and it leads on. Up and Down replace Earlier and Later.
- Workspace settings: the heading "Defaults for projects" is gone. It was a group label drawn exactly like the sections under it (Workflows, Roles) and beside it (Access), so nothing showed it stood above them. Workflows and Roles are sections of the page like the rest.
- A new role or workflow may start empty: "Start from" offers "An empty role" (a short prompt naming the task's variables and how to end) or "An empty workflow" (develop, then done) before the copies. It forced a copy of an existing one. A role's model is chosen from a real list (the project's default, the models in use, the Claude models, or "Another model" with a field for its id); the old field only suggested entries that matched what was already typed, so it looked dead. The Workflow tab words the merge step's new outcome ("the branch was behind and was updated"). `scripts/dashboard_shot.mjs` gains `--text`, `set:` and `select:`, and clicks inside the open dialog.
- Workspace settings, "Defaults for projects": the workflows and roles are edited there, with the editors a project has (Edit, New workflow, New role, Edit as text, Back to the shipped one). They were a read-only list that sent a person to a file. A change to a default reaches every project that keeps no version of its own, and is refused, naming the project, if it would leave one unable to load (ADR-0024 amendment, migration 27).
- Audit of every screen, first batch of fixes. A merged task shows what it landed: its Changes tab lists the files of the merge commit (it said "The branch changes no file yet"), and its Checks say "Merged into main" with the commit and the real size of the change (they said "114 commits behind main" and "0 files"). A person's approval at a gate is shown as a person's, not the engine's. A finished task no longer offers guidance or overrides that nothing would read. A cancelled task's checks are blank. "Approve plans" says what it now governs. Sentences that explained the interface to its reader are removed from section headings and empty states across the workspace, project, backlog, sprint, task and settings pages.
- Spec §6.3 and §6.4 revised, ADR-0025: the engine finishes a sprint only in an autonomous project. In a directed or supervised project a sprint whose tasks are all done or cancelled stays active until a person finishes it; a task added to it is run; a blocked task prevents completion at every level. Docs only; the code follows in sprint 60b.
- The architect role and the workflow `development_with_architect` are removed (ADR-0022 amendment). The role asked for a sprint's tasks while running as the first step of every task, and its approved plan reached nobody. Planning is the manager's now. Migration 26 moves a project that was on that workflow to `development` unless it keeps its own copy. Six roles and three workflows are shipped.
- Planning (ADR-0022 amendment). A sprint with a goal has "Plan this sprint" in its More menu: the manager reads the goal, the spec and the repository and proposes the tasks, each with what to change, acceptance criteria, a size and what it waits for. A task that has not started has "Split into smaller tasks": smaller tasks that replace it. Both open the manager's side bar and end in a proposal card that shows every task in full. Who confirms it is the project's "Approve plans" setting: a person, or Foreman, which confirms only a proposal that does exactly what was asked. New proposal operation `add_task` (a task straight into a sprint, with `ref` and `waits_for` between the tasks of one proposal).
- Dashboard: a project's roles and workflows can be edited (ADR-0024 amendment). Project settings has a Roles tab: each role's model, tools, how its run ends and where it is used, a form to change them and its prompt, and New role as a copy of one you have. The Workflow tab has Edit steps (name, who does each step, and the step that follows each way it can end; add, remove and move steps) and New workflow. Both have a text view of the TOML, "Back to the shipped role" for one the project changed, and show the API's reason when a save is refused. `PATCH /api/v1/roles/{id}`, which wrote into Foreman's own files, is gone.
- Roles: a prompt must say how the run ends. Saving a role whose prompt does not name each decision it may give (or its completion marker) is refused; before, the list of decisions and the prompt were unrelated and a mismatch only showed as an agent asked again on every run.
- Roles: `[agent.tools] none = true` gives a role no tool at all. The triage and frontier reviewers, described as having no tools, denied seven by name and still had the web tools and sub-agents; they now have none (the CLI reports an empty tool list).
- A project can have its own roles and workflows (ADR-0024). They are TOML text in the database, loaded over the shipped ones: a shipped id is replaced for that project, a new id is added. `foreman role list|show|set --file|reset <project>` and the same for `foreman workflow`. Every save is kept as a revision with who made it. A save is refused, with the reason, unless everything still loads: a workflow naming a missing role, a role change that breaks a workflow, a misspelt tool name (tool names were unchecked before) or an unknown backend. The engine picks a change up from the next task it starts. Migration 25. The settings page's claim that a project could override definitions "in its own repository" was false until now; the dashboard editor is the next slice.
- Sprint 60 re-scoped by the owner (2026-11-16): identity, roles of people and audit are dropped from it; the sprint is now an audit and repair of every screen and feature, the engine findings of the supervised run, and a second run with several tasks.
- The supervised engine run (slice 1) is recorded in `docs/sprints/current.md`: FOR-44 went from develop to a pushed merge; three things it found are in the backlog.
- Dashboard: a long value in a settings row (the file of a role or a workflow, a path under "This machine") wraps inside its row instead of running out of the dialog.
- Sprint 60 opened (2026-11-16): identity, roles and audit behind a seam; manager chat through the runner; first, one supervised run of the engine. See `docs/sprints/current.md`.
- The off-loopback manager chat messages, `--allow-remote-manager` help and related docstrings no longer call the manager session "full-access"; they say it reads the repository and runs foreman commands on this host. Wording only; enablement is unchanged.

### Sprint 59 — the engine can be left running again

- Sprint 59 is closed (2026-11-16): archived at `docs/sprints/archive/sprint-59-engine-left-running.md`, checkpoint at `docs/checkpoints/2026-11-16-sprint-59-closed.md`. No sprint is open; `docs/sprints/current.md` holds a proposed sprint 60.
- Manager: a proposal can mark a task done by hand (`complete_task`, with a reason) and reopen a closed one (`reopen_task`), and `edit_task` can change a task's size and what it waits for. The proposal card says "Mark done ... by hand, without running its remaining steps" with the reason under it. Same refusals as from the task page and the CLI. ADR-0022 amended.
- Tasks: a task's size, priority and what it waits for can be changed after it is filed. The Edit task dialog has Size, Priority and, for a task of a sprint that has not started, "Make it wait for other tasks"; `foreman task edit <id> --size ... --priority N --depends-on ID ... | --no-dependencies` does the same; `PATCH /api/v1/tasks/{id}` accepts `complexity` and `depends_on_task_ids`. A task cannot wait for itself, for a task of another project, or for one that already waits for it (directly or through others), and what a started task waits for cannot change.
- Dashboard: a run on a task's Activity tab reads as a story instead of a list of raw JSON. Each line is a time and a sentence ("Started Review", "May use: Read, Grep, Glob", "Ran npm test", "Searched for shortSha in frontend/src", "Tests passed in 187.1 s at c52648d", "A person approved. Next step: Merge"); what the agent said is shown as it said it; what a tool returned is three quiet lines under the line that asked for it; test output is one scrolling block. The engine's bookkeeping is left out, and an event the page does not know is shown by name with its facts. The agent's raw stream is behind "Show the raw output" and is fetched only when opened. `GET /api/v1/runs/{id}/output` now gives each event's facts in `data` and takes `?raw=true`.
- Manager: the manager's session can read the repository and run `foreman` commands, and can write only its proposal drafts under `.foreman/manager/` (FOR-42, ADR-0022 amendment). It is started without `bypassPermissions`, with a fixed tool set and permission rules, without the dashboard's environment and without the operator's MCP connectors. Checked against the real CLI: redirects, chained commands, variable prefixes, `sqlite3`, `python`, `git commit`, reads outside the repository and writes outside the drafts folder are refused. A proposal is now written to a draft file and passed by path, since the CLI refuses a heredoc that contains JSON.
- Agent sandbox, first cut (ADR-0023). A role's `[agent.tools] allowed` list is now passed to the agent CLI as its whole tool set (it was read and ignored); `code_reviewer` and `security_reviewer` ship with Read, Grep and Glob only. An agent process is started with a short list of host variables instead of the engine's whole environment, so the dashboard token, forge tokens, cloud credentials and the SSH agent stay with the engine; a project names extra variables in the host-level setting `agent_env_passthrough`. Agents no longer get the MCP connectors the operator set up for themselves (`--strict-mcp-config`): a check with the real CLI showed a three-tool reviewer still had document and drive connectors. Not covered: the process still runs as the engine's user with a shell and the network.
- Engine: a reviewer's approval is not accepted when the diff it was given was cut and it opened no file (no Read, Grep or Glob in the run). It is asked once to read the changed files and decide again; a second unread approval ends the step in error and the task stops for a person, with the reason. A diff that reached the reviewer whole can still be approved from the prompt. This is a role option, `approve_needs_reading` under `[completion.output]`, turned on for the four shipped reviewer roles.
- Engine: after a merge the default branch is pushed to the remote named by the new project setting `merge_push_remote` (`foreman config <project> --set merge_push_remote=origin`). It is empty by default, so nothing is pushed unless asked. It is a host-level setting (ADR-0017): shown under "This machine" in project settings, changed only from a terminal. A push that fails is recorded as `engine.push_failed` with the reason, and the merge stands.
- Engine: a merge a person approves while the engine is busy with another task is carried out within about ten seconds, not when that task's step ends. The running step checks, before it starts and on its ticks, for tasks waiting at their merge step and runs their merge and mark-done steps; anything else (a conflict that sends the task back to develop) is left for the queue. ADR-0011 is amended.
- Engine: a task asked for with `foreman engine run-task` (Run next in the dashboard) runs as soon as the task in hand finishes. A pass used to keep taking tasks off the queue until none was left, so the request waited behind all of them (38 minutes on 2026-11-12, until the engine was restarted). A resident engine's pass now ends between two tasks when a request or a command is waiting. A requested task that has been closed or blocked by the time its turn comes is not run, and the command says so.
- Engine: a Claude Code run that comes back without running a turn (seen on FOR-17: a resumed session returned in 36 ms with no text) is a failed attempt, not an answer. The same prompt is sent to the same session again, within the infrastructure retry limit, instead of the task being blocked for a missing completion marker. The correction sent after a missing marker now says not to write the marker when the work is unfinished; two recorded runs had written it while saying the task was blocked, and were taken as done.
- Engine: a run in a resumed Claude Code session is charged only for itself. The CLI reports the session's running total, which was stored as each run's cost, so a session resumed three times was counted about three times. Each run now records the total (`runs.session_cost_usd`) and its own share (`cost_usd`); the per-run cost gate and `--max-budget-usd` apply to the run's own share. Migration 24 corrects the runs already recorded (the reported figures remain in each run's events); on Foreman's own project this lowers recorded spend, since sprint 58's $106 included the repeats.
- Sprint 59 opened (2026-11-15), the first of Phase 5: engine defects found during sprint 58, a first cut of the agent sandbox, dashboard follow-ups. See `docs/sprints/current.md`.

### Sprint 58 — frontend rebuild

- Sprint 58 is closed (2026-11-15): archived at `docs/sprints/archive/sprint-58-frontend-rebuild.md`, checkpoint at `docs/checkpoints/2026-11-15-sprint-58-closed.md`. No sprint is open; `docs/sprints/current.md` holds a proposed sprint 59.
- Dashboard: a menu is as wide as its longest item (and at least as wide as its button) instead of a fixed 240px, so a short menu such as a task's More no longer opens with empty space beside its items.
- Dashboard: project settings and a task's overrides no longer reset their form in an effect after the first render, which could wipe an edit made in that moment (the likely cause of a frontend test that failed now and then, on CI at `a963ac4`). The form starts over only when different values are read.
- Tasks can be closed and reopened by hand. `foreman task done <id> --reason` (`POST /api/v1/tasks/{id}/complete`, "Mark done" in the task's More menu) marks a queued, unfinished or blocked task done without running its workflow; the reason is recorded and the task says "Marked done by hand, not checked by Foreman". `foreman task reopen <id>` (`POST /api/v1/tasks/{id}/reopen`, "Reopen") returns a done or cancelled task to the queue. In the More menu, Stop is offered only while an engine is running the task; a task left part-way with no engine on it offers Run next instead.
- Dashboard: the Steps table on a task reads "Running" at the current step only while the engine is on the task ("Stopped here" or "Paused here" otherwise). A menu whose button is in the right half of the window opens leftwards, so the task's More menu no longer runs off the page.
- Dashboard: a task part-way through its workflow reads "Running, <step>" only while the project's engine is on it. With the engine stopped or on another task it reads "Stopped at <step>", and "Paused at <step>" when the engine is paused on it. Before, every unfinished task read "Running" whether or not anything ran.
- Dashboard: a task's Overview is redistributed. Description and Acceptance criteria move to the wide column, capped at a readable line length, and fold to twelve lines with "Show all" when longer; Overrides for this task moves beside them under Details, with controls as wide as what they hold.
- Dashboard: a task's token line under More details fits on one line ("cached", not "read from cache").
- CI: an unused import in `foreman/dashboard_service.py` had failed the Python lint step on every push since 2026-11-13 (thirteen merges); removed. The linter is now run locally before each merge.
- Frontend: ESLint (`npm --prefix frontend run lint`, flat config with the React and React Hooks rules) and a CI step. Seven unused names it found are removed.
- `scripts/dashboard_shot.mjs`: capture any dashboard address with the installed Chrome, after clicking, hovering or typing. `docs/TESTING.md` gains "Checking the look" with the fifteen rules a frontend change is checked against. Sprint 58's state, the design README (the backlog is a page, not a tab) and ADR-0020 are brought up to date; engine defects found during the sprint are in `docs/sprints/backlog.md`.
- Dashboard: pages stay current on their own. Inside a project the project's event stream triggers a reload (once per burst, at most every 2 s, agent output ignored); the workspace reads again every 20 s; returning to a background tab reads at once. Forms keep what is being typed.
- Dashboard: project settings gain "Advanced" (merge branch, specification file, reviewer and judge limits, judge model) and "Working copies" (count against the limit, what each is for, Remove unused).
- Dashboard: a task's Details name what it depends on, its size and priority, with the rest behind "More details"; New task takes a size and, in a sprint, the tasks it waits for. `GET /tasks/{id}` returns `dependencies` with key, title and status.
- Dashboard: a sign-in page appears when the server asks for its access token; the token is tried before it is kept, and Sign out forgets it.
- Dashboard: add a project from the workspace; cancel or delete a sprint from More on its page; move planned sprints earlier or later in the queue (`POST /sprints/{id}/move`, one transaction).
- Dashboard: one audit pass over every page. Needs you, task counts, headings, numeric columns, the sprint board, the Checks tables, settings forms and the phone-width top bar now follow the same rules (`docs/prs/fix-design-audit.md`).
- **fix, Backlog is a button, not a tab** (`fix/backlog-is-a-button-not-a-tab`):
  listed between two tabs it was a link to another page that looked like a
  tab. Tabs change what the project page shows (Sprints, Activity); other
  pages of the project (Backlog, Project settings) are buttons at the top
  right of the title row, where a page's actions are.

- **fix, the task decision is one line when it fits**
  (`fix/decision-on-one-line-when-it-fits`): the owner asked why "Accept this
  task?" took two lines for two short facts. The question and its facts now
  share a line and wrap only when the facts are long, as for a merge.

- **fix, Backlog is back in the row under the project header**
  (`fix/backlog-in-the-project-navigation`): in the title row the owner could
  not find it. It is listed between Sprints and Activity again, with its
  count, and opens the backlog's own page.

- **feat, a run records the commit it left**
  (`feat/task-record-the-commit-each-run-left-so-task-steps-ca`): design 05
  shows the Develop step as "Committed b232eb1", but runs carried no commit.
  Migration 23 adds `runs.commit_sha`; the engine writes the task branch's
  head when an agent run completes. `GET /tasks/{id}` runs and
  `GET /tasks/{id}/runs` return `commit_sha`. Overview's Steps say
  "Committed <sha>" when a step's last run moved the branch, and Activity has a
  Commit column.

- **fix, the backlog is reached from the project's title row**
  (`fix/backlog-link-in-the-project-title-row`): the owner found the line
  under the sprint queue a strange way to reach it. "Backlog" with its count
  now sits in the title row beside "Project settings", where the project's
  other pages are linked from; the line under the queue is gone.

- **feat, the backlog is a page of its own** (`feat/backlog-is-its-own-page`),
  decided with the owner. It was a tab of the project page and also a step in
  a task's breadcrumb, and a tab is not a place. It is now a page below the
  project, the way a sprint is: its own title, breadcrumb "Project / Backlog",
  no project header above it. The project page has two tabs, Sprints and
  Activity, and links to the backlog with a line under the sprint queue. The
  tab name added to the breadcrumb by `fix/breadcrumb-names-the-project-tab`
  is taken out again: a tab never appears in a breadcrumb. The address
  `/dashboard/projects/{id}/backlog` is unchanged.

- **fix, the breadcrumb names the project's tab**
  (`fix/breadcrumb-names-the-project-tab`), reported by the owner. A backlog
  task's breadcrumb read "Project / Backlog / task"; clicking "Backlog" went
  to the project's Backlog tab, whose breadcrumb read only "Project", so it
  looked like the wrong page. On the Backlog and Activity tabs the breadcrumb
  now ends with the tab's name.

- **feat, folders in the Changes tab** (`feat/changes-folder-breadcrumb`),
  asked for by the owner. From ten changed files up, the list offers the
  folders directly inside the current one, each with its file count and
  lines; picking one narrows the list to it and a breadcrumb ("All files /
  foreman / dashboard") widens it again. The picked file stays picked when
  the list is narrowed and while a running agent is still committing, and a
  diff is read again only when the branch's commit moves, not on every event
  of a running task. On the Activity tab the run's title is the step alone;
  who ran it is a detail beside it.

- **fix, section titles on a rule; the Changes tab laid out side by side**
  (`fix/section-rules-and-changes-layout`), reported by the owner. A section's
  title sat above its content with nothing joining them. It now sits on a
  rule that spans the section; column headers moved to the faint row line so
  the two do not compete; a heading above a tinted surface has no rule. On
  the task page the Changes tab label lost its figures; inside, the heading
  is "Files" with the count and the totals, and the file list sits beside the
  picked file's diff in its own scrolling column, where before the diff
  appeared under the whole list.

- **fix, counts beside labels** (`fix/counts-beside-labels`): reported by the
  owner as "strangely aligned". "Needs you 0" and "Backlog 0" set the figure
  at the label's size one space away, so it read as another word of the
  label. A count is now a slightly smaller figure a fixed distance from its
  label, on its baseline; the distance is a margin, not a space character.

- **feat, a new task straight into a sprint** (`feat/new-task-in-a-sprint`):
  the owner pointed out that a task could only reach a sprint through the
  backlog. The sprint page has "New task" beside "Add from backlog"; it uses
  the existing `POST /sprints/{id}/tasks`. A person writing a task into a
  sprint has decided it is wanted and where it goes; work filed by agents and
  other systems still lands in the backlog (ADR-0021). With it: sprint rows in
  the project's list are one line (the goal is on the sprint page); the New
  sprint dialog no longer asks for "the sprint number" and says the sprint
  starts empty; the engine row says when the active sprint has no tasks.

- **fix, alignment and one link to the workspace** (`fix/top-bar-baseline`),
  four things the owner reported. The wordmark sat about a pixel below the
  breadcrumb; it is lifted onto the same baseline. In the engine row the
  label, the state and the sentence were at different heights; they share a
  baseline, and a status dot is inline so it no longer sets the baseline of
  the word beside it. The row highlight reached past the sides of its table;
  it stays inside, and the first and last cell of every table keep 8px of
  room so nothing touches its edge. The switcher's "All projects" entry and
  the "Workspace" label were second and third links to where the wordmark
  goes; both are gone, and the workspace page has an empty breadcrumb.

- **fix, the wordmark answers the pointer** (`fix/wordmark-answers-the-pointer`):
  it turns gold on hover and focus, like every other link. An earlier change
  removed that on the engine team's own initiative; the owner had only asked
  what the link did, and without it the wordmark did not read as clickable.

- **fix, the sprint list: hover, the empty Planned line, finished sprints**
  (`fix/sprint-list-hover-empty-planned-finished`), three things the owner
  reported. A row's highlight now reaches 8px past its first and last cell,
  so the status dot is not pressed against its edge. The line "Planned: None.
  When the active sprint is finished..." is gone; with nothing planned the
  queue shows only the active sprint. Finished sprints say how many there are
  and how many are shown ("Showing 10 of 53, newest first"), with "Show 10
  more" and "Show all"; the filter is a shortcut, not the only way to older
  ones.

- **fix, no flash of an id before a name**
  (`fix/no-flash-of-ids-before-names`): reported by the owner. Opening a
  project showed its id ("foreman") as the title and in the breadcrumb, then
  swapped in its name ("Foreman") when the request returned. Two causes: an
  id was used as the stand-in for a name not loaded yet, and every page asked
  again for what the previous page had just loaded. A name now shows as
  itself or not at all, and `useResource` keeps what each key last loaded
  (per API client) so a page starts from it and refreshes it.

- **fix, a plain wordmark and one way home**
  (`fix/plain-wordmark-and-one-way-home`): the owner disliked the drawn F and
  did not understand its gold square, and asked what the difference was
  between clicking the wordmark and clicking "Workspace" (none). The wordmark
  is now only the name, set in Fraunces. Inside a project the breadcrumb
  starts at the project; the wordmark goes to the workspace and the project
  switcher lists "All projects". The favicon lost its square too.

- **feat, a wordmark, icons and motion** (`feat/identity-icons-motion`): asked
  for by the owner and not delivered until now. The top-left word is a drawn
  wordmark (an F cut to the weight of the letters, with one gold square) that
  goes to the workspace and no longer lights up like a link. `ui/Icon` is a
  small set on one grid, used on Workspace settings, Project settings, the
  Manager toggle (now a quiet toggle), the engine's Start, Pause and Stop,
  New sprint, New task, and the project's location and branch.
  `styles/motion.css`: controls and rows answer the pointer, the running
  engine's dot breathes, menus and dialogs rise in, the manager slides in;
  all off under reduced motion. A favicon.

- **fix, the Needs you heading sits above its surface**
  (`fix/needs-you-heading-outside-surface`): reported by the owner. The
  heading was inside the tinted surface with the rows, which the design
  rejects: the surface holds only what there is to act on. With nothing to
  act on the surface stays and holds the sentence that says so (a first
  version removed it; the owner asked why, and it was put back). Checked in a headless
  Chrome screenshot, the first time a page of the rebuild was looked at.

- **feat, a proposed sprint order is in Needs you** (`feat/task-b1e9a964d00e`):
  `GET /needs-you` carries pending decision gates as `settle_order` items,
  the workspace counts them, and the workspace and project pages show them
  with Accept and Reject, so `/dashboard/legacy` is no longer needed to
  settle one.

- **built frontend bundle out of git** (`chore/frontend-bundle-out-of-git`),
  by owner decision: `foreman/dashboard_frontend_dist` is ignored and no
  longer committed. `foreman dashboard` builds it when it is missing or older
  than the frontend source (`FOREMAN_DASHBOARD_NO_BUILD=1` turns that off),
  serves a rebuilt bundle without a restart, and the API starts without it
  (the shell route answers 503 with how to build). CI builds it in the Python
  job and drops the freshness check. A release must run
  `npm --prefix frontend run build` before `python -m build`. Five sprint 58
  merges had been sent back for conflicts in the committed bundle.

- **fix, a review sees the whole change** (`fix/review-sees-the-whole-change`):
  the second sprint 58 task (1,310 changed lines) was approved by the
  reviewer in 7 seconds; the diff in its prompt is capped (16,000 characters
  by default) and nothing told it the rest was missing. Reviewer prompts now
  say that a truncated diff means reading the changed files in full first,
  and the built frontend bundle is marked `-diff` in `.gitattributes` so it
  does not use up the cap.

- **fix, a step cannot leave work in the background**
  (`fix/agent-steps-wait-in-foreground`): the first sprint 58 task was
  blocked with its work done. The agent's test run outlived Claude Code's
  120 s command timeout, was moved to the background, and the agent ended
  its turn to wait for it, which ends a headless step. The Claude Code
  runner now starts every step with background commands off and a 20 minute
  default command timeout (`HEADLESS_STEP_ENV`; a role's `[agent.env]`
  overrides it), and the developer prompts say a step ends when the message
  ends.

- **design reference** (`docs/dashboard-design-v7`): `docs/design/dashboard-v7/`
  is the UI reference (17 screens and a README with the rules), replacing
  `docs/mockups/foreman-mockup-v6.html`, which is kept as history. ADR-0020
  records the design and how the frontend is built (layout, routes, data
  hooks, the temporary `/dashboard/legacy` seam). `AGENTS.md`, `CLAUDE.md`,
  `README.md`, `docs/ARCHITECTURE.md` and `docs/TESTING.md` point to it.
  Sprint 57 is archived; its undecided slice 9 is in the backlog.

### Sprint 57 — structure

- **slice 2c, workflow runner** (`refactor/workflow-runner`): the step loop
  and its phases are `foreman/engine/workflow_runner.py` (`WorkflowRunner`).
  `foreman/orchestrator.py` is 832 lines (4574 at the start of the sprint)
  and holds the project pass, running one task under a lease, and resuming
  a human gate. No behaviour change.
- **slice 8, tests along the modules** (`test/split-orchestrator-tests`):
  `tests/test_orchestrator.py` (8279 lines) is 13 files named for what they
  cover, on shared fixtures in `tests/engine_support.py`; 31 copies of the
  same six fixture methods are gone. The same 1110 tests run. New:
  `tests/test_git.py` (13 tests of the git helpers, which had none of their
  own) and `tests/test_store_concurrency.py` (5 tests with a connection per
  thread: a lease raced for by eight engines has one winner, concurrent
  event writes all land once, tasks created at once get distinct keys).
- **slice 7, package data and one version** (`chore/package-data`): the
  role and workflow definitions and the scaffold template moved from the
  repository root into the package (`foreman/data/roles/`,
  `foreman/data/workflows/`, `foreman/data/templates/`) and are listed as
  package data. A Foreman installed from a wheel had none of them and could
  not load a role; it only worked from a source checkout. The version is
  stated once, in `foreman/__init__.py`; `pyproject.toml` and the API read
  it from there.
- **slice 6b, API handlers, typed bodies, project stream**
  (`refactor/api-handlers-off-loop`):
  - the 37 non-streaming handlers run on the thread pool; they blocked the
    event loop on every database call, so one slow request stalled the
    event streams of everyone connected;
  - write routes with a fixed shape take typed bodies
    (`foreman/dashboard/schemas.py`). A field of the wrong type is refused
    by name; `{"title": null}` used to create a task titled "None";
  - `GET /api/v1/projects/{id}/stream`: one event stream for a whole
    project across its sprints, resumable with `Last-Event-ID`. The loop it
    shares with the sprint stream is `foreman/dashboard/streaming.py`.
- **slice 6a, routed and versioned API** (`refactor/dashboard-api`,
  ADR-0019): the 40 API routes moved out of the application factory into
  `foreman/dashboard/routers/` (projects, intake, sprints, meta, gates,
  engine, worktrees, tasks, roles). The API is served under `/api/v1`, with
  `/api` kept as an alias; the frontend uses `/api/v1`. Every error,
  including unknown routes, bad parameters, authentication failures and
  bugs, is `{"error": "<sentence>", "code": "<kind>"}`; an unhandled
  exception no longer leaks as a bare 500.
- **slice 5, CLI package** (`refactor/cli-package`): `foreman/cli.py` (3915
  lines) is the package `foreman/cli/`: `parser` (the parser and `main`),
  `common`, and a module per command group (`projects`, `sprints`, `tasks`,
  `gates`, `monitor`, `engine`, `tokens`, `notify`, `worktree`, `catalog`,
  `db`). Each command adds itself with a `register_<command>` function; the
  829-line parser builder is 26 calls. New for an operator: `--json` on
  `projects`, `sprint list`, `task list` and `engine status`; and one error
  boundary, so a failure is one `foreman:` line with exit 1, a bug says it
  is one and exits 70 (`FOREMAN_DEBUG=1` for the traceback).
- **slice 4, one mutation service** (`refactor/mutation-service`):
  `foreman/mutations.py` is the single implementation of the changes a
  person makes to tasks (accept, block, unblock, cancel, delete) and sprints
  (lifecycle, delete). The CLI and the dashboard both call it. What changed
  for an operator:
  - every task change records an audit event (`human.task_accepted`,
    `_blocked`, `_unblocked`, `_cancelled`) with who made it and from which
    surface; CLI changes left no trace before;
  - a task an engine is running cannot be deleted, and a sprint holding one
    cannot be deleted (only cancel was guarded);
  - the dashboard refuses to complete a sprint that still has unresolved
    tasks and names them, as `foreman sprint complete` always did; cancel the
    sprint to abandon what is left;
  - `foreman sprint complete` on a planned sprint is refused (activate it
    first), following the same transition table as the dashboard.
- **slice 3, store package** (`refactor/store-package`): `foreman/store.py`
  (3213 lines) is the package `foreman/store/`: `base` (connection, write
  helper, migrations), `rows` (row to model), and a part per aggregate
  (`projects`, `sprints`, `tasks`, `runs`, `events`, `gates`, `meta`,
  `leases`, `commands`, `tokens`, `notifications`). `ForemanStore` is those
  parts together and its interface is unchanged. One behaviour change: the
  20 writes that opened their own transaction (leases, sprints, projects,
  gates, manager sessions, pruning, task delete) failed immediately when
  another process held the database lock; they now retry like the rest.
- **slice 2b, engine package, third cut** (`refactor/engine-collaborators`):
  the orchestrator now composes collaborators from `foreman/engine/`:
  `TaskWrites`, `Retention`, `SprintFlow`, `Recovery`, `TaskSelector`,
  `SignalHandler`, `AgentStepRunner`, `PromptBuilder`, `TaskWorktrees`. The
  750-line step loop is a 170-line loop over named phases
  (`_task_worktree_problem`, `_limit_reached`, `_run_human_gate_step`,
  `_run_builtin_step`, `_run_agent_step`, `_record_step_completed`,
  `_follow_transition`), with one `_block_at_step` where seven copies of
  "record a blocked run and park the task" used to be. No behaviour change;
  `orchestrator.py` is 1883 lines, from 4574 at the start of the sprint.
- **slice 2a, engine package, second cut**
  (`refactor/engine-leases-and-records`): `TaskLeases` (`engine/leasing.py`)
  owns lease tokens and heartbeats; `RunRecords` (`engine/records.py`) is
  the engine's only writer of runs and events; branch refresh and conflict
  guidance are functions in `engine/branch_sync.py`; prompt-context and gate
  helpers are in `engine/prompts.py` and `engine/gates.py`. No behaviour
  change; `orchestrator.py` is 3144 lines.
- **slice 1, engine package, first cut** (`refactor/engine-package`): the
  separable parts of `foreman/orchestrator.py` are now modules of
  `foreman/engine/`: `errors`, `results`, `limits`, `model_selection`,
  `output_contract` and `evidence` (`EvidenceBuilder`). No behaviour change;
  `orchestrator.py` went from 4574 to 3754 lines. `builtins.py` no longer
  constructs an orchestrator to build evidence.

### Sprint 56 — engine truthfulness

- **slice 11, vocabulary and settings** (`refactor/status-constraints`):
  - migration 20: the database refuses a task status, task type, task
    complexity, sprint status, run status or project autonomy level that is
    not in `foreman/models.py`, through triggers (SQLite cannot add a CHECK
    to an existing table without rebuilding it). A test fixture that used
    the task type `bug` was the first thing it caught;
  - engine code reads settings through one typed, validated accessor,
    `settings.settings_of(project)`; the per-module helpers that each
    repeated a default and a type coercion are gone. `runner_max_cost_usd`
    now defaults to 0 (the role's ceiling applies), which is what the code
    did and the manual said; the model said 1000;
  - removed code nothing called: the typed-events module
    (`foreman/events.py`, never adopted by the engine) and six unused
    functions.
- **slice 10c, autonomous mode** (`fix/autonomous-mode`):
  - an autonomous task now gets its own branch and worktree like any other.
    It had neither, so the agent ran in the operator's checkout, committed
    to the branch checked out there, and the merge step failed with "Task
    branch is not set" (found by the first tests written for this mode);
  - an agent that never sends `signal.task_started` no longer blocks the
    task: the gap is recorded once and review goes ahead, as spec §6.2
    describes;
  - nothing about the mode is kept in memory, so a restart mid-task changes
    nothing; the check no longer names the `developer` role, it applies to
    any role allowed to send the signal;
  - a task type or branch reported by the agent is checked before it is
    stored; one that is not acceptable is refused with `signal.rejected`.
- **slice 10b, resident engine** (`fix/resident-engine-commands`):
  - a one-shot `foreman run` answers engine commands while it holds the
    project: `pause`, `shutdown` and `stop_task` stop its step (they sat
    unread before), and it refuses a `run_task` with the reason;
  - a pause outlives the engine that applied it: a restarted engine starts
    paused, so the state every screen reads is the state the engine is in;
  - a `run_task` stays `acknowledged` until its task has run and is then
    completed with what happened (it was `completed` on being queued); one
    accepted by an engine that then stopped is run by the next engine;
  - an unexpected exception ends `foreman serve` with `stop_reason: crashed`
    and exit code 1 (the log said exit 0);
  - an idle engine wakes for a change to its own project's settings,
    sprints, tasks, commands or queued notifications, not for every commit
    by any process.
- **slice 10a, retries and quota** (`fix/retry-and-quota`): after an
  infrastructure failure the retry continues the session the failed attempt
  opened (it replayed the whole prompt before); a session id the backend
  does not know is dropped and the step starts a fresh session instead of
  failing three times on it; what a failed attempt had already cost is kept
  on the run. A usage-quota stop is decided by the CLI's rate-limit notice
  when there is one, and otherwise only by the CLI's own phrases, so an
  error that merely mentions "quota" or "rate limit" no longer pauses the
  engine.
- **slice 9, guidance delivery** (`feat/guidance-delivery`): a guidance
  note written for a task now reaches an agent. The engine appends every
  note no agent has received to the prompt of the task's next agent step and
  records `human.message_delivered` with the notes, role and step. The API
  answers `recorded` (it said `sent` while nothing read the note), says when
  a finished task means no agent will read it, and the task drawer lists
  each note as waiting or read.
- **slice 8, facts-based evidence** (`refactor/facts-based-evidence`,
  ADR-0018): completion evidence no longer has a score or a verdict. It
  records whether the tests passed and on which commit, what each reviewer
  decided and on which commit (new `engine.review_recorded` event), and what
  a judge model said about each criterion when one is configured. Tests or an
  approval that are about an older commit than the branch head fail the
  proof. The keyword-overlap criteria check is deleted: without a judge the
  criteria are reported as not checked. The task drawer shows these as rows
  of fact, and the reviewer prompts are reworded to match.
- **slice 3b, worktree self-heal** (`fix/worktree-self-heal`): the
  integration worktree aborts a merge a killed engine left half-done instead
  of refusing every later merge; a task tree found on the wrong branch is
  moved back only when it has no changes to tracked files, and is otherwise
  reported and left untouched (the checkout was forced before, which
  discarded such changes).
- **slices 4, 5, 6, built through Foreman** (approved at the merge gate and
  merged by the engine):
  - the test step's run detail opens with a result line ("Tests passed in
    114.2s (exit 0)."), and `engine.test_run` carries `duration_seconds`
    and the `head_sha` the tests ran against;
  - a new item waiting for triage is handed to the notification dispatcher,
    so the webhook channel hears about it under the same policy as other
    attention events;
  - the manager's operating contract names only commands and flags the CLI
    has, with a test that fails when the two drift apart.

- **slice 7** (`fix/completed-sprint-delete`): the sprint page offers
  Delete on a completed sprint; it compared the status with `"done"`, which
  no sprint ever has.
- **slice 2, crash-safe steps** (`fix/crash-safe-steps`): a workflow
  transition records the next step in the same write, so an engine that
  dies between two steps resumes at the next one instead of restarting the
  task; an unexpected error inside a step marks its run failed instead of
  leaving it `running` (which refused the task until the stale-run window
  passed); built-in steps record how long they took.
- **slice 3, default-branch check** (`fix/default-branch-check`): a task is
  no longer blocked because the default branch moved while it ran (an
  operator commit, another task's merge). It is blocked only when its own
  commits are on the default branch before the merge step. ADR-0012 amended.
- **slice 1, safe task writes** (`fix/safe-task-writes`): the engine no
  longer replaces a task's whole row. `update_task_engine_state` writes
  workflow state only and never a cancelled row; before every step the
  engine re-reads the task, adopts an operator's edits, and stops if the
  task was cancelled or blocked. A task cancelled while a step runs stays
  cancelled, its open run is settled, and it is not merged. A blocker
  reported by the agent stops the workflow instead of being overtaken by the
  completion marker.
- opened sprint 56 from Phase 2 of the 2026-11-10 finish plan; refreshed
  shipped role model ids (reviewers `claude-sonnet-5-5`, triage
  `claude-haiku-5-5`, architect and frontier reviewer `claude-opus-5-5`)

### Sprint 55 — baseline and host safety

- **completion-evidence diff stats from numstat**
  (`fix/task-parse-completion-evidence-diff-stats-from-git-numstat`): the
  evidence builder reads changed files and added/deleted totals from
  `git diff --numstat -z` instead of parsing `git diff --stat`. Paths with
  spaces and long paths are reported whole, binary files are listed as
  changed, renames are reported under the new path, and deletion totals are
  exact. The returned tuple shape is unchanged; its integer is now the
  changed-file count.
- **slice 6, gate decisions through the engine**
  (`fix/gate-decisions-through-engine`): `foreman approve`, `foreman deny`
  and the dashboard's Approve and Deny record the decision and leave the
  task at the step it leads to; the engine continues it. They no longer run
  workflow steps in the CLI or the web process, outside the engine lock.
  The CLI prints whether an engine is resident and the command to continue;
  the dashboard shows a notice when none is. A task paused at a human gate
  now releases its lease instead of making the engine wait it out.
  ADR-0011 amended.
- **slice 5, task lease lifecycle** (`fix/task-lease-lifecycle`): new
  `foreman/task_lease.py` renews a task's lease on a timer for the whole of
  `run_task`, so a built-in step longer than the lease (tests, worktree
  setup) no longer loses it and re-runs the developer; stale-run recovery
  inside `run_task` re-acquires the lease instead of expiring the one just
  taken; a task parked `blocked` by a loop, cost or time gate or a failed
  guard releases its lease.
- **token split** (`feat/token-usage-breakdown`): runs store input, output,
  cache-read and cache-creation tokens separately (migration 19,
  `TokenUsage`); `run_totals` and `task_run_totals` sum them; the API adds
  `token_usage` to runs and totals; `foreman cost` prints a `Token split`
  line and `foreman history` adds `in=`/`out=`/`cache_read=`/`cache_write=`;
  the task drawer, run history and sprint footer show the split.
- **slice 4, engine death** (`fix/runner-parent-death`): SIGHUP (a closed
  terminal or dropped SSH session) is handled as a shutdown like SIGTERM;
  on Linux every agent the engine starts is sent SIGTERM if the engine dies
  with no handler running (SIGKILL, out-of-memory kill, crash), so a
  full-permission agent no longer keeps working unobserved.
- **slice 3, cost control** (`fix/runner-cost-control`): the per-run cost
  ceiling is handed to Claude Code as `--max-budget-usd` so spend stops
  while the agent works; a run whose result has arrived is never reported
  as killed; a budget stop is recorded as a cost kill with its real cost;
  shipped roles carry ceilings of $2 to $30 in place of $1,000;
  `runner_max_cost_usd` now lowers a role's ceiling (it was documented and
  unused); a task or sprint cost limit of 0 means off instead of blocking
  every task; the runner stops reading at the result line, bounds the wait
  for exit, and kills process-group leftovers after a normal finish.
- **slice 2, host-level settings** (`fix/host-level-settings`): the dashboard
  API refuses changes to `test_command`, `worktree_setup_command`,
  `worktree_root`, `worktree_link_paths`, `context_dir`, `judge_base_url`
  and `judge_api_key_env` (403 naming the key and the `foreman config`
  command) and to a role's `backend` and `permission_mode`; the Settings and
  Roles screens show them read-only. Worktree removal deletes only git
  worktrees of the project's repository and never the root; other
  directories are listed as not owned and kept. Role files are validated
  before they replace the old one. Intake source URLs must be http(s).
  ADR-0017.
- CI: install setuptools before the editable install (first run failed in
  `tests/test_cli.py` on a fresh 3.12 virtualenv).
- **slice 1, browser-origin defence** (`fix/dashboard-browser-origin-defence`):
  new `foreman/dashboard_guard.py`; every `/api` request except intake is
  refused when its `Host` is not a trusted name (token-less binds), when its
  `Origin` is not the dashboard's own or an allowlisted one, or when the
  browser labels a write cross-site; request bodies must be declared
  `application/json`; `?token=` works on GET only; `/docs`, `/redoc` and
  `/openapi.json` are off. Closes the cross-site and DNS-rebinding routes to
  the settings API reproduced in the 2026-11-10 review. ADR-0016.
- **slice 0, baseline** (`chore/phase0-baseline`): merged the three operator
  UI fixes with the policy matrix and triage UI and rebuilt the bundle; added
  CI (`.github/workflows/ci.yml`: Python suite on 3.10 and 3.12, ruff,
  repo-memory validation, frontend tests and build, bundle freshness) and a
  ruff baseline with a `dev` extra; restored six completion-evidence tests
  that a lost class header had shadowed; replaced the 1,067-line
  `docs/STATUS.md` with a current snapshot (history preserved under
  `docs/checkpoints/`); added the 2026-09-08 reviews and the 2026-11-10 full
  review and finish plan; closed and archived sprint 54

### Sprint 54 — Phase 1 resident engine and intake

- opened sprint 54 from Phase 1 of the production readiness review with the
  live-run protocol (slices executed through `foreman run foreman`)
- **slice 1, resident engine**
  (`feat/task-add-foreman-serve-resident-engine-worker-with-a-project-engine-lock`):
  new `foreman serve <project-id> [--poll-seconds N] [--once]` keeps the engine
  resident — each pass runs `run_project` once, and an idle pass waits on
  `PRAGMA data_version` or the poll interval instead of exiting, so work queued
  by another process is picked up without a person pressing Run. New
  `foreman/engine_lock.py` enforces one engine per project through a lease with
  `resource_type="engine"` (no migration: the `leases` table already supports
  arbitrary resource types), renewed from a daemon timer thread on its own
  store connection; `foreman run` takes the same lock, so neither can start
  while the other is resident. A task whose execution raises is blocked with
  the error as its `blocked_reason` plus an `engine.attention_needed` event and
  the service continues after a backoff (5 s, doubling, capped at 5 minutes,
  reset after a clean pass); SIGTERM settles the active run as `killed`, leaves
  the task resumable, releases the lock, and exits 0. New `foreman/logs.py`
  emits JSON lines on stderr — `serve` never prints, and the orchestrator
  mirrors every persisted event to the same logger, levelled by family
  (`foreman.logs.event_log_level`): the narrative at INFO, the agent output
  firehose at DEBUG. Retention pruning and crash recovery are gated behind
  `run_project(maintenance=...)` so idle wakes stay cheap. Recorded as
  ADR-0011; `foreman run --json-logs` opts into the same log format.
- **slice 2, the engine command table and the `foreman engine` CLI**
  (`feat/task-add-the-engine-command-table-and-foreman-engine-cli`): migration
  15 adds `engine_commands` (`pause`, `resume`, `run_task`, `stop_task`,
  `shutdown`; `pending` → `acknowledged` → `completed`/`rejected`) with an
  index on `(project_id, status, requested_at)` and `ON DELETE CASCADE` from
  both `projects` and `tasks`. `ForemanStore` gains `enqueue_engine_command`,
  `list_engine_commands`, `next_pending_engine_command`,
  `mark_engine_command`, and `get_engine_lock`, the last returning a
  token-free `EngineLockView` (holder, acquired, heartbeat, expiry) so
  operator surfaces can see who holds a project without the secret that would
  let them release it. The resident engine drains pending commands before
  every pass and supplies the orchestrator with a new `command_poll`
  callback, called before every workflow step and on every `agent.tick`, so a
  `pause` reaches an agent that has been quiet for twenty minutes: the agent
  process group is terminated and the run settled as `killed` through the
  existing `_abandon_run` path (`gate_type="command"`). `pause` leaves the
  task resumable and the engine resident, idle, and still heartbeating its
  lock; `stop_task` marks the task `blocked` with `blocked_reason`
  "Stopped by \<requester\>"; `shutdown` releases the lock and exits 0. Every
  command records `engine.command_applied` or `engine.command_rejected`, and a
  starting engine rejects pending `pause`/`stop_task`/`shutdown` with
  `result_detail="no engine was resident"` while honouring pending `resume`
  and `run_task`. New `foreman engine
  status|pause|resume|shutdown|run-task|stop-task`, with `--by` defaulting to
  the OS user name and the command id printed. ADR-0011 amended to record the
  command table as the only control channel to a resident engine. The
  dashboard is untouched and moves onto the table in the next slice. Merging
  main's quota pause in also made the engine's long waits (a failure backoff,
  a quota reset) command-aware: they end early when a command arrives, so a
  `shutdown` is answered in seconds rather than after a six-hour quota wait,
  and a paused engine narrates `serve.paused` once at INFO and then at DEBUG
  the way an idle one does.
- **slice 3, the dashboard on the resident engine + dead-letter reporting**
  (`feat/task-rewire-the-dashboard-onto-the-resident-engine-and-report-dead-letter-tasks`):
  the dashboard no longer manages processes. `_RUNNING_PROCS` and its
  process-handle helpers are gone from `foreman/dashboard_service.py`; Run
  enqueues `resume` (plus `run_task` for a task-scoped start), Pause enqueues
  `pause` and changes no task status, and a task Stop enqueues `stop_task` for
  the engine to act on. New `GET /api/projects/{id}/agent/status` reports
  `resident`, `holder_id`, `heartbeat_age_seconds`, `paused`, `current_task`,
  and the last ten commands; new `GET /api/projects/{id}/engine/commands`
  lists the log. With no engine resident there is nobody to send `resume` to,
  so the service spawns a detached `foreman serve <project> --db <path>`
  (stdout and stderr appended to `.foreman/serve.log`) through an injectable
  `ServeSpawner` — the single-machine bootstrap, and the only process the
  dashboard starts. New `foreman/engine_control.py` holds the read-side
  derivations the CLI and the dashboard share, so the two surfaces cannot
  answer "is an engine resident", "is it paused", or "why is this task
  blocked" differently from the same database. Dead-letter reporting: a
  derived `blocked_kind` of `gate` (parked at a `_builtin:human_gate` step) or
  `engine` (loop limit, unhandled outcome, cost or time gate, branch
  violation, failure isolation, `stop_task`) on task payloads, `foreman task
  show`, and `foreman board`, with `blocked_gate`/`blocked_engine` counts on
  project summaries and `foreman status` — derived from the workflow
  definition, no schema change and no new task status. `foreman task unblock`
  now refuses only the `gate` kind, so an engine dead letter with a persisted
  resume step can be cleared instead of being mistaken for a gate. The
  frontend header shows "Engine: resident / paused / not running" with the
  heartbeat age, its stop control says Pause, and blocked cards carry the
  kind. ADR-0002 amended: the dashboard controls the engine only through the
  command table.
- `fix/keep-session-on-kill`: a run that is killed or interrupted (shutdown,
  lease loss, an engine `pause`/`stop_task`) keeps the backend session id
  announced by `agent.session`, and the native step records that id as soon
  as it is announced, so the resumed visit continues the conversation instead
  of re-reading the repository.
- **slice 4, one git worktree per task**
  (`feat/task-give-every-task-its-own-git-worktree`): the engine no longer
  changes what is checked out in the operator's repository. New
  `foreman/worktrees.py` owns a `WorktreeManager` per project: task worktrees
  live under `<repo>/.foreman/worktrees/<task-key-or-id>/` (relocatable with
  the new `worktree_root` setting), are created on a task's first develop
  visit from the existing task branch or a new one cut from the default
  branch, reused on every later visit, and removed by `_builtin:mark_done`, by
  `foreman task cancel`, by the dashboard's cancel and delete, and by
  `foreman worktree prune`. Migration 16 adds the nullable
  `tasks.worktree_path` so the CLI, the dashboard, and a restarted engine
  agree on where a paused task's work lives. Native role steps run with
  `working_dir` = the task's tree; `_builtin:run_tests` runs the test command
  there (the `engine.test_started`/`engine.test_run` events carry
  `working_dir`); the context projection is mirrored into the worktree's own
  `.foreman/` so the agent finds `context.md` where it works; the branch
  invariants check the worktree's branch; and the refresh-before-develop and
  conflict-recovery merges happen there. `run_task` and `resume_human_gate` no
  longer check a branch out in `project.repo_path` or restore one afterwards.
  `_builtin:merge` runs its `--no-ff` merge in a shared
  `<worktree_root>/_integration` tree pinned to the default branch — the
  operator's checkout only sees the ref move — and now also refuses a dirty
  task worktree, since uncommitted work there is not on the branch and would
  be silently dropped; both dirty-tree guards judge the task's own tree and
  never the operator's checkout. The "default branch did not move during a step"
  invariant stays. Worktrees survive human gates, quota pauses, review rounds,
  and engine restarts. New `foreman worktree list|prune <project>`; `foreman
  task show` and `foreman history` print the path and the dashboard task
  drawer renders it. `run_project` preflights once before leasing any task, so
  a repository whose worktree root is not ignored, or a git older than
  `git worktree`, fails with one clear message instead of mid-step. New
  `worktree_link_paths` setting symlinks ignored local tooling (`venv`,
  `node_modules`) from the operator's checkout into every new worktree, since
  a worktree is a clean checkout and the project's `test_command` needs it.
  `tests/test_cli.py` no longer reinstalls the package when the virtualenv
  points at a different checkout, and runs every CLI subprocess as
  `python -m foreman` with `PYTHONPATH` pinned to the checkout under test, so
  a suite run inside a worktree cannot repoint the operator's virtualenv.
  ADR-0012.
- **slice 4b, bounded worktree disk use and a per-worktree environment**
  (`chore/task-c68378a4e541`): the two follow-ups ADR-0012 left open. New
  `max_live_worktrees` (default 4, `0` disables) caps how many task worktrees
  exist at once; `worktrees.enforce_worktree_limit` runs from the engine
  immediately *before* it creates a tree, so the cap bounds peak disk use
  rather than its steady state. It never touches the integration tree or the
  tree of the task about to run, reclaims done/cancelled/unclaimed trees
  first and then the least recently used (measured by each tree's own git
  index mtime), and **never reclaims a tree with uncommitted changes** — that
  work is not on the branch, so removing it would destroy exactly the paused
  state worktrees exist to preserve. A reclaimed task keeps its branch and
  workflow position, has `worktree_path` cleared, and gets a fresh tree on its
  next visit; a project whose candidates are all dirty stays above its cap and
  records `engine.worktree_limit_exceeded` (with `engine.worktrees_reclaimed`
  and `engine.worktree_reclaim_failed` for the other outcomes). New
  `worktree_setup_command` (and `worktree_setup_timeout_seconds`, default
  1800) runs once inside each newly created tree with
  `FOREMAN_WORKTREE_PATH`/`FOREMAN_REPO_PATH`/`FOREMAN_WORKTREE_BRANCH`/`FOREMAN_DEFAULT_BRANCH`
  exported, so a tree builds its *own* environment instead of borrowing the
  operator's through `worktree_link_paths`; a marker in the tree's git admin
  directory (never in the tree, which would dirty it and block the merge)
  makes it run once and reprovision when the command changes. This repository
  now sets it to build a per-tree venv and editable install, and
  `worktree_link_paths` is empty — a task's `./venv/bin/python -m unittest
  discover -s tests` runs on that tree's own interpreter. The dashboard
  project screen gains the live tree count against the cap, the worktree root,
  and a Prune worktrees control, backed by new
  `GET /api/projects/{id}/worktrees` and
  `POST /api/projects/{id}/worktrees/prune`. ADR-0012 amended.
- **slice 5, the intake endpoint and API tokens**
  (`feat/task-add-the-intake-endpoint-and-api-tokens-v2`): Foreman can now be
  handed work by a system rather than a person. New
  `POST /api/projects/{id}/intake` files one task from a JSON body (`title`
  required; `description`, `acceptance_criteria`, `task_type` defaulting to
  `fix`, `priority`, `complexity`, `source`, `sprint_id`) and answers **201**
  with `created: true` for new work or **200** with `created: false` for a
  repeat, returning the task exactly as `GET /api/tasks/{id}` serializes it.
  Migration 17 adds `api_tokens` — named, per-project, revocable credentials
  with a scope list, cascading from `projects`, unique on `token_hash` — plus
  `tasks.source_system` / `source_ref` / `source_url` / `reporter` indexed on
  `(project_id, source_system, source_ref)`. New `foreman/api_tokens.py` is the
  only module that mints or hashes a secret (`fmn_` + 32 random bytes,
  SHA-256); the secret is returned once by `create_api_token`, printed once by
  `foreman token create <project> --name NAME`, and reaches no row, log line,
  or event payload. `foreman token list|revoke` complete the surface; revoke
  writes a timestamp rather than deleting, so old tasks' `created_by` still
  resolves. **Intake is idempotent on the caller's own key** `(project,
  source.system, source.external_ref)` — the caller is what retries, so a
  re-delivered webhook is one task, returned unchanged. **The intake queue is
  a sprint**: work filed without `sprint_id` lands in `<project>-intake`
  ("Intake queue"), created on first use, `active` when no sprint is running
  and `planned` when one is, reactivated once that sprint finishes — sprints
  stay the unit of grouping and a continuous queue is a sprint that never
  completes, so no consumer needs a code path for a sprintless task. The two
  credentials are kept apart in both directions by the token middleware: the
  shared dashboard token is refused on intake, and an `fmn_` token is refused
  with 403 on every other `/api` route whether or not a dashboard token is
  configured. Auth outcomes are now service errors (`DashboardAuthError` 401,
  `DashboardPermissionError` 403) so the transport maps status codes instead
  of deciding them. Tasks carry `source` in their serialization and the task
  drawer shows the system, the reference (linked when a `url` was sent), and
  the reporter; filing emits `intake.task_created` on a synthetic `intake` run
  carrying the source and the token's id and name. Recorded as ADR-0013 and
  documented in MANUAL §25. (The task specified migration 16 and ADR-0012;
  both were taken by slice 4, so this landed as 17 and ADR-0013.)
- **slice 6, the policy matrix**
  (`feat/task-add-the-policy-matrix-triage-plan-merge-and-notification-decisions-v2`):
  autonomy is now a policy, not a mode. New `foreman/policy.py` owns four
  decisions — `triage` (`auto`/`human`, default `human`), `plan_approval`
  (default `human`), `merge_approval` (default `auto`), and `notification`
  (`none`/`attention`/`all`, default `attention`) — each resolved from three
  layers, most specific first: the task's `executor_overrides` (`policy`, or
  the older gate-only `gates`), a rule for the task's type from the new
  `policy_rules` setting (`{"<task_type>": {"<decision>": "<value>"}}`), then
  the project default setting, else the built-in. Nothing else resolves a
  policy: `ForemanOrchestrator._gate_policy_decision` delegates to the matrix
  and `DashboardService.intake_task` asks it for the arriving status.
  **Resolution reports its source**, and every task's first step writes one
  `policy.resolved` event carrying all four `(value, source)` pairs
  (`task_override`, `task_type_rule` plus the type, `project_default`,
  `built_in_default`), so the audit trail says *why* a person was or was not
  asked; a new `ForemanStore.has_event` keeps it to one per task across
  resumes. Settings are **strict on write** (`ProjectSettings` refuses an
  unknown task type, decision, or value, so `foreman config --set
  policy_rules=…` fails at the typo) and **lenient on read** (a stored value
  the matrix does not recognize is dropped for the built-in default rather than
  stopping a run). New task status **`triage`**: work filed through intake
  under a `human` triage policy lands there instead of `todo`, where
  `select_next_task` never sees it, and raises one `engine.attention_needed`
  turn with trigger `triage`; `foreman task accept <task-id>` and
  `POST /api/tasks/{id}/accept` move it to `todo`, and `task cancel` works from
  it. New `GET /api/projects/{id}/policy` returns the defaults, their sources,
  and the rules, with `?task_id=` adding one task's resolution; the task
  payload carries its resolved `policy`; `foreman task override` takes
  `--triage` and `--notification` alongside the unchanged `--gate`; and
  `foreman config` prints the matrix. The dashboard grows a `triage` board
  column (shown only when work is waiting there) with an **Accept** action, the
  resolved policy in the task drawer, and a defaults-plus-rules editor in
  settings. `notification` is stamped as `notify` on
  `engine.attention_needed` and `workflow.paused`, providing the durable
  decision consumed by the following delivery slice. **No migration** —
  `status` is a text column and
  settings are JSON. Existing projects are unaffected: the two gate settings
  keep their names, defaults, and `executor_overrides.gates` shape,
  `workflow.gate_auto_approved` and the gate decision records keep their shape,
  `triage` only touches intake tasks, and `notification` only adds a payload
  field. Recorded as ADR-0014 and documented in MANUAL §14. (The task specified
  ADR-0013, which slice 5 had already taken, so this landed as ADR-0014.)
- **slice 7, durable notification delivery** (`feat/task-d5da554de317`,
  FOR-12): migration 18 adds project-scoped webhook destinations and a durable
  delivery outbox. The orchestrator turns policy-stamped attention, human-gate,
  and completion events into one idempotent row per enabled destination without
  performing network work. `foreman serve` drains bounded batches between
  passes and `foreman run` drains once before returning. Webhook POSTs use a
  versioned, self-contained JSON payload, optional static headers, and optional
  HMAC-SHA256 signing whose secret is read from a named environment variable
  rather than stored. Failures retry with exponential backoff capped at 30
  minutes; the fifth failed attempt leaves a diagnostic row and emits
  `notification.failed` without changing the source task. New `foreman notify
  add|list|remove|test|deliveries` manages and diagnoses the channel. The
  dispatcher and worker are failure-isolated from task execution. Recorded as
  ADR-0015 and covered by `tests/test_notifications.py`.
- `fix/cancelled-dependency-blocks`: only a `done` dependency satisfies a
  task's `depends_on`; a task whose dependency was cancelled is blocked with
  "Dependency cancelled: …" and an `engine.attention_needed` turn
  (`dependency_cancelled`) so a person re-plans it, instead of being started
  as if the prerequisite had shipped; `foreman task cancel` and the dashboard
  cancel refuse a task with a running run while an engine is resident.
- `fix/task-branch-refresh`: every develop visit first merges the default
  branch into the task branch when it is behind and the merge is clean
  (`engine.branch_sync`, mode `refresh`, with `commits_behind`); a refresh
  that conflicts is handed to the developer as guidance (mode
  `refresh_conflict`); an unconcluded merge left by an interrupted pass is
  never aborted (mode `merge_in_progress`); `foreman approve` and `foreman
  deny` exit 75 with an honest message when the resumed workflow pauses on a
  backend quota. New `commits_behind` and `merge_in_progress` git helpers.
- `fix/runner-quota-exhaustion`: a backend usage quota running out mid-step
  (Claude Code's "session limit" result after a rejected `rate_limit_event`)
  is a `QuotaExhaustedError` carrying the reset time; `run_with_retry`
  surfaces it once without retries; the orchestrator pauses the task at its
  current step (`in_progress`, resume point persisted, lease released, no
  loop budget spent) with `Run.failure_type=quota` and an
  `engine.quota_exhausted` event instead of blocking it; `foreman run` exits
  75 with the reset time; `foreman serve` waits for the reset (bounded to
  one minute to six hours) and resumes. `Run.failure_type` is now set for
  quota, preflight, infrastructure, and agent failures. Idle passes are
  narrated once at INFO and repeated at DEBUG.
- `fix/runner-progress-lines`: the Claude Code runner turns progress-only
  stream lines (`system`/`thinking_tokens`, allowed `rate_limit_event`) into
  non-persisted `agent.tick` heartbeats instead of one `agent.tool_use` plus
  one `agent.raw_output` row each; tool results are persisted as a capped
  `agent.tool_result` preview instead of a full-payload tool use; the session
  init line becomes a small `agent.session`; raw lines are capped at 8,000
  characters; unknown message types are kept as raw output only

### Sprint 53 — Phase 0 unattended safety

- opened sprint 53 from Phase 0 of the production readiness review
  (`docs/reviews/production-readiness-review.md`); Phases 1–2 queued in the
  backlog.
- **slice 1, store safety** (`fix/store-concurrency-safety`): migration 14
  rebuilds the gate tables with `ON DELETE` rules so run pruning and task or
  sprint deletion no longer fail on foreign keys, indexes `events(task_id,
  timestamp)`, and replaces scan-based task keys with a per-project sequence
  under a unique index; migrations apply atomically per version; file-backed
  stores use WAL with a busy timeout and retrying hot writes; deletes are
  dependent-aware; the dashboard initializes the schema once; project settings
  are validated at run start, at the dashboard settings endpoint, and at
  `foreman config --set`, with event, run, and prompt retention now explicit
  opt-in settings.
- **slice 2, runner process lifecycle** (`fix/runner-process-lifecycle`): new
  `foreman/runner/process.py` with `ManagedProcess` (pumped stdout and
  stderr, silent-tick wake-ups, own session, process-group terminate and
  kill) and shutdown handlers that stop every registered child and raise
  `EngineShutdown`; both runners rebuilt on it so time and cost gates fire
  while an agent is silent, the Codex handshake is wall-clock bounded, and
  output decodes as UTF-8 with replacement; the orchestrator heartbeats the
  lease on ticks, raises `LeaseLostError` on a refused renewal, and marks the
  run `killed` on shutdown or lease loss while leaving the task resumable;
  `foreman run` exits 130 on SIGTERM or Ctrl+C; `_builtin:run_tests` honors a
  new `test_timeout_seconds` setting and kills its process group on timeout.
- **slice 3, output contract and signals**
  (`fix/output-contract-and-signals`): the completion marker and reviewer
  verdict are read from the agent's final message only; the decision grammar
  accepts `Decision:`/`Verdict:` prefixes, ignores placeholder option lines,
  and turns multiple distinct verdicts or an undeclared verdict into an error
  that triggers the corrective retry; roles declare `[completion] outcomes`,
  `[completion] review_kind`, and `[signals] allowed`, which replace the
  engine's hardcoded reviewer ids in normalization, workflow validation, and
  completion evidence (tiered-review approvals now satisfy the merge guard);
  signals are parsed once, only outside code fences and quotes, accept
  pretty-printed JSON, are deduplicated per step, and are recorded as
  `signal.rejected` when a role may not emit them.
- **slice 4, workflow order and merge gate**
  (`fix/workflow-test-before-review`): every shipped workflow now tests
  before it reviews and ends in a `merge_approval` human gate; gate steps
  declare a `policy`, resolved from the new `merge_approval` (default
  `auto`) and `plan_approval` (default `human`) settings or a per-task
  `executor_overrides.gates` entry; an `auto` gate is approved by the engine
  with a `workflow.gate_auto_approved` event and a `policy:<name>` decision
  record; the reviewer prompt's developer summary now comes from the latest
  agent run instead of the test built-in.
- **slice 5, dashboard minimum safety** (`fix/dashboard-minimum-safety`):
  wildcard CORS removed (explicit `--allowed-origin` allowlist only); a
  shared access token (`--token` / `FOREMAN_DASHBOARD_TOKEN`) guards every
  `/api` route via bearer header, `X-Foreman-Token`, or `?token=` on the
  event stream; non-loopback binds are refused without a token unless
  `--allow-insecure-network`; the manager chat is loopback-only unless
  `--allow-remote-manager` (disabled routes answer 403); project creation
  requires an existing git repository path, optionally inside
  `FOREMAN_DASHBOARD_REPO_ROOTS`; the events page size is capped at 500;
  the frontend sends the token and prompts for it on 401.
- **slice 6, cleanup** (`chore/remove-bootstrap-supervisors`): removed the
  bootstrap supervisor scripts (`scripts/reviewed_claude.py`,
  `scripts/reviewed_codex.py`), their tests, `foreman/supervisor_state.py`,
  and the legacy `finalize_supervisor_merge` path; dropped the unused
  `anthropic` dependency; the autonomous signal contract appears in
  `.foreman/context.md` only for autonomous projects. **Sprint 53 closed**
  with 605 backend and 18 frontend tests passing; archived under
  `docs/sprints/archive/`.

### Milestone

- **Review roadmap complete (Phases 0–7).** The stacked review branches
  (Sprints 49–52) were fast-forwarded to `main` in order on 2026-06-13
  (`62c2e25` → `2ca7b49` → `b53f930` → `35b667c`) and the sprints archived under
  `docs/sprints/archive/`. Full suite: 571 tests passing.

### Frontend

- tied the React dashboard to the finished backend (see
  `docs/reviews/frontend-gap-analysis.md`): the task drawer now shows completion
  evidence (verdict / proof status / score / judged-by + per-criterion
  checklist) and the per-run model; an `engine.attention_needed` supervision
  banner runs one manager turn via `POST …/meta/supervise`; the settings panel
  binds to the real `ProjectSettings` (models/token-economy, criteria judge,
  cost/time gates, `completion_guard_enabled`) and can select
  `development_tiered`; new-task creation carries description, complexity, and
  dependencies.
- fixed frontend bugs: the new-task "Context" field was silently dropped; the
  Run/Stop toggle inferred agent state from task status instead of the
  authoritative `agent_running` field; the settings panel wrote inert keys and
  offered a Codex meta-backend option that broke the manager; the active-sprint
  header showed a dead "Stop" button when idle — it is now a Run↔Stop toggle so
  an idle sprint exposes a usable "Run".
- backend: `POST /api/sprints/{id}/tasks` (`create_task`) now accepts
  `description`, `complexity`, and `depends_on` (matching the CLI); `get_task`
  serializes `completion_evidence`.

### Task keys + dependency picker

- added Jira-style per-project task keys (`FOR-102`): migration 13
  (`projects.task_key_prefix`, `tasks.task_key`), write-once key assignment in
  `ForemanStore.save_task` with a per-project sequence, a derived prefix
  (`derive_task_key_prefix`), and a one-time backfill for existing tasks. Keys
  are surfaced in the task card, the detail drawer, the active-sprint list, and
  dependency chips, and in the `get_task` / `list_sprint_tasks` / `create_task`
  payloads.
- replaced the dependency checkbox list with a Jira/Linear-style **search-to-add
  picker**: type to filter by key or title, selected dependencies render as
  removable chips (key shown, full title on hover). Scales to large sprints and
  matches the form styling.

### Frontend UX (Tier 3 polish)

- surfaced `zero_cost_token_runs`: token totals in the sprint status bar and the
  topbar now show "cost unknown for N runs" so third-party (zero-cost) endpoints
  read honestly.
- consistency pass: unified the inline-card close control to the standard `×`
  glyph and normalized remaining lowercase copy ("Loading…").
- landing copy: replaced the dev-jargon project-overview subtitle
  ("SQLite-backed project state, active sprint summaries, and aggregate engine
  totals.") with plain language, and reframed the project-card footer's raw
  `task_selection_mode · workflow_id` (`directed · development_tiered`) through
  new `formatSelectionMode` / `formatWorkflowLabel` helpers
  (e.g. "Directed · Tiered workflow").

### Frontend layout polish

- project overview: "+ New project" is now a dashed add-tile at the end of the
  project grid instead of a header button.
- project view: the manager panel opens by default and can be resized with a
  drag handle (360–820 px); project content sits in a centered 1080 px measure;
  queue task-row status hugs the title with a middot separator; the activity
  composer uses the accent send button.

### Frontend UX (Tier 2 cont.)

- unified the three task-creation surfaces (New Task modal, New Sprint modal
  initial tasks, inline queue editor) on a shared `TaskFormFields` component so
  they no longer diverge in capability; `create_sprint` initial tasks persist
  complexity.
- meta-agent panel: paginated history with a "Load older messages" control,
  a `supervision` origin badge on engine-triggered turns, and a model-agnostic
  "Manager — Planning & supervision" header (was hardcoded "Claude Code").
- added a **Roles** topbar surface (`RolesModal`) to inspect and edit role
  model / backend / permission mode via `GET`/`PATCH /api/roles`.
- normalized status casing (sprint badges, queue task rows now Title-Cased) and
  tidied empty-state copy.

### Frontend UX (Tier 2)

- Approve/Deny are now scoped to tasks actually paused at a human gate, via a
  new backend `awaiting_human_gate` flag on the task payloads (computed from the
  task's current workflow step role); tasks blocked for other reasons
  (cost/time/loop/evidence) show an explanatory note instead of approve/deny
  buttons that wouldn't apply.
- the sprint board shows a **Cancelled** lane when the sprint has cancelled
  tasks (previously they vanished from the board).
- sprint title and goal gained visible ✎ edit buttons (previously editable only
  via an undiscoverable double-click); planned sprint cards show an expand
  chevron + "Click to expand" affordance so they're distinguishable from
  navigate-on-click active/archived cards.

### Frontend correctness & polish

- fixed the New Task form offering an invalid `bug` task type (which the backend
  rejected with a 400) and omitting `fix`/`docs`/`spike`; the chip list and the
  `getTaskTypeClass` colour map now match the backend `TASK_TYPES`.
- removed the two dead activity filters (`File changes`, `Review` matched event
  types the engine never emits); the feed now filters into Agent / Workflow /
  Decisions / Human, every bucket populated, and the new roadmap events
  (`engine.attention_needed`, `engine.completion_evidence`,
  `workflow.model_selected`, guard/gate events) get readable summaries.
- "Running" now consistently means a live agent (`agent_running`) across the
  landing cards, the topbar engine status, and the breadcrumb — resolving the
  contradiction with the Run/Stop control; the breadcrumb sprint dropdown no
  longer miscolours `cancelled`.
- relabelled the misleading "{n} awaiting approval" project badge to "{n}
  blocked"; aligned the sprint modal's task "Context" field to "Description";
  moved the evidence/supervision colours onto the theme tokens.

### Fixed

- supervision now emits the full attention-trigger taxonomy: a completion/merge
  guard block whose proof gate failed raises `engine.attention_needed` with
  trigger `evidence_failed` (vs. the generic `task_blocked`), and a sprint that
  resolves while the engine stops (supervised/directed handoff, or no further
  work) raises trigger `sprint_resolved`. Previously only `task_blocked` and
  `loop_limit` were emitted, so two triggers defined in the digest never fired.

### Documentation

- added `docs/MANUAL.md`, a complete operator's guide (install, quickstart, CLI
  reference, roles/workflows, multi-model fleet, completion evidence + proof
  gate, tiered review, meta-agent + supervision, dashboard HTTP API, settings,
  event taxonomy, troubleshooting); README now points to it.
- added `docs/reviews/review-md-backend-audit.md`, the independent backend audit
  of the `review.md` implementation.

### Added

- supervision turns and transport polish (sprint 52, review Phases 6–7):
  `foreman/digest.py` `build_attention_digest`; an `engine.attention_needed`
  event emitted exactly once when a task transitions to blocked (loop-limit and
  signal-blocker paths tagged with their trigger); a
  `POST /api/projects/{id}/meta/supervise` endpoint that runs one
  `origin="supervision"` meta turn from the digest, gating mutation on
  `autonomy_level` and rejecting replayed events with 409;
  `ForemanStore.data_version()` with `data_version`-gated SSE and `foreman
  watch` polling (interval lowered to 0.25s); persisted `Run.retry_count` from
  `agent.infra_error` events; the token-economy project settings registered in
  `ProjectSettings`; and ADR-0010
- token-economy evidence and tiered review (sprint 51, review Phases 4–5):
  `foreman/judge.py` with the keyword heuristic as the single owner plus an
  opt-in cheap-model criteria judge (direct Anthropic-compatible HTTP call,
  head/tail diff truncation, heuristic fallback on any error);
  `CompletionEvidence.judged_by` surfaced in the `engine.completion_evidence`
  event; the new `escalate` reviewer outcome; `triage_reviewer` and
  `frontier_reviewer` roles; a `{completion_diff}` curated-diff prompt payload
  for decision roles (`review_diff_max_chars` setting); and the
  `development_tiered` workflow (develop → triage → escalate-to-frontier review)
- per-task executor overrides and a model-escalation ladder (sprint 50, review
  Phase 3): migration 12 (`executor_overrides_json`, `complexity` on tasks);
  `Task.executor_overrides`/`Task.complexity`; role `[agent] model_ladder`;
  the pure `resolve_step_model` model-resolution function wired into the
  workflow loop and native runner with a `workflow.model_selected` event per
  agent step; architect `complexity` persisted from `signal.task_created`;
  `foreman task add --complexity`; `foreman task override` CLI; and
  `executor_overrides` on the dashboard `PATCH /api/tasks/{id}` plus task
  payloads
- durable, store-backed meta-agent chat (sprint 49, review Phase 2): migration
  11 (`meta_sessions`, `meta_turns`); store methods for session/turn
  persistence and cursor paging; a compact `build_state_header()` snapshot
  rebuilt every turn; a first-turn operating contract; crash-safe assistant-turn
  persistence; a configurable `meta_agent_model` setting; `limit`/`before`/
  `has_more` paging on the meta history endpoint
- `foreman task add --description`, `--sprint SPRINT_ID`, and `--depends-on`
  (validated against tasks in the same project)
- Foreman-specific repo instructions in `AGENTS.md`
- active sprint and backlog docs for the first Foreman implementation slice
- repository templates for PR summaries, checkpoints, and sprint archives
- `pyproject.toml` and the initial `foreman/` package scaffold
- a runnable CLI shell covering the spec-aligned command surface
- typed SQLite models and a spec-shaped `foreman.store` persistence layer for
  projects, sprints, tasks, runs, and events
- shipped declarative `roles/*.toml` and `workflows/*.toml` defaults
- a persisted orchestrator loop plus explicit built-in execution seams
- repo-local `.foreman.db` discovery with explicit `--db` override support
- FastAPI, uvicorn, and HTTP client dependencies for the dashboard backend
- a dedicated React and Vite dashboard frontend workspace in `frontend/`
- `foreman init` defaulting to `<repo>/.foreman.db` for repo scaffold
  generation and persisted project initialization
- runtime context projection in `.foreman/context.md` and `.foreman/status.md`
- persisted human-gate approve and deny commands
- native Claude Code and Codex runners in `foreman/runner/`
- store-backed monitoring commands in `foreman.cli` for `board`, `history`,
  `cost`, and `watch`
- `docs/adr/ADR-0001-runner-session-backend-contract.md`
- `docs/adr/ADR-0002-dashboard-data-access-boundary.md`
- `foreman/dashboard.py` with dashboard HTML shell and direct JSON endpoints
- dashboard task detail, activity feed, human message input, activity filter,
  project switcher, and approve or deny actions
- a dedicated dashboard sprint event stream for incremental live activity
  updates
- native runner task-lease heartbeats during streamed Claude/Codex execution
- `foreman/executor.py` and `tests/test_executor.py`
- end-to-end runtime coverage for the opt-in `development_secure` workflow
  plus secure workflow initialization coverage in the CLI
- explicit native backend preflight validation for Claude Code and Codex
- spec-aligned event-retention pruning for old project events
- live-tail `foreman watch` support across project, sprint, and run scopes
- `docs/adr/ADR-0003-web-ui-api-boundary.md`
- `docs/adr/ADR-0004-dashboard-backend-framework.md`
- `docs/adr/ADR-0009-multi-model-endpoints-via-role-env.md`
- per-role `[agent.env]` resolution for native runner environment injection
- `roles/developer_worker.toml` as the sequential worker-model role example
- production-hardening audit and detour planning docs
- `foreman/dashboard_service.py` as the extracted dashboard service layer
- `foreman/dashboard_backend.py` as the FastAPI dashboard transport
- `scripts/dashboard_dev.py` as the combined local dashboard frontend and
  backend launcher
- `frontend/src/App.test.jsx` and the frontend bundle build validation path
- dashboard transition checkpoint notes while the embedded shell was being
  replaced
- `docs/checkpoints/react-dashboard-foundation.md`

### Removed

- obsolete `foreman/executor.py` and `tests/test_executor.py`; the orchestrator
  native runner path is the maintained execution surface

### Changed

- repurposed the transplanted project-memory docs from Apparatus to Foreman
- aligned the autonomous wrapper scripts and repo validation expectations with
  `docs/specs/engine-design-v3.md` and
  `docs/mockups/foreman-mockup-v6.html`
- completed `sprint-01-foundation`, `sprint-02-orchestrator`,
  `sprint-03-scaffold`, and `sprint-04-context-projection`
- completed `sprint-05-human-gates`, `sprint-06-claude-runner`, and
  `sprint-07-codex-runner`
- completed `sprint-08-monitoring-cli`, archived it, and advanced project
  memory to the runner session and backend ADR sprint
- completed `sprint-09-runner-session-backend-adr`, archived it, and advanced
  project memory to the dashboard implementation sprint
- completed `sprint-10-dashboard-implementation`, archived it, and advanced
  project memory to the multi-project dashboard polish sprint
- completed `sprint-11-multi-project-dashboard-polish`, archived it, and
  advanced project memory to the dashboard approve or deny integration sprint
- completed `sprint-12-dashboard-approve-deny-integration`, archived it, and
  advanced project memory to the persistent-session reload sprint
- completed `sprint-13-persistent-session-reload`, archived it, and advanced
  project memory to the dashboard streaming transport sprint
- completed `sprint-14-dashboard-streaming-transport`, archived it, and
  advanced project memory to the engine DB discovery sprint
- completed `sprint-15-engine-db-discovery`, archived it, and advanced project
  memory to the security review workflow sprint
- completed `sprint-16-security-review-workflow`, archived it, and advanced
  project memory to the native backend preflight sprint
- completed `sprint-17-native-backend-preflight-checks`, archived it, and
  advanced project memory to the event-retention pruning sprint
- completed `sprint-18-event-retention-pruning`, archived it, and advanced
  project memory to the watch live-tail alignment sprint
- completed `sprint-19-watch-live-tail-alignment`, archived it, and advanced
  project memory to the migration framework bootstrap sprint
- tightened repo instructions so bootstrap status no longer permits
  prototype-grade implementation decisions
- replanned the next work as a production-hardening detour covering dashboard
  API extraction, React frontend replacement, stub removal, and delayed
  migration work
- completed `sprint-21-dashboard-api-extraction`, archived it, and advanced
  project memory to the dashboard backend foundation sprint
- extracted dashboard reads, actions, and incremental stream payload assembly
  into `foreman/dashboard_api.py` while keeping the current shell functional
- completed `sprint-22-dashboard-backend-foundation`, archived it, and
  advanced project memory to the React dashboard foundation sprint
- replaced the raw dashboard stdlib server with a uvicorn-backed FastAPI
  backend while preserving the current shell and route surface
- completed `sprint-23-react-dashboard-foundation`, archived it, and advanced
  project memory to the product-surface hardening sprint
- replaced the embedded dashboard shell with a dedicated React frontend,
  built asset delivery, and frontend-aware dashboard validation
- pruned redundant dashboard transition checkpoint and PR-summary files now
  that sprint archives and the dedicated frontend checkpoint are the durable
  history
- renamed the dashboard runtime wrapper to `foreman/dashboard_runtime.py` and
  the extracted dashboard service layer to `foreman/dashboard_service.py`
- added frontend-dev support to `foreman dashboard`, Vite `/api` proxying for
  `npm --prefix frontend run dev`, and a one-command
  `npm --prefix frontend run dev:full` workflow
- removed the remaining `handle_stub` product-surface fallbacks by
  implementing the shipped `project`, `sprint`, `task`, `run`, and `config`
  CLI behaviors with direct store or orchestrator integration
- expanded CLI subprocess coverage around sprint activation and completion,
  task lifecycle operations, project inspection, config updates, and direct
  run invocation
- reconciled the loose feature and recovery branches into an integrated
  mainline candidate and restored missing repo-memory artifacts from the
  runner-session ADR branch
- closed the most visible product-surface gaps: settings panel, sprint
  creation, and task creation now run end-to-end from React components
  through FastAPI endpoints to SQLite persistence
- added 15 integration tests covering settings read/update validation, sprint
  creation, and task creation through both the service layer and FastAPI
  transport
- introduced an explicit schema migration framework in `foreman/migrations.py`
  and `foreman/store.py`: version-tracked migrations replace the old bootstrap
  DDL, `initialize()` now upgrades existing databases to the latest schema
  version automatically
- added `docs/adr/ADR-0005-schema-migration-strategy.md` documenting the
  append-only migration list, `schema_migrations` tracking table, and
  `ForemanStore.migrate()` / `schema_version()` API
- added `tests/test_migrations.py` with 17 tests covering migration list
  integrity, fresh install, idempotency on both in-memory and file databases,
  incremental upgrade from a partially-migrated store, and schema version
  accuracy
- added migration 2 (`idx_runs_project_completed`) enabling efficient run
  retention queries; `test_partial_db_upgraded_to_latest` now passes
- added `ForemanStore.prune_old_runs()` to hard-delete terminal runs and their
  cascaded events older than a cutoff while protecting blocked/in-progress tasks
- added `ForemanStore.strip_old_run_prompts()` to null out `prompt_text` on old
  terminal runs while preserving run records and telemetry
- expanded orchestrator startup pruning via `prune_old_history()` reading
  `run_retention_days` and `prompt_retention_days` project settings; emits
  `engine.run_pruned` and `engine.prompt_stripped` lifecycle events
- added `tests/test_run_retention.py` with 19 tests covering deletion,
  active-work protection, cascade event removal, and prompt stripping
- hardened active-run crash recovery so stale task leases are force-expired
  when a run is recovered and live holders are identified by recent lease
  heartbeats
- added browser-driven E2E dashboard validation via Playwright and Chromium:
  `tests/test_e2e.py` with 20 tests covering dashboard load, project and sprint
  navigation, task detail drawer, settings panel, sprint creation, and task
  creation end to end against a live FastAPI server and seeded SQLite database
- added `playwright` and `pytest-playwright` to `pyproject.toml` as optional
  `e2e` dependencies
- implemented `task_selection_mode="autonomous"` in `ForemanOrchestrator`:
  `select_next_task()` now dispatches to `_select_next_task_autonomous()` for
  autonomous projects; resumes in-progress tasks, then creates placeholder tasks
  up to the per-sprint `max_autonomous_tasks` limit (default 5)
- added 8 tests in `AutonomousTaskSelectionTests` covering placeholder creation,
  in-progress resume, no-sprint, limit enforcement, human-task exclusion,
  directed-mode unchanged, and unknown-mode error
- added `foreman db version` — shows current schema version; handles missing
  `schema_migrations` table on pre-migration-framework databases
- added `foreman db migrate` — applies pending schema migrations via
  `store.initialize()` and reports each applied version with description
- changed `ForemanStore.initialize()` to return `list[int]` (backward-compatible)
- added 7 tests in `DbCommandTests`
- completed `sprint-30-wire-dead-surfaces`: wired Stop agent button to
  `POST /api/projects/{id}/agent/stop`; added `PATCH /api/sprints/{id}` for
  lifecycle transitions (planned→active, active→completed/cancelled) with
  `started_at`/`completed_at` timestamps; added `PATCH /api/tasks/{id}` for
  `description` and `priority` updates; extended `get_task` run serialization;
  added sprint status badge and Start/Complete buttons in sprint view header;
  10 tests in `DashboardSprintLifecycleTests`
- completed `sprint-31-backlog-items`: sprint creation with inline initial tasks
  via `initial_tasks` in API body; task cancellation (`POST /api/tasks/{id}/cancel`,
  Cancel task button in drawer); task dependency display in drawer via
  `depends_on_task_ids`; event log load-more with `before_event_id` cursor and
  `has_more` flag; cancelled sprint filter in list and kanban Done column;
  8 tests in `DashboardSprintTaskBacklogTests`
- completed `sprint-32-tier1-editing`: task field editing in `TaskDetailDrawer`
  (title, type, acceptance criteria) via edit mode with chip selector and
  textarea; sprint goal inline editing in sprint header via `update_sprint_fields`;
  activity panel auto-scroll using `useLayoutEffect` and scroll-position tracking;
  `containerRef`/`onScroll` props on `EventList`; 11 tests in
  `DashboardTaskEditingTests`
- completed `sprint-33-tier2-gaps`: `workflow_current_step` added to
  `list_sprint_tasks` response and shown as badge on in-progress task cards and
  in detail drawer; project creation from dashboard via `POST /api/projects` and
  `NewProjectModal`; `foreman run` from dashboard via
  `POST /api/projects/{id}/agent/start` spawning a `foreman run` subprocess with
  double-start prevention; Run ▶ / Stop ■ toggle in sprint header; 9 tests in
  `DashboardTier2Tests`
- completed `sprint-34-task-edit-enforcement`: `update_task_fields` now tracks
  which fields actually changed; emits `human.task_edited` event with
  `changed_fields` payload for `in_progress` and `blocked` tasks; creates a
  synthetic dashboard/edit run if no run history exists (FK safety);
  `getEventCategory` broadened from exact `human.message` match to `human.*`
  prefix; `formatEventSummary` handles `human.task_edited`; 6 tests in
  `DashboardTaskEditEventTests`
- completed `sprint-35-dashboard-crud-polish`: fixed board-view filter leak
  (status filter buttons and sort conditioned on list view mode); added
  `ForemanStore.delete_task()` and `delete_sprint()` with FK-safe cascade
  (events → runs → tasks → sprint); `DELETE /api/tasks/{id}` and
  `DELETE /api/sprints/{id}` routes; delete buttons in `TaskDetailDrawer` and
  on sprint cards with confirm guard; sprint title inline editing in sprint
  header; `order_index`, `started_at`, `completed_at` added to all sprint API
  responses; `order_index` editable via `PATCH /api/sprints/{id}`; ↑/↓ reorder
  buttons on sprint cards swap adjacent `order_index` values; sprint list sort
  fixed to use `order_index` (was using undefined `order` field); `formatDate`
  added; dates shown on sprint cards and in sprint header stats; 18 new tests
  across `DashboardDeleteTests` and `DashboardSprintOrderTests`; 95 dashboard
  tests and 20 E2E tests all passing
- completed `sprint-36-intervention-and-ordering`: sprint list ordering fixed
  (active/completed above planned); `POST /api/tasks/{id}/stop` route for
  stopping individual in-progress tasks; Stop button on task cards and in
  task detail drawer; Cancel sprint button in sprint view header for active
  and planned sprints; board column equal-width fix (`minmax(0, 1fr)`);
  custom scrollbar styling; duplicate branch name generation fixed in
  orchestrator; 6 new tests in `DashboardInterventionTests`; 95 dashboard
  tests passing
