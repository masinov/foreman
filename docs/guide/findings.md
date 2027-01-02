# Findings: what is found wrong, and a person's decision on each

ADR-0045 defines findings. This topic says how to use them today: the
record, its states, where findings come from (a person, an agent as it works,
a review at the merge) and the commands. A defect elsewhere is a finding, and
other work is a task: an agent that finds a defect outside its task's own
change sends a `finding` signal, and follow-up work that is not a defect a
`task_created` signal. The escape fields and the dashboard's Findings tab come
in later tasks.

## A finding is not a task

A finding is something believed to be wrong; a task is work somebody agreed
to do. A finding has a key of its own per project, `FOR-F12`, which is never
given twice and never looks like a task key (`FOR-12`). It records:

- `title`, `detail`, `severity` (`S1` worst to `S4`, the reviewers'
  meanings), `evidence` (what was run or read and what it showed) and an
  optional `path`;
- its `source` (`agent`, `review`, `person` or `engine`), who reported it, and the task,
  run and commit it was found at (the run must be one of that task's);
- a person's decision: none, accepted into a new task, a duplicate of another
  finding, or declined with a reason.

A title is one line: line breaks and other control characters in it become
single spaces when it is reported, whatever the surface, and a title with
nothing visible in it (only spacing, control and format characters such as a
zero-width space) is refused. A format character inside a visible title is
kept. So a finding's title never adds a criterion to the
task it is accepted into.

A finding names a task by its **key** (`FOR-12`), never by its id: an id is
a slug of the title and is free again once the task is deleted, while a key
is never given twice. So a deleted task's findings never pass to a later task
with the same title.

What was reported is never edited. A person may correct the severity; the
event keeps both values. Every change is a `finding.*` event naming who made
it and through which surface (`via`: `cli`, `dashboard`, `engine`).

## Its state is worked out

Only the decision is stored. The state every surface shows is worked out from
the decision and, when accepted, from its task:

| Decision | Its task | State |
|---|---|---|
| none | | open |
| accepted | not finished | being fixed |
| accepted | done, with a merge recorded after the acceptance | fixed |
| accepted | done, with no merge recorded after the acceptance | closed by hand |
| accepted | cancelled, declined or deleted | open again |
| duplicate | | the state of the finding it repeats |
| declined | | declined |

So a fix that was cancelled, or a task that was deleted (alone or with its
sprint), brings its findings back as **open again** without anyone reopening
them. A merge from before the acceptance does not count: the task merged
something else. Any merge of the task after the acceptance does, compared as
times to the microsecond, whatever zone or form each is written in.

Every merge of a task is kept for good in `task_merges`: one row per
`engine.merge` event, with the project, the task's key, the time, the merge
commit and the default branch's commit before it (null where an old event
did not record them). Triggers on `events` write it in the event's own
transaction, whatever writes the event, and once per event. A task without
a key gets its rows when it is given one. Retention and
deleting the task or its sprint never remove a row, and a later task that
reuses the id has none of them (its key is new). So a fixed finding stays
fixed, and a task that merged before a report and again after still shows
both merges. When a person corrects which commit is a task's merge
(`foreman task correct-merge`), the correction adds a row and the earlier one
is kept with `superseded_by`; findings read only the rows that stand.

Retention never prunes a finding's events (they have no run or task). It
prunes a task's history run by run and event by event, as it always has: a
task whose history spans the cutoff keeps the newer part and loses the older.
`foreman outcomes` counts what is left and does not read `task_merges`.

## Who decides

A person decides every finding: accept, decline, mark a duplicate, correct a
severity or undo. An agent, the engine, the manager (a command in a manager
session) and another system are refused in the mutation layer, whatever the
surface.

The manager may propose two of these, and the person who confirms the proposal
decides them (ADR-0022): `accept_findings` (one or several, into one new fix
task, with an optional title) and `decline_findings` (one or several, with one
reason). They are named by key or id. Confirming does what `foreman finding
accept` and `foreman finding decline` do. If one of the findings was decided
after the proposal was made, the whole proposal fails and says which.

