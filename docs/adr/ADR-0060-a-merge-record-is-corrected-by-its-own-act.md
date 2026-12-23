# ADR-0060: A Task's Merge Record Is Corrected By Its Own Act, And The Earlier One Is Kept

- **Status:** proposed (Claude, 2026-12-23, for FOR-287; ADR-0053 decision 5
  asks for the act, the shape is Claude's)
- **Date:** 2026-12-23
- **Amends:** ADR-0049 decision 1 (a merge is recorded once since the task was
  last reopened: still so, and which commit it names can be corrected),
  ADR-0045 section 3 (every merge is kept in `task_merges`: still so, and a
  corrected one no longer counts)
- **Builds on:** ADR-0053 decisions 3 and 5

## Context

The commit recorded as a task's merge can be wrong. Until FOR-266 a person
reopened the task and closed it again with `foreman task done --merged`. A
merged task is no longer reopened, so nothing could correct the record, and a
commit wrongly recorded for one task also could not be recorded for the task
it did carry.

## Decision

1. **One act.** `foreman task correct-merge KEY --merged <commit> --reason ...`
   and `POST /tasks/{id}/correct-merge` name the commit. The reason is
   required. Only a person, themselves, corrects a record: not an agent, the
   engine, a manager's proposal or a script's token. Who may is who may record
   a hand merge (a member of the project).
2. **The checks are a hand merge's**, by the same code (ADR-0049 decision 1),
   so a correction cannot name a commit that a hand merge could not. The
   commit already recorded is refused. The task must be finished, under the
   same hold as any change a person makes.
3. **It is its own event**, `human.merge_corrected`, not a second
   `engine.merge`: nothing merged again, so counts of merges, the run's story
   and the collecting of the review's findings (once, at the first merge) stay
   as they were. The event carries who, through what, the reason, the commit
   with what it brought in, and `earlier`: the record it replaces. A fact,
   `merge.corrected` (`person_said`), says the same in the ledger, which
   retention never prunes.
4. **The earlier record is kept and no longer counts.** The correction adds a
   row to `task_merges` (keyed by its event, `merged_at` the commit's time) and
   marks the earlier row `superseded_by` that event, in one transaction. Every
   reader of a task's merges reads the rows that stand; `merge_records` reads
   them all. Two corrections made at once: the second is refused.
5. **The task is not reopened.** Its status, step, moves, runs and close stay.
   Who merged it stays too: only the commit is corrected.

6. **"Since it was reopened" asks when a merge was recorded**
   (`recorded_at`), not when its commit was made. A hand merge's event is
   stamped with the commit's time (ADR-0049 decision 4), which may be before a
   reopening it was recorded after. Correcting, refusing a second merge and
   `finished` all read the merge recorded last by this rule.
   *(Amended 2026-12-23, FOR-370: it is read from what retention keeps.
   `task_merges.recorded_at` (migration 84) says when a merge was recorded and
   the ledger of moves when the task was reopened. The `engine.merge` event is
   pruned by its commit's time, so a merge recorded after a reopening could
   lose it first and be taken for none. A correction replaces every record that
   stands from the task's present life, so one merge counts; one from before
   the reopening stands as it did.)*

## Alternatives

- *A second `engine.merge` event.* Every reader would count it with no change,
  but as a second merge, and the wrong commit would go on counting.
- *Rewriting the row or the event.* The earlier record would be lost.

## Consequences

- `foreman task show` and the API's `finished` give the corrected commit and
  time, with `corrected` (`by`, `at`, `reason`, `earlier_sha`).
- The merge step's own row and line keep the commit they recorded; the
  correction is a line of its own in the Activity and the Timeline.
- A finding's state and the escape log read the corrected merge's time, so a
  correction can change them. `foreman outcomes` reads events, and its times
  stay those of the merge as first recorded.
- Migration 81 only adds a column. An engine of the version before reads a
  replaced record as a merge too, until it is updated.
- The dashboard has no button for it.
