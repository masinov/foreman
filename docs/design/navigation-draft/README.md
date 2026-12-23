# Navigation draft: the tree, and every view in it

> **Decided on 2026-12-23 by Claude, as Foreman's steward, for the owner to
> confirm or change.** The owner's words, of 2026-12-22: "You are to be the steward of Foreman until 9 in the
> morning, moving it forward towards the generally agreed direction [...]
> Decisions that I would be prompted to take will be approved by yourself
> (unless ABSOLUTELY critical [...]) following your own advice and
> recommendation."
>
> - **Decided, each as recommended or proposed below:** questions 1 to 18, 20,
>   21, 23, 24 and 26 to 30. On question 9: until files or history are built,
>   neither is in the bar.
> - **Waiting for the owner,** since nothing is built on them yet: 19 (goals),
>   22 (links between projects) and 25 (systems).
> - **Decided by the owner, 2026-12-22:** 31 (the command step's fields).
>
> The owner may revise any of them, one without the others. The questions and
> their alternatives are kept below as they were asked, so where one says that
> it is not decided, or that the frame is not approved, this note is the later
> word. The decisions are recorded in
> `docs/directions/the-views-as-one-system.md` (2026-12-23).

- Status: **decided except 19, 22 and 25** (drawn by FOR-255, 2026-12-07;
  decided 2026-12-23, FOR-338). The agreed frame and tree are in
  `docs/design/dashboard-v7/README.md` ("Structure"), which is the authority
  for the dashboard (ADR-0020): where this file differs from it, it is right.
  The drawings here are the reference for each view it points to. The lines
  "Draft: ..." in the drawings, and the nodes Code and History, are not part
  of the product.
- Direction: `docs/directions/the-views-as-one-system.md`, to its entries of
  2026-12-07 ("Go with your recommendations").
- Resources and several tasks at once: ADR-0051 (decisions 8 and 9) and
  `docs/proposals/2026-12-07-several-tasks-at-once.md` §9.
- The views of ADR-0053 (a task's timeline, a workflow as a graph, a sprint's
  workflow, notes) and questions 16 to 30 were added by FOR-264 on
  2026-12-08.
- The workflow editor's command-step fields (`15-workflow-editor-command.html`)
  and question 31 were added by FOR-305 on 2026-12-15; the owner approved
  those fields (only the fields, not the navigation frame around them) on
  2026-12-22 with the inline missing-command message `"Enter the command this
  step runs."`.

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
| `09-task-timeline.html` | A task's timeline: its visits, who made each move, the facts in two groups, what each step was given (ADR-0053, decisions 2 and 3) |
| `10-workflow-graph.html` | The project's workflow as a graph, in Settings, Workflow, with one task's path laid over it (ADR-0053, decisions 1, 2 and 4) |
| `11-sprint-workflow.html` | A sprint's workflow: its tasks, the check after them, the fix task a failed check created, the way back, and where the sprint is now (ADR-0053, decisions 1 and 5) |
| `12-project-notes.html` | Notes beside findings: a tab of Backlog, where a person keeps a note, makes a fix of it or discards it (ADR-0053, decision 7) |
| `13-worker-notes.html` | A machine's page (a worker), with the notes about it (ADR-0053, decision 7) |
| `14-resource-notes.html` | A resource's page, with the notes about it (ADR-0053, decision 7) |
| `15-workflow-editor-command.html` | The workflow editor with a command step selected: `Command` (one line) and `Time limit, seconds`, plus the inline error when saved without a command (ADR-0053, decision 4; FOR-305 — **fields approved by the owner, 2026-12-22**) |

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
  Projects     node   workspace home: needs you across projects, projects, milestones
  Machines and workers       node   tabs: Workers | Resources of the server and workers | Activity
  Roles and workflows        node   the shared roles and workflows
  People                     node   who is in the workspace, their roles
  Settings                   node   today's sections less those that become nodes: Access, Channels, Own tokens, Machine
[Project switcher: Foreman v]              (group head; one project at a time)
  Sprints                    node   project page: Work, Needs you, active and planned sprints, finished folded
    Sprint 58 (active)       node   tabs: Tasks (List | Board) | Activity | Checks and releases
      FOR-257 ...            node   tabs: Overview | Timeline | Changes | Checks | Activity
      (tasks under way and tasks that need you, then "All N tasks")
    Sprint 59 (planned)      node   closed until opened
    Finished sprints         node   the list of finished sprints, a page
  Backlog                    node   tabs: Backlog | Findings | Notes
  Activity                   node   the project's stream (was a tab of the project page)
  Tests                      node   tabs: What must be tested | Suites | Tiers
  Docs                       node   the project's documents; its own tree is inside the page
  Resources                  node   tabs: Now | Waits
  Statistics                 node   how agents do over many sprints
  Settings                   node   tabs: General | Workflow (drawn as a graph) | Roles | People (as today)
  Repository                 later  tabs: Files | History; not in the bar until either is built (question 9)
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
| Projects | workspace | Projects (node); one project at a time through the switcher | the tree |
| Shared roles and workflows | workspace | Roles and workflows (node) | the tree |
| Machines and the workers on them | workspace | Machines and workers (node) | 07 |
| The sprint's workflow: its checks and releases | sprint | the sprint's Checks and releases tab | 08, 11 |
| The task (v7) | task | node under its sprint when under way or needing you; tabs Overview, Timeline, Changes, Checks, Activity | 04, 05 |
| A task's timeline (ADR-0053) | task | the task's Timeline tab | 09 |
| A workflow as a graph (ADR-0053) | project; workspace | project: Settings, tab Workflow; the shared ones: Roles and workflows | 10 |
| Notes (ADR-0053) | project; machine; resource; step | Backlog, tab Notes; a machine's page; a resource's page; a step's "What it was given" | 12, 13, 14, 09 |
| A view of the code | project | Repository, tab Files; not in the bar until built (question 9) | not drawn |
| The repository's history | project | Repository, tab History; not in the bar until built (question 9) | not drawn |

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

## The views of ADR-0053

ADR-0053 (workflows on record) leaves its views to this draft. Each is drawn
at both widths; their questions (26 to 30) are decided, as the top says.

### A task's timeline (09): decisions 2 and 3

The task's **Timeline** tab, beside Overview. Its visits in order, numbered,
each with the step, who ran it and when. For each visit:

- **the move out of it, and who made it:** the step's own outcome ("by the
  step: its outcome failed"), a policy by its name ("by a policy:
  `merge_approval = auto`"), or a person's override, drawn on a darker band
  with the person, the reason in their words, where the outcome would have led
  and the checks it passed over;
- **the facts in two groups,** side by side on a wide screen and one above
  the other on a phone: what **the engine established** (`Engine ran`: it ran
  it and read the result; `Engine saw`: it saw it in the agent's session)
  beside what **an agent or a person said** (`Agent said`, `Person said`).
  Each fact starts with its level as a word, never only a colour;
- **what the step was given,** folded by default: each named part with its
  digest, a note by its id with whether it is kept or only reported, and
  for a deciding role, the notes only as what the working role was told.

A step **passed over by a condition** is a row of its own, dashed and not
numbered: the condition, and the facts as recorded (the commit, the changed
paths, the path group's patterns, what matched) and where the default route
went. The Merge visit lists what the merge requires and how each was met: by
the engine, by a policy, or passed over by an override, never shown as met.

### A workflow as a graph (10): decisions 1, 2 and 4

In the project's **Settings, tab Workflow**: the workflow its tasks get, its
version, and the rule that chooses it by type. Steps are nodes with their
kind (an agent and its role, a command, a gate, a merge; in a sprint's
workflow, the tasks step and the step that creates tasks, 11); edges carry
their outcome, and a condition in italics. Under the graph: a table of the
steps (kind, outcomes, caps such as `max_visits`, the resources they hold)
and what the merge requires, each fact with the level it must have. "Lay a
task's path over it" draws one task's path in gold, its visit counts on the
nodes, an override as a dashed gold edge and a step passed over as a dashed
node. On a phone the graph scrolls sideways inside its frame (as tables do)
and the table below says the same in words.

### A sprint's workflow (11): decisions 1 and 5

In the sprint's **Checks and releases** tab: the same graph for the sprint's
own workflow. The tasks step (its tasks and how many are done), the check
after it, the step that creates a fix task, the way back to the tasks, the
decision to finish (a gate under `sprint_completion`) and the close. Where the
sprint is now is drawn in blue ("now · visit 2 · running FOR-271"). Below:
its visits, as a task's timeline, and the fix task the failed check created,
with the failure it carries (the command, the end of its output, the commit),
the merges since the check last passed, and "which let it in" left unset
until someone diagnoses it.

### Notes (12, 13, 14, and inside 09): decision 7

- **Beside findings:** a tab **Notes** of Backlog (12). Reported notes wait
  for a person at the top (Keep, Make a fix, Discard); one reported wrong by
  a later agent is hidden and waits there too (Keep anyway, Discard). Kept
  notes follow (Edit, Discard). Each says what it is about (the project, a
  machine, a resource, a backend), who wrote it and in which task, its
  reason (an open finding, a date, kept), and whom it is given to.
- **On a machine's page** (13, a worker opened from Machines and workers)
  and **on a resource's page** (14, opened from Resources): the notes about
  it, with the same actions.
- **Inside a step's "What it was given"** (09): a note by its id.
- **Reported or kept** is told apart by a word and a mark: "Reported by an
  agent · not kept" with an open ring and quieter text, "Kept by [name]"
  with a filled dot. The first action on a reported note is gold, because it
  waits for you.

### The workflow editor's command step (15): ADR-0053 decision 4

In the workflow editor's step column, directly under **Done by** (where a
human gate shows *It stops for a user when*), selecting **A command**
(`_builtin:command`) shows two fields:

- **Command**: a one-line monospace text input (`spellcheck="false"`), with the
  hint *"One line, run in the task's working copy. Put a longer script in a
  file."* Sent as the step's `command`.
- **Time limit, seconds**: a numeric text input (`inputmode="numeric"`),
  placeholder `1800`, with the hint *"Empty: 1800 seconds (30 minutes). 0: no
  limit."* Sent as `timeout_seconds` (`null` when empty so the step uses the
  default, `0` for no limit, or a whole number of seconds).

When a command step is saved without a command in the form, the message
`"Enter the command this step runs."` is shown inline directly under the
**Command** field (outlined in red, `aria-invalid="true"`), and that step is
selected if another step was open when Save was pressed. The loader's own
refusal stays as it is for the text editor and the command line. Nothing else
of the workflow editor changes. (Fields approved by the owner on 2026-12-22.)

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

### Questions added on 2026-12-08 (FOR-264)

Each says what is proposed and what else could be done. None is decided:
answer by number, as for the questions above.

16. **Where usage and the backends' limits are seen** (the usage window of
    each backend, when it resets, the caps on a backend's steps at once,
    spend). *Proposed:* a tab **Backends** of Machines and workers, one row
    per backend: its window (spent or not, until when), its cap and what holds
    it now, and its spend today per project; a spent window also shows in the
    Work line and on the task that waits for it, with Try again. A project's
    Statistics keeps its own spend. *Alternatives:* a Workspace node of its
    own, "Usage"; a section of workspace Settings; only in each project's
    Statistics.
