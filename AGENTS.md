# AGENTS.md

## Purpose

This repository builds **Foreman**, an autonomous development engine for
spec-driven software delivery.

Foreman is defined first by two repository artifacts:

1. `docs/specs/engine-design-v3.md`
2. `docs/design/dashboard-v7/` (start with its `README.md`)

Everything else in this repo exists to help agents turn those two files into a
working product without losing project memory along the way.

Treat the repository as durable project memory. Do not rely on chat history as
the source of truth.

## Read Before Writing

Before making non-trivial changes, read these in order:

1. `docs/specs/engine-design-v3.md`
2. `docs/design/dashboard-v7/README.md` and the screens beside it, and for how
   anything is drawn `docs/design/look/README.md`
3. `docs/STATUS.md` and `docs/sprints/current.md` (Foreman writes both from
   its database; you never edit them)
4. `docs/directions/` (the owner's directions and design decisions, one file
   each; start with its `README.md`) and, for the work to do, Foreman's backlog
   (`foreman backlog list <project>`; `docs/sprints/backlog.md` is its copy)
5. the topics of `docs/guide/` that relate to the change
6. relevant ADRs in `docs/adr/`
7. relevant implementation files and tests

If the spec, the design, and current code disagree:

1. trust the spec for system behavior,
2. trust the design for UI structure, wording and look (ADR-0020),
3. record the conflict in `docs/guide/conflicts-spec-design-code.md` (one
   bullet: what differs, the date, who decided, the ADR if any) before
   changing behavior.

The design is a product-behavior and UI-structure reference. It does not, by
itself, define the implementation stack. `docs/mockups/foreman-mockup-v6.html`
is kept as history and is no longer a reference. Implementation-stack decisions belong
in ADRs and architecture docs, and once made they must be followed explicitly.

Do not casually edit the spec or the design. Only change them when the task
explicitly revises product direction.

## Environment

- Always use the repository virtual environment at `./venv`.
- Never use system `python`, `python3`, or `pip`.
- Run Python tools with `./venv/bin/python` and `./venv/bin/pip`.

## Current Project Reality

This repository is at a bootstrap stage for **project memory and feature
coverage**, not for implementation quality. The spec and mockup are
authoritative; the implementation is still being built.

Until Foreman itself exists, this repo uses committed markdown files as a
temporary project-memory scaffold:

- `docs/directions/`
- `docs/ARCHITECTURE.md`
- `docs/ROADMAP.md`

`docs/STATUS.md`, `docs/sprints/current.md`, `docs/sprints/backlog.md` and a
finished sprint's archive file are not among them: Foreman writes them from its database (ADR-0040).

Do not confuse this bootstrap scaffold with permission to land throwaway or
prototype-grade architecture. Foreman's runtime source of truth is its
database (Postgres, ADR-0047 §2; the spec says SQLite), with markdown a
projection rather than primary state.

## Implementation Standard

Every landed slice must move the codebase toward a robust production product,
even when the feature set is incomplete.

Rules:

- bootstrap status refers to repo memory and sequencing, not to code quality,
- do not land implementation shapes that are obviously meant to be thrown away,
- do not justify weak boundaries by saying the product is "not finished yet",
- if a slice would require a knowingly bad architecture shortcut, stop and
  record a reset or refactor slice instead of normalizing the shortcut,
- product surfaces may be partial, but the parts that land should be able to
  survive into the final product with incremental refinement rather than full
  replacement.

## Planning Rules

Do not jump into non-trivial coding without first stating:

- goal,
- constraints,
- affected areas,
- implementation plan,
- risks,
- validation steps.

Prefer small vertical slices over broad rewrites. A good slice usually lands a
visible capability end to end: schema, store, CLI or API seam, tests, and
docs.

Small vertical slices still need durable seams. "Small" is not a reason to
inline a future subsystem into the wrong module or skip the architectural
boundary the product will need anyway.

If the current sprint is exhausted, take the next work from Foreman's backlog
(`foreman backlog list <project>`), not from a file: `docs/sprints/backlog.md`
is only a copy of it, written by Foreman, and never edited. A defect elsewhere
is a finding, and other work is a task: a defect outside your task's own change
is reported as a finding (a `finding` signal, or `foreman finding add`) for a
person to decide (ADR-0045), and other work you find and cannot do in this task
is filed in the backlog (a `task_created` signal, or `foreman backlog add`).
Sprint and task state is Foreman's: it is in its database, and its copies are
written for you.

The owner's new directions and the design decisions taken with the owner are not
tasks: put each in its own file, `docs/directions/<slug>.md`, with its date and
the owner's words exactly as written (see `docs/directions/README.md`). When one
becomes work, file a task in the backlog that names the file.

