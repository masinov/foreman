# ADR-0067: A person puts the manager in charge, and Foreman holds it to what they allowed

- Status: accepted
- Date: 2027-01-02
- Decided by: the owner, 2027-01-02 (what it decides alone, what it asks, what it never does:
  [the manager and people](../directions/the-manager-and-people.md)); how the limits are held is Claude's, in the same
  place and below, and the owner has not been asked to rule on it word by word
- Amends: [ADR-0022](ADR-0022-manager-proposes-person-confirms.md) (a person confirms every proposal),
  [ADR-0050](ADR-0050-people-roles-and-responsibility.md) section 4 (what an agent may decide)

## Context

The manager proposes and a person confirms (ADR-0022). A project left alone overnight therefore stops at the first
question an agent asks, and at the end of each sprint. The owner wants to put the manager in charge of a project for a
goal, and named what it then decides alone. The limits have to hold whatever the manager was told or came to believe:
a prompt is not a limit.

## Decision

### 1. The mandate is a record

A mandate (`mandates`, migration 88) holds the project, the goal in the person's words, the sprints it covers, until
when (a time, or when the work of those sprints is finished), how many dollars the project may spend in a day, who gave
it and when, who changed it last, and how it ended, by whom and why. A project has one running at most, which an index
holds. An owner of the project or an administrator gives it, changes it and ends it (`Mutations.give_mandate`,
`change_mandate`, `end_mandate`). The manager, an agent and a script's token are refused, whoever they act for.

It rests on the person who **gave** it. Another owner may change it or end it; the rights that count stay the giver's.

### 2. One path: a proposal

The manager changes nothing itself, in charge or not. It proposes, as before, and the proposal is then **settled**
(`Proposals.settle`): applied at once under the manager's name if every operation is allowed, or left for a person,
whole, with the operation that made it wait and why (`proposals.waits_json`). The command that proposed prints which.

Settling is one transaction. It holds the mandate's row, ends a mandate that is over, judges each operation on the
state the earlier ones of the proposal leave, and applies it. Ending or changing the mandate takes the same row, so the
two come one after the other: once it has ended, nothing is applied under it.

### 3. Two tables, and a kind in neither waits

`foreman/manager/alone.py` has every kind of operation in one of two tables: `ALONE`, with the rule that says what of it
still waits, or `ASKS`, with the reason. A test goes through the vocabulary and fails for a kind in neither. At run time
such a kind waits.

| Alone | What of it still waits |
|---|---|
| `edit_task` | any field but the priority and what it waits for; a task of a sprint it does not cover |
| `block_task`, `unblock_task`, `send_back` | a task of a sprint it does not cover |
| `unblock_task`, `send_back`, `answer_question` | a block that stands for a check that failed, since lifting it passes the check over and the owner's table asks for that: the task's commits on the default branch before the merge, files outside the role's scope, commits nobody could check, a finding of a cut-off step's checks; also a block with no record of why |
| `answer_question` | a question about what the product does; a task of a sprint it does not cover |
| `accept_findings`, `decline_findings` | nothing |
| `plan_tasks` | anything but a task made of accepted findings, from the backlog, into a covered sprint |
| `file_task` | filing it as accepted. Under a mandate it is filed for a person to accept, whatever the project's triage setting |
| `activate_sprint` | a sprint it does not cover, or one that is not planned |
| `finish_sprint` | a sprint with work left; one that is not followed, in the same proposal, by the start of the next covered one. The last one is a person's |

Everything else asks. What a manager session is refused (settings, people, workflows, waivers, tokens, deleting) has no
operation, and stays refused.

**The kinds of block are a closed list as well.** `RETRIED_KINDS` names the blocks the manager lifts alone: what stopped
the task is tried again and every check is made again. Any other kind waits, and a test fails for a kind nobody has
decided. The block's record does not tell leaked commits from a wrong branch or working copy (both are of the kind
`branch`), so both wait: the second needs a person's hands anyway. A Block that waited for a step to end, which the
manager may ask for, does not take the place of such a block: the engine's record and reason stay, with the Block's
reason added.

