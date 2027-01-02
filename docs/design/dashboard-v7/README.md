# Dashboard design v7

The UI reference for the Foreman dashboard, agreed with the owner on
2026-11-12 (ADR-0020). It replaces `docs/mockups/foreman-mockup-v6.html` as
the authority for the dashboard's structure and wording.

**The look was revised on 2026-12-26** by the owner: `docs/design/look/` says how
everything here is drawn. This file says what each page holds, does and calls
things. Where a drawing in this directory looks different from that look, the
drawing is history: see "Screens".

**The left bar, Resources and Notes were revised on 2026-12-27** by the owner:
"Second round, 2026-12-27" below wins over what the rest of this file says of
the bar, the strip, the path, Resources, Machines and workers and Notes.

**A project's pages were revised on 2026-12-29** by the owner: "Third round,
2026-12-29" below wins over everything else here, the second round included.

**The frame was revised on 2026-12-23** (FOR-338): the left bar, the strip and
the tree below replace the breadcrumb as the structure, the project page's two
tabs and the two buttons in its title row. Claude decided it as Foreman's
steward, for the owner to confirm or change, under the owner's words of
2026-12-22: "You are to be the steward of Foreman until 9 in the morning,
moving it forward towards the generally agreed direction [...] Decisions that I
would be prompted to take will be approved by yourself (unless ABSOLUTELY
critical [...]) following your own advice and recommendation." "Question N"
below is a question of `docs/design/navigation-draft/README.md`, which keeps
the alternatives; 1 to 18, 20, 21, 23, 24 and 26 to 30 are decided. **Waiting
for the owner**, and so not in this structure: goals (19), links between
projects (22) and systems (25).

Each file is one screen as a standalone page. Open it in a browser. The
pages are drawings: they show structure and wording, with inline
styles. They are **not** markup to copy. The product is built from tokens,
primitives and class-based CSS (see ADR-0020).

Text in `[square brackets]` is a placeholder for a value the drawing did not
have. It is never a literal string to render.

