# Signing in: people, passwords and sessions

Every dashboard route needs a signed-in person (ADR-0050, ADR-0047 §3). The
accounts are Foreman's own: no outside provider and no mail server.

## The first administrator

On the machine the server runs on:

    foreman user add ada --name "Ada Lovelace" --administrator

It prints a link, `<dashboard address>/dashboard/set-password/<secret>`. Open
it, choose a password (at least 10 characters), and you are signed in. The
link works once and for 72 hours; it is printed and not stored.

The address in the link is `--dashboard-url`, else `$FOREMAN_DASHBOARD_URL`,
else `http://localhost:8080`. Set the variable on a server people reach under
another name.

## The commands

`foreman user` works on the server's own machine and needs no sign-in: it
needs the database's address (`~/.config/foreman/database.toml`), which only
someone on that machine can read. It is the way back in when every
administrator is locked out.

| Command | What it does |
|---|---|
| `foreman user add <login> [--name N] [--administrator]` | adds a person and prints their link |
| `foreman user list [--json]` | everyone, with administrator, disabled, or no password yet |
| `foreman user reset <login>` | ends their sessions and prints a new link; the old password works until the link is used |
| `foreman user disable <login>` | they cannot sign in and their sessions end; records keep their name |
| `foreman user enable <login>` | they sign in again with the password they had |
| `foreman user administrator <login> [--remove]` | makes them an administrator, or stops them being one |

A person is disabled, never deleted. The last administrator who can sign in
cannot be disabled or stop being one.

An administrator does the same in the dashboard (Workspace, People)
and from the API (`GET|POST /api/v1/people`,
`POST /api/v1/people/{id}/reset-password|disable|enable|administrator`).

## A project's people

A person sees the projects they are in, and an administrator sees every one.
Three roles (ADR-0050 §2):

| | Member | Owner | Administrator |
|---|---|---|---|
| See the project, work on tasks and sprints, start and stop the engine, talk to the manager | yes | yes | every project |
| Approve the merge of a task they are responsible for | yes | yes | yes |
| Approve the merge of someone else's task, or let a task merge past a check | no | yes | yes |
| Name the person responsible for a task that exists | no (only give up their own) | yes | yes |
| Add or remove people, change their role | no | yes | yes |
| Change settings, roles and workflows, tokens and notification channels | no | yes | yes |
| Change the workspace's default roles and workflows | no | no | yes |
| Pause, Stop, Resume or Block every project at once | no | no | yes |
| Manage accounts | no | no | yes |

- **Whoever creates a project owns it.** Anyone signed in can create one in
  the dashboard. A project made at the server's terminal (`foreman init`) is
  the first administrator's, and the projects that existed before anyone could
  sign in became theirs when they were added.
- **An owner manages the project's people** in the project's settings
  (People), by login. On the server's machine, with no sign-in:

| Command | What it does |
|---|---|
| `foreman member list <project> [--json]` | the project's owners and members |
| `foreman member add <project> <login> [--owner]` | adds a person, as a member unless `--owner` |
| `foreman member role <project> <login> owner\|member` | changes what they are |
| `foreman member remove <project> <login>` | takes them out of the project |

- **A project keeps an owner.** Its only owner cannot be made a member,
  removed, or disabled, until another person is an owner there.
- **A project a person is not in does not exist for them:** its pages and
  its API paths answer "not found".
- **What is refused says who may do it,** with HTTP 403 and the code
  `not_permitted`.
- **A command at a terminal that is signed in is held to its person's role.**
  With no sign-in, a command on the server's machine is not checked: whoever
  can read the database's address acts as the server ("The command line"
  below).

## Who is responsible for a task

A task names one person of its project as responsible, or nobody, and nobody
means the project's owners (ADR-0050 §3). Every accepted task runs either
way: the name decides whose task it is when its merge is approved.

- **Whoever files a task is its responsible person,** unless they name
  another person of the project or nobody. In the API that is `responsible`
  in the body of `POST /projects/{id}/backlog` and `POST /sprints/{id}/tasks`:
  a login or an id, `null` for nobody, left out for the person filing.
- **A task filed with no sign-in names nobody:** a command at the server's
  terminal, and every task that existed before.
