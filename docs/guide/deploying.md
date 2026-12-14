# Deploying Foreman: one server, and a worker on another machine

The one path from an empty Linux server to a task whose agents' steps run on a
worker on another machine (Linux or Windows). Each step links the topic that
has the whole of it; this page keeps to what is done, in order.

Every name and address below is a placeholder:

| Placeholder | Stands for |
|---|---|
| `foreman.example.org` | the name people and workers reach the server at |
| `/srv/foreman/foreman` | the server's checkout of Foreman |
| `/srv/foreman/shop` | the server's clone of the project's repository |
| `shop` | the project's id (`foreman init` prints it) |
| `ada` | the first administrator's login |
| `build-01` | the worker's name |
| `<Foreman's repository>` | where you clone Foreman from |

## What the machines need

- **The server:** Linux, Python 3.12 or newer, `git`, Docker (rootless works)
  or Podman for Foreman's own Postgres (or an existing Postgres 13 or newer),
  `npm` to build the dashboard, a TLS proxy for people and workers on a
  network, and the harness (Claude Code) for the steps it runs itself. It is
  the only machine that holds the database, the model key and the forge
  credential.
- **The worker:** Linux or Windows, Python 3.12 or newer, `git`, Claude Code,
  and on Linux `bubblewrap` and `socat` for sandboxed steps. It needs no
  database, no model key and no forge credential, and it connects out to the
  server: nothing connects in to it.

## 1. Install Foreman on the server

As the user the server will run as (one user owns the database's address,
the services and the checkouts):

```bash
git clone <Foreman's repository> /srv/foreman/foreman
cd /srv/foreman/foreman
python3 -m venv venv
./venv/bin/pip install -e . --no-build-isolation
./venv/bin/foreman --version
```

The commands below are run from this checkout as `./venv/bin/foreman`.
`docs/MANUAL.md` §2 has the backend prerequisites.

## 2. The database

```bash
./venv/bin/foreman db setup --container     # Foreman's own Postgres, in a container
# or
./venv/bin/foreman db setup --existing      # a Postgres you run; its address on standard input
```

The address is kept in `~/.config/foreman/database.toml`, outside every
repository, and every later command uses it. Setup ends by checking the
programs the server's own steps need; `./venv/bin/foreman worker setup`
installs what is missing. With the container, turn lingering on so it starts
at boot (`loginctl enable-linger "$USER"`, also needed for the services in
step 5).

Whole topic: `docs/guide/setting-up-the-database.md` (an existing server's
role and database, what setup refuses, moving an install from SQLite).

## 3. The first administrator

```bash
export FOREMAN_DASHBOARD_URL=https://foreman.example.org
./venv/bin/foreman user add ada --name "Ada" --administrator
```

It prints a one-time link, `https://foreman.example.org/dashboard/set-password/<secret>`,
good for 72 hours. Keep it until the dashboard is reachable (step 5), open it
and choose a password. `--dashboard-url` names the address instead of the
variable.

Whole topic: `docs/guide/signing-in.md` (more people, a project's members,
`foreman login` for the command line, tokens for scripts).

## 4. The project

Clone the project's repository on the server and register it:

```bash
git clone <the project's repository> /srv/foreman/shop
./venv/bin/foreman init /srv/foreman/shop --name "Shop" --spec docs/spec.md
./venv/bin/foreman projects
```

`init` prints the project's id (`shop` here). Only the server talks to the
forge: to push the default branch after each merge, with the server's own
forge credential,

```bash
./venv/bin/foreman config shop --set merge_push_remote=origin
```

`docs/MANUAL.md` §3 (quickstart) and §16 (project settings) have the rest.

## 5. The dashboard and the engine, as services

The dashboard is also the address workers talk to: the worker protocol is
served by it, under `/api/v1/worker/`.

```bash
./venv/bin/foreman service install shop --host 0.0.0.0 --port 8080 --print   # look first
./venv/bin/foreman service install shop --host 0.0.0.0 --port 8080 --start
```

