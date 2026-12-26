# Moving the store to Postgres

How the first item of ADR-0047's build order was carried out
(`docs/adr/ADR-0047-central-server-and-workers.md`, §2 and "Build order").
**The move is done (FOR-191, 2026-12-04): the store runs on Postgres only.**
"The rules while the move runs" and the sections on tasks 3 to 5 below say how
it was done and describe both engines; "How task 7 landed" says what is true
now, and wins where they differ.
The rules below are Claude's plan for the move (2026-12-03). The owner decided
only what ADR-0047 quotes them on.

## The rules while the move runs

- **The store runs on both engines until the cutover.** SQLite stays the
  default. A store opened with a `postgresql://` address (the
  `FOREMAN_DATABASE_URL` variable, or `--db` given an address) runs on
  Postgres through `psycopg` 3. Nothing outside `foreman/store/` knows which
  engine it has.
- **One seam holds the differences.** The connection seam in
  `foreman/store/base.py` turns `?` placeholders into `%s` for Postgres. The
  SQL fragments that differ are written once each, in
  `foreman/store/dialect.py`: JSON access (`json_extract` or `->>`), time
  arithmetic (`julianday` or `extract(epoch …)`), `group_concat` or
  `string_agg`, listing tables, and the id of a new row. SQLite here is 3.31,
  which has `ON CONFLICT … DO NOTHING/UPDATE` but not `RETURNING`. A store
  module never tests which engine it is on.
- **Rows read the same on both.** On Postgres, times are `timestamptz` and
  JSON is `json`, not `jsonb`: `json` keeps the text as written (key order and
  spacing), which `jsonb` does not (it reorders an object's keys by length, and
  a step's visit counts and a project's labels showed in another order). While
  both engines run, psycopg's loaders return them as SQLite does: times as ISO
  8601 text in UTC, written as Foreman writes them (`2026-03-30T10:00:00Z`, or
  with microseconds `…:00.123456Z`; a time written to a database that keeps
  instants cannot come back in the form it was written in, so code that
  compares a stored time with another compares instants, `same_instant` in
  `foreman/domain/models.py`), and JSON as text. So `foreman/store/rows.py`
  does not change. Booleans are `boolean` and come back as `bool`: a write
  passes `True`/`False`, and SQL says `TRUE`/`FALSE`, never `1`/`0`. A bare
  `? IS NULL` has no type on Postgres: a condition on an optional parameter is
  left out of the SQL when the parameter is `None`.
- **Text a database cannot hold is replaced, not refused.** SQLite holds any
  text; Postgres refuses a NUL character and a JSON document with `\u0000` or a
  lone surrogate (an emoji cut in two). An agent's output can carry them, and a
  step must not fail for that, so the seam replaces each with U+FFFD before it
  writes (`clean_parameter` in `postgres.py`). A NUL goes from any text; the
  JSON escapes only from a parameter the server says is bound to a `json`
  column (the statement is prepared and described, in the rare case that a
  text looks like JSON and holds one), so a task's title `[draft] \u0000` is
  kept as written. The `?` to `%s` translation reads code only: not strings
  (`'..'`, `E'..'`, `$$..$$`), comments, or quoted names; `??` is a literal `?`
  (the `jsonb` operator). `json_text` and `json_path_text` give text on both
  engines: `5`, `true`, `1.5`, never SQLite's number and `1`.
