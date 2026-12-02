# ADR-0046: A System Is Capabilities And Rules That Its Files Serve, And The Work Is A Tree Of Goals

- **Status:** accepted (owner, 2026-12-03: "1, 2 and 3: Ok."; the model and
  its decisions are the owner's, the records are Claude's; corrected with the
  owner on 2026-12-03: a task's parent is a goal, a defect does not write a
  rule, one system uses another through its records, and changes nobody
  declared are found by the sprint's review)
- **Date:** 2026-12-02
- **Direction:** `docs/directions/what-a-project-consists-of.md`
- **Survey:** `docs/proposals/2026-12-02-what-a-project-consists-of-survey.md`
  (superseded in part: areas are dropped, and its capability is narrowed)
- **Builds on:** ADR-0014 (policy), ADR-0021 (the backlog), ADR-0022 (the
  manager proposes, a person confirms), ADR-0028 (acceptance is the permission
  to start), ADR-0041 (path groups; a task's "Rests on"), ADR-0045 (findings
  and the escape log)
- **Input to:** the central server's schema ADR (`docs/ROADMAP.md`, phase 6)

## Context

Foreman's past is a flat list: 20 sprints, 166 tasks and 111 recorded merges
in Foreman's own project by 2026-12-02. The only grouping is the sprint, which
groups by time. The owner asked for a structure that tells what a project
consists of and what each piece is for, without epics. The model was settled
with the owner on 2026-12-02 and corrected on 2026-12-03. This ADR decides its
records, who writes them, what Foreman works out, and what the central
server's schema must take from it.

Two facts shape the records:
- **A capability spans repositories.** Client A's sheet layout is the DesktopApp
  plugin, the API and the optimizer, three repositories. Client B's setpoint
  prescription is a backend and a frontend. Each repository is a Foreman
  project. Capabilities therefore cannot belong to a Foreman project.
- **Most of the history is already recorded.** `task_merges` holds each
  merge, and its `engine.merge` event lists the files changed (up to 200, with
  `files_total`). `findings` holds what was found wrong, the file, and, for an
  escape, the task that let it in. `tasks.rests_on_json` holds the documents a
  task rests on, with their commit.

## Decision

### 1. Two sides, kept apart

**The system** is what exists. Nothing in it closes:

| Kind | What it is | Test |
|---|---|---|
| **Element** | a part of the implementation: a file (decision 6) | you can point to it |
| **Rule** | a must or never about a capability's requests or results, about the whole system (a quality, decision 5), or about the code | it says must, never, at most or within, and it can be checked against one result or against the code |
| **Capability** | a request an actor can make, and the result it gets back | the actor can ask for it and walk away with something it values. Its identity is actor + kind of request + kind of result; a parameter does not make a new one |
| **Function** | the link from files to the capability or rule they serve | "this exists so that…", naming one capability or rule |

**The work** is what we intend. Everything in it closes:

| Kind | What it is |
|---|---|
| **Goal** | something to achieve, with a done condition. Goals form one tree of any depth, with no fixed levels such as epic and story |
| **Task** | the smallest goal: its title is the statement, its criteria the done condition, its role the agent |

- **A statement is placed by asking in order:** can you point to it (element)?
  Does it say must, never, at most or within (rule)? Can an actor ask for it and
  walk away with a result (capability)? Does it say what a part is for
  (function)? Does it describe something to add, change or remove (goal)?
- **A feature is not a record.** It is the name people give a goal that
  changes what an actor can ask, get, or how it reaches it ("load zones").
- **The kind of work stays the task's type**, as today: `feature`, `fix`,
  `refactor`, `docs`, `chore`, `spike`. A goal above tasks has no type.
- **A rule is not a goal,** and a goal is never placed under a rule. The two
  sides meet only through the links of §5.

### 2. A system, above the repository

**A system is what has capabilities and rules: the repositories an actor's
requests cross on their way to a result.** Client A's layout request crosses the
DesktopApp plugin, the API and the optimizer, so they are one system. Foreman is
a system of one repository. The word implies nothing about selling: a library,
an internal tool or research code is a system too. It is a new record above
the Foreman project:

| Field | Meaning |
|---|---|
| `id`, `name`, `key_prefix` | as a project's; keys of its records are `<prefix>-C<n>` (capability), `-R<n>` (rule), `-G<n>` (goal) |
| `settings_json` | its policies (§8) |

- **Every Foreman project belongs to exactly one system** (`projects.system_id`).
  A system may have one project or several. A project made by `foreman init`
  gets a system of its own, with the same name and key prefix, unless it is
  added to an existing one. Existing projects get one each, by migration.
- **A repository that several systems use is a system of its own,** with its
  own owner: a common login offers "an internal app asks who the user is and
  gets a verified identity". If it belonged to one of them, a change to sign-in
  would have no clear decider. The others use it through their records (§2a).
- **Capabilities, rules and goals belong to the system.** Tasks, sprints,
  findings, merges, path groups and files stay with the project, because they
  belong to one repository.
- **A goal belongs to one system.** Its tasks may be in that system's projects
  (Client A's load zones has tasks in the plugin, the API and the optimizer) and
  in projects of the systems it uses (§2a).

**The words (owner, 2026-12-03):** Foreman's "project" stays "project", in
the records and on the screens. It is one repository and its work, and the
word keeps it apart from the repository on GitHub or GitLab. "System" is the
level above. Client A and Client B are systems of three and two projects.

### 2a. One system uses another through its records

**A capability or rule of one system may rest on a capability or rule of
another** (§9). Client A's rule "every layout request comes from a signed-in
designer" rests on the login system's capability "verify an identity".
- **The two stay compatible while each is developed on its own.** When the
  used record is revised, every record resting on it gets "the basis changed"
  (§9).
- **The used system shows, for each capability and rule, the systems that
  rest on it,** so its owner sees whom a change reaches before deciding it.
- **"Client A uses the login system" is worked out from these links,** never
  stored.
- **A new link is decided by both owners:** the one whose record rests on the
  other, and the one whose record is now depended on.

**A goal may have tasks in the projects of systems it uses.** A goal
"Designers sign in with the common login" (Client A) has a task in the login
repository (register Client A as a client), one in Client A's API (verify tokens)
and one in its plugin (the sign-in flow).
- **Each decision stays with the owner of what it changes:** a task lives in
  its project and is accepted under that project's `triage`; a change it
  declares to the login system's capabilities or rules is decided by that
  system's owner; the goal, and whether it is met, are Client A's.
- **The test:** a goal's tasks are in its own system's projects or in projects
  of a system it uses. A goal that starts the use declares the new link as one
  of its changes (§5).
- **The used system shows such a task as work for the other system,** beside
  its own goals.

### 3. The system's records

Nothing is overwritten. Capabilities and rules keep every revision; the
current state is the latest.

**Capability** (`capabilities`, `capability_revisions`):

| Field | Meaning |
|---|---|
| `key`, `name` | `CLA-C3`, "Sheet layout" |
| `actor` | who asks: "the designer", "the plant operator", "another system" |
| `request` | the kind of request: "a top-sheet problem with its drawing" |
| `result` | the kind of result: "a sheet layout" |
| `rests_on` | the documents, or with an Assay base the commitments, it rests on (§9) |
| `state` | `active`, `retired`, `split`, `merged` |

**Rule** (`rules`, `rule_revisions`):

| Field | Meaning |
|---|---|
| `key`, `statement` | `CLA-R12`, "A sheet never spans two load zones" |
| `scope` | one of: a capability (its requests or its results); the system (a quality, across capabilities); a set of files in one project (the code, such as "the frontend never imports the backend") |
| `checks` | how it is checked: a test path, a review criterion, a person's word, or nothing yet; the same forms as an escape's check (ADR-0045 §5) |
| `rests_on` | as a capability's |
| `state` | `active`, `retired`, `split`, `merged` |

**Function** (`functions`):

| Field | Meaning |
|---|---|
| `project_id`, `target` | a file, a directory, or a path group the project names (decision 4) |
| `serves` | one capability or one rule |
| `because` | "this exists so that…", one sentence |
| `added_by`, `added_at`, `removed_by`, `removed_at` | a function is added and removed, never edited |

- A file that serves several capabilities has several functions. A test file's
  function names what it checks.
- There are no areas. Path groups stay as they are (ADR-0041 §1), named sets
  of file patterns used for routing, and a function may name one. Navigation is
  the directory tree and the path groups a project names.
- A new way to reach a capability (a CLI command for what the API already
  does) is new files whose function serves that capability. It needs no field
  of its own.

### 4. The work's records

**Goal** (`goals`, `goal_revisions`), a goal above the task:

| Field | Meaning |
|---|---|
| `key`, `statement` | `CLA-G4`, "Layouts honour load zones" |
| `parent` | a goal, or none (a top goal) |
| `done_when` | the done condition |
| `state` | `open`, `met`, `dropped`, with who, when and why |

- **A task's parent, when it has one, is a goal** of its project's system or
  of a system that uses it (§2a) (`tasks.parent_goal_id`). A task may have
  none: loose work is legitimate (the owner: "a task does not necessarily have
  to belong to a feature"). It is still placed in the system by its files (§5).
  This revises the owner's decision 2 (owner, 2026-12-03).
- **A sprint carries goals; it is not one.** A sprint may name its theme goal
  (`sprints.goal_id`). The goals it advances are worked out from its tasks'
  parents. The free text `sprints.goal` stays as the sprint's summary.
- **A task closes as today:** its review judges its criteria, and its merge
  follows the `merge_approval` policy, which can be automatic.
- **A goal above tasks closes by a decision, and policy says who takes it**
  (ADR-0014). It is checked when every task and goal under it is done. The
  policy `goal_closing` says who judges its done condition against what merged:
  `manager` (the default; the manager records its reasons under its name),
  `auto` (closed as soon as everything under it is done), or `human`. A goal
  judged not met stays open, with the reason, and the manager may propose the
  missing task. A goal is dropped by the same decider, with a reason.
- A goal open with no merge under it for a number of sprints (a project
  setting) is shown as stale.

### 5. How the two sides meet

**Declared: a change to the system.** A goal or a task may declare that it
adds, changes or retires a capability or a rule (`intended_changes`: the goal
or task, the operation, and the drafted fields).
- Each intended change is a product decision, taken under `system_decisions`
  (§8).
- **A goal or task that declares a change is accepted only once every change
  it declares is decided.** Work never starts on a change nobody decided. A
  goal or task that declares none is accepted as today.
- The change applies when its goal closes (for a task, at its merge), and the
  revision names the goal: "changed by CLA-G4, Layouts honour load zones". A
  goal dropped discards its changes, and says so.
- A change that must be different once the work shows more is drafted again
  and decided again.

**Checked once per sprint: changes nobody declared.** A task may change what
an actor (the system's user: the designer, the plant operator, another
system) can ask or get, or one of the system's musts, without declaring it:
a fix that makes the optimizer refuse drawings without load zones. The
description and the code then disagree, and nobody decided it.
- **The sprint's review finds them** (owner, 2026-12-03), not each task's.
  It reads the sprint's merges against the system's capabilities and rules,
  sees what several tasks do together, and adds no loop to every task. It is
  the product owner's check of the increment, and it is part of "a review of
  the whole sprint" in the sprint workflows (`docs/ROADMAP.md`, phase 3).
- **What it finds goes through what exists:** a change that is wanted
  becomes a proposed capability or rule revision, decided under
  `system_decisions`; a change that is not wanted becomes a finding, and a
  fix.
- **Until the sprint workflows land,** after the records of this ADR, nothing
  checks it by itself; the manager can be asked to at a sprint's end.

**Worked out: where work lands.** Work is placed in the system without anyone
typing it:
- a merged task lands on the capabilities and rules served by the files its
  merge changed, through their functions;
- a finding lands through its file (`findings.path`) in the same way, and so
  does the task that fixes it, before its merge;
- a goal lands where its tasks land, and where its declared changes point.

A task that is neither merged nor from a finding is not placed yet: it is found
by its goal, if it has one, or by its words.

A finding may also name the rule it breaks, when it breaks one
(`findings.breaks_rule_id`, set by whoever decides the finding).

### 6. Defects and fixes

- **A defect is the system not doing what it should:** a capability gives no
  result or a wrong one (a dropdown that does not open, an endpoint that walks
  an index wrongly), or a rule is broken (a sheet across a load zone). Most
  defects break a capability, not a rule.
- **A fix is a task of type `fix`,** usually accepted from a finding
  (ADR-0045). Its parent:
  - the goal of the task that let the defect in (`introduced_by`), if that goal
    is still open: the goal is not really met, and it cannot close until the
    fix merges;
  - otherwise none.
- **What a fix repaired** is where it lands (§5): the capabilities and rules
  its files serve, and the rule its finding names, if any.
- **The escape log is unchanged:** it asks for the missing check, a test or a
  review criterion. A defect does not write a rule. When a defect shows a must
  that nobody wrote and that matters to the system, anyone may propose the rule,
  and it is decided like any other (§8). The fix does not wait for it. If the
  rule is accepted, the escape's check can be listed among its checks.

### 7. Revisions and operations

- **Every change to a capability, rule or goal is a new revision,** with who,
  when, why, and for a capability or rule the goal that changed it, if any.
- **Rename** is a revision. The key stays.
- **Merge** (several into one): the others become `merged`, pointing at the
  survivor. The rules scoped to them and the functions serving them move to the
  survivor, and each move is recorded. History (revisions, declared changes,
  findings that named them) keeps the old key, which points at the survivor.
- **Split** (one into several): the old one becomes `split`, pointing at the
  new ones. Its rules and functions cannot be moved mechanically, because only
  a person knows which new one each serves. Each is listed as **to reassign**
  on the operation. The manager proposes the assignments (ADR-0022) and a
  person confirms them.
- **Retire**: the record stays, with its history. The decision lists the rules
  scoped to it, which retire with it, and its functions, for removal or
  reassignment.
- Operations are themselves intended changes: a goal that retires Client B's
  stop risk declares the retirement, and it is decided like any other change.

### 8. Who writes what

| Record | Proposes | Decides |
|---|---|---|
| Capability, rule, their intended changes and operations | agents, the manager, a person, and proposals drawn from sources (below) | the system's owner; the manager, if the system's policy `system_decisions = manager` allows (default `owner`) |
| Goal | agents, the manager, intake, a person | accepted as tasks are (`triage`, ADR-0028), once its declared changes are decided (§5); closed or dropped under `goal_closing` |
| A task's parent | set at filing (filed under a goal; a fix, §6), or proposed by the manager; a task a developer files from inside its task proposes its own task's parent | a person; the manager under `triage` |
| Function | agents, the manager | a person in the project, or the manager |
| A finding's broken rule | the finding's reporter | whoever decides the finding (ADR-0045) |
| Element (file) | nobody: it is what the repository holds | — |

- **Agents propose and never decide** (decision 3). A role's proposal is a
  signal like `task_created`. It is stored as a proposal (ADR-0022), with the
  operations of this ADR added to the vocabulary.
- **Proposals drawn from the project's sources** pass a gate of their own:
  documentation, mails, transcripts, and with an Assay base its commitments.
  Each carries its source (`source_system`, `source_ref`, `source_url`, as
  intake's do, ADR-0013) and the exact words it was drawn from. The policy is
  `from_sources`. Its default is `closed`: each such proposal waits for the
  system's owner. The only other value is `manager`. Nothing drawn from a
  source is applied without a decision recorded under a name.
- Until people land (stage 2), the system's owner is whoever operates
  Foreman, as for every gate today.

### 9. Two words that collide with Assay

- **"Finding" stays Foreman's word for something found wrong** (ADR-0045).
  Assay's finding is something else: a dependent whose basis changed. In
  Foreman that is **"the basis changed"**, the notice that a task's document
  changed (FOR-94), extended to capabilities and rules. An Assay propagation
  finding that reaches Foreman through intake is shown under that name, never
  as a finding.
- **"Rests on" keeps its name, because it means the same in both:** what a
  thing is built on, so that it falls if its basis falls. Tasks, capabilities
  and rules rest on documents by path, heading and commit. Capabilities and
  rules may also rest on another system's capability or rule, by key and
  revision (§2a). With an Assay base they rest on commitments by id and
  snapshot. Sent to Assay at merge, a task's
  entries are bindings without a role.
- **A generated copy is never a basis** (Assay: no digests). "Rests on"
  refuses the files Foreman writes: `docs/STATUS.md`, `docs/sprints/current.md`,
  `docs/sprints/backlog.md`, the archive files it wrote, `CHANGELOG.md`, the
  ADR index below its marker line, and any summary an agent generated.

### 10. What Foreman works out from its own records

These are queries over records Foreman keeps. They are never declared and
never stored as truth. Any index they use can be rebuilt from the records.

- **A file's history:** the merges that changed it, newest first, each with
  its task, the task's goal, its sprint, its verdict and its findings. The file
  list comes from the `engine.merge` event. When a merge lists fewer files than
  `files_total`, or lists none (older merges, Assay's 17), it comes from git:
  the diff between `target_before` and the merge commit. Renames follow git's
  rename detection, which is a similarity threshold and is shown as such.
- **A capability's or rule's history:** its revisions with the goals that made
  them, the merges that landed on it (§5), the findings that landed on it or
  named it, across every project of the system.
- **Defects per file:** findings by `findings.path`, and escapes by the files
  their `introduced_by` task's merge changed.
- **What changes together:** pairs of files, path groups or functions changed
  by the same merges. Foreman's generated files and merges of more than 30
  files are left out, and a pair is shown from 5 shared merges up (code-maat's
  defaults). Both numbers are project settings.
- **Counts that show where the declared side is thin:** files no function
  covers; capabilities with no merge landing on them for a number of sprints;
  open goals without a merge; splits with dependents left to reassign; tasks
  without a goal, by the capability they land on (when one capability gathers
  many, the manager may propose a goal for them).

### 11. What the central server's schema must take

This ADR is an input to the central server's schema ADR. That schema must
hold:
- **the system,** above the project, with the project's `system_id`; the
  system's capabilities, rules, functions and goals, with their revisions,
  intended changes and operations;
- **keys per system** for capabilities, rules and goals, and per project for
  tasks and findings, as today;
- **a goal whose tasks are in several projects,** possibly on several
  machines: its "everything under it is done" check reads every project of the
  system;
- **records resting on another system's records, and goals with tasks in
  projects of the systems they use** (§2a), possibly on several machines;
- **an owner per system,** who decides its capabilities and rules. Who else
  belongs to a system or a project, and what they may do, is for the people
  ADR (stage 2);
- **the history queries across a system's projects,** so a capability's page
  can show merges from the plugin, the API and the optimizer together.

### 12. Left open

- **Work across systems where none uses another,** such as "upgrade Python in
  every repository": one goal per system for now.
- **Sprints across projects:** a sprint stays in one project
  (`docs/directions/several-tasks-at-once.md`,
  `docs/directions/dependencies-across-sprints.md`).
- **Entry points** (pages, API endpoints, CLI and CAD commands) as elements,
  if file level ever proves too coarse (decision 4).
- **The role of the sprint's review** (§5): which role runs it and what it
  is given are for the sprint workflows' ADR.
- **The pages:** a design pass first (FOR-166,
  `docs/directions/the-views-as-one-system.md`).
- **The Assay adapter:** after Assay's S4 (`docs/directions/assay-and-foreman.md`).
- **Mails and transcripts** have no route into Foreman yet, apart from intake.
  The gate is decided here; the readers are not.

## Build order

1. **What Foreman works out from files and findings (§10):** file history,
   defects per file, what changes together, and the git fallback for long or
   missing file lists. No new records. It can land at any time; a CLI read and
   an API read first, pages after FOR-166.
2. **Refuse generated copies as a basis (§9).** Small, at any time.
3. **The system, capabilities, rules, operations and the proposals,** in the
   schema the central server's ADR settles, so the tables are made once.
4. **Goals, a task's parent, intended changes** with the acceptance rule of
   §5, `goal_closing`, and the fix's parent (§6).
5. **Functions,** the placement of §5, and the counts of §10.
6. **The gate for proposals drawn from sources,** with the first source.

## Consequences

- The past can be read three ways: by what it serves (capability and rule), by
  where it is (file and path group), and by intent (goal). The sprint is only
  when.
- Every merged task and every finding is placed in the system, loose work
  included, without anyone typing it. Only work that belongs to a bigger
  intention gets a goal.
- The system's description changes only by decisions, each naming the goal that
  made it. Fixes and refactors change the code and never the description.
- The declared side can decay, as capability maps do. It is kept to names,
  statements and links; everything else is worked out, and every thin spot is
  a visible count.
- A system of one project, the common case, costs one row and changes nothing
  a user sees until it gets a second project.