17. **Jobs that run on an outside manager** (ADR-0051 decision 9, ADR-0053
    decision 4: a command step's job followed behind the same seam). *Proposed:*
    no node; a job is shown in the step that started it (its timeline visit
    and the task's Checks: the manager, the job's id, its state, a link to the
    manager), and a resource that an outside manager decides lists its jobs on
    its resource page (as 06 shows "1 job submitted"). *Alternatives:* a tab
    "Jobs" of Machines and workers, across projects; a project node "Jobs".
18. **Finding a thing by its key and jumping to it.** *Proposed:* a find field
    at the top of the bar, also opened by a key (`/` or Ctrl+K): a key
    (FOR-246, FOR-F62, N-12, "Sprint 58") opens the thing at once; words
    search titles in the current project first, then the workspace. On a
    phone it is the first row of the drawer. *Alternatives:* in the strip,
    beside the Work menu; a command list that also runs actions (Pause,
    Approve); only the address (`/FOR-246`, question 24).
19. **Goals or milestones above sprints** (ADR-0046: the work is a tree of
    goals; ADR-0053: an instance that owns sprints is not built now).
    *Proposed:* nothing in the bar until goals are built; then a project node
    **Goals** above Sprints, whose page is the goal tree with each goal's
    tasks and sprints, and a task names its goal in its facts. *Alternatives:*
    sprints grouped under their goal inside Sprints; goals at the workspace,
    across projects, as the workspace home's "milestones".
20. **The engine's own state** (running, stopped, waiting; where it runs).
    *Proposed:* the Work menu says it in one line on every page: Working,
    Paused, Stopped, Waiting for a usage window, Waiting for you, or "No
    engine running" in red; its menu tells where it runs (the server, as a
    service), since when, its last heartbeat and the places it has taken.
    Machines and workers lists each project's engine on its machine.
    *Alternatives:* a Workspace node "Engines"; a section of the project's
    Settings; only the Work line, with the detail in Activity.
