# Navigation draft: the tree, and every view in it

- Status: **Draft, for the owner to correct** (FOR-255, 2026-12-07). Nothing is
  built from it before the owner approves it. Until then
  `docs/design/dashboard-v7/` stays the authority for the dashboard's
  structure, wording and look (ADR-0020); once approved, the agreed parts go
  into the v7 README and its screens, and this directory is kept as history.
- Direction: `docs/directions/the-views-as-one-system.md`, to its entries of
  2026-12-07 ("Go with your recommendations").
- Resources and several tasks at once: ADR-0051 (decisions 8 and 9) and
  `docs/proposals/2026-12-07-several-tasks-at-once.md` §9.

The starting recommendations, from the direction: **the left bar is a tree and
is the navigation; the path is a small line above the page's title, mainly for
a narrow screen; the bar shows one project at a time, with a switcher at its
top.** Long lists stay on their pages and never go in the bar.

## The drawings

Open each file in a browser; they share `draft.css`, which names the v7 tokens
once (the values of the v7 README's "Look" table). A drawing is not markup to
copy. Text in `[square brackets]` is a placeholder. A gold-edged line at the
top of each drawing says what it asks the owner; it is not part of the
product. Each drawing is the same file at both widths: the layout changes at
760px. The screenshots are in `screenshots/`, `<file>-1440.png` and
`<file>-390.png`.

| File | What it shows |
|---|---|
| `01-project-with-path.html` | A project's page (Work, Needs you, the sprint queue) with the tree open and the manager side bar open; **with** the path line |
| `02-project-without-path.html` | The same page **without** the path line on a wide screen (a phone keeps it), to compare |
| `03-phone-drawer.html` | The tree as a drawer on a phone, over the project's page (at 1440 it is the page of 01) |
| `04-task-with-path.html` | A task page, a task waiting for a resource, with the agents' side bar open; **with** the path line |
| `05-task-without-path.html` | The same task page **without** the path line on a wide screen (a phone keeps it) |
| `06-project-resources.html` | A project's Resources: each resource's number, who holds it, who waits, and one opened to show the order |
| `07-workspace-machines.html` | The workspace's machines and the workers on them: what each does, offers, its restarts |
| `08-sprint-several-running.html` | A sprint's board with three tasks running and one waiting for a resource |

## The frame on every page

```
+--------------------+---------------------------------------------+-----------+
| F Foreman      [<] |                     Work menu   [Manager]   |           |  <- strip
| Workspace          +---------------------------------------------+  Manager  |
|   Needs you ...  4 | Foreman / Sprint 58 / FOR-260     <- path   |  or       |
|   Machines ...     | A cap on one backend's steps ...  <- title  |  Agents   |
|   ...              | ...                                         | side bar  |
| Project            |                                             | (toggled) |
| [Foreman      3 v] |                                             |           |
|   v Sprints        |                                             |           |
|     v Sprint 58    |                                             |           |
|         FOR-257 .. |                                             |           |
|   Backlog        2 |                                             |           |
|   ...              |                                             |           |
| [your name] v      |                                             |           |
+--------------------+---------------------------------------------+-----------+
```

- **The bar** (left, 252px, the bar tone, a structural line on its right),
  top to bottom: the mark and the word (to the workspace's home) and a control
  that hides the bar; the **Workspace** group; the **Project** group, headed by
  the project switcher; the project's tree; at its foot, **you** (who you are
  signed in as, sign out). It scrolls on its own.
- **The strip** over the page (40px, the bar tone) keeps only what acts on the
  work and the side bar: the **Work** menu (ADR-0043: its one-line status,
  Pause, Stop, Resume) and the **Manager** or **Agents** toggle. On a
  workspace page the Work menu is the workspace's ("Working · 2 projects · 4
  tasks") and there is no side-bar toggle (v7: no manager at workspace
  level).
- **What leaves the v7 top bar:** the breadcrumb's first steps (the path stays in the strip),
  the project switcher (to the top of the Project group), you (to the bar's
  foot), the link to workspace settings (a node of the Workspace group), and
  the project page's Backlog and Project settings buttons (nodes of the tree).
- **The path** is in the strip, at its left, in the same place on every
  page: every step a link, the last one the page itself. On a phone it takes
  a row of its own under the strip's controls and is always there. (Revised
  2026-12-07 after the owner's review: the first draft put it above the
  page's title and left the strip's left side empty; nothing else was meant
  to go there.)
- **The wordmark** is the word alone, as the product has it
  (`frontend/src/ui/Logo.jsx`: the owner found the drawn F unclear). The
  first draft drew the F of `dashboard-v7/16-identity-and-motion.html`, which
  the product never took.
