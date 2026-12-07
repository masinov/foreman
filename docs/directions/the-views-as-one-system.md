# The views, thought through as one system

- Date: owner, 2026-11-23; the left bar 2026-11-26
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link.

**The views, thought through as one system (owner, 2026-11-23).**
The owner has proposed several views over time. Before any one of them
is built, they are designed together: roadmap stage 5, the left bar.
- **The views proposed so far:**
  - board and sprints;
  - backlog;
  - activity;
  - statistics (agents over many sprints);
  - tests (see [tests that are designed](tests-designed-not-only-watched.md));
  - docs, from which the spec editor may grow. The spec editor may also
    be its own app that talks to Foreman;
  - resources;
  - people and the manager (roadmap stage 2);
  - settings;
  - at workspace level: projects, shared roles and workflows, machines
    and the workers on them (see [central server and workers](central-server-and-workers.md); ADR-0043: which workers run,
    idle or on which task, their restarts; owner, 2026-11-26);
  - on the sprint: its workflow's checks and releases (see
    [releases and deployment through CI/CD](releases-and-deployment-through-ci-cd.md) and
    [workflows above the task](workflows-above-the-task.md));
  - open, not decided (owner, 2026-11-23):
    - a view of the code;
    - a view of the repository's history: branches, commits, merges and
      the tags of finished sprints.
- **To settle for all of them at once:**
  - at which level each view lives (workspace, project, sprint, task);
  - what is a view of its own and what is a tab inside one;
  - how a view links to the others (from a test to its task, and from
    a task to the requirement it touches);
  - where the manager chat sits beside them;
  - how it all works on a phone.
- **Already decided:**
  - the four levels;
  - one screen at a time.
- **The left bar (owner, 2026-11-26):** every view is an entry of a menu
  down the left side of the screen, as Claude's and ChatGPT's web apps
  have it; choosing a view can open its own submenu beneath it, which
  allows deeper navigation than a top bar. Whether the breadcrumb stays
  is decided with it: the left bar may make it redundant. To settle in
  the design: where the project switcher and the four levels sit in the
  bar, what the submenus hold (a project's sprints, a sprint's tasks?),
  what is left in the top bar, and the bar on a phone (a drawer).
- **No longer a rule:** "no code browser" (2026-06-16). It came from
  seeing Foreman as working beside VS Code. Since 2026-09-03 and
  2026-11-19, Foreman is where the work is done: people specify, accept,
  supervise and correct, and VS Code is the occasional hands-on
  exception (owner, 2026-11-23).
- **The order:** one design reference for the whole set comes first,
  then one view at a time, each from a mockup.
- **Owner, 2026-12-07**, while discussing resources and several tasks at once:
  "Should we plan on removing the crumb navigation and design the side panel
  with all the features we discussed already?" Claude's answer the same day:
  yes, as the next design work, before any of the views is built: resources,
  machines and workers, and several running tasks all need a place that the
  top bar and the breadcrumb do not give. Not yet decided what replaces the
  breadcrumb's "where am I" on a page and on a phone.

- **Owner, 2026-12-07**, on the breadcrumb: "I don't need us to drop it, just
  think of how to navigate better. It can be a hybrid like how documentation
  websites usually work, where the left panel open different menus and the
  breadcrumb the position in the submenu, yielding a tree structure with
  nested elements instead of flat view selector." So the breadcrumb stays:
  the left bar is a tree that opens, and the breadcrumb is the path of the
  page in that tree.
- **Owner, 2026-12-07**, correcting the line above: "The decision of keeping
  the breadcrumb is purely speculative. It may not be a good idea. I am open
  to your own suggestion." Whether the breadcrumb stays is open, to be
  settled in the design reference.
- **Decided, owner, 2026-12-07** ("Go with your recommendations", on Claude's
  list): the design reference for the navigation and all the views is started
  now, as mockups for the owner to correct, and nothing is built from it
  before the owner approves it. Claude's recommendations it starts from: the
  left bar is a tree and is the navigation; the path is kept as a small line
  above the page's title, mainly for a narrow screen where the tree is in a
  drawer, and is dropped on a wide screen if the mockups show the tree is
  enough; the bar shows one project at a time, with a switcher at its top.
- **Owner, 2026-12-07**, on the first draft (`docs/design/navigation-draft/`):
  "Why put the breadcrumb there instead of the header, do you plan to put
  something else there? Why change the Foreman icon? I also dislike the
  design of the project dropdown. Looks awkward. Please review." Revised the
  same day (Claude): the path is in the header strip; the wordmark is the
  word alone, as in the product; the project's name heads its tree as a
  plain row that opens a list of projects.

- **Owner, 2026-12-07**, on the tree's entry "Needs you and projects": "This
  label sounds a bit weird doesn't it?" Renamed "Projects" in the draft
  (Claude): the page is the workspace's list of projects, and the gold count
  beside the entry already says how much waits for you.

- **Owner, 2026-12-07**: "Where do Systems work?" and then "Any more gaps
  other than systems?" Claude's answer the same day, not yet decided: a
  system (ADR-0046) sits above the project in the tree, and the draft has no
  place yet for usage and backends, jobs on an outside manager, finding a
  task by its key, goals and milestones, the state of an engine, the starting
  states, links across projects, and what a member with less access sees.
- **Owner, 2026-12-07**, on those gaps: "What about sprint level workflows,
  callbacks or hooks to bypass steps, etc? More complex graph engineering and
  visualization is what I mean. Btw I want you to review some recent papers I
  believe by Microsoft (freehand) and other works on loop, graph engineering
  that may help us understand where complexity adds and when it takes away
  from success. Also bear in mind that our goal is not just to succeed at a
  task but have repeatable controlable and auditable workflows where we know
  what has been done at every step and what has been passed as evidence."
  The workflow's graph, at the task and at the sprint
  ([workflows above the task](workflows-above-the-task.md)), is a view the
  draft does not have; the review of the research is under way (Claude).