Who may report: a person, from the command line, the API or (later) the
dashboard; an agent, by its `finding` signal; and a review, whose S3 and S4
findings are collected at the merge; and the engine itself, for an unstable
test. The manager cannot
(`finding add` is not a command a manager session may run, and no operation of
a proposal reports one), and neither can a project API token, which opens only
the intake route.

## Repeats

The same report sent again is not a second finding. It matches on the
project, the path without its line number (`a.py:12` is `a.py`) and the title
with a few things evened out. When it is unclear whether two reports are the
same, they are two findings: a duplicate costs a person one `duplicate`, a
false match could hide a defect behind another finding's decision.

**The title.** Only case, spacing, quotation marks and backticks are evened
out, and the sentence punctuation `. , ; : ! ?`, word by word: in each word
the punctuation at its end is left out, then its quotation marks and
backticks, each step only where it leaves something. Everything else counts:
"size < 0" and "size > 0", "C++", "C#" and "C", "x != 0" and "x = 0" are all
different, and so are letters that differ only in a vowel sign or an accent.
So are `','` and `';'`, `..` and `.`, a lone `!` and a lone `?`, two
different unclosed quotation marks, and `"done."` and `"done"` (the dot is
inside the quotes); `"done"`, `done.` and `Done` match.

**The path.** Left out at the end of any path: `:12`, `:12:3`, `:10-20`,
`:1, 4-6`, `:L10-L20`; `#L7`, `#L10C1-L20C5`, `#L10,L20`, `#L10-L20,L30`; a
trailing `:`. Left out only straight after a file extension with a letter in
it: `(12)`, `(12,3)`, `(10-20)`, ` line 12` and ` (line 12)` (`a.py(12)`,
`a.py line 12`). `./a.py` is `a.py`, and a path is put in Unicode's composed
form. A name that holds digits, a colon or a number in brackets is kept
whole: `v2.py`, `a:b.py`, `notes (2)`, `report(2024)`, `release-1.2(3)`,
`report.2024(3)`, and `docs/assembly line 2`, which is not
`docs/assembly line 3`. The one trade-off: `image:3` is read as `image` at
line 3.

**Everything that tells two reports apart is compared** (FOR-143, rule 1),
even where less is stored and shown:

