# The look

How every page of the dashboard is drawn, approved by the owner. This is its
third round, of 2026-12-29 (`docs/directions/one-page-per-level-one-box-per-thing.md`).
It was written anew from the rounds of 2026-12-26 and 2026-12-27
(`docs/directions/the-look.md`, `docs/directions/resources-navigation-and-text.md`):
what still holds of them is here, and what is not here no longer holds.

`docs/design/dashboard-v7/README.md` says what each page holds, does and calls
things. **Where a drawing here shows other words, or leaves something out that
dashboard-v7 or the product has, dashboard-v7 and the product win: nothing a
person can see or do today is lost.** For how pages are divided, type, colour,
distance and shape, this file wins.

The drawings are standalone pages of an invented project, Harbour. Open them in
a browser, at any width. They are not markup to copy: the product is built from
tokens, primitives and class-based CSS (ADR-0020).

## The drawings

**Of this round. A page follows its drawing in arrangement and in look:**

| File | Draws |
|---|---|
| `10-workspace.html` | Projects: every project |
| `01-project.html` | Sprints: one project |
| `23-finished-sprints.html` | All finished sprints of a project |
| `02-sprint.html` | One sprint |
| `04-task.html` | One task, its Overview tab |
| `19-backlog.html`, `06-findings.html` | The backlog's Tasks and Findings, each with one opened |
| `18-sign-in.html` | Sign in |
| `blocks.css` | What they are made of |
| `arcs-bar.svg`, `arcs-header.svg`, `arcs-sign-in.svg` | The frame's pattern |

**Of the earlier rounds.** Read them for what a page holds, and take the look
from this file and the drawings above: `03-board`, `05-timeline`, `07-settings`,
`09-components`, `11-activity`, `13-workflow`, `14-task-changes`,
`15-task-checks`, `16-task-decision-and-agent`, `17-manager`, `21-notes`, with
`look.css` and `bands.css`. `08-phone` is history: the drawings above show a
phone at 390px.

**What waits.** `12-resources` and `20-machine` wait for the Resources sprint, as
do a machine's processors, memory and disk in `10`; until then Resources is the list of
today's workers and shared resources, by the rules below. `22-manager-in-charge`, and
what shows the manager in charge in `17`, wait for the manager's sprint. How many of a
run's tests have passed so far (`01`, `02`, `04`) waits for a source: Foreman knows it when the run ends. What
has no source is left out: a page never shows an invented or an empty value.

A page with no drawing (People, Roles, a resource, a dialog) follows the rules
below and the nearest drawing.

**Built** (2026-12-29, FOR-412 to FOR-415): every other drawing, that is one page per level, and on every page the
frame with its arcs, blocks and their bands, distance, type, colour, buttons, side
bars, dialogs, the pages of a person who is not signed in, and "One thing, one box".
`frontend/src/styles/tokens.css` has the values, and
`docs/guide/dashboard-page-layout.md` says how a page is made of them. `TestTheLook`
in `tests/test_e2e.py` measures every route in a browser: the bands, the distances, the
grounds, the contrast, the arcs, that no title is cut on its first line, that a row has one gap at most, and
on a phone what is touched. `TestOneThingOneBox`, in the
same file, holds how a page is divided. FOR-415 put every page beside its drawing, or beside these rules, at 390, 1024,
1440 and 1920px on Foreman's own records.
Where the product differs from a drawing, `docs/guide/conflicts-spec-design-code.md`
says so.

## One page per level

Everything, a project, a sprint, a task: four levels, one page each. A page shows
its own things in full, and of the level below only a summary that leads there.
Two pages of one level never show the same thing. Before a page is added, say what
it holds that no other page does; if nothing, it is not added.

- **Projects** says what waits for a person everywhere and what runs in each
  project. It does not repeat what an agent said.
- **Sprints** is the project's page: what waits, the current sprint with only its
  running tasks, the next sprints, the last finished ones. A project has no
  Overview.
- **A sprint** has all its tasks.
- **A task** has its steps. Overview is the name of its first tab, and of nothing
  else.

## One thing, one box

What is on a page is a small number of things, and each looks like a separate
thing: where it begins and ends, what it is called, what belongs to it.

- **A block** holds one thing. It has a border, a radius of 8px and a ground
  lighter than the page. 20px part it from its neighbours and from the frame, on
  every side.
- **A block's title** stands on its band, 45px high, with a line under it. The band
  is the same on every block of every page: the title, then its count, and its
  actions at the right. What differs between blocks is what they hold.
- **A line** separates a title from what it names, and the parts of one block. It
  never separates the items of one list: space does.
