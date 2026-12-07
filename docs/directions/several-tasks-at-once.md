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