- **Work another system files names nobody,** unless its token names a person
  of the project (`foreman token create <project> --name NAME --responsible
  LOGIN`, or Responsible person in the dashboard's New token form).
- **Work that comes from a task is that task's person's:** an agent's
  follow-up, and a fix task whose findings were found in that person's tasks.
  A fix task for findings from several people's tasks is the owners'.
- **A member approves the merge of a task that names them.** Anyone else's,
  and a task that names nobody, is approved by an owner or an administrator.
- **An owner names anyone of the project on a task that exists;** a member
  only gives up their own. The task's page has the control, and:

| Command | What it does |
|---|---|
| `foreman task responsible <task> <login>` | names that person |
| `foreman task responsible <task> --nobody` | names nobody: the owners |
| `foreman task add ... --responsible LOGIN` or `--no-responsible` | names them when the task is made (`foreman backlog add` too) |

- **A person who is taken out of the project, or disabled, leaves their
  unfinished tasks with nobody named.** Finished tasks keep the name.
- **An agent's step acts on behalf of the task's responsible person:** what
  it files and reports records them as `on_behalf_of`.

## The command line

    foreman login [--server https://foreman.example] [--name "my laptop"]

prints an address and a short code. Open the address in a browser where you
are signed in, check the code is the one in your terminal, and approve. The
command line then holds a token of yours and every command acts as you: what
you may do is your role's, and records name you.

| Command | What it does |
|---|---|
| `foreman login` | signs the command line in with a code you approve in the browser (valid 10 minutes) |
| `foreman whoami` | who the command line is signed in as, and on which server |
| `foreman logout` | ends the sign-in on the server and removes it from this machine |

- **The server's address** is `--server`, else `$FOREMAN_DASHBOARD_URL`, else
  `http://localhost:8080`.
- **The sign-in is kept in** `~/.config/foreman/credentials.toml` (mode
  `0600`; `$XDG_CONFIG_HOME/foreman/` when that is set). It lasts 30 days
  from its last use, and ends at `foreman logout`, when you revoke it in the
  dashboard (Workspace settings, Your tokens), when your password is set
  again, and when you are disabled.
- **With no sign-in, a command on the server's own machine acts as the
  server,** as it always did: nothing is checked and records name the
  operating system user. Whoever can read the database's address
  (`~/.config/foreman/database.toml`) could write to the database anyway.
  `foreman db ...` and the engine (`foreman run`, `foreman serve`) never need
  a sign-in, and `foreman user add` works without one there, so that the first
  administrator can be added.
- **Commands speak the server's API when signed in (FOR-198).** Once you run
  `foreman login`, user-facing commands (`projects`, `project`, `config`,
  `sprint`, `backlog`, `task`, `approve`, `deny`, `waive-merge`,
  `revoke-waiver`, `pause`, `resume`, `block`, `unblock`, `status`, `board`,
  `watch`, `cost`, `history`, `transcript`, `outcomes`, `finding`, `note`,
  `proposal`, `engine status|retry|shutdown|run-task`, `worktree`, `token`,
  `member`, `user`, `notify`, `role`, `workflow`, `worker list|add|revoke`,
  `resource list|show`, `gateway status|usage`) talk to the server over HTTP
  (`docs/MANUAL.md`, "Where a command runs", lists every command)
  and need no database address. Scripts can also pass `FOREMAN_TOKEN` and
  `FOREMAN_SERVER` (or `FOREMAN_DASHBOARD_URL`) in the environment.
- **Direct database mode stays for the server's machine.** Passing `--db` (or
  setting `FOREMAN_DATABASE_URL` / `FOREMAN_DB`), running server-only commands
  (`foreman db ...`, `run`, `serve`, `dashboard`, `service install`, `init`,
  `changelog`, `copies`, `worker change`, changes to resources), or running on the
  server without signing in opens Postgres directly. Host-level settings
  (ADR-0017) remain refused over the API.
- **An agent's worktree under `.foreman/` or a manager session never acts as
  you,** whatever sign-in file it can read on the machine, with `--db` too: a
  command you give there yourself with `--db` acts as the server. One thing is
  done with your sign-in: in a terminal you marked as the manager's session
  (`foreman manager shell`), commands reach the server with it, to read and to
  propose. The server refuses them anything else, and records what they propose
  as the manager's ([the manager in charge](the-manager-in-charge.md)). Nor does a
  command that an agent's step, the project's tests, the
  `worktree_setup_command` or a git hook started by Foreman's own git (at a
  worktree's creation, a commit, a merge, a push) starts from any other directory:
  Foreman marks all four (`FOREMAN_AGENT_STEP`), and the command line
  refuses a person's commands there. A workflow's command step is not marked:
  its command is the project's own. Nor are the hooks your own git starts.

## Tokens for scripts

A script calls the API as a person, with a token that person makes in the
dashboard (Workspace settings, Your tokens):

    curl -H "Authorization: Bearer fmp_..." https://foreman.example/api/v1/projects

- **A token is shown once** and kept as a hash. It lasts 90 days unless you
  say otherwise, a year at most, and you can revoke it at any time.
- **It acts as you** in every project you are in, and records name you.
- **It decides no gate:** approving or denying a plan or a merge, letting a
  task merge past a check and settling a sprint's order are done by a person
  who is signed in. It also makes no other token and approves no sign-in of
  a command line.
- **It is not a project's token:** intake still takes the project's own
  (`foreman token create`), which opens nothing else.
- Your tokens end when you are disabled.

The API: `GET|POST /api/v1/session/tokens`,
`POST /api/v1/session/tokens/{id}/revoke`; for the command line,
`POST /api/v1/auth/device`, `POST /api/v1/auth/device/token`,
`GET /api/v1/auth/device/codes/{code}` and `.../approve|deny`.

## Who a record names

What a person does in the dashboard is recorded under their account, whatever
the request says about itself (ADR-0050 §4):

| Who acted | What the record holds | What is shown |
|---|---|---|
| a signed-in person | `person:<id>` | their login |
| an agent | `agent:<role>` | the same |
| the engine | `engine` | the same |
| another system, through a project's token | `token:<id>` | `api:<the token's name>` |
| a command at a terminal that is signed in (`foreman login`) | `person:<id>` | their login |
| a command at the server's terminal with no sign-in | the operating system user | the same |

- **A login can change and the record stays right:** it holds the id, and
  the dashboard and `foreman ... --json` show the login.
- **The manager proposes on behalf of the person whose message it answers.**
  The proposal holds that person's id (`on_behalf_of`), and confirming it is
  the act of whoever confirms. What the manager applies itself, while a person
  has put it in charge, is the manager's act on behalf of that person.
- **Records from before people signed in keep their text** (`human`, an
  operating system user).

## What the server keeps

- **A password** as an Argon2id hash.
- **A session** as the SHA-256 of the cookie's value. It lasts 30 days from
  its last use and ends at sign-out, at a password reset, and when the person
  is disabled.
- **A link** as the SHA-256 of its secret. A new link ends the one before.
- **Wrong passwords** per login: after 10 in a row, sign-in for that login
  waits 15 minutes. Sign-in never says whether a login exists.

The three tables (`people`, `sessions`, `password_links`) are not readable
by an agent session's database login and are left out of a review's copy of
the database.

## The browser

The browser holds one cookie, `__Host-foreman-session`: `HttpOnly`, `Secure`,
`SameSite=Lax`. Three things follow.

- **A browser keeps it only over HTTPS.** A server that people reach over a
  network either has a TLS proxy in front (`foreman dashboard` says so when it
  binds to anything but loopback), and the proxy must pass the `Host` header
  on, or names the addresses where plain http signs in (next).
- **Plain http works at `localhost` and at the addresses the server names.** A
  dashboard opened over plain http gets the same cookie under the name
  `foreman-session`, without the prefix and without `Secure`, because a
  browser refuses a `__Host-` cookie over http. That is so at
  `http://localhost` or `http://127.0.0.1` (on the server, or through an SSH or
  editor port forward), checked in Chrome on both (2026-12-04), and at each
  address named with `foreman dashboard --plain-http-host` (ADR
  `docs/adr/new-plain-http-sign-in.md`). The plain cookie is neither set nor
  read over HTTPS or for any other host name.