This writes and starts `foreman-dashboard.service` and
`foreman-engine@shop.service` as systemd user services that come back after a
crash and at boot. The first start of the dashboard builds its pages with
`npm`. Settings the services need (the model key's variable, for example) go
in `~/.config/foreman/server.env`.

**Put a TLS proxy in front.** A browser keeps the sign-in cookie only over
HTTPS, and a worker's credentials travel on every call. The proxy serves
`https://foreman.example.org`, forwards to port 8080 and passes the `Host`
header on; let the firewall open 443, not 8080. Bind the dashboard to a
network address (`--host 0.0.0.0`, or the machine's private address), not to
`localhost`: a dashboard bound to loopback answers only to loopback names and
refuses requests that carry `foreman.example.org`. Off loopback, the manager
chat is off unless `foreman dashboard --allow-remote-manager`.

**Or, on a VPN or a private network, name the address instead.** Where people
reach the server at a private IP address or a local name and no public
certificate can be had, `FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS=<that address>` in
`~/.config/foreman/server.env` (or `foreman dashboard --plain-http-host`)
lets them sign in over plain http there, with nothing installed on their
computers. Passwords and session cookies then travel unencrypted on that
network; `docs/guide/signing-in.md` "The browser" has the rest.

Now open the link from step 3.

Whole topics: `docs/guide/running-the-server-as-services.md` (the units, the
environment file, stopping, logs) and `docs/MANUAL.md` §17 "Access and
exposure".

## 6. The model key stays on the server

```bash
./venv/bin/foreman gateway set-key anthropic     # the key is typed unseen, or piped in
./venv/bin/foreman gateway status
```

A worker's agents then reach the model through the server, and the worker's
machine holds no key. Without a key on the server, a worker's harness uses
whatever sign-in its own machine has. Whole topic: `docs/guide/workers.md`,
"The model gateway".

## 7. A worker on another machine

On the server, make the worker. The token is shown once and good for an hour:

```bash
./venv/bin/foreman worker add build-01 --project shop
```

`--label` names what the machine offers (`windows`, `gpu`); a project that
asks for labels gets only workers that have them.

### On a Linux worker

```bash
git clone <Foreman's repository> ~/foreman
cd ~/foreman
python3 -m venv venv
./venv/bin/pip install -e .
./venv/bin/foreman worker enrol --server https://foreman.example.org --token <the token>
./venv/bin/foreman worker run
```

`enrol` keeps the worker's credential in `~/.config/foreman/worker.toml`,
checks the machine (`git`, Claude Code, `bubblewrap`, `socat`) and offers to
install what is missing. To start it at login, and keep it at the server's
commit of Foreman:

```bash
./venv/bin/foreman worker install --self-update
```

It prints the `systemctl --user enable --now` line to run.

### On a Windows worker

In PowerShell or `cmd`:

```bat
git clone <Foreman's repository> %USERPROFILE%\foreman
cd %USERPROFILE%\foreman
python -m venv venv
venv\Scripts\pip install -e .
venv\Scripts\foreman worker enrol --server https://foreman.example.org --token <the token>
venv\Scripts\foreman worker run
```

`foreman worker setup` installs Git for Windows with `winget`; Claude Code is
installed by hand. A Windows worker has no sandbox, so a step that must be
sandboxed (a review) runs on the server instead:

```bash
./venv/bin/foreman config shop --set sandboxed_steps_run_on=engine     # on the server
```

`venv\Scripts\foreman worker install` starts it at login and adds the
**Ctrl+Alt+F12** key that stops it.

Back on the server, `./venv/bin/foreman worker list` shows `build-01` and when
it was last seen.

Whole topic: `docs/guide/workers.md` (every worker command, stopping a worker
at its machine, Windows, self-update, what is not built yet).

## 8. Send the project's steps to the worker

```bash
./venv/bin/foreman config shop --set steps_run_on=worker
./venv/bin/foreman config shop --set worker_labels=windows        # only if the project needs a label
./venv/bin/foreman config shop --set tests_run_on=worker          # only if the tests need the worker's machine
```

## 9. A first task

In the dashboard (signed in as `ada`), or at the server's terminal:

```bash
./venv/bin/foreman sprint add shop --title "First sprint" --goal "A task run by a worker"
./venv/bin/foreman sprint activate <the sprint's id>
./venv/bin/foreman task add shop --title "Add a health check" --type feature \
    --criteria "GET /health answers 200; its test passes"
./venv/bin/foreman watch shop
```

The engine (`foreman-engine@shop.service`) takes the task, sends its develop
step to `build-01`, and the worker's terminal and `foreman worker list` show
the step it runs. The task's page shows the agent's work as it happens.

## When a step does not start

Look first at `./venv/bin/foreman worker list` on the server (each worker,
when it was last seen, the step it runs), the task's activity in the
dashboard or `./venv/bin/foreman task show <task>`, and the worker's own
terminal or journal (`journalctl --user -u foreman-worker.service`).

- **The dashboard says "no worker", with Restart.** That is the project's
  engine (`foreman serve`), not a remote worker: it is not running. Check it
  with `systemctl --user status foreman-engine@shop.service` and its journal.
  While its starts fail (the database is down, say) systemd tries again every
  minute, without limit; a database whose schema is
  not this Foreman's stops it for good (`./venv/bin/foreman db migrate`).
- **The task's activity says it is waiting for a worker** (after 15 seconds).
  No running worker can take the step:
  - no worker runs: start `foreman worker run` on the worker's machine;
  - the worker lacks a label the project asks for (`worker_labels`), or was
    made with `--project` for other projects: compare `foreman worker list`
    with `./venv/bin/foreman config shop`;
  - the task's later steps go only to the worker its earlier steps ran on.
    When that worker is gone for good, `foreman worker revoke <name>` lets the
    next step go to another;
  - the worker was stopped at its machine (`foreman worker stop`): its last
    seen time stops moving, and `foreman worker status` there says so.
    `foreman worker resume` lets it take steps again.
- **`enrol` fails.** The token is good for one hour and once ("not known,
  was used already or has expired"): make a new one with `foreman worker add`
  under another name (a name stays taken, also once its worker is revoked).
  "could not be reached" is the address, the proxy or the firewall;
  "does not answer to the requested host name" is a dashboard bound to
  `localhost` behind a proxy (step 5).
- **`foreman worker run` says the machine is not enrolled,** or its
  credential is refused after `foreman worker revoke`: add it again under
  another name and enrol it with the new token.
- **A review step fails on a Windows worker before any agent runs,** or on a
  Linux worker without `bubblewrap` and `socat`: it must be sandboxed.
  On Linux, `foreman worker setup` installs them. On Windows, set
  `sandboxed_steps_run_on=engine` (step 7), or, with the project's and the
  machine owner's consent, `sandboxed_steps_run_on=worker_unsandboxed` and
  `foreman worker allow-unsandboxed` on the worker.
- **The agent starts but reaches no model.** Check `foreman gateway status`
  on the server. Without a key there, the worker's own Claude Code sign-in is
  used. Codex is not relayed: a Codex step uses the worker's own sign-in.
- **A step is lost** ("stopped answering while it ran this step"). The
  worker's link dropped or its machine slept; the step is sent again up to
  `max_infra_retries` times (3). One that stays lost blocks the task with
  `workflow.step_lost`, and `foreman task unblock <task>` runs that step
  again. On an unreliable link give the project a longer lease:
  `foreman config shop --set worker_step_lease_seconds=900`.
- **A program or variable the step needs is missing on the worker.** A step
  gets a short list of the machine's variables: name the others with
  `foreman worker pass-env NAME...` and restart `foreman worker run`. A
  project's `worktree_setup_command` does not run on a worker.
- **The tests cannot reach their database.** A step's test database is on the
  server; a worker cannot reach it. Keep `tests_run_on=engine` for such a
  project.
- **A worker stays on old code.** `--self-update` updates only between steps,
  only a git checkout with no changes to tracked files, and only to a commit
  on the checkout's branch. It follows the server's running commit: restart
  the server's services after pulling its checkout. `foreman worker list`
  shows the last outcome.
- **The worker says it lacks a program** at start: `foreman worker setup
  --check` lists what is missing; Claude Code is named with where to get it.

## Not covered yet

ADR-0047 also asks the deployment guide for a dedicated service user, backups
with point-in-time recovery and the Postgres container's major-version
upgrades. Foreman's container moves only within one Postgres major version
(`foreman db start --upgrade`); the rest is not written yet.
