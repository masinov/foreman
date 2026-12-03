# Moving the store to Postgres

How the first item of ADR-0047's build order is carried out
(`docs/adr/ADR-0047-central-server-and-workers.md`, §2 and "Build order").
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
  JSON is `jsonb`. While both engines run, psycopg's loaders return them as
  SQLite does: times as ISO 8601 text in UTC (`datetime.isoformat()`), and
  JSON as text. So `foreman/store/rows.py` does not change. Booleans are
  `boolean` and come back as `bool`.
- **Text sorts by bytes on both.** A Postgres database for the store is created
  with `LC_COLLATE 'C'`, as SQLite sorts, so a tie broken by `id` orders the
  same rows the same way (a locale's rules ignore punctuation). The test
  databases are made so; the server set-up of task 6 creates the live one so.
  A `NULL` sorts first ascending on SQLite and last on Postgres: a query that
  orders by a nullable column says `NULLS LAST` or `NULLS FIRST`.
- **The Postgres schema starts from one baseline migration** that builds the
  schema SQLite has at that version, under the same version number. Every
  later migration is written for both. A test compares the two schemas:
  tables, columns, nullability, keys and indexes.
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
   store.
5. A review's copy of the database on Postgres: the snapshot an agent's
   sandbox gets, and `scripts/review_screenshots.py`. Today both are a
   filtered SQLite file (`foreman/engine/agent_step.py`).
6. Setting up a server: Foreman points at an existing Postgres, or starts its
   own in a Docker or Podman container. The database leaves the repository's
   folder (FOR-88).
7. `foreman db migrate-to-postgres`, the move of a live install, and SQLite
   retired.
