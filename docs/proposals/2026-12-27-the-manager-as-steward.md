# Proposal: the manager as steward

- **Status:** approved by the owner on 2027-01-02, with the limits as written in
  [the manager and people](../directions/the-manager-and-people.md), section 2027-01-02. Where the two differ, that
  section holds: it says how the limits are held, and that the last sprint is closed by a person.
- **Date:** 2026-12-27
- **Written by:** Claude, from the owner's words of the same day ([the manager and people](../directions/the-manager-and-people.md)).

## What the owner uses, and what the Manager is

The owner's way of using Foreman is to put Claude in charge of a project: it moves the work on, decides what does not
change the product, and reports. That happens in a terminal session. The Manager tab cannot do it.

| | The steward in a terminal | The Manager tab |
|---|---|---|
| Starts | when something happens in the project | only when somebody writes to it |
| Decides | within what the owner allowed, until a time | nothing: it proposes, a person confirms (ADR-0022) |
| Recorded as | the owner, by name | the manager, for the owner |
| Used | every day | never: no conversation and no proposal on record |

Two consequences today:

- **The record cannot tell the owner's decisions from the steward's.** All carry one name, although ADR-0050 says no
  agent records a decision under a person's name.
- **When the terminal session stops, stewardship stops,** and nothing says so. It happened on 2026-12-23.

## 1. A mandate

A person puts the manager in charge of a project with a record that says:

- the goal, and until when (a time, or "the sprint is finished");
- what it decides alone, and what it asks;
- how much may be spent in a day.

The person can change or end it at any moment, and it ends by itself. Without one the manager proposes, as now.

**Suggested default** (the owner's rules of December, written down):

- **Decides alone:** the order of tasks, retries and where they run; agents' questions about how the work is done;
  accepting or declining findings; starting a sprint within the goal; merges the project's own policy already lets
  through.
- **Asks:** what the product does, its scope and design; settings, workflows, people and access; deleting anything;
  spending over the limit; passing over a failed check.
- **Never:** writing product code. Code comes from tasks (owner, 2026-11-19).

The engine enforces the list, as it enforces the manager's commands today. It is not left to the prompt.

## 2. It acts under its own name

Each decision is recorded as the manager's, on behalf of the person, with the mandate and one sentence of why. A
decision that can be undone says how. A session in a terminal can take the same mandate, so both ways of working leave
one record.

This changes two decisions: ADR-0022 (a person confirms every proposal) while a mandate runs, and ADR-0050's rule
that an agent never decides a gate, only for what the mandate names. A person stays responsible.

## 3. It wakes when something happens

The engine starts a turn when a task blocks or asks, a merge lands, a sprint ends, CI fails, a worker stops answering
or a limit is nearly used, and otherwise after a set time.

- Events that come together make one turn. A turn never overlaps another.
- Its own decisions do not wake it, and the same event three times with no change goes to the person.
- Its cost is counted and shown.
- If it cannot run, the project says "Manager stopped", and the person is told.

## 4. The side panel

The manager stays the side panel it is, opened beside any page of the project (owner, 2026-12-27). While it is open it
takes the place of the page's own details column. Its first line says whether the manager is in charge and until when.
A mandate is agreed in the conversation, as a card, and what the manager decided is listed in its reports and in
Activity. It has no page of its own.

## Order

1. The mandate and decisions under the manager's name. Useful at once, also to a terminal session.
2. Waking on events, with its limits.
3. The side panel, with the second round of the design.

**Decided (owner, 2026-12-27):** one manager per project for now. One over several projects may come later, if it
proves necessary.

## Questions for the owner

Both were answered as suggested on 2027-01-02.

1. **Is the suggested default list right?** Suggested: yes, as above.
2. **May it accept its own proposals for new work into a sprint?** Suggested: only inside the goal. Anything else
   waits in the backlog.