- **What stands on the page itself:** a sprint's and a task's title, a goal, and
  tabs. Tabs are never in a block. Everything under their line belongs to the open
  tab.
- **A list is one block:** its filter is its first row, and all its groups are in
  it (Under way, To do, Done), each beginning with a band. A filter is never apart
  from what it filters.
- **What is opened from a list** is one block beside it, with its text, its
  criteria, its facts and its buttons.
- **A heading that only repeats** the page's title or the open tab goes. Its button
  joins the tabs' line.
- **Different kinds of things have different shapes; the same kind has one.** What
  waits for a person, the current work, sprints to come and gone, and facts to look
  up are four kinds. Next and Finished sprints are one kind: they stand together
  and differ in what each says of a sprint.
- **A column needs a reason.** The left one is what happens now, the right one what
  is around it. Each is as long as what it holds, and nothing is stretched to match
  its neighbour. Items of one list are never set side by side.
- **Any amount.** A page is right with none, one and many. A list that is not the
  page's own shows five and folds the rest; with none it says so in a sentence, or
  goes.

An automatic test holds the parts of this that can be measured: `TestOneThingOneBox` in
`tests/test_e2e.py`, whose rules are in `tests/one_box_support.py`. It opens every route in a
real browser, with data that fills it and with none, at 1440 and at 390px, and fails with the page and the block
on: a tab bar in a block, a filter or a pager apart from its list, a block without a title that is not
the open tab's one list, a block that holds only controls, a heading that repeats the
page's title or the tab, a block in a block, text outside every block, items side by side, and a block
taller than what it holds. A filter is whatever a person chooses with, also where the page does not
say so: each is used, and may change no block but its own.

## What waits for a person

**Needs you** is the first block of a page, on a phone too. It is the lightest one
(`#1e2329`, band `#272d35`, border `#454d59`) and the only one with white buttons,
one in each item. An item says in small text what it is and whose, then what is
asked. Without items the block is gone.

A white number marks what waits: on the block's title, on the entry of the bar that
leads there, and on the tab it is about. There is no orange and no yellow.

## The work

The current sprint, and on Projects each project that works, is a block whose title
is larger (22px): its name, its goal and its figures are one heading, on the band,
with the line under all three. Under it each running task is a blue part: its title
with Running, then its key, step, how long and where, then, on the project's page,
the last thing its agent said. A task that waits or stopped is a part without blue.

## The frame

The top bar (56px) and the left bar (232px) are near black (`#090d12`, lines
`#24394b`), with a pattern in blue. The pages' text and blocks have none.

- **Arcs:** a band of nine lines, 11px apart, that bends only in quarter circles.
  It runs along the top bar, turns at the wordmark and comes down the left bar, one
  bend as wide as the bar. The middle line is the strongest and the outer ones fade.
  `arcs-bar.svg` and `arcs-header.svg` are the tiles, laid so that the bands join.
- **Text comes first.** The pattern is dimmed to about half behind the wordmark and
  the menu, and gone behind the top bar's title, state and buttons, and at the
  bar's foot. Text on it keeps a contrast of 4.5 to 1 with the strongest line.
- **Signing in** has the same band over the whole window at twice the size (464px a
  tile, 232px on a phone), cleared behind the wordmark and the form. So have the
  other pages of a person who is not signed in.
- **On a phone** the top bar is plain and the opened menu has the pattern.

**The top bar** holds where the page is, its state in a word, and its one or two
actions; at the right Search and, in a project, Manager (Agent on a task).

- A page of the menu has its title there, 21px, and none in the page.
- A page inside another has the way there: "‹ Sprints" on a sprint, "Sprints /
  Finished sprints", and on a task the sprint's name and the task's key. A sprint's
  and a task's own title is on its page, whole, never cut.
- Where the work is stands in the page: the state says Working, not on what.

**The left bar** shows one level at a time. All: Projects, Resources, Roles and
workflows, People, Settings. In a project: All projects (the way back), its name
(the switcher), Sprints, Backlog, Activity, Settings. A sprint and a task keep
Sprints selected.

## Colour

| Token | Value | For |
|---|---|---|
| Page | `#0a0b0d` | Behind the blocks |
| Block, its band | `#101215`, `#181b20` | |
| Line | `#2b2f36` | A block's border, under a title, under the tabs |
| Raised | `#1b1e24` | Ordinary buttons, a board card, a graph's step |
| Popover | `#1b2026` | Menus, dialogs, toasts |
| Field | `#0a0b0d` | Inputs in a block |
| Running | `#131d29`, border `#263a50` | The part or the row of what runs now |
| Selected | white at 5.5 to 7.5% | The opened row; in the left bar `#17324a` |
| Text: strong, usual, secondary, quiet | `#f3f4f5`, `#d6d9dd`, `#a4a9b1`, `#868b94` | |
| Blue | `#7ab4f2` | Running, Working, and the focus ring |
| Red | `#ef7b7b` | Failed, blocked, lines removed, a disk nearly full, what cannot be undone |
| Green | `#58b98a` | Lines added |