**What Foreman cannot judge is stated and kept.** Whether a question is about how the work is done or about the product
is the manager's word, in the operation, and can be read afterwards.

### 4. Its own name

What is applied under a mandate is recorded as `agent:manager`, on behalf of the person who gave it
(`proposals.on_behalf_of`, `mandate_id`), with the mandate and the sentence of why:

- each operation is a row of `mandate_decisions` (what, why, for whom, the task, its step and its commit);
- every event written meanwhile has `mandate_id`, `proposal_id`, `on_behalf_of` and `mandate_why`. The store adds
  them where an event is saved (`mandate_mark`), so that a change made through several modules cannot forget one;
- a fact it establishes has the level `agent_said`, never `person_said`.

Activity lists one row for each operation, as the manager's, and leaves out the records the operation left. A task's
timeline has the decision as an entry of its own, and what came of it names the manager.

### 5. No more rights than the person

Before anything is settled, and in the transaction that takes away a role, an administrator's right or an account, the
mandate of a person who may no longer give one is ended. It says why.

### 6. The day's limit

The day's spending is what the project's runs and the manager's turns have cost since midnight on the server's clock. At
the limit no step of a task or of a sprint starts until the next day, until a person raises the limit, or until the
mandate ends. A step under way finishes, and the task keeps its place. The project says so wherever it says what it is
doing, and a person is told once for each day and limit. The limit is the mandate's: without one there is none.

The manager's own turns go on at the limit, and count. A person has to be able to talk to it, and it starts no step.

**What a turn cost** is read from the program's own total (`manager_turn_costs`). The total of a conversation that is
resumed grows from its start, so a turn costs what it grew by. A turn that was cut short tells no total, and its cost is
counted with the next one's. Of a conversation that began before costs were recorded, the first total says nothing about
one turn and counts as nothing.

### 7. Going round in circles

The third answer, unblock or send-back of one task at one step waits for a person when the task's branch has no new
commit since the first of the last two. Commits that only bring the branch up to date with the default branch are not
the task's. Decisions under an earlier mandate count.

### 8. From a terminal

`foreman manager shell <project>` starts a shell marked `FOREMAN_MANAGER_SESSION`. A `claude` started in it is refused
all but reading and proposing, and its proposals are settled and recorded as the dashboard's manager's are. On the
server it works on the database; from another machine it goes through the API with the person's sign-in and a header
that names the session (`X-Foreman-Manager-Session`), and the server then refuses every other change.

This changes one rule: a manager's session never used the person's sign-in. A turn of the dashboard's chat still does
not. A marked terminal does, to read and to propose, since without it nothing could reach the server.

The mark is an environment variable, and whoever has the terminal can take it off. It holds an agent to its role; it
does not protect against the person whose terminal it is, who could confirm the proposals anyway.

Any member of the project can start one, as any member can talk to the manager in the dashboard. What it then decides is
the manager's on record, for the person who gave the mandate. Whose terminal it was is not on the record.

### 9. Who settles what the dashboard's chat proposes

A turn of the chat has a database login of its own that may not change a project (ADR-0022, amendments). The server therefore settles what the
turn proposes, while the turn runs, and the command that proposed waits for the verdict, so the manager reads it in the
same turn.

## Consequences

- A new kind of operation needs a decision before its tests pass: alone, with a rule, or asked, with a reason.
- A decision the manager gets wrong is undone by a person the way a person's own would be. There is no "undo all".
- What a `claude` in a terminal costs is not known to Foreman and is not in the day's spending. The project's runs are.
- Nothing wakes the manager yet: it decides in a turn a person starts, or in a terminal. Waking it, and the side panel,
  are later tasks of the same sprint.
- A copy of the database starts nobody: `foreman manager shell` is refused on one.
