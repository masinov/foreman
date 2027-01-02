# Conflicts between the spec, the design and the code

When the spec (`docs/specs/engine-design-v3.md`), the design
(`docs/design/dashboard-v7/`) and the code disagree, trust the spec for system
behaviour and the design for UI structure, wording and look (ADR-0020), and
record the conflict **here**, before changing behaviour, one bullet each with
the date, who decided and the ADR if there is one. This file was the
'Documented conflicts' section of `docs/STATUS.md` until 2026-11-26, when
Foreman began writing that file from its database; the entries are as they
were then.

- Spec 6.4 (a finished sprint is tagged, with a note where asked) was
  half built until sprint 62, slice 2 (ADR-0036). What the spec leaves open
  is decided there:
  - a taken tag name gets `-2`;
  - the tag is pushed where merges are;
  - a failure leaves the sprint finished and says why.

- Spec 6.3 says an *autonomous* project has its sprints finished by the
  engine. Since 2026-11-19 (owner) that is the project setting
  `sprint_completion` ("Finishing a sprint" under Approvals: a user, or Foreman); the autonomy
  level no longer decides it (ADR-0025 amendment).

- Design v7 draws every board column open, and an empty one says "None". On
  the dashboard a column folds to a narrow strip showing its name, read
  downwards, and its count; the count is gold when a task in it needs you.
  An empty column starts folded, and a person's own fold or open is
  remembered per project in their browser (owner, 2026-11-18: a long workflow
  made the board unreadable). The design's open columns share the row's
  width; on the dashboard every open column is 272px wide, as Trello's lists
  are, and the board scrolls sideways past the page (owner, 2026-11-18).
  The board is 160px taller than the room left in the window below where it
  starts (owner's choice in the board lab, 2026-11-18). A column with more
  cards scrolls them under its heading, and an edge where columns are cut
  off fades out. The design draws the board growing with its tallest column.
  Each column is a panel, with its cards one step lighter
  (`--color-panel-item`). The drawings show no column panels; the design
  README's rule for panels was revised to include them (below). A column's
  scrollbar sits in the panel's margin.
- The design README's "Look" was revised by the owner on 2026-11-18. A
  tinted panel now holds a group of things one may act on: Needs you, the
  decision, a board column, a manager's proposal. Before, the tinted
  surface meant "act here", and only Needs you and the decision had it.
  The proposal card lost its outline and is a panel. The manager side bar
  has the page's ground instead of the bar tone, so a panel in it shows. Every scrollbar in the
  app, the page's own included, is thin and grey. The drawings were not
  redrawn: they show the outlined proposal card and the browser's
  scrollbars. This is the same feature as Jira's open request
  JRACLOUD-85706, and Trello, YouTrack and Linear have it.
- Design v7 keeps gold for "needs you" and the primary decision. Controls
  that open more in place ("Show all", "More details", "Finished sprints",
  "Earlier") are gold too since 2026-11-17 (owner: one look for all of
  them, grey or gold; gold chosen because text is in both greys). One
  token, `--color-expander`, sets it.
- Design v7 draws Edit and More beside a task's title, and in "Needs you"
  a button only on approve-merge rows, with the fourth kind named
  "unblock". Since ADR-0030 (owner, 2026-11-17) the title also has the
  state's button (Run next, Stop or Reopen) and Close, More holds only
  Block, Split and Delete, and a blocked task's row reads "Blocked", says
  why, and has Unblock.
- Design v7 draws the line between "Needs you" rows stopping short of the
  tinted surface's edges. The dashboard runs it edge to edge, like every
  other list (owner, 2026-11-17).
- Design v7's `05-task-overview.html` shows the manager's side bar on a
  task page. Since ADR-0029 (owner, 2026-11-17) the side bar on a task is
  the conversation with the task's agents; the screen is not redrawn.
- Shipped workflows test before review and gate the merge behind a
  policy-governed human gate; spec §5 shows review first.
- `_builtin:mark_done` terminates a workflow with no outbound transition.
- Events require a run and a task, so project-level events attach to a
  synthetic system run on one project task.
- Spec §6.2 says that in autonomous mode the orchestrator does not create a
  branch and the agent reports its own. The engine creates the branch and
  worktree in both modes (ADR-0012, amended 2026-11-11); the agent names the
  task, not the place it works in.
- Spec §6.3 revised 2026-11-16 (ADR-0025): the engine completes a resolved
  sprint only in an autonomous project; in a directed or supervised one the
  sprint stays active until a person finishes it. Implemented in
  `SprintFlow.resolve`; `engine.sprint_ready` now means "resolved, waiting for
  a person".
- Spec §6.4 sprint checkpoints (tag, note, event) were not built when this was written; they were built in sprint 62, slice 2 (ADR-0036; the first entry above).
- ADR-0007 described a restricted planner session that was never built; the
  manager chat was a full-access Claude Code session that changed project
  state itself, against the design's "it proposes changes; nothing happens
  until the person confirms". ADR-0022 (2026-11-13) supersedes ADR-0007: the
  manager proposes (`foreman proposal create`), a person confirms in the side
  bar or with `foreman proposal confirm`, and the CLI refuses every other
  state change inside a manager session. The session still has a shell, so
  this is enforced at the CLI boundary, not sandboxed.
- The design says of the manager that it proposes changes and that nothing
  happens until the person confirms. Since 2027-01-02 a person can put it in
  charge of a project, and what they allowed is then applied without a
  confirmation, under the manager's name (the owner, 2027-01-02;
  `docs/adr/ADR-0067-manager-in-charge.md`). Without that the design holds.
