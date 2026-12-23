# ADR-XXXX: A Definition That Cannot Be Used Holds The Project, Not The Engine Or Its Tasks

- Status: accepted
- Date: 2026-12-23
- Amends: ADR-0024 (what happens to a stored definition that stops loading)

## Context

A role or workflow is checked when it is saved, and its stored text is parsed
again at every load. It can stop being usable in between: a newer Foreman checks
more, or no longer ships a workflow that a rule names. Two things followed. A
text that did not load ended the resident engine, and its unit started it again
without limit (FOR-F179). A workflow that a rule or a task named and that was
gone blocked every matching task in turn, each needing an unblock (FOR-F125).

## Decision

1. **The project is held.** Before a task starts, the engine checks every role
   and workflow in force for the project, and every workflow named by the
   project, its rules, its active sprint and that sprint's To do tasks. While
   one cannot be used, nothing starts for the project. Tasks keep their status:
   the fault is in none of them, and none needs an unblock afterwards. A task
   the engine is running goes on with the definitions it has; one that waits to
   be resumed is held like the others, whatever workflow it started with. That
   includes one that gave its place back to wait for a resource, the project's
   merge above all: it stays at that step and goes on from it afterwards.
2. **It is a result, not an error.** The pass ends with the stop reason
   `unusable_definitions`; the resident engine stays up and looks again.
3. **It is said once.** One attention notice names each definition and why. The
   project's record keeps what was told, so a restart does not repeat it. The
   status command and the board say it for as long as it lasts, computed from
   the stored texts and not from a flag somebody must clear.
4. **A broken definition can be read and corrected.** The surfaces that show and
   save definitions read the set with its broken texts beside it. A save is
   refused for what it breaks, not for what was broken before it.

## Consequences

- One broken definition stops the whole project, tasks that would not use it
  included. That is chosen: one message to act on, over some tasks that run and
  others that fail for the same reason.
- A workspace's broken role holds every project that has no version of its own.
- Names in the backlog and in planned sprints are not checked until their sprint
  is active, so they hold nothing up before then.

## Alternatives

- Block each task that needs the definition, as FOR-F179 proposed. Refused: it
  is the many unblocks that FOR-F125 reports.
- Fall back to the layer below. Refused: work would run with a role nobody chose.
