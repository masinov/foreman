# The manager and people (roadmap stage 2)

- Date: owner decisions, 2026-11-19
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link.

Settled in discussion with the owner on 2026-11-19. Stage 2 of
`docs/ROADMAP.md` builds them, after an ADR.

- **Work is registered.** Everything done through Foreman is listed and
  auditable; no task or feature is developed without being listed. The
  record is kept whole where code enters `main` (only Foreman's merge moves
  it), not by limiting sessions.
- **Identity.** Foreman gets a simple identity system of its own, which a
  company-wide one can replace later. This supersedes the 2026-11-16 line
  "no login, user or role-of-person work until the owner asks".
- **The manager** is the project lead and the person's way of operating
  Foreman. It sees everything and investigates freely (scripts, queries,
  tests run against `main`). It acts directly when a person asks, recorded
  under that person's name; a plan of several tasks is shown before it is
  applied. It writes no code that goes into the product: code comes only
  from tasks. It can adjust how a task is done: per-task model and policy
  overrides, notes to the developer and reviewers, the workflow before the
  task starts, engine control. The FOR-42 write limit (ADR-0022 amendment)
  is revisited with it.
- **One manager conversation per person per project.** What it does lands in
  the project's shared activity. There is no conversation owned by no one.
- **Roles:** owner (at least one per project; controls everything in it) and
  member. A client is a task's reporter, not a user.