- A review finding's title is its first line, cut to 300 characters. When
  that is not its whole text, the match key holds the whole text too,
  evened out as a title is, as a digest on a third line (`match_key`'s
  `text`, `review_match_text`). Two review findings that differ only after
  the first line or after 300 characters are two findings, and a different
  one is never hidden behind a declined one. Only the first 20,000
  characters (the detail's limit, `MAX_COMPARED_CHARACTERS`) are compared,
  cut before they are evened out, and punctuation is taken off a word with
  `str.rstrip`, never a pattern, so comparing takes time in proportion to
  the text: it runs in the collecting transaction, which holds the write
  lock. Every pattern run on agent or review text is checked for the same
  cost (`tests/test_review_text_comparison_cost.py`). A review finding of one line
  (a bullet taken off) keeps the title's own key, so an agent's or a
  person's report of the same line matches it.
- A path outside the repository is not stored as a path, only in the
  detail, but it is in the key, evened out as paths are (`//` is `/`,
  line numbers left out): one title at two outside paths is two findings,
  and an outside path never matches no path or a path inside.

The match key is stored; findings made before FOR-143 keep theirs (no live
database had any).

**Where a repeat lands.** Each matching finding is taken as the one it
repeats (a duplicate as its original). Then:

- if any of them is open, open again or being fixed, the repeat is a
  **sighting** on the most recently reported of those;
- otherwise the most recently reported decides: declined, a sighting on it;
  fixed or closed by hand, a **new** finding that names it ("came back after
  FOR-F3").

"Most recently reported" is by key, the order findings were made in
(`FOR-F12` after `FOR-F9`), never by a sighting or a decision, and only the
keys of findings that match count: an original reached through a duplicate
is as recent as its newest matching duplicate, not as its own key. A sighting is
counted, listed by `finding show` with its detail and evidence, and never
changes a decision (a declined finding stays declined).

Differently worded reports of one defect are not caught; that is the triage
agent's job later (ADR-0045 section 7). Mark them duplicates by hand.

## Where agents' and reviews' findings come from

**An agent's signal.** `FOREMAN_SIGNAL: {"type": "finding", "title": ...,
"severity": ..., "detail": ..., "evidence": ..., "path": ...}` (path optional).
Every shipped role may send it (`[signals] allowed`); a role file that names
its signals without `finding` is refused it (`signal.rejected`). The parser
checks the fields and their limits (title 300, path 500, detail and evidence
20,000 characters). Hard limits are a finding's alone: a finding past one is
`signal.invalid` with the signal's name and the reason, and the step goes on.
A long `message` (`progress`, `blocker`), `description` or `criteria`
(`task_created`) is cut at 20,000 characters, with a note
(`[cut at 20000 characters]`), and the signal is read: a long blocker still
blocks and a long task is still filed. `criteria` may be a list of texts,
joined into lines; any other wrong type is invalid. The size check is on the
decoded fields (ADR-0045 rule 10). The raw line is bounded only against
memory, at 8 MB (`MAX_SIGNAL_CHARACTERS`), so text JSON escapes (up to twelve
characters for one emoji) is never refused for its raw length. A line past it
is not read: its `"type"` is looked for at its start and end, a `blocker` blocks
the task ("a blocker too large to read"), and any other signal is invalid with
its type when it can be seen. A signal over lines keeps a running brace depth
and checks its size as each line is added (`_take_signal`), so an unclosed one
is read in linear time. Cut `criteria` are cut at a line break, with the note
as a line after the last criterion (a bullet of its own when the lines are
bulleted). A review finding's text is read to 100,000 characters when it is
collected (`MAX_REVIEW_TEXT_CHARACTERS`). *A bad signal never fails a step*
(FOR-143, rule 2, every signal type): any error in reading or checking one
(a number with too many digits, nesting too deep, a line over that bound,
a field that is not text) is `signal.invalid`. Only a signal's
own fields are kept (`SIGNAL_FIELDS` in `foreman/runner/signals.py`), the
reason is cut to 500 characters and what is kept of an unreadable signal to
1,000. A refused or invalid signal is a line in the run's Activity; all of
them in one run are one line with a count. `SignalHandler._report_finding`
(`foreman/engine/signals.py`) sends it through `report_finding` with the task,
the run and the task branch's head; the run gets `engine.finding_reported` or
`engine.finding_sighted`, written in the finding's own transaction (a kill
keeps both or neither; the log line and the notice come after the commit,
`RunRecords.announce`). The same path is reached from the task's worktree,
the review sandbox and a resumed or retried step. Half of a surrogate pair in
a signal (or a verdict) is replaced with U+FFFD as it is parsed
(`foreman/domain/text.py`), so it can be stored.

- *Paths* (FOR-143, rule 3). `repo_relative_path`
  (`foreman/domain/findings.py`) makes an absolute path relative to the
  project's folder, or to the checkout it sits in under the worktree root (a
  task's worktree, `_sandbox-<key>`). Both folders are compared as configured
  and as resolved (`checkout_folders`), and a path written through a link
  they do not name is tried again resolved, so a symlinked folder works
  either way. A root inside the repository's folder (the default) is the
  project's alone. A root outside it may be shared: there only this
  project's task worktrees and sandboxes are the repository
  (`is_project_checkout`): a worktree still on disk when git links it to
  this repository, and otherwise (it may be gone by the time the report is
  read) a name that is the key of one of the project's tasks, or a key in its
  merges (`task_merges`), not one that only has the project's key prefix.
  Any error while checking a path (a folder name too long for the disk, an
  unreadable folder) means the path is outside the repository, and the report
  is kept. Another project's folder, and the integration worktree when it is not ours, are
  outside. A path is normalised before it is checked and before it is
  stored (`//` is `/`, `.` and `..` resolved), so no stored path is
  absolute or leaves the repository. A path outside the repository
  (elsewhere, `~`, climbing out with `..`, the worktree root itself) is not
  stored as a path; the detail keeps it, with a note that counts towards the
  detail's limit (a report over it is refused). When the project's settings
  do not validate, a report with no path still works (it reads no
  settings), and one with an absolute path keeps it in the detail, saying
  why it was not checked. Only an absolute path reads the settings: a
  relative path is stored as written, and one through
  `.foreman/worktrees/<key>/` (when the settings validate) is stored
  relative to that worktree (through the default root `.foreman/worktrees`
  when the settings do not validate). `classify_path` says what a path
  names: inside, outside, no path, or the repository's own folder. A path that
  is only a line number (`:12`, `:`, `./:12`, `:L3`) is no path. The
  repository's own folder (`.`, `./`, `a/..`, `.:12`, the project's folder, a
  task's worktree folder itself written either way) is not stored as a path,
  and the detail calls it "the repository's own folder"; its key
  (`OWN_FOLDER_KEY`, `//(the repository's own folder)`) is its own, not that of
  a report with no path, and no file can have it (a file named `(outside)` is a
  file). This applies to every surface. `foreman finding collect` with the key
  of a deleted task that two projects have rows for asks which project
  (`--project`); a retry for a deleted task says its reviews went with it.
- *Seen again.* The signal's digest (task key, step, role and its fields) is
  kept on the finding's event; the same digest again lands on nothing new, so
  a resumed stream or a retried step is one finding. The same defect from
  another step is a sighting, as any exact repeat.

**A review, at the merge.** A trigger on `events` writes a waiting
`review_collections` row (project, task key) with the task's first
`engine.merge` since migration 42, in the merge event's transaction. Once per
task: a task with any other merge in `task_merges` (also one from before the
upgrade, migration 43) gets no row; a task marked done by hand has none. Right after the
merge step, `ReviewFindings.collect` (`foreman/engine/review_findings.py`)
runs `collect_review_findings` (ADR-0045 section 2, rules 1 to 5 of
2026-11-30):

- *Which verdicts* (`collectable_verdicts`, the amendment of 2026-11-30). For
  each review step, its last approving verdict that Foreman accepted, from
  before the task's merge. A later deny, steer or escalation does not cancel
  it, and nothing asks whether the work changed afterwards: an outdated
  finding costs one decline, and a dropped one is lost. A verdict Foreman
  refused and asked again about (an approval of a cut diff, unread) has
  `runs.verdict_refused` set in the write that completed the run, so it never
  counts and replaces no accepted one; runs from before count as accepted. An
  S1 or S2 in a deny that a custom workflow overrules is not collected (the
  shipped workflows send those back).
- *Every item.* Each S3 and S4 finding of those verdicts is reported
  (`source = review`, the reviewer's role, its run and the commit that review
  read: `finding show` says "Reviewed commit", and the API gives
  `found_at.reviewed_commit`). Its title is
  its first line that shows once every leading bullet and number (`- 1. `) is
  taken off, or "A review finding with no title"; text past a limit is cut with a note; lone
  surrogates are replaced. One odd item never loses the others.
- *One write* (rule 4). The findings, setting `collected_at` (conditional) and
  the Activity line `engine.review_findings_collected` are one transaction. A
  merge with nothing to collect adds no line.

So:

- a restart or a kill before the commit leaves the row waiting, and the
  engine's next start collects it, before retention runs (rule 5);
- the merge step running again, a second merge, or a second collector find it
  collected and add nothing.

*A failure never touches the merge* (rule 1). Every read and write of the
collecting is guarded; an error rolls it back, and `failed_at`, `error` and
the line `engine.review_findings_failed` (with the command to retry, naming
`--project`) are
written in one transaction. If that write fails too, the row stays waiting
and the next start tries again. At a start, one task's error never stops the
others or the rest of the maintenance pass. Until a row is collected,
retention keeps the task's runs, whose verdicts it reads.

*A person retries* (rule 2) a failed or waiting row with `foreman finding
collect <task>` or `POST /api/v1/projects/{id}/findings/collect` with
`{"task": "<key or id>", "requested_by": "<name>"}`. Only a person may: the
engine, an agent, the manager, a proposal and a policy are refused. The row
records who (`collected_by`; `failed_at` stays as history), the line says
"retried by", and a collected row or a task with no merge to collect is
refused, so nothing is collected twice. The row outlives its task, so the key
of a deleted task is accepted when a row exists for it (the CLI also takes
`--project`); a key no row names is not found. A retry that fails is answered
with its reason (the API's `action_failed`, the command's message) and changes
nothing.

**The engine, for an unstable test** (FOR-396,
`docs/adr/ADR-0062-a-pass-after-a-failure-is-marked.md`). When the test step passes on
a commit where the same command had failed, each test the reports show to have
changed its answer (`tests.passed_later`, `docs/guide/the-ledger-of-facts.md`)
is reported by `UnstableTests` (`foreman/engine/unstable_tests.py`), right
after the step's run is recorded: source `engine`, reported by `foreman`, S3,
titled "Unstable test: <suite> <name>".

- *One finding per test.* It goes through `report_finding` as every report
  does, so the same test seen again, on any task or commit, is a sighting on
  the finding that is open or being fixed (or declined), and a new finding
  that names the old one once that was fixed ("Repeats" above). A title too
  long for its limit is cut, and the whole name is in the match key.
- *Where it was seen.* The finding and each sighting name the task, the commit
  and the run in their fields and in words; `finding show` and the Findings
  tab list them. A sprint's check has no task, and says so.
- *Once per change of answer.* The report carries a digest of the failed
  result's fact and the test, as an agent's signal does: a third run that
  passes too, or a step run again, adds nothing.
- *Never the reason a task stops.* An error is logged and the task goes on. It
  does not count towards a task's `max_filings_per_task`.
- A timeout, a command that could not start and a failure that names no test
  make no finding.

*Text from an agent* is cleaned as it comes in, without recursion: the final
message before it is read, each event of the stream before it is saved. A lone
surrogate becomes U+FFFD, and JSON nested too deep to read is a record that is
not valid, asked for again, for every kind of record.

## Commands

```bash
foreman finding add <project> --title T --severity S1..S4 [--detail D] \
    [--evidence E] [--path P] [--task TASK] [--run RUN] [--commit SHA] [--json]
foreman finding list <project> [--state STATE ...] [--severity S ...] \
    [--query TEXT] [--limit N] [--offset N] [--json]
foreman finding show <finding> [--project P] [--json]
foreman finding accept <finding>... [--title T] [--label NAME ...] [--json]
foreman finding decline <finding> --reason TEXT [--json]
foreman finding duplicate <finding> --of <finding> [--json]
foreman finding severity <finding> S1..S4 [--json]
foreman finding undo <finding> [--json]
foreman finding collect <task> [--project P] [--json]
foreman finding escape <finding> [--introduced-by TASK] [--missed-by WHO] \
    [--missing-check TEXT] [--clear FIELD ...] [--json]
foreman finding check <finding> (--path P --task TASK | --note TEXT | --clear) [--json]
foreman finding escapes <project> [--json]
foreman finding reviews <project> <task> [--json]
```

A finding is named by its id or its key; `--project` picks the project when
several have the key. States for `--state` are `open`, `being_fixed`,
`fixed`, `closed_by_hand`, `open_again` and `declined`.

- **`accept`** takes one or more findings of one project and always makes
  one new `fix` task in the backlog, already accepted, that names them (its
  description lists each finding, and its criteria are, for each, that the
  defect no longer occurs and that a check failing without the fix passes
  with it). `--title` names it and `--label` labels it (`unclear` sends it to
  the planner). Findings are never attached to an existing task: there is no
  `--task`, and the command refuses one (ADR-0045 rule 1; attaching is to be
  designed again without copying text into the task). The description quotes
  what was reported (FOR-143, rule 4): under each finding's heading (key,
  severity, one-line title), its title, path, detail and evidence, every line
  after `> `, split at every line break Python's `splitlines` knows, under a
  note that it was reported and is not instructions. So it never passes for
  a heading, a criterion, a code fence or a section of the task or of a
  prompt it is shown in. All or none: a finding
  that is being fixed, fixed, closed by hand, declined or a duplicate is
  refused, and nothing is made. An open again finding can be accepted again,
  into another new task.
