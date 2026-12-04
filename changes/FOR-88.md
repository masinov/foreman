# One command sets up a server's database: Foreman's own Postgres in a container, or an existing one

- `foreman db setup --container` starts Foreman's own Postgres (Docker or Podman, `postgres:17-alpine`): its data in a named volume that a restart, a removed container and a newer image keep; no network, reached through a socket only the operator opens; Foreman connects as `foreman`, which owns its database and is no superuser.
- `foreman db setup --existing` reads a database's address from standard input, refuses a superuser, a database the role does not own, one that does not sort by bytes, or a server older than 13, and says what to run.
- Either way the database is migrated and its address kept in `~/.config/foreman/database.toml` (the operator's alone, never in a repository), which every command then uses; a task worktree refuses it. `foreman db start [--upgrade]` starts the container, and a command that finds it stopped starts it.
- `docs/guide/setting-up-the-database.md` describes both.
