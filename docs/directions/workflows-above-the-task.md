# Workflows above the task: a sprint workflow

- Date: 2026-11-18 (owner's question); the real run of 2026-11-20
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link.

**Workflows above the task: a sprint workflow (owner's question,
2026-11-18; leads into
[releases and deployment through CI/CD](releases-and-deployment-through-ci-cd.md)).**
- **Today:** workflows are per task only. A sprint's life is fixed in
  code (`foreman/engine/sprints.py`, ADR-0025): activated, its tasks run,
  finished by a person or by the engine. A run must belong to a task.
- **The idea:** a declarative sprint workflow with steps before its tasks
  (plan, plan gate) and after them. After them come checks on the
  integrated `main`, a release gate, the release pipeline, its
  observation, and notes.
- **The loop it allows:** a failing sprint-level check files fix tasks
  into the same sprint, and the sprint runs again until its checks pass.
  No task workflow can express that.
- **Global roles (owner, 2026-11-18):** roles triggered at the end of a
  sprint that look at the whole sprint, not at one task. This is where a
  judge of the sprint's acceptance belongs; the per-task criteria judge
  was removed (ADR-0010 amendment).
- **Further out:** recurring and event-triggered loops at project level,
  which create tasks or sprints and stop there.
- **Seen in a real run (2026-11-20, Assay sprint 2).** All eight tasks
  merged, but Assay's `docs/ROADMAP.md` still lists S2 as not delivered,
  because none of the tasks was asked to update it. Closing a sprint's
  records is a step after its tasks, and only a sprint workflow can
  express it. Owner: "A friction noted in favor of the suggestion i made
  before."

## 2026-12-08: what the workflow work should be, and steps of a sprint

- **Owner, 2026-12-08**, on Claude's review of the workflow, evidence and
  bypass components against their use cases (hooks dropped, the sprint's
  before-steps deferred): "I agree with your review. I don't want to add
  things just for the sake of adding them. I want the system to be solid,
  robust, versatile and open for customization, but not just fit everything
  in. I also want it to be elegant, abstract, for things to "make sense",
  instead of plagued by many small bread crumb additions to fix this or that
  thing. For the sprint level workflow I was thinking of steps that maybe only
  activate after the sprint is finished, or between certain tasks:
  documentation (e.g, manual) updating, CI/CD pipelines, model training,
  things like that. I am unsure if it is better to add that as tasks inside
  the sprint though. The thing is that I thought that maybe a failure in that
  step in the sprint could reactivate a previous task where the defect may be
  located. For the overrides, what if a point splits on two depending on
  outcome and goes to one next step or another different branch? Is this too
  crazy and cannot happen? What if we wanted to integrate autoresearch
  methodologies like my agts (https://github.com/masinov/agts, not
  necessarily the best system, just one I developed some months ago that we
  could improve or discard)."
- The research this rests on (Claude, 2026-12-07) reviewed the Freehand
  preprint (arXiv 2612.02442) and other work of 2025 and 2026 on agent loops,
  harnesses and workflow graphs. Its conclusion for this engine: structure
  inside a step costs strong models and helps weak ones, a gate is worth what
  it executes, and an agent's report is a claim to check against what the
  engine itself recorded. No study measured hooks, bypass rules or the display
  of workflow graphs.

## 2026-12-08: the design settled, with an outside review

- **Owner, 2026-12-08**, on Claude's five principles (one kind of graph at
  two levels; every move a transition with who fired it; every fact with a
  source and its commit; changing the repository is a task and checking is a
  step; a step may create tasks and never alters finished ones): "They read
  quite well. A question though before we continue: Are you able to run agy
  and query Gemini 4 Neon? If so, I would like you to prepare a handoff
  explaining everything we do, ask them to read the repo and give their own
  opinion. I think it may be useful to have some external perspective."
  The review is `docs/proposals/2026-12-08-outside-review-of-the-workflow-design.md`.
- **Owner, 2026-12-08**, on the principles as Claude revised them after that
  review (one kind of workflow, with a step that runs tasks; one transition
  record with its kind, what it passed over and who fired it; every fact with
  who established it and a subject, each gate declaring what it needs; a task
  is a unit of work whether or not it merges; a step may create tasks under a
  cap and merged tasks are never reopened), and on doing the review's
  consolidation as the first pieces of the work, not as a phase before it: "I
  agree with you. I would not trim prompt-length by default. That can be
  deferred for way further along the road when everything works fine and we
  are tweaking costs and function. I also agree with your holding back on the
  consolidation pass before any new feature. I would like to understand
  better how the unified workflow would work. All the actual issues in the
  machinery that can be fixed now can be filed as tasks and ran while we
  discuss the next slices of work. Let's nail this down fully before we set
  it up."
- **Owner, 2026-12-08**, on Claude's first open point (a task that blocks or
  asks a question holds only its own task, and the others go on): "1 - Yes,
  but note that the rest of the tasks must be independent from this one,
  otherwise it doesn't make sense to allow them to continue when the task is
  blocked." The rest of that message is about memory and is in
  [a memory Foreman keeps](a-memory-foreman-keeps-and-loads.md). Claude's
  other points (who may create tasks; the sprint's workflow chosen per
  project and per sprint, pinned at its start; two levels built, more
  allowed; a long step entered through start, follow and cancel; a sprint
  finished when its workflow ends; "sprint" kept as the word people plan
  with) were answered the same day with "I agree with your recommendations."
- **Owner, 2026-12-08**: "Let's wrap up everything we have discussed these
  past hours and plan a long slice of work making everything functional for
  tonight to run unattended (or attended by you). It will be a large piece of
  work."
- **Decided:** `docs/adr/ADR-0053-workflows-on-record.md`.