- **Two decisions per task:** who is responsible, and whether it is accepted
  (or declined, or changed in type and accepted). They are independent: a
  ticket can name its responsible person and still be declined by them. A
  task runs only when it is accepted and has a responsible person.
  - A member filing their own work: responsible and accepted at once.
  - A member may file work for others to pick up; they are its reporter.
  - An owner may assign anyone; the person is notified.
  - A task with nobody responsible: any member or owner decides; whoever
    accepts it becomes responsible, unless an owner names someone.
  - A task from an external system waits; a connector may name the
    responsible person when that person is in the project.
  - Derived work (an agent's follow-up, a split) inherits the responsible
    person of the work it came from.
  - A person's manager acts as that person, with their rights.
- **Handing over:** offered and accepted between members; an owner reassigns
  directly; a person who leaves the project hands back to the owners.
- **Notices** go to the responsible person and always to owners, who also
  see what is waiting, on whom and since when, and can act.
- **Conflicts:** a change to someone else's work is a request to its
  responsible person or an owner (the proposal card, used for this). A
  change based on an out-of-date task is refused, saying what changed and
  by whom. Code conflicts stay with the merge.
- **Permissions:** a worker's freedom depends on the machine and what it can
  reach. Gates sit at the boundaries (entering `main`, shared or production
  resources, deploying) as policies with defaults a project can change.
- **Deferred:** decisions sent back to a ticketing app (owner: "let's not try
  to close absolutely everything right now").

## 2026-12-04: the roles made simple, and who is responsible

- Date: owner, 2026-12-04, on the first draft of the people ADR
  (`docs/adr/ADR-0050-people-roles-and-responsibility.md`)

The first draft had three levels, a table of thirteen rows of what a member
and an owner may each do, and only a server administrator able to create a
project. The owner's words on it, in order:

> This is a bizarre level of bureaucracy to me tbh. Who can create projects
> then?

> "A task runs only when accepted and someone is responsible" but this doesn't
> have to be a person, correct?

> An administrator cannot manage the repos then? Cannot delete a project or a
> system?

What Claude proposed in answer (2026-12-04), and the owner accepted ("Good. I
agree. Proceed with the implementation."):

- **Three roles:** administrator (the whole server), owner (one project or
  system), member (one project).
- **Anyone signed in can create a project or a system** and becomes its owner.
- **A member does everything in a project except four things:** approving the
  merge of someone else's task, adding or removing people and changing their
  role, changing settings (repository, workflows, policy, tokens), and
  deleting the project or system. An owner does all of it.
- **An administrator does what an owner does, in every project and system,**
  and alone manages accounts (add, disable, reset; make an administrator).
- **Only a project's owners and members, and administrators, see it.**
- **A project always has an owner, and the server an administrator:** the last
  one cannot leave or be demoted.
- **A person is disabled, never deleted.** A client is still a task's
  reporter, not a user.
- **A task's responsible is a named person, or failing that the project's
  owners.** Every accepted task runs. This revises the 2026-11-19 line "A task
  runs only when it is accepted and has a responsible person": naming a person
  is optional, and decides who gets the notices and who approves the merge as
  their own.
- **An agent is never responsible.** It acts on behalf of whoever is, with no
  more rights than that person. A gate is decided by a signed-in person.
- **Every record names who acted** (a person, an agent, the engine) and on
  whose behalf.

Handing over, requests for a change to someone else's task, notices per person
and the manager conversation per person (2026-11-19) stay decided and are
built last, to be looked at again when real use shows the need.

## 2026-12-27: the manager is the steward

- Date: owner, 2026-12-27, on Claude's comparison of Foreman with Multica and
  Maestro, which had advised against agents that manage other agents

> "All the points you raised are very good additions. I also agree with what you want to leave out, although a core functionality or way we are using foreman is precisely using you as a manager/steward of the projects, which is what the manager tab should be for anyway."

**Claude, 2026-12-27.** What stays out is agents directing one another through
mentions in a chat. The manager in charge of a project is proposed in
[the manager as steward](../proposals/2026-12-27-the-manager-as-steward.md),
**not yet approved**. The points agreed on results are in
[what a passing result is worth](../proposals/2026-12-27-what-a-passing-result-is-worth.md).

The owner, the same day, on a drawing that gave the manager a page of its own:

> "You made another section for the manager? isn't it a side panel conversation? You consider appropriate giving it a standalone page? then what do we do with the side bar? A global manager may be a good idea but we can implement that later along the way if we consider it necessary. For now let's get the new stuff well designed and working first."

**Claude:** the page was dropped, and the manager drawn again as the side panel.

## 2027-01-02: the manager is put in charge, and what it may do

- Date: owner, 2027-01-02, on Claude's plan from
  [the proposal of 2026-12-27](../proposals/2026-12-27-the-manager-as-steward.md)

The plan had three steps (putting it in charge; waking up by itself; the side panel) and this table:

| | |
|---|---|
| **Decides alone** | The order of tasks and retries, agents' questions about how to do the work, which findings to accept, starting sprints within your goal, and merges your rules already allow |
| **Asks you** | Anything about what the product does or looks like, settings, people and access, deleting, going over the spending limit, or skipping a failed check |
| **Never** | Writes product code itself |

with "Foreman would enforce these limits itself, not just put them in the manager's instructions. New work outside
your goal would wait in the backlog for you." Asked whether to start the sprint "with the three steps and the limits",
the owner answered:

> "Yes please."

The manager comes before Resources, which reverses the order of 2026-12-27.

**Claude, 2027-01-02.** How the limits are held, which the owner has not been asked to rule on word by word:

- **One path: a proposal.** The manager goes on changing nothing itself (ADR-0022). Whoever put it in charge has said
  beforehand which proposals need no confirmation: one whose operations are all allowed is applied at once, under the
  manager's name. One that holds anything else waits for a person, whole.
- **Its goal is the sprints a person named.** Foreman cannot judge a sentence, but it can tell whether a task is in
  one of those sprints. Work is accepted only into them. Making a sprint, and taking work out of one, wait for a person.
- **What Foreman cannot judge is said, and can be read afterwards:** whether an agent's question is about how the
  work is done or about what the product does. The manager states which, and why, with each decision.
- **The last sprint is closed by a person.** The manager closes a sprint only to start the next one it was given.
- **An owner or an administrator** puts the manager in charge, and it never has more rights than they do.
