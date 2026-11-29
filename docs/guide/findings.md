# Findings: what is found wrong, and a person's decision on each

ADR-0045 defines findings. This topic says how to use them today: the
record, its states, and the commands. Agents reporting findings as they work,
reviews' small findings collected at the merge, the escape fields and the
dashboard's Findings tab come in later tasks.

## A finding is not a task

A finding is something believed to be wrong; a task is work somebody agreed
to do. A finding has a key of its own per project, `FOR-F12`, which is never
given twice and never looks like a task key (`FOR-12`). It records:

- `title`, `detail`, `severity` (`S1` worst to `S4`, the reviewers'
  meanings), `evidence` (what was run or read and what it showed) and an
  optional `path`;
- its `source` (`agent`, `review` or `person`), who reported it, and the task,
  run and commit it was found at;
- a person's decision: none, accepted into a task, a duplicate of another
  finding, or declined with a reason.

What was reported is never edited. A person may correct the severity; the
event keeps both values. Every change is a `finding.*` event naming who made
it and through which surface (`via`: `cli`, `dashboard`, `engine`).

## Its state is worked out

Only the decision is stored. The state every surface shows is worked out from
the decision and, when accepted, from its task:

| Decision | Its task | State |
|---|---|---|
| none | | open |
| accepted | not finished | being fixed |
| accepted | done, with a recorded merge | fixed |
| accepted | done, with no recorded merge | closed by hand |
| accepted | cancelled, declined or deleted | open again |
| duplicate | | the state of the finding it repeats |
| declined | | declined |

So a fix that was cancelled, or a task that was deleted, brings its findings
back as **open again** without anyone reopening them. Retention never prunes
a finding's events, nor a task's recorded merge, so a fixed finding stays
fixed.

## Who decides

A person decides every finding. An agent, the engine, the manager (a
proposal, or a command in a manager session) and another system with an API
token may report but cannot accept, decline, mark a duplicate, correct a
severity or undo; Foreman refuses them whatever the surface.

## Repeats

The same report sent again is not a second finding. It matches on the
project, the path without its line number (`a.py:12` is `a.py`) and the title
with case, spacing and punctuation evened out:

- a repeat of an open, being fixed or declined finding is a **sighting** on
  it: counted, listed by `finding show`, and never a change of decision (a
  declined finding stays declined);
- a repeat of a duplicate is a sighting on the finding it repeats;
- a repeat of a fixed (or closed by hand) finding is a **new** finding that
  names the old one ("came back after FOR-F3").

Differently worded reports of one defect are not caught; that is the triage
agent's job later (ADR-0045 section 7). Mark them duplicates by hand.

## Commands

```bash
foreman finding add <project> --title T --severity S1..S4 [--detail D] \
    [--evidence E] [--path P] [--task TASK] [--run RUN] [--commit SHA] [--json]
foreman finding list <project> [--state STATE ...] [--severity S ...] \
    [--query TEXT] [--limit N] [--offset N] [--json]
foreman finding show <finding> [--project P] [--json]
foreman finding accept <finding>... [--task TASK] [--title T] [--label NAME ...] [--json]
foreman finding decline <finding> --reason TEXT [--json]
foreman finding duplicate <finding> --of <finding> [--json]
foreman finding severity <finding> S1..S4 [--json]
foreman finding undo <finding> [--json]
```

A finding is named by its id or its key; `--project` picks the project when
several have the key. States for `--state` are `open`, `being_fixed`,
`fixed`, `closed_by_hand`, `open_again` and `declined`.

- **`accept`** takes one or more findings of one project. Without `--task`
  it makes one `fix` task in the backlog, already accepted, that names them
  (its description lists each finding, and its criteria are, for each, that
  the defect no longer occurs and that a check failing without the fix passes
  with it). `--title` names it and `--label` labels it (`unclear` sends it to
  the planner). With `--task` it attaches them to a task that has not
  finished. All or none: a finding that is being fixed, fixed, closed by hand,
  declined or a duplicate is refused, and nothing is made. An open again
  finding can be accepted again.
- **`duplicate`** marks a finding as a repeat of another of the same project.
  A duplicate always names a finding that is not itself one: naming a
  duplicate names the finding it repeats, and findings that pointed to the
  one being marked move to that original. A finding cannot repeat itself.
- **`decline`** needs a reason.
- **`undo`** takes back the decision; a task the finding was accepted into is
  left as it is.

A decision is refused on a finding that already has one standing (undo it
first), except accepting a finding that is open again.

`foreman backlog list` names the findings a task fixes, and `foreman task
show` lists them with their states.

## API

The same operations, under the dashboard's credential (a project API token is
refused, ADR-0013, ADR-0017; errors use ADR-0019's envelope):

- `GET /api/v1/projects/{id}/findings?state=&severity=&q=&limit=&offset=`
- `POST /api/v1/projects/{id}/findings` `{title, severity, detail, evidence, path, task, run_id, commit}`
- `GET /api/v1/projects/{id}/findings/{finding}`
- `POST /api/v1/projects/{id}/findings/accept` `{findings: [...], task, title, labels}`
- `POST /api/v1/projects/{id}/findings/{finding}/decline` `{reason}`
- `POST /api/v1/projects/{id}/findings/{finding}/duplicate` `{of}`
- `POST /api/v1/projects/{id}/findings/{finding}/severity` `{severity}`
- `POST /api/v1/projects/{id}/findings/{finding}/undo`

Each body may carry `requested_by`. A task's payload (`GET /tasks/{id}`) and
each backlog row carry `findings`: the findings accepted into it, with their
states.
