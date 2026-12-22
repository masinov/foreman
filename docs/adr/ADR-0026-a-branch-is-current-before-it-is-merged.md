# ADR-0026: A Branch Is Current Before It Is Merged

- Status: accepted
- Date: 2026-11-16
- Deciders: engine team
- Amended: 2026-12-22 — *a branch is also brought up to date before its test
  step* (in the engine since FOR-315, 2026-12-15)

## Context

The merge step merged the task branch into the default branch in the
integration worktree without asking whether the branch contained the default
branch's head. The supervised run of 2026-11-16 showed the consequence: the
recorded test run, the review and the merge approval were all about the
branch head, while what landed was a merge of that head with a newer default
branch. ADR-0018 ties evidence to the head commit; a merge that creates a new
tree no one tested breaks that.

## Decision

1. Before the completion guard and before `merge_branch`, `_builtin:merge`
   asks `git.commits_behind(repo, branch, default_branch)`. Above zero, it does
   not merge.
2. It brings the branch up to date with `git.sync_branch_with_base` in the
   task's own worktree, never in the operator's checkout or the integration
   worktree (ADR-0012), and returns the outcome `updated`. The
   `engine.branch_sync` event carries `step: "merge"`, the branch, the target,
   `commits_behind` and `mode: "merge_update"`.
3. If that merge conflicts, the outcome is `conflict` with the existing
   guidance, and the task goes to develop as before. A task with no worktree
   of its own that is behind is blocked rather than updated elsewhere.
4. The shipped workflows (`development`, `development_tiered`,
   `development_secure`) send `merge` + `completion:updated` to `test`. From
   there the ordinary path applies, so the reviewer and the merge approval see
   the new head.
5. A project's own workflow with no transition for `updated` at the merge step
   takes its fallback and blocks the task; the `workflow.no_transition` event
   names the step and the outcome.

## Consequences

- What is merged has been tested, reviewed and approved at the head that is
  merged, as long as the default branch does not move again in between.
  A branch that is behind again at the next merge is updated again.
- A branch that keeps falling behind costs another test, review and approval
  per round; `max_step_visits` bounds the loop.

## Out of scope

Rebasing; a shorter path that skips review after an update; testing a trial
merge in the integration worktree; the refresh before develop
(`branch_sync.py`); the dashboard's "behind" display.

## Amendment, 2026-12-22: a branch is also brought up to date before its test step

As decided above, a branch was brought up to date before a develop pass
(`branch_sync.py`) and at the merge. A default branch that moved during
develop was therefore found only at the merge, after a test run and a review
of a head that could not land, and both were done again. Since FOR-315 there
are three moments, all in the task's own worktree:

1. **Before the step a conflict is sent back to** (develop), as before.
2. **Before the test step** (`_builtin:run_tests`), in a workflow that has a
   merge step. A clean merge is recorded as `engine.branch_sync` with
   `mode: "test_update"`, and the tests run on the merged commit, which is
   then what is reviewed and approved.
3. **At the merge**, decisions 1 to 5 above, unchanged: for commits that reach
   the default branch during the tests, the review or the merge approval. It
   remains what guarantees that what lands was tested; the second moment only
   makes it rarer that it has anything to do.

A conflict before the test step gives the outcome `conflict`, runs no test
and follows the step's `completion:conflict` transition, which the shipped
workflows send to develop. A project's own workflow may have no such
transition. Unlike `updated` at the merge (decision 5), that does not block
the task: the conflict is recorded as `engine.branch_sync_conflict` with
`mode: "test_update_conflict"`, naming the missing transition, the tests run
on the branch as it is, and the merge step meets the conflict (FOR-322).

A command step (`_builtin:command`), a sprint's check, and the test step of a
workflow without a merge step update nothing.
