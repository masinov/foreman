# Several tasks at once in one project

- Date: owner, 2026-11-24 (found while running sprint 62)
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link.

- **Several tasks at once in one project.** The engine runs one task at a
  time (ADR-0039). Real parallelism, several agents each in its own working
  copy, is a separate decision with its own answer to shared files (see
  [how a repository is organised](how-a-repository-is-organised.md)) and to the machine's capacity. Owner: "Either sequential or
  parallel".
- **Proposed 2026-12-07** (FOR-231, for the owner to correct): places per
  project, who may run together, merge order, per-backend limits, the board
  and a build order, in
  `docs/proposals/2026-12-07-several-tasks-at-once.md`, with the draft
  decision `docs/adr/ADR-0051-several-tasks-at-once.md` (Status: Proposed).
- **Owner, 2026-12-07:** "We must think of how to handle parallelism properly.
  This goes hand in hand with resource management. For instance, many tasks
  can be developed in parallel but may depend on a single resource for
  testing."
- **Claude's first answer, 2026-12-07** (not decided; for the owner to
  correct). The proposal of the same day bounds parallel work by a count of
  places and by file overlap, and names three limits one by one: one merge at
  a time, a cap on a backend's steps, one step per worker. It has no answer
  for a thing a project has only one of (a screen an application is driven
  through, a licence, a device, a fixed port); it says such a project sets
  `parallel_tasks = 1`. The sketch:
  - A **resource** is a name with a number of holders (`cad-screen = 1`),
    declared where it lives: on a worker when it is that machine's, on the
    project or the server otherwise. Two workers that each have one make two.
  - A **step** says what it needs (the workflow step or its role), and the
    engine takes every resource of a step together, in a fixed order, before
    the step starts, and gives them back when it ends. A task that waits for
    one keeps its place and reads why on the board ("Waiting · Test", "the
    screen is in use by FOR-40"). Develop steps then run side by side and the
    test steps take turns.
  - An **agent inside a step** can hold a resource for one command
    (`foreman resource hold <name> -- <command>`), with a time limit, first
    come first served. This is for a developer that tries its change on the
    real thing while it works: the step does not hold the resource for its
    whole length.
  - The proposal's merge lease, backend cap and one step per worker become
    resources of this kind, held in the leases table the engine lock uses,
    so there is one rule and one place the board reads a wait from.
  - Where a thing can be given to each task instead (a database per test, a
    port taken from the task's own range), that comes first; a resource is
    for what is really single.
  - The scheduler starts first the task whose next step needs nothing that
    is taken, and Foreman records how long each task waited for each
    resource, so a person sees which one bounds the project.
- **Owner, 2026-12-07**, on the sketch above. Whether the single resource is
  held for most of a develop step: "in this case in short bursts usually.
  Theres is plenty of room for parallel development on the CAD project in
  particular. But this repo is larger than that, do not hyperfocus on our use
  case. May be training AI models using a Ray cluster or distributed
  independent workers or many other things." Where a resource is declared (at
  a worker's enrolment, or in the project's settings): "That is a very good
  question. I would say that both, but we must think of how to handle
  resources in general. If you recall correctly this is a point of future
  expansion we already discussed." Whether it goes into the proposal: "You
  mange the documentation. I would say that yes, you should add it into 51 as
  a proposal."
- **2026-12-07 (Claude):** added as section 9 of the proposal and item 9 of
  the draft ADR-0051, as one model with the roadmap's stage 4 (resources
  recorded) and `shared-compute-through-a-cluster-manager.md`: a resource is
  recorded once, and what differs is who decides its use (nobody, Foreman, or
  a manager outside Foreman such as a cluster's). Still proposed.
- **Decided, owner, 2026-12-07.** Claude listed what needed a decision with
  its own opinion on each; the owner: "Go with your recommendations. Plan a
  large slice of work and put it to develop." What that settles here:
  - the next sprint is filed now: the engine's groundwork (the proposal's
    build items 1, 2, 3 and 5) and resources R1 to R3, with the merge lease
    built on R2;
  - one registry of resources: what stage 4 records and what steps wait for
    are the same record, differing in who decides its use;
  - tasks without a plan may run together; sprint order is only a start
    order; "Run next" waits for a free place; a branch brought up to date is
    reviewed again at first, to be relaxed once its cost is measured;
  - priority becomes one direction, higher first everywhere, as a task of
    its own (it moves existing values);
  - ADR-0051 is accepted with these answers.

