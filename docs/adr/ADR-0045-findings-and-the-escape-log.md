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

*Amended 2026-11-29 (FOR-130, as built; Claude's decisions):*

- **Every shipped role may send `signal.finding`**, the reviewers beside
  `progress` and `blocker`; `{signal_format}` lists only the signals a role
  may send. A signal that the same task's same step sent before (a digest of
  its task key, step, role and fields, kept on the finding's event) adds
  nothing, so a resumed stream or a retried step is one finding; the same
  defect from another step is a sighting.
- **Limits:** title 300, path 500, detail and evidence 20,000 characters, on
  every surface. Past one, a signal is `signal.invalid` naming the field and
  the limit, and a person's report is refused; text collected from a review
  is cut with a note.
- **Paths** are made relative to the repository from the project's folder or
  any checkout under the worktree root; a path outside is kept in the detail.
  *Amended 2026-11-30 by section 4's rule 8 (FOR-143).*
- **The verdict a review step stands on** is its latest completed verdict
  before the merge: a later one supersedes an approval whatever it said, a
  failed run is not a verdict, and only an approval is collected (deny,
  steer and escalate are not). *Replaced 2026-11-30 by rule 3 below.*
- **Once per task, kept by its key:** a trigger writes a waiting
  `review_collections` row with the task's first `engine.merge` since
  collecting began, in that event's transaction. The findings and the mark
  that they were collected are one transaction and the mark is
  conditional, so a restart leaves it waiting (collected at the next engine
  start) and a merge step run again, a second merge or a second collector add
  nothing. A failure is recorded on the row and as
  `engine.review_findings_failed`, and is not retried by itself.

*Amended 2026-11-30 (rules 1 to 5, from the review of FOR-130; Claude's
decisions, built in FOR-142):*

1. **Nothing in collecting reaches the merge.** Every read and write of it is
   guarded, at the merge step and at an engine start, where one task's error
   never stops another task's collecting or the rest of the maintenance pass.
   A failure is recorded on the row (`failed_at`, `error`) with its Activity
   line, in one transaction; when that write fails too, the row stays waiting
   and the next start tries again. Findings that were committed are never
   recorded as a failure: only what happens before the collecting commits
   counts, and the row's mark is conditional.
2. **Every finding of a verdict can be collected, and a failed collecting can
   be retried.** Lone surrogates (half of an escaped emoji) are replaced with
   U+FFFD as text comes in, for verdicts and signals alike, and again when an
   older verdict is read. Every S3 and S4 item is collected: its title is its
   first line that still shows once a bullet or number is taken off, or "A
   review finding with no title" when none does, so one unusual item never
   loses the others. A person retries a failed or waiting collecting with
   `foreman finding collect <task>` or `POST
   /api/v1/projects/{id}/findings/collect`; only a person may (not the engine,
   an agent, the manager, a proposal or a policy), the row records who
   (`collected_by`, the failure kept as history) and the Activity line says
   "retried by". A collected row is refused, so nothing is collected twice;
   a task with no merge to collect is refused. The failure's Activity line
   names the command. Until a row is collected, retention keeps the task's
   runs, whose verdicts the collecting reads.
3. **Only reviews of the final work count.** *Replaced 2026-11-30 by the
   amendment below (FOR-148).* For each review step, its last
   approving verdict is taken, and only when it was recorded after the last
   completed run of a step that works on the branch and gives no verdict (an
   agent's step that is not a review: develop, plan). An approval from before
   the work was redone judged code that did not land, and is not used even
   when its step did not run again (in `development_tiered`, a frontier
   approval of round one, after round two's triage approved alone). Foreman's
   own steps (bringing the branch up to date, the tests, a gate, the merge)
   are not work and drop nothing. A work step that ran and changed nothing
   still counts, so the rule needs no git. A review role is known by its
   verdicts on the task, so a reviewer's run that returned no record is not
   work.
4. **What happened and its Activity line are one write.** The line of a
   collecting (`engine.review_findings_collected` or `_failed`), and of an
   agent's finding or sighting (`engine.finding_reported` or `_sighted`), is
   saved in the transaction that makes the change, so a kill between them
   cannot lose it or write it twice. Logging and notifications run after the
   commit (`RunRecords.announce`); an error there loses only the log line or
   the notice. A merge with nothing to collect adds no line; a person's retry
   always adds one.
5. **Collect before pruning.** At an engine start, waiting collectings are
   handled before retention runs.

Collecting is once per task, and one rule says it: a task with any merge in
`task_merges` before the one being collected is not collected. That includes
a merge recorded before collecting existed, so a task merged before the
upgrade and merged again after it adds nothing (a second merge, a reopened
task's new reviews, add nothing either).

*Amended 2026-11-30 (which reviews count, made simple; Claude's decisions,
built in FOR-148; it replaces rule 3 above):*

- **For each review step, Foreman collects the last approving verdict that it
  accepted, from before the task's merge.** Nothing else is asked. A later
  deny, steer or escalation does not cancel the approval, and nobody asks
  whether the work changed after it. Deciding from the runs which steps were
  work was a guess, and it dropped valid reviews: a reviewer role that
  returns no record, and a later stage of a workflow. An outdated finding
  costs a person one decline; a dropped one is lost. The code that made the
  decision (`is_branch_work` and what only it used) is gone.
- **Each finding keeps the commit its review read** (the branch's head when
  the verdict's run ended, `found_commit`), which can be an earlier commit
  than the one that merged. `foreman finding show` prints it as "Reviewed
  commit", and the API gives it as `found_at.reviewed_commit` (beside
  `commit`) for a finding a review made.
- **Only a verdict Foreman accepted counts.** When Foreman refuses a verdict
  and asks again (an approval of a cut diff the reviewer did not read), the
  run still says `approve`, so the refusal is saved on the run
  (`runs.verdict_refused`), in the same write that completes it, since events
  can be pruned. A refused verdict is not collected and does not replace an
  accepted one of its step. Runs saved before count as accepted (migration
  43).
- **Findings of a verdict that was overruled are not collected.** An S1 or S2
  in a deny, steer or escalation is not collected, even when a custom
  workflow goes on to the merge despite it. In the shipped workflows those
  findings are sent back to the developer and fixed, so nothing is lost.
- **Text from an agent is cleaned without recursion, and all of it.**
  Cleaning never raises: JSON nested too deep for Python is a record that is
  not valid (asked for again, for every kind of record), never a failure of
  the run. The agent's final message is cleaned before it is read, and every
  event of its stream before it is saved, so half of an escaped emoji in a
  verdict's own words (`DENY: ... \ud83d`) no longer fails the task.
- **Smaller:** a title loses all its leading bullets and numbers (`- 1. `) as
  long as something visible is left; the retry command a failure's line
  suggests names the project (`foreman finding collect FOR-7 --project p1`);
  a retry that fails answers with its reason and says nothing was changed,
  through the API and the command line.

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

**Accepting** takes one or more findings of one project and makes one new
backlog task for them all, which is how S4s are grouped (rule 1 below; FOR-129
also attached them to a task that had not started, which rule 1 removed). The
new task is a `fix`, is already accepted
(ADR-0028), and names its findings. Its criteria are, for each finding, that
the defect no longer occurs, and that a check which fails without the fix
passes with it. For an escape, that check is the missing one. The person can
change the criteria or add labels, so `unclear` sends the task to the planner.

*Amended 2026-11-29 (rules B and C, from the review of FOR-129; Claude's
decisions):*

- **B. Findings are attached only to a task that has not started.**
  *Withdrawn 2026-11-29 by rule 1 below.*
- **C. Only a merge recorded after the finding was accepted fixes it.** A
  finding accepted into a task is `fixed` when that task is done and has an
  `engine.merge` later than the acceptance, and `closed by hand` when it is
  done without one. Times are compared parsed, not as strings. *(Where the
  merges are kept is rule 5 below, which replaced `tasks.merged_at`.)*

*Amended 2026-11-29 (rules 1 and 5, from the second review of FOR-129;
Claude's decisions):*

- **1. Accepting always makes a new task.** Attaching findings to an existing
  task copied their text into a task somebody else wrote, and three defects
  followed: a save from an older copy of the task (an edit, an Edit dialog
  left open, accepting a request) dropped the text and kept the link; a task
  with no criteria of its own skipped the planner, since it now had some; and
  the task's plain criteria lines became one criterion with the findings'
  bullets, so the review stopped checking them one by one. There is no
  `--task` on `foreman finding accept`, no `task` field on the API's accept,
  and no parameter for it in the mutation. Naming a task is refused, not
  ignored: the command line rejects the option, and the API refuses a body
  that names a task (or any field it does not know). One or more findings
  still make one new task. Attaching is to be designed again, in its own
  backlog task, without copying a finding's text into the task.
- **5. Every merge is kept for good, not one date.** With only the latest
  merge kept (`tasks.merged_at`), a task that merged, had a defect reported,
  and merged again looked, after retention, as if it had not merged before
  the report, which section 5's escape needs. A `task_merges` table holds
  one row per `engine.merge` event: the project and the task's key (by no
  foreign key to the task, so retention and deleting the task or its sprint
  never remove a row; its project is a foreign key, as a finding's is), the
  merge's time, the merge commit (`sha`) and the default branch's commit before it
  (`target_before`), both from the event and null where an old event has
  none. Triggers on `events` write the row in the same transaction as the
  event, whatever writes it, exactly once per event; the merges already
  recorded were filled in when migration 41 ran. A finding is fixed by any
  merge of its task later than its acceptance, compared as parsed times to
  the microsecond. A task without a key gets no row until it has one: when
  the store gives keys to keyless tasks (after the migrations, in the same
  upgrade, or at a later open), it records their merges then, once per
  event (rule E, 2026-11-29). `tasks.merged_at` and its trigger are gone.

Retention prunes run by run and event by event: a task whose history spans
the cutoff keeps its newer runs and events and loses its older ones, as it
did before findings. `foreman outcomes` counts what is left, as before; it
does not read `task_merges`. *(Corrected 2026-11-29: this section said a
task's history was pruned whole; it never was.)*

### 4. Repeats and limits

- **An exact repeat is another sighting, not another finding.** It matches on
  the project, the path without a line number, and the title with case,
  spacing and punctuation evened out (rules 2 and 3 below say exactly what is
  evened out). A sighting is an event on the finding that is already there.
  It never changes that finding's decision, so a declined finding stays
  declined. Where the earlier one is fixed or closed by hand, the report is a
  new finding that names it as the one that came back (rule 4 below says
  which earlier one).
- This catches the same report sent twice. Agents word the same defect
  differently, and recognising that is the triage agent's job, not a hash's.

*Amended 2026-11-29 (rules 2 to 4, from the second review of FOR-129;
Claude's decisions; rule 4 replaces FOR-129's rule F):*

- **2. When it is unclear whether two reports are the same, they are two
  findings.** A false match can hide a defect behind a declined finding; a
  missed one costs a duplicate, which a person marks. In a title only case,
  spacing, quotation marks and backticks are evened out, and the sentence
  punctuation `. , ; : ! ?` at the end of a word. Every other character is
  kept: operators, `#`, `+`, `-`, `!=`, digits and combining marks (the text
  is put in Unicode's composed form, which changes no character). "size < 0"
  and "size > 0", "C++" and "C", "C#" and "C", and "x != 0" and "x = 0" are
  different findings.
  *Amended 2026-11-29 (rule B, from the review of 5b148e8; Claude's
  decision): word by word.* The composed, casefolded title is split on
  spacing. In each word the sentence punctuation at its end is left out, and
  only then its quotation marks and backticks; a step that would leave the
  word empty is not taken, and the word keeps what it had before it. So
  `','` and `';'`, `..` and `.`, a `!` and a `?` that stand alone, and two
  different unclosed quotation marks all stay different. Removing the
  quotation marks first made a quoted mark look like sentence punctuation.
  `"done."` and `"done"` differ too (the dot is inside the quotes), which
  costs only a duplicate; `"done"` and `done.` match.
- **3. A line number is left out of a path only where it cannot be part of
  the name.** Left out at the end of a path: `:N` with ranges, lists, columns
  and `L` forms (`:12`, `:12:3`, `:10-20`, `:1, 4-6`, `:L10-L20`); `#LN` with
  the same (`#L7`, `#L10C1-L20C5`, `#L10,L20`, `#L10-L20,L30`); a trailing
  `:`. `(N)`, `(N,M)`, `(N-M)`, ` line N` and ` (line N)` are left out only
  directly after a file extension (`a.py(12)`, `a.py line 12`): `notes (2)`
  and `report(2024)` are names and stay. *Trade-off:* `image:3` is taken as
  the file `image` at line 3. A name ending in a colon and digits is rare, and
  a path written with its line is common; such a file's reports match each
  other's, never another file's.
  *Amended 2026-11-29 (rule C, from the review of 5b148e8; Claude's
  decision):* an extension that lets them go has a letter in it, so
  `release-1.2(3)` and `report.2024(3)` stay whole, as do
  `docs/assembly line 2` and `docs/assembly line 3`, which are two paths.
  `:N` is unchanged. Paths are put in Unicode's composed form, as titles are.
- **4. Which match a repeat lands on.** Each match is resolved to the finding
  it repeats (a duplicate to its original). If any of those is open, open
  again or being fixed, the report is a sighting on the most recent of them.
  Otherwise the most recently reported decides: if it is declined, the report
  is a sighting on it; if it is fixed or closed by hand, a new finding that
  names it. "Most recently reported" goes by when the finding was made, its
  key's order (`FOR-F12` after `FOR-F9`), never by a sighting or a decision;
  a resolved finding is as recent as the newest match that resolves to it.
  So a defect that came back and was fixed again is not hidden behind an
  older, declined report of it. *(Rule A, 2026-11-29, from the review of
  5b148e8: only the keys of findings that match the report count; the key of
  an original that does not match it never does. The first build counted it,
  so a defect that came back became a sighting on an unrelated declined
  finding.)*
- **6. A title is one line.** Reporting turns line breaks and other control
  characters into single spaces, on every surface, and refuses a title with
  nothing visible in it: only spacing, control and format characters (rule D,
  2026-11-29: a zero-width space, a byte order mark or a direction mark
  alone is refused; a format character inside a visible title is kept). A
  finding's text never adds a criterion of its own to the task it is accepted
  into, or breaks that list apart.
- **A task may file at most `max_filings_per_task`** (default 10) findings and
  tasks by signal, counted over all its runs, so a retry or a loop gets no
  fresh allowance. A sighting does not count. Past the limit a filing is
  refused and recorded, and the step carries on. This and the same
  exact-repeat rule for `task_created` are FOR-83. Findings collected from
  reviews do not count towards it.
  *Built in FOR-83.* The count is by the task's key, from what is kept for
  good: agent findings from their `finding.reported` events (source `agent`,
  carrying a signal's digest, by `found_task_key`) and tasks from the table
  `agent_task_filings`, written in the filing's own transaction, because the
  `engine.*` events are prunable and a filed task can be deleted. The limit
  is checked in the transaction that would write the filing, after the replay
  (digest) and repeat checks. A `task_created` repeats a task of the project
  that is filed, open, planned, in progress, blocked or declined, by the title
  evened out as findings' are; a done or cancelled one is not repeated. A
  refused signal is recorded as `signal.rejected` with its digest, once.

*Amended 2026-11-30 (rules 7 to 9, from the review of FOR-130; Claude's
decisions, built in FOR-143. They are that task's rules 1, 3 and 4):*

- **7. Everything that tells two reports apart is in the match key.** What is
  stored and shown may be shorter than what is compared. When a title was
  made from a longer text, as a review finding's is (its first line, cut to
  300 characters), the key also holds the whole text, evened out as a title
  is, as a digest on a line of its own. When the title is the whole text,
  the key is the title's own, so a person's or an agent's report of the same
  line matches it. A path outside the repository is stored only in the
  detail, but it counts in the key, evened out as paths are; it never
  matches no path or a path inside. The repository's own folder has the key
  `//(the repository's own folder)` (rule 11). *Why:* the first build keyed a review
  finding on its first line alone and dropped an outside path before making
  the key, so different findings became sightings, even on a declined one
  (rule 2: when unclear, two findings). No database had findings yet, so
  the stored key changed without a migration.
- **8. Paths from any checkout, under any worktree root.** The project's
  folder and its worktree root are compared both as configured and as
  resolved, and a path written through a link they do not name is tried
  again resolved, so a symlinked folder works either way. A root inside the
  repository's folder is the project's alone; under a root outside it,
  which another project may share, only this project's own task worktrees
  and sandbox clones are the repository. A folder may be gone by the time
  its report is read, so the disk decides only where it can (a worktree
  still there is ours when git links it to this repository); otherwise its
  name does: the key of one of the project's tasks, or a key in its merges,
  never a name that only has the project's key prefix (corrected 2026-11-30,
  FOR-155). Another project's folder is outside. A path is normalised before it is checked
  and before it is stored: `//` never makes it absolute, and no stored path
  is absolute or leaves the repository. The note an outside path leaves in
  the detail counts towards the detail's limit. A project setting that does
  not validate never stops a report. Only an absolute path reads the
  settings, and it is then kept in the detail with a note that says why it
  was not checked. A report with no path, and a relative path, read none: a
  relative path is stored as written, and one through
  `.foreman/worktrees/<key>/` is stored relative to that worktree, through
  the project's root when the settings validate and through the default root
  `.foreman/worktrees` when they do not (corrected 2026-11-30, FOR-155).
- **10. A signal's size is judged by its decoded fields.** *Amended
  2026-11-30 (FOR-155; Claude's decision; it replaces FOR-150's bound of six
  times the field limits).* JSON writes a character outside the basic plane
  as twelve, so no multiple of the field limits is safe. Each decoded field is
  checked against its limit (rule on limits above), with the guards on nesting
  depth and number size. The raw line is bounded only against memory, at 8 MB
  (`MAX_SIGNAL_CHARACTERS`), far above what the fields allow. Past it, the
  line is not read as JSON: when `"type"` can be seen (at its start or end) as
  `blocker`, the task is blocked with "a blocker too large to read"; any
  other signal is recorded as invalid with its type when it can be seen. A
  signal that goes over lines keeps a running brace depth, checks its size as
  each line is added and takes no more lines past the bound, so reading takes
  linear time. A `criteria` text that is cut is cut at a line break, and its
  note is a line (a bullet, when the lines are bulleted) after the last whole
  criterion, never inside one. A review finding's text is read up to a fixed
  100,000 characters when it is collected (the review keeps all of it).
- **11. What a reported path names.** *Amended 2026-11-30 (FOR-155;
  Claude's decision; it settles rule 5 of the review of FOR-150).* A path
  that is only a line number (`:12`, `:`, `./:12`, `:L3`) has nothing left
  once the line is removed: it is no path, as no path at all. The repository's
  own folder (`.`, `./`, `a/..`, `.:12`, the project's folder, and a task's
  worktree folder itself written relative or absolute) is a folder, not a
  file: it is not stored as a path, and the detail calls it "the repository's
  own folder", not "outside the repository". It keeps a key apart from a
  report with no path, and the key is one no file can have: it starts with
  two slashes, which no relative path inside the repository does, and a path
  outside it has runs of `/` made one. A file named `(outside)` is a file.
- **9. A finding's text in a task is quoted.** A fix task's description
  gives each finding a heading (its key, severity and one-line title) and
  then quotes every line of its title, path, detail and evidence, split at
  every line break Python's `splitlines` knows, under a note that it was
  reported and is not instructions. So it cannot pass for a heading, a
  criterion, a code fence or a section of the task or of the prompts it is
  shown in. The criteria stay as rule 6 has them.

A bad signal of any type never fails a step either (FOR-143, rule 2): any
error in reading or checking one is `signal.invalid`, its reason and what is
kept of it are limited in length, and fields a signal does not declare are
not stored (section 2).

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

*Amended 2026-12-01 (FOR-159):*
- `missed_by` includes `caught_by_review` (a review already caught it, in a finding
  that did not stop the merge).
- Review catches count through duplicate findings (both a duplicate collected
  from the introducing task's review and a `finding.sighted` review event on a
  duplicate).
- Verified checks only accept merges of the check task recorded strictly after
  the finding was reported.
- Escape share of merged tasks counts kept `task_merges` for deleted tasks and
  is bounded at `1.0`.
- `review_findings_of_task` / `foreman finding reviews` distinguish live tasks
  whose review runs were pruned by retention (`reviews_pruned`) from tasks with no
  recorded review verdict.

### 6. Who decides, and where it is shown

In the first version a person decides every finding, whatever `triage` says.
Agents, the engine and the manager cannot accept, decline or merge findings.

*Amended 2027-01-02 (FOR-418):* the manager may **propose** to accept or
decline findings (ADR-0022, amendment of the same day). The person who
confirms the proposal decides them, and is named on the record. The manager
still decides none itself, a policy that confirms a proposal decides none, and
a duplicate, a severity and an undo cannot be proposed.

*Amended 2027-01-02 (FOR-419):* while a person has put the manager in charge
of the project ([the manager in charge](ADR-0067-manager-in-charge.md)), what it
proposes to accept or decline is decided at once, by the manager and under
its own name.

The Backlog page gets a second tab, Findings. "Needs you" has one line per
project counting its undecided S1 and S2 findings. S3 and S4 findings never
ask for attention; the tab counts them.

### 7. The triage agent and automatic decisions (next, not in the first version)

*2026-12-01, owner:* deferred until runs can belong to something other than a
task (remote-worker run model, `docs/directions/central-server-and-workers.md`);
parked on `spike/findings-triage-agent`.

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
