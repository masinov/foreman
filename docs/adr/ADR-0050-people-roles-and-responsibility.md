# ADR-0050: People: Administrators, Owners And Members, And Who Is Responsible For A Task

- **Status:** accepted (2026-12-04). The owner accepted the roles, what each
  may do and who is responsible for a task on 2026-12-04
  (`docs/directions/the-manager-and-people.md`). Some points are Claude's and
  the owner has not been asked to rule on them: §3's existing records, §5's
  single machine and loopback cookie, and the list at the end of §2. They are
  marked.
- **Date:** 2026-12-04
- **Direction:** `docs/directions/the-manager-and-people.md`,
  `docs/directions/central-server-and-workers.md`
- **Builds on:** ADR-0013 (intake tokens), ADR-0014 (policy), ADR-0022 (the
  manager), ADR-0028 (acceptance is the permission to start work), ADR-0046
  (systems; its §11 asks this ADR who belongs to a system or a project),
  ADR-0047 (§3: Foreman's own sign-in; this ADR is "the people ADR" it leaves
  roles to)
- **Leaves to:** the worker protocol (ADR-0047 §4) for a worker's identity;
  the views (`docs/directions/the-views-as-one-system.md`) for the pages

## Context

Foreman has no people. Whoever runs the CLI or opens the dashboard is the
operator: the dashboard asks for nothing, and a record that names a person
(`tasks.created_by`, `paused_by`, a gate's `decided_by`, a waiver's
`approved_by`) holds the operating system's user name or the word `human`.
ADR-0047 §3 decided how a person signs in (an account with a login and an
Argon2 password, a one-time link, a session cookie, a device code for the CLI,
personal tokens) and that every record carries `actor` and `on_behalf_of`. It
left to this ADR who the people are and what each may do.

A first draft of this ADR had three levels and a table of thirteen rows. The
owner called it "a bizarre level of bureaucracy" (2026-12-04), and what follows
is the short form they accepted.

## Decision

### 1. A person

- **A person is a row of the server:** an id, a name to show, a login, the
  password's hash, whether they are an administrator, whether they are
  disabled, and when they were added and by whom. One server is one company
  (ADR-0047 §1), so a person exists once and belongs to projects.
- **A person is disabled, never deleted.** Records name them for good. A
  disabled person cannot sign in, and their sessions and tokens end.
- **A login is unique without regard to case.**
- **A client is not a person.** `tasks.reporter` stays free text from the
  system the task came from (owner, 2026-11-19).

### 2. Three roles

| Role | Scope | How a person gets it |
|---|---|---|
| **Administrator** | the whole server | the first is made when the server is set up; an administrator makes others |
| **Owner** | one project or system | they create it, or an owner or administrator makes them one |
| **Member** | one project | an owner or administrator adds them |

What each may do:

| | Member | Owner | Administrator |
|---|---|---|---|
| See the project | yes | yes | every project |
| File, change, accept, pause, cancel tasks | yes | yes | yes |
| Plan and run sprints, start and stop the engine | yes | yes | yes |
| Talk to the manager | yes | yes | yes |
| Approve the merge of a task they are responsible for | yes | yes | yes |
| Approve the merge of someone else's task | no | yes | yes |
| Add or remove people, change their role | no | yes | yes |
| Change settings (repository, workflows, policy, tokens) | no | yes | yes |
| Delete the project or system | no | yes | yes |
| Create a project or system | yes | yes | yes |
| Add, disable or reset an account; make an administrator | no | no | yes |

- **Anyone signed in can create a project or a system** and becomes its owner.
- **A project always has at least one owner, and the server at least one
  administrator who is not disabled.** The last one cannot leave, be demoted
  or be disabled.
- **Only a project's owners and members, and administrators, see it.** A
  person who is in no project sees none.
- **A system (ADR-0046) has owners and no members:** its projects carry the
  people.
- **There are no other roles,** no groups inside a project, and no setting
  that changes the table, until a need is shown.

