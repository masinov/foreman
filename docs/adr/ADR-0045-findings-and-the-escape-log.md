# ADR-0045: What Is Found Is A Finding, And An Escape Is One Kind

- **Status:** accepted (owner, 2026-11-29: "Go."; the survey and the detailed
  rules are Claude's)
- **Date:** 2026-11-29
- **Builds:** ADR-0040 item 9 (the escape log, section 1 rule 7)
- **Builds on:** ADR-0014 (policy), ADR-0021 (the backlog), ADR-0028
  (acceptance is the permission to start work), ADR-0041 (records)
- **Direction:** `docs/directions/agents-report-the-bugs-they-find.md`

## Context

Foreman can turn filed work into a running task: the backlog, the `triage`
policy and automatic pickup. It has no reliable way to collect defects.

- A developer can file a task (`signal.task_created`). Agents had done so 14
  times by 2026-11-29, twice for a fix. One developer described a defect in
  its report and filed nothing (FOR-118).
- A reviewer may file nothing. Its S1 and S2 findings send the work back. Its
  S3 and S4 findings stay in the review: 85 on approved reviews, over 39
  tasks, became no task by themselves.
- Nothing looks for a repeat (FOR-126 repeated FOR-125) or limits filings
  (FOR-83).
- ADR-0040 wants a defect found after review recorded with the check that
  should have caught it, and that check added. Sprint 70's were recorded only
  in fix tasks and an operator's notes.

**Survey (2026-11-29).**
- *DefectDojo* keeps findings from many tools in one queue, with a choice of
  matching rules per tool (the tool's own id, a hash of chosen fields, or
  both). Its documented same-tool example leaves the line number out.
- *SARIF*, as GitHub's code scanning reads it, matches a result across runs by
  `partialFingerprints`, and depends on stable file paths.
- *Escape analysis* (practitioner sources) gives each escape one cause: the
  earliest check that should have caught it. Naming every layer leads to no
  change. It asks which check was missing, not who was at fault.
- Research on agents that fix bugs treats reproducing the bug as a step of its
  own.

None is adopted as a service. A finding's decision is a Foreman task under
Foreman's policy, so a second store would have to be kept in step with it.
Three rules are taken: match without line numbers, one cause per escape, and
reproduce before fixing. A SARIF importer can become a source later.

## Decision

### 1. A finding is a record of its own, not a task

A finding is something believed to be wrong. A task is work somebody agreed to
do. A `findings` table holds, for each one:

- its project and a key of its own (`FOR-F12`);
- `title`, `detail`, `severity` (S1 to S4, with the reviewers' meanings),
  `evidence` (what was run or read, and what it showed), and optionally
  `path`;
- `source` (`agent`, `review` or `person`), who reported it, and the task, run
  and commit it was found at, where there are any;
- its decision (section 3) and, for an escape, section 5's fields.

What was reported is not edited afterwards. A person may correct the severity;
the event keeps both values. Every change goes through `foreman/mutations` and
is recorded as an event with who made it.

Work that is not a defect is still filed with `signal.task_created`.

*Amended 2026-11-29 (rule A, from the review of FOR-129; Claude's decision):*
**a link to a task is its task key.** A task id is a slug of its title, free
again once the task is deleted, so a finding linked by id attached itself to
a later, unrelated task with the same title. Task keys are never reused.
Every link a finding holds to a task (where it was found, and the task it
was accepted into) is the task's key in the finding's project, and every
read of one goes by the key. A run is named by its id, and a run given as
where a finding was found must belong to the task given.

### 2. Where findings come from

- **An agent, while it works:** `signal.finding` with `title`, `detail`,
  `severity`, `evidence` and an optional `path`. The step carries on. The
  shipped developer, planner and reviewers may send it.
  - A defect in the task's own change is not reported. The developer fixes it;
    a reviewer puts it in its verdict.
  - A defect elsewhere is reported, and is neither fixed in this task nor a
    reason to send it back.
  - A defect that stops the work is also a `blocker`.
- **A review, when the task merges.** From each review step, Foreman takes the
  last verdict that approved the work, and its S3 and S4 findings become
  findings. Collecting them at the merge, and not at the approval, keeps out
  repeats from earlier rounds and findings about code that never landed. It
  happens once per task. A failure to collect is recorded and never fails a
  merge. A task marked done by hand collects nothing.
- **A person,** from the command line, the API or the dashboard.

Other systems (intake) come later, with trust per token (FOR-84). Reviews
merged before this lands are not collected; they are the triage agent's first
test (section 7).

### 3. A finding's state is worked out, never stored twice

Only the decision is stored: none, **accepted** into a task, **duplicate** of
another finding, or **declined** with a reason. The state shown is worked out
from the decision and, when accepted, from its task:

| Decision | Its task | State |
|---|---|---|
| none | | open |
| accepted | not finished | being fixed |
| accepted | done, with a merge recorded after the acceptance | fixed |
| accepted | done, with no merge recorded after the acceptance | closed by hand |
| accepted | cancelled, declined or deleted | open again |
| duplicate | | the state of the finding it repeats |
| declined | | declined |

A fix that was dropped therefore brings its finding back without anyone
remembering to reopen it. A duplicate always names a finding that is not
itself a duplicate: marking one moves any that pointed to it, and a finding
cannot repeat itself. A person may undo a decision.

**Accepting** takes one or more findings of one project. It either makes one
backlog task for them all, which is how S4s are grouped, or attaches them to a
task that has not started (rule B below). The new task is a `fix`, is already accepted
(ADR-0028), and names its findings. Its criteria are, for each finding, that
the defect no longer occurs, and that a check which fails without the fix
passes with it. For an escape, that check is the missing one. The person can
change the criteria or add labels, so `unclear` sends the task to the planner.

*Amended 2026-11-29 (rules B and C, from the review of FOR-129; Claude's
decisions):*

- **B. Findings are attached only to a task that has not started:** one in
  `triage` or `todo` that has never run a step (a reopened task has) and that
  no engine holds. This replaces "a task that has not finished". The task is
  read again and checked inside the accepting transaction, never trusted
  from the caller's copy, so the engine cannot start it between the check and
  the write. The same transaction names each finding in the task's
  description and adds its criteria, exactly as for a new task, so the
  developer and the reviewer are given them. Nothing is accepted into a task
  without its agents being told. Any other task is refused, saying to accept
  into a new task.
- **C. Only a merge recorded after the finding was accepted fixes it.** A
  finding accepted into a task is `fixed` when that task is done and has an
  `engine.merge` later than the acceptance, and `closed by hand` when it is
  done without one. Times are compared parsed, not as strings. When the task
  last merged is kept on the task (`tasks.merged_at`), so retention, which
  prunes a task's history whole, does not change a finding's state or
  leave part of a task's history for `foreman outcomes` to count.

### 4. Repeats and limits

- **An exact repeat is another sighting, not another finding.** It matches on
  the project, the path without a line number, and the title with case,
  spacing and punctuation evened out. A sighting is an event on the finding
  that is already there. It never changes that finding's decision, so a
  declined finding stays declined. Where the earlier one is fixed or closed by
  hand, the report is a new finding that names it as the one that came back.
- This catches the same report sent twice. Agents word the same defect
  differently, and recognising that is the triage agent's job, not a hash's.
- **A task may file at most `max_filings_per_task`** (default 10) findings and
  tasks by signal, counted over all its runs, so a retry or a loop gets no
  fresh allowance. A sighting does not count. Past the limit a filing is
  refused and recorded, and the step carries on. This and the same
  exact-repeat rule for `task_created` are FOR-83. Findings collected from
  reviews do not count towards it.

### 5. An escape

A person names the task that let the defect in (`introduced_by`). A finding is
an **escape** when that task had a recorded merge before the finding was
reported, and the finding was not collected from that task's own review. A
known S3 that was merged is not an escape, because a check did catch it. This
is worked out from the records, like the state.

Each escape also has:
- `missed_by`, exactly one, the earliest that should have caught it:
  `criteria` (the criteria or the plan), `tests`, `review`, `person` (a
  person's gate) or `no_check` (nothing of that kind exists yet);
- `missing_check`: the check to add, in a sentence;
- how the check was added, one of two ways:
  - **verified:** a path and the task that added it. Foreman requires the
    task's recorded merge to have added or modified the path, and the path to
    exist on the default branch;
  - **a person's word,** with a note, for a check outside the repository (a
    role kept in the database, a CI setting). It is shown as a person's word.

An escape is **closed** only when its state is `fixed` (or `closed by hand`)
and its check is recorded as added. Until then it is listed as open, even when
the fix has merged. Declined findings and duplicates are not counted.

`foreman outcomes` and its API count escapes: open and closed, by `missed_by`,
by the role that did the work and the one that reviewed it, and as a share of
merged tasks. A cause that repeats is the reason to add a rule to `AGENTS.md`
(ADR-0040); Foreman shows the repeat and a person adds the rule.

### 6. Who decides, and where it is shown

In the first version a person decides every finding, whatever `triage` says.
Agents, the engine and the manager cannot accept, decline or merge findings.

The Backlog page gets a second tab, Findings. "Needs you" has one line per
project counting its undecided S1 and S2 findings. S3 and S4 findings never
ask for attention; the tab counts them.

### 7. The triage agent and automatic decisions (next, not in the first version)

These are settled now; the details come in an amendment when they are built,
informed by what the first version collects:

- Triage is done by a different role from the one that reported. It works in
  the sandbox with no write scope. It tries to reproduce the defect, proposes
  duplicates, a severity, criteria and `introduced_by`, and returns a record.
- It recommends. A `findings` decision in the policy matrix decides, by
  severity, source and whether the defect was reproduced. The default is
  `human`.
- A finding that was not reproduced, would change intended behaviour, or came
  from a source without trust always goes to a person.
- A finding accepted by policy becomes a backlog task, so ADR-0028's limit
  applies before it starts, and `merge_approval` still decides its merge.
  "Fix automatically, and ask me before merging" is one setting each.

## Consequences

- **Reviewers' small findings stop being lost, and the list will be noisy at
  first.** That is why the first version asks for no attention over S3 and S4,
  lets a person decide many at once, and automates nothing.
- **Agents get a second way to file.** Their prompts must say which to use: a
  defect is a finding, other work is a task. Spec section 6's signals are
  revised when the signal lands.
- **A project's own copy of a role does not get the new signal or prompt**
  until it is copied again (FOR-98).
- **Some escapes are closed on a person's word.** They are marked as such
  rather than claimed as verified.
- **Rejected:**
  - findings as tasks with a special status: every reader of tasks would have
    to leave them out, and one finding could not share a task with another;
  - putting reviews' findings straight into the backlog: 85 unread tasks;
  - storing the state: it would go stale when its task is cancelled;
  - a separate tracker or DefectDojo: see the survey;
  - letting the agent that reported a defect accept it;
  - building automatic decisions first: nothing yet shows how good the
    reports are.

Sources: [DefectDojo deduplication](https://docs.defectdojo.com/en/working_with_findings/finding_deduplication/deduplication_algorithms),
[SARIF in code scanning](https://docs.github.com/en/code-security/reference/code-scanning/sarif-files/sarif-support),
[an escape taxonomy](https://tessl.io/registry/testland/defect-escape-taxonomy),
[defect escape analysis](https://www.agileconnection.com/sites/default/files/article/file/2012/XDD6919filelistfilename1_0.pdf),
[LLM agents for bug fixing](https://arxiv.org/html/2411.10213v2).