## Product Guardrails

Preserve the core architecture from the spec:

- Agent Runner
- Role System
- Workflow Engine
- Orchestrator

Preserve the core product commitments:

- The database (Postgres, ADR-0047 §2; the spec's SQLite) is the structured
  source of truth for projects, sprints, tasks, runs, and events.
- `.foreman/` is runtime context projection, not committed product state.
- roles and workflows are declarative TOML, not hard-coded per project.
- both Claude Code and Codex backends remain first-class targets.
- the dashboard should stay aligned to the design's four levels, wording and
  affordances (`docs/design/dashboard-v7/`).
- product web UI should live in dedicated frontend code, not as embedded HTML
  strings inside backend modules.
- backend modules should expose durable API, orchestration, and persistence
  boundaries rather than mixing transport, rendering, and storage concerns.
- completed product-facing commands should not remain stubs or placeholder
  surfaces unless the current sprint is explicitly about scaffolding that
  command and the unfinished state is documented as a known gap.

Avoid carrying old Apparatus-specific concepts into this codebase. This repo is
not a research-writing product, and no leftover domain language from that
project should survive in docs, code, prompts, validation, or examples.

## Tool-Managed State

Do not manually edit tool-managed runtime state unless the task is explicitly
about those files:

- `.foreman/`
- `.codex/`
- `.claude/`

These paths should stay gitignored.

## Branching

Use short-lived branches for all non-trivial work.

Branch naming:

- `feat/<scope>-<short-description>`
- `fix/<scope>-<short-description>`
- `refactor/<scope>-<short-description>`
- `docs/<scope>-<short-description>`
- `spike/<scope>-<short-description>`
- `chore/<scope>-<short-description>`

Rules:

- Never work directly on `main`.
- One branch should represent one coherent task or slice.
- If work expands, split it rather than letting the branch sprawl.
- If a branch is paused, say so in the task's own record in Foreman (its
  blocked reason or guidance). A branch made by hand puts a note in its commit
  message or in `docs/checkpoints/`.

## Commits

Use small, coherent commits with conventional prefixes:

- `feat:`
- `fix:`
- `refactor:`
- `test:`
- `docs:`
- `chore:`

Do not mix unrelated refactors with feature work unless necessary to unblock
the slice.

## Sprint Execution

All non-trivial work should be tied to a sprint or backlog item.

Canonical files:

- `docs/sprints/current.md`: generated by Foreman (the active sprint, or the
  next one); never edited.
- `docs/sprints/backlog.md`: generated by Foreman (the filed and accepted
  work, by priority, with keys), when a sprint finishes and by `foreman
  copies`; never edited.
- `docs/directions/`: the owner's directions and design decisions, one file
  each, written by hand.
- `docs/sprints/archive/`: a finished sprint's copy is written by Foreman from
  its record when it finishes; the files written by hand before stay.

Task statuses:

- `todo`
- `in_progress`
- `blocked`
- `done`

Each completed task should leave behind a visible deliverable such as:

- a working CLI command,
- a passing test suite addition,
- a store or schema slice,
- a runner integration,
- a UI screen,
- an ADR,
- a documented experiment result.

“Worked on X” is not a deliverable.

A deliverable is not complete if it only works through a knowingly weak
implementation boundary that the next sprint must discard.

## Documentation Expectations

Keep these docs current when relevant:

- `README.md`
- `docs/ROADMAP.md`
- `docs/ARCHITECTURE.md`
- `docs/BRANCHING.md`
- `docs/TESTING.md`
- `docs/RELEASES.md`

Never edit `docs/STATUS.md`, `docs/sprints/current.md`, `docs/sprints/backlog.md`
or a file Foreman wrote under `docs/sprints/archive/`, and never write a PR
note: Foreman writes them from its database when a sprint starts and finishes
(`foreman copies <project>` does it by hand), and your report and change file are your task's
record. Long-lived how-to and reference notes go in `docs/guide/`, one topic
per file.

`CHANGELOG.md` is generated: never edit it. Describe your change in its own
file, `changes/<task key>.md` (a branch made by hand uses its branch name,
slashes as dashes): a title line, then a few bullets for a reader of the
changelog (see `changes/README.md`). Foreman folds the files into
`CHANGELOG.md` when a sprint finishes and removes them (ADR-0040). The merge
commit's message carries the task's key and title and the text of its change
file, so write it for a reader of `git log`.

