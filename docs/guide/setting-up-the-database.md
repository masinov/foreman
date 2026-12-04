# Setting up a server's database

Foreman's database is Postgres (ADR-0047 §2). Nobody sets Postgres up by hand
to install Foreman: one command does it, either way, and the store migrates
the database. The operator writes no SQL.

```bash
foreman db setup --container     # Foreman's own Postgres, in a container it starts
foreman db setup --existing      # a Postgres a person runs; the address on standard input
```

An install that still runs on SQLite (a `.foreman.db` in the repository) is
not set up this way: setup refuses there, because Foreman would then open an
empty database. `foreman db migrate-to-postgres` moves it (below).

## Moving an install from SQLite

```bash
foreman engine shutdown <project>        # every project's engine, and stop the dashboard
foreman db migrate                       # the SQLite database at this Foreman's version
foreman db migrate-to-postgres --container   # or --existing, the address on standard input
```

It sets the database up as `foreman db setup` does, builds the schema with
Foreman's migrations, and copies every table in one transaction, parents before
children: SQLite's `0`/`1` become booleans, its times `timestamptz`, its JSON
text `json`, and a NUL (which Postgres cannot hold) is replaced as every write
replaces it. Each table's row count is compared before it commits; then the
configuration is written and Foreman uses Postgres from the next command on.

It refuses, and changes nothing, while an engine holds a project, when the
SQLite database is at another schema version, and when the Postgres database
already holds tables. A move that fails leaves the Postgres database empty
again, so it can be run again. The SQLite file is only read and is kept where
it was; Foreman no longer opens it (`--db` still can). `--from PATH` names
another file.

An install of a few hundred thousand rows moves in about a minute.

## Where the address is kept

`~/.config/foreman/database.toml` (`$XDG_CONFIG_HOME/foreman/` when that is
set): the database's `postgresql://` address, with the password of Foreman's
login, and whether it is Foreman's own container or an existing server. The
file is the operator's alone (`0600`, in a `0700` directory) and is never
written inside a repository: setup refuses a configuration directory inside the
repository it runs in. Nothing a repository tracks holds the address.

Every command that is not told another database uses it: `--db` and
`$FOREMAN_DATABASE_URL` still win, then `$FOREMAN_DB` (what a parent process
hands down), then this file, then a repository's own `.foreman.db`. In a task
worktree or sandbox under `.foreman/` the CLI refuses it, as it refuses the
repository's own database there, and a step's sandbox cannot read the
operator's home directory at all.

## Foreman's own container

`foreman db setup --container` needs Docker (rootless works) or Podman. It
starts `postgres:17-alpine`:

- **The data is in a named volume** (`foreman-postgres-<id>-data`), not in the
  container: restarting the container, removing it, or running it on a newer
  image of the same major version keeps the data.
- **No network.** Foreman reaches the server through a unix socket in its state
  directory (`~/.local/state/foreman/server/socket`, `$XDG_STATE_HOME` when
  set), which only the operator can open. No port is published.
- **Foreman connects as `foreman`**, which owns the database `foreman` (sorted by
  bytes, as the store needs) and is not a superuser. It may make roles, for a
  manager session's scoped login, and reaches only the roles it made. The
  superuser's password is in the state directory and is only used to set that
  login up.
- **It comes back by itself:** the container restarts with the container runtime
  (`--restart unless-stopped`), and a command that finds nothing listening on
  the socket starts it. For a rootless runtime to start at boot, the operator's
  user needs lingering (`loginctl enable-linger`).

```bash
foreman db start             # start it now
foreman db start --upgrade   # run it on the image Foreman names now, keeping the data
```

A new major version of Postgres does not open an older one's data by itself
(`pg_upgrade`): Foreman's image moves within one major version.

## An existing Postgres

Make a database and a role for Foreman on the server (as its administrator),
then give Foreman the address:

```sql
CREATE ROLE foreman LOGIN CREATEROLE PASSWORD '...';
CREATE DATABASE foreman OWNER foreman TEMPLATE template0
    ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C';
```

```bash
foreman db setup --existing
# The database's postgresql:// address (not shown): postgresql://foreman:...@db.example:5432/foreman
```

The address is read from standard input, never from an argument (`ps` shows a
command's arguments). Setup refuses, and says what to run, when:

- the role is a superuser: Foreman needs a role of its own that is not one;
- the role does not own the database;
- the database does not sort by bytes (`LC_COLLATE 'C'`);
- the server is older than Postgres 13.

A role without `CREATEROLE` is accepted with a note: a manager session then
gets no database. Before Postgres 16, a role with `CREATEROLE` may give itself
most of the server's predefined roles, and setup says so; Postgres 16 or later
keeps it to the roles it made.

Run again, `foreman db setup --existing` checks the configured database and
migrates it without asking for the address; `--address-again` reads a new one
(a changed password).
