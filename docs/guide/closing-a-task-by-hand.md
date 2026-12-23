# Closing a task whose work was finished outside the engine

A task whose work was finished outside the engine is closed with
`foreman task done <id> --reason ...` (Mark done in the task's More menu).
`foreman task reopen` undoes it while no merge is recorded for the task; once one is (`--merged` below), the task is not reopened (ADR-0053 decision 5) and more work on it is a new task that depends on it, or a finding against it. FOR-38 was closed that way. Moved from
`docs/STATUS.md` on 2026-11-26.

## A task merged by hand

When a person merged the task's branch into the default branch themselves
(Foreman's review failed and a person reviewed it, say), they close it with
the commit they merged it as:

    foreman task done FOR-178 --merged b8c0097 --reason "Merged by hand after an independent review."

Foreman checks that the commit is on the default branch, holds the head of
the task's branch and is the commit that brought it in (not a later one), and
refuses otherwise. It records the person's approval at
the merge-approval gate and the merge itself as the task's merge, both named
for the person (`docs/adr/ADR-0049-a-hand-merge-is-the-tasks-merge.md`). The task
page's Steps table then reads Merge "Merged by hand as b8c0097" and Merge
approval "Approved", by the person; the sprint's list reads "Done · merged by
hand". The steps that ran keep their own results: a review that failed still
reads "Failed".

A task closed with `--reason` alone before its merge could be recorded gets
its merge with the same command: the merge and the approval are added, and the
close keeps its time, person and reason. The command names the person running
it (the OS user), so run it as the person who merged.

The dashboard's Mark done does not take a commit yet.

## The recorded merge names the wrong commit

A task's merge is recorded once, and a merged task is not reopened. When the
recorded commit is wrong, whoever merged, a person corrects it:

    foreman task correct-merge FOR-178 --merged b8c0097 --reason "The commit recorded was a later one."

Foreman checks the commit as `task done --merged` does and refuses it
otherwise, changing nothing. The correction is an event of its own
(`human.merge_corrected`) with your name, the reason and the earlier record,
which is kept but no longer counts as the task's merge: its commit can then be
recorded for the task it did carry. The task stays done, and its runs, moves
and close stay as they were; the merge step's row keeps the commit it recorded.
`foreman task show` gives both commits. If two records stand since the task was
last reopened (Foreman before FOR-370 could leave that, once retention had
pruned the merge's event), the correction replaces both, also when it names the
commit of one of them. A task closed without a merge has
nothing to correct: record its merge with `task done --merged`
(`docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md`).

## Work in the backlog built by hand

An accepted task that never left the backlog, because a person built and
merged its work by hand, is closed the same way, with the commit that carried
the work onto the default branch (FOR-222):

    foreman task done FOR-195 --merged 4f2a9c1 --reason "Built and merged by hand."

Foreman checks that the commit is on the default branch and refuses
otherwise. A task with a branch is checked as above: the commit must hold the
head of its branch and be the one that brought it in. A task that never had a
branch gives git nothing to check the commit against, so two more things are
asked of it: the commit is named by its id (seven characters or more), never
by a name that moves (`main`, `HEAD`), and it is not a commit another task
already has as its recorded merge. The close and the merge are recorded as for
a sprint task, named for the person running the command, with the commit; the
close's event also says the task was closed from the backlog. The task stays
in the backlog, done. `foreman backlog list` no longer lists it as work to do
and says so under the list: "Closed by hand, never planned: 2 (FOR-195,
FOR-201; `foreman task show <key>`)."

Without `--merged` a backlog task is refused: Foreman never ran it, so only
the commit says its work is done. Plan it into a sprint, or decline it if it
is not wanted. Filed work that was never accepted is refused too: accept it
first.
