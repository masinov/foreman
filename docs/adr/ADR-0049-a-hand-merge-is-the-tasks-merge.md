# ADR-0049: A Merge A Person Made By Hand Is Recorded As The Task's Merge

- **Status:** proposed (Claude, 2026-12-04, for FOR-185; the owner's
  direction asks for the result, the shape is Claude's)
- **Date:** 2026-12-04
- **Direction:** `docs/directions/a-hand-merge-shows-as-the-tasks-merge.md`
- **Builds on:** ADR-0038 (what a step did to the repository is recorded),
  ADR-0045 (every merge of a task is kept in `task_merges`; its review
  findings are collected at its first merge)
- **Amended by:** `docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md`
  (which commit is recorded can be corrected, FOR-287)

## Context

A task's merge is recorded by one event, `engine.merge`, on a run of the
workflow's merge step. Triggers on both engines turn the event into a
`task_merges` row and, for the task's first merge, a waiting
`review_collections` row, in the event's own transaction. The findings a
merge fixes, the escape log, the outcome numbers, the sprint's merge counts,
the Steps table and the run's story all read that event or those rows.

When Foreman's own review cannot finish a task, a person may review it and
merge the branch themselves, then close the task with `foreman task done
--reason`. Nothing recorded the merge: the task read Done beside Merge "Not
reached", its findings stayed "closed by hand", and nothing named who merged.

## Decision

1. A person records a merge they made with `foreman task done KEY --merged
   <commit> --reason ...`. Foreman refuses it, changing nothing, unless the
   commit is on the project's default branch and holds the head of the task's
   branch (the branch's ref; when the branch is gone, the last commit a step
   of the task recorded), and is the commit that brought that head in: one
   whose first parent already holds the head is a later commit, and is
   refused (a fast-forward names the head itself). A task's merge is recorded
   once since it was last reopened.
2. The merge is recorded as the merge step records one: a run of the
   workflow's merge step (`_builtin:merge`) and an `engine.merge` event on it.
   There is one merge event type, whoever merged. What tells a person's merge
   apart is who acted: the run's backend is a person's (`human`), its record is
   `{"kind": "hand_merge", "fields": {"merged_by", "merged_via", "sha",
   "branch_head", "target", "reason", "recorded_at"}}`, and the event's payload
   carries `by`, `via`, `by_hand: true`, `branch_head`, `reason` and
   `recorded_at`, with what the merge brought in (`target_before`, `commits`,
   `changes`) as the merge step records it. The triggers are unchanged.
3. Where the workflow has a merge-approval gate and the task's latest step is
   not already an approval there, the person's approval is recorded with it:
   a gate run (`approve`, backend `human`) and a `human_gate_decisions` row
   whose `decided_by` is the person.
4. The run, the gate run and the event are stamped with the time the merge
   commit was committed (never later than now), so a merge recorded after the
   fact reads where it happened; `recorded_at` says when it was recorded. For
   an open task they are written in the transaction that closes it
   (`human.task_completed`, with `merged`); a task already closed by hand gets
   only the merge, and its close stays as it was.
5. A hand merge counts wherever a merge counts. It never counts as work that
   passed by itself: the outcome numbers' "passed first time" leaves it out.
6. A gate decision names the person who made it when the surface knows them
   (the CLI's OS user, a dashboard request that names its requester); one that
   does not still says `human`, which the page calls "a user".

## Why one event type

A new event type (say `human.task_merged`) would say who acted in its name,
but every reader of merges, present and future, would have to know two names,
and both engines' triggers would need a migration to count it. One forgotten
reader undercounts merges silently, and a finding fixed by a hand merge would
stay open. The event's name says what happened to the task (it merged); its
payload and its run say who did it, as a gate's run does today. The engine
never writes `by_hand`, so nothing reads a person's merge as the engine's.

## Consequences

- The Steps table reads Merge "Merged by hand as <commit>" and Merge approval
  "Approved", both by the person; the steps that ran keep their results.
- The task and sprint payloads carry `finished` (`merged`, `merged_by_hand` or
  `closed_by_hand`, with who, when, the commit and the reason) and each run a
  person did carries `actor`.
- The review collecting waits on a hand merge as on any first merge; it
  collects only approving verdicts, so a task whose review failed yields none.
- The dashboard's Mark done does not take a commit yet.
