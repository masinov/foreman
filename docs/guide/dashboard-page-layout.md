# How a dashboard page is laid out

`docs/design/look/README.md` says how a page looks. This is what to build one
from, in `frontend/src/ui/`, so that its blocks, their bands and the distance
between them come out right without a rule of its own.

    <Page>
      <PageHead title="Backlog" state={…} actions={<Button …/>} />
      <Tabs label="Backlog" items={…} controls={<Button …/>} />
      <WithDetails details={<DetailsGroup title="Sprint">…</DetailsGroup>}>
        <NeedsYou projectId={…} />
        <Section title="Requests" count={3} actions={…}>…</Section>
      </WithDetails>
    </Page>

## A page from blocks

1. Say what things the page holds. **One thing is one block**, and a block is a `Section`
   (`NeedsYou`, `WorkBlock`, `DetailsGroup`, `SettingsSection` and `OpenedGroup` are made
   of it or look the same).
2. Give each block a `title`: a name of what it holds, with its `count` and, at the right of
   the band, its `actions`. Only the open tab's one list has no title: the names of its
   columns are its band. A title that repeats the page's or the tab's is not written.
3. Put them one under the other in `Page`, or what happens now in `WithDetails` and what is around
   it in its `details`. The distance between blocks is theirs (`--block-gap`). Give no block
   a margin.
4. On the page itself, outside every block, stand only the title and the goal of a sprint or a task (`PageHead`
   with `titleOnPage`, `TitleRow`), the `Tabs`, a notice, and what saves a form of several blocks. The
   sentence of a list with nothing in it (`.empty`) is in the list's block, under its filter.
5. A block is never in a block. What a block has parts of are its rows, or a line between two of them.
6. Add the route to `TestTheLook.ROUTES` in `tests/test_e2e.py` ("Checking it", below). `TestOneThingOneBox`
   opens it without being told.

Which component for what:

| What it is | Made of |
|---|---|
| a list with a filter, groups or both | one `Section` with a `label`, and in it, in this order: `ControlLine`, a `Group` for each group, the `.empty` sentence, `ListPager` |
| what is opened beside a list | `WithOpened`, with one `OpenedGroup`; its criteria, facts and buttons are each a `Part` of it |
| what is picked under a list (a task's step) | one `Section`, its facts an `aside` in it |
| a choice that changes more than a list (which task's path is laid over a workflow) | an action of the band of one `Section`, which holds all that it changes, each part a `Group` |
| a button that makes something new in the open tab | `controls` of `Tabs`, or `TabControls` from inside the tab |

    <Section label="Findings">
      <ControlLine label="Filter findings">…</ControlLine>
      <Group title="Decide first" count={2} attention>…</Group>
      <Group title="When there is time" count={55}>…</Group>
      <ListPager … />
    </Section>

## One page for each level

A level has one page, and no two pages of a level show the same list
(`docs/directions/one-page-per-level-one-box-per-thing.md`):

| Level | Page | Holds |
|---|---|---|
| all | Projects, `/dashboard` | what waits for a person, a part for each project that works, one list of those that do not run; beside them the machines, the spend and Recent |
| a project | Sprints, `/projects/{id}` | what waits for a person, the current sprint with the tasks that run; beside them the next sprints (the only place with their order and New sprint), the last five finished ones, and Project (tests on the default branch, the machines) |
| inside Sprints | Finished sprints, `/projects/{id}/finished-sprints` | every finished sprint: goal, tasks, how long it took, spend, date |
| a sprint | `/sprints/{id}` | its title and goal, its tabs, what waits for a person, every task |
| a task | `/tasks/{id}` | its five tabs. The first, Overview, is the only thing of that name |

`/projects/{id}/sprints`, where all sprints were listed, leads to the project's page. When a
page goes, its address stays in `app/routes.js`, leads to the page that has the same thing, and
has its line in `app/addresses.test.jsx`, which fails on a route of a project, a sprint or a task
without one.

**What waits for a person is the first thing on a page**, at every width: `NeedsYou`
(`pages/shared/NeedsYou.jsx`) is the first child of the main column, for every project, one
project (`projectId`) or one sprint (`sprintId`). While nothing waits it is not there: no page says so.
On a task it is its decision, between the title and the tabs: `NeedsDecision` (`pages/task/NeedsDecision.jsx`) is
the same block. It has the only white buttons of a page, one in each item, with what is opened beside a list and
the button that confirms a dialog.

**Work that goes on** is a `WorkBlock` (`pages/shared/WorkBlock.jsx`): on a project's page its
current sprint, on Projects a project. It has a name that leads to it, what it is about, its
figures, and under them each task that runs, with where and for how long (`runningWords`). A task
that waits, is blocked or has a question is not in it: the figures count it, Needs you has it if a person
is needed, and the sprint's page lists it. Its band is the only one that is larger: the name (22px), the goal
and the figures are one heading with the line under all three, and each running task is a blue part under it. With `saidBy` a task has the last thing its agent
said too, in three lines and "Show all"; Projects does without. `useLastSaid`
(`pages/shared/useLastSaid.js`) gives that: what the page read with the task (`running.said`), then each
`agent.message` of the project's stream as it comes. While nothing was said, `stepDoing`
says what the step does ("Running the project's tests.").

## The parts of a page

- **`Page`** stacks the blocks, `--block-gap` from each other and from the frame: 20px, and
  12px on a phone. A tab's content is one too, inside the page's.
- **`PageHead`** (`ui/PageHead.jsx`) gives the top bar the page's title, the word of
  its `state` and its one or two main `actions`. The page has no second title under it.
  On a phone the bar holds the title alone, and the state and the actions are the
  page's first line. `children` is what a person wrote about the page (a sprint's
  goal), in the page itself. An action's failure is said with `HeadNotice`.
  With `titleOnPage` the title is in the page too, whole, over the `children`: a sprint's,
  which somebody wrote and may be long. The bar then has the way back in its place.
- **The state** in the top bar is a word: Working, Paused, No worker, Finished. Which task and step,
  who, why and since when are its detail, on hover and on a tap (`StateWord` and `WorkStatus` in
  `pages/shared/WorkStatus.jsx`). A list with room for a sentence uses `line` ("Working on FOR-1 Develop").
- **`TitleRow`** is for a task, whose title is too long for the bar: the bar has its
  path and key, and the page's first row has the title and its actions. What is known of
  the task is in its details column, not under the title.
- **`Tabs`** stand on the page, on a line as wide as the blocks. A tab's `controls` stand at its
  right, or in a row of their own under the line where they do not fit: what makes something new, and how a list is
  drawn, never what filters it. A tab that brings its own button puts it there with `TabControls`, where the page
  gives `Tabs` a `slot` and its content the same one in `TabSlot` (a project's Settings). An item has a `count`, and
  `waiting`, the white number of what in that tab waits for a person: together the tabs say what the bar's entry says.
- **`Section`** is a block: a border, corners of 8px, and first its band, 45px with the line
  under it. The band has the `title` (15px, 600), its `count` (with `attention` the white number, when it counts
  what waits for a person), a `note` (a fact, not an explanation) and its `actions`: words only
  (`variant="ghost"`), whose words end on the text's right edge. What has no room beside the title
  goes on on a line of its own, and the band is as high as that takes: a title is never broken inside a word for a note or a button. A
  `Table` in it reaches the border; whatever else it holds stands on the title's left edge, 18px
  from the border (14px on a phone). `needs` is the lightest ground, only for what waits for
  a person. `names` is for a block that is its table alone and whose title names the first column (a
  task's Steps): the names of the other columns stand in the band. `hideTitle` keeps the title for
  a screen reader only and `label` names a block without one: both are the open tab's one list, whose
  columns' names are the band. On a phone it has none.
- **`Group`** (`ui/Group.jsx`) is a group of a list, in the list's own block: To accept and Accepted, a day of an
  activity. It begins with a band and takes what `Section` takes for it (`count`, `attention`, `actions`, `expanded`). With
  `title={null}` it is what it holds alone: a list's only group would say what the tab says.
- **`Part`** (`ui/Group.jsx`) is a part of a block after its first one, with a line over it. It has a `title` where what it holds does
  not say what it is (Acceptance criteria, Evidence; facts need none). `foot` is the last one, with the buttons,
  which stay in sight while the rest of what is opened scrolls.
- **`Waiting`** (`ui/Waiting.jsx`) is the white number, the one sign of what waits for a person: on the
  title of Needs you, on the bar's entry and on the tab it is about.
- **`WithDetails`** sets the details column beside the main one: 300px, for facts to look up. With
  `wide` it is a third of the page, where it holds lists of its own (Projects, a project). Each
  column is as long as its blocks. It goes by the page's
  width, not the window's (below 1100px it is under the main column). While a side bar
  stands beside the page (`page--beside` on `main`, set by `Shell`) the column gives way to it
  at any width: it is under the main one, and beside it again when the side bar closes. `DetailsGroup` is a block in it, and
  `DetailsList` its rows; a list in it is an `aside-list`, a name and its state on a
  line and what belongs to them under it. Where it is under the main column a
  phone shows all of it there: no page has a tab for its details.
- **`WithOpened`** is a list with what was picked from it beside it, 352px wide and level with
  the list's first line (Backlog's Tasks and Findings). The list keeps 418px: in a narrow page what is opened gives way. The address says what is
  open (`?task=`, `?finding=`): a row's title is a `Link` with `keepPlace`, so
  the back button closes it and the list does not move. It takes the focus to what
  opened, Escape or Close gives it back to the row (the element with the row's
  `data-place`). On a phone, in a page as narrow as one, and beside a side bar, what is open is a page of its own with a
  way back; the list is where it was read to when the side bar closes. `children(tight)` draws the list; `tight` says that it has less than
  700px, so it leaves its last columns to the opened one. `OpenedGroup` is the block of what is open, the only one there, with Close on its band: its
  text first, then a `Part` for its criteria, for its facts and, with `foot`, for its buttons.
  A menu in it floats over the page (`ui/Menu.jsx`), since the column scrolls and would cut it off.

No subtitle, note, hint or tooltip explains the page, a section or a field, unless
leaving it out would lead to a mistake. A list with nothing in it keeps its one sentence.
What Foreman does not know is left out.

In a table whose rows end with buttons after a date, give who and when the `track` `BESIDE`
and the buttons `REST_BEFORE` (`ui/Table.jsx`): what is left over is then before the
buttons, at the row's end, and not between who and when.

## The frame: a new page's place in it

The left bar shows one level: the workspace's pages, or "All projects", the project's
switcher and the project's pages. Nothing hangs under an entry. `app/places.js` says
which entries there are, and `placeOf` which one is selected on a route. For a new page:

1. its address in `app/paths.js`, its route in `app/routes.js` and its component in
   `app/pages.js`;
2. its line in `ENTRY` in `app/places.js`: the entry it is, or the nearest one.
   `places.test.js` goes through the whole route table and fails without it;
3. if it is inside another page, its step in `app/Path.jsx`. The path is in the top bar
   only on such a page. For a page whose title is not in the bar and that the bar has no short
   name for (a sprint) the path is the way back alone, "‹ Sprints" (`back`).

Inside a project the entries are Sprints, Backlog, Activity and Settings. Sprints is the project's
page: it is selected on Finished sprints, on a sprint and on a sprint's task too, and always leads there.

Search and the Manager (the Agent on a task) are at the right of the top bar. Where there is no
room the search shrinks to its icon (in use it lies at its whole width over what is
beside it), then the path, the state and the title are cut; a
button never is. On a phone the bar is a drawer as large as the screen, with the same
entries, and search opens over the top bar.

**The arcs** are three tiles, `frontend/src/patterns/arcs-bar.svg` (the left bar), `arcs-header.svg` (the top
bar) and `arcs-sign-in.svg`, the same as the design's; the build gives them to Foreman to serve. Both bars lay
theirs from `--arcs-top` above the window, so that the lines of one go on in the other round
the wordmark. They belong to the frame, which does not scroll. What is read lies over a
ground that covers the lines, `--color-arcs-dimmed` behind the wordmark and the menu and
`--color-arcs-gone` behind the words and buttons of the top bar and at the bar's foot. So a new thing in the top bar goes
inside `.strip__words` (the page's title, state and actions) or `.strip__right`, which have that ground, and not beside them. On a phone the top
bar has no pattern and the drawer has the left bar's.

The top bar keeps its words on one line. What opens under it from inside it (the search's
list, a menu, the state's detail) inherits that, so it sets `white-space: normal`: the rule
is by `.strip` in `styles/shell.css`, and a new one is added there.

## Grounds, lines and edges

The page is the darkest ground, a block is lighter, and its band lighter still; the frame is near
black with a blue line. What stands on a block (an ordinary button, a board's card, a
graph's step) is `--color-raised`, what floats `--color-popover`. Two grounds say something: blue
(`--color-running-ground`) is what runs now, and the lightest block (`--color-needs`) what waits for a
person. There is no orange and no yellow, for a warning either: a word says it. They are tokens, and
`styles/contrast.test.js` reads every text colour on each ground it stands on. The quiet text is
for blocks and bands; on the lightest band and on a selected item of a menu it is the secondary one.

There is no greatest width: the blocks take the whole window less the distance to its edges. A
sentence somebody wrote keeps a readable width (`--text-measure`).

A line is under a title and between the parts of one block. The rows of a table have none:
space parts them.

The page scrolls with the browser's own scrollbar, thin and grey (`base.css`). A page
that does not scroll keeps no room for it. What stops the page from scrolling (a dialog, the drawer) goes
through `ui/holdPage.js`, which keeps the scrollbar's room meanwhile, so nothing moves.

## The width of a table's columns

`Table` is one grid that its rows share. A column is as wide as what it holds, and what
is left over is shared between the columns, so that no value is far from the one it
belongs to. Say what a column holds, not how wide it is:

| Column | Width |
|---|---|
| nothing said | its text, and a share of what is left |
| `fill` | the longest title, and the first to give way where there is no room |
| `wraps` | a list or a sentence, long in some rows and short in others: it goes on on a second line, so its class may not forbid that |
| `numeric` | its figures, at the right |
| `actions` | the row's buttons |
| `atEnd` | a button that shows always, at the row's end |
| `track` | said as a grid says it, from tokens: for tables under one another whose columns must agree, or `NEAR` for a short text in a table of few columns, whose share of a wide window would leave a gap |

A row is as wide as its block and its text stands on the title's left edge. In a window of 1920px no
gap between two values is wider than about 320px, except before what stands at the row's end: who, how long
and how much end a step's row and an activity's together, and what is left over is before them.

With a side bar open a page can be 590px wide in a window of 1200px, and a table is not
yet two lines there. A `track`'s smallest widths must fit that together, or the last columns are cut off.
A share is a whole number (`97fr`, not `0.97fr`): where the last column that can still grow has less than `1fr`, the browser leaves the
rest empty and the rows end before the block does.

A command, a log and a diff scroll inside themselves and are never wrapped into a block; a short
command in a sentence is a word of it. A long text somebody wrote folds (`LongText`).

## A table on a phone

Up to 760px (`usePhone` in `app/frame.js`), where the bar is a drawer too, every `Table`
row is its title and, under it, the rest, all from one left edge: nothing stands before the title or at the
right of a line, far from what it belongs to. A column's `phone` says where its value goes:

| `phone` | Where |
|---|---|
| `"main"` | the row's title: the first line, from the left edge, with the whole width; the first column when none says so |
| `"pick"` | the check box before it. The header's, which picks every row, stands over the list as "Select all" |
| `"first"` | the first of the second line: a status whose column is not the first |
| `"after"` | after a short name, on its line: a result |
| `"labelled"` | the second line, after its header: a figure that says nothing alone |
| `"rest"` | the second line, all that the others leave of it: an address, a path |
| `"line"` | a line of its own: buttons that always show |
| `"beside"` | the right of the name, only for the figures of a short list of names (the files of a diff) |
| `"opened"` | under the row, after its header, when the row's "More of <name>" button is pressed (`rowName` when the row has no `name`) |
| none | the second line, one after the other from the left, in the order of the columns |

What leads somewhere or is pressed is at least 36px high for a finger. Buttons, fields and a menu's items are, by their
tokens. A word that leads somewhere is lower and has an area over it, which moves
nothing: the classes in the list at "What a finger touches" in `styles/ui.css`. A new kind of link in a row uses `row-link`,
or joins that list. A choice (`Checkbox` or `Radio`) stands in a `label` with its words, right inside it: the label is
then a row of its own of 36px, touched on all of it. A list of choices parts them by `--choice-gap`, which a phone has none of.
The area over a word reaches 8px over and under its line, so what is pressed in two lines that follow each other needs 16px between
them, or the second lies over the first: `.task-details__list` has it on a phone. What a row offers to do (`FactRow`'s
`actions`) is a `Button`, not a `row-link`.

A row's actions go to the right of the second line. `phoneRows={false}` keeps a table that fits a phone.
A quiet button that stands alone on a line has its words where the text over it begins, not 8px after it: what wraps under
a band's title does so by itself (`.section-heading__actions`), and another one takes the margin of `.work__actions`.

`compact` is a list to pick from beside what it shows (the files of a diff): 30px rows
without lines. A column's `span={(row) => …}` lets a cell take the columns after it, for
a row that is a sentence among rows of values (a task's Checks). `below={(row) => …}` is what a row
says under its values, from the second column on: what the running step of a task is doing,
on that step's own row of Steps.

A commit, path or command is in `Mono`; `<Mono code>` is a command. A commit named
inside a sentence is set in mono by `<WithCommits text commits />`.

`<LinesChanged added removed />` is "+1,128 −46" wherever lines are counted, and
`<CopyButton text label />` copies a text and says whether the browser let it.

## A long title in a list

A title is never cut by its own words (at a colon, say): it is whole in one column, goes on on a
second line where the column ends, and has an ellipsis only after that. Put it in a `CellLine` with `title` (`ui/Table.jsx`),
whose links and `.cell-line__text` give way while the rest of the line keeps its width, and
mark the column `fill`, so that it takes what the others leave. On a phone it is read
whole, on as many lines as it takes; its facts are one line under it. Where the row opens to the rest of it (a finding), `cutOnPhone`
keeps the two lines there too, and `whole` shows all of it while the row is open. Without `title` a `CellLine` is one line: what
is said of the thing, under its name.

What stands under a title in its row (what a task does or waits for: `TaskTitle`'s `under`) is small and quiet and has two lines at most.

**Findings of a task or a sprint**, wherever a page has them beside its work, are `FindingsList` (`pages/shared/FindingsList.jsx`): the
title on up to three lines, under it its key, severity and state, and the whole item leads to the finding. Five show, then "Show all 26". Nothing in
it folds: the rest of the text is on the finding's own page.

## What a list is filtered by, and what to do with a selection

`ControlLine` (`ui/ControlLine.jsx`) holds a list's filters: the first row of the list's block, 45px high with a line
under it, before its groups or its columns' names. It is there with nothing in the list too, and
everything it filters is in that block. `label` says what it filters, for a screen reader. Its `actions` stand at
the right: how many rows are selected and what may be done with them, or a fact of the list (how many workers are on a step). Give a `Field` in it the class
`control-line__filter`. One of a few is a `FilterGroup` (All, Problems), whose chosen one looks pressed: it has a button's
ground and border, and the others are words. What makes something new (New task, Report finding) is on the
tabs' line.

## A field

A row of settings is a `SettingRow` (`pages/settings/SettingRow.jsx`): the name, the
field, and the hint or the error, which the field is described by. A name says what its
field does: rename it rather than explain it. A `hint` is only for what a person would
otherwise get wrong and be harmed by (what is overwritten or removed, what a command must
write). A `SettingsSection` is a block with its rows, a field right after its name, and `SettingsColumns` puts two columns of
them side by side; `columns` on a section puts its own rows in two halves. In a page up to
960px wide the halves are one, and up to 760px the columns are too. `UnitInput` shows
a number's unit at the field's right end; the unit is not a part of the value, and a
screen reader gets it as the field's description. What empty means is the
placeholder. `Select` with `small` and `icon` stands among small buttons.

## A row's buttons

Put them in a column with `actions`: they show under the pointer, when the keyboard is in
the row, and always on a phone or a touch screen. One button and a small `MoreMenu` for the
rest. A menu inside a table floats over the page, so the table's edge never cuts it off.

## Lists that stand under one another

A sprint's Under way, To do and Done (`pages/sprint/TaskList.jsx`) are three groups of one block, each a table whose
columns begin where the others' do: each column they share gives the same `track`, a floor
from the `--task-*-width` tokens. A title there goes on on a second
line before it is cut (`CellLine` with `title`), and on up to four where the page is at most 960px
wide, beside a side bar too. `TITLE_FIRST` is the `track` of a title that takes its room before
the values beside it, `NEAR` that of a short text among few columns, `BESIDE` that of one as wide
as its words (`ui/Table.jsx`).

What a task does or waits for is said in one place, `waitWords` and `doingWords`
(`pages/shared/doingWords.js`); where it runs and for how long, in `runningWords`, and what a step does while its
agent has said nothing, in `stepDoing`, both there too; what it waits for of a resource, in `resourceWait`
(`resourceWords.js`). A new kind of wait gets its words there and a row in
`doingWords.test.js`, which fails on a reason of `START_WAIT_REASONS` that has none.

Rows whose order a person changes have a button for one place up and one for one place
down, shown by a button on the block's band (Change order). The moved row keeps the focus, its new
place is said in an `aria-live` line, and a button that can do nothing is `aria-disabled`,
not `disabled`, which would lose the focus.

## A list by day

`byDay` (`pages/shared/activityDays.js`) groups items by the day in the reader's time
zone, and `ActivityFeed` with `ofOneDay` shows a day's rows with the time alone. Give
`byDay` every item loaded so far, not a page of them: a day that a page cut then goes on
under its own heading. `ActivityDays` (`pages/shared/ActivityFeed.jsx`) draws both, a
`Group` for each day without column labels, in the one block of the list (a project's Activity and a sprint's).

A task's Activity is a table of its own (`pages/task/ActivityTable.jsx`): what happened
takes the room and is read whole.

## A list and what it shows, side by side

A task's Changes (`task.css`, `.task-changes`) is two blocks, the files and the diff of the picked one, which
has the rest of the page. Where the page is too narrow for both, the
list comes first: picking goes to what was picked and moves the focus there, and a button
at its head goes back to the picked row. What must stop under the top bar when it is scrolled to has `scroll-margin-top` or `top` of `--strip-bottom`.

A diff is drawn in blocks of 100 lines with `content-visibility: auto`, so the browser
lays out only those in sight. A block out of sight does not say how wide it is; the
longest line does, through `--diff-longest`: plain characters are counted, and a line with
any other (Chinese, emoji) is measured as it is drawn.

## A page that holds one thing

`CentredCard` (`ui/CentredCard.jsx`) is a block in the middle of the page, with its title on its band: answering the
command line's sign-in, an address with nothing at it. With `form` it is the form of `18-sign-in.html`, which has no
band and corners of 12px: signing in, setting a password. Give its one button or link `centred-card__submit`.
`app/SignedOutFrame.jsx` puts the wordmark over it for somebody who is not signed in, and the arcs over the whole window, cleared behind both.

Two pages are built on it (`pages/status/`). `NothingHere` has nothing to show: its title says
what is so, and its one link leads out. `CouldNotShow` is a thing that could not be read: what
it is, the server's sentence, Try again and the way out. Neither guesses at a reason.

## The side bar on the right

The Manager's and the Agent's share `styles/manager.css` and `PanelHead`
(`pages/shared/PanelHead.jsx`): who it is with, about what, a menu and a close button on a
band like a block's. Beside the page the bar is closed with the sign that opens it; over the
page (a phone, a narrow window) with a cross, and its head is as tall as the top bar. Each
message has its time at the left and its words beside it, a person's a weight heavier; a quiet
line says the day where it changes. A proposal is a card with a line round it. The composer is
one raised box: the text, and under it what goes with the message (the page one is on) beside
the button that sends it.

## Finished rows, and a choice of view

A list of finished and unfinished things marks the finished rows with
`finished={(row) => …}` on `Table`: their text is secondary. A choice of how one
list is shown (a sprint's List or Board) is a `Menu` with
`triggerClassName="menu__trigger--ghost"`, first among the tabs' controls.

## Facts beside each other

Facts are parted by space, or written as a sentence with commas; a middle dot does not
join them. The state of a sprint's or a project's work is made in one place (`workWords.js`: its word, its
line and its detail), and a task's status in another (`taskStage.js`): use them, and write neither again.

## A dialog

`Dialog` stands `--dialog-top` under the top of the window, over a page that is dimmed and
can still be read as a place.

It has a `description` only for what a person must know before they answer: what is lost, what
stops, what cannot be undone, or whose rights are given. It does not say what the dialog is
for or what a field means. What a field takes is in its label ("Goal (optional)", "Priority
(higher goes first)") or in its `placeholder`, as an example. The button that does what cannot be
undone is red (`confirm-danger`).

## Nothing left over

`styles/unused.test.js` fails on a class that no page writes, a file that only a test
imports and an exported name nothing reads; `styles/rules.test.js` on a token nothing reads.

## Checking it

`TestTheLook` (`tests/test_e2e.py`) opens every route in a real browser at 1440, 1920, 1024, 760 and 390px and
measures it with `tests/look_support.py`: each block's band, the distance between blocks and to
the frame, that only Needs you is lightest, the contrast of every text with what it stands on, that
nothing scrolls sideways, that no title is broken inside a word or cut on its first line, that a row has one wide gap at
most, and on a phone the height of what is touched.
The data it opens a page with fills its bands: give a new block's `note` and `actions` the longest they can be. A form
with choices is added to its `_CHOICES`, and what a page has only with some records or after a press (a changed
document, what a step was given, a picked folder) to its `_STATES`. It reads the arcs from pictures: that no line breaks
where two tiles meet, that they stay when the page scrolls, and the contrast of the frame's
texts with the strongest line behind them. **A new route fails `test_every_route_is_measured` until it is in `ROUTES`**, with
the data that gives its blocks something to hold. Every measurement waits until the page is drawn (`drawn`,
`tests/drawn_support.py`). The command for all the browser tests, and what they wait for, are in `docs/TESTING.md`
("The browser tests"); for these alone:

    npm --prefix frontend run build
    ./venv/bin/python -m pytest -o addopts="" -n 4 tests/test_e2e.py -k TestTheLook

`TestOneThingOneBox`, in the same file, holds how a page is divided (`docs/design/look/README.md`, "One thing, one box";
the rules are in `tests/one_box_support.py`). It reads the routes from `app/routes.js`, so **a new route is measured without being
added**, once with the records of `fill` and once with those of `bare`. A route with a parameter
nobody knows fails until `FILLED` and `BARE` say what it is, and `fill` makes records for it. A fault is said with the page,
the width, the rule and the block. **A choice is held whether or not it says that it is a filter:** a field, a select, a pressed
button, a box to tick or a menu with a current item is a fault when it stands on the page itself or on the tabs' line (the View menu apart). One in a block is used,
each of its options from the page as it was opened, and is a fault when it changes another block than its own. What a form
sends and a field in a table's row are left alone, and nothing is saved meanwhile. A link or a plain button that narrows a list
says nothing of it and is not found: use the components above. The routes are read from entries that begin with `name` and `pattern`, each written out, on one line or on several; any
other entry fails. What a page has only with the rest of its address goes in `ALSO`, what somebody else sees in `INSTEAD`, and a list that was once in
several blocks in `BLOCKS`. A new rule gets its fault in `ON_PURPOSE`, which makes each on a page and asks that it is found.

    ./venv/bin/python -m pytest -o addopts="" -n 4 tests/test_e2e.py -k TestOneThingOneBox

`scripts/review_screenshots.py` takes the pictures at 1440 and 390px, and with `--widths 390,1024,1440,1920` at
those. Look at 1920 and 1024px and the widths between as well (760 and 1100px, where the frame and the details column
change), with the side bar open and closed, and with none, one and many of each list.