- **Text sorts by bytes on both.** A Postgres database for the store is created
  with `LC_COLLATE 'C'`, as SQLite sorts, so a tie broken by `id` orders the
  same rows the same way (a locale's rules ignore punctuation). The test
  databases are made so; the server set-up of task 6 creates the live one so.
  A database that is not is refused: `initialize`, `upgrade` and `check_schema`
  read `pg_database` and say how to create a right one.
  A `NULL` sorts first ascending on SQLite and last on Postgres: a query that
  orders by a nullable column says `NULLS LAST` or `NULLS FIRST`.
- **The Postgres schema starts from one baseline migration** that builds the
  schema SQLite has at that version, under the same version number. Every
  later migration is written for both. A test compares the two schemas:
  tables, columns, nullability, keys, indexes, defaults, CHECKs (SQLite's
  `*_guard` triggers stand for them), index predicates, the triggers that do
  work, and integer width. SQLite's `INTEGER` is 64 bits, so Postgres's whole
  numbers are `bigint`: migration 48, on both engines (a no-op on SQLite),
  widens the baseline's `integer` columns.
- **Tests run on both.** The `store` fixture is parametrized over the engines.
  A test module joins the Postgres run when its store module has moved. Each
  test run gets its own database, created from a template, on a Postgres
  started for the developer (`docker run`, rootless Docker works) or as a CI
  service. Never on a shared server. Without a Postgres the Postgres cases are
  skipped locally, never in CI.
- **At the cutover** the live install moves with
  `foreman db migrate-to-postgres`. Then the SQLite path, the placeholder
  translation, the loaders that imitate SQLite and `dialect.py`'s SQLite half
  are deleted, and the SQL is written with `%s` and `RETURNING` directly. The
  scaffolding above is for the move only. It does not survive it.

## How task 3 landed (events, the doorbell, the lease)

- **Events carry a number.** Migration 47, on both engines, adds
  `projects.event_seq` and `events.seq` (unique with the project). `save_event`
  takes the next number with `UPDATE projects SET event_seq = event_seq + 1`
  and reads it back (SQLite 3.31 has no `RETURNING`), in the same transaction as
  the insert; the row's lock holds to the commit. An event for a project that
  does not exist is refused. A cursor (`after_event_id`) goes on from the event's
  number in its project, not from its time: events whose clocks disagree with
  their commit order are not skipped. No query orders by `rowid` any more where
  it orders events, runs or commands: ties break by number or by `id`.
- **A stream's first page goes by number too.** The newest events of a run,
  task, project or sprint are the highest numbers (`list_recent_events`,
  `list_recent_sprint_events`), so the one a reader goes on from
  (`after_event_id`) is the last committed, and an event that committed later
  with an earlier time is not sent twice. `save_event` asks whether the event
  exists inside its write transaction (the writers' lock), so two writers saving
  one new id make one event.
- **A Postgres in a container, for a step's tests and a review's copy.** The
  owner's decision of 2026-12-03 is Docker for it "for the time being"
  (`docs/directions/central-server-and-workers.md`). `store/postgres_container.py`
  starts a container for each step (`PostgresContainer.private`), makes a login or a
  database with a login of its own, hands out the address, drops them, and removes
  the container with the step. The container has no network and no TCP listener,
  its socket is in a host directory (a review's sandbox has no network of its own),
  and no role is trusted: the superuser's password is Foreman's alone. See
  `docs/TESTING.md`.
- **The doorbell is sent by the seam.** `PostgresConnection.commit()` sends
  `pg_notify('foreman_changes', '')` before it commits a transaction that
  wrote, so a notice goes out with the commit and not if it rolls back.
  `store.watch_changes()` gives a stream or loop something to wait on: on
  Postgres one direct connection that listens (a pool never would hold a
  `LISTEN`), `True` when it heard, when it had been away, or when the slow poll
  (5 s) is due; on SQLite `PRAGMA data_version` on a connection of its own.
  `data_version()` on a Postgres store moves on a notice, when the listener has reconnected, and at the slow poll (5 s) otherwise. The store's own connection is a pooled one (checked when taken, so a killed backend is replaced), and it prepares no statement on the server, so a migration that adds a column while an engine is up does not fail the engine's next read with "cached plan must not change result type" (FOR-F44); the options in the address are kept beside `timezone=UTC`. The first connection is opened directly, so a wrong password or a down server fails at once with its own message; every connection has a connect timeout and TCP keepalives unless the address sets them. The dashboard's requests share one pool per process (`PostgresConnection(..., shared=True)`, closed by `close_shared_pools`). A statement that gets no pooled connection within 5 s has the server asked directly: a server that is down fails the statement at once and the pool is dropped (the next statement opens a fresh one); a server that answers while every connection of the pool is in use is busy, and the statement keeps waiting up to the busy timeout. The change listener reconnects on a thread of its own, backing off from 1 s to 30 s, so a server that is down never holds the engine's ticks. A session setting that must hold (read only) goes in the connection's startup options (`read_only=True`), never in a `SET` on a pooled connection.
- **Leases.** The lease keeps one row for each holding (history stays), and its
  fencing number is one above the resource's highest, taken by the same
  `INSERT ... SELECT ... ON CONFLICT DO NOTHING` that takes the lease, so
  two engines arriving together leave one winner. Expiry, renewal and release
  are conditional updates against the database's clock (`foreman_clock()` on
  SQLite, a function of the process, microseconds; `clock_timestamp()` on
  Postgres). The lease's token guards more than task state: the engine fences a task
  when it takes its lease (`store.fence_task`) and lifts it on release, and from
  then on that store's `save_event`, `save_run` and `save_task` for the task,
  `update_task_engine_state(fencing_token=...)`, `apply_requested_block`,
  `save_human_gate_decision` and the findings and filings an agent's signal
  writes, check the lease **inside a transaction that already holds the writer
  lock**: each runs through `_write_immediate` (`BEGIN IMMEDIATE` on SQLite;
  `BEGIN` and the advisory writer lock on Postgres), and only then does
  `check_task_fence` lock the lease's row (`FOR SHARE` on Postgres) and require it
  to be the task's active one with its expiry not passed on the database's clock.
  A check before the transaction begins would take its lock in autocommit and
  release it at once, so a plain `_write` must never call it. A takeover waits for
  a write in flight, and a holder whose lease lapsed (taken over or not) is refused
  with `FencedWriteError`. Every `FencedWriteError` reaches the engine as
  `LeaseLostError`: from a step, from the error path that settles open runs after
  another error, and from the resident engine's block for an error
  (`block_task_for_error` writes while the task is still fenced and releases the
  lease only afterwards, so a task another engine holds is left as it is). The merge
  built-in checks the lease (`assert_task_fence`) at its start and again just before
  git lands the merge (`tests/test_taken_over_engine_writes_nothing.py` covers the
  late check); a takeover in the instant between that check and git's commit is the
  one gap left, since a git merge cannot join a database transaction and holding
  the writer lock across it would stop every other writer for its length.
- **Writers take turns.** SQLite's `BEGIN IMMEDIATE` lets one writer at a time
  in; on Postgres `begin_write` is `BEGIN` followed by
  `pg_advisory_xact_lock(WRITER_ADVISORY_LOCK)`, one lock held to the end of the
  transaction (a write that begins its transaction by itself takes it too). So
  every read-check-write in `atomic()` means what it does on SQLite, and the
  project row and a task row can be locked in either order without a deadlock:
  nobody else holds rows while waiting. The wait is bounded by `lock_timeout`,
  set from the store's `busy_timeout_seconds` (at least 1 ms: `0` means wait forever on Postgres); a lock timeout, a deadlock or a
  serialization failure (SQLSTATE 55P03, 40P01, 40001) is retried as
  SQLite's "database is locked" is. `tests/test_writers_take_turns.py` and the
  freeze-race test run on both engines.

## How task 4 landed (the rest of the store, and the drivers kept in it)

- **The same fragments, in `dialect.py`.** A JSON list of keys or of
  `(project, key)` pairs as a table (`json_values`, `json_pairs`: one JSON
  parameter, whatever the count), a path into JSON (`json_path_text`),
  `json_object`, a case-blind `LIKE` (`like_nocase`: `ILIKE` on Postgres), and a
  column as text for `LIKE` (`as_text`). The overview's milestone SQL is built
  from them (`_milestones_sql(dialect)`), with its times compared as instants.
  No query orders by `rowid`: findings tie-break on the number in their key
  (`length(finding_key), finding_key`), a task's merges on their event's number
  (`events.seq`; a merge whose event retention pruned is older than any that has
  one), the rest by `id`. `INSERT OR REPLACE` and `INSERT OR IGNORE` are
  `ON CONFLICT`.
- **The store hands out its location, and the password goes nowhere else.**
  `store.db_path` is for showing; `store.location` is what a process of ours
  that uses the same database is given (the engine lock's and a task lease's
  heartbeat). The password of an address is hidden wherever it is shown:
  `redacted_address` reads the address by libpq's own rules
  (`psycopg.conninfo.conninfo_to_dict`: `?password=` after an `@`, an encoded
  key such as `?%70assword=`, `sslpassword`) and hides what libpq cannot read
  whole; an unencoded `#`, `/`, `?` or `@` in a password, which libpq reads as a
  host, is hidden by a hand reading too. `database_display` is what the API and
  the Machine settings show; every `Database:` line wraps its value itself, and
  `print_lines`
  redacts any address in a line, whatever stands directly before it (in encoded
  JSON a line break is `\n`, so its `n` does) and up to the next address,
  with a driver in its scheme (`postgresql+psycopg://`) or escaped slashes
  (`postgresql:\/\/`) too, shown as it was spelled; a password option that
  follows an address held in another option is hidden as well;
  `print_json` redacts inside each string of the
  document (`redact_json`), never across the encoded text, so `--json` always
  parses; and a driver error that quotes the address
  (`invalid percent-encoded token`) is scrubbed where the connection is made and
  where the CLI prints it (`scrub_secrets`). That hides every occurrence of the
  password, on purpose also where it is a word of Foreman's own sentence (with
  the password `foreman`, "Run `*** db migrate` first"): a driver may quote it
  anywhere, and a word cannot be told from a leak. The remedy is a password that
  is not a word. Nothing is made from an address as
  a path. A process we start gets the address by environment, never as an
  argument (`database_handoff`: a resident `foreman serve` reads
  `FOREMAN_DATABASE_URL`). A session that runs a model with a shell gets no
  address of the server's: the manager's session gets a role made for it
  (`foreman.store.session_login`: no `CREATEDB`/`CREATEROLE`, owns nothing, no
  rights to `api_tokens`, reads only `leases` and the notification tables,
  `VALID UNTIL` twelve hours on). Nobody but the owner creates in Foreman's own
  database's `public` schema (`REVOKE CREATE ... FROM PUBLIC`, there only: other
  databases' grants are not changed); ending the session runs `DROP OWNED` in
  every database before `DROP ROLE`, logs an error if that fails, and the
  next session login sweeps this install's roles past their time. If the server
  will not make a role (no `CREATEROLE`), or the role could create in `public`
  (Postgres before 15 lets everyone, and only the schema's owner can revoke it:
  `REVOKE CREATE ON SCHEMA public FROM PUBLIC`), the manager's turn says so, with
  both fixes, and runs nothing: it is never given
  the server's login and never falls back to a local `.foreman.db`. The address
  handed out (a session's, a review copy's) is built from the parsed live one
  without its user, password, passfile, service or database, so none of them
  overrides the handed-out login; `.review/live.url` is created `0600`. No child
  of the engine that is not Foreman (git and its hooks, `npm`, the model check,
  the tests, an agent) gets the address: `foreman.domain.childenv` drops
  `FOREMAN_DB`, `FOREMAN_DATABASE_URL` and `FOREMAN_DASHBOARD_DB_PATH` by name
  and any value that holds an address this process opened (or equals its
  password) by value; a role's `env:` reference to those names, and a project's
  passthrough of them, is refused. The tests are `tests/test_password_leaks.py`
  and `tests/test_database_secrets.py`; the live-server ones use a login made
  with a random password (`PostgresTestServer.new_login`), because a password
  such as `foreman` also names the test databases.
- **Drivers stay in `foreman/store/`.** The CLI and the manager catch
  `foreman.store.DATABASE_ERRORS`, and a test of a constraint raises
  `INTEGRITY_ERRORS`; nothing else imports `sqlite3` or `psycopg`. Two rules
  hold it: a `forbidden` contract in `.importlinter` and
  `DatabaseDriversStayInTheStoreTests` in `tests/test_layers.py`. The one
  exception was a review's copy of the database, which task 5 moved into the
  store (below).
- **The suite runs on both engines.** `FOREMAN_TEST_ENGINE=postgresql` makes a
  store opened on a path open a Postgres database of its own, named from the
  path, in the test's process and in every `foreman` command it starts
  (`tests/pg_redirect/sitecustomize.py`, `tests/postgres_support.py`). A test
  that works on the SQLite file itself (an old schema migrated up, `PRAGMA`s,
  WAL, a file's bytes, a discovered `.foreman.db`) carries
  `@pytest.mark.sqlite_only` and is skipped there. CI runs the whole suite
  once on each engine.

## How task 5 landed (a review's copy of the database)

- **`foreman/store/review_copy.py`** makes the copy for either engine, and
  `agent_step.py` and `scripts/review_screenshots.py` use it without a driver.
  The emptied tables (tokens, notification destinations and deliveries, the
  manager's sessions and turns, leases) are `TABLES_EMPTIED_IN_A_COPY`.
- **On Postgres a review gets a database and a role of its own, in a Postgres
  container Foreman starts** (`foreman/store/postgres_container.py`; the owner's
  decision of 2026-12-03, "Use docker for postgres for the time being"). The
  copy is never put on the server the live database is on or any server named in
  the configuration, and Foreman changes no grants anywhere: before Postgres 15
  `PUBLIC` may connect to every database and create in each `public` schema, so
  the only way to keep a login from the rest of a server is to give it a server
  with nothing else in it. The step's container is private (`PostgresContainer.
  private`, removed with the copy), has no network, and its server answers only
  on a unix socket in a directory the sandbox can read (`.review/live.url` names
  it as `?host=<directory>`; `_with_socket_dir` lets the policy read it and
  create unix sockets). Its roles and databases are named `fm_review_<random>`;
  the role owns its database and cannot connect to `postgres`, `template1` or
  any other. The address is built from the container's own login and nothing of
  the live address, so no option in the live address's query (`user`, `password`,
  `dbname`) can reach the copy's. The schema is built by the migrations; the
  rows are copied table by table in foreign-key order, only the project's own,
  and the ledger is the copy's own. The agent is never given the live address or
  password: `without_database_env` takes out `FOREMAN_DATABASE_URL` as well as
  `FOREMAN_DB`.
- **It is dropped when the step ends**, in a `finally`, so also when the step
  fails (`DROP DATABASE ... WITH (FORCE)`, then the role). A copy that could
  not be made leaves nothing behind and the review runs without one.
- **The script works on both**: a SQLite path is copied to `.review/review.db`;
  `.review/live.url` (a sandbox's own) is used as it is; any other address
  (`--db`, `$FOREMAN_DATABASE_URL`) is copied into a database and role of the
  script's own, dropped when it ends. The address goes to the dashboard by
  environment, not by argument.
- **Reliability (FOR-175).** The rows are read in one `REPEATABLE READ READ
  ONLY` transaction (one moment for every table), a table that points at
  itself (`findings.duplicate_of`, `recurrence_of`) is inserted parents first,
  and a shutdown (`BaseException`) mid-copy drops what was made, and removes the
  container, before it propagates. A copy that cannot be made (no Docker or
  Podman included) is logged and written to `.review/copy-failed.txt`; the
  reviewer's prompt says so, with the reason, and `scripts/review_screenshots.py`
  prints it instead of 'No database at' (FOR-F76). The copy reads the schema its
  search path finds the migration ledger in (not always `public`), and `live.url`
  is created `0600`; a SQLite store never sweeps Postgres containers (FOR-F77). A drop drops the role and what it owns
  (`PostgresContainer.drop`), then the container, and logs each step that fails.
  The Postgres cases of `tests/test_review_database_copy.py` need a container
  runtime with the image: on a developer's machine without one they are skipped;
  CI pulls `postgres:17-alpine` and the cases there fail rather than skip
  (FOR-F22): `CI` or `FOREMAN_REQUIRE_CONTAINER_RUNTIME` decides it, not
  `FOREMAN_REQUIRE_POSTGRES`, which a review of a project with `agent_test_postgres`
  has set and whose sandbox cannot reach Docker (FOR-F75). Two of them fail on the old code by construction: the duplicate is
  made to come before its original (every new session of the source reads by
  sequential scan), and a sprint and its task are written between the reads of
  `sprints` and `tasks`, which only one snapshot survives.
- *Known gap:* a process killed hard leaves its step's container; the next step
  removes it (`sweep_stale`). The server's
  login needs `CREATEDB` and `CREATEROLE`.

## How task 7 landed (SQLite retired, FOR-191)

- **A store opens a `postgresql://` address and nothing else.** A path is
  refused (`NotADatabaseAddressError`) with what to run: `foreman db setup` for
  a new install, `foreman db migrate-to-postgres` for one that has a
  `.foreman.db`. A command with no database named and none set up says so; it
  no longer looks for a repository's own file to create.
- **Deleted:** the SQLite connection path and its `PRAGMA`s, the SQLite
  migrations (`store/migrations.py`, versions 1 to 48), the `?` to `%s`
  translation, `dialect.py`'s `Dialect` with its SQLite half, the SQLite change
  watcher, the SQLite review copy (`.review/live.db`), and the tests of all of
  them, with the comparison of the two schemas.
- **The SQL is written for Postgres:** `%s` placeholders (a literal `%` is `%%`
  in a statement that has parameters), `clock_timestamp()` and `FOR SHARE`
  written where they are used, and `RETURNING` where a counter is taken (a
  project's next event number and next task key). The fragments several modules share are plain
  functions in `store/fragments.py` (`json_text`, `json_pairs`,
  `seconds_between`, `BEGIN_WRITE`); what reads an address is in
  `store/addresses.py`.
- **Kept, on purpose (Claude's decisions; the plan above said they would go):**
  - `PostgresConnection` (`store/postgres.py`) stays the store's connection. It
    is not an imitation of `sqlite3` any more than a pool wrapper is: it holds
    the pool, the writers' lock, the doorbell, the cleaning of text Postgres
    cannot hold and the failure handling of the sections above.
  - Its loaders still hand times back as ISO 8601 text in UTC and JSON as text,
    because that is how Foreman's models hold them (`Event.timestamp` is a
    string): converting in one place, the connection, is simpler than in every
    row reader.
- **`foreman db migrate-to-postgres` still reads SQLite,** with `sqlite3`
  directly and no store (`store/move_to_postgres.py`, the one module that
  imports it): a file at schema version 48, the last one SQLite had. An older
  file is migrated first by the last Foreman that ran on SQLite (commit
  `bef1cb91`). Its test loads such a file from `tests/fixtures/sqlite_store_v48.sql`,
  written once by that Foreman.
- **The suite runs on Postgres only** and needs a server
  (`FOREMAN_TEST_POSTGRES_URL`, `docs/TESTING.md`): without one, every test that
  opens a store is skipped, and with `FOREMAN_REQUIRE_POSTGRES=1` (CI, a step
  of a project with `agent_test_postgres`) it fails instead. CI runs the suite once.
- **Address-only everywhere (FOR-192, done):** `--db`, `FOREMAN_DB`,
  `FOREMAN_DATABASE_URL`, and the helpers in `foreman/store/addresses.py`
  (`require_database_address`, `redacted_address`, `database_display`,
  `database_handoff`) accept a `postgresql://` address only and refuse paths
  with `NotADatabaseAddressError`. `database_location`, `database_folder`,
  `DEFAULT_DB_FILENAME`, `resolve_db_path`'s repo-local `.foreman.db` fallback,
  and the suite's path redirect (`tests/postgres_support.py`, `tests/pg_redirect/`)
  are deleted. Every test takes its database address from the fixtures. Nothing
  in `foreman/` names `.foreman.db` except `foreman db migrate-to-postgres`
  (and `foreman db setup`'s refusal) and the refusal in `store/addresses.py`
  that points to it.

## The order of the tasks

1. The store opens a Postgres database: the seam, `dialect.py`, the loaders,
   the baseline schema and its comparison test, the test fixture on both
   engines, and the CI job with a Postgres service.
2. Projects, sprints and tasks on Postgres.
3. Runs, events, commands and leases on Postgres. Events take a number per
   project under the project row's lock. A write sends `NOTIFY`, and the
   dashboard stream listens. The lease carries a fencing token.
4. Gates, holds, findings, proposals, outcomes, notifications, tokens, the
   manager's records, definitions and the overview on Postgres. The CLI's,
   the engine's and the manager's direct uses of `sqlite3` go through the
   store. (Done: the whole suite runs on both engines.)
5. A review's copy of the database on Postgres: the snapshot an agent's
   sandbox gets, and `scripts/review_screenshots.py`. Today both are a
   filtered SQLite file (`foreman/engine/agent_step.py`).
6. Setting up a server: Foreman points at an existing Postgres, or starts its
   own in a Docker or Podman container. The database leaves the repository's
   folder (FOR-88). (Done: `foreman db setup`, `docs/guide/setting-up-the-database.md`.)
7. `foreman db migrate-to-postgres`, the move of a live install, and SQLite
   retired. (The command and the move: FOR-172, `docs/guide/setting-up-the-database.md`.
   SQLite retired: FOR-191, done.)
