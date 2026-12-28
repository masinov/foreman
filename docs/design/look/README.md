# The look

How every page of the dashboard is drawn, approved by the owner on 2026-12-26
(`docs/directions/the-look.md`), with a **second round approved on 2026-12-27**
(`docs/directions/resources-navigation-and-text.md`, ADR-0020's amendments of
those dates). "The second round" below says what it changed; where it and the
rest of this file differ, it wins. It
replaces the "Look" of `docs/design/dashboard-v7/README.md`. That file still
says what each page holds, does and calls things, and where everything is.
**Where a drawing here shows other words, or leaves something out that
dashboard-v7 or the product has, dashboard-v7 and the product win: nothing a
person can see or do today is lost.** For type, colour, distance, shape,
alignment and how a page is laid out, these files win.

The files are standalone drawings of an invented project, Harbour. Open them in
a browser. They are not markup to copy: the product is built from tokens,
primitives and class-based CSS (ADR-0020).

| File | Draws |
|---|---|
| `01-project.html` | A project's Overview: the tasks under way, its sprints, Needs you, the machines working for it, `main` |
| `02-sprint.html`, `03-board.html` | A sprint as a list and as a board |
| `04-task.html`, `05-timeline.html` | A task's Overview and Timeline |
| `06-findings.html` | The backlog's Findings, with one open at the right |
| `07-settings.html` | Project settings, General |
| `08-phone.html` | The menu, a project, a task and the manager at 390px |
| `09-components.html` | Type, buttons, status, fields, a menu, a confirmation |
| `10-workspace.html` | Projects, the workspace's home, with machines, limits and spend |
| `11-activity.html` | A project's Activity |
| `12-resources.html` | Resources, a workspace page: machines, their workers, a cluster, the limits |
| `13-workflow.html` | A workflow as a graph and as its steps |
| `14-task-changes.html`, `15-task-checks.html` | A task's Changes and Checks |
| `16-task-decision-and-agent.html` | A task that waits for a decision, with the Agent side bar |
| `17-manager.html` | The Manager side bar, in charge of a sprint and reporting |
| `18-sign-in.html` | Sign in |
| `19-backlog.html` | The backlog's Tasks, with one open at the right |
| `20-machine.html` | A machine's page |
| `21-notes.html` | A project's Settings, Notes |
| `22-manager-in-charge.html` | Putting the manager in charge, as a card in its conversation |

**Built, on 2026-12-28** (the sprint of the second round, FOR-401 to FOR-408): `01` to
`11`, `13` to `16`, `18`, `19` and `21`, and `17` but for what is below. What they show and
the product has no source for is left out, page by page in
`docs/guide/conflicts-spec-design-code.md`.

