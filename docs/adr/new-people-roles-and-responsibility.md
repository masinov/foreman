# ADR-XXXX: People: Server Administrators, Project Owners And Members, And A Responsible Person Per Task

- **Status:** proposed (2026-12-04). The owner's decisions of 2026-11-19 and
  2026-12-03 are cited where they are used; the rest is Claude's design, and
  the points marked **Open** wait for the owner.
- **Date:** 2026-12-04
- **Direction:** `docs/directions/the-manager-and-people.md`,
  `docs/directions/central-server-and-workers.md`
- **Builds on:** ADR-0013 (intake tokens), ADR-0014 (policy), ADR-0021 (the
  backlog), ADR-0022 (the manager), ADR-0028 (acceptance is the permission to
  start work), ADR-0043 (pauses and blocks), ADR-0045 (findings), ADR-0046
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
left to this ADR who the people are to a project and what each may do.

The owner settled the outline on 2026-11-19
(`docs/directions/the-manager-and-people.md`): roles are owner and member, with
at least one owner per project; a client is a task's reporter, not a user; a
task has a responsible person and, separately, is accepted or not, and runs
only with both; handing over; notices to the responsible person and always to
owners; a change to someone else's work is a request; one manager conversation
per person per project; a person's manager acts as that person.

## Decision

### 1. A person

- **A person is a row of the server:** an id, a name to show, a login, the
  password's hash, whether they are disabled, and when they were added and by
  whom (ADR-0047 §3). One server is one company (ADR-0047 §1), so a person
  exists once and belongs to projects.
- **A person is never deleted.** Records name them for good. A person who
  leaves is disabled: they cannot sign in, their sessions and tokens end, and
  what they were responsible for is handed back (§6).
