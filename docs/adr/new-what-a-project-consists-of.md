# ADR-XXXX: A System Is Capabilities And Rules, Its Files Serve Them, And Every Task Has A Parent

- **Status:** proposed (Claude's draft for the owner to correct, 2026-12-02;
  the model and decisions 1 to 6 are the owner's, the records below are
  Claude's)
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
with the owner on 2026-12-02. This ADR decides its records, who writes them,
what Foreman derives, and what the central server's schema must take from it.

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

### 1. The kinds, and the test for each

The words are the owner's decision 1, with these meanings. A statement is
placed by asking in order, and the first yes wins:

| Order | Question | Kind |
|---|---|---|
| 1 | Can you point to it? | **Element**: a file (decision 6) |
| 2 | Does it say must, never, at most or within? | **Rule** |
| 3 | Can an actor ask for it and walk away with a result? | **Capability** |
| 4 | Does it say what a part is for? | **Function** |
| 5 | Does it describe something added or changed? | **Goal** (a feature, when it changes what an actor gets) |

- **A capability's identity is actor + kind of request + kind of result.** A
  parameter does not make a new capability: Client B's 15-, 30- and 45-minute
  forecasts are one. A different kind of result does: top-sheet layout and
  beam-and-block layout are two.
- **A rule can be checked** against one result or against the code. Breaking
  it makes a result wrong, not missing. A quality is a rule (decision 5).
- **A feature is not a record.** It is the name of an achieve goal whose
  changes touch a capability or a rule. A goal that changes only elements is a
  refactor. Both are worked out from the goal's changes (§3), never typed.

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
| `settings_json` | its policies (§5) |

- **Every Foreman project belongs to exactly one system** (`projects.system_id`).
  A system may have one project or several. A project made by `foreman init`
  gets a system of its own, with the same name and key prefix, unless it is
  added to an existing one. Existing projects get one each, by migration.
- **Capabilities, rules and goals belong to the system.** Tasks, sprints,
  findings, merges, path groups and files stay with the project, because they
  belong to one repository.
- **A task's parent must be in its project's system.** A goal may have tasks
  in several projects: Client A's load zones has tasks in the plugin, the API and
  the optimizer.

The words stay as they are for now: Foreman's "project" is one repository and
its work, and "system" is the level above. Client A and Client B are systems of
three and two projects. Whether the user-facing words change (the owner calls
Client A a project) is left open (§10).

**A system is not a group.** A group, as GitHub and GitLab use the word, is a
container for people and permissions: it holds whatever is put in it, and one
group may hold several systems. Foreman will need groups on the central server
(§9, §10). They are not what capabilities belong to.

### 3. The records

Nothing is overwritten. Capabilities, rules and goals keep every revision.
The current state is the latest revision.

**Capability** (`capabilities`, `capability_revisions`):

| Field | Meaning |
|---|---|
| `key`, `name` | `CLA-C3`, "Sheet layout" |
| `actor` | who asks: "the designer", "the plant operator", "another system" |
| `request` | the kind of request: "a top-sheet problem with its drawing" |
| `result` | the kind of result: "a sheet layout" |
| `rests_on` | the documents, or with an Assay base the commitments, it rests on (§7) |
| `state` | `active`, `retired`, `split`, `merged` |

**Rule** (`rules`, `rule_revisions`):

| Field | Meaning |
|---|---|
| `key`, `statement` | `CLA-R12`, "A sheet never spans two load zones" |
| `scope` | one of: a capability (on its requests or its results); the system (a quality, across capabilities); a set of files in one project (on elements, such as "the frontend never imports the backend") |
| `checks` | how it is checked: a test path, a review criterion, a person's word, or nothing yet; the same forms as an escape's check (ADR-0045 §5) |
| `rests_on` | as a capability's |
| `state` | `active`, `retired`, `split`, `merged` |

A rule is a standing goal: it never closes. It can be broken (a defect, §6)
and restored (a fix).

**Function** (`functions`), the link from files to what they serve:

| Field | Meaning |
|---|---|
| `project_id`, `target` | a file, a directory, or a path group the project names (decision 4) |
| `serves` | one capability or one rule |
| `because` | "this exists so that…", one sentence |
| `added_by`, `added_at`, `removed_by`, `removed_at` | a function is added and removed, never edited |

There are no areas. Path groups stay as they are (ADR-0041 §1), named sets of
file patterns used for routing, and a function may name one. Navigation is the
directory tree and the path groups a project names. Files that no function
covers are counted, not refused.

**Goal** (`goals`, `goal_revisions`), an achieve goal above the task:

| Field | Meaning |
|---|---|
| `key`, `statement` | `CLA-G4`, "Layouts honour load zones" |
| `parent` | a goal, a rule, or none (a top goal) |
| `done_when` | the done condition |
| `changes` | the capability and rule revisions it intends, each a draft held until the goal is met (§5) |
| `state` | `open`, `met`, `dropped`, with who and when |

- **Goals form one tree of any depth.** There are no levels such as epic and
  story.
- **A task is a leaf goal.** Its title is the statement, its criteria the done
  condition and its role the agent. Tasks stay in their table and gain a
  parent: `tasks.parent_goal_id` or `tasks.parent_rule_id`, exactly one.
- **Every goal closes by a decision, and policy says who takes it,** as for
  every gate (ADR-0014). Nothing here adds a person to a task's way:
  - **a task** closes as today: its review judges its criteria and its merge
    follows the `merge_approval` policy, which can be automatic;
  - **a goal above tasks** is checked when every task and goal under it is
    done. The policy `goal_closing` says who judges its done condition against
    what merged: `manager` (the default: the manager decides and records its
    reasons under its name), `auto` (closed as soon as everything under it is
    done; for a goal whose done condition says no more than that), or `human`.
    A goal that is judged not met stays open, with the reason, and the manager
    may propose the task that is missing.
- **Closing a goal decides nothing about the system.** Its intended capability
  and rule revisions were decided when the goal was accepted (§5). Closing only
  applies them, each naming the goal, so a rule's history says "changed by
  CLA-G4, Layouts honour load zones". A goal open with no merge under it for a
  number of sprints (a project setting) is shown as stale.
- **A sprint carries a goal; it is not one.** A sprint may name its theme
  goal (`sprints.goal_id`). The goals it advances are worked out from its
  tasks' parents. The free text `sprints.goal` stays as the sprint's summary.

### 4. Revisions and operations

- **Every change to a capability, rule or goal is a new revision,** with who,
  when, why and, for a capability or rule, the goal that changed it if any.
- **Rename** is a revision. The key stays.
- **Merge** (several into one): the others become `merged`, pointing at the
  survivor. Their rules, functions, goals and task parents move to the
  survivor mechanically, and each move is recorded.
- **Split** (one into several): the old one becomes `split`, pointing at the
  new ones. A dependent cannot be moved mechanically, because only a person
  knows which of the new ones it serves. Each one is listed as **to
  reassign** on the operation until someone does. The manager proposes the
  assignments (ADR-0022) and a person confirms them. The system's page counts
  operations with dependents left to reassign.
- **Retire**: the record stays, with its history. Its rules retire with it.
  Its functions and goals are listed to reassign, as for a split.

### 5. Who writes what

| Record | Proposes | Decides |
|---|---|---|
| Capability, rule, and their revisions and operations | agents, the manager, a person, and proposals drawn from sources (below) | the system's owner; the manager, if the system's policy `system_decisions = manager` allows (default `owner`) |
| Goal | agents, the manager, intake | accepted as tasks are (acceptance is the permission, ADR-0028); its intended revisions are decided then, as capability and rule revisions; closed under `goal_closing` (§3) |
| A task's parent | worked out (§6), or the manager | a person; the manager under the same policy as `triage` |
| Function | agents, the manager | a person in the project, or the manager |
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

### 6. Every task has a parent

**A task is accepted only with a parent,** a goal or a rule (decision 2).
Filing does not need one. Tasks accepted before this ADR's code keep none,
and are listed as without a parent. The manager may propose parents for them.

The parent is rarely typed by hand:
- **A task filed under a goal** gets that goal. A task a developer files from
  inside its task (`signal.task_created`) gets its own task's parent.
- **A fix gets its parent from the escape log** (ADR-0045 §5), when the
  finding is accepted as a task:
  1. if the finding names the task that let the defect in (`introduced_by`)
     and that task's parent goal is still open, the fix's parent is that goal;
  2. otherwise, if the finding names the rule it breaks (a new field,
     `findings.breaks_rule_id`), the fix's parent is that rule;
  3. otherwise the rule was never written. The fix's parent is a rule proposal
     drawn from the finding: the statement is the must that was broken, and the
     escape's `missing_check` is its check. The system's owner decides the
     proposal like any other rule. Until then, the fix waits in triage.
- **Anything else:** the manager proposes a parent, and a person accepts or
  changes it.

A defect is a result that breaks a rule, often one nobody wrote. Step 3 is how
the rule gets written, and with it the check the escape log asks for.

### 7. Two words that collide with Assay

- **"Finding" stays Foreman's word for something found wrong** (ADR-0045):
  a result that breaks a rule, or an element that breaks one. Assay's finding is
  something else: a dependent whose basis changed. In Foreman that is
  **"the basis changed"**, the notice that a task's document changed (FOR-94),
  extended to capabilities and rules. An Assay propagation finding that
  reaches Foreman through intake is shown under that name, never as a finding.
- **"Rests on" keeps its name, because it means the same in both:** what a
  thing is built on, so that it falls if its basis falls. Tasks, capabilities
  and rules rest on documents by path, heading and commit. With an Assay base
  they rest on commitments by id and snapshot. Sent to Assay at merge, a task's
  entries are bindings without a role.
- **A generated copy is never a basis** (Assay: no digests). "Rests on"
  refuses the files Foreman writes: `docs/STATUS.md`, `docs/sprints/current.md`,
  `docs/sprints/backlog.md`, the archive files it wrote, `CHANGELOG.md`, the
  ADR index below its marker line, and any summary an agent generated.

### 8. What Foreman works out from its own records

These are queries over records Foreman keeps. They are never declared and
never stored as truth. Any index they use can be rebuilt from the records.

- **A file's history:** the merges that changed it, newest first, each with
  its task, sprint, the task's parent, its verdict and its findings. The file
  list comes from the `engine.merge` event. When a merge lists fewer files than
  `files_total`, or lists none (older merges, Assay's 17), it comes from git:
  the diff between `target_before` and the merge commit. Renames follow git's
  rename detection, which is a similarity threshold and is shown as such.
- **Defects per file:** findings by `findings.path`, and escapes by the files
  their `introduced_by` task's merge changed.
- **What changes together:** pairs of files, path groups or functions changed
  by the same merges. Foreman's generated files and merges of more than 30
  files are left out, and a pair is shown from 5 shared merges up (code-maat's
  defaults). Both numbers are project settings.
- **What a capability or rule spans:** the files its functions name, and the
  merges under its goals, across every project of the system.
- **The guards on what people declare,** as counts: files no function covers;
  capabilities with no merge under them for a number of sprints; open goals
  without a merge; tasks without a parent; split operations with dependents left
  to reassign.

### 9. What the central server's schema must take

This ADR is an input to the central server's schema ADR. That schema must
hold:
- **the system,** above the project, with the project's `system_id`; the
  system's capabilities, rules, goals and functions, with their revisions and
  operations;
- **keys per system** for capabilities, rules and goals, and per project for
  tasks and findings, as today;
- **a goal whose tasks are in several projects,** possibly on several
  machines: the goal's state and its "every task done" proposal read every
  project of the system;
- **people on the system:** the owner who decides capabilities and rules is
  the system's. Whether a project can also have members of its own is for the
  people ADR (stage 2);
- **groups, apart from systems:** a container for people and permissions, as
  GitHub's and GitLab's are, which may hold several systems. A group in
  Foreman can then match a GitLab group without changing what a capability
  belongs to;
- **the history queries across a system's projects,** so a capability's page
  can show merges from the plugin, the API and the optimizer together.

### 10. Left open

- **The user-facing words:** whether Foreman's "project" is shown as
  "repository" and the system as "project", as the owner names Client A. This is
  for the owner, with the central server's ADR and before the design pass.
- **Groups:** what a group holds, whether groups nest, and how people's roles
  on a group reach its systems and projects. For the central server's and the
  people ADRs.
- **Sprints across projects:** a sprint stays in one project. Whether a
  system can run one sprint across its repositories is for the central server
  (`docs/directions/several-tasks-at-once.md`,
  `docs/directions/dependencies-across-sprints.md`).
- **Entry points** (pages, API endpoints, CLI and CAD commands) as elements,
  if file level ever proves too coarse (decision 4).
- **The pages:** a design pass first (FOR-166,
  `docs/directions/the-views-as-one-system.md`).
- **The Assay adapter:** after Assay's S4 (`docs/directions/assay-and-foreman.md`).
- **Mails and transcripts** have no route into Foreman yet, apart from intake.
  The gate is decided here; the readers are not.

## Build order

1. **What Foreman works out (§8):** file history, defects per file, what
   changes together, and the git fallback for long or missing file lists. No
   new records. It can land at any time and is useful on its own. A CLI read
   and an API read come first; pages wait for FOR-166.
2. **Refuse generated copies as a basis (§7).** Small, and it can land at any
   time.
3. **The system, capabilities, rules and their operations, and the
   proposals,** in the schema the central server's ADR settles, so the tables
   are made once.
4. **Goals and a task's parent,** with the escape-log rules (§6) and
   acceptance needing a parent.
5. **Functions,** and the guards' counts.
6. **The gate for proposals drawn from sources,** with the first source.

## Consequences

- The past can be read by what it is for (capability and rule), by where it is
  (file and path group) and by intent (goal), not only by sprint.
- Maintenance needs no bucket. A fix sits under the rule it restores. A
  dependency bump sits under the goal or rule a person gives it, and the files
  it touched show it in their history.
- Every new task carries one more field, but the field is usually filled
  without anyone typing it.
- The declared layer can decay, as capability maps do. It is kept to names,
  statements and links. Everything else is worked out, and every gap is a
  visible count.
- A system of one project, the common case, costs one row and changes
  nothing a user sees until it gets a second project.