Create ADRs when a decision becomes an active implementation constraint. Write
one as `docs/adr/new-<slug>.md` with the title line `# ADR-XXXX: <Title>` and a
`- Status:` line. Refer to it by that path in documents (`.md`, `.markdown`,
`.rst`, `.adoc`), and in any other file (code, tests, configuration) as
`ADR <slug>`, without `new-` or a path: the merge does not rewrite code, and the
test step sends back code that names the file. Never pick a number:
when the task merges, Foreman renames the file to `ADR-NNNN-<slug>.md` (the next
free number), sets the number in the title, rewrites the references in documents and
regenerates the index in `docs/adr/README.md`: its list, below the
`foreman:adr-index` line, is generated and never edited; the introduction above
the line is written by hand (ADR-0040). Good ADR candidates in this repo include:

- database schema shape,
- orchestrator loop semantics,
- runner session handling,
- human-gate behavior,
- merge policy,
- API or UI boundary,
- security review path,
- cost and time gate policy.

When a UI or API boundary decision is made, future slices must follow it. Do
not continue landing code that violates an accepted ADR just because the
violating implementation already exists.

Do not front-load speculative ADRs. Put open questions in `docs/ROADMAP.md`
until the code actually depends on a decision.

Every meaningful branch should update at least one repo doc.

## Checkpoints

There are no PR notes (`docs/prs/` is retired, ADR-0040): the task's record
holds what one held, and the merge commit's message carries the task's key,
title and change file's text.

Create checkpoint notes at meaningful milestones in:

- `docs/checkpoints/<tag>.md`

## Looking at a page in a review

To see dashboard pages as a user would, from a checkout with its own
virtualenv (a review sandbox has one; it needs the `e2e` extra):

    ./venv/bin/python scripts/review_screenshots.py /dashboard/projects/foreman /dashboard/tasks/<task id>

It builds the frontend, serves this checkout's dashboard on a free localhost
port from a copy of the database, and writes
`.review/<page>-1440.png` and `.review/<page>-390.png` (`--widths 390,1024,1440,1920`
says other widths). Compare them with `docs/design/look/` for how a page is drawn and
`docs/design/dashboard-v7/` for what it holds. With `--signed-out` it opens the pages as somebody
who is not signed in (the sign-in page). Run it again, one run at a time, for
other pages or after a change (`--no-build` uses the bundle already built): the
pictures of earlier runs stay until the same page is taken again. Never point a
browser at the live dashboard. No engine or worker starts on a copy, but its
projects are the real checkouts: another button there can still change them.

## Validation

Before marking work complete, run the relevant validation for the slice.

Current baseline validation for repo-scaffold work (the full list CI runs is
in `docs/guide/validation-baseline.md`):

- `./venv/bin/python scripts/validate_repo_memory.py`
- `./venv/bin/python -m py_compile scripts/repo_validation.py`
- `./venv/bin/python -m py_compile scripts/validate_repo_memory.py`
- the tests your change touches, while you work: `./venv/bin/python -m pytest
  tests/test_x.py` for each test module you add or change and for the tests
  of the modules you change. Under Foreman the test step then runs the whole
  suite once on your commit, and that run is the one that counts: do not run
  it yourself to prove the task. For a branch made by hand, run the whole
  suite once before the merge (`./venv/bin/python -m pytest tests -n auto
  -q`, in parallel). Either needs a throwaway Postgres named in
  `FOREMAN_TEST_POSTGRES_URL` (`docs/TESTING.md`); without one, every test that
  opens a store is skipped, which is not a pass.

As implementation lands, add and run:

- unit tests for models, store, and loaders,
- integration tests for orchestrator and built-ins,
- runner smoke tests,
- manual UI validation notes against the design.

Work is not done if it only compiles.
Work is also not done if it lands a user-facing surface through an
architecture that is already known to be unacceptable for the product.

## Autonomous Entry Point

`foreman run` (and, once it lands, `foreman serve`) is the only autonomous
entry point. The bootstrap supervisor scripts that once drove this repository
were removed in sprint 53; Foreman develops Foreman through its own engine.
Keep Foreman's backlog, `docs/directions/` and `docs/guide/` concrete enough
that a fresh agent can start without human re-explanation; `docs/STATUS.md`,
`docs/sprints/current.md` and `docs/sprints/backlog.md` are written by Foreman.

If a role prompt requires a structured completion marker, follow that prompt
exactly.

## Required Task Output

Under Foreman, the developer's report your step prompt describes is the
record. For a branch made by hand, when finishing a task always provide:

1. What was completed
2. Deliverables
3. Files changed
4. Tests run
5. Open risks
6. Suggested next task
7. Documentation updated
8. Branch name used

If blocked, provide:

- blocking issue,
- current branch state,
- recommended next move,
- whether to continue from current state or revert.
