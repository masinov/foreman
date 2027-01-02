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
  names another), in the checkout that program is in, or your home directory
  when it is in none (`--working-dir` names another),
- are given a fixed `PATH`: the program's own directory, `~/.local/bin`
  (where `claude` usually is; a user unit's own `PATH` lacks it), then
  `/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`,
- read `server.env` (`EnvironmentFile=-…`: it may be missing),
- log to the journal (`journalctl --user -u <unit>`; the engine also keeps
  `.foreman/serve.log`),
- start again sixty seconds after any exit, a crash or a SIGKILL included,
  for as long as it takes: there is no start limit (see "During an outage"),
- are not started again after exit status 78, a database whose schema is not
  this Foreman's (`foreman db migrate`, or upgrade Foreman) or, for an engine,
  one that is a copy,
- start at boot through `default.target` once lingering is on.

### What the text is made from

The unit text is made from what you ask for and from nothing else of the shell
you run the command in, so running it again from another directory, or with
another `PATH`, writes the same files:

| In the unit | Taken from |
|---|---|
| the program (`ExecStart=`) | the `foreman` beside the Python that runs the command, or `--program` |
| the working directory | the checkout that program is in (the first directory above it with `.git`, `AGENTS.md` or `.foreman`), else your home; or `--working-dir`. Never the current directory |
| `PATH` | the program's directory, `%h/.local/bin` (systemd puts your home for `%h`) and the system's directories. Never your shell's `PATH` |
| the dashboard's bind | `--host`, `--port`; without them the dashboard's own default |
| the environment file | `~/.config/foreman/server.env`, or `--env-file` |

A program somewhere else (`codex` or `npm` under a Node version manager, say) is
not found by a service with that `PATH`. The command says so when it finds
`claude`, `codex` or `npm` in your shell in a directory the units' `PATH` does not
hold. Put a `PATH=` line with that directory in `server.env`: it replaces the
units' `PATH`.

`--host` and `--port` are not remembered: running the command again without
them writes a dashboard unit with the default bind.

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

`--start` runs those steps itself and stops at the first that fails.
`enable --now` starts a unit that is not running and leaves a running one as
it is.

## Installing again

Running the command again (after an upgrade, to change the bind, to add a
project) never restarts a running unit by itself: restarting an engine ends
its running step. When a unit file that was already there changed, the command
writes it, asks systemd which units are running, and names each one that
still runs the old text with the command that restarts it, for when you
choose:

```
Still running the text they were started with, and not restarted (...). When you choose:
  systemctl --user restart foreman-dashboard.service
  systemctl --user restart foreman-engine@foreman.service
```

When the template changed, that is every running engine, the ones you did not
name too. Without `--start`, run `systemctl --user daemon-reload` first. A unit
that is not running reads the new file at its next start. A restart of an
engine ends its step as a stop does (see "Stopping"); the task resumes at that
step.

`--restart` does it for you: it runs the steps as `--start` does and then
`systemctl --user try-restart` on exactly those units. With nothing changed it
restarts nothing.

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
- `FOREMAN_GATEWAY_ANTHROPIC_API_KEY`, the token a project's `ci_token_env`
  names, a notification's `--secret-env` variable, a role's `env:NAME`.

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
way and exits 0, and systemd starts it again sixty seconds later, since ending
an engine holds nothing (ADR-0043). To keep an engine stopped, stop the unit;
to keep it from starting at boot, `systemctl --user disable` it. To hold the
work instead, `foreman pause <project>`.

## During an outage

A user unit cannot be ordered after the system's Postgres, so after a boot the
first starts may fail; so do they while the database is down, and while
another engine holds the project's lock (an engine killed hard holds it for up
to two minutes). The program exits with an error, and systemd starts it again
sixty seconds later, with no limit on how many times
(`StartLimitIntervalSec=0`): a unit never ends in `start-limit-hit`, and
nothing needs `systemctl --user reset-failed`. When the database is back, each
unit is running within a minute. A fault that does not pass (a wrong database
address) starts the program once a minute until it is fixed or the unit is
stopped.

To see it:

```bash
systemctl --user status foreman-engine@foreman.service    # "activating (auto-restart)" between starts
systemctl --user show -p NRestarts -p ActiveState foreman-engine@foreman.service
journalctl --user -u foreman-engine@foreman.service -n 50  # the error each start ended with
```

Meanwhile the dashboard, if it runs, says "no worker" with Restart for the
project. The delay is fixed: systemd's growing delay (`RestartSteps=`) needs
systemd 254 and counts a clean `foreman engine shutdown` as well.

The one exit that is not retried is status 78: the unit is left `failed` until
its cause is gone and a `systemctl --user start`. The journal says which it is:

- a schema this Foreman refuses: run `foreman db migrate`, or upgrade Foreman,
- for an engine, a database that is a copy (a review's, or a preview's), where
  neither helps: name the live one, as `FOREMAN_DATABASE_URL` in `server.env`
  or, when that has none, with `foreman db setup`.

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
  makes the first starts fail and be retried, for as long as it takes.
- An `uninstall` command: the steps above.