21. **What a page shows when it has nothing yet.** *Proposed:* one sentence
    that says what would be there and how it comes, and the one action that
    starts it, if there is one ("No resources yet. A step names the resources
    it needs in its workflow. Add a resource"); no pictures. The bar keeps its
    nodes even when empty, with no count. *Alternatives:* empty nodes hidden
    from the bar; a first-run page that walks through a new project.
22. **Links between projects.** *Proposed:* a task may name a task of another
    project (depends on, or relates to), shown with that project's name first
    ("Second project / SEC-12"); opening it moves the bar to that project.
    Machines, workers and the server's resources are already shared and show
    each project's use. *Alternatives:* no links across projects (a person
    writes the other key in text); a workspace view of the dependencies
    between projects.
23. **What a member with less access sees.** *Proposed:* the same tree, less
    what they cannot open (a viewer has no Settings and no People); actions
    they cannot take are not shown; Needs you counts only what they may
    decide. *Alternatives:* nodes and actions shown greyed, with who may do
    it; a separate read-only layout.
24. **The pages' addresses.** Today: `/dashboard/projects/<project>`,
    `/dashboard/sprints/<sprint id>`, `/dashboard/tasks/<task id>`.
    *Proposed:* addresses that follow the tree and use keys:
    `/dashboard/<project>/sprints/58/FOR-246`, a tab as `?tab=timeline`; a
    key alone (`/dashboard/FOR-246`) leads to its page; the old addresses
    keep working. *Alternatives:* keep today's addresses by id; short
    addresses by key only (`/t/FOR-246`), without the tree.