A colour says one thing. Done, merged, passed and approved are plain text. Every
text keeps a contrast of at least 4.5 to 1 with what it stands on.

## Type

- **Hanken Grotesk** for everything, 400, 500 and 600. **Geist Mono**, 0.89 of the
  size around it, only for commits, branches, paths, commands and code. Keys,
  times, counts, durations and amounts are in Hanken Grotesk, with figures of one
  width (`tabular-nums`).
- **Fraunces** only for the wordmark, which stays exactly as it was: 18px, 600. The
  tab icon stays too.
- Foreman serves all three itself, as `woff2` files in the frontend with their
  licences. No page asks another host for anything.
- The levels, each plainly larger than the next: a page's or the work's name 21 to
  22px, 600; a running task in it 15.5px, 600; a block's title 15px, 600; text
  13.5/20; what is said of a thing 12.5px, quiet. A button is 13px, 600. Prose is at
  most 104 characters wide.
- Sentence case everywhere. No middle dot joins facts: a comma or a space does.

## Distance and shape

- 20px between blocks and to the frame (12px on a phone), 18px from a block's border
  to its text (14px on a phone). Titles, column names and the text of rows of a
  block start on one left edge.
- Items of a list are 12px apart, rows of a table 14px from text to text.
- Numbers, amounts, durations and dates that end a row are right-aligned under a
  right-aligned name. No value stands far from the one it belongs to: what is left
  over is before the last group of a row, not between a name and its state.
- The whole width of the window is used. Beside the main column the facts are 300px,
  what is opened 352px, and on Projects and Sprints the right column a third.
- Radius: 8px a block, 7px a field, 6px an item of the menu, 5px a button, 10px a
  menu, 12px a dialog and the sign-in form. Lines are 1px, the current tab's 2px.
- Only what floats has a shadow: menus, dialogs, toasts.
- Icons: one set, on a 16px grid with a 1.5px round stroke, in the colour of the
  text beside them. Navigation and buttons use them. A status never does.

Not used, by the owner's decision: progress bars, step diagrams as decoration,
summary tiles, status icons, pills, coloured side strips, orange.

## No explaining

No sentence explains a page, a block, a group or a field, unless leaving it out
would lead to a mistake (what an irreversible action does, what an empty limit
means where the field cannot say it). Not in a subtitle, a note, a hint or a
tooltip instead. What a person or an agent wrote (a goal, a description) is
content.

## Components

- **Buttons** are 28px. White (`#edeef0`, dark text) is for what a person is asked
  to do: in Needs you, in what is opened, and the one that confirms a dialog.
  Ordinary: raised, with a border. Words only: the lesser choice beside another, and
  a block's action in its band. What cannot be undone is red words on an ordinary
  button, and a red ground only on the button that confirms it. A group shows its
  two or three common actions and keeps the rest under `...`.
- **Focus** is a 1px blue border and a 3px ring of blue at 22%, on everything that
  takes the keyboard. A pressed filter looks pressed.
- **Status is a word** in its colour, beside the name or first in the row.
- **A table** names its columns once, in small quiet text (in the band, when the
  table is the whole block). What runs is a blue row, with a second line for what it
  is doing. A finished row is secondary text. A row's buttons appear on hover and
  when the keyboard is in the row; on a touch screen they are always there. They
  never move the row's other text.
- **A title** goes on on a second line before it is cut, in every list. An opened
  one is whole.
- **Steps** are in the order they happened. The running one says what it is doing on
  its own row; there is no second place for it.
- **Board**: a card is raised, radius 8px, the running one blue. An empty column folds
  to 40px with its name read downwards.
- **Side bar on the right** (Manager, Agent): 380px, from the top bar to the bottom.
- **Menus**: 30px items in a 4px padding, the shortcut at the right, what cannot be
  undone last, in red, after a line.
- **Dialogs**: 20px padding, heading 15px, buttons at the right with the white last.
  A dialog has no blocks in it.
- **Settings**: a block for each group, its fields' names and values close to each
  other. An empty limit says "No limit".
- **On a phone** the blocks follow each other in one column, Needs you first. A
  table's row is its title, then the rest under it. No page scrolls sideways; only
  code, a diff, the board and a graph scroll inside themselves. What is touched is
  at least 36px high.