- `AGENTS.md` named `docs/mockups/foreman-mockup-v6.html` as the UI
  authority. On 2026-11-12 the owner agreed a new design and said it was
  ready for implementation; `docs/design/dashboard-v7/` is now the UI
  reference (ADR-0020) and the mockup is kept as history. The old application
  was removed on 2026-11-12 by owner decision (ADR-0020, decision 11);
  `/dashboard/legacy` is not found.
  `docs/design/dashboard-v7/legacy-capabilities.md` lists what it could do
  and where each thing is now.
- The running dashboard differs from the design's drawings where the owner
  corrected it on 2026-11-13 (ADR-0020, Amendments): the backlog is a page of
  its own, reached from a button beside Project settings, not a third tab;
  the breadcrumb has no "Workspace" step; planned sprints are reordered with
  earlier and later buttons, not by dragging. The design README states the
  first of these; the drawings were not redrawn.
- The design's Needs you has four kinds: accept filed work, approve a plan,
  approve a merge, unblock. Pending decision gates (a proposed sprint order)
  are a fifth kind the design does not show. Resolved: the needs-you endpoint
  carries them as `settle_order`, so they appear in Needs you on the
  workspace and project pages ("Settle sprint order", with Accept and
  Reject), settled with `PATCH /api/v1/gates/{id}`. The design README still
  names four kinds; revise it when product direction is next edited.
- Resolved (sprint 58 slice 3, ADR-0021): the design's backlog is a sprint
  row of kind `backlog` that is never listed or run as a sprint; the standing
  "Intake queue" sprint is gone (migration 21 moved its waiting work into the
  backlog). Accepted intake work and agent follow-ups now wait there until a
  person plans them into a sprint, on the backlog page.
- Spec 5 and 7 describe `write_pr_summaries` (completion summaries written to
  `docs/prs/` by the merge step). It was never built in the engine, and
  ADR-0040 (sprint 65, 2026-11-26) retires `docs/prs/`: a task's own record
  holds what a PR note held, and the merge commit's message carries the task's
  key, title and change file text. The setting is no longer in a new project's
  defaults; the spec was not revised.
- ADR-0040 section 2 (sprint 65): `docs/STATUS.md`, `docs/sprints/current.md`
  and a finished sprint's archive file are generated by Foreman from its
  database (project setting `generate_copies`). Spec 6.4 lists the
  checkpoint's note and tag only; the copies are written in the same commit.
- Spec §3.3 and §5.2 describe an architect role and an architect-led
  workflow that read the spec and propose a sprint's tasks. Neither was
  built. Decided by the owner, 2026-11-27: the manager proposes a sprint's
  tasks from the spec and a person confirms (ADR-0022; roadmap phase 4);
  the spec is revised when that lands.
