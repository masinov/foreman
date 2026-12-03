# How the store moves to Postgres, in seven tasks

- `docs/guide/moving-the-store-to-postgres.md` sets the rules while the move runs. The store runs on SQLite and Postgres until the cutover, behind one seam in `foreman/store/`. Rows read the same on both. A baseline migration and a test that compares the two schemas. Tests on both engines, each run on a database of its own.
- It lists the seven tasks, from the seam to `foreman db migrate-to-postgres` and SQLite's retirement.
