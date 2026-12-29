# Notes: what one agent leaves for whoever works next

ADR-0053 decision 7 defines notes. This topic says how they work today: the
record, how one is written, a person's decisions on a note (keep, keep for
other projects or all, turn into a fix, discard), how a note ends, how notes
reach the steps they concern (on the server and on a worker), what is
recorded in `step.given`, what keeps a reported note in its place, and the
settings. The survey behind the decision is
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
reasons; its project; the other projects (or all projects, `kept_for_all`) a
person kept a shared note for; and its decision history (`note_decisions`),
each entry recording who made it, what, why and when.

| State | Meaning |
|---|---|
| `reported` | an agent wrote it; no person has decided it |
| `kept` | a person keeps it (a person's own note is kept from the start) |
| `discarded` | a person discarded it, with a reason |
| `reported_wrong` | a later agent said it is wrong: hidden, and waiting for a person |
| `ended` | its reason has passed (its finding closed, or its date passed) |

Its **reasons** to stand: an open finding it is tied to, a date it ends, a
person keeping it. What was written is not edited.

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
  projects (the person must be of each); `--for all` or `--all` keeps it for
  every project (requires an administrator).
- **Keeping an answer as a note**: `foreman task answer <task> ... --keep-note
  <about>` (and `POST /api/v1/tasks/<id>/answer` with `keep_note`) answers
  the question and writes the answer as a kept note written by the person in
  one atomic transaction.
- **The engine writes none.** Only an agent's signal or a person writes a
  note.

An agent's notes count with its findings and filed tasks against the task's
`max_filings_per_task`; a finding that carries a note counts as two, the
finding first. The same signal sent again (a resumed stream, a retried step)
writes nothing new.

## A person's decisions

Only a person makes a note stand (ADR-0053 decision 7). Keeping, discarding
and turning a note into a fix need the authority a finding's decision needs
(ADR-0050): a member, owner or administrator of the note's project, acting as
a person (never an agent, the engine, a policy, the manager or a proposal).

- **Keep (`foreman note keep <note>` / `POST .../notes/<note>/keep`)**:
  keeps a `reported`, `reported_wrong` or already `kept` note. When the note
  is about a worker, a resource or a backend, `--for <project>` adds named
  projects (the person must be a member of each) and `--for all` / `--all`
  (`kept_for_all: true`) keeps it for every project on the server (requires
  an administrator). Keeping a note that was reported wrong restores it to
  `kept` and keeps the wrong report in its history.
- **Discard (`foreman note discard <note> --reason TEXT` / `POST .../notes/<note>/discard`)**:
  discards a `reported`, `kept` or `reported_wrong` note with a required
  reason.
- **Turn into a fix (`foreman note fix <note>` / `POST .../notes/<note>/fix`)**:
  files a finding from the note (ADR-0045; `--severity` defaults to `S3`,
  `--title` defaults to the note's text), ties the note to that finding, and
  keeps the note until the finding is closed. Refused if the note is already
  tied to a finding, reported wrong, discarded or ended.

Each decision appends an entry to `note_decisions` with who made it, when,
and its reason or details; `foreman note show` prints who wrote the note and
its full decision history.

## How a note ends

- **Tied to a finding**: when the finding is closed (declined, marked a
  duplicate of a closed finding, or its accepted fix task reaches `done` via
  the workflow runner or `foreman task done`), the code that closes findings
  marks every non-terminal note tied to that finding (and its duplicates)
  `ended` and records an `ended` entry in `note_decisions`. Reading a note
  also checks `finding_open` so notes whose finding closed under an older
  engine still read as `ended`.
- **With a date (`until`)**: a note with an end date stands before `ends_at`
  and reads as `ended` once `ends_at` has passed; it is excluded from steps
  and from `--to-decide`, and cannot be kept, discarded or turned into a fix.

## A note reported wrong

    FOREMAN_SIGNAL: {"type": "note_wrong", "note": "FOR-N3", "reason": "..."}

A later agent reports a note of its project (or one kept for it or for all)
wrong, with why. The note is hidden from every step at once, recorded in
`note_decisions`, and listed by `foreman note list <project> --to-decide`
(first, ahead of `reported` notes). A person then keeps it again with
`foreman note keep` or discards it with `foreman note discard --reason`. Only
a note that stands (reported or kept) can be reported wrong.

## What contains a reported note

One function, `foreman/engine/step_notes.py`'s `notes_for_step`, answers
which notes a step may be shown, and nothing else reads notes for a step. Its
rules are part of the decision, not options:

- a note is shown only within its project, until a person keeps it for
  another project or for all (only a note about a worker, a resource or a
  backend can be);
- where the project's `note_acceptance` is `kept`, only kept notes are shown;
- a note discarded, reported wrong or ended is never shown.

The notes it returns are those about the step's project, its backend, the
worker that runs it and the resources it holds: kept ones first, then the
newest, cut at `max_notes_per_step` (8 by default). A reported note is an
agent's advice: it changes no gate's requirements (no gate, route or merge
check reads notes), and a role that ends in a decision is shown it only as
what the working role was told (ADR-0033).

## How notes reach a step, and the record

- **On the server.** Right before an agent step's prompt is handed over
  (`foreman/engine/agent_step.py`, through `foreman/engine/step_notes.py`),
  the engine reads the step's held resources (`task_resource_holds`) and
  calls `notes_for_step` for the project, the role's backend and those
  resources. The server itself is not registered as a worker; a step on the
  server receives notes about its project, backend and held resources
  (including any held server-placed resource), while a worker enrolled on
  the server's machine gets its own machine notes when it claims a step.
- **On a worker.** When a worker claims the step
  (`POST /api/v1/worker/steps/<id>/acquire`), the server calls
  `notes_for_step` again with that worker's id so that machine's notes are
  included (and no other worker's) under the same kept-first ordering and
  `max_notes_per_step` cap. Server-only handover metadata is stripped before
  returning the step configuration to the worker. When this fails, the worker
  still gets its step, with the text the record already has and without its
  machine's notes, and the run records `engine.step_notes_failed` (`worker`,
  `step`, `error`).
- **Prompt formatting.** Each note is shown with its key (`FOR-N3`), what it
  is about, whether a person kept it or an agent reported it unconfirmed,
  who wrote it (role and task, or person), when, and its text. A working
  role receives the named section `notes` (`## Notes for this step`); a
  deciding role (`extract_decision = true`) receives the named section
  `notes_told_to_the_working_role` (`## Notes the working role was told`),
  framed explicitly as what the working role was told and never as guidance
  for the decision. With `notes` off, or when `notes_for_step` returns none,
  no section is added and the prompt is unchanged character for character.
- **On record.** The step's `step.given` fact in the ledger lists the notes
  part with `records: [{"kind": "note", "id": "<note id>"}, ...]` (and
  writes an updated `step.given` and updates `runs.prompt_text` when a
  worker's machine notes change what was handed over). `foreman note show`
  and `GET /api/v1/projects/<id>/notes/<note>` read the latest `step.given`
  per run from the ledger and report `given_to` (how many steps received the
  note and the last step), which survives pruning of runs and events.

## The settings

- `notes` (`false` by default): off, the signals `note` and `note_wrong`,
  and a finding that carries a note, are refused as a malformed signal is
  (`signal.invalid`, "notes are off"), nothing is written, no notes are
  delivered, and an agent's prompt is what it was, character for character.
  On, steps receive standing notes and a role that may send `note` (its
  `[signals] allowed` names it, or it names none: the shipped developer and
  planner) is told, in its signals, what a note is for and what is not one.
  Notes are tried on one project first.
- `note_acceptance` (`reported` by default): `reported` shows an agent's note
  at once; `kept` shows only the notes a person kept.
- `max_notes_per_step` (`8` by default, 0 to 100): at most how many notes
  one step is given, kept ones first, then the newest.

## Commands

    foreman note add <project> --text "When ..., do ..." [--about KIND[:NAME]] [--until DATE] [--for PROJECT|all ...] [--all] [--json]
    foreman note list <project> [--to-decide] [--state STATE ...] [--about KIND ...] [--json]
    foreman note show <note> [--project P] [--json]
    foreman note keep <note> [--project P] [--for PROJECT|all ...] [--all] [--json]
    foreman note discard <note> --reason TEXT [--project P] [--json]
    foreman note fix <note> [--project P] [--severity S1..S4] [--title TITLE] [--json]
    foreman task answer <task> (--option N | --text WORDS) --keep-note KIND[:NAME] [--note-text TEXT] [--until DATE] [--for PROJECT|all ...] [--all]

`list` and `show` print the same document as `GET
/api/v1/projects/<id>/notes[/<note>]`: each note's state as it is now
(`state`), as recorded (`recorded_state`), its reasons, who wrote it,
`kept_for` / `kept_for_all`, discard and end details, `given_to` (how many
steps it was given to and the last step), and (on `show`) its decision
`history`. The API's list also says whether the reader may decide
(`can_decide`), and a note about a worker's resource names the worker
(`about.worker_name`).

## In the dashboard

- **The tab Notes of the project's Settings**
  (`/dashboard/projects/<id>/settings/notes`; the old address
  `/dashboard/projects/<id>/notes` leads there, with its `?note=<key>`) lists the
  project's notes: To decide (reported wrong, then reported) with Keep, Make a fix
  and Discard, then Kept with Discard (the notes about its machines too, which each machine's page has as well), then, behind a line that opens, what was
  discarded or has ended. Each says what it is about, who wrote it and in which
  task, its reason (a finding, a date, who keeps it) and how many steps it was given
  to. At the right are the project's settings for notes. The list's filter, its first row, shows the notes about
  one kind of thing, and Write a note is on the tabs' line. Who may not decide sees
  no action.
- **A worker's page and a resource's page** have the notes about it, with the
  same actions (`docs/guide/resources.md`).
- **What waits is counted**: one line of Needs you for each project ("N notes to
  decide", kind `decide_notes`), which leads to the tab, and the tab's white count
  (`notes_to_decide` of `GET /workspace`). The bar's count on Backlog
  (`backlog_needs_you`) does not include notes. A note whose date passed or whose
  finding closed has ended and is not counted.
- A note that is tied to a finding has no Make a fix: its finding is that. The
  text of a note is not edited: discard it and write another.