- Dashboard design v7 lists four kinds of Needs you item (accept filed work,
  approve a plan, approve a merge, unblock, plus the sprint ones). FOR-110
  (sprint 69, ADR-0041 section 4) adds a fifth task kind, "Answer question":
  an agent asked a person something. Its row shows the question, how many
  options and which one is recommended, and its Answer button opens the task
  page, whose decision is the question with its options (the design's "Task
  shows the pending decision first"). The design files are not revised.
  Decided by the task's own description, 2026-11-28.
- Dashboard design v7 and ADR-0033 described "Interrupt and tell it now" in the
  task's Agent side bar and one-click confirmation-free `Stop all`, `Finish
  sprint`, backlog `Decline`, and definition resets. Decided by the owner on
  2026-11-30: (1) irreversible actions (`Delete`, `Cancel sprint`, removing or
  resetting definitions) use a red `danger` confirmation button, while
  reversible actions (`Stop`, `Stop all`, `Cancel task`) stay plain, and `Stop
  all`, `Finish sprint`, and backlog `Decline` confirm before acting; (2)
  `Stop` stays available while a post-`Block` step finishes (until already
  stopping), `Sprint blocked` / `Workspace blocked` stay disabled as in v7, and
  `WorkMenu` shows workspace-block details and active sprint scope; (3) the
  Agent side bar queues notes safely for the developer's next step (`Save for
  next step`, `"Waiting for the developer's next step"`) rather than
  interrupting and restarting a running step (which overlaps `Stop`).
- Workflow graph and step editor (post-v7 Settings extension, owner feedback
  2026-11-30): the workflow editor previously used gold for the selected node
  and blue for skip-ahead arrows (colliding with "Needs you" and "Running"),
  verbose clipped graph labels, and a read-only lockout for workflows with
  fact-based `when` routes (ADR-0041). Redesigned to use a neutral selected
  node, solid neutral next-step rail, solid green skip-ahead lines, dashed
  quiet send-back lines with a legend, concise graph labels, and full
  interactive editing of steps and conditional `when` routes in the form.
- In-place link buttons (`button.row-link` in `Rests on` / `Frozen files` and
  `.run-facts__pick` in `Activity`) match `a` links across the dashboard: no
  underline at rest, gold on hover (owner, 2026-11-30).
- Sign-in (2026-12-04, owner, ADR-0050): the spec describes a single operator
  and no accounts, and the design's identity is "the name of the access token
  in use" (`docs/design/dashboard-v7/README.md`, and the token page in
  `legacy-capabilities.md`). The code has people who sign in with a login and
  a password, a sign-in page and a set-password page the design does not
  draw, and no shared access token. The spec names people and their roles
  since owners and members landed (its section 14, 2026-12-04).
- Sign-in page's look (2026-12-05, owner asked, shape Claude's, FOR-208,
  `docs/directions/sign-in-page.md`): the design draws no sign-in or
  set-password page. The code's are a frame of their own (no bar, the
  wordmark above one panel, a filled gold button), built from the design's
  tokens; three sizes were added to `tokens.css` for it. Gold is the
  design's colour for the one decision that needs the person, which is what
  the button is here.
- People pages (2026-12-04, Claude, ADR-0050): the design draws no page for
  accounts or for a project's people. The code has a People section in the
  workspace settings (an administrator's) and one in a project's settings,
  built from the design's existing settings sections. The design is not
  revised: the views are drawn anew
  (`docs/directions/the-views-as-one-system.md`).
- Spec 2 (project settings) gives `test_command` the default
  `"./venv/bin/python -m unittest discover -s tests"`. Since 2026-12-07
  (Claude, fixing finding FOR-F1 the owner reported) a new project's test
  command is the one of the stacks Foreman finds in its repository, and none
  where it finds none: a Python command in an empty or a .NET repository made
  agents stop or follow rules that did not fit. The generated `AGENTS.md`
  states Python's virtualenv rules only for a Python repository.
- Priority means opposite things in two places. A sprint's tasks run lower
  priority number first (`foreman/engine/selection.py`, the board's order);
  the backlog's autonomous pull takes higher priority first (ADR-0028). The
  spec gives a task one `priority` and does not say which way it sorts. Found
  on 2026-12-07 (Claude, reviewing finding FOR-F24); not decided: the help
  texts of `task create`, `task edit` and `backlog add` now state both
  directions as they are. Decided by the owner on 2026-12-07: one
  direction, higher first everywhere, as a task of its own. Closed on
  2026-12-07 (FOR-252): a higher number goes first in a sprint and in the
  backlog, in the engine's choice, every list, the dashboard and the help
  texts; migration 59 negated the priority of every unfinished task in a
  sprint, so no sprint changed its order.

- Design v7 draws no spent usage window: its Work row has the status line and
  the hold controls only. Since 2026-12-08 (FOR-232, ADR-0051) the project
  page's Work row has a line of its own under them for each backend whose
  usage window the worker waits for, saying until when and which steps wait,
  with **Try again** (the `retry` engine command). The status line itself is
  unchanged. Decided by the task's description; the design is to draw it.
- The spec's event list gives `agent.command` as `{command, cwd}` and has no
  event for how a command ended. Since 2026-12-08 (FOR-259, finding FOR-F59)
  `agent.command` also carries `id` (the backend's tool-use or item id, and
  `background` for a Claude Code command sent to the background), and a new
  `agent.command_result` `{id, exit_code, failed}` records its exit status
  when it ends (Claude Code: the Bash tool's result; Codex: the finished
  `commandExecution` item). The review guard reads it (ADR-0052, decision 2).
  Decided by the finding's report, which asked for the exit code to be read.
- Design v7 offers Reopen on every done or cancelled task and Delete in every
  task's More menu (`legacy-capabilities.md`: "Delete a task"). Since
  2026-12-08 (FOR-266, ADR-0053 decision 5) reopening a task whose merge is
  recorded is refused, saying to file a new task that depends on it or a
  finding against it, and deleting a task a step has started for (or whose
  merge is recorded) is refused, saying to cancel it. The buttons are still
  shown and the refusal comes back as their error; nothing under `frontend/`
  changed. Decided by ADR-0053 and the task's description; the views are to
  be redrawn in `docs/design/navigation-draft/`.
- 2026-12-09, FOR-275: who may give a merge waiver. The code since FOR-260
  (FOR-F60) let only an owner give one, and a test held that the task's own
  responsible member is refused. ADR-0053 decision 2 says a waiver is an
  override, and an override needs the authority of the decision it replaces:
  the task's responsible person or an owner of the project (ADR-0050); the
  task's description says the same for a move. Built as ADR-0053 and the
  task say: a waiver, a move of a task and revoking a waiver ask for the
  task's responsible person or an owner, signed in. Decided by ADR-0053 and
  FOR-275's description; the FOR-260 test was changed to hold the new rule.
- 2026-12-09, the developer's tests. The specification's developer prompt
  (`docs/specs/engine-design-v3.md`, "When the task is fully complete, run the
  test suite yourself to confirm all tests pass") asks for the whole suite
  before the hand-over. The shipped prompt now asks for the tests the change
  touches, because the engine's test step runs the whole command once on the
  commit and its result is the one the review and the merge read. Decided by
  the owner (`docs/directions/tests-established-once-by-the-engine.md`),
  `docs/adr/ADR-0054-a-test-result-is-established-once.md`. The specification is not edited.
- Design v7 offers Delete in every sprint's More menu
  (`legacy-capabilities.md`: "Delete a sprint"). Since 2026-12-22 (FOR-319,
  finding FOR-F91, ADR-0053 decision 5) deleting a sprint with a task that ran
  or merged is refused, naming the tasks. The action is still shown, its dialog
  says so, and the refusal comes back as its error. Decided by ADR-0053.
- 2026-12-23, FOR-338: the design is ahead of the dashboard. The v7 README now
  describes the left bar, the strip and the tree; the dashboard still has the
  top bar with the breadcrumb, the project's tabs Sprints and Activity, and the
  Backlog and Project settings buttons, and its Work line says "no worker"
  where the design says "No engine running". Each view closes its part when it
  is built. Decided by Claude as Foreman's steward, for the owner to confirm or
  change (`docs/directions/the-views-as-one-system.md`; ADR-0020, amendment of
  2026-12-23). FOR-339 built the bar, the strip, the path, the switcher, the
  drawer and the project's Activity page, which closes that part. Still ahead
  of the dashboard: the words "No engine running" (FOR-341
  built the pages of Machines and workers and of Resources, FOR-344 the find field).
- 2026-12-23, FOR-339: under the active sprint the bar lists what needs you
  before what runs, as the sprint's page does, where drawing 01 of the
  navigation draft shows a running task first. With at most eight tasks listed,
  the other order could hide one that waits for a person. Chosen by the
  developer; the owner may change it (`frontend/src/app/tree.js`).
- 2026-12-23, FOR-340: a task's Timeline tab and drawing 09 of the navigation
  draft. The drawing's visits show "at most 4", its Merge visit the resource it
  held, its role part a version, and its tabs a link to the task's path on the
  workflow. The timeline's record holds none of the first three (a run records
  its role's digest, not a version), so they are not shown; the link waits for
  the workflow's graph. The workflow and how it was chosen stand in the tab,
  not in a panel above the tabs, so that the other tabs stay as they are.
  Chosen by the developer; the owner may change it.
- 2026-12-23, FOR-341: a project's Resources, Machines and workers, and
  drawings 06, 07, 13 and 14 of the navigation draft. Not shown, because
  nothing records or serves them yet: "Waited this sprint" and the Waits tab
  (both shown since FOR-353), a worker's restarts, its machine and system (so
  workers are one list, not grouped by machine), the backends it can run, a machine's Steps and Activity
  tabs, and a hold's heartbeat. The bar's quiet counts ("1 waiting", the
  number of workers) are left out too: every page would read the registry for
  them, and the README's list of counts has neither. The Backends tab is a task of its own (question
  16). There is no button to add a resource or enrol a worker (ADR-0017: at the
  server's terminal), no Edit on a kept note (the API has none), and no Write a
  note where the API takes none from a person (a worker's resource, a cap on a
  backend's steps). "Not seen" is a worker silent for three minutes. The node
  Machines and workers is an administrator's, as its API is. At phone width the
  tables' rows stand as blocks, where the drawing scrolls them sideways and
  hides who holds a resource. Chosen by the developer; the owner may change it.
- 2026-12-23, FOR-342: the Backlog's tab Notes and drawing 12 of the
  navigation draft. Write a note stands on the tab line, where the design's rule
  puts a tab's own controls (dashboard-v7 README, owner, 2026-11-24), not in the
  title row. A note reported wrong comes before the reported ones, as the API
  and `foreman note list` order them; the drawing has it last. No Edit on a kept
  note (the API has none), no "Make a fix of FOR-F62" on a note tied to a
  finding (the API refuses it: the finding is linked instead), and the task of
  whoever reported a note wrong is not named (the note's answer has the role
  only). The settings line is shown, not changed there: `notes` and
  `note_acceptance` are set at the terminal. Chosen by the developer; the owner
  may change it.
- 2026-12-23, the drawn workflow (FOR-343) against navigation-draft/10 and 11:
  a version is the start of the definition's digest, since versions have no
  number, and "since" has no date on record. Edges run in lanes with corners,
  not curves, so that any workflow is drawn without a line through a step.
  Where the sprint is and its workflow are at the top of the tab Checks and
  releases, not in the sprint's head. The creating step says how many tasks it
  created, not "1 of 3": its cap counts again after a person's decision. "Which
  let it in" says a finding tells it, not that it is unset. The sentence on what
  comes next is left out; the table of steps says it. The merge's facts have the
  column About in place of "since"; the sections on roles and other workflows
  stay. "Edit as TOML" is inside Edit steps, as it was. Chosen by the developer;
  the owner may change it.
- 2026-12-23, FOR-344: the find field and the dashboard-v7 README, which has
  words for it and no drawing. The README's note key "N-12" is written
  `FOR-N12`, as notes' keys are. A key opens on Enter, not as it is typed:
  `FOR-24` begins `FOR-246`. "Sprint 58" is a sprint whose title begins with
  those words, since sprints have no key; many titles have no number. A finding
  and a note have no page of their own: a finding opens alone in the Findings
  tab, a note at its row in the Notes tab. With the bar hidden, the keys lay it
  over the page until the person leaves it, and it stays hidden after. Chosen by
  the developer; the owner may change it.
- 2026-12-23, FOR-337: a role or workflow that cannot be used, which the
  dashboard-v7 screens do not draw. The status line reads "Held: a role cannot
  be used", with the engine's message and a link to the settings below it, where
  a spent usage window is said. The settings list such definitions in a table of
  their own above the others, and open them as text only. Chosen by the
  developer; the owner may change it.
- 2026-12-23, FOR-366: a resource says who made it and how to remove it, which
  the drawings of Resources and of a resource's page (navigation draft 06 and
  14) do not have. Both are in the opened row and under the facts of the
  resource's page, not in columns: the table is as wide as it was drawn. A
  task's Details have a "Resources made" row when it made any. Chosen by the
  developer; the owner may change it.
- 2026-12-23, FOR-367: a resource an agent reported waits for an owner to
  confirm it, which the drawing of Resources (navigation draft 06) does not
  have. Such a row says "Not confirmed" beside its name, a line above the
  table counts them, and the opened row and the resource's page give the
  command: resources are changed at the terminal only (ADR-0017). Chosen by
  the developer; the owner may change it.
- 2026-12-23, FOR-368: a finished task's working copy that is kept because it
  holds work on no branch, which the dashboard-v7 screens do not draw. The
  task's Details have a "Copy kept" row that says what it holds, and the notice
  after "Remove unused" names each copy kept. Chosen by the developer; the
  owner may change it.
- 2026-12-23, FOR-371: a warning about a saved workflow, which the dashboard-v7
  screens do not draw. It is a line above the workflows on a project's workflow
  settings and on the workspace's, where the page returns after a save, and at
  the top of the editor when the workflow is opened. Chosen by the developer;
  the owner may change it.
- 2026-12-24, FOR-372: a task held only by the engine's restart onto newer
  code, which the dashboard-v7 screens do not draw. Its Status reads "Waiting ·
  engine restart", and the reason, with the tasks the engine waits for, is said
  once above the sprint's list and board and in a "Waits" row of the task's
  Details. Chosen by the developer; the owner may change it.
- 2026-12-24, FOR-353: the time a resource kept steps waiting, and drawings 06
  and 14 of the navigation draft. The drawing names the tab Waits and does not
  draw it: it lists the resources that kept steps waiting in the active sprint,
  the longest first. A time reads "42 min", as everywhere in the dashboard, not
  "42m". The choice of place stands on the tab line, as drawn, for both tabs.
  Drawing 14's tabs on a resource's page stay out: its holds and waits are a
  section there. Chosen by the developer; the owner may change it.
- 2026-12-26, FOR-383: the new look (`docs/design/look/`, ADR-0020's amendment of
  the same day, the owner) replaces what this page says above of the look: the
  tinted panels and their items, gold for what opens more in place, on a hovered
  link and on Sign in, and the dot beside a status. What a person can do is the
  same. Amber now only means "needs you"; Blocked is red as a status, and amber
  where it asks something of a person (Needs you, and the task's own question).
- 2026-12-26, FOR-383: three places where the drawings and the rules of
  `docs/design/look/README.md` differ, or a rule could not hold as written. Quiet
  text has less than 4.5 to 1 on a popover and on a selected row, so there it is
  the secondary grey. A path and a branch are in mono everywhere, as the README's
  rule says; drawing 01 has them in the text's face. An amount and its tokens are
  parted by a comma ("$0.09, 3.5K tokens"), since a middle dot does not join
  facts; dashboard-v7 has the dot. Chosen by the developer; the owner may change
  it.
- 2026-12-26, FOR-383: in the workflow editor's list of steps, the way back to an
  earlier step is an arrow up and the way past a step an arrow down. The bent
  arrows it had are in none of the three fonts, and some systems draw them as
  coloured pictures. Chosen by the developer; the owner may change it.
- 2026-12-26, FOR-384: where the look's drawings of the frame and the product
  differ, the product's words and contents stay, as `docs/design/look/README.md`
  says: the group label "Workspace" in the side bar, the find field's "Find by
  key or title", and on a phone the path in a row of its own under the header.
  A project's page keeps its Work row, which drawing 01 does not have. Chosen by
  the developer; the owner may change it.
- 2026-12-26, FOR-384: three things moved with the drawings. New sprint is beside
  the project's title, not on the line that heads the queue; Pause all, Stop all,
  Block all and Add project are beside the workspace's title, not on the Projects
  heading. dashboard-v7 sets a sprint's goal beside its details above the tabs;
  now the goal is under the title and the details are a column beside the list and
  Activity. The board and Checks and releases have the page's whole width, so there
  the details are one click away, on List; on a phone they are a tab, Details.
  Chosen by the developer from the drawings; the owner may change it.
- 2026-12-26, FOR-391: the page has the browser's own scrollbar again, thin and grey, as
  dashboard-v7 says. FOR-384 had hidden it and drawn one over the page, so that lines
  reached the window's edge beside it; that request was mistaken (the steward,
  2026-12-26), because a drawn one loses the click on its track, the middle click, the
  system's settings and assistive tools. Lines reach the scrollbar on a page that
  scrolls and the window's edge on one that does not.
- 2026-12-26, FOR-391: where drawings 16 to 18 leave out what the product has, it is
  kept in a quieter place. "You are on: ..." is beside Send and "Start a new
  conversation" is behind the three dots, in red as what cannot be undone; a step in
  the Agent side bar still opens and closes and says its result and spend; "You" and
  "Manager" over each message, and the heading "Sign in", are only read aloud, because
  the place of the message and the button say them. Chosen by the developer; the owner
  may change it.
- 2026-12-26, FOR-385: where the drawings of the workspace, a project's page and
  Activity move what dashboard-v7 places, the drawings are followed. The sprints are
  one section, "Sprints", with the latest five finished ones open under the queue and
  a link to all of them; dashboard-v7 has "Active and planned" and a folded
  "Finished" that is filtered and paged in place, which is now on the Finished
  sprints page only. Activity's filter is on a line under the title, not on the title
  row. Stop all and Block all are under "…". The rows of Needs you that are decided
  elsewhere have a Review button. What was only on hover in Activity (a tag, a
  reason) also stands in the row. Chosen by the developer from the drawings; the
  owner may change it.
- 2026-12-26, FOR-385: where the drawings leave out something the product shows, it
  stays: a project's Work row, and in the workspace's projects the path, the branch,
  the counts of tasks, Needs you and the words of the last change, in a second line
  or a column. On a phone they open under the project's two lines. The words for
  what happened ("Started", "Finished") and the column "State" are dashboard-v7's;
  the drawings say "Sprint started" and "Status". Chosen by the developer; the
  owner may change it.
- 2026-12-26, FOR-386: on a sprint, dashboard-v7 writes a task's status and step
  in one ("Running · Develop"); the drawings give the step a column of its own, so
  the list and the board say "Running" and "Develop" apart, and "Waiting for
  FOR-65" for "Waiting · FOR-65". A task's Overview still says them in one. Also
  from the drawings: List and Board are a menu, not two links in a row, and Edit is
  under More. The list keeps Checks and Runs, and the board its counts, "Add from
  backlog" and its folds, which the drawings leave out. A running card says
  "Running" where drawing 03 has the minutes: the API's tasks do not say when a
  step began. "since 14:06" beside a resource is when the step began to wait, which
  is what the API records, not when the holder took it. Chosen by the developer; the
  owner may change it.
- 2026-12-26, FOR-389: drawing 06 leaves out a finding's state, its sightings and
  the mark of an escape. The state keeps a column, and the other two follow the
  title. The menu keeps the product's words (Correct severity, Mark duplicate)
  and Set escape, and has no keys S and D: no page listens for them. On a phone a
  finding's row leaves out who reported it, which the open row says. Declining a
  request in the backlog is in the row's menu, as for a finding, not a button of
  its own. Chosen by the developer; the owner may change it.
- 2026-12-26, FOR-387: a task's Overview and Timeline follow drawings 04, 05, 08
  and 16 where dashboard-v7 or the code differed. The branch's name is in the
  details, not under the title, where its commit is (the name shows on hover, and
  in the open while there is no commit). Status and step are apart ("Running",
  "Develop"), as on a sprint. Steps have Took and Spend, of the last attempt, and
  Attempts only when a step was attempted again. A visit is "Test, second time" in
  place of "4 · Test, visit 2". What a move rested on and the commands a review ran
  are folded, with their counts; what the engine's record contradicts stays in
  sight. The legend and the pinned workflow are the timeline's last row. The drawings
  show only the keys of the tasks a task depends on; their titles stay under the
  keys, because the page showed them. Chosen by the developer; the owner may change
  it.
- 2026-12-26, FOR-388: a task's Changes, Checks and Activity follow drawings 14, 15
  and 04, except here. The Changes tab has no count: the drawings show one, but the
  owner asked for the tab's name alone (2026-11-13). Checks keeps two tables with
  their headings, "Measured by Foreman" and "Reported by an agent" (ADR-0018), where
  the drawing has one; their columns line up. It has no "Earlier results", which the
  API does not give and the Timeline shows. The paths in the list of files are in the
  sans face, as drawn, though the look's README sets paths in mono; the diff's heading
  is in mono. The list keeps its folders and breadcrumb, which the drawing leaves out.
  A side with no lines is left out ("+30", not "+30 −0"). A test step says "5,675
  passed, 42 skipped", as the Overview does since FOR-387, with the commit and the
  time in columns of their own, in place of dashboard-v7's sentence. Chosen by the
  developer; the owner may change it.
- 2026-12-26, FOR-390: `docs/design/look/` drawings 07, 12 and 13 show less than
  settings, workflows and resources hold, and `docs/design/dashboard-v7/README.md` and
  the code keep the rest. The Workflow tab has the drawing and the steps first, as
  drawn, and under them which workflow is used, what the merge requires, the roles
  and the other workflows; "Use another workflow" is under "…". Resources keep the
  filter by place, who decides, how many at once and the row that opens. A step
  says every outcome ("denied or steered"), and a workflow's id stays beside its
  name. On a phone a small choice is as high as the other fields, to be touched.
  Chosen by the developer; the owner may change it.
- 2026-12-27, FOR-392: `docs/design/look/README.md` says a middle dot does not join
  facts; dashboard-v7 and ADR-0043 wrote the Work line and a task's status with it
  ("Working · FOR-65 Develop · 1 paused", "Running · Develop"), and the drawings write
  "Working on 2 tasks". Both are now sentences, everywhere they are written: "Working on
  FOR-65 Develop, 1 paused", "Paused since 14:02", "Running at Develop". dashboard-v7 is
  changed to say so; ADR-0043's and the navigation draft's examples stay as they were
  written. The browser tab's title keeps its dot ("Backlog · Foreman"): it is not on the
  page. The look says a phone's row is two lines and that a title is never cut: a long
  title takes the lines it needs, and the facts are one line under it. The width of a
  phone is 760px everywhere, as dashboard-v7 has it; the lists changed at 640px. Chosen
  by the developer; the owner may change it.
- 2026-12-27, FOR-396: the drawings show no pass that came after a failure on the
  same commit. The Checks tab's Tests row says it under the count, in the attention
  colour, with the unstable tests in the list the failed tests have; the merge's
  decision says it as a fact after the tests'. The Findings tab's sightings give the
  commit beside the task. Chosen by the developer
  (`docs/adr/ADR-0062-a-pass-after-a-failure-is-marked.md`); the owner may change it.
- 2026-12-27, FOR-398: the drawings do not show whether the plan's checks ran. The
  Checks tab's Tests row says it under the count, with the checks that did not pass or
  could not be matched in the list the failed tests have; the merge's decision says it
  as a fact after the tests' when they did not all pass. Chosen by the developer
  (`docs/adr/ADR-0064-the-plans-checks-are-in-the-test-report.md`); the owner may change it.
- 2026-12-27, FOR-399: the drawings do not show whether the plan's checks failed before
  the work, nor its setting. The Checks tab has a row of its own for it, "Plan's checks
  before the work", under Tests, only for a plan with test checks; the merge's decision says
  it when they were not shown to fail; the settings page has "Command for chosen tests"
  under Tests. Chosen by the developer
  (`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md`); the owner may change it.
- 2026-12-28, FOR-401: the second round's frame and its drawings. The quiet text is
  `#81848c`, not the drawings' `#7e8189`, which falls under 4.5 to 1 on a section's band.
  Sprints in the left bar leads to the sprint under way, and to all of a project's sprints
  (`/projects/<id>/sprints`) when none is; Sprints in a sprint's path always leads to all
  of them. A project's page of resources is reached by its address alone until the pages task
  moves what it holds; Settings is selected on it. "Start worker" is a button on Overview and is
  under More on a sprint, whose top bar has no room for it. Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-402: Projects, a project's Overview, its Sprints and Activity beside
  drawings 10, 01 and 11. Left out because Foreman does not have them yet: the limits and
  the machines' processor, memory and GPUs. A row of Needs you on Projects has a second line with
  what the decision rests on (a merge's checks and commit, why a task is blocked, the
  proposed order), so that Approve and Unblock are never pressed blind (ADR-0030); a question
  is answered with one of its options on Overview and in one's own words on the task. The tasks under way
  show a waiting task's step and what it waits for. Main says "Tests pass" only when the
  last tested commit is the newest one; otherwise it says how many followed. The address of the finished
  sprints shows the project's Sprints. On a phone a reason in Activity has two lines, over the
  whole title; the rest is on the page the row leads to, and a row that leads nowhere opens to it.
  Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-403: a sprint beside drawings 02 and 03. Left out because Foreman does not
  have them: how many tests of a run have passed so far, and who is "In charge". The top bar says what the sprint
  works on, not only "Working", and keeps Finish sprint; Add from backlog and New task stay two buttons. A To do row says what it
  waits for whatever that is, where the drawing shows only another task. Done rows have the
  day where it is not today. Cancelled tasks have a list of their own. The card of a task that waits
  for its merge has its checks and Approve, so that approving stays possible on the board. Under
  1100px of page Needs you is over the list and the details under it; the drawing at
  1024px loses the titles. Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-404: a task beside drawing 04. Left out because Foreman does not have
  them: how many tests of a run have passed so far, and the processor and memory a step uses. Steps has a row
  for each attempt, in the order they ran, with its own time and cost, in place of the column
  Attempts; past twelve rows the earlier ones are folded. The commit, the type, the labels and the
  lines changed left the title for the group Task at the right, which also keeps what the drawing does not
  show (the working copy, tokens, who decides). A review's word is beside a criterion only when the review names
  that criterion in its own words; nothing is matched by its place in the list. While a step
  runs Now says so and Task has no Status. With the Agent side bar open in a window of up to 1192px
  the side bar covers the page, as on every page, unless the left bar is hidden. Chosen by the
  developer; the owner may change it.
- 2026-12-28, FOR-405: Backlog, Findings and Notes beside drawings 19, 06 and 21. Left out
  because Foreman does not have them: a filed task's "Planned in", that a finding was
  seen in two reviews when only the count of its sightings is kept, and how often a note was given this
  week and when last. Kept though the drawings do not show it: Decline beside Accept on a task to
  accept, the filter of Tasks, a Select all in each band, the filter of
  notes by what they are about, and the kept notes about the project's machines with their
  actions, in the tab's column at the right (their own place is the machine's page). Tasks has the columns
  Filed by and Date, which its rows had. Findings shows what waits to be decided; what was
  decided is one choice of the filter away. Between 761 and 1099px the opened one stays beside the list,
  where a page's other details go under it. Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-406: the settings and today's machine pages beside drawings 07 and 13. Left
  out because Foreman does not have them: the group Resources with a tick and the processors of each
  machine (compute, the next sprint), "Full test runs at once" (it is the number of a resource, changed at the
  terminal) and a channel for each kind of notice. "A user" stays where the drawing says "A person", as on every
  page. The settings the drawing does not show are in groups of their own under its groups: Labels
  and path groups, History, Repository, Working copies and This machine; what was under Advanced is in Limits
  and Repository. Tasks at once is now changed here (`parallel_tasks`), beside the machine's own limit. Resources narrowed to a project
  is a page of the workspace, so the left bar shows the workspace and there is no Manager on it.
  Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-407: the side bars, dialogs and small pages beside drawings 17 and 18. The part about being in
  charge (17, 22) comes with the manager's own sprint. The page's details are under its main column while a side bar
  is open, not gone, so nothing is lost; what is opened from Backlog or Findings has the page to itself
  meanwhile. The head keeps the project's name and the composer "You are on: ...", which
  the drawing does not show: the first says which conversation it is, the second what is sent with the message. Signing in asks
  for the "Login" where the drawing says "Name": a person's name is another field, and does not sign them in.
  Chosen by the developer; the owner may change it.
