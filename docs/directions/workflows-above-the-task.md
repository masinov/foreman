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