- **A login is unique without regard to case** and is what records show.
- **A client is not a person.** `tasks.reporter` stays free text from the
  system the task came from (owner, 2026-11-19: "A client is a task's
  reporter, not a user").

### 2. Three levels, two roles each side of the project

| Level | Who | What only they do |
|---|---|---|
| Server | **administrator** (a flag on the person) | add, disable and reset people; make another person an administrator; register a project and name its first owner; enrol and revoke workers; read the machine's settings |
| System (ADR-0046) | **the system's owner** (one person named on it) | decide its capabilities and rules (ADR-0046 §8) |
| Project | **owner**, **member** | below |

- **The first administrator is made when the server is set up** (ADR-0047
  §3). There is always at least one who is not disabled: the last one cannot be
  disabled or have the flag removed.
- **An administrator is not an owner of every project.** They can make
  themselves one, and that is recorded like any other change of membership.
- **A project has at least one owner** (owner, 2026-11-19). The last owner
  cannot leave or be made a member.

What a project's people may do:

| | Member | Owner |
|---|---|---|
| Read everything in the project (tasks, runs, transcripts, findings, activity) | yes | yes |
| File work; accept or decline work that has nobody responsible | yes | yes |
| Change, pause, block, cancel, answer a question of a task they are responsible for | yes | yes |
| The same for a task someone else is responsible for | as a request (§7) | yes |
| Decide a gate of a task they are responsible for | yes | yes |
| Decide a gate of another's task; waive a merge | no | yes |
| Plan a sprint, start and finish it, order the backlog | yes | yes |
| Decide a finding (ADR-0045) | on their own task's | yes |
| Assign a responsible person; reassign directly | no | yes |
| Add and remove members, change roles | no | yes |
| Project settings, roles and workflows, policy, tokens, notification destinations | no | yes |
| Start, stop and steer the engine | yes | yes |
| Talk to the manager | yes, as themselves | yes, as themselves |

- **Open (1): who sees a project.** Proposed: only its members and owners,
  and the server's administrators. A person who is in no project sees none.
  The other choice is that everyone on the server reads every project and
  membership only governs who may act.

### 3. Responsible and accepted

Two decisions per task, independent of each other (owner, 2026-11-19):

- **Accepted** is what it is today (ADR-0028): a task leaves `triage` when a
  person accepts it, or by the project's triage policy (ADR-0014).
- **Responsible** is new: `tasks.responsible_id`, a person of the project, or
  nobody.
- **A task runs only when it is accepted and has a responsible person.** The
  engine's selection skips a task without one, and the task says so where it
  is listed ("waiting for someone to take it").

How a task gets its responsible person (owner, 2026-11-19, in the direction's
order):

1. A member files their own work: responsible and accepted at once.
2. A member files work for others to pick up (`--for-anyone`, or a named
   person): they are its reporter-in-Foreman (`created_by`), not responsible.
3. An owner may name anyone in the project; that person is told (§8).
4. Nobody responsible: any member or owner who accepts it becomes responsible,
   unless an owner names someone.
5. Work from another system (intake, ADR-0013) waits in triage with nobody
   responsible. A token may carry a default responsible person, who must be in
   the project; otherwise rule 4 applies.
6. Derived work (an agent's filed follow-up, a split, a fix task from a
   finding) takes the responsible person of the task it came from.
7. A ticket may name its responsible person and still be declined by them:
   declining does not need the reporter's consent.

- **Automatic acceptance does not make anyone responsible.** A policy that
  accepts a chore by itself (ADR-0014) leaves it waiting for a person unless
  rule 1, 5 or 6 named one.
- **Open (2): tasks that exist when this lands.** Proposed: every task and
  every old record that names `human` or an operating system user is given to
  the first administrator, as the person they are, with the old text kept
  beside it.

### 4. Who acted, and for whom

ADR-0047 §3 decided the two fields. Their form:

- **`actor`** is one of `person:<id>`, `agent:<role>` (with the run it is in),
  `worker:<id>`, `engine`, `token:<id>` (an intake or personal token).
- **`on_behalf_of`** is a person's id, or nothing. An agent's step acts on
  behalf of the task's responsible person. The manager acts on behalf of the
  person whose conversation it is (owner, 2026-11-19: "A person's manager acts
  as that person, with their rights").
- **Rights are the intersection:** what the person may do, what the role's
  allowed actions are, and the task the run belongs to (ADR-0047 §3).
- **A gate is decided by a person, signed in, themselves.** No agent, the
  manager included, records a decision under a person's name (ADR-0047 §3). An
  approval through a personal token is refused: a gate needs a session.
- **The columns that name a person today keep their names** (`created_by`,
  `paused_by`, `decided_by`, `approved_by`, `requested_by`) and hold the actor
  in the form above; `on_behalf_of` is added beside each, and to `events`.
  What shows a name resolves a person's id to their login.

### 5. The command line and the server's own machine

- **The CLI signs in** (the device code of ADR-0047 §3) and every command acts
  as that person, with their rights. `foreman login`, `foreman logout`,
  `foreman whoami`.
- **Commands that work on the server itself need no sign-in and are not a
  person's:** `foreman db ...`, `foreman user add --administrator` and
  `foreman user reset` (the way back in when every administrator is locked
  out). They need the database's address, which only the server's operator can
  read (`~/.config/foreman/database.toml`), and they record `actor` as
  `operator:<operating system user>`.
- **Open (3): a single machine.** Proposed: the same sign-in, with no
  exception. Setting up a server makes the first administrator and signs the
  CLI in as them, so a person alone on one machine types a password once in
  the browser and never for the CLI. The other choice is a "single user" mode
  with no sign-in at all, which would be a second path through every check.

### 6. Handing over

- **Between members it is offered and accepted** (owner, 2026-11-19). An
  offer names the task and the person; until it is accepted the giver stays
  responsible, and they can withdraw it.
- **An owner reassigns directly;** both people are told.
- **A person who leaves a project, or is disabled, hands back to the owners:**
  their tasks have nobody responsible, are listed for the owners as such, and
  do not run until someone takes them. A task that is running finishes its
  step and stops there (ADR-0043's pause, with the reason).

### 7. A change to someone else's work, and a change that is out of date

- **A change to a task another person is responsible for is a request** to
  that person or an owner (owner, 2026-11-19), shown as the proposal card
  ADR-0022 built for the manager's proposals: what would change, by whom, and
  Confirm or Decline. An owner's change is applied directly.
- **A change based on an out-of-date task is refused.** Each task carries a
  revision number that every change to its definition raises. A change names
  the revision it was made against; when that is not the current one it is
  refused, saying what changed since and by whom, and nothing is applied.
  The pages and the CLI send the revision they showed.
- **Code conflicts stay with the merge** (ADR-0026).

### 8. Notices

- **A person has their own destinations** (the kinds a project has today), and
  chooses which notices reach them there. The dashboard always shows them.
- **What is sent to whom:** a task's gate, question, block, finished or failed
  state goes to its responsible person; an assignment, an offer and a request
  go to the person they name; everything a project sends today goes to its
  owners (owner, 2026-11-19: "always to owners").
- **Owners see what is waiting, on whom and since when,** and can act on it:
  one list per project of gates, questions, requests, offers and tasks with
  nobody responsible. The workspace page shows a person their own, across
  projects.
- **A project's own destinations stay** (a team channel), set by owners.

### 9. The manager

- **One conversation per person per project** (owner, 2026-11-19).
  `meta_sessions` gains the person; a conversation owned by no one cannot be
  made. Conversations that exist when this lands go with Open (2).
- **What the manager does lands in the project's shared activity,** with the
  manager as `actor` and the person as `on_behalf_of`.
- **A member's manager can do what a member can.** Asked for more, it files
  the request of §7 and says so.

### 10. What is not decided here

- **An outside identity provider** (OpenID Connect): later, as another way to
  sign in to the same person (ADR-0047 §3).
- **Groups or teams** inside a project: there are two roles and no more until
  a need is shown.
- **Gates at the boundaries beyond the merge** (shared or production
  resources, deploying): with resources and environments (roadmap stage 4).
- **Decisions sent back to a ticketing application:** deferred (owner,
  2026-11-19).
- **A system's membership** beyond its one owner: a system's projects carry
  the people.

## Build order

Each is a slice that leaves Foreman working, on the Postgres store.

1. **People and sign-in in the browser:** the `people` and `sessions` tables,
   Argon2, the first administrator at setup, the one-time link, sign-in and
   sign-out pages, the session cookie and the CSRF header, every API route
   behind a session. `foreman user add|disable|reset`.
2. **Membership and the checks:** `project_members`, the table of §2 enforced
   in one place (the mutations layer, which the API, the CLI and the manager
   already share), administrators' pages for people and members.
3. **`actor` and `on_behalf_of` on every record,** the old values carried
   over as Open (2) decides.
4. **The CLI signs in:** the device code, `foreman login`, personal tokens.
5. **Responsible:** `tasks.responsible_id`, the rules of §3 in filing, intake
   and derived work, the engine's selection, and the lists that show who.
6. **Handing over, requests and the revision check** (§6, §7).
7. **Notices per person, and the waiting list** (§8).
8. **The manager per person** (§9).

## Consequences

- Nothing in Foreman is anonymous any more: opening the dashboard needs an
  account, and a record names a person or what acted for them.
- The operator of today becomes the first administrator and the first owner
  of every project that exists.
- A task can be accepted and still not run, for want of a responsible person.
  That is one more thing a list must say plainly.
- The mutations layer becomes the one place that knows who may do what; a
  route or a command that writes around it is a defect.
- The spec (`docs/specs/engine-design-v3.md`) describes a single operator. It
  is revised when slice 2 lands, and the difference is recorded in
  `docs/guide/conflicts-spec-design-code.md` until then.