**Waiting for the Resources sprint:** `12` and `20` (Resources has today's workers and
shared resources in the second round's frame), and the machines' figures (processors, memory,
GPUs) and the limits in `01`, `07` and `10`.

**Waiting for the manager's sprint:** `22`, and in `17`, `08` and `10` what shows the manager
in charge of a sprint: its reports, and the projects' Manager column.

`05`, `09`, `13` to `16` and `18` are of the first round: read them for what they
hold and for their components, and take the frame, the sections and the widths
from the second round's. `bands.css` holds what the second round's drawings add
to `look.css`.

A page with no drawing (People, Machines and workers, a resource's page, the
workflow editor, Notes, dialogs) follows the rules below and the nearest
drawing.

## The second round

- **One level at a time in the left bar.** In the workspace it holds the
  workspace's pages: Projects, Resources, Roles and workflows, People, Settings.
  Inside a project it holds "All projects" (the way back), the project's name,
  which is the switcher, and only that project's pages: Overview, Sprints,
  Backlog, Activity, Settings. No list of tasks or sprints hangs in it. 232px.
- **The top bar** holds the page's title (16px, 600), its state and its one or two
  actions, and at the right Search and, in a project, Manager (Agent on a task).
  A page has no second title under it. The path is there only where a page is
  inside another one (Sprints / the sprint). Search is not in the left bar.
- **Three grounds.** The left bar and the top bar `#0b0c0e`, the page `#121316`,
  a section's band `#191a1e`. Frame line `#2b2d32`, row line `#1e2024`.
- **A section begins with a band:** 38px, from edge to edge of its column, the
  section's ground between two frame lines, with its name (600), its count
  (quiet) and its actions or facts at the right. The band says where a section
  begins; rows have only the faint line. This replaces "Lines part groups" as
  the only separation, and "tinted panels" stays out for everything else.
- **The whole width is used.** There is no 1440px limit. Main column and details
  column (300 to 320px, 400px on a wide window) reach the window's edge. Columns
  are as wide as what they hold, and what is left over is shared between them, so
  no value stands far from the one it belongs to: at 1920px no gap between two
  neighbouring values of a row is wider than about 320px, except before a value
  aligned to the row's end.
- **No sentence explains** a page, a section, a group or a field, unless leaving
  it out would lead to a mistake (what an irreversible action does, what an
  empty limit means where the field cannot say it). Not in a subtitle, a note, a
  hint or a tooltip instead. An empty page keeps its one sentence. What a person
  or an agent wrote (a goal, a description) is content, not explanation.
- **A task under way has two lines:** its title, then its step and what it is
  doing or waiting for. A finished or queued one has one.
- **One thing opened from a list** (a finding, a backlog task) opens in the
  details column beside the list, not under its row and not on another page.
- **What has no source is left out.** The drawings show some figures Foreman does
  not have yet. A page never shows an invented or an empty value for them.

## The idea

The lines are the layout. The line under the top bar and the one beside the
side bar are one continuous frame, and the page's own lines join it: the line
under the tabs runs the full width of the page, the details column hangs from
it, and sections are parted by lines that run from edge to edge. Nothing is
boxed to group it. Everything else is quiet, so what needs a person stands out.

Not used, by the owner's decision: progress bars, step diagrams as decoration,
summary tiles, status icons, pills, tinted panels, coloured side strips.

## Colour

| Token | Value | For |
|---|---|---|
| Ground | `#0f1012` | The page, the side bar, the top bar, the manager |
| Raised | `#17181b` | The find field, a board card, a message, a graph's step, the sign-in form |
| Popover | `#1c1d21` | Menus, dialogs, toasts; the ordinary button |
| Field | `#0c0d0f` | Inputs |
| Hover | white at 3.5% | A row or an item under the pointer |
| Selected | white at 7% | The current item |
| Frame line | `#24262a` | The frame, tabs, sections, the details column |
| Row line | `#1b1c20` | Between the rows of a list |
| Control border | `#303238` | Buttons and fields |
| Popover border | `#33353b` | Menus and dialogs |
| Text, secondary, quiet | `#edeef0`, `#a4a7ae`, `#7e8189` | |
| Amber | `#e3a93c` | Only what needs a person |
| Blue | `#6aa5ec` | Running, and the focus ring |
| Red | `#ea7070` | Failed, blocked, and what cannot be undone |
| Green | `#58b98a` | Lines added. A result that passed is said in words, in the text's colour |

Colour marks what is not finished. Done, merged, passed and approved are plain
or secondary text. Every text keeps a contrast of at least 4.5 to 1 with what
it stands on.

## Type

- **Hanken Grotesk** for everything, 400, 500 and 600. **Geist Mono**, 0.89 of
  the size around it, only for commits, branches, paths, commands and code.
  Keys, times, counts, durations and amounts are in Hanken Grotesk, with
  figures of one width (`tabular-nums`).
- **Fraunces** only for the wordmark, which stays exactly as it was: 18px, 600.
  The tab icon stays too.
- Foreman serves all three itself, as `woff2` files in the frontend with their
  licences. No page asks another host for anything.
- Page title 21/28, 600, tracking -0.017em. Body 13.5/20. Section heading
  13.5/20, 600. Column label 12/16, quiet. A button is 13px, 500; a small one
  12.5px. Prose 13.5/22, at most 70 characters wide.
- Sentence case everywhere. A middle dot does not join facts: they are parted
  by space (16px), or written as a sentence.

## Distance and alignment

- Steps of 4px: 4, 8, 12, 16, 24, 32.
- **One left edge.** The title, the tabs, headings, column labels and the text
  of rows all start 24px from the frame (16px on a phone). A row's hover or
  selected ground reaches 12px beyond its text on both sides, with an 8px
  radius, and the lines beside it give way.
- Numbers, amounts, durations and dates that end a row are right-aligned under
  a right-aligned label.
- Top bar 48px, side bar 248px, its rows 30px. Tabs 40px. List rows 40px (44px
  with a button in them, 48px in settings), their header 32px. A phone's rows
  are as tall as their two lines, and a control there is at least 36px high to
  the touch.
- The title block has 28px above and 24px below it. A section has 18 to 24px
  above its heading.
- The lines run to the page's edge at every width: the window's edge, or the
  browser's own scrollbar on a page that scrolls. What stands between them is
  at most 1440px wide, from the left.

## Shape

- Radius grows with the thing: 4px code and check boxes, 6px a small button and
  a menu's item, 7px buttons, fields and the side bar's items, 8px board cards
  and rows, 10px menus and messages, 12px dialogs and the sign-in form.
- Lines are 1px; the current tab has a 1.5px line in the text's colour that
  covers the line under the tabs.
- Only what floats has a shadow: menus, dialogs, toasts.
- Icons: one set, drawn on a 16px grid with a 1.5px round stroke, in the colour
  of the text beside them or quieter. Navigation and buttons use them. A status
  never does.

## Components

- **Buttons** are 30px, small ones 26px. Primary: `#edeef0` with dark text, and
  at most one in a view (in a list of things to decide, the first). Ordinary:
  popover ground and a control border. Ghost: words only. What cannot be undone
  is red words on an ordinary button, and a red ground only on the button that
  confirms it. A group shows its two or three common actions and keeps the rest
  under `...`.
- **Focus** is a 1px blue border and a 3px ring of blue at 22%, on everything
  that takes the keyboard.
- **Status is a word** in its colour: blue Running, amber and 500 for what needs
  a person, red and 500 Blocked or Failed, quiet for Queued, Waiting and Done.
  One 7px dot stays, in the top bar beside the Work line, where there is no
  column to say it. The side bar's tasks may keep a dot where they have no room
  for the word, with the word as their accessible name.
- **A list** has one header line, faint lines between rows and none after the
  last. A finished row is in secondary text. A row's buttons appear on hover and
  when the keyboard is in the row; on a touch screen they are always there. They
  never move the row's other text and are never cut off.
- **Details column**: 320px (288px on a sprint) beside a page's main column,
  from the tabs' line down to the end of the page, label 84px and value. Groups
  are parted by a line across the column. Below 1100px of page it goes under the
  main column; on a phone a sprint's is a tab, Details.
- **A decision** stands between the title and the tabs, between two lines: what
  is asked in amber, why in one line, the buttons at the right.
- **Board**: columns parted by frame lines, not grounds. An empty column folds
  to 40px with its name read downwards. A card is raised, radius 8px.
- **Side bar on the right** (Manager, Agent): 380px, from the top bar to the
  bottom, the page's ground, a frame line at its left.
- **Menus**: 30px items in a 4px padding, the shortcut at the right, what cannot
  be undone last, in red, after a line.
- **Dialogs**: 20px padding, heading 15px/600, buttons at the right with the
  primary last.
- **Settings**: a group's name and a sentence about it at the left (272px), its
  fields at the right, one line each. An empty limit says "No limit".
- **On a phone** a list's row is two lines: the title, then its key, step and
  status. No page scrolls sideways; only code, a diff, the board and a graph
  scroll inside themselves.

## Words the drawings changed

- A finding's row shows one line of its text; the row opens to the whole of it.
- Activity is grouped by day, with the time at the left, and a sprint's whole
  title is shown, never cut at a colon.