The screens in this directory were drawn before the left bar and before the
look of 2026-12-26. Read them for what a page holds and its wording; their top
bar, breadcrumb, project tabs and title-row buttons are history. The frame and the newer views are drawn
in `docs/design/navigation-draft/` ("The drawings of the frame and the newer
views", below).

## Screens

**For the look, every screen below is history**: its typefaces, colours, gold
outlines, dots beside a status, panels, sizes and middle dots between facts are not
to be followed. `docs/design/look/` has the drawing of each kind of page.

| File | Screen |
|---|---|
| `00-screen-map.html` | The four levels, what each page shows and does (text only; its navigation is history) |
| `01-workspace.html` | Workspace: needs you across projects, projects, recent milestones |
| `02-project-sprints.html` | Sprints, the project's page: the work's status and controls, needs you, the sprint queue |
| `03-project-backlog.html` | The backlog (a node of its own, not a tab): filed work, accepted work, plan into a sprint |
| `04-sprint-list.html` | Sprint, list view |
| `05-task-overview.html` | Task, Overview tab, with the manager side bar open (superseded for the side bar: on a task it is the agents', ADR-0029) |
| `06-manager-open.html` | Project page with the manager side bar open |
| `07-sprint-board.html` | Sprint, board view |
| `08-project-settings-workflow.html` | Project settings, Workflow |
| `09-project-activity.html` | The project's Activity (a node, not a tab) |
| `10-project-settings-general.html` | Project settings, General |
| `11-project-finished-sprints.html` | Sprints, the project's page, with finished sprints open |
| `12-task-changes.html` | Task, Changes tab |
| `13-task-checks.html` | Task, Checks tab |
| `14-task-activity.html` | Task, Activity tab |
| `15-workspace-settings.html` | Workspace settings |
| `16-identity-and-motion.html` | Motion samples; its mark, top bar options and colours are history |

### The drawings of the frame and the newer views

In `docs/design/navigation-draft/`, each at 1440 and 390 wide; its
`prototype.html` joins them into one thing to click through.

| File | What it is the reference for |
|---|---|
| `01-project-with-path.html` | The frame, and a project's page |
| `03-phone-drawer.html` | The bar as a drawer on a phone |
| `04-task-with-path.html` | A task page in the frame, a task that waits for a resource |
| `06-project-resources.html` | A project's Resources |
| `07-workspace-machines.html` | Machines and workers |
| `08-sprint-several-running.html` | A sprint's board with several tasks running, and why one waits |
| `09-task-timeline.html` | A task's Timeline tab |
| `10-workflow-graph.html` | A workflow as a graph, with a task's path over it |
| `11-sprint-workflow.html` | A sprint's Checks and releases tab |
| `12-project-notes.html` | Backlog, the Notes tab |
| `13-worker-notes.html` | A machine's page, with the notes about it |
| `14-resource-notes.html` | A resource's page, with the notes about it |
| `15-workflow-editor-command.html` | The command step's fields in the workflow editor |

`02` and `05` there draw a wide screen without the path, which was not chosen
(question 1). The nodes Code and History in these drawings are not in the bar
(question 9). What each view says is in that directory's README ("The views of
ADR-0053"). The switcher's open list is in `prototype.html`. The find field and
the Backends tab have no drawing: the words below are their reference. Tests,
Docs and Statistics have only their place in the tree so far.

## Structure

Four levels: workspace, project, sprint, task. The **bar** on the left is a
tree of them and is the navigation; the **path** in the strip says where the
page is in that tree.

### Third round, 2026-12-29

Decided by the owner (`docs/directions/one-page-per-level-one-box-per-thing.md`),
drawn in `docs/design/look/`.

```
All                                Inside a project
  Projects                           All projects      the way back
  Resources                          [project's name]  the switcher
  Roles and workflows                Sprints
  People                             Backlog           tabs: Tasks | Findings
  Settings                           Activity
                                     Settings          tabs: General | Workflow | Roles | People | Notes
```

- **A project has no Overview.** It opens on **Sprints**, which holds Needs you, the
  current sprint (goal, figures, the tasks that run, with the last thing each agent
  said), the next sprints with New sprint and their order, the last finished
  sprints, whether `main` passes its tests, the machines working for the project,
  and in the top bar the project's work (Working, Start worker, Pause). "All 10
  tasks" leads to the sprint, "All 11" to **Finished sprints**, a page inside
  Sprints with the goal and figures of each.
- **Sprints in the bar** leads to that page, also while a sprint is active. A sprint
  and a task keep it selected.
- **Addresses.** `/dashboard/projects/{id}` is Sprints. `.../sprints`, which was the
  list, leads to it, and addresses linked before keep working.
- **A sprint's title is on its page,** above its goal; the top bar has the way back.
  Under way, To do and Done are groups of one list.
- **A task** keeps its five tabs. What its running step is doing is on that step's
  row, and there is no "Now" beside it.
- **Overview** is the name of a task's first tab and of nothing else.

### Second round, 2026-12-27

Decided by the owner (`docs/directions/resources-navigation-and-text.md`), drawn
in `docs/design/look/`.

```
Workspace                          Inside a project
  Projects                           All projects      the way back
  Resources                          [project's name]  the switcher
  Roles and workflows                Overview
  People                             Sprints
  Settings                           Backlog           tabs: Tasks | Findings
                                     Activity
                                     Settings          tabs: General | Workflow | Roles | People | Notes
```

- **One level at a time.** The bar never shows the workspace's pages and a
  project's together, and nothing in it hangs under another entry. A sprint
  selects Sprints, a task the same, a finished sprint too.
- **Overview** is the project's page: the active sprint's tasks under way (not the
  queued and finished ones; "All tasks" leads to the sprint), the next sprints,
  the last finished ones, and at the right Needs you, the machines working for
  the project and whether `main` passes its tests.
- **Sprints** leads to the active sprint, or to the list of sprints when none is
  active. The list has the active, the planned and the finished ones.
- **Resources is a workspace page of compute:** machines and clusters, with their
  CPU, memory, GPUs and free disk, the workers on each and what each is doing, and
  how much of each backend's limits is used. A machine has a page. A project's
  Settings say which machines it may use. A project has no Resources page: what a
  step waits for (a lock, a full test run, a limit) is said on the task that waits.
- **Notes is a tab of the project's Settings,** and a machine's notes are on the
  machine's page. A reported note that waits for a person is in Needs you.
- **Findings** stays a tab of the backlog.
- **The Manager** stays a side bar. It is put in charge of a goal from its
  conversation (`docs/proposals/2026-12-27-the-manager-as-steward.md`).

It is built in three sprints: the layout on every page, then the manager, then
Resources (the last two changed places on 2027-01-02). Until the last, Resources leads to what Machines and workers shows
today, in the new layout.

### The frame

- **The bar** (its size and lines are the look's), from the
  top: the wordmark, which leads to the workspace's home, and the control that
  hides the bar; the find field; the **Workspace** group; the project's name,
  which is the switcher, and the project's tree; at its foot, who you are
  signed in as, with sign out. It scrolls on its own. Hidden, it is gone, with
  no rail of icons, and that is remembered per browser (question 6). The
  strip's menu button brings it back, as on a phone (the draft did not say
  how; added when this was written down).
- **The find field** (question 18) is also opened by `/` or Ctrl+K. A key
  (FOR-246, FOR-F62, N-12, "Sprint 58") opens the thing at once; words search
  titles, this project's first, then the workspace's.
- **The switcher** (question 5): the bar shows one project at a time. The
  project's name heads its tree as a plain row, not a boxed control. It opens a
  list of the projects, each with its Work line and its Needs you count, a
  field to find one, and All projects.
- **The strip** (over the page, joined to the bar's line) holds the path at its left
  and, at its right, the **Work** menu and the **Manager** or **Agents**
  toggle. On a workspace page the Work menu is the workspace's ("Working on 4
  tasks in 2 projects") and there is no toggle.
- **The path** (question 1) is there on every page and at every width: on
  a project's pages it starts at the project ("Foreman / Sprint 58 /
  FOR-260"), on a workspace page at the workspace ("Workspace / Machines and
  workers"). Each step is a link but the last, which is the page itself.
- **On a phone** (up to 760px) the bar is a **drawer**: the menu button at the
  left of the strip opens it over the dimmed page, and a choice, its ×, a tap
  outside or Escape closes it. Its rows are 36px and the find field is its
  first row. The strip keeps the menu button, the wordmark, the Work dot (its
  line on a tap) and the toggle; the path has a row of its own under them. The
  side bar is a sheet over the whole page, closed by its ×, and the drawer and
  the sheet are never open at once.

### The tree

A **node** is a place: it has an address and a path, and is selected in the bar
when it is shown. A **tab** changes what a page shows; it is never a place and
never in the bar.

**A node appears in the bar only when its page exists**, and a tab only when
there is something behind it. The tree below is the whole of what is agreed,
not what is built: until a node's page is built, what it will hold stays where
it is today.

```
Workspace
  Projects               the workspace's home
  Machines and workers   tabs: Workers | Resources | Backends | Activity
  Roles and workflows    the shared ones
  People
  Settings               Access, Channels, Own tokens, Machine
[project's name]         the switcher
  Sprints                the project's page
    Sprint 58 (active)   tabs: Tasks | Activity | Checks and releases
      FOR-257 ...        tabs: Overview | Timeline | Changes | Checks | Activity
      All N tasks        leads to the sprint
    Sprint 59 (planned)  closed until opened
    Finished sprints     their list, a page
  Backlog                tabs: Backlog | Findings | Notes
  Activity
  Tests                  tabs: What must be tested | Suites | Tiers
  Docs                   the documents' own tree is inside the page
  Resources              tabs: Now | Waits
  Statistics
  Settings               tabs: General | Workflow | Roles | People
```

- **Tasks in the bar** (question 2): under the active sprint, those under way
  (running, waiting, paused at a step) or needing you, at most eight, then "All
  N tasks". A task's dot is its status, which the bar has no room to say in a
  word: blue running, amber needs you, red blocked, grey waiting or paused. Planned sprints are there, closed, up to five (question 3).
- **A page that is not in the bar** selects its nearest node: a queued or done
  task its sprint, a finished sprint's task Finished sprints, a backlog item
  Backlog. The path says the rest.
- **What never appears in the bar:** a page's tabs, and long lists: backlog
  items, findings and notes; finished sprints one by one; a sprint's other
  tasks; activity lines; tests and suites; documents; commits, branches and
  tags; workers; resources one by one; people. Each stays on its page.
- **The repository** (question 9): once its files or its history are built, one
  node, Repository, with tabs Files and History. Until then neither is in the
  bar.
- **Counts:** amber for what needs you, quiet for the rest. Projects counts
  Needs you across projects. Backlog counts the filed work to accept, the S1
  and S2 findings to decide and the reported notes (questions 12 and 29), never
  accepted work.
- **Empty** (question 21): a node whose page exists stays in the bar when it
  has nothing yet, without a count, and its page is one sentence that says what
  would be there and how it comes, with the one action that starts it. No
  pictures.
- **Less access** (question 23): the same tree without what a member cannot
  open (a viewer has no Settings and no People). Actions they cannot take are
  not shown, and Needs you counts only what they may decide.
- **Addresses** (question 24) follow the tree and use keys:
  `/dashboard/<project>/sprints/58/FOR-246`, a tab as `?tab=timeline`. A key
  alone (`/dashboard/FOR-246`) leads to its page, and the older addresses keep
  working.

### The pages

- **Workspace** is the only level that spans projects. No manager here
  (question 14). Its home, Projects, has Needs you across projects, the
  projects and recent milestones.
- **Machines and workers** has the machines and what each worker does; the
  resources of the server and the workers (question 10); and each backend's
  usage window, cap, what holds it and its spend today per project, on
  **Backends** (question 16). It also lists each project's engine on its
  machine (question 20). A machine's page has the notes about it.
- **Sprints** is the project's page (question 7): Work, Needs you, the sprint
  queue. It has no tabs, and its title row has no buttons to other pages.
  The queue comes first, then the last finished sprints under the same columns,
  with a link to all of them. New sprint is at the right of the title.
- **Activity**, the project's, has no tabs, so its filter
  (All | Sprints | Pauses and blocks | Worker) sits on a line of its own under
  the title.
- **A tab's own controls** sit on the tab line at its right, never in a
  heading row under it; a heading stays only where it marks one group off
  from another (owner, 2026-11-24).
- **Backlog** has three tabs. **Backlog** has `New task` on the tab line. Its
  tables show each task's `Key` column alongside its title, and the
  sprint page's wide "Add from backlog" picker aligns task keys, loads up to 100
  tasks per page with search, puts `Load more (N remaining)` at the bottom of
  the scroll list, and keeps a steady count in the dialog footer without `Show
  fewer` (owner, 2026-12-01). **Findings** counts the open ones on the tab, with
  `Report finding` on the tab line: one dense list ordered open first then by
  severity, with search, state, severity and `Only escapes` filters, expandable
  row details, multi-select acceptance into a single new fix task,
  decline/duplicate/severity/undo and escape/check dialogs; read-only viewers
  see no controls (ADR-0045 section 6). **Notes** (question 29) has the
  reported notes that wait for a person first (Keep, Make a fix, Discard), then
  the kept ones (ADR-0053 decision 7).
- **Resources** lists the project's own and those of the server and the
  workers it names, each with its number, who holds it and who waits. A
  resource's page has the notes about it, and the jobs when an outside manager
  decides its use (question 17); there is no node for jobs.
- **Docs** is one node; the documents' tree is a column in the page, and a spec
  editor would be reached from there or be its own app (question 8).
  **Statistics** is the project's (question 11).
- **Settings**, the project's, has the tabs General, Workflow, Roles and
  People (question 15). Workflow draws the workflow as a graph, and a task's
  timeline links to its path on it; the shared workflows are drawn the same
  way in Roles and workflows (question 27).
- **Sprint** has its goal (four lines, then "Show all") under its title,
  then three tabs, with its details (state, work, tasks, spend) in a column beside
  Tasks and Activity: Tasks, as a list or a board (one column
  per workflow step, with Queued first and Done last), Activity, and Checks
  and releases, the sprint's own workflow as a graph with its visits
  (question 28).
- **Task** shows the pending decision first, then five tabs: Overview,
  Timeline, Changes, Checks, Activity. Timeline (question 26) is its visits,
  who made each move and the facts each rested on; the Steps table stays the
  summary. A job on an outside manager is shown in the step that started it,
  there and in Checks (question 17). Overview is the steps, the description and
  the acceptance criteria as filed (formatted), and every detail beside
  them at once, including any findings the task fixes and findings reported
  while it ran. It has no checks summary and no "More details" (owner,
  2026-11-22): the Steps table and the Checks tab say it.
- **Manager** is one conversation per project. It is a side bar on the
  right of a project's pages and its sprints, toggled from the same place in
  the strip, and it stays open as you move. It proposes changes; nothing
  happens until the person confirms. Its finished replies are
  formatted text; your own messages stay as typed.
- **Agent** is the same side bar on a task page (ADR-0029, owner
  2026-11-17): the conversation with the agents doing that task. Its steps
  in order, what each said and did, followed as a running step prints, what
  a person told them, and the box to tell the agent something, saved for its next step ("Save for next step"; the running step is not interrupted, owner 2026-11-30). It is closed
  until the user opens it, and stays as the user left it, on every task and
  the next visit, remembered apart from the manager's (owner, 2026-11-24).
- **Work** (ADR-0043, owner 2026-11-26) replaces the engine on the page. A
  user holds the work, not a program. Its status line is one short line
  with no person's name in it, the same on the project page's Work row, the
  sprint's Details and title row, the strip's Work menu (at phone width only
  its dot), the switcher's list and the workspace's projects table: "Working on FOR-65
  Develop, 1 paused", "Pausing, Develop finishing", "Stopping Develop",
  "Paused since 14:02", "Stopped since 14:02", "2 paused", "Blocked since 14:02",
  "Workspace blocked", "Ready to finish", "Waiting", "Waiting for a usage
  window", "Waiting for you", "Not started". Who, why and when are its detail:
  on hover, and on a tap.
  - **Several tasks** (question 13): it names each running task up to three
    ("Working on FOR-257 Develop, FOR-258 Test and FOR-259 Review, 1 waiting") and
    counts beyond ("Working on 5 tasks, 2 waiting"). The strip may leave out
    the steps for room.
  - **The engine's own state** (question 20): "No engine running", in red, when
    none runs a project with work to do. The menu tells where the engine runs,
    since when, its last heartbeat and the places it has taken. A spent usage
    window is also said on the task that waits for it, with Try again
    (question 16).
  - **Pause** lets a running step finish, then nothing after it starts;
    **Stop** (red words on an ordinary button) cuts the step, which runs again on
    Resume, and is offered only while a step runs; **Resume** lifts pauses.
    No question is asked before Pause, Stop or Resume on one task; the toast
    names the tasks ("Resumed FOR-66 and FOR-67."). On a sprint or the
    workspace ("Pause all", "Stop all", "Resume all") they act on each task
    in it, and "Stop all" asks first (owner, 2026-11-30).
  - **Confirmations and danger** (owner, 2026-11-30): an action that cannot
    be undone (Delete a task or sprint, Cancel a sprint, remove or reset a
    role or workflow) is confirmed with a red button; Stop all, Finish
    sprint and Decline in the backlog ask before they act. Every dialog closes
    by its ×, by a click outside it and by Escape, unless a request it sent is
    still running.
  - **Block** holds a task, a sprint or the workspace, with a reason, until
    Unblock where it was set. A sprint's Block is in its More; Unblock is
    beside its title. A task under a block shows a disabled "Sprint
    blocked" or "Workspace blocked" in place of Resume.
  - **Start worker** starts that engine, and appears only beside "No engine
    running": a fault to fix, not a switch for the work. Its label, and the
    older sentences that say "worker" for a project's engine, are as the
    product has them; question 20 does not rename them. **Start sprint** replaces Activate.
- **The workflow editor's command step** (owner, 2026-12-22; fields approved in
  `docs/design/navigation-draft/15-workflow-editor-command.html`, fields only):
  when a step's **Done by** is **A command** (`_builtin:command`, ADR-0053
  decision 4), two stacked fields appear directly under **Done by**: **Command**
  (one-line monospace input, hint *"One line, run in the task's working copy.
  Put a longer script in a file."*) and **Time limit, seconds** (numeric input,
  placeholder `1800`, hint *"Empty: 1800 seconds (30 minutes). 0: no limit."*).
  Saving a command step without a command in the form selects that step and
  shows `"Enter the command this step runs."` inline at **Command** (while the
  loader's own refusal stays unchanged for the text editor and the command
  line). Nothing else of the editor changes.
- **Needs you** is one list of four kinds of item: accept filed work,
  approve a plan, approve a merge, unblock. It appears at workspace level
  (all projects) and project level. Two more are about sprints, not
  tasks: settle a proposed sprint order, and finish a sprint whose every
  task is done or cancelled, where a user finishes sprints. That row has a
  Finish button (owner, 2026-11-24). A sprint a user blocked is one too
  ("Blocked sprint", its reason, Unblock; ADR-0043). The workspace's own
  block is lifted from above its projects (Unblock all). Each project with
  undecided S1 or S2 findings also has one line ("N findings to decide",
  linking to the Findings tab filtered to open S1/S2; S3 and S4 never ask
  for attention, ADR-0045 section 6), and each with reported notes that wait
  for a person has one too, linking to the Notes tab (question 29).
- **Work flows one way:** filed, accepted, planned into a sprint. Foreman
  runs only the active sprint. A task an agent creates goes to the backlog.
- **History is one click away, not in the way.** The project shows the
  sprint queue (active, then planned in run order) and the last finished
  sprints under it; the node Finished sprints is their
  whole list. A sprint shows all its tasks, done last.
- **Activity is one stream at three depths:** project shows its sprints,
  the pauses and blocks put on its work and the workspace's (ADR-0043), and
  its worker (started, stopped, died), sprint shows what
  happened to each of its tasks, task shows every run and its output. Every
  list is one table, one line per row, with the same columns (owner,
  2026-11-21; `frontend/src/pages/task/ActivityTable.jsx`). By names the
  role ("Developer", "Code reviewer", "Foreman", a user); the model is on
  hover. A sprint's Activity filters by who (Everybody, each role, Foreman,
  Users) and by Problems. How well agents do over many sprints is a
  statistics view, not a line on these pages (owner, 2026-11-21).