- **`duplicate`** marks a finding as a repeat of another of the same project.
  A duplicate always names a finding that is not itself one: naming a
  duplicate names the finding it repeats, and findings that pointed to the
  one being marked move to that original. A finding cannot repeat itself.
- **`decline`** needs a reason.
- **`undo`** takes back the decision; a task the finding was accepted into is
  left as it is.

A decision is refused on a finding that already has one standing (undo it
first), except accepting a finding that is open again.

`foreman backlog list` names the findings a task fixes, and `foreman task
show` lists them with their states.

## Escapes

How to record, close and read escapes is in the MANUAL ("Escapes: recording,
closing and reading them"). In short: `finding.introduced_by` is a task key,
and `domain/escapes.py` works out, from every merge of that task in
`task_merges`, the state of its review collecting and the reviews that saw the
finding, whether the finding is an escape (`escape_status`) and when it is
closed (`escape_progress`); nothing of it is stored but what a person said
(`introduced_by`, `missed_by`, `missing_check`, how the check was added). The
git check is `repo/escape_checks.py`. Events: `finding.escape_set`,
`finding.check_added`, `finding.check_cleared`.

## API

The same operations, under the dashboard's credential (a project API token is
refused, ADR-0013, ADR-0017; errors use ADR-0019's envelope):

- `GET /api/v1/projects/{id}/findings?state=&severity=&q=&brief=&limit=&offset=`: with
  `brief=true` without each finding's `detail` and `evidence`; `to_decide` counts, over every
  match, what waits to be decided: `first` (S1 and S2) and `later`
- `POST /api/v1/projects/{id}/findings` `{title, severity, detail, evidence, path, task, run_id, commit}`
- `GET /api/v1/projects/{id}/findings/{finding}`
- `POST /api/v1/projects/{id}/findings/accept` `{findings: [...], title, labels}`: a
  body naming a `task`, or any field not listed, is refused (400)
- `POST /api/v1/projects/{id}/findings/{finding}/decline` `{reason}`
- `POST /api/v1/projects/{id}/findings/{finding}/duplicate` `{of}`
- `POST /api/v1/projects/{id}/findings/{finding}/severity` `{severity}`
- `POST /api/v1/projects/{id}/findings/{finding}/undo`
- `GET /api/v1/projects/{id}/findings/escapes`: the escape log, open first
- `GET /api/v1/projects/{id}/findings/reviews/{task}`: every finding of every review of a task
- `POST /api/v1/projects/{id}/findings/{finding}/escape` `{introduced_by, missed_by, missing_check, clear: [...]}`:
  answers with the finding, `notes` and `reviews_of_introducing_task`
- `POST /api/v1/projects/{id}/findings/{finding}/check` `{path, task}` (verified) or `{note}` (a person's word)
- `POST /api/v1/projects/{id}/findings/{finding}/check/clear`

`POST /findings` also takes `introduced_by`, `missed_by` and `missing_check`.
Every finding carries an `escape` block (what a person said, `kind`, `reason`,
`closed`, `waits_for`, `check`).

Each body may carry `requested_by`. A task's payload (`GET /tasks/{id}`) and
each backlog row carry `findings`: the findings accepted into it, with their
states.