- **The project's name heads its tree** as a plain row, not a boxed control;
  it opens a list of the workspace's projects, each with what it is doing
  and what waits for you, a field to find one, and All projects. (Revised
  2026-12-07: the owner found the first draft's boxed dropdown awkward.)
- **The side bar** stays on the right (v7, ADR-0029): the manager on a
  project's pages and its sprints, the agents on a task. It is toggled from
  the strip, in the same place on every page, and stays as you move. On a
  phone it opens as a sheet over the whole page, closed by its ×; the drawer
  and the sheet are never open at once.

## The tree

Four levels: workspace, project, sprint, task (decided). A **node** is a place:
it has its own address, a path line, and is selected in the bar when shown. A
**tab** changes what a page shows and is never in the bar (v7: "a tab is never
a place").

```
Workspace                                  (group)
  Needs you and projects     node   workspace home: needs you across projects, projects, milestones
  Machines and workers       node   tabs: Workers | Resources of the server and workers | Activity
  Roles and workflows        node   the shared roles and workflows
  People                     node   who is in the workspace, their roles
  Settings                   node   today's sections less those that become nodes: Access, Channels, Own tokens, Machine
[Project switcher: Foreman v]              (group head; one project at a time)
  Sprints                    node   project page: Work, Needs you, active and planned sprints, finished folded
    Sprint 58 (active)       node   tabs: Tasks (List | Board) | Activity | Checks and releases
      FOR-257 ...            node   tabs: Overview | Changes | Checks | Activity
      (tasks under way and tasks that need you, then "All N tasks")
    Sprint 59 (planned)      node   closed until opened
    Finished sprints         node   the list of finished sprints, a page
  Backlog                    node   tabs: Backlog | Findings
  Activity                   node   the project's stream (was a tab of the project page)
  Tests                      node   tabs: What must be tested | Suites | Tiers
  Docs                       node   the project's documents; its own tree is inside the page
  Resources                  node   tabs: Now | Waits
  Statistics                 node   how agents do over many sprints
  Settings                   node   tabs: General | Workflow | Roles | People (as today)
  Code                       open   not decided (question 9)
  History                    open   not decided (question 9)
[your name]                                (foot: who you are, sign out)
```

Today's workspace settings page also holds the shared roles and workflows,
People and the runners; in the tree they are the nodes Roles and workflows,
People, and Machines and workers.

### Every view of the direction, and its place

| View (as the direction names it) | Level | Node or tab | Drawn in |
|---|---|---|---|
| Board and sprints | project, sprint | Sprints (node, the project page); each sprint a node; the board is the sprint's Tasks tab, as Board | 01, 08 |
| Backlog | project | Backlog (node), tabs Backlog and Findings | the tree |
| Activity | project, sprint, task | project: Activity (node); sprint and task: an Activity tab (one stream at three depths) | the tree, 04, 08 |
| Statistics (agents over many sprints) | project | Statistics (node) | the tree |
| Tests | project; task | Tests (node), tabs What must be tested, Suites, Tiers; a task's Checks tab links to them | the tree, 04 |
| Docs (and later the spec editor) | project | Docs (node); the documents' own tree is in the page | the tree |
| Resources | project; workspace | project: Resources (node); the server's and the workers': a tab of Machines and workers | 06, 07 |
| People | workspace; project | workspace: People (node); project: Settings, tab People | the tree |
| The manager | project, sprint | the side bar on the right; on a task, the agents' | 01, 04 |
| Settings | workspace; project | Settings (node) in each group | the tree |
| Projects | workspace | Needs you and projects (node); one project at a time through the switcher | the tree |
| Shared roles and workflows | workspace | Roles and workflows (node) | the tree |
| Machines and the workers on them | workspace | Machines and workers (node) | 07 |
| The sprint's workflow: its checks and releases | sprint | the sprint's Checks and releases tab | 08 |
| The task (v7) | task | node under its sprint when under way or needing you; tabs Overview, Changes, Checks, Activity | 04, 05 |
| A view of the code (open) | project | Code, not decided | the tree |
| The repository's history (open) | project | History, not decided | the tree |

### What never appears in the bar

Long lists stay on their pages: backlog items and findings; finished sprints
one by one (one "Finished sprints" node leads to them); a sprint's tasks
beyond those under way or needing you (an "All N tasks" line leads to the
sprint); activity lines; tests and suites; documents; commits, branches and
tags; workers; resources one by one; people; and a page's tabs. Planned
sprints appear, closed, up to the five the v7 caps a planned list at; more
are on the project page.

A task under the active sprint is in the bar while it is **under way**
(running, waiting, paused at a step) or **needs you**. With `parallel_tasks`
places that is at most a handful; the line is capped at eight, then "All N
tasks". Its dot is its status (blue running, gold needs you, grey waiting or
paused). A task that is not in the bar selects its nearest node: a queued or
done task selects its sprint, a finished sprint's task "Finished sprints", a
backlog item "Backlog".

## How the views link

- **Task and sprint:** the path line and the tree; a sprint's card or row
  opens the task; a task's facts name its sprint.
- **Task and requirement:** a task's "Rests on" (ADR-0041) opens the document
  at its heading in Docs; a document shows the tasks that named it.
- **Test and task:** in Tests, a requirement shows the tasks that touched it
  and the last run's result; a task's Checks names the tests and suites it ran
  and opens each in Tests.
- **Resource, task and worker:** a resource's holder and waiters open their
  tasks (06); a waiting task names the resource and its holder and links to
  it (04, 08); a worker's line names its task (07), and a task names its
  worker.
- **Finding and task:** a finding opens the task that reported it and the task
  that fixes it (v7, ADR-0045).
- **History and sprints:** a finished sprint's tag opens its commit in
  History; a merge commit opens its task.
- **Needs you and Activity:** each line opens the task or sprint it is about.
- **The manager** names tasks, sprints and resources as links in its replies.

## On a phone

- The bar is a **drawer** (03): the menu button at the left of the strip
  opens it over the page, on a dimmed page; it closes on a choice, its ×, a
  tap outside, or Escape. Its rows are 36px for a finger.
- The strip keeps the menu button, the mark, the Work dot (its line on a
  tap, as v7) and the side bar toggle.
- **The path line is always shown**: with the tree in a drawer, it is the
  only "where am I" on the page.
- Tables scroll inside their own container (v7); a board's columns stack.

## Questions for the owner

Each with Claude's recommendation. Answer by number; "as recommended" is fine.

1. **The path line on a wide screen** (compare 01 with 02, 04 with 05).
   *Recommendation: keep it on every width.* The drawings show the tree is
   enough only for a page that is a node in the bar; a queued task, a
   finished sprint's task or a backlog item selects only an ancestor, and
   then the page alone does not say where it is. It costs one 12px line.
   Alternatives: show it only when the page is not itself in the bar; or drop
   it on a wide screen.
2. **Which tasks the tree lists under the active sprint.** *Recommendation:
   those under way or needing you, capped at eight, then "All N tasks".*
   Alternatives: none (the sprint node only); every task (a long list in the
   bar, against the rule).
3. **Planned sprints in the tree.** *Recommendation: yes, closed, up to
   five; finished sprints never one by one.*
4. **The Workspace group always at the top of the bar.** *Recommendation:
   yes, five short nodes, so machines, people and settings are one click
   from anywhere.* Alternative: fold it behind the mark, leaving the bar to
   the project.
5. **The project switcher.** *Recommendation: one project at a time (the
   starting point); its menu lists each project with its Work line and its
   Needs you count, and "All projects" for the workspace's home.*
6. **Hiding the bar on a wide screen.** *Recommendation: a control at its top
   hides it, remembered per browser; no icon-only rail (the nodes are words,
   not icons).*
7. **The project's page.** *Recommendation: the node "Sprints" is the project
   page (Work, Needs you, the sprint queue), and the project's Activity
   becomes a node of its own rather than a tab of that page; Backlog and
   Settings become nodes instead of buttons in the title row.* This revises
   the v7 structure (project tabs Sprints and Activity, ADR-0020) and goes
   into the v7 README if approved.
8. **Docs.** *Recommendation: one node; the documents' own tree is a column
   inside the page, never in the bar; the spec editor, if it grows, is
   reached from there or is its own app.*
9. **The code and the repository's history** (open in the direction).
   *Recommendation: one node, "Repository", with tabs Files and History
   (branches, commits, merges, the tags of finished sprints), when either is
   built; until then neither is in the bar.* Alternative: two nodes, Code and
   History, as the drawings show them now.
10. **Where the server's and the workers' resources are managed.**
    *Recommendation: at the workspace, a tab of Machines and workers; a
    project's Resources lists its own and those of the server and workers it
    names (06), so a project's waits are read in one place.*
11. **Statistics.** *Recommendation: a project node now; a workspace-wide
    view later, as a tab of the workspace's home, if wanted.*
12. **The Backlog node's count.** *Recommendation: in gold, the filed work to
    accept plus the S1 and S2 findings to decide (what needs you there); no
    count of accepted work.*
13. **Why a task waits** (ADR-0051, open question 5, the board's wording).
    *Recommendation: on the card and in the task's status band, not only on
    hover: "Waiting · Test", then "Staging environment in use by FOR-258 ·
    since 14:06"* (08, 04). The Work line names each running task up to three
    ("Working · FOR-257 Develop, FOR-258 Test, FOR-259 Review · 1 waiting")
    and counts beyond ("Working · 5 tasks · 2 waiting").
14. **The manager at workspace level.** *Recommendation: still none (v7); the
    strip has no side-bar toggle there.*
15. **People.** *Recommendation: workspace People is a node; a project's
    people stay a tab of its Settings, as today.*

## Next

When the owner has answered, the agreed tree and frame go into
`docs/design/dashboard-v7/README.md` (or a v8 reference, if the owner prefers),
then one view at a time is built from its mockup, as the direction orders.

## To click through it

`prototype.html` joins the drawings into one thing to use (added by hand on
2026-12-07, after the owner asked for it): the tree opens and closes, its
entries and the links load the drawings, a view that is not drawn shows its
place and its path, the project name opens the switcher, the menu button
opens the drawer, and two switches above it change the width (desktop or a
phone's 390) and turn the path line on and off. Files 02, 03 and 05 are the
same pages as 01 and 04 here, since the switches decide. Serve the directory
and open it (a file opened from disk cannot load the others):

    python -m http.server 8765 --bind 127.0.0.1

It changes no drawing: `prototype.js` loads each one and answers clicks.