- **A task's Status** (the sprint's task list and the task's Overview,
  owner 2026-11-24): what it is doing, and where it is under way the step,
  named as Activity and the board name it: "Running at Develop" while a step
  of it runs, "Blocked at Test" (where the step has a column or a place of its own,
  the two stand apart: "Running", "Develop"); "Waiting for merge approval", "Queued",
  "Done" and "Cancelled" as they are. A user's hold says so first
  (ADR-0043): "Pausing at Develop" and "Stopping at Develop" while the step
  still runs, then "Paused at Develop" or "Stopped at Develop", "Blocked" under
  a block on its sprint or the workspace, "Blocking at Develop" for a Block
  waiting for the step to end; who, when and why on hover. A task in
  progress waiting its turn is "Waiting at Develop" ("Foreman runs it after
  FOR-53", or "No worker runs this project.", on hover); one that waits for a
  resource says why on its card and in the task's status band, not only on
  hover: "Waiting at Test", then "Staging environment in use by FOR-258, since
  14:06" (question 13); one not started
  that waits for another, "Waiting for FOR-65". A "Run next" not started yet
  reads "Runs next at Develop" and its button is a disabled "Runs next". The
  task's Overview lists "Needed by" beside "Depends on": what holding it
  holds too. The task's Steps row says the
  same ("Waiting here", "Runs next", "Paused here") and why a step was returned to ("Waiting
  here, sent back: merge conflict", ", sent back by review", ", tests
  failed"); a gate's Attempts counts its pause and its decision as one. The
  board's columns are the stages. Elsewhere a step is named the same way
  ("Stopped at Test" in the decision and in Needs you).
- **A confirmation is a toast** (owner, 2026-11-24): after an action, its
  success sentence passes in the bottom left corner of the window on every
  page for about six seconds (a live region; a new one replaces it; it stays
  while the pointer or focus is on it; a quiet close control), and never
  moves the page's content. At phone width it spans the bottom inside the
  gutter. An error stays inline where the action failed. An approval or a
  send-back is one sentence everywhere: "Approved FOR-51. Foreman goes on
  with Merge.", "Approved FOR-51. It goes on with Merge on Resume." (a task a
  user holds), "Approved FOR-51. It waits at Merge until a worker runs.",
  "Sent FOR-51 back to Develop."
- **An active sprint whose every task is done or cancelled** says so in
  State: "Ready to finish", with "Every task is done or cancelled." on
  hover and "Finish sprint" beside the title (ADR-0037).
- **A finished sprint's State** says which commit its tag marks (ADR-0036):
  "Finished 20 Nov at 6f79f4a", with the tag's name on hover; or "Finished
  20 Nov, not tagged", with why on hover. The note is not shown on the page.
- **The project's Activity** says "Finished" for a finished sprint, with
  "3 tasks merged, tagged checkpoint-… at 6f79f4a" on hover; or "Finished,
  not tagged" in the failure colour, with why on hover (ADR-0037).
- **A picked step has one shape for every kind of step** (owner,
  2026-11-22, from a mockup): on the left what happened, in order, each
  line a time, what happened in plain words, and what it ran, wrote or
  printed, beginning with "Sent the prompt" for an agent's step; on the
  right the step's facts (Result, Why, Decided by, After, Main before, the
  commit it was about, Session, Changed, Brought in, By, Model, May use,
  Took, Spend, Next; ADR-0038), each only where it
  applies, and one button, Download the transcript. No composed summary,
  no headings per kind of step, no JSON or event names, and nothing only
  one line has. A test step's result says how many tests ran when the
  test command reported them: "1,598 passed, 1 skipped", "3 of 186
  failed" (ADR-0035), on Activity and on the Overview's Steps.
  The Checks tab's Tests detail is the sentence the step's log ends with,
  and names the tests that failed.