Found building slice 2 (Claude's, 2026-12-04; the owner has not been asked to
rule on them):

- **A path about a project its reader is not in answers "not found",** the
  same as for a record that does not exist, so it says nothing about the
  project.
- **Tokens, notification channels and a project's own roles and workflows
  are settings,** an owner's to change. Pause, Stop, Resume and Block of
  every project at once, and the workspace's default roles and workflows,
  are an administrator's.
- **Until a task names its responsible person (build order, 5), only an owner
  or an administrator approves a merge.** A task that names nobody is its
  owners' (§3), and no task names anyone yet. Letting a task merge past a
  check (a waiver) is an owner's for good.
- **A project made at the server's terminal is the first administrator's,**
  until the CLI signs in (§5): `foreman init` has no person to make its owner.
- **A person who is a project's only owner cannot be disabled** until another
  is made an owner there.

### 3. Who is responsible for a task

- **A task's responsible is a named person of the project, or failing that
  the project's owners** (owner, 2026-12-04, revising the 2026-11-19 line that
  a task runs only with a responsible person). `tasks.responsible_id` is a
  person or nothing, and nothing means the owners.
- **Every accepted task runs.** Acceptance stays what it is (ADR-0028,
  ADR-0014); nothing waits for someone to take it.
- **Naming a person is optional.** It decides who gets the notices, and whose
  "own task" it is for the merge's approval in §2.
- **A person who files work is its responsible unless they say otherwise.**
  Work from another system (ADR-0013) has nobody named unless its token names
  a person of the project. Derived work (an agent's follow-up, a split, a fix
  task from a finding) takes the responsible of the task it came from.