- **Naming an address drops HTTPS there, nothing else.** For a team on a VPN
  or a private network, reaching the server at its private IP address or a
  local name, where no public certificate can be had:

      foreman dashboard --host 0.0.0.0 --plain-http-host 10.20.30.40 --plain-http-host foreman.lan

  or, for the service, a line in `~/.config/foreman/server.env`:

      FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS=10.20.30.40,foreman.lan

  Name the host name or address people type, without a port; the flag wins
  over the variable. Passwords and session cookies then cross the network
  unencrypted at those addresses, which the dashboard prints when it starts:
  name only addresses on a network that is itself encrypted (the VPN) or
  trusted. HTTPS keeps working beside it, with the `Secure` cookie, for
  whoever comes through a TLS proxy.
- **A request that changes something carries `X-Foreman-Csrf`.** The
  dashboard sends it; a page on another origin cannot.

## What is not behind sign-in

- **Intake** (`POST /api/v1/projects/{id}/intake`) takes a project API token
  (`foreman token create`), as before. That token opens nothing else.
- **A command on the server's machine with no sign-in** acts as the server,
  and the engine with it (see "The command line" above).

## What went away

The shared dashboard token: `foreman dashboard --token`, `--token-file`,
`--allow-insecure-network`, `FOREMAN_DASHBOARD_TOKEN`, `X-Foreman-Token` on
dashboard routes and `?token=` on the event stream. A script that called the
API with it uses a token of its person now ("Tokens for scripts" above).
