# Running the server as services (systemd, Linux only)

The server is two kinds of long-running program: the dashboard (`foreman
dashboard`) and one engine per project (`foreman serve <project>`). Started by
hand and detached, they do not come back after a reboot or a crash.
`foreman service install` makes them systemd **user** services that do.

This is Linux only: systemd is Linux's. On another system the command says so
and writes nothing; start the two programs with what that system offers.
A worker on another machine is a different program with its own command,
`foreman worker install` (`docs/guide/workers.md`).

## What it writes

Into `~/.config/systemd/user` (`$XDG_CONFIG_HOME/systemd/user`):

| Unit | Runs |
|---|---|
| `foreman-dashboard.service` | `foreman dashboard [--host H] [--port N]` |
| `foreman-engine@.service` | a template: `foreman-engine@<project>.service` runs `foreman serve <project>` |

And, when it is missing, the server's environment file
`~/.config/foreman/server.env`, empty, mode `0600` (it will hold secrets).
An existing one is never touched.

Both units:

- run the `foreman` program of the install that wrote them (`--program`
  names another), in the directory the command was run in (`--working-dir`),
- are given the `PATH` of the person who ran the command, so `claude` and
  `codex` are found as in their shell (a user unit's own `PATH` lacks
  `~/.local/bin`); run the command again after one moves,
- read `server.env` (`EnvironmentFile=-…`: it may be missing),
- log to the journal (`journalctl --user -u <unit>`; the engine also keeps
  `.foreman/serve.log`),
- start again thirty seconds after any exit, a crash or a SIGKILL included;
  after ten starts in ten minutes systemd gives up and the dashboard says
  "no worker" with Restart,
- are not started again after exit status 78, a database whose schema is not
  this Foreman's (`foreman db migrate`, or upgrade Foreman),
- start at boot through `default.target` once lingering is on.

Each file starts with a line saying `foreman service install` wrote it.
A unit file of the same name without that line is left as it is, and the
command stops, unless `--force` is given.

## Installing

```bash
./venv/bin/foreman service install --print foreman      # see the units; nothing is written
./venv/bin/foreman service install foreman assay --host 0.0.0.0 --port 8080
```

The command checks that each project named is in the database and that its id
can name a unit as written (letters, digits, `_`, `.`, `:`, `-`). It writes the
files and prints the steps, for you to run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now foreman-dashboard.service foreman-engine@foreman.service foreman-engine@assay.service
loginctl enable-linger "$USER"     # start at boot, before you log in, and keep running after you log out
```

`--start` runs those steps itself and stops at the first that fails. When a
unit file that was already there changed, the steps also hold a
`systemctl --user try-restart` of the units, so running services read the new
file (a stopped one stays stopped).

No project named: the dashboard alone is enabled. A project added later:
`systemctl --user enable --now foreman-engine@<project>.service` (the template
is already there), or run the command again naming it.

## The environment file

`~/.config/foreman/server.env` is the server's environment: `KEY=VALUE` lines,
`#` comments, no `export` and no shell expansion (systemd's
`EnvironmentFile=` syntax). What goes there, for example:

- `FOREMAN_DATABASE_URL`, when the database is not the one `foreman db setup`
  wrote to `~/.config/foreman/database.toml` (that file is read anyway),
- `FOREMAN_DASHBOARD_ALLOWED_ORIGINS`, `FOREMAN_DASHBOARD_TRUSTED_HOSTS`,
- `FOREMAN_GATEWAY_ANTHROPIC_API_KEY`, a notification's `--secret-env`
  variable, a role's `env:NAME`.

After a change: `systemctl --user restart foreman-dashboard.service
'foreman-engine@*.service'`. `--env-file` names another file.

## Stopping

`systemctl --user stop foreman-engine@<project>.service` ends the running step
as `foreman engine shutdown` does. The unit's `KillMode=mixed` sends SIGTERM to
`foreman serve` alone; the engine ends its agents' process groups itself,
settles the run as `killed` with the task resumable at its step, gives back
the task's lease and the engine lock, and exits 0. A step on a remote worker
is closed, and the worker is told at its next renewal. After sixty seconds
(`TimeoutStopSec`) systemd kills what is left in the unit's control group.
`KillMode=control-group` was not chosen: it signals the agents at the same
moment as the engine, and the engine could read an agent's death as the step's
own failure before it heard its own signal.

`foreman engine shutdown` under the unit: the engine stops its step the same
way and exits 0, and systemd starts it again thirty seconds later, since ending
an engine holds nothing (ADR-0043). To keep an engine stopped, stop the unit;
to keep it from starting at boot, `systemctl --user disable` it. To hold the
work instead, `foreman pause <project>`.

## Checking on it

```bash
systemctl --user status foreman-dashboard.service 'foreman-engine@*.service'
journalctl --user -u foreman-engine@foreman.service -f
systemctl --user list-units 'foreman-*'
```

## Removing

```bash
systemctl --user disable --now foreman-dashboard.service foreman-engine@foreman.service
rm ~/.config/systemd/user/foreman-dashboard.service ~/.config/systemd/user/foreman-engine@.service
systemctl --user daemon-reload
```

## Units from before

Before this command, the repository shipped two unit templates in
`deploy/systemd/` that were installed by hand with `sed`. The engine's was named
`foreman-worker@<project>.service`, a name now used by remote workers. The
command names that file when it finds it in the unit directory. Disable its
instances (`systemctl --user disable --now foreman-worker@<project>.service`)
and remove it: two engines on one project contend for its lock.

## Not done

- System units (`/etc/systemd/system`, another user): user units only.
- Ordering after the database: Foreman's own Postgres container is started by
  the first command that needs it; an external database that comes up late
  makes the first starts fail and be retried.
- An `uninstall` command: the steps above.