- 2026-12-28, FOR-408: every page once more beside its drawing. In Findings and in a project's kept
  notes who reported it and when are one group at the row's end, as drawn in 06 and 21, so the
  distance before that group is not held to 320px. A title goes on on a second line where the drawings, whose
  titles are short, have one. In Shared resources, Roles, Workflows and Accounts the band has its count, as
  every list has. The New token dialog says that a script's token cannot decide an approval:
  without it a person learns that from a refusal. Chosen by the developer; the owner may change it.
- 2026-12-29, FOR-412: one page per level beside drawings 10, 01, 23, 02 and 04 of the third round. On a phone the
  state and the actions stay the page's first line, where the drawings have them in the top bar: Pause, Start worker,
  Resume and More do not fit beside the title in 390px. The word in the top bar says "No worker" when none runs the
  project, over whatever else holds, since nothing goes on without one; the rest is its detail. "Finish sprint" is
  in a sprint's More until every task is done or cancelled, and a button from then on. Which tests of a
  run have passed so far ("287 of 412") is left out: Foreman does not know it before the run ends. On Projects a
  project "works" while a step of it runs; one that waits, is paused or has no worker is in the list below, with its state. A
  question is answered with its options on the project's and the sprint's page, and on the task from Projects.
  FOR-402's and FOR-403's bullets on Overview, on the sentence in the top bar and on the address of the finished sprints no longer hold.
  Chosen by the developer; the owner may change it.