- **A run's story has one rule for long text** (owner, 2026-11-21): what
  someone wrote (an agent's message, a user's guidance or reason) is shown
  whole; code and what a program printed (a command the agent ran, a
  tool's result, test output, an error) show their first three lines, with
  "Show all" when there is more. Nothing is cut without a way to open it.

## Look

**Revised by the owner on 2026-12-26: see [`docs/design/look/`](../look/README.md)**
(`docs/directions/the-look.md`). It holds the colours, type, distances, shapes,
components and how each page is laid out, with drawings. Every page was
rebuilt after it in the sprint "The new look, on every page"; the older look is in
this file's history.

What stays from before:

- **Lists are capped:** Needs you 5, planned sprints 5, finished sprints 10,
  backlog 25, activity 25, each with a way to see the rest.
- **Scrollbars** are thin (8px), a grey thumb with no track, everywhere,
  the page's own included.
- A page works down to phone width without sideways scrolling. A phone is up to
  760px: there the bar is a drawer and a list's row is two lines.

## Words

Plain words, no engine jargon on the page. "Needs you", "Who decides",
"A user" or "Foreman" (owner, 2026-11-21: "user", not "person", wherever the page names someone), "Fact" and "Claim". A fact is something the engine
measured; a claim is something an agent reported (ADR-0018). Before each fact
of a timeline, who established it is said in two words: "Engine ran", "Engine
saw", "Agent said", "Person said" (question 30; there it is "Person", the one
exception to "user"). Empty states
say what is true and what happens next.

## Mark and motion

The mark is the word "Foreman" alone, set in Fraunces (`--font-logo` in
`frontend/src/styles/tokens.css`), at the top of the bar and, on a phone, in
the strip. (The F of `16-identity-and-motion.html` was not taken: the owner
disliked it, commit 1def708c.) The motion samples are in that file.

Something moves only when something is happening: the dot of the Work line while a
step runs, placeholder rows if loading
takes longer than 200 ms, a brief highlight when a task changes stage. All
motion is off under `prefers-reduced-motion`.

## What the drawings assume that the engine did not have on 2026-11-12

- A backlog that is not a sprint, with accept, decline and plan-into-sprint.
- Lists that page and filter on the server.
- A cross-project needs-you list and project milestones.
- The files changed by a task and their diff, served by the API.
- Evidence files (screenshots, recordings, traces). Phase 5; the screens say
  "none required".
- Identity. The foot of the bar shows who is acting; until a provider is plugged in
  that is the name of the access token in use.

## Spend, written one way (owner, 2026-11-24)

An amount, and the tokens shown with it, is always in figures of one width, the amount first ("$0.09, 3.5K tokens"); a zero is blank in a table column or a list row and "$0.00" in a details row or a heading. Every page writes it through `ui/Spend`.