- **An agent is never responsible.**
- **Existing records (Claude's, 2026-12-04).** When this lands, the first
  administrator is the owner of every project that exists, and a record that
  names `human` or an operating system user keeps that text: it is shown as
  written and is not rewritten into a person.

Found building slice 5 (Claude's, 2026-12-04; the owner has not been asked to
rule on them):

- **Only an owner names a person on a task that exists.** A member who could
  take a task could approve its merge, which is its responsible person's or
  an owner's (§2). A member gives up a task of their own, which leaves it to
  the owners; handing over between members is §6's. This replaces "only an
  owner or an administrator approves a merge" of §2's list: a member now
  approves the merge of a task that names them.
- **A member may name another person of the project when they file work.**
  The other person could have filed it themselves.
- **A fix task takes the responsible person of the tasks its findings were
  found in** when they name one person between them. Findings found in tasks
  of several people, or of nobody, leave it to the owners; a finding found in
  no task is the work of whoever accepts it.
- **What the manager proposes is filed by the person who confirms it,** who
  is its responsible person.
- **A task made at a terminal with no sign-in names nobody,** and so does
  every task that existed before.
- **A person who leaves a project or is disabled leaves their unfinished
  tasks with nobody named** (§6's rule, built here: without it a person
  outside the project would stay responsible). A finished task keeps the
  name. A token that named them names nobody.
- **A responsible person can sign in and is in the project:** an owner, a
  member, or an administrator.
- **Notices are not built here.** They are §6's.

### 4. Who acted, and for whom

ADR-0047 §3 decided the two fields. Their form:

- **`actor`** is one of `person:<id>`, `agent:<role>`, `worker:<id>`,
  `engine`, `token:<id>` (an intake or personal token).
- **`on_behalf_of`** is a person's id, or nothing. An agent's step acts on
  behalf of the task's responsible person, or of nobody when none is named.
  The manager acts on behalf of the person whose conversation it is.
- **An agent has no more rights than the person it acts for.**
- **A gate is decided by a person, signed in, themselves.** No agent, the
  manager included, records a decision under a person's name. A decision
  through a personal token is refused: a gate needs a session.
- **The columns that name a person today keep their names** (`created_by`,
  `paused_by`, `decided_by`, `approved_by`, `requested_by`) and hold the actor
  in the form above. What shows a name resolves a person's id to their login.

Found building slice 3 (Claude's, 2026-12-04; the owner has not been asked to
rule on them):

- **What a request says about who sent it is not recorded** when a person is
  signed in: the session names them. `requested_by` in a request's body is
  read only where nobody is signed in.
- **A token is shown as `api:<its name>`,** as it was before; the record
  holds `token:<id>`.
- **An audit event carries `on_behalf_of` in its payload,** beside `by`, and
  a proposal in a column. No agent's step names one yet: that needs the
  task's responsible person (build order, 5). The manager's proposals do.
- **Records written at the server's terminal hold the operating system
  user,** as before, until the CLI signs in (build order, 4).

### 5. The command line and the server's own machine

- **The CLI signs in** (the device code of ADR-0047 §3) and every command acts
  as that person. `foreman login`, `foreman logout`, `foreman whoami`.
- **Commands that work on the server itself need no sign-in:** `foreman db
  ...`, and `foreman user add|disable|reset`, which is the way back in when
  every administrator is locked out. They need the database's address, which
  only someone on the server's machine can read
  (`~/.config/foreman/database.toml`).
- **Over plain http on the server's own machine the cookie has no `__Host-`
  prefix (Claude's, 2026-12-04, found building slice 1).** A browser refuses
  the cookie of ADR-0047 §3 over http, and a dashboard opened as
  `http://localhost` (on the server, or through a port forward) has no HTTPS.
  There, and for no other host name, the same cookie is set as
  `foreman-session` without `Secure`.
- **A single machine signs in the same way (Claude's, 2026-12-04).** There is
  no "single user" mode: it would be a second path through every check.
- **Until the CLI signs in (build order, 4), a command run on the server's
  machine acts as before,** and the engine with it. The dashboard is behind
  sign-in from the first slice.

Found building slice 4 (Claude's, 2026-12-04; the owner has not been asked to
rule on them):

- **A command with no sign-in, on the server's own machine, still acts as the
  server.** It needs the database's address, and whoever can read that could
  write to the database anyway; refusing would stop the engine and every
  script an operator has. Signed in, a command is held to its person's role
  and records name them.
- **The command line now speaks the API when signed in (FOR-198, ADR-0047 §2).**
  When `credentials.toml` (from `foreman login`) or `FOREMAN_TOKEN` is present
  and no explicit database address (`--db`, `FOREMAN_DATABASE_URL`,
  `FOREMAN_DB`) is given, user-facing commands call `/api/v1` and need no
  database address. Server-local commands (`db`, `run`, `serve`, `dashboard`,
  `service`, `init`, `changelog`, `copies`, host-level resource mutations) and
  unsigned commands on the server's own machine continue to open the database
  directly. Host-level settings (ADR-0017) stay refused over HTTP.
- **Inside an agent's step the command line acts as nobody (FOR-320,
  2026-12-22).** Foreman marks the step's environment (`FOREMAN_AGENT_STEP`), and
  there every command but `resource hold`, `roles` and `workflows` is refused
  from any directory, signed in or not, unless it names a database on the
  step's own test server.
- **So does the test step, and not a command step (FOR-336, decided for the
  owner on 2026-12-23).** The test step of a task or a sprint runs code an agent
  wrote, so it carries the same mark. A workflow's command step does not: its
  command is the project's own and may run `foreman` on purpose. No database of
  the server Foreman runs on counts as a step's own, and a command under
  `.foreman/` that names a database never acts as the person signed in.
- **So does the `worktree_setup_command` (FOR-357, agreed by the owner on
  2026-12-23).** It runs the branch's install scripts and build hooks, so it
  carries the mark wherever Foreman prepares a tree. One that ran `foreman` on
  purpose is refused; that belongs in a command step.
- **So do the repository's git hooks, when Foreman's own git starts them
  (FOR-358, 2026-12-23).** With `core.hooksPath` naming a tracked folder they are
  the branch's code. They still run; a `foreman` command in one is refused.
  Hooks that a person's own git starts carry no mark.
- **The command line's sign-in is a person's own:** it may decide a gate. A
  token a person makes for a script may not, makes no other token and
  approves no device code.
- **Lifetimes:** a device code 10 minutes; the command line's sign-in 30 days
  from its last use, as a session; a script's token 90 days unless its person
  says otherwise, a year at most. Setting a password again ends the command
  line's sign-ins and leaves scripts' tokens; disabling a person ends both.

### 6. Decided on 2026-11-19 and built last

These stay as the owner decided them, and are looked at again when real use
shows the need (owner, 2026-12-04):

- **Handing over** is offered and accepted between members; an owner
  reassigns directly. A person who leaves a project or is disabled leaves
  their tasks with nobody named, which is the owners (§3).
- **A change to a task another person is responsible for is a request** to
  that person or an owner, shown as the proposal card of ADR-0022. **A change
  based on an out-of-date task is refused,** saying what changed and by whom.
- **Notices** go to the responsible person and always to owners, who see what
  is waiting, on whom and since when.
- **One manager conversation per person per project.** What the manager does
  lands in the project's shared activity, with the manager as `actor` and the
  person as `on_behalf_of`.

### 7. What is not decided here

- **An outside identity provider** (OpenID Connect): later, as another way to
  sign in to the same person (ADR-0047 §3).
- **Requiring a second person for a merge:** not until a team asks for it.
- **Gates at the boundaries beyond the merge** (shared or production
  resources, deploying): with resources and environments (roadmap stage 4).

## Build order

Each is a slice that leaves Foreman working.

1. **People and sign-in in the browser:** the `people` and `sessions` tables,
   Argon2, the one-time link that sets a password, sign-in and sign-out, the
   session cookie and the CSRF header, every dashboard route behind a session.
   `foreman user add|list|disable|reset`.
2. **Owner or member per project:** `project_members`, the checks of §2 in
   one place (the mutations layer, which the API, the CLI and the manager
   share), pages for people and members, creating a project in the dashboard.
3. **A name on every record:** `actor` and `on_behalf_of`.
4. **The CLI signs in:** the device code, `foreman login`, personal tokens.
5. **The responsible person on a task** (§3).
6. **§6**, each part when it is needed.

## Consequences

- Opening the dashboard needs an account.
- The operator of today becomes the first administrator and the owner of
  every project that exists.
- The mutations layer becomes the one place that knows who may do what; a
  route or a command that writes around it is a defect.
- The spec (`docs/specs/engine-design-v3.md`) describes a single operator. It
  is revised when slice 2 lands, and the difference is recorded in
  `docs/guide/conflicts-spec-design-code.md` until then.

## Amendment, 2027-01-02: what the manager may decide, and under whose name (FOR-419)

Section 4 says that an agent has no more rights than the person it acts for, that a gate is decided by a person, and
that no agent records a decision under a person's name. All three hold. What changes is that one agent may decide some
things ([the manager in charge](ADR-0067-manager-in-charge.md)):

- **An owner or an administrator may put the manager in charge of a project,** and it then decides alone what that
  decision names: the order, retries, agents' questions about how the work is done, findings, and starting the sprints
  it was given. Every other agent decides nothing, as before.
- **It decides under its own name.** The record holds `agent:manager`, with the person who put it in charge in
  `on_behalf_of`, the mandate and the reason. Nothing it decided names the person as the one who decided.
- **It approves no gate.** It may send work back from one, which passes nothing. Approving, and accepting what a check
  refused, stay with a person who is signed in.
- **It has no more rights than the person who gave the mandate.** When that person stops being an owner or an
  administrator, or is disabled, the mandate ends in the same transaction.
- **Giving, changing and ending a mandate** are for an owner of the project or an administrator, signed in themselves.
  The manager, an agent and a script's token are refused.