- 2026-12-29, FOR-413: the third look on every page, where a drawing or a rule could not be followed as it is. A
  list's filter stays on the page and its groups are blocks of their own, as is what is opened with each of its parts: "one
  thing, one box" joins them in its own task. A task's decision is a Needs you block between the title and the
  tabs; work that is only accepted, which waits for nobody, has an ordinary block there. "To accept" in the Backlog
  has ordinary buttons where drawing 19 has white ones: the README keeps white for Needs you, what is
  opened and what confirms a dialog. On a phone a button and a field are drawn 36px high, and a word that leads
  somewhere keeps its line and has an area of 36px over it. There a band has no column names. At any width
  a band whose note or actions have no room beside its title is higher than 45px: they go on under it. A sentence for an empty list stands on the page, not in a block. A page
  that holds one thing is an ordinary block for who is signed in, and the form of drawing 18, without a band, for who is not. In a
  narrow page what is opened beside a list is less than 352px wide, so that the list keeps its titles. In a page between
  761 and about 900px wide a sprint's lists still scroll inside themselves (FOR-394). The quiet
  text of FOR-401's bullet no longer holds: it is the README's `#868b94`.
  Chosen by the developer; the owner may change it.
- 2026-12-29, FOR-414: "One thing, one box" on every page, where a drawing or an earlier rule says something else. What
  FOR-413's bullet says of filters, groups, what is opened and the sentence of an empty list no longer holds: each is in the list's
  block. **Notes** (drawing 21): the kept notes about machines are in Kept with the others, not in a block beside the
  list, because the filter "Machines" filters them. **Resources**: the choice of a project and of a place is the first row of the list, and how many workers
  do what is at that row's right; before, both were outside it. **A project's workflow** (drawing 13 has its
  drawing and its Steps apart): its steps, what its merge requires and its roles are in the block of the drawing, because "Show
  a task's path" on that block's band changes them all; which workflow is used comes after it (FOR-390's order no longer holds). **An opened task or finding** has its key on its band and its title as its first line.
  **A sprint's Activity** names its days as a project's does. **The form of drawing 18** keeps
  its title for a screen reader where its button says the same: it is the only thing on its page. Settings' General
  is a form of several blocks, so Save and Discard stand under them on the page.
  Chosen by the developer; the owner may change it.
- 2026-12-29, FOR-415: every page once more beside its drawing, on Foreman's own records, at four widths. **An activity's row**
  (drawing 11): what the step took and spent stands with who did it at the row's end, right-aligned, where the drawing has it in a column in the
  middle: with long titles it stood far from both. The title of the task goes on under the event where there is no room beside it. **Findings** (06): each
  group has its own column names, whose first is "Severity" where the drawing says "Weight", which is the word of the finding's page, of its
  filter and of the command line; beside an opened finding that name is for a screen reader only. **Finished sprints** (23): a goal stands under its title below a window of about 1900px, since real titles
  leave it no room beside them. **A sprint** (02): what a task that has not started waits for is under its title, in no column of its own; what a running task does has two lines. **The board** (03): a
  column's number counts all its cards, and the white one beside it only those that wait for a person. **A step's facts** (04) are the drawing's, without its key in the
  details: the top bar has it. **On a phone** a number that says nothing alone has its word before it
  ("Priority 0", "Tasks 8", "Took 26 h 56 min") where 19 and 23 have the number, and a quiet button alone on its line begins where the text over it does, not 8px
  after it as in 01 (the task said so). In a page 760px wide or less beside a side bar a table's columns share the room by their words, not by the drawing's widths.
  Chosen by the developer; the owner may change it.
- 2027-01-02, FOR-382 (`docs/adr/ADR-0068-ci-on-the-default-branch.md`): the design draws nothing of CI at a forge, and the spec does not
  name it. **Needs you** (drawings 01 and 10) has one more kind, "CI failed", drawn as the others are: the jobs and the commit as its title, the task merged
  with it under that, and the button "Put aside". **The project's own box** has the row "CI on main" where CI is read, and no row where it is not. **The project's
  settings** (Repository) have the row "CI of that branch", with what CI says or why it is not read as its hint, and **This machine** has the name of the
  token's variable. Chosen by the developer; the owner may change it.