25. **Where systems stand in the tree** (ADR-0046: capabilities, rules and
    their functions, spanning repositories, so above projects). *Proposed:*
    a Workspace node **Systems**: each system's capabilities and rules, and
    for each, the projects and files that serve it; a project's Docs gets a
    tab with the capabilities its files serve, linking up. *Alternatives:* a
    project node "System" with only its share; inside Docs only.

Questions on the views of ADR-0053:

26. **The timeline's place** (09). *Proposed:* a tab Timeline of the task,
    beside Overview, whose Steps table stays a summary. *Alternatives:* the
    timeline replaces the Steps table in Overview; a filter of the task's
    Activity ("moves and facts only").
27. **The workflow graph's place** (10). *Proposed:* the project's Settings,
    tab Workflow, and the shared workflows in Roles and workflows, drawn the
    same way; a task's timeline links to its path on it. *Alternatives:* a
    project node "Workflow"; only from a task ("See its path").
28. **The sprint's workflow in the tab Checks and releases** (11).
    *Proposed:* keep the tab's name, since what the sprint's workflow adds to
    the tasks is its checks and its release. *Alternatives:* rename the tab
    "Workflow"; show the sprint's graph above the board in the Tasks tab.
29. **Notes' place, and whether they count in Needs you** (12).
    *Proposed:* a tab Notes of Backlog beside Findings; reported notes count
    in the Backlog node's gold count and in Needs you, as findings do.
    *Alternatives:* a project node "Notes"; reported notes not counted
    anywhere (seen when the tab is opened).
30. **The words for who established a fact** (09). *Proposed:* "Engine ran",
    "Engine saw", "Agent said", "Person said", before each fact.
    *Alternatives:* two words only ("Checked" and "Claimed"); a small icon for
    each level, explained once.

### Question added on 2026-12-15 (FOR-305)

31. **The workflow editor's command-step fields** (15). *Decided (owner,
    2026-12-22):* approved as drawn (fields, order, labels and hints) for the
    two fields directly under **Done by** when a step is **A command**
    (`_builtin:command`), with one change: when saved without a command in the
    form, the inline message at **Command** reads `"Enter the command this step
    runs."` instead of the loader's internal text; the loader's own refusal
    stays as it is for the text editor and the command line. Only these fields
    are approved; the navigation around them in drawing 15 stays an unapproved
    draft.

## Next

The agreed tree and frame are in `docs/design/dashboard-v7/README.md`. One view
at a time is built from its mockup, as the direction orders, each so that it
can be changed without the others. Questions 19, 22 and 25 wait for the owner.

## To click through it

`prototype.html` joins the drawings into one thing to use (added by hand on
2026-12-07, after the owner asked for it): the tree opens and closes, its
entries and the links load the drawings, a view that is not drawn shows its
place and its path, the project name opens the switcher, the menu button
opens the drawer, and two switches above it change the width (desktop or a
phone's 390) and turn the path line on and off. Files 02, 03 and 05 are the
same pages as 01 and 04 here, since the switches decide. The views added on
2026-12-08 are reached from the tree and the pages: a task's Timeline tab (09),
the project's Settings (10), the sprint's Checks and releases tab (11), Backlog
(12), [worker-c] in Machines and workers (13), and Staging environment in
Resources (14). The workflow editor's command-step drawing (15, added on
2026-12-15) is reached from **Edit steps** in Settings (10). Serve the directory
and open it (a file opened from disk cannot load the others):

    python -m http.server 8765 --bind 127.0.0.1

It changes no drawing: `prototype.js` loads each one and answers clicks.

The screenshots are taken from the drawings as they are (1440x900, and 390
wide at the page's full height), with `scripts/dashboard_shot.mjs` against the
directory served as above; all of them were taken again on 2026-12-08.

