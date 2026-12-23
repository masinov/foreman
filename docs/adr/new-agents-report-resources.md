# ADR-XXXX: An Agent Reports What It Made Outside The Repository, And An Owner Confirms It

- **Status:** accepted (the steward, Claude, 2026-12-23, under the owner's
  delegation; the points marked *developer* are FOR-367's)
- **Date:** 2026-12-23
- **Builds on:** ADR-0051 decision 9 (one registry of resources), ADR-0045
  section 2 (an agent's signals), ADR-0017 (what is changed at the terminal)

## Context

A resource says which task made it and how to remove it (FOR-366), but only
when a person records it. The agent that makes a database or a bucket is the
one that knows, and when its step ends nobody else does.

## Decision

1. **A signal, `resource`,** beside `finding` and `note`: `name`, `where`,
   `remove_how`, and optionally `secret_ref`, a reference and never the
   secret. It is read where every signal is, so each backend and a worker send
   the same one. A throwaway thing removed within the step is not reported.
2. **It is recorded in the one registry,** at the project, recorded only, made
   by the task, and marked as reported and not yet confirmed. It blocks
   neither the task nor the merge.
3. **An owner of the project confirms it,** at the terminal: `foreman resource
   confirm`. Correcting it (`resource change`) confirms it too, since the
   owner has then said what is right (*developer*); `resource remove` takes the
   record away. Until then it is not among what a step may use: naming it in
   `needs` is refused, and a worker's resource of that name keeps its meaning.
4. **Foreman never removes a resource itself.** It shows how; a person does it.
   Removing the record leaves the thing where it is.
5. **What is refused is kept as a refused signal,** with the reason and none of
   the report's values, and the step goes on: a malformed report, a name in use
   at the project, the server or a worker, or a secret written out. The check
   runs where the signal is read and again in the engine before the event is
   kept. It is the rule for `--remove-how`, so it cannot tell every secret; and
   the run's raw transcript keeps what the agent printed, as it always does.
6. **A repeat changes nothing.** A report is known by its task and what it says,
   whichever step sent it, in a table of its own (`agent_resource_reports`), so
   a resumed session does not bring back a record an owner corrected or
   removed.
7. **A task may report `max_filings_per_task` resources,** counted apart from
   its findings, tasks and notes (*developer*): a loop cannot flood the
   registry, and a full count of findings does not hide a database left behind.

## Alternatives

- *Record it as confirmed.* An agent could then name a resource that a
  project's workflow holds, and nobody would have read it.
- *Block the merge until it is confirmed.* The thing exists either way; the
  wait would stop work and make nothing safer.
- *A list beside the registry.* Two places to look; ADR-0051 has one.

## Consequences

- An agent that does not report leaves no trace: Foreman does not watch what a
  step does outside.
- Asking for approval before something is made in a shared system is not
  decided here; it is still to come (`docs/ROADMAP.md`, stage 4).
