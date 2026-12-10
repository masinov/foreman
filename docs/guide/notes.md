# Notes: what one agent leaves for whoever works next

ADR-0053 decision 7 defines notes. This topic says how they work today: the
record, how one is written, what keeps a reported note in its place, and the
settings. Delivering notes to the steps they concern, and a person's
decisions on a note (keep it, keep it for other projects, turn it into a
fix, discard it), come in the next tasks. The survey behind the decision is
`docs/proposals/2026-12-08-memory-between-agents-survey.md`.

## What a note is, and what is not one

A note is one short sentence, written as "when ..., do ...", for whoever
works next: "When the lab-1 worker reboots, wait for its GPU before the
tests." Its text is 500 characters at most. It is about one of:

- the **project**;
- a **machine**: a worker (`worker`);
- a **resource** of the registry (`docs/guide/resources.md`);
- a **backend** (`claude_code`, `codex`).

What is not a note:

- knowledge about the code is written in the repository, in the task that
  learned it;
- a defect is a finding (`docs/guide/findings.md`);
- knowledge about the product or its domain belongs to the project's
  evidence base (`docs/directions/assay-and-foreman.md`), not to a note.

## The record

A note has a key of its own per project, `FOR-N3`, never given twice. It
records its text; what it is about (the worker, resource or backend, by id);
who wrote it (the run, its role and its task, or a person); its state; its
reasons; its project; and, for a note about a worker, a resource or a
backend, the other projects a person kept it for.

| State | Meaning |
|---|---|
| `reported` | an agent wrote it; no person has decided it |
| `kept` | a person keeps it (a person's own note is kept from the start) |
| `discarded` | a person discarded it |
| `reported_wrong` | a later agent said it is wrong: hidden, and waiting for a person |
| `ended` | its reason has passed |

Its **reasons** to stand: an open finding it is tied to, a date it ends, a
person keeping it. A note whose date has passed, or whose finding is fixed,
closed by hand or declined, has ended: that is worked out when it is read,
never written by the engine. What was written is not edited.

## Writing a note

- **An agent** writes one by a signal, when it judges whoever works next
  would want it; nothing requires one. It is `reported`:

      FOREMAN_SIGNAL: {"type": "note", "text": "When ..., do ...", "about": "worker", "until": "2026-12-31"}

  `about` is `project`, `worker` (the worker the step runs on), `backend`
  (the run's), `resource:<name>` (the project's resource, else the server's
  the project names, else the step's worker's), or `worker:<name>` /
  `backend:<name>`. `until` is optional: a date ends the note after that
  day (UTC), a time at that time.
- **A finding's signal may carry a note**: `"note": "until this is fixed,
  ..."`. It is about the project and tied to that finding, and ends when the
  finding is closed.
- **A person** writes one with `foreman note add` or
  `POST /api/v1/projects/<id>/notes`. It is kept from the start. `--for
  <project>` keeps a note about a worker, a resource or a backend for other
  projects; the person must be of each.
- **The engine writes none.** Only the two ways above write the table.

An agent's notes count with its findings and filed tasks against the task's
`max_filings_per_task`; a finding that carries a note counts as two, the
finding first. The same signal sent again (a resumed stream, a retried step)
writes nothing new.

## A note reported wrong

    FOREMAN_SIGNAL: {"type": "note_wrong", "note": "FOR-N3", "reason": "..."}

A later agent reports a note of its project (or one kept for it) wrong, with
why. The note is hidden from every step at once, and `foreman note list`
shows it first, as waiting for a person. Only a note that stands (reported
or kept) can be reported wrong.

## What contains a reported note

One function, `foreman/engine/step_notes.py`'s `notes_for_step`, answers
which notes a step may be shown, and nothing else reads notes for a step. Its
rules are part of the decision, not options:

- a note is shown only within its project, until a person keeps it for
  another (only a note about a worker, a resource or a backend can be);
- where the project's `note_acceptance` is `kept`, only kept notes are shown;
- a note discarded, reported wrong or ended is never shown.

The notes it returns are those about the step's project, its backend, the
worker that runs it and the resources it holds: kept ones first, then the
newest. A reported note is an agent's advice: it changes no gate's
requirements, and a role that ends in a decision is shown it only as what
the working role was told (ADR-0033).

## The settings

- `notes` (`false` by default): off, the signals `note` and `note_wrong`,
  and a finding that carries a note, are refused as a malformed signal is
  (`signal.invalid`, "notes are off"), nothing is written, and an agent's
  prompt is what it was, character for character. On, a role that may send
  `note` (its `[signals] allowed` names it, or it names none: the shipped
  developer and planner) is told, in its signals, what a note is for and what
  is not one. Notes are tried on one project first.
- `note_acceptance` (`reported` by default): `reported` shows an agent's note
  at once; `kept` shows only the notes a person kept.

## Commands

    foreman note add <project> --text "When ..., do ..." [--about KIND[:NAME]] [--until DATE] [--for PROJECT ...]
    foreman note list <project> [--state STATE ...] [--about KIND ...] [--json]
    foreman note show <note> [--project P] [--json]

`list` and `show` print the same document as `GET
/api/v1/projects/<id>/notes[/<note>]`: each note's state as it is now
(`state`), as recorded (`recorded_state`), its reasons, who wrote it, and,
when reported wrong, by which run and why. The dashboard shows no notes yet:
the views are drawn first (`docs/design/navigation-draft/`).
